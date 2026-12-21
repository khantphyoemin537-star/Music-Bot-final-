"""
Resolves a YouTube search query or link into a streamable audio URL + metadata
with yt-dlp.

yt-dlp is blocking, so every call runs in a worker thread, bounded by a
semaphore (RESOLVE_CONCURRENCY) and a timeout (RESOLVE_TIMEOUT). Only YouTube
hosts ever reach yt-dlp (see platforms/resolver.py) so its generic extractor
cannot be used as an SSRF proxy.

Optional: YT_COOKIES_FILE points to a Netscape-format cookies file; this is the
usual workaround when YouTube shows "Sign in to confirm you're not a bot" to a
datacenter IP.
"""

from __future__ import annotations

import asyncio
import functools
import logging
import os
import time

import config
from core.queue import Track
from utils.errors import TrackUnavailable
from utils.security import clean_text

log = logging.getLogger("youtube")

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)
_HEADER_WHITELIST = ("User-Agent", "Accept", "Accept-Language", "Referer", "Origin")

_semaphore: asyncio.Semaphore | None = None


def _sem() -> asyncio.Semaphore:
    global _semaphore
    if _semaphore is None:
        _semaphore = asyncio.Semaphore(config.RESOLVE_CONCURRENCY)
    return _semaphore


def _ydl_options(video: bool = False) -> dict:
    opts = {
        # Video needs a single progressive file (audio+video in one URL) because ffmpeg gets one input;
        # separate bestvideo+bestaudio would give two URLs.
        "format": "best[height<=480]/best" if video else "bestaudio/best",
        "noplaylist": True,
        "quiet": True,
        "no_warnings": True,
        "default_search": "ytsearch",
        "source_address": "0.0.0.0",  # force IPv4
        "socket_timeout": 15,
        "retries": 2,
    }
    if config.YT_COOKIES_FILE:
        if os.path.isfile(config.YT_COOKIES_FILE):
            opts["cookiefile"] = config.YT_COOKIES_FILE
        else:
            log.warning("YT_COOKIES_FILE is set but the file does not exist")
    return opts


def _friendly_error(message: str) -> TrackUnavailable:
    low = message.lower()
    if "sign in to confirm" in low or "not a bot" in low:
        return TrackUnavailable(
            "YouTube is asking this server to sign in (bot check). The owner can fix this with "
            "YT_COOKIES_FILE; see the README."
        )
    if "private video" in low:
        return TrackUnavailable("That video is private.")
    if "age" in low and "restrict" in low or "confirm your age" in low:
        return TrackUnavailable("That video is age-restricted and can't be streamed without cookies.")
    if "not available" in low or "unavailable" in low or "removed" in low or "blocked" in low:
        return TrackUnavailable("That video is unavailable (removed, blocked in the server's region, or private).")
    if "live event will begin" in low or "premieres in" in low:
        return TrackUnavailable("That live event hasn't started yet.")
    return TrackUnavailable("I couldn't get a stream for that. Try another link or a different search.")


def _extract(query: str, video: bool = False) -> dict:
    import yt_dlp

    try:
        with yt_dlp.YoutubeDL(_ydl_options(video)) as ydl:
            info = ydl.extract_info(query, download=False)
    except Exception as exc:  # yt_dlp.utils.DownloadError and friends
        log.warning("yt-dlp failed for %r: %s", query[:80], str(exc)[:300])
        raise _friendly_error(str(exc)) from exc
    if not info:
        raise TrackUnavailable("No results.")
    if "entries" in info:  # search result list
        entries = [e for e in (info["entries"] or []) if e]
        if not entries:
            raise TrackUnavailable("No results for that search.")
        info = entries[0]
    if not info.get("url"):
        raise TrackUnavailable("That video has no streamable audio.")
    return info


async def _run(query: str, video: bool = False) -> dict:
    loop = asyncio.get_running_loop()
    async with _sem():
        try:
            return await asyncio.wait_for(
                loop.run_in_executor(None, functools.partial(_extract, query, video)),
                timeout=config.RESOLVE_TIMEOUT,
            )
        except asyncio.TimeoutError:
            raise TrackUnavailable("YouTube took too long to respond. Try again.") from None


def _headers(info: dict) -> dict:
    sent = info.get("http_headers") or {}
    headers = {k: v for k, v in sent.items() if k in _HEADER_WHITELIST and isinstance(v, str)}
    headers.setdefault("User-Agent", USER_AGENT)
    return headers


def _fill(track: Track, info: dict) -> Track:
    track.source = info["url"]
    track.headers = _headers(info)
    track.resolved_at = time.time()
    track.duration = int(info.get("duration") or 0)
    track.webpage_url = info.get("webpage_url") or track.webpage_url
    if not track.thumbnail:
        track.thumbnail = info.get("thumbnail")
    return track


async def resolve(query: str, video: bool = False) -> Track:
    """query: free text (YouTube search) or a youtube.com / youtu.be URL.
    ``video=True`` (for /vplay) resolves a progressive audio+video stream."""
    is_url = query.lower().startswith(("http://", "https://"))
    info = await _run(query if is_url else f"ytsearch1:{query}", video)
    track = Track(
        title=clean_text(info.get("title"), 200) or "Unknown title",
        duration=0,
        requested_by="",
        requested_by_id=0,
        artist=clean_text(info.get("artist") or info.get("uploader") or info.get("channel"), 100),
        platform="youtube",
        is_video=video,
    )
    return _fill(track, info)


async def search_query(title: str, artist: str = "") -> Track:
    return await resolve(f"{title} {artist}".strip())


async def refresh(track: Track) -> None:
    """(Re-)resolve ``track.source`` from its page URL or search query.
    Used for lazy Spotify tracks and for stream URLs that have expired."""
    if track.resolved_at and track.webpage_url:  # already matched once: reuse the known YouTube page
        info = await _run(track.webpage_url, track.is_video)
    elif track.query:  # first resolution of a lazy (Spotify) track (audio only)
        info = await _run(f"ytsearch1:{track.query}")
    elif track.webpage_url:
        info = await _run(track.webpage_url, track.is_video)
    else:
        raise TrackUnavailable("That track can't be re-resolved.")
    _fill(track, info)
