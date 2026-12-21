"""
Direct playable links: straight audio/video files or .m3u8 streams.

PyTgCalls/ffmpeg pull straight from the URL, so we validate it first:
  * http(s) only, no credentials, host must resolve to *public* addresses
    (utils.security.validate_public_url) - this is the SSRF guard;
  * redirects are followed manually (max 3) and every hop is re-validated;
  * the response must look like media (Content-Type) or have a media extension.
"""

from __future__ import annotations

import logging
import os
from urllib.parse import unquote, urljoin, urlparse

from core.queue import Track
from utils.errors import TrackUnavailable, UserError
from utils.security import clean_text, validate_public_url

log = logging.getLogger("direct_link")

_OK_TYPE_PREFIXES = ("audio/", "video/")
_OK_TYPES = (
    "application/octet-stream",
    "application/ogg",
    "application/x-mpegurl",
    "application/vnd.apple.mpegurl",
    "binary/octet-stream",
)
_MEDIA_EXT = (".mp3", ".m4a", ".aac", ".ogg", ".oga", ".opus", ".wav", ".flac", ".mp4", ".mkv", ".webm", ".mov", ".m3u8")
_VIDEO_EXT = (".mp4", ".mkv", ".webm", ".mov", ".m3u8")
MAX_REDIRECTS = 3


async def _probe(url: str) -> str:
    """Return the final URL after validated redirects; raise UserError if not media."""
    import aiohttp

    timeout = aiohttp.ClientTimeout(total=12)
    current = url
    async with aiohttp.ClientSession(timeout=timeout) as session:
        for _ in range(MAX_REDIRECTS + 1):
            await validate_public_url(current)
            resp = None
            try:
                resp = await session.head(current, allow_redirects=False)
                if resp.status in (403, 405, 501):  # HEAD refused: fall back to a 1-byte ranged GET
                    resp.release()
                    resp = await session.get(current, allow_redirects=False, headers={"Range": "bytes=0-0"})
                if resp.status in (301, 302, 303, 307, 308):
                    location = resp.headers.get("Location")
                    if not location:
                        raise TrackUnavailable("That link redirects nowhere.")
                    current = urljoin(current, location)
                    continue
                if resp.status >= 400:
                    raise TrackUnavailable(f"That link returned HTTP {resp.status}.")
                content_type = (resp.headers.get("Content-Type") or "").split(";")[0].strip().lower()
                path = urlparse(current).path.lower()
                looks_media = (
                    content_type.startswith(_OK_TYPE_PREFIXES)
                    or content_type in _OK_TYPES
                    or path.endswith(_MEDIA_EXT)
                )
                if not looks_media:
                    raise TrackUnavailable(
                        f"That link doesn't look like audio or video (Content-Type: {content_type or 'unknown'})."
                    )
                return current
            except UserError:
                raise
            except aiohttp.ClientError as exc:
                log.info("Probe failed for %s: %s", url[:100], type(exc).__name__)
                raise TrackUnavailable("I couldn't reach that link.") from None
            except TimeoutError:
                raise TrackUnavailable("That link took too long to respond.") from None
            finally:
                if resp is not None:
                    resp.release()
    raise TrackUnavailable("That link redirects too many times.")


async def resolve(url: str) -> Track:
    final_url = await _probe(url)
    path = urlparse(final_url).path
    name = clean_text(unquote(os.path.basename(path)), 120) or "Direct link"
    lowered = path.lower()
    return Track(
        title=name,
        duration=0,
        requested_by="",
        requested_by_id=0,
        source=final_url,
        webpage_url=final_url,
        platform="direct",
        is_video=lowered.endswith(_VIDEO_EXT),
    )
