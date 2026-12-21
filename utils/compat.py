"""
Small helpers that smooth over Pyrogram-family API differences and common
Telegram failure modes (FloodWait, "message is not modified", ...).

Exceptions are recognised by *class name* so nothing here depends on a specific
Kurigram release. Link-preview suppression is detected by inspecting the
installed ``Client.send_message`` signature (newer Kurigram releases replaced
``disable_web_page_preview`` with ``link_preview_options``).
"""

from __future__ import annotations

import asyncio
import inspect
import logging
from typing import Any, Awaitable, Callable

from utils.errors import flood_wait_seconds, mro_names
from utils.formatters import esc
from utils.security import clean_text

log = logging.getLogger("compat")

_no_preview_kwargs: dict | None = None


def html_mode() -> Any:
    from pyrogram.enums import ParseMode

    return ParseMode.HTML


def no_preview() -> dict:
    """kwargs that disable link previews on whichever API the installed library has."""
    global _no_preview_kwargs
    if _no_preview_kwargs is None:
        _no_preview_kwargs = {}
        try:
            import pyrogram

            params = inspect.signature(pyrogram.Client.send_message).parameters
            if "link_preview_options" in params and hasattr(pyrogram.types, "LinkPreviewOptions"):
                _no_preview_kwargs = {"link_preview_options": pyrogram.types.LinkPreviewOptions(is_disabled=True)}
            elif "disable_web_page_preview" in params:
                _no_preview_kwargs = {"disable_web_page_preview": True}
            else:
                log.warning("Could not detect a link-preview option; previews stay enabled")
        except Exception as exc:
            log.warning("Link-preview detection failed (%s); previews stay enabled", type(exc).__name__)
    return dict(_no_preview_kwargs)


async def with_flood_wait(factory: Callable[[], Awaitable[Any]], *, retries: int = 2, max_wait: int = 20) -> Any:
    """Await ``factory()``; on a short FloodWait sleep and retry, otherwise re-raise."""
    for attempt in range(retries + 1):
        try:
            return await factory()
        except Exception as exc:
            wait = flood_wait_seconds(exc)
            if wait is None or wait > max_wait or attempt == retries:
                raise
            log.warning("FloodWait(%ss): sleeping before retry", wait)
            await asyncio.sleep(wait + 1)


def is_not_modified(exc: BaseException) -> bool:
    return "MessageNotModified" in mro_names(exc)


def is_message_gone(exc: BaseException) -> bool:
    return bool(mro_names(exc) & {"MessageIdInvalid", "MessageDeleteForbidden", "MessageEmpty"})


def has_media(message: Any) -> bool:
    return any(getattr(message, attr, None) for attr in ("photo", "video", "animation", "document", "audio"))


async def reply(message: Any, text: str, markup: Any = None, preview: bool = False) -> Any:
    extra = {} if preview else no_preview()
    return await with_flood_wait(
        lambda: message.reply_text(text, parse_mode=html_mode(), reply_markup=markup, **extra)
    )


async def edit(message: Any, text: str, markup: Any = None) -> Any:
    """Edit a message's text or caption (whichever it has). 'Not modified' is not an error."""
    try:
        if has_media(message):
            return await with_flood_wait(
                lambda: message.edit_caption(text, parse_mode=html_mode(), reply_markup=markup)
            )
        return await with_flood_wait(
            lambda: message.edit_text(text, parse_mode=html_mode(), reply_markup=markup, **no_preview())
        )
    except Exception as exc:
        if is_not_modified(exc):
            return message
        raise


async def safe_delete(message: Any) -> None:
    try:
        await message.delete()
    except Exception as exc:
        log.debug("Could not delete message: %s", type(exc).__name__)


# ---------------------------------------------------------------- people / commands
def display_name(user: Any) -> str:
    first = getattr(user, "first_name", "") or ""
    last = getattr(user, "last_name", "") or ""
    return clean_text(f"{first} {last}", 64) or "User"


def mention(user_id: int, name: str) -> str:
    """HTML mention. Falls back to plain text when there is no real user id."""
    if user_id and user_id > 0:
        return f'<a href="tg://user?id={int(user_id)}">{esc(name)}</a>'
    return esc(name)


def requester_of(message: Any) -> tuple[str, int]:
    """(display name, user id) of whoever sent ``message`` - handles anonymous admins / channels."""
    user = getattr(message, "from_user", None)
    if user is not None:
        return display_name(user), int(user.id)
    sender_chat = getattr(message, "sender_chat", None)
    if sender_chat is not None:
        return clean_text(getattr(sender_chat, "title", "") or "Anonymous", 64), 0
    return "Someone", 0


def is_anonymous_admin(message: Any) -> bool:
    """Telegram marks 'Remain anonymous' admins by sending as the group itself."""
    sender_chat = getattr(message, "sender_chat", None)
    chat = getattr(message, "chat", None)
    return (
        getattr(message, "from_user", None) is None
        and sender_chat is not None
        and chat is not None
        and sender_chat.id == chat.id
    )


def command_args(message: Any, maxsplit: int = 1) -> list[str]:
    """Arguments after the command, from text OR caption (``message.text`` is None on media)."""
    text = (getattr(message, "text", None) or getattr(message, "caption", None) or "").strip()
    return text.split(maxsplit=maxsplit)[1:]
