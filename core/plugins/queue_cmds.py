from __future__ import annotations

from pyrogram import Client, filters
from pyrogram.types import Message

import database.mongo as db
from core import playback
from core.panel import panel
from core.queue import LoopMode, players
from utils import keyboards, ui
from utils.compat import command_args, is_anonymous_admin, reply
from utils.decorators import can_control_message, group_only, is_chat_admin
from utils.errors import NotAllowed
from utils.replies import report


async def _authorized(client: Client, message: Message) -> bool:
    if await can_control_message(client, message):
        return True
    await reply(message, ui.error(NotAllowed().message))
    return False


@Client.on_message(filters.command("queue") & group_only)
async def queue_cmd(_, message: Message):
    player = players.peek(message.chat.id)
    if player is None or player.current is None:
        await reply(message, ui.empty_queue())
        return
    text, page, pages = ui.queue_view(player, 0)
    await reply(message, text, keyboards.queue_keyboard(message.chat.id, page, pages, False))


@Client.on_message(filters.command("shuffle") & group_only)
async def shuffle_cmd(client: Client, message: Message):
    if not await _authorized(client, message):
        return
    if playback.shuffle(message.chat.id):
        await panel.refresh(message.chat.id)
        await reply(message, ui.success("Queue shuffled."))
    else:
        await reply(message, ui.warning("Nothing to shuffle: I need at least two queued tracks."))


@Client.on_message(filters.command("loop") & group_only)
async def loop_cmd(client: Client, message: Message):
    if not await _authorized(client, message):
        return
    args = command_args(message)
    try:
        if not args:
            mode = await playback.cycle_loop(message.chat.id)
        else:
            choice = args[0].strip().lower()
            if choice not in ("off", "single", "queue"):
                await reply(message, ui.warning("Usage: /loop off | single | queue  (or just /loop to cycle)"))
                return
            mode = await playback.set_loop(message.chat.id, LoopMode(choice))
    except Exception as exc:
        await report(message, exc, "changing the loop mode")
        return
    await panel.refresh(message.chat.id)
    await reply(message, ui.success(f"Loop mode: {mode.label}."))


@Client.on_message(filters.command("volume") & group_only)
async def volume_cmd(client: Client, message: Message):
    args = command_args(message)
    if not args:
        player = players.get(message.chat.id)
        await reply(message, ui.info(f"Volume is {player.volume}%. Change it with /volume 1-200."))
        return
    if not await _authorized(client, message):
        return
    raw = args[0].strip().rstrip("%")
    if not raw.isdigit() or not 1 <= int(raw) <= 200:
        await reply(message, ui.warning("Usage: /volume 1-200"))
        return
    try:
        volume, applied = await playback.set_volume(message.chat.id, int(raw))
    except Exception as exc:
        await report(message, exc, "changing the volume")
        return
    await panel.refresh(message.chat.id)
    if applied:
        await reply(message, ui.success(f"Volume set to {volume}%."))
    else:
        await reply(message, ui.success(f"Volume saved at {volume}%; it applies to the next track you play."))


@Client.on_message(filters.command(["clearqueue", "cq"]) & group_only)
async def clear_queue_cmd(client: Client, message: Message):
    if not await _authorized(client, message):
        return
    removed = playback.clear_queue(message.chat.id)
    await panel.refresh(message.chat.id)
    if removed:
        await reply(message, ui.success(f"Cleared {removed} queued track{'s' if removed != 1 else ''}. The current track keeps playing."))
    else:
        await reply(message, ui.info("The queue was already empty."))


_PLAY_MODE_ALIASES = {
    "everyone": "everyone", "all": "everyone", "member": "everyone", "members": "everyone",
    "admin": "admin_only", "admins": "admin_only", "admin_only": "admin_only",
}


async def _can_manage_chat(client: Client, message: Message) -> bool:
    """Changing who may control playback requires a real admin or sudo - never 'everyone' mode itself."""
    if is_anonymous_admin(message):
        return True
    user = message.from_user
    if user is None:
        return False
    return await db.is_sudo(user.id) or await is_chat_admin(client, message.chat.id, user.id)


@Client.on_message(filters.command("setplaymode") & group_only)
async def set_play_mode_cmd(client: Client, message: Message):
    if not await _can_manage_chat(client, message):
        await reply(message, ui.error("Only chat admins can change this."))
        return
    args = command_args(message)
    choice = args[0].strip().lower() if args else ""
    if choice not in _PLAY_MODE_ALIASES:
        current = (await db.get_chat_settings(message.chat.id))["play_mode"]
        label = "everyone" if current == "everyone" else "admins only"
        await reply(message, ui.info(f"Playback controls: {label}. Use /setplaymode everyone or /setplaymode admin."))
        return
    resolved = _PLAY_MODE_ALIASES[choice]
    if not await db.set_chat_setting(message.chat.id, "play_mode", resolved):
        await reply(message, ui.error("I couldn't save that setting (database unavailable). Nothing was changed."))
        return
    if resolved == "everyone":
        await reply(message, ui.success("Everyone in this group can now use pause, skip, stop, shuffle, loop and volume."))
    else:
        await reply(message, ui.success("Playback controls are back to admins only."))
