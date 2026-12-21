"""
Central configuration for the Telegram Voice-Chat Music Bot.

Everything is read from environment variables (see .env.example). On Render,
set them under Dashboard -> your service -> Environment. Nothing secret is
hard-coded here, and importing this module has no filesystem side effects
(call ``ensure_dirs()`` from the entrypoint).
"""

from __future__ import annotations

import os
import re

from dotenv import load_dotenv

load_dotenv()


class ConfigError(RuntimeError):
    """Raised when the environment is missing or invalid."""


_problems: list[str] = []


def _raw(name: str) -> str:
    return (os.environ.get(name) or "").strip()


def _required_str(name: str) -> str:
    value = _raw(name)
    if not value:
        _problems.append(f"{name} is required but not set")
    return value


def _str(name: str, default: str = "") -> str:
    return _raw(name) or default


def _int(
    name: str,
    default: int | None = None,
    *,
    minimum: int | None = None,
    maximum: int | None = None,
) -> int:
    value = _raw(name)
    if not value:
        if default is None:
            _problems.append(f"{name} is required but not set")
            return 0
        return default
    try:
        number = int(value)
    except ValueError:
        _problems.append(f"{name} must be an integer (got {value!r})")
        return default if default is not None else 0
    if minimum is not None and number < minimum:
        _problems.append(f"{name} must be >= {minimum} (got {number})")
    if maximum is not None and number > maximum:
        _problems.append(f"{name} must be <= {maximum} (got {number})")
    return number


def _bool(name: str, default: bool = False) -> bool:
    value = _raw(name).lower()
    if not value:
        return default
    return value in ("1", "true", "yes", "on")


# ---- Core Telegram bot credentials ----
API_ID = _int("API_ID", minimum=1)
API_HASH = _required_str("API_HASH")
BOT_TOKEN = _required_str("BOT_TOKEN")
OWNER_ID = _int("OWNER_ID", minimum=1)

# ---- Database ----
MONGO_URI = _required_str("MONGO_URI")
DB_NAME = _str("DB_NAME", "music_bot")
# Optional Fernet key (urlsafe base64, 32 bytes). When set, assistant session
# strings are encrypted before they are written to MongoDB.
SESSION_ENCRYPTION_KEY = _str("SESSION_ENCRYPTION_KEY")

# ---- Spotify (optional - only needed for open.spotify.com links) ----
SPOTIFY_CLIENT_ID = _str("SPOTIFY_CLIENT_ID")
SPOTIFY_CLIENT_SECRET = _str("SPOTIFY_CLIENT_SECRET")

# ---- Playback ----
DEFAULT_AUDIO_QUALITY = _str("DEFAULT_AUDIO_QUALITY", "high").lower()  # low|medium|high|studio
if DEFAULT_AUDIO_QUALITY not in ("low", "medium", "high", "studio"):
    _problems.append("DEFAULT_AUDIO_QUALITY must be one of low|medium|high|studio")
DOWNLOAD_DIR = _str("DOWNLOAD_DIR", "downloads")
MAX_QUEUE_SIZE = _int("MAX_QUEUE_SIZE", 50, minimum=1, maximum=500)
# Concurrent group voice chats one assistant account may serve.
STREAM_LIMIT_PER_ASSISTANT = _int("STREAM_LIMIT_PER_ASSISTANT", 2, minimum=1, maximum=50)
MAX_PLAYLIST_TRACKS = _int("MAX_PLAYLIST_TRACKS", min(MAX_QUEUE_SIZE, 100), minimum=1, maximum=500)
MAX_TELEGRAM_FILE_MB = _int("MAX_TELEGRAM_FILE_MB", 100, minimum=1, maximum=2000)
DEFAULT_LOOP_MODE = "off"  # off | single | queue
DEFAULT_VOLUME = 100

# ---- Timeouts / concurrency ----
PLAY_TIMEOUT = _int("PLAY_TIMEOUT", 60, minimum=5, maximum=300)
RESOLVE_TIMEOUT = _int("RESOLVE_TIMEOUT", 45, minimum=5, maximum=300)
RESOLVE_CONCURRENCY = _int("RESOLVE_CONCURRENCY", 3, minimum=1, maximum=16)
STREAM_URL_TTL = _int("STREAM_URL_TTL", 3 * 3600, minimum=60)  # re-resolve older stream URLs
HEALTH_INTERVAL = _int("HEALTH_INTERVAL", 60, minimum=15, maximum=3600)
# 0 disables periodic progress refresh of the player message; otherwise >= 10.
PROGRESS_UPDATE_SECONDS = _int("PROGRESS_UPDATE_SECONDS", 30, minimum=0, maximum=600)
if 0 < PROGRESS_UPDATE_SECONDS < 10:
    _problems.append("PROGRESS_UPDATE_SECONDS must be 0 (off) or >= 10")

# ---- YouTube ----
YT_COOKIES_FILE = _str("YT_COOKIES_FILE")  # optional Netscape-format cookies file path

# ---- Web / Render ----
PORT = _int("PORT", 10000, minimum=1, maximum=65535)
KEEPALIVE_URL = _str("KEEPALIVE_URL")  # optional: URL pinged every 10 min (see README)

# ---- Misc ----
BOT_NAME = _str("BOT_NAME", "MusicBot")
_support = _str("SUPPORT_CHAT")
SUPPORT_CHAT = _support if re.match(r"^https://", _support) else ""
LOG_LEVEL = _str("LOG_LEVEL", "INFO").upper()
# Testing only: allow loopback/private hosts in user-supplied URLs.
ALLOW_PRIVATE_URLS = _bool("ALLOW_PRIVATE_URLS", False)

if _problems:
    raise ConfigError(
        "Invalid configuration:\n  - " + "\n  - ".join(_problems) + "\nSee .env.example."
    )


def ensure_dirs() -> None:
    os.makedirs(DOWNLOAD_DIR, exist_ok=True)


def secret_values() -> list[str]:
    """Values that must never appear in logs or messages."""
    return [
        v
        for v in (BOT_TOKEN, API_HASH, MONGO_URI, SPOTIFY_CLIENT_SECRET, SESSION_ENCRYPTION_KEY)
        if v
    ]
