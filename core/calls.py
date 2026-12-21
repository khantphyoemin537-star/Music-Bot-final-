"""
The ONLY module that talks to py-tgcalls.

py-tgcalls has renamed methods and event APIs between releases, and this code
could not be verified against a live installation when it was written. To fail
loudly (at startup, not on the first button press) and to survive version
differences, this adapter

  * resolves each operation to a real method on the installed ``PyTgCalls``
    class once, from a list of known candidate names, and raises
    ``CallApiError`` listing what is missing;
  * subscribes to stream-end / chat-closed events through whichever of the
    known mechanisms exists (``on_update`` in 2.x, ``on_stream_end`` in 1.x),
    recognising update classes by *name* so no event-type import is needed;
  * exposes ``inspect_api()`` so ``scripts/verify_env.py`` can print exactly what
    the installed version offers.

Nothing here invents an API: every name below is a documented py-tgcalls name
from some release; the adapter just picks the one that exists.
"""

from __future__ import annotations

import asyncio
import inspect
import logging
from typing import Any, Awaitable, Callable

import config
from utils.errors import CallApiError, is_benign_leave_error

log = logging.getLogger("calls")

# operation -> candidate method names (first existing wins)
_OPERATIONS: dict[str, tuple[str, ...]] = {
    "play": ("play",),
    "pause": ("pause", "pause_stream"),
    "resume": ("resume", "resume_stream"),
    "volume": ("change_volume_call", "change_volume", "set_volume"),
    "leave": ("leave_call", "leave_group_call", "leave"),
}
_REQUIRED = ("play", "pause", "resume", "leave")  # volume is optional (degrades gracefully)

_STREAM_END_NAMES = ("StreamEnded", "StreamAudioEnded", "StreamVideoEnded")
_CLOSED_STATUS_WORDS = ("KICKED", "LEFT_GROUP", "CLOSED_VOICE_CHAT", "DISCARDED_CALL", "BANNED")

_QUALITY_ATTRS = {"low": "LOW", "medium": "MEDIUM", "high": "HIGH", "studio": "STUDIO"}


def _import_pytgcalls():
    try:
        from pytgcalls import PyTgCalls
        from pytgcalls.types import AudioQuality, MediaStream, VideoQuality
    except ImportError as exc:  # pragma: no cover - environment problem
        raise CallApiError(
            f"py-tgcalls could not be imported ({exc}). Install requirements.txt and run "
            "scripts/verify_env.py."
        ) from exc
    return PyTgCalls, AudioQuality, MediaStream, VideoQuality


def inspect_api() -> dict[str, Any]:
    """Describe the installed py-tgcalls (for verify_env.py and startup logs)."""
    PyTgCalls, AudioQuality, MediaStream, VideoQuality = _import_pytgcalls()
    resolved = {
        op: next((n for n in names if hasattr(PyTgCalls, n)), None) for op, names in _OPERATIONS.items()
    }
    try:
        media_params = list(inspect.signature(MediaStream.__init__).parameters)[1:]
    except (TypeError, ValueError):
        media_params = []
    return {
        "operations": resolved,
        "missing_required": [op for op in _REQUIRED if resolved.get(op) is None],
        "event_mechanism": (
            "on_update" if hasattr(PyTgCalls, "on_update")
            else "on_stream_end" if hasattr(PyTgCalls, "on_stream_end") else None
        ),
        "media_stream_params": media_params,
        "audio_quality_members": [q for q in _QUALITY_ATTRS.values() if hasattr(AudioQuality, q)],
        "has_flags_ignore": hasattr(getattr(MediaStream, "Flags", None), "IGNORE"),
        "has_sd_480p": hasattr(VideoQuality, "SD_480p"),
    }


