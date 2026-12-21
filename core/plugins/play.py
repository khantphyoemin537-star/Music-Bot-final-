from __future__ import annotations

import logging

from pyrogram import Client, filters
from pyrogram.types import Message

import config
import database.mongo as db
from core import playback
from core.panel import panel
from platforms import resolver
from utils import ui
from utils.compat import edit, reply, requester_of, safe_delete
from utils.decorators import group_only
from utils.replies import error_text, explain

log = logging.getLogger("play")


async def _fail(status: Message, exc: BaseException, what: str) -> None:
    err = explain(exc, what)
    try:
        await edit(status, error_text(err))
    except Exception as send_exc:
        log.warning("Could not show error to the chat: %s", type(send_exc).__name__)


async def _show(status: Message, text: str) -> None:
    try:
        await edit(status, text)
    except Exception as exc:  # e.g. the user deleted the status message
        log.info("Could not update the status message: %s", type(exc).__name__)


async def _handle_play(client: Client, message: Message, is_video: bool) -> None:
    chat = message.chat
    name, user_id = requester_of(message)
    await db.add_served_chat(chat.id, chat.title or "")
    if user_id:
        await db.add_served_user(user_id)

    status = await reply(message, ui.info("Searching…"))

    try:
        tracks = await resolver.resolve(client, message, resolver.extract_query(message), video=is_video)
    except Exception as exc:
        await _fail(status, exc, "resolving a /play request")
        return

    for track in tracks:
        track.requested_by = name
        track.requested_by_id = user_id

    try:
        result = await playback.play_tracks(chat.id, tracks)
    except Exception as exc:
        for track in tracks:  # nothing started or queued: free any downloaded file
            track.cleanup()
        await _fail(status, exc, "starting playback")
        return

    single = len(tracks) == 1
    if result.started is not None:
        if single and not result.queued:
            await safe_delete(status)  # the player message says it all
        else:
            await _show(
                status,
                ui.playlist_queued(result.started, result.queued, result.rejected, result.first_position, config.MAX_QUEUE_SIZE),
            )
        await panel.show(chat.id)
    elif single:
        await _show(status, ui.queued_card(tracks[0], result.first_position))
    else:
        await _show(
            status,
            ui.playlist_queued(None, result.queued, result.rejected, result.first_position, config.MAX_QUEUE_SIZE),
        )

    for track, err in result.failures[:3]:
        await reply(message, ui.track_failed(track, err.message))


@Client.on_message(filters.command("play") & group_only)
async def play_cmd(client: Client, message: Message):
    await _handle_play(client, message, is_video=False)


@Client.on_message(filters.command("vplay") & group_only)
async def vplay_cmd(client: Client, message: Message):
    await _handle_play(client, message, is_video=True)


@Client.on_message(filters.command(["play", "vplay"]) & filters.private)
async def play_private_cmd(_, message: Message):
    await reply(message, ui.warning("Music plays in group voice chats. Add me to a group and use /play there."))
