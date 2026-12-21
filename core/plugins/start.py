from __future__ import annotations

import time

from pyrogram import Client, filters
from pyrogram.enums import ChatType
from pyrogram.types import CallbackQuery, Message

import config
import database.mongo as db
from utils import keyboards, ui
from utils.compat import edit, reply
from utils.decorators import group_only


async def _username(client: Client) -> str:
    me = getattr(client, "me", None) or await client.get_me()
    return me.username


@Client.on_message(filters.command("start") & filters.private)
async def start_cmd(client: Client, message: Message):
    if message.from_user:
        await db.add_served_user(message.from_user.id)
    await reply(
        message,
        ui.start_text(),
        keyboards.start_keyboard(await _username(client), config.SUPPORT_CHAT),
    )


@Client.on_message(filters.command("start") & group_only)
async def start_group_cmd(_, message: Message):
    await reply(message, ui.start_text_group())


@Client.on_message(filters.command("help"))
async def help_cmd(_, message: Message):
    is_sudo = bool(
        message.from_user
        and message.chat.type == ChatType.PRIVATE
        and await db.is_sudo(message.from_user.id)
    )
    await reply(message, ui.help_text(is_sudo), keyboards.help_keyboard() if message.chat.type == ChatType.PRIVATE else None)


@Client.on_callback_query(filters.regex(r"^show_help$"))
async def help_cb(_, query: CallbackQuery):
    is_sudo = bool(query.from_user and await db.is_sudo(query.from_user.id))
    if query.message is not None:
        await edit(query.message, ui.help_text(is_sudo), keyboards.help_keyboard())
    await query.answer()


@Client.on_callback_query(filters.regex(r"^show_start$"))
async def start_cb(client: Client, query: CallbackQuery):
    if query.message is not None:
        await edit(
            query.message,
            ui.start_text(),
            keyboards.start_keyboard(await _username(client), config.SUPPORT_CHAT),
        )
    await query.answer()


@Client.on_message(filters.command("ping"))
async def ping_cmd(_, message: Message):
    started = time.monotonic()
    sent = await reply(message, ui.info("Pinging…"))
    elapsed = (time.monotonic() - started) * 1000
    await edit(sent, ui.success(f"Pong · {elapsed:.0f} ms"))
