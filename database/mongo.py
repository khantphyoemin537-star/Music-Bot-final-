"""
Async data-access layer around MongoDB (via motor).

Collections:
  chats       -> groups the bot has been used in           (unique chat_id)
  users       -> users the bot has seen                    (unique user_id)
  assistants  -> assistant userbot sessions                (unique label)
  sudoers     -> extra user_ids allowed to run admin cmds  (unique user_id)
  settings    -> per-chat settings: volume, loop_mode, play_mode (unique chat_id)

Design rules
------------
* The Mongo client is created inside the running event loop by ``connect()``
  (never at import time), so it cannot bind to a different loop.
* A database failure must never crash the bot. *Non-critical* operations
  (stats, served chats/users, settings) log the error (rate-limited) and return
  a safe default. *Critical* operations (assistants, sudoers) raise
  ``DatabaseUnavailable`` so callers can tell the user the truth.
* Assistant session strings are encrypted when SESSION_ENCRYPTION_KEY is set
  and are never logged.
"""

from __future__ import annotations

import asyncio
import functools
import logging
import time
from typing import Any

import config
from utils.errors import DatabaseUnavailable

log = logging.getLogger("database")

_ENC_PREFIX = "enc:v1:"

SETTING_CHOICES: dict[str, Any] = {
    "loop_mode": ("off", "single", "queue"),
    "play_mode": ("admin_only", "everyone"),
    "volume": range(1, 201),
}

_DEFAULT_SETTINGS = {
    "volume": config.DEFAULT_VOLUME,
    "loop_mode": config.DEFAULT_LOOP_MODE,
    "play_mode": "admin_only",  # admin_only | everyone  (who may use playback controls)
}


class _State:
    client: Any = None
    db: Any = None
    connected: bool = False
    indexes_ready: bool = False
    last_error: str | None = None
    last_error_at: float = 0.0
    fernet: Any = None
    fernet_loaded: bool = False


_state = _State()
_last_logged: dict[str, float] = {}


# ---------------------------------------------------------------- plumbing
def _log_throttled(key: str, message: str, *args: Any, exc: BaseException | None = None) -> None:
    now = time.monotonic()
    if now - _last_logged.get(key, 0.0) < 30.0:
        return
    _last_logged[key] = now
    log.error(message, *args, exc_info=exc)


def _note_error(operation: str, exc: BaseException) -> None:
    _state.connected = False
    _state.last_error = f"{operation}: {type(exc).__name__}"
    _state.last_error_at = time.time()
    _log_throttled(operation, "Database operation %s failed: %s", operation, type(exc).__name__, exc=exc)


def _col(name: str) -> Any:
    if _state.db is None:
        raise DatabaseUnavailable("database not connected")
    return _state.db[name]


def resilient(default: Any = None, *, critical: bool = False):
    """Isolate DB failures. Non-critical ops return ``default``; critical ones raise."""

    def decorator(fn):
        @functools.wraps(fn)
        async def wrapper(*args, **kwargs):
            try:
                result = await fn(*args, **kwargs)
                _state.connected = True
                return result
            except DatabaseUnavailable:
                if critical:
                    raise
            except Exception as exc:
                _note_error(fn.__name__, exc)
                if critical:
                    raise DatabaseUnavailable(f"{fn.__name__} failed") from exc
            return default() if callable(default) else default

        return wrapper

    return decorator


async def _upsert(collection: str, flt: dict, update: dict) -> None:
    col = _col(collection)
    try:
        await col.update_one(flt, update, upsert=True)
    except Exception as exc:
        if type(exc).__name__ == "DuplicateKeyError":  # concurrent upsert race; the retry matches
            await col.update_one(flt, update, upsert=True)
        else:
            raise


# ---------------------------------------------------------------- encryption
def _get_fernet():
    if _state.fernet_loaded:
        return _state.fernet
    key = config.SESSION_ENCRYPTION_KEY
    if key:
        try:
            from cryptography.fernet import Fernet

            _state.fernet = Fernet(key.encode())
        except Exception as exc:
            raise config.ConfigError(
                "SESSION_ENCRYPTION_KEY is not a valid Fernet key. Generate one with: "
                'python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"'
            ) from exc
    _state.fernet_loaded = True
    return _state.fernet


