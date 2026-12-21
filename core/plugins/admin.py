"""Owner / sudo administration. Every handler is guarded by ``sudo_only`` or the owner filter."""

from __future__ import annotations

import asyncio
import logging
import time

from pyrogram import Client, filters
from pyrogram.types import CallbackQuery, Message

import config
import database.mongo as db
from core import playback
from core.assistants import pool
from core.queue import players
from utils import keyboards, sysinfo, ui
from utils.compat import command_args, edit, html_mode, reply, with_flood_wait
from utils.decorators import sudo_only
from utils.errors import DatabaseUnavailable, mro_names
from utils.formatters import esc
from utils.premium_emoji import pe
from utils.replies import explain, report

log = logging.getLogger("admin")

START_TIME = time.time()
_DEAD_TARGET_ERRORS = {
    "ChatWriteForbidden", "UserIsBlocked", "InputUserDeactivated", "UserDeactivated",
    "PeerIdInvalid", "ChannelPrivate", "ChatIdInvalid", "ChannelInvalid", "UserBannedInChannel",
}
_broadcast_running = False
owner_only = filters.user(config.OWNER_ID)


def _free_label() -> str:
    index = 1
    while pool.get(f"assistant{index}"):
        index += 1
    return f"assistant{index}"


async def _collect_stats() -> dict:
    statuses = pool.status()
    reachable = await db.ping()
    return {
        "users": await db.count_users(),
        "chats": await db.count_chats(),
        "playing": len(players.active_chats()),
        "assistants_online": sum(1 for s in statuses if s["state"] == "online"),
        "assistants_total": len(statuses),
        "database": "connected" if reachable else "unavailable",
        "uptime": time.time() - START_TIME,
        "memory": sysinfo.memory_usage(),
        "versions": sysinfo.lib_versions(),
    }


# ---------------------------------------------------------------- assistants
@Client.on_message(filters.command("addassistant") & filters.private & sudo_only)
async def add_assistant_cmd(client: Client, message: Message):
    args = command_args(message, 2)
    if not args:
        await reply(
            message,
            ui.info("Usage:") + "\n<code>/addassistant &lt;session_string&gt; [label]</code>\n\n"
            "Create the session string with <code>generate_session.py</code> (see the README). "
            "I delete your message right away so the session doesn't stay in the chat.",
        )
        return

    session = args[0]
    label = args[1].strip() if len(args) > 1 else _free_label()

    deleted = True
    try:  # the message contains a credential that grants full access to an account
        await message.delete()
    except Exception as exc:
        deleted = False
        log.warning("Could not delete the /addassistant message: %s", type(exc).__name__)

    chat_id = message.chat.id
    status = await with_flood_wait(
        lambda: client.send_message(chat_id, ui.info(f"Starting assistant {label}…"), parse_mode=html_mode())
    )

    try:
        assistant = await pool.add(session, label)
    except Exception as exc:
        await edit(status, ui.error(explain(exc, "adding an assistant").message))
        return

    saved = True
    try:
        await db.add_assistant(session, label, assistant.account_id)
    except DatabaseUnavailable:
        saved = False

    who = f"@{assistant.username}" if assistant.username else f"account {assistant.account_id}"
    lines = [f"{pe('check')} Assistant <code>{esc(label)}</code> is online ({esc(who)})."]
    if not saved:
        lines.append(ui.warning("The database is unavailable, so it was NOT saved and will disappear on restart. Run the command again later."))
    if not deleted:
        lines.append(ui.warning("I couldn't delete your message. Please delete it yourself: it contains the session string."))
    await edit(status, "\n".join(lines))


@Client.on_message(filters.command("removeassistant") & filters.private & sudo_only)
async def remove_assistant_cmd(_, message: Message):
    args = command_args(message)
    if not args:
        await reply(message, ui.info("Usage:") + " <code>/removeassistant &lt;label&gt;</code>")
        return
    label = args[0].strip()
    try:
        disconnected = await pool.remove(label)
        removed_from_db = await db.remove_assistant(label)
    except Exception as exc:
        await report(message, exc, "removing an assistant")
        return
    if disconnected is None and not removed_from_db:
        await reply(message, ui.error(f"No assistant named '{label}'."))
        return
    extra = f" It was disconnected from {disconnected} voice chat(s)." if disconnected else ""
    await reply(message, ui.success(f"Assistant '{label}' removed.{extra}"))


@Client.on_message(filters.command(["assistants", "listassistants"]) & sudo_only)
async def list_assistants_cmd(_, message: Message):
    await reply(message, ui.assistants_view(pool.status(), config.STREAM_LIMIT_PER_ASSISTANT))


# ---------------------------------------------------------------- sudo management (owner only)
def _parse_user_id(message: Message) -> int | None:
    args = command_args(message)
    if args and args[0].isdigit() and int(args[0]) > 0:
        return int(args[0])
    return None


@Client.on_message(filters.command("addsudo") & filters.private & owner_only)
async def add_sudo_cmd(_, message: Message):
    user_id = _parse_user_id(message)
    if user_id is None:
        await reply(message, ui.info("Usage:") + " <code>/addsudo &lt;user_id&gt;</code>")
        return
    if user_id == config.OWNER_ID:
        await reply(message, ui.info("The owner already has full access."))
        return
    try:
        await db.add_sudo(user_id)
    except DatabaseUnavailable as exc:
        await report(message, exc, "adding a sudo user")
        return
    await reply(message, ui.success(f"{user_id} was added as a sudo user."))


