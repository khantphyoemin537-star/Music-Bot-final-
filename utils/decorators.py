"""Pyrogram filters and permission checks."""

from __future__ import annotations

import logging
import time

from pyrogram import filters
from pyrogram.enums import ChatMemberStatus, ChatType

import database.mongo as db
from utils.compat import is_anonymous_admin

log = logging.getLogger("permissions")

_GROUPS = (ChatType.GROUP, ChatType.SUPERGROUP)


async def _group_filter(_, __, message) -> bool:
    chat = getattr(message, "chat", None)
    return chat is not None and chat.type in _GROUPS


group_only = filters.create(_group_filter)


async def _sudo_filter(_, __, message) -> bool:
    user = getattr(message, "from_user", None)
    return user is not None and await db.is_sudo(user.id)


sudo_only = filters.create(_sudo_filter)

# Admin lookups are cached briefly: a demoted admin keeps control for at most this long.
ADMIN_CACHE_TTL = 30.0
_admin_cache: dict[tuple[int, int], tuple[float, bool]] = {}


async def is_chat_admin(client, chat_id: int, user_id: int) -> bool:
    key = (chat_id, user_id)
    now = time.monotonic()
    hit = _admin_cache.get(key)
    if hit and now - hit[0] < ADMIN_CACHE_TTL:
        return hit[1]
    try:
        member = await client.get_chat_member(chat_id, user_id)
    except Exception as exc:  # fail closed, but leave a trace
        log.debug("get_chat_member(%s, %s) failed: %s", chat_id, user_id, type(exc).__name__)
        return False
    result = member.status in (ChatMemberStatus.ADMINISTRATOR, ChatMemberStatus.OWNER)
    if len(_admin_cache) > 2000:
        _admin_cache.clear()
    _admin_cache[key] = (now, result)
    return result


async def can_control_playback(client, chat_id: int, user_id: int) -> bool:
    """Sudoers and chat admins always; everyone when the chat's play_mode is 'everyone'."""
    if await db.is_sudo(user_id):
        return True
    if await is_chat_admin(client, chat_id, user_id):
        return True
    return (await db.get_chat_settings(chat_id)).get("play_mode") == "everyone"


async def can_control_message(client, message) -> bool:
    """Like can_control_playback for a command message (anonymous admins count as admins)."""
    if is_anonymous_admin(message):
        return True
    user = getattr(message, "from_user", None)
    if user is None:
        return False
    return await can_control_playback(client, message.chat.id, user.id)
