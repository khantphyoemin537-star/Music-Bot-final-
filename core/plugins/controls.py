"""
Playback controls: text commands (/pause /resume /skip /previous /stop) and the
inline-button callbacks of the player message. Both go through core.playback, so
a button and its command behave identically.
"""

from __future__ import annotations

import logging

from pyrogram import Client, filters
from pyrogram.types import CallbackQuery, Message

from core import playback
from core.panel import panel
from core.queue import players
from utils import keyboards, ui
from utils.compat import edit, reply, safe_delete
from utils.decorators import can_control_message, can_control_playback, group_only
from utils.errors import NotAllowed
from utils.replies import explain, report

log = logging.getLogger("controls")


# ---------------------------------------------------------------- text commands
async def _authorized(client: Client, message: Message) -> bool:
    if await can_control_message(client, message):
        return True
    await reply(message, ui.error(NotAllowed().message))
    return False


@Client.on_message(filters.command("pause") & group_only)
async def pause_cmd(client: Client, message: Message):
    if not await _authorized(client, message):
        return
    try:
        changed = await playback.pause(message.chat.id)
    except Exception as exc:
        await report(message, exc, "pausing")
        return
    if changed:
        await panel.refresh(message.chat.id)
    await reply(message, ui.success("Paused." if changed else "Already paused."))


@Client.on_message(filters.command("resume") & group_only)
async def resume_cmd(client: Client, message: Message):
    if not await _authorized(client, message):
        return
    try:
        changed = await playback.resume(message.chat.id)
    except Exception as exc:
        await report(message, exc, "resuming")
        return
    if changed:
        await panel.refresh(message.chat.id)
    await reply(message, ui.success("Resumed." if changed else "Already playing."))


@Client.on_message(filters.command(["skip", "next"]) & group_only)
async def skip_cmd(client: Client, message: Message):
    if not await _authorized(client, message):
        return
    try:
        await playback.skip(message.chat.id)  # the notifier posts the new player / end message
    except Exception as exc:
        await report(message, exc, "skipping")


@Client.on_message(filters.command(["previous", "prev", "back"]) & group_only)
async def previous_cmd(client: Client, message: Message):
    if not await _authorized(client, message):
        return
    try:
        await playback.previous(message.chat.id)
    except Exception as exc:
        await report(message, exc, "going to the previous track")


@Client.on_message(filters.command(["stop", "end"]) & group_only)
async def stop_cmd(client: Client, message: Message):
    if not await _authorized(client, message):
        return
    try:
        await playback.stop(message.chat.id)  # the notifier posts the "stopped" line
    except Exception as exc:
        await report(message, exc, "stopping")


# ---------------------------------------------------------------- inline buttons
_READ_ONLY = {"queue", "ppage", "qpage", "back"}
_PANEL_ACTIONS = {
    "pause", "resume", "prev", "skip", "stop", "loop", "shuffle", "queue", "volume",
    "volup", "voldn", "volset", "ppage", "back",
}


async def _remove_keyboard(message) -> None:
    try:
        await message.edit_reply_markup(None)
    except Exception as exc:
        log.debug("Could not remove stale keyboard: %s", type(exc).__name__)


@Client.on_callback_query(filters.regex(r"^ctrl:(\w+):(-?\d+)(?::(\d+))?$"))
async def controls_cb(client: Client, query: CallbackQuery):
    match = query.matches[0]
    action, chat_id = match.group(1), int(match.group(2))
    arg = int(match.group(3)) if match.group(3) is not None else None
    message = query.message

    async def answer(text: str = "", alert: bool = False) -> None:
        try:
            await query.answer(text[:200], show_alert=alert)
        except Exception as exc:  # the callback expired while we were working
            log.debug("Could not answer callback: %s", type(exc).__name__)

    if message is None or message.chat is None or message.chat.id != chat_id:
        await answer("This button is no longer valid.", True)
        return

    if action not in _READ_ONLY or action == "close":
        if not await can_control_playback(client, chat_id, query.from_user.id):
            await answer(NotAllowed().message, True)
            return

    if action == "close":
        await safe_delete(message)
        await answer()
        return

    player = players.peek(chat_id)
    if action in _PANEL_ACTIONS or action == "qpage":
        if player is None or player.current is None:
            await answer("Nothing is playing right now.", True)
            await _remove_keyboard(message)
            return
    if action in _PANEL_ACTIONS and not panel.is_current(chat_id, message.id):
        await answer("This player is outdated. Use the newest one.", True)
        await _remove_keyboard(message)
        return

    try:
        if action == "pause":
            changed = await playback.pause(chat_id)
            await panel.refresh(chat_id)
            await answer("Paused" if changed else "Already paused")
        elif action == "resume":
            changed = await playback.resume(chat_id)
            await panel.refresh(chat_id)
            await answer("Resumed" if changed else "Already playing")
        elif action == "prev":
            await playback.previous(chat_id)
            await answer("Previous track")
        elif action == "skip":
            await playback.skip(chat_id)
            await answer("Skipped")
        elif action == "stop":
            await playback.stop(chat_id)
            await answer("Stopped")
        elif action == "loop":
            mode = await playback.cycle_loop(chat_id)
            await panel.refresh(chat_id)
            await answer(f"Loop: {mode.label}")
        elif action == "shuffle":
            done = playback.shuffle(chat_id)
            await panel.refresh(chat_id)
            await answer("Queue shuffled" if done else "Need at least 2 queued tracks to shuffle")
        elif action in ("queue", "ppage"):
            await panel.show_queue(chat_id, arg or 0)
            await answer()
        elif action == "volume":
            await panel.show_volume(chat_id)
            await answer()
        elif action in ("volup", "voldn", "volset"):
            if action == "volset":
                target = arg or 100
            else:
                step = keyboards.VOLUME_STEP if action == "volup" else -keyboards.VOLUME_STEP
                target = max(1, min(200, player.volume + step))
            volume, applied = await playback.set_volume(chat_id, target)
            await panel.show_volume(chat_id)
            await answer(f"Volume {volume}%" if applied else f"Volume {volume}% (saved; couldn't apply live)")
        elif action == "back":
            panel.set_view(chat_id, "player")
            await panel.refresh(chat_id)
            await answer()
        elif action == "qpage":
            text, page, pages = ui.queue_view(player, arg or 0)
            await edit(message, text, keyboards.queue_keyboard(chat_id, page, pages, False))
            await answer()
        else:
            await answer()
    except Exception as exc:
        err = explain(exc, f"handling the '{action}' button")
        await answer(err.message, True)