@Client.on_message(filters.command("delsudo") & filters.private & owner_only)
async def del_sudo_cmd(_, message: Message):
    user_id = _parse_user_id(message)
    if user_id is None:
        await reply(message, ui.info("Usage:") + " <code>/delsudo &lt;user_id&gt;</code>")
        return
    try:
        removed = await db.remove_sudo(user_id)
    except DatabaseUnavailable as exc:
        await report(message, exc, "removing a sudo user")
        return
    await reply(message, ui.success("Removed.") if removed else ui.warning("That user isn't a sudo user."))


@Client.on_message(filters.command("sudoers") & sudo_only)
async def sudoers_cmd(_, message: Message):
    await reply(message, ui.sudoers_view(config.OWNER_ID, await db.get_sudoers()))


# ---------------------------------------------------------------- broadcast
@Client.on_message(filters.command("broadcast") & filters.private & sudo_only)
async def broadcast_cmd(_, message: Message):
    global _broadcast_running
    source = message.reply_to_message
    args = command_args(message)
    target = args[0].lower() if args else "chats"
    if source is None or target not in ("chats", "users", "all"):
        await reply(
            message,
            ui.info("Reply to the message you want to send with:")
            + "\n<code>/broadcast</code> (groups) · <code>/broadcast users</code> · <code>/broadcast all</code>",
        )
        return
    if _broadcast_running:
        await reply(message, ui.warning("A broadcast is already running."))
        return

    _broadcast_running = True
    try:
        targets: list[tuple[int, str]] = []
        if target in ("chats", "all"):
            targets += [(cid, "chat") for cid in await db.get_served_chats()]
        if target in ("users", "all"):
            targets += [(uid, "user") for uid in await db.get_served_users()]
        if not targets:
            await reply(message, ui.warning("No recipients yet (or the database is unavailable)."))
            return

        status = await reply(message, ui.info(f"Broadcasting to {len(targets)} recipient(s)…"))
        sent = failed = pruned = 0
        for index, (target_id, kind) in enumerate(targets, start=1):
            try:
                await with_flood_wait(lambda t=target_id: source.copy(t), retries=2, max_wait=60)
                sent += 1
            except Exception as exc:
                failed += 1
                if mro_names(exc) & _DEAD_TARGET_ERRORS:
                    pruned += 1
                    await (db.remove_served_chat(target_id) if kind == "chat" else db.remove_served_user(target_id))
                else:
                    log.info("Broadcast to %s failed: %s", target_id, type(exc).__name__)
            await asyncio.sleep(0.05)
            if index % 25 == 0:
                try:
                    await edit(status, ui.info(f"Broadcasting… {index}/{len(targets)}"))
                except Exception as exc:
                    log.debug("Progress edit failed: %s", type(exc).__name__)
        summary = f"Done. Sent: {sent} · Failed: {failed}"
        if pruned:
            summary += f" · Removed unreachable: {pruned}"
        await edit(status, ui.success(summary))
    finally:
        _broadcast_running = False


# ---------------------------------------------------------------- stats / emergency stop
@Client.on_message(filters.command("stats") & sudo_only)
async def stats_cmd(_, message: Message):
    await reply(message, ui.stats_view(await _collect_stats()))


@Client.on_message(filters.command("leaveallvc") & filters.private & sudo_only)
async def leave_all_vc_cmd(_, message: Message):
    count = await playback.leave_all()
    await reply(message, ui.success(f"Left {count} voice chat(s)."))


# ---------------------------------------------------------------- admin panel
@Client.on_message(filters.command("admin") & filters.private & sudo_only)
async def admin_cmd(_, message: Message):
    statuses = pool.status()
    online = sum(1 for s in statuses if s["state"] == "online")
    await reply(message, ui.admin_home(len(players.active_chats()), online, len(statuses)), keyboards.admin_keyboard())


@Client.on_callback_query(filters.regex(r"^adm:(\w+)$"))
async def admin_cb(_, query: CallbackQuery):
    if query.from_user is None or not await db.is_sudo(query.from_user.id):
        await query.answer("Not allowed.", show_alert=True)
        return
    action = query.matches[0].group(1)
    message = query.message
    if message is None or action not in keyboards.ADMIN_ACTIONS:
        await query.answer()
        return

    if action == "home":
        statuses = pool.status()
        online = sum(1 for s in statuses if s["state"] == "online")
        await edit(message, ui.admin_home(len(players.active_chats()), online, len(statuses)), keyboards.admin_keyboard())
    elif action == "assistants":
        await edit(message, ui.assistants_view(pool.status(), config.STREAM_LIMIT_PER_ASSISTANT), keyboards.admin_back_keyboard())
    elif action == "stats":
        await edit(message, ui.stats_view(await _collect_stats()), keyboards.admin_back_keyboard())
    elif action == "sudoers":
        await edit(message, ui.sudoers_view(config.OWNER_ID, await db.get_sudoers()), keyboards.admin_back_keyboard())
    elif action == "leaveall":
        active = len(set(players.active_chats()) | set(pool.active_chat_ids()))
        await edit(
            message,
            ui.warning(f"Leave {active} active voice chat(s) and clear their queues?"),
            keyboards.confirm_leaveall_keyboard(),
        )
    elif action == "leaveall_yes":
        count = await playback.leave_all()
        await edit(message, ui.success(f"Left {count} voice chat(s)."), keyboards.admin_back_keyboard())
    await query.answer()
