"""
Single entry point used by plugins/play.py. Decides which platform module
handles a request and returns a list[Track] (length 1, or more for Spotify
playlists/albums). Host matching is exact / sub-domain based - never substring.
"""

from __future__ import annotations

import re

from core.queue import Track
from platforms import direct_link, spotify, telegram_file, youtube
from utils.errors import TrackUnavailable, UserError
from utils.security import clean_text, host_in, parse_http_url

YOUTUBE_HOSTS = ("youtube.com", "youtu.be", "youtube-nocookie.com")
SPOTIFY_HOSTS = ("open.spotify.com",)
MAX_QUERY_LENGTH = 200
_URL_START = re.compile(r"^https?://", re.IGNORECASE)


def extract_query(message) -> str:
    """Text after the command, from either the text or the caption."""
    text = (getattr(message, "text", None) or getattr(message, "caption", None) or "").strip()
    parts = text.split(maxsplit=1)
    return parts[1].strip() if len(parts) > 1 else ""


async def resolve(client, message, query: str, video: bool = False) -> list[Track]:
    replied = getattr(message, "reply_to_message", None)

    if not query and replied is not None:
        if telegram_file.has_playable_media(replied):
            return [await telegram_file.resolve(client, replied)]
        replied_text = (getattr(replied, "text", None) or getattr(replied, "caption", None) or "").strip()
        if replied_text:
            query = replied_text.split()[0] if _URL_START.match(replied_text) else replied_text

    if not query:
        raise UserError(
            "Give me something to play: a song name, a YouTube/Spotify link, a direct audio/video "
            "link, or reply to an audio/video file with /play."
        )

    query = query.strip()

    if _URL_START.match(query):
        url = query.split()[0]
        host = parse_http_url(url).hostname  # validates scheme/credentials/length
        if host_in(host, SPOTIFY_HOSTS):
            if not spotify.is_configured():
                raise UserError("Spotify links aren't enabled on this bot (missing Spotify credentials).")
            tracks = await spotify.resolve(url)
            if not tracks:
                raise TrackUnavailable("I couldn't find any playable tracks in that Spotify link.")
            return tracks
        if host_in(host, YOUTUBE_HOSTS):
            return [await youtube.resolve(url, video)]
        return [await direct_link.resolve(url)]

    return [await youtube.resolve(clean_text(query, MAX_QUERY_LENGTH), video)]


async def ensure_playable(track: Track) -> None:
    """Make sure ``track.source`` is usable right now (lazy Spotify tracks,
    expired YouTube URLs). Raises UserError if it cannot be resolved."""
    if not track.needs_resolution():
        return
    if track.platform in ("youtube", "spotify"):
        await youtube.refresh(track)
        return
    if not track.source:
        raise TrackUnavailable("That track has no playable source.")
