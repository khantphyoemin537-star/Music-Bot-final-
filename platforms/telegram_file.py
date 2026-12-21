"""
/play as a reply to a Telegram audio / voice / video / document message.

The bot downloads the media (MTProto, so no 20 MB Bot-API cap) into DOWNLOAD_DIR
under a *generated* file name - the sender-controlled name is never used as a
path - and points MediaStream at that local file. Files are deleted when the
track leaves the queue (Track.cleanup).
"""

from __future__ import annotations

import os
import uuid

import config
from core.queue import Track
from utils.errors import TrackUnavailable
from utils.formatters import human_size
from utils.security import clean_text, safe_filename

_KINDS = ("audio", "voice", "video", "video_note", "document")
_MEDIA_EXT = {".mp3", ".m4a", ".aac", ".ogg", ".oga", ".opus", ".wav", ".flac", ".mp4", ".mkv", ".webm", ".mov"}


def _media_and_kind(message):
    for kind in _KINDS:
        media = getattr(message, kind, None)
        if media:
            return media, kind
    return None, None


def _is_playable(media, kind: str) -> bool:
    if kind != "document":
        return True
    mime = (getattr(media, "mime_type", "") or "").lower()
    ext = os.path.splitext(getattr(media, "file_name", "") or "")[1].lower()
    return mime.startswith(("audio/", "video/")) or ext in _MEDIA_EXT


def has_playable_media(message) -> bool:
    media, kind = _media_and_kind(message)
    return media is not None and _is_playable(media, kind)


async def resolve(client, message) -> Track:
    media, kind = _media_and_kind(message)
    if media is None or not _is_playable(media, kind):
        raise TrackUnavailable("The replied message has no audio or video I can play.")

    limit = config.MAX_TELEGRAM_FILE_MB * 1024 * 1024
    size = int(getattr(media, "file_size", 0) or 0)
    if size and size > limit:
        raise TrackUnavailable(
            f"That file is {human_size(size)}; the limit is {config.MAX_TELEGRAM_FILE_MB} MB."
        )

    original = getattr(media, "file_name", None)
    ext = os.path.splitext(safe_filename(original, "x"))[1] or {
        "voice": ".ogg", "audio": ".mp3", "video": ".mp4", "video_note": ".mp4"
    }.get(kind, ".bin")
    dest = os.path.join(config.DOWNLOAD_DIR, f"tg_{uuid.uuid4().hex}{ext}")

    path = await client.download_media(message, file_name=dest)
    if not path:
        raise TrackUnavailable("I couldn't download that file.")

    title = (
        clean_text(getattr(media, "title", None), 120)
        or clean_text(original, 120)
        or {"voice": "Voice message", "video_note": "Video message"}.get(kind, "Telegram file")
    )
    return Track(
        title=title,
        duration=int(getattr(media, "duration", 0) or 0),
        requested_by="",
        requested_by_id=0,
        source=str(path),
        local_path=str(path),
        artist=clean_text(getattr(media, "performer", None), 100),
        platform="telegram",
        is_video=kind in ("video", "video_note"),
    )
