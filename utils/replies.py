"""Turn exceptions into consistent chat replies (and log the unexpected ones once, with a traceback)."""

from __future__ import annotations

import logging
from typing import Any

from utils import ui
from utils.compat import reply
from utils.errors import NoActiveVoiceChat, NothingPlaying, PlaybackFailed, UserError, classify_exception

log = logging.getLogger("replies")


def explain(exc: BaseException, what: str = "handling a command") -> UserError:
    err = classify_exception(exc)
    if type(err) is PlaybackFailed and not isinstance(exc, UserError):
        log.error("Unexpected error while %s: %s", what, type(exc).__name__, exc_info=exc)
    return err


def error_text(err: UserError) -> str:
    if isinstance(err, NoActiveVoiceChat):
        return ui.no_voice_chat()
    if isinstance(err, NothingPlaying):
        return ui.empty_queue()
    return ui.error(err.message)


async def report(message: Any, exc: BaseException, what: str = "handling a command") -> None:
    err = explain(exc, what)
    try:
        await reply(message, error_text(err))
    except Exception as send_exc:
        log.warning("Could not send error reply: %s", type(send_exc).__name__)