def encrypt_session(session_string: str) -> str:
    fernet = _get_fernet()
    if fernet is None:
        return session_string
    return _ENC_PREFIX + fernet.encrypt(session_string.encode()).decode()


def decrypt_session(stored: str) -> str:
    if not stored.startswith(_ENC_PREFIX):
        return stored  # legacy plaintext document
    fernet = _get_fernet()
    if fernet is None:
        raise RuntimeError("stored sessions are encrypted but SESSION_ENCRYPTION_KEY is not set")
    try:
        return fernet.decrypt(stored[len(_ENC_PREFIX):].encode()).decode()
    except Exception as exc:
        raise RuntimeError("could not decrypt stored session (wrong SESSION_ENCRYPTION_KEY?)") from exc


# ---------------------------------------------------------------- lifecycle
async def connect(attempts: int = 3, delay: float = 2.0) -> bool:
    """Create the client (inside the running loop), ping, ensure indexes. Never raises
    for connectivity problems; returns whether the database is reachable."""
    _get_fernet()  # fail fast on a bad encryption key
    if _state.client is None:
        import motor.motor_asyncio as motor_asyncio

        _state.client = motor_asyncio.AsyncIOMotorClient(
            config.MONGO_URI,
            serverSelectionTimeoutMS=5000,
            connectTimeoutMS=5000,
            socketTimeoutMS=20000,
            retryWrites=True,
        )
        _state.db = _state.client[config.DB_NAME]

    for attempt in range(1, attempts + 1):
        if await ping():
            await _ensure_indexes()
            return True
        if attempt < attempts:
            await asyncio.sleep(delay * attempt)
    return False


async def ping() -> bool:
    if _state.client is None:
        return False
    try:
        await _state.client.admin.command("ping")
        _state.connected = True
        return True
    except Exception as exc:
        _note_error("ping", exc)
        return False


async def reconnect_if_needed() -> bool:
    """Called periodically; (re)runs the ping + index creation after an outage."""
    if await ping():
        if not _state.indexes_ready:
            await _ensure_indexes()
        return True
    return False


async def _ensure_indexes() -> None:
    specs = [
        ("chats", "chat_id"),
        ("users", "user_id"),
        ("sudoers", "user_id"),
        ("assistants", "label"),
        ("settings", "chat_id"),
    ]
    ok = True
    for collection, field in specs:
        try:
            await _col(collection).create_index(field, unique=True, name=f"uniq_{field}")
        except Exception as exc:
            ok = False
            log.warning(
                "Could not create unique index on %s.%s (%s). If this persists, remove duplicate documents.",
                collection, field, type(exc).__name__,
            )
    _state.indexes_ready = ok


async def close() -> None:
    client, _state.client, _state.db = _state.client, None, None
    _state.connected = False
    if client is not None:
        try:
            client.close()
        except Exception as exc:
            log.warning("Error closing MongoDB client: %s", type(exc).__name__)


def status() -> dict:
    return {
        "connected": _state.connected,
        "last_error": _state.last_error,
        "last_error_at": _state.last_error_at or None,
        "encrypted_sessions": bool(config.SESSION_ENCRYPTION_KEY),
    }


def use_database(db_object: Any) -> None:
    """Test hook: install a database-like object (``db[name]`` -> collection)."""
    _state.client = object()
    _state.db = db_object
    _state.connected = True


# ---------------------------------------------------------------- chats / users
@resilient(default=None)
async def add_served_chat(chat_id: int, title: str = "") -> None:
    await _upsert(
        "chats",
        {"chat_id": chat_id},
        {"$set": {"title": title[:128]}, "$setOnInsert": {"added_at": time.time()}},
    )


@resilient(default=list)
async def get_served_chats() -> list[int]:
    return [doc["chat_id"] async for doc in _col("chats").find({}, {"chat_id": 1})]


@resilient(default=0)
async def count_chats() -> int:
    return await _col("chats").count_documents({})


