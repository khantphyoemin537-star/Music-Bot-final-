"""
In-memory per-chat player state: queue, history, loop mode, volume, timing.

This module is pure state (no Telegram, no I/O besides deleting downloaded
files) so it can be unit-tested in isolation. All *mutation that spans an
await* (starting a stream, leaving a call) happens in core/playback.py under
``ChatPlayer.lock``; the methods here are synchronous and atomic.

Loop semantics
--------------
* OFF    - play the queue once.
* SINGLE - when a track ends *naturally* it is replayed. A manual Skip always
           moves on (the loop mode itself is kept).
* QUEUE  - a track that finishes or is skipped goes to the back of the queue.

State is per-process. Queues are lost on restart (documented); volume and loop
mode are persisted in MongoDB (see database/mongo.py) and restored lazily.
"""

from __future__ import annotations

import asyncio
import logging
import os
import random
import time
import uuid
from collections import deque
from dataclasses import dataclass, field
from enum import Enum

import config
from utils.errors import QueueFull

log = logging.getLogger("queue")

HISTORY_SIZE = 10


class LoopMode(str, Enum):
    OFF = "off"
    SINGLE = "single"
    QUEUE = "queue"

    @classmethod
    def parse(cls, value: str | None) -> "LoopMode":
        try:
            return cls((value or "off").lower())
        except ValueError:
            return cls.OFF

    def next(self) -> "LoopMode":
        return {LoopMode.OFF: LoopMode.SINGLE, LoopMode.SINGLE: LoopMode.QUEUE, LoopMode.QUEUE: LoopMode.OFF}[self]

    @property
    def label(self) -> str:
        return {"off": "Off", "single": "Track", "queue": "Queue"}[self.value]


@dataclass(eq=False)
class Track:
    title: str
    duration: int  # seconds, 0 if unknown (e.g. live stream)
    requested_by: str  # plain display name (escaped when rendered)
    requested_by_id: int
    source: str = ""  # playable URL / local path; "" until resolved (lazy tracks)
    thumbnail: str | None = None
    webpage_url: str | None = None
    platform: str = "youtube"  # youtube | spotify | direct | telegram
    is_video: bool = False
    headers: dict = field(default_factory=dict)
    artist: str = ""
    query: str | None = None  # search query used to resolve lazily (Spotify)
    resolved_at: float = 0.0  # wall-clock time the source was resolved
    local_path: str | None = None  # downloaded file, deleted by cleanup()
    uid: str = field(default_factory=lambda: uuid.uuid4().hex[:10])

    def needs_resolution(self, ttl: int | None = None) -> bool:
        if not self.source:
            return True
        if self.platform in ("youtube", "spotify") and self.resolved_at:
            return (time.time() - self.resolved_at) > (config.STREAM_URL_TTL if ttl is None else ttl)
        return False

    def cleanup(self) -> None:
        """Delete the downloaded file (Telegram uploads), if any."""
        path, self.local_path = self.local_path, None
        if not path:
            return
        try:
            real = os.path.realpath(path)
            root = os.path.realpath(config.DOWNLOAD_DIR)
            if real.startswith(root + os.sep) and os.path.isfile(real):
                os.remove(real)
        except OSError as exc:
            log.warning("Could not delete %s: %s", path, exc)


