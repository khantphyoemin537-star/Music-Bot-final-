"""
Playback orchestration: glue between core.queue (what should play), the
assistant pool (who plays it) and the UI notifier (what the chat is told).

Concurrency model
-----------------
Every state transition for a chat (start, skip, previous, stop, pause, resume,
volume, stream-end) runs under ``ChatPlayer.lock``. That removes the races of
the original code (manual skip vs. natural track end, double /play, ...).
Stream-end events are additionally debounced: an event that arrives within
STREAM_END_DEBOUNCE seconds of a track starting is ignored (late event for the
stream that was just replaced, or the duplicate audio/video event).

State consistency
-----------------
A track becomes ``current`` only after the stream really started
(``ChatPlayer.begin``). A failed start discards that track, tries the next one
(bounded by MAX_CONSECUTIVE_FAILURES) and finally leaves the call and resets
the session, so a failure can never leave phantom state behind.

The UI is reached only through ``notifier`` (set by bot.py); UI failures are
logged and never affect playback state.
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from typing import Any

import database.mongo as db
from core.assistants import pool
from core.queue import ChatPlayer, LoopMode, Track, players
from platforms.resolver import ensure_playable
from utils.errors import (
    NothingPlaying,
    PlaybackFailed,
    QueueFull,
    TrackUnavailable,
    UserError,
    classify_exception,
)

log = logging.getLogger("playback")

notifier: Any = None  # object with async hooks, see core/panel.py

STREAM_END_DEBOUNCE = 2.0
MAX_CONSECUTIVE_FAILURES = 5


@dataclass
class PlayResult:
    started: Track | None
    queued: int = 0
    rejected: int = 0  # dropped because the queue was full
    first_position: int = 0  # 1-based queue position of the first queued track
    failures: list[tuple[Track, UserError]] = field(default_factory=list)


@dataclass
class AdvanceResult:
    started: Track | None
    failures: list[tuple[Track, UserError]] = field(default_factory=list)
    ended: bool = False
    aborted: bool = False  # ended because too many consecutive tracks failed


# ---------------------------------------------------------------- helpers
async def _notify(event: str, *args: Any) -> None:
    hook = getattr(notifier, event, None)
    if hook is None:
        return
    try:
        await hook(*args)
    except Exception:
        log.exception("UI notifier hook %s failed", event)


def _classify(exc: BaseException, chat_id: int, what: str) -> UserError:
    err = classify_exception(exc)
    if type(err) is PlaybackFailed and not isinstance(exc, UserError):
        log.error("Unexpected failure while %s in chat %s: %s", what, chat_id, type(exc).__name__, exc_info=exc)
    else:
        log.info("Could not %s in chat %s: %s (%s)", what, chat_id, type(exc).__name__, err.message)
    return err


async def _ensure_settings(player: ChatPlayer) -> None:
    """Load persisted volume / loop mode once per player (retried while the DB is down)."""
    if player.settings_loaded:
        return
    settings = await db.get_chat_settings(player.chat_id)
    player.volume = int(settings.get("volume", player.volume))
    player.loop_mode = LoopMode.parse(settings.get("loop_mode"))
    player.settings_loaded = bool(db.status()["connected"])


async def _persist(chat_id: int, key: str, value: Any) -> bool:
    ok = await db.set_chat_setting(chat_id, key, value)
    if not ok:
        log.warning("Setting %s=%s for chat %s was applied but could not be saved", key, value, chat_id)
    return ok


async def _start_track(player: ChatPlayer, track: Track) -> None:
    await ensure_playable(track)  # lazy Spotify match / expired YouTube URL
    await pool.play(player.chat_id, track, volume=player.volume)
    player.begin(track)


async def _end_session(player: ChatPlayer) -> None:
    await pool.leave(player.chat_id)
    player.reset_session()


def _current_player(chat_id: int) -> ChatPlayer:
    player = players.peek(chat_id)
    if player is None or player.current is None:
        raise NothingPlaying()
    return player


async def _announce(chat_id: int, result: AdvanceResult) -> None:
    for track, err in result.failures:
        await _notify("track_failed", chat_id, track, err)
    if result.started is not None:
        await _notify("track_started", chat_id)
    elif result.ended:
        await _notify("queue_ended", chat_id, result.aborted)


# ---------------------------------------------------------------- start / enqueue
async def play_tracks(chat_id: int, tracks: list[Track]) -> PlayResult:
    """Start the first track if idle, queue the rest. Raises UserError if nothing could be started/queued."""
    if not tracks:
        raise TrackUnavailable("Nothing to play.")
    player = players.get(chat_id)
    async with player.lock:
        await _ensure_settings(player)
        pending = list(tracks)
        started: Track | None = None
        failures: list[tuple[Track, UserError]] = []

        if player.current is None:
            while pending and started is None:
                track = pending.pop(0)
                try:
                    await _start_track(player, track)
                    started = track
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    failures.append((track, _classify(exc, chat_id, "start a track")))
                    player.discard(track)
            if started is None:
                raise failures[-1][1]

        added, rejected = player.enqueue_many(pending)
        if started is None and added == 0 and rejected:
            raise QueueFull(player.max_size)
        position = len(player.queue) - added + 1 if added else 0
        return PlayResult(started, added, rejected, position, failures)


# ---------------------------------------------------------------- advancing
async def _advance_locked(player: ChatPlayer, *, natural: bool, previous: bool = False) -> AdvanceResult:
    chat_id = player.chat_id
    failures: list[tuple[Track, UserError]] = []
    candidate = player.take_previous() if previous else player.advance(natural=natural)
    attempts = 0
    while True:
        if candidate is None:
            await _end_session(player)
            return AdvanceResult(None, failures, ended=True)
        try:
            await _start_track(player, candidate)
            return AdvanceResult(candidate, failures)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            failures.append((candidate, _classify(exc, chat_id, "start the next track")))
            player.discard(candidate)
            attempts += 1
            if attempts >= MAX_CONSECUTIVE_FAILURES:
                log.error("Giving up in chat %s after %d consecutive failed tracks", chat_id, attempts)
                await _end_session(player)
                return AdvanceResult(None, failures, ended=True, aborted=True)
            candidate = player.advance(natural=False)


async def skip(chat_id: int) -> AdvanceResult:
    player = _current_player(chat_id)
    async with player.lock:
        if player.current is None:
            raise NothingPlaying()
        result = await _advance_locked(player, natural=False)
    await _announce(chat_id, result)
    return result


async def previous(chat_id: int) -> AdvanceResult:
    player = _current_player(chat_id)
    async with player.lock:
        if player.current is None:
            raise NothingPlaying()
        if not player.history:
            raise UserError("There is no previous track.")
        result = await _advance_locked(player, natural=False, previous=True)
    await _announce(chat_id, result)
    return result


async def handle_stream_end(chat_id: int) -> None:
    """py-tgcalls says the stream finished (called through the assistant pool)."""
    player = players.peek(chat_id)
    if player is None or player.current is None:
        return
    if time.monotonic() - player.started_at < STREAM_END_DEBOUNCE:
        log.debug("Ignoring stream-end for chat %s (track just started)", chat_id)
        return
    try:
        async with player.lock:
            if player.current is None or time.monotonic() - player.started_at < STREAM_END_DEBOUNCE:
                return
            result = await _advance_locked(player, natural=True)
    except asyncio.CancelledError:
        raise
    except Exception:
        log.exception("Stream-end handling failed in chat %s; resetting the session", chat_id)
        async with player.lock:
            await _end_session(player)
        await _notify("playback_error", chat_id)
        return
    await _announce(chat_id, result)


# ---------------------------------------------------------------- controls
async def stop(chat_id: int, *, require_active: bool = True) -> bool:
    """Stop playback, clear everything and leave the voice chat."""
    player = players.peek(chat_id)
    in_call = pool.assistant_for(chat_id) is not None
    if (player is None or player.current is None) and not in_call:
        if require_active:
            raise NothingPlaying()
        return False
    player = players.get(chat_id)
    async with player.lock:
        await _end_session(player)
    await _notify("stopped", chat_id)
    return True


async def pause(chat_id: int) -> bool:
    """Returns False if it was already paused."""
    player = _current_player(chat_id)
    async with player.lock:
        if player.current is None:
            raise NothingPlaying()
        if player.is_paused:
            return False
        await pool.pause(chat_id)
        player.mark_paused()
        return True


async def resume(chat_id: int) -> bool:
    """Returns False if it was not paused."""
    player = _current_player(chat_id)
    async with player.lock:
        if player.current is None:
            raise NothingPlaying()
        if not player.is_paused:
            return False
        await pool.resume(chat_id)
        player.mark_resumed()
        return True


async def set_volume(chat_id: int, volume: int) -> tuple[int, bool]:
    """Set (and persist) the volume. Returns (volume, applied_live)."""
    if not isinstance(volume, int) or not 1 <= volume <= 200:
        raise UserError("Volume must be a number from 1 to 200.")
    player = players.get(chat_id)
    applied = False
    async with player.lock:
        await _ensure_settings(player)
        if player.current is not None:
            applied = await pool.set_volume(chat_id, volume)
        player.volume = volume
    await _persist(chat_id, "volume", volume)
    return volume, applied


async def set_loop(chat_id: int, mode: LoopMode) -> LoopMode:
    player = players.get(chat_id)
    await _ensure_settings(player)
    player.loop_mode = mode
    await _persist(chat_id, "loop_mode", mode.value)
    return mode


async def cycle_loop(chat_id: int) -> LoopMode:
    player = players.get(chat_id)
    await _ensure_settings(player)
    return await set_loop(chat_id, player.loop_mode.next())


def shuffle(chat_id: int) -> bool:
    """False when there is nothing to shuffle (fewer than 2 queued tracks)."""
    player = players.peek(chat_id)
    return bool(player and player.shuffle())


def clear_queue(chat_id: int) -> int:
    player = players.peek(chat_id)
    return player.clear_queue() if player else 0


async def leave_all() -> int:
    """Emergency stop: leave every voice chat (also chats the pool knows but the queue does not)."""
    chats = set(players.active_chats()) | set(pool.active_chat_ids())
    for chat_id in chats:
        try:
            await stop(chat_id, require_active=False)
        except Exception:
            log.exception("leave_all: failed to stop chat %s", chat_id)
    return len(chats)


# ---------------------------------------------------------------- infrastructure events
async def handle_assistant_lost(chat_id: int, label: str) -> None:
    """The assistant serving this chat went away (removed / crashed / reconnecting)."""
    player = players.peek(chat_id)
    if player is None:
        return
    async with player.lock:
        had_session = player.current is not None
        player.reset_session()
    if had_session:
        await _notify("assistant_lost", chat_id, label)


async def handle_call_closed(chat_id: int, reason: str) -> None:
    """Voice chat ended, or the assistant was kicked / left."""
    player = players.peek(chat_id)
    if player is None:
        return
    async with player.lock:
        had_session = player.current is not None
        player.reset_session()
    if had_session:
        await _notify("call_closed", chat_id, reason)
