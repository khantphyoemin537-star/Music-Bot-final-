"""
Spotify does not expose raw audio through its public API, so this module only
fetches *metadata* (title / artist / artwork) for a track, playlist or album
link. Each entry becomes a lazily-resolved Track: the YouTube match is looked up
just before it plays (platforms/resolver.ensure_playable), which keeps /play
fast for big playlists and avoids stale stream URLs.

Requires SPOTIFY_CLIENT_ID / SPOTIFY_CLIENT_SECRET (a free Spotify Developer
app). Spotify has changed Web API access rules for new apps over time; use
`python scripts/verify_env.py --online` to confirm your credentials can read
the content you care about.
"""

from __future__ import annotations

import base64
import logging
import re
import time

import config
from core.queue import Track
from utils.errors import TrackUnavailable
from utils.security import clean_text

log = logging.getLogger("spotify")

_TOKEN_URL = "https://accounts.spotify.com/api/token"
_API_BASE = "https://api.spotify.com/v1"
_PAGE = 50

_token_cache = {"value": None, "expires_at": 0.0}

_URL_RE = re.compile(r"open\.spotify\.com/(?:intl-[a-z]+/)?(track|playlist|album)/([A-Za-z0-9]{10,40})")


def is_configured() -> bool:
    return bool(config.SPOTIFY_CLIENT_ID and config.SPOTIFY_CLIENT_SECRET)


def parse_url(url: str) -> tuple[str, str] | None:
    match = _URL_RE.search(url)
    return (match.group(1), match.group(2)) if match else None


def _http_error(status: int) -> TrackUnavailable:
    if status in (400, 401):
        return TrackUnavailable("Spotify rejected this bot's credentials. The owner should check SPOTIFY_CLIENT_ID/SECRET.")
    if status == 403:
        return TrackUnavailable("Spotify refused access to that item (private, or this app isn't allowed to read it).")
    if status == 404:
        return TrackUnavailable("That Spotify link wasn't found (deleted or private).")
    if status == 429:
        return TrackUnavailable("Spotify is rate-limiting me. Try again in a moment.")
    return TrackUnavailable(f"Spotify returned an error (HTTP {status}).")


async def _get_token(session) -> str:
    if _token_cache["value"] and time.time() < _token_cache["expires_at"] - 30:
        return _token_cache["value"]
    creds = f"{config.SPOTIFY_CLIENT_ID}:{config.SPOTIFY_CLIENT_SECRET}"
    auth = base64.b64encode(creds.encode()).decode()
    async with session.post(
        _TOKEN_URL,
        data={"grant_type": "client_credentials"},
        headers={"Authorization": f"Basic {auth}"},
    ) as resp:
        if resp.status != 200:
            raise _http_error(resp.status)
        data = await resp.json()
    _token_cache["value"] = data["access_token"]
    _token_cache["expires_at"] = time.time() + float(data.get("expires_in", 3600))
    return _token_cache["value"]


async def _api_get(session, path_or_url: str) -> dict:
    token = await _get_token(session)
    url = path_or_url if path_or_url.startswith("https://api.spotify.com/") else f"{_API_BASE}{path_or_url}"
    async with session.get(url, headers={"Authorization": f"Bearer {token}"}) as resp:
        if resp.status != 200:
            raise _http_error(resp.status)
        return await resp.json()


def _entry(track: dict, fallback_image: str | None = None) -> dict | None:
    if not track or not track.get("name"):
        return None
    images = (track.get("album") or {}).get("images") or []
    return {
        "title": clean_text(track["name"], 150),
        "artist": clean_text(", ".join(a.get("name", "") for a in track.get("artists", [])), 100),
        "image": (images[0]["url"] if images else fallback_image),
        "duration": int((track.get("duration_ms") or 0) / 1000),
        "url": (track.get("external_urls") or {}).get("spotify"),
    }


async def resolve_metadata(url: str, limit: int | None = None) -> list[dict]:
    """Return metadata dicts (title, artist, image, duration, url) for a link."""
    import aiohttp

    parsed = parse_url(url)
    if not parsed:
        raise TrackUnavailable("That doesn't look like a Spotify track, playlist or album link.")
    kind, spotify_id = parsed
    limit = limit or config.MAX_PLAYLIST_TRACKS
    entries: list[dict] = []

    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20)) as session:
            if kind == "track":
                item = _entry(await _api_get(session, f"/tracks/{spotify_id}"))
                return [item] if item else []

            if kind == "album":
                album = await _api_get(session, f"/albums/{spotify_id}")
                art = ((album.get("images") or [{}])[0]).get("url")
                page = album.get("tracks") or {}
                while page and len(entries) < limit:
                    for raw in page.get("items", []):
                        item = _entry(raw, art)
                        if item:
                            entries.append(item)
                    nxt = page.get("next")
                    page = await _api_get(session, nxt) if nxt and len(entries) < limit else None
                return entries[:limit]

            page = await _api_get(session, f"/playlists/{spotify_id}/tracks?limit={_PAGE}")
            while page and len(entries) < limit:
                for raw in page.get("items", []):
                    item = _entry(raw.get("track") or {})
                    if item:
                        entries.append(item)
                nxt = page.get("next")
                page = await _api_get(session, nxt) if nxt and len(entries) < limit else None
            return entries[:limit]
    except TrackUnavailable:
        raise
    except aiohttp.ClientError as exc:
        log.warning("Spotify request failed: %s", type(exc).__name__)
        raise TrackUnavailable("I couldn't reach Spotify. Try again shortly.") from None


async def resolve(url: str) -> list[Track]:
    """Lazy Tracks (no stream URL yet); the YouTube match is found at play time."""
    entries = await resolve_metadata(url)
    return [
        Track(
            title=e["title"],
            duration=e["duration"],
            requested_by="",
            requested_by_id=0,
            artist=e["artist"],
            thumbnail=e["image"],
            webpage_url=e["url"],
            query=f"{e['title']} {e['artist']}".strip(),
            platform="spotify",
        )
        for e in entries
    ]