@resilient(default=None)
async def remove_served_chat(chat_id: int) -> None:
    await _col("chats").delete_one({"chat_id": chat_id})


@resilient(default=None)
async def add_served_user(user_id: int) -> None:
    await _upsert(
        "users",
        {"user_id": user_id},
        {"$setOnInsert": {"added_at": time.time()}},
    )


@resilient(default=list)
async def get_served_users() -> list[int]:
    return [doc["user_id"] async for doc in _col("users").find({}, {"user_id": 1})]


@resilient(default=0)
async def count_users() -> int:
    return await _col("users").count_documents({})


@resilient(default=None)
async def remove_served_user(user_id: int) -> None:
    await _col("users").delete_one({"user_id": user_id})


# ---------------------------------------------------------------- assistants
@resilient(critical=True)
async def add_assistant(session_string: str, label: str, account_id: int | None = None) -> None:
    await _upsert(
        "assistants",
        {"label": label},
        {"$set": {"session_string": encrypt_session(session_string), "account_id": account_id}},
    )


@resilient(critical=True)
async def get_assistants() -> list[dict]:
    """Saved assistants with decrypted sessions. Undecryptable entries are skipped (and logged by label)."""
    out: list[dict] = []
    async for doc in _col("assistants").find({}):
        try:
            out.append(
                {
                    "label": doc["label"],
                    "session_string": decrypt_session(doc["session_string"]),
                    "account_id": doc.get("account_id"),
                }
            )
        except Exception as exc:
            log.error("Skipping saved assistant %r: %s", doc.get("label"), exc)
    return out


@resilient(critical=True)
async def remove_assistant(label: str) -> bool:
    result = await _col("assistants").delete_one({"label": label})
    return result.deleted_count > 0


# ---------------------------------------------------------------- sudoers
@resilient(critical=True)
async def add_sudo(user_id: int) -> None:
    await _upsert("sudoers", {"user_id": user_id}, {"$setOnInsert": {"added_at": time.time()}})


@resilient(critical=True)
async def remove_sudo(user_id: int) -> bool:
    result = await _col("sudoers").delete_one({"user_id": user_id})
    return result.deleted_count > 0


@resilient(default=list)
async def get_sudoers() -> list[int]:
    return [doc["user_id"] async for doc in _col("sudoers").find({}, {"user_id": 1})]


async def is_sudo(user_id: int) -> bool:
    """Owner is always sudo, even with the database down. Anyone else fails closed."""
    if user_id == config.OWNER_ID:
        return True
    return await _is_sudo_db(user_id)


@resilient(default=False)
async def _is_sudo_db(user_id: int) -> bool:
    return (await _col("sudoers").find_one({"user_id": user_id})) is not None


# ---------------------------------------------------------------- settings
def validate_setting(key: str, value: Any) -> Any:
    if key not in SETTING_CHOICES:
        raise ValueError(f"unknown setting {key!r}")
    if key == "volume":
        value = int(value)
    if value not in SETTING_CHOICES[key]:
        raise ValueError(f"invalid value {value!r} for setting {key!r}")
    return value


@resilient(default=lambda: dict(_DEFAULT_SETTINGS))
async def get_chat_settings(chat_id: int) -> dict:
    doc = await _col("settings").find_one({"chat_id": chat_id})
    merged = dict(_DEFAULT_SETTINGS)
    for key in SETTING_CHOICES:
        if doc and key in doc:
            try:
                merged[key] = validate_setting(key, doc[key])
            except (ValueError, TypeError):
                pass  # ignore corrupt value, keep default
    return merged


async def set_chat_setting(chat_id: int, key: str, value: Any) -> bool:
    """Persist one setting. Returns False if the database could not store it."""
    value = validate_setting(key, value)  # programmer errors raise ValueError
    return await _set_chat_setting(chat_id, key, value)


@resilient(default=False)
async def _set_chat_setting(chat_id: int, key: str, value: Any) -> bool:
    await _upsert("settings", {"chat_id": chat_id}, {"$set": {key: value}})
    return True