class ChatPlayer:
    """Queue + playback state for a single chat."""

    def __init__(self, chat_id: int = 0, max_size: int | None = None) -> None:
        self.chat_id = chat_id
        self.max_size = max_size or config.MAX_QUEUE_SIZE
        self.queue: deque[Track] = deque()
        self.history: deque[Track] = deque()
        self.current: Track | None = None
        self.loop_mode: LoopMode = LoopMode.parse(config.DEFAULT_LOOP_MODE)
        self.volume: int = config.DEFAULT_VOLUME
        self.is_paused: bool = False
        self.settings_loaded: bool = False

        self.lock = asyncio.Lock()  # serialises every state transition for this chat

        self.started_at: float = 0.0  # monotonic
        self._paused_at: float | None = None
        self._paused_total: float = 0.0
        self.last_active: float = time.monotonic()

    # ------------------------------------------------------------ queue ops
    def enqueue(self, track: Track) -> int:
        """Append ``track``; returns its 1-based position. Raises QueueFull."""
        if len(self.queue) >= self.max_size:
            raise QueueFull(self.max_size)
        self.queue.append(track)
        self.last_active = time.monotonic()
        return len(self.queue)

    def enqueue_many(self, tracks: list[Track]) -> tuple[int, int]:
        """Add as many as fit. Returns (added, rejected_because_full)."""
        added = 0
        for track in tracks:
            try:
                self.enqueue(track)
                added += 1
            except QueueFull:
                break
        return added, len(tracks) - added

    def begin(self, track: Track) -> None:
        """Mark ``track`` as the one now streaming (call only after a successful start)."""
        self.current = track
        self.mark_started()

    def advance(self, *, natural: bool) -> Track | None:
        """
        Retire the current track and return the next one to start (or None).

        The returned track is NOT current yet; the caller makes it current with
        ``begin()`` only after the stream really started, so a failed start can
        never leave phantom state behind.
        """
        cur, self.current = self.current, None
        self.is_paused = False
        self._paused_at = None
        if cur is not None:
            if natural and self.loop_mode is LoopMode.SINGLE:
                return cur  # replay
            if self.loop_mode is LoopMode.QUEUE:
                self.queue.append(cur)
            self._push_history(cur)
        return self.queue.popleft() if self.queue else None

    def take_previous(self) -> Track | None:
        """Step back one track. The interrupted track is replayed right after."""
        if not self.history:
            return None
        prev = self.history.pop()
        self._remove_identity(self.queue, prev)  # QUEUE loop leaves a copy at the tail
        cur, self.current = self.current, None
        self.is_paused = False
        self._paused_at = None
        if cur is not None:
            self.queue.appendleft(cur)
        return prev

    def discard(self, track: Track) -> None:
        """Forget a track that failed to start."""
        self._remove_identity(self.queue, track)
        self._remove_identity(self.history, track)
        self._release(track)

    def shuffle(self) -> bool:
        if len(self.queue) < 2:
            return False
        items = list(self.queue)
        random.shuffle(items)
        self.queue = deque(items)
        return True

    def clear_queue(self) -> int:
        removed = list(self.queue)
        self.queue.clear()
        for track in removed:
            self._release(track)
        return len(removed)

    def remove_at(self, position: int) -> Track | None:
        """1-indexed removal, matching what /queue shows."""
        idx = position - 1
        if 0 <= idx < len(self.queue):
            items = list(self.queue)
            removed = items.pop(idx)
            self.queue = deque(items)
            self._release(removed)
            return removed
        return None

    def reset_session(self) -> None:
        """Playback ended or was stopped: drop queue/history/current (settings stay)."""
        everything = [t for t in (self.current, *self.queue, *self.history) if t is not None]
        self.queue.clear()
        self.history.clear()
        self.current = None
        self.is_paused = False
        self._paused_at = None
        self._paused_total = 0.0
        seen: set[str] = set()
        for track in everything:
            if track.uid not in seen:
                seen.add(track.uid)
                track.cleanup()

    def upcoming(self, limit: int = 10, offset: int = 0) -> list[Track]:
        return list(self.queue)[offset : offset + limit]

    # ------------------------------------------------------------ timing
    def mark_started(self) -> None:
        now = time.monotonic()
        self.started_at = now
        self._paused_at = None
        self._paused_total = 0.0
        self.is_paused = False
        self.last_active = now

    def mark_paused(self) -> None:
        if not self.is_paused:
            self.is_paused = True
            self._paused_at = time.monotonic()

    def mark_resumed(self) -> None:
        if self.is_paused:
            if self._paused_at is not None:
                self._paused_total += time.monotonic() - self._paused_at
            self.is_paused = False
            self._paused_at = None
        self.last_active = time.monotonic()

    def elapsed(self) -> int:
        """Seconds of the current track already played (pause-aware)."""
        if self.current is None:
            return 0
        reference = self._paused_at if self._paused_at is not None else time.monotonic()
        value = max(0.0, reference - self.started_at - self._paused_total)
        if self.current.duration:
            value = min(value, float(self.current.duration))
        return int(value)

    # ------------------------------------------------------------ internals
    def _push_history(self, track: Track) -> None:
        if self.history and self.history[-1] is track:
            return
        self.history.append(track)
        while len(self.history) > HISTORY_SIZE:
            self._release(self.history.popleft())

    def _referenced(self, track: Track) -> bool:
        return (
            self.current is track
            or any(t is track for t in self.queue)
            or any(t is track for t in self.history)
        )

    def _release(self, track: Track) -> None:
        if not self._referenced(track):
            track.cleanup()

    @staticmethod
    def _remove_identity(container: deque, track: Track) -> None:
        for item in reversed(container):  # newest copy first
            if item is track:
                container.remove(item)
                return

    @property
    def is_idle(self) -> bool:
        return self.current is None and not self.queue and not self.lock.locked()


class PlayerRegistry:
    """chat_id -> ChatPlayer, created lazily."""

    def __init__(self) -> None:
        self._players: dict[int, ChatPlayer] = {}

    def get(self, chat_id: int) -> ChatPlayer:
        player = self._players.get(chat_id)
        if player is None:
            player = self._players[chat_id] = ChatPlayer(chat_id)
        return player

    def peek(self, chat_id: int) -> ChatPlayer | None:
        return self._players.get(chat_id)

    def drop(self, chat_id: int) -> None:
        self._players.pop(chat_id, None)

    def active_chats(self) -> list[int]:
        return [cid for cid, p in self._players.items() if p.current is not None]

    def all(self) -> list[ChatPlayer]:
        return list(self._players.values())

    def gc(self, idle_seconds: float = 3600.0) -> int:
        """Drop idle players (settings live in MongoDB, so nothing is lost)."""
        now = time.monotonic()
        stale = [
            cid
            for cid, p in self._players.items()
            if p.is_idle and (now - p.last_active) > idle_seconds
        ]
        for cid in stale:
            del self._players[cid]
        return len(stale)


players = PlayerRegistry()
