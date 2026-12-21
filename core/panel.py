"""
The "player" message: one live message per chat showing the current track with
thumbnail (when available), progress, state and the control keyboard.

``PanelManager`` doubles as the *notifier* for core.playback (track_started,
queue_ended, ...). It is the only place that creates/edits/deletes player
messages, so the rules are in one spot:

  * a new track -> the old player message is deleted and a new one is sent
    (a text message cannot become a photo message);
  * state changes (pause, loop, volume, shuffle) -> the same message is edited;
  * the queue / volume screens replace the player card inside the same message;
    the periodic progress refresh only touches the message while it shows the
    player card;
  * when playback ends the message is replaced by a short final line.

Everything is best-effort: a Telegram error here is logged and never touches
playback state.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import Any

import config
from core.queue import players
from utils import keyboards, ui
from utils.compat import html_mode, is_message_gone, is_not_modified, no_preview, with_flood_wait
from utils.errors import UserError, flood_wait_seconds

log = logging.getLogger("panel")


@dataclass
class PanelRef:
    message_id: int
    is_media: bool
    view: str = "player"  # player | queue | volume


class PanelManager:
    def __init__(self) -> None:
        self.bot: Any = None
        self._panels: dict[int, PanelRef] = {}
        self._locks: dict[int, asyncio.Lock] = {}
        self._task: asyncio.Task | None = None

    # ---------------------------------------------------------------- lifecycle
    def bind(self, bot: Any) -> None:
        self.bot = bot

    def start(self) -> None:
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._housekeeping_loop(), name="panel-housekeeping")

    async def stop(self) -> None:
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

    def _lock(self, chat_id: int) -> asyncio.Lock:
        lock = self._locks.get(chat_id)
        if lock is None:
            lock = self._locks[chat_id] = asyncio.Lock()
        return lock

    # ---------------------------------------------------------------- queries
    def is_current(self, chat_id: int, message_id: int) -> bool:
        ref = self._panels.get(chat_id)
        return ref is not None and ref.message_id == message_id

    def set_view(self, chat_id: int, view: str) -> None:
        ref = self._panels.get(chat_id)
        if ref is not None:
            ref.view = view

    def adopt(self, chat_id: int, message_id: int, is_media: bool) -> None:
        """Register an existing message as the chat's panel (used after a bot restart-free edit)."""
        self._panels[chat_id] = PanelRef(message_id, is_media)

    # ---------------------------------------------------------------- send / edit
    def _render_player(self, chat_id: int) -> tuple[str, Any] | None:
        player = players.peek(chat_id)
        if player is None or player.current is None:
            return None
        text = ui.player_card(player, player.current)
        markup = keyboards.player_keyboard(chat_id, player.is_paused, player.loop_mode, player.volume)
        return text, markup

    async def _delete_old(self, chat_id: int) -> None:
        ref = self._panels.pop(chat_id, None)
        if ref is None:
            return
        try:
            await self.bot.delete_messages(chat_id, ref.message_id)
        except Exception as exc:
            log.debug("Could not delete old player message in %s: %s", chat_id, type(exc).__name__)

    async def show(self, chat_id: int) -> None:
        """Send a fresh player message for the current track."""
        async with self._lock(chat_id):
            rendered = self._render_player(chat_id)
            if rendered is None or self.bot is None:
                return
            text, markup = rendered
            await self._delete_old(chat_id)
            player = players.peek(chat_id)
            thumbnail = player.current.thumbnail if player and player.current else None

            message, is_media = None, False
            if thumbnail:
                try:
                    message = await with_flood_wait(
                        lambda: self.bot.send_photo(
                            chat_id, thumbnail, caption=text, parse_mode=html_mode(), reply_markup=markup
                        )
                    )
                    is_media = True
                except Exception as exc:  # Telegram can't fetch the image, caption too long, ...
                    log.info("Thumbnail send failed in %s (%s); falling back to text", chat_id, type(exc).__name__)
            if message is None:
                message = await with_flood_wait(
                    lambda: self.bot.send_message(
                        chat_id, text, parse_mode=html_mode(), reply_markup=markup, **no_preview()
                    )
                )
            self._panels[chat_id] = PanelRef(message.id, is_media)

    async def _edit(self, chat_id: int, text: str, markup: Any, view: str) -> bool:
        ref = self._panels.get(chat_id)
        if ref is None or self.bot is None:
            return False
        try:
            if ref.is_media:
                await with_flood_wait(
                    lambda: self.bot.edit_message_caption(
                        chat_id, ref.message_id, text, parse_mode=html_mode(), reply_markup=markup
                    ),
                    retries=0,
                )
            else:
                await with_flood_wait(
                    lambda: self.bot.edit_message_text(
                        chat_id, ref.message_id, text, parse_mode=html_mode(), reply_markup=markup, **no_preview()
                    ),
                    retries=0,
                )
        except Exception as exc:
            if is_not_modified(exc):
                ref.view = view
                return True
            if is_message_gone(exc):
                self._panels.pop(chat_id, None)
                return False
            if flood_wait_seconds(exc) is not None:
                log.debug("Panel edit skipped in %s: FloodWait", chat_id)
                return False
            log.warning("Panel edit failed in %s: %s", chat_id, type(exc).__name__)
            return False
        ref.view = view
        return True

    async def refresh(self, chat_id: int) -> None:
        """Re-render the player card in place (state changed, or progress tick)."""
        async with self._lock(chat_id):
            rendered = self._render_player(chat_id)
            if rendered is None:
                return
            await self._edit(chat_id, rendered[0], rendered[1], "player")

    async def show_queue(self, chat_id: int, page: int) -> tuple[int, int]:
        """Replace the player card with the queue screen. Returns (page, pages)."""
        async with self._lock(chat_id):
            player = players.peek(chat_id)
            if player is None or player.current is None:
                return 0, 1
            text, page, pages = ui.queue_view(player, page)
            await self._edit(chat_id, text, keyboards.queue_keyboard(chat_id, page, pages, True), "queue")
            return page, pages

    async def show_volume(self, chat_id: int) -> None:
        async with self._lock(chat_id):
            player = players.peek(chat_id)
            if player is None or player.current is None:
                return
            await self._edit(
                chat_id, ui.volume_panel(player), keyboards.volume_keyboard(chat_id, player.volume), "volume"
            )

    async def retire(self, chat_id: int, text: str) -> None:
        """Replace the player message with a final line (no keyboard); fall back to sending it."""
        async with self._lock(chat_id):
            ref = self._panels.get(chat_id)
            if ref is not None and await self._edit(chat_id, text, None, "player"):
                self._panels.pop(chat_id, None)
                return
            self._panels.pop(chat_id, None)
            await self._say(chat_id, text)

    async def _say(self, chat_id: int, text: str) -> None:
        if self.bot is None:
            return
        await with_flood_wait(
            lambda: self.bot.send_message(chat_id, text, parse_mode=html_mode(), **no_preview())
        )

    # ---------------------------------------------------------------- notifier hooks (core.playback)
    async def track_started(self, chat_id: int) -> None:
        await self.show(chat_id)

    async def track_failed(self, chat_id: int, track: Any, error: UserError) -> None:
        await self._say(chat_id, ui.track_failed(track, error.message))

    async def queue_ended(self, chat_id: int, aborted: bool = False) -> None:
        await self.retire(chat_id, ui.queue_finished(aborted))

    async def stopped(self, chat_id: int) -> None:
        await self.retire(chat_id, ui.stopped())

    async def assistant_lost(self, chat_id: int, label: str) -> None:
        await self.retire(chat_id, ui.assistant_lost(label))

    async def call_closed(self, chat_id: int, reason: str) -> None:
        await self.retire(chat_id, ui.call_closed())

    async def playback_error(self, chat_id: int) -> None:
        await self.retire(chat_id, ui.warning("Playback hit an unexpected error and was reset. Use /play to start again."))

    # ---------------------------------------------------------------- housekeeping
    async def _housekeeping_loop(self) -> None:
        interval = config.PROGRESS_UPDATE_SECONDS or 600
        while True:
            await asyncio.sleep(interval)
            if config.PROGRESS_UPDATE_SECONDS:
                for chat_id, ref in list(self._panels.items()):
                    player = players.peek(chat_id)
                    if (
                        ref.view == "player"
                        and player is not None
                        and player.current is not None
                        and not player.is_paused
                        and player.current.duration
                    ):
                        try:
                            await self.refresh(chat_id)
                        except Exception as exc:
                            log.debug("Progress refresh failed in %s: %s", chat_id, type(exc).__name__)
                        await asyncio.sleep(0.3)  # spread edits out; Telegram limits edits per chat
            dropped = players.gc()
            for chat_id in [c for c in self._locks if c not in self._panels and players.peek(c) is None]:
                self._locks.pop(chat_id, None)
            if dropped:
                log.debug("Dropped %d idle player(s)", dropped)


panel = PanelManager()
