"""
Exceptions that are safe to show to users, plus ``classify_exception`` which
maps library exceptions (by *class name*, so it works across Kurigram /
py-tgcalls / yt-dlp versions without importing them) onto friendly messages.

Rule used everywhere: ``UserError.message`` is shown to the user; anything
else is logged with a traceback and replaced by a generic message.
"""

from __future__ import annotations

import asyncio


class UserError(Exception):
    """An expected failure whose message is safe to show in chat."""

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


class NothingPlaying(UserError):
    def __init__(self, message: str = "Nothing is playing right now."):
        super().__init__(message)


class QueueFull(UserError):
    def __init__(self, limit: int):
        super().__init__(f"The queue is full ({limit} tracks). Wait for a track to finish or clear it.")
        self.limit = limit


class NoAssistant(UserError):
    def __init__(self) -> None:
        super().__init__("No assistant account is configured. Ask the bot owner to add one with /addassistant.")


class AssistantUnavailable(UserError):
    def __init__(self, message: str = "The assistant account is offline right now. Try again in a minute."):
        super().__init__(message)


class PoolBusy(UserError):
    def __init__(self) -> None:
        super().__init__("All assistants are busy in other voice chats. Try again later.")


class AssistantNotInChat(UserError):
    pass


class NoActiveVoiceChat(UserError):
    def __init__(self) -> None:
        super().__init__("There is no active voice chat in this group. Start one, then run the command again.")


class TrackUnavailable(UserError):
    pass


class PlaybackFailed(UserError):
    pass


class NotAllowed(UserError):
    def __init__(self, message: str = "Only chat admins can do that."):
        super().__init__(message)


class DatabaseUnavailable(Exception):
    """MongoDB could not be reached (message is not shown to users verbatim)."""


class CallApiError(RuntimeError):
    """The installed py-tgcalls does not expose an API this bot needs."""


def mro_names(exc: BaseException) -> set[str]:
    return {cls.__name__ for cls in type(exc).__mro__}


def flood_wait_seconds(exc: BaseException) -> int | None:
    """Seconds to wait if ``exc`` is a Telegram FloodWait, else None."""
    if "FloodWait" not in mro_names(exc) and "SlowmodeWait" not in mro_names(exc):
        return None
    for attr in ("value", "x"):
        value = getattr(exc, attr, None)
        if isinstance(value, int) and value >= 0:
            return value
    return 30


def classify_exception(exc: BaseException) -> UserError:
    """Map any exception to a UserError that is safe to display."""
    if isinstance(exc, UserError):
        return exc
    if isinstance(exc, DatabaseUnavailable):
        return UserError("The database is unavailable right now. Please try again shortly.")

    names = mro_names(exc)
    wait = flood_wait_seconds(exc)
    if wait is not None:
        return PlaybackFailed(f"Telegram is rate-limiting me. Try again in about {wait} seconds.")
    if names & {"NoActiveGroupCall", "GroupcallInvalid", "GroupCallInvalid", "GroupcallForbidden"}:
        return NoActiveVoiceChat()
    if names & {"UserNotParticipant", "ChannelPrivate", "PeerIdInvalid", "ChannelInvalid", "ChatIdInvalid"}:
        return AssistantNotInChat("The assistant account is not a member of this group.")
    if names & {"UserBannedInChannel", "UserBlocked", "ChatWriteForbidden"}:
        return AssistantNotInChat("The assistant account is banned or restricted in this group.")
    if names & {"ChatAdminRequired", "ChatAdminInviteRequired"}:
        return AssistantNotInChat("I need admin rights (Invite users) to bring the assistant into this group.")
    if names & {"NoAudioSourceFound", "NoVideoSourceFound", "InvalidMediaSource", "FileNotFoundError"}:
        return TrackUnavailable("I couldn't open that media for streaming.")
    if isinstance(exc, (asyncio.TimeoutError, TimeoutError)):
        return PlaybackFailed("That took too long. Please try again.")
    return PlaybackFailed("Playback failed. Please try again; if it keeps happening, tell the bot owner.")


def is_benign_leave_error(exc: BaseException) -> bool:
    """Errors that just mean 'there was no call to leave'."""
    return bool(
        mro_names(exc) & {"NotInCallError", "NoActiveGroupCall", "GroupCallNotFound", "ConnectionNotInitialized"}
    )