class CallAdapter:
    """One PyTgCalls instance bound to one assistant Client."""

    def __init__(self, client: Any) -> None:
        PyTgCalls, self._AudioQuality, self._MediaStream, self._VideoQuality = _import_pytgcalls()
        self.raw = PyTgCalls(client)
        self._ops: dict[str, Callable[..., Any] | None] = {}
        for op, names in _OPERATIONS.items():
            self._ops[op] = next((getattr(self.raw, n) for n in names if hasattr(self.raw, n)), None)
        missing = [op for op in _REQUIRED if self._ops[op] is None]
        if missing:
            raise CallApiError(
                f"The installed py-tgcalls lacks required operations: {', '.join(missing)}. "
                "Run scripts/verify_env.py and check the py-tgcalls version."
            )

    # ------------------------------------------------------------ events
    def subscribe(
        self,
        on_stream_end: Callable[[int], Awaitable[None]],
        on_chat_closed: Callable[[int, str], Awaitable[None]],
    ) -> None:
        """Register event callbacks. Must be called before ``start()``."""

        async def dispatch(update: Any) -> None:
            chat_id = getattr(update, "chat_id", None)
            if chat_id is None:
                return
            kind = type(update).__name__
            try:
                if kind in _STREAM_END_NAMES:
                    await on_stream_end(chat_id)
                elif kind == "ChatUpdate":
                    status = str(getattr(update, "status", "")).upper()
                    if any(word in status for word in _CLOSED_STATUS_WORDS):
                        await on_chat_closed(chat_id, status)
            except Exception:
                log.exception("Unhandled error in call event handler (%s, chat %s)", kind, chat_id)

        if hasattr(self.raw, "on_update"):

            @self.raw.on_update()
            async def _on_update(_client, update):  # pragma: no cover - needs real library
                await dispatch(update)

        elif hasattr(self.raw, "on_stream_end"):

            @self.raw.on_stream_end()
            async def _on_stream_end(_client, update):  # pragma: no cover - needs real library
                await dispatch(update)

        else:
            raise CallApiError(
                "The installed py-tgcalls offers neither on_update nor on_stream_end; "
                "tracks would never advance. Run scripts/verify_env.py."
            )

    # ------------------------------------------------------------ lifecycle
    async def start(self) -> None:
        result = self.raw.start()
        if inspect.isawaitable(result):
            await result

    # ------------------------------------------------------------ operations
    async def _call(self, op: str, *args: Any, timeout: float | None = None) -> Any:
        method = self._ops[op]
        if method is None:
            return None  # optional operation (volume) not offered by this version
        result = method(*args)
        if inspect.isawaitable(result):
            if timeout:
                return await asyncio.wait_for(result, timeout)
            return await result
        return result

    def build_stream(self, track: Any) -> Any:
        MediaStream, AudioQuality, VideoQuality = self._MediaStream, self._AudioQuality, self._VideoQuality
        attr = _QUALITY_ATTRS.get(config.DEFAULT_AUDIO_QUALITY, "HIGH")
        quality = getattr(AudioQuality, attr, getattr(AudioQuality, "HIGH", None))
        kwargs: dict[str, Any] = {}
        if quality is not None:
            kwargs["audio_parameters"] = quality
        if track.is_video:
            video_q = getattr(VideoQuality, "SD_480p", getattr(VideoQuality, "HD_720p", None))
            if video_q is not None:
                kwargs["video_parameters"] = video_q
        else:
            kwargs["video_flags"] = MediaStream.Flags.IGNORE
        if track.headers:
            kwargs["headers"] = track.headers
        return MediaStream(track.source, **kwargs)

    async def play(self, chat_id: int, track: Any) -> None:
        stream = self.build_stream(track)
        await self._call("play", chat_id, stream, timeout=config.PLAY_TIMEOUT)

    async def pause(self, chat_id: int) -> None:
        await self._call("pause", chat_id, timeout=15)

    async def resume(self, chat_id: int) -> None:
        await self._call("resume", chat_id, timeout=15)

    async def set_volume(self, chat_id: int, volume: int) -> bool:
        """Returns False when the installed version has no volume control."""
        if self._ops["volume"] is None:
            return False
        await self._call("volume", chat_id, volume, timeout=15)
        return True

    async def leave(self, chat_id: int) -> None:
        """Leave the call. 'Not in a call' is not an error; anything else propagates."""
        try:
            await self._call("leave", chat_id, timeout=20)
        except Exception as exc:
            if is_benign_leave_error(exc):
                return
            raise
