"""
Pool of "assistant" userbot accounts.

A regular Bot API bot cannot join or stream into a Telegram voice chat - only
MTProto *user* accounts can. The bot handles commands/UI; assistants join the
group's voice chat and stream audio through py-tgcalls (via core/calls.py).

Guarantees provided here
------------------------
* one pool entry per label AND per Telegram account (no duplicates);
* each chat is pinned to one assistant while its session lasts; new chats go to
  the least-loaded ONLINE assistant that is below STREAM_LIMIT_PER_ASSISTANT;
* the chat -> assistant mapping is only kept if playback really started
  (reservation is rolled back on any failure, including cancellation);
* a monitor task probes every assistant, reconnects dead ones with exponential
  backoff (FloodWait-aware) and tells affected chats that playback was lost;
* removing/stopping an assistant leaves its voice chats first;
* the assistant is brought into the group automatically when the bot can create
  an invite link (otherwise the user gets exact instructions).

Session strings are never logged or shown; ``register_secret`` makes the log
filter scrub them if they ever appear in an exception message.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from enum import Enum
from typing import Any, Awaitable, Callable

import config
from core.calls import CallAdapter
from utils.errors import (
    AssistantNotInChat,
    AssistantUnavailable,
    NoAssistant,
    PoolBusy,
    UserError,
    flood_wait_seconds,
    mro_names,
)
from utils.security import redact, register_secret

log = logging.getLogger("assistants")

LABEL_RE = re.compile(r"^[A-Za-z0-9_.-]{1,32}$")
FAILURE_THRESHOLD = 2  # consecutive failed probes before a reconnect
MAX_BACKOFF = 600.0
START_BACKOFF = 30.0

_NOT_A_MEMBER = {"UserNotParticipant", "PeerIdInvalid", "ChannelInvalid", "ChannelPrivate", "ChatIdInvalid"}


class AssistantState(str, Enum):
    STARTING = "starting"
    ONLINE = "online"
    OFFLINE = "offline"
    FAILED = "failed"
    STOPPED = "stopped"


def describe_error(exc: BaseException) -> str:
    """Short, secret-free description for logs and status screens."""
    return f"{type(exc).__name__}: {redact(str(exc))[:100]}".rstrip(": ")


def explain_start_error(exc: BaseException) -> str:
    """User-facing explanation for a failed assistant start."""
    names = mro_names(exc)
    wait = flood_wait_seconds(exc)
    if wait is not None:
        return f"Telegram is rate-limiting this account. Try again in about {wait} seconds."
    if names & {"AuthKeyUnregistered", "AuthKeyInvalid", "SessionRevoked", "SessionExpired", "AuthKeyDuplicated"}:
        return "That session is invalid, expired or was revoked. Generate a new session string."
    if names & {"UserDeactivated", "UserDeactivatedBan"}:
        return "That Telegram account is deactivated or banned."
    if isinstance(exc, (asyncio.TimeoutError, TimeoutError)):
        return "Starting the assistant timed out."
    return f"Couldn't start the assistant ({type(exc).__name__})."


def _default_client_factory(label: str, session_string: str) -> Any:
    from pyrogram import Client  # Kurigram installs as "pyrogram"

    return Client(
        name=f"assistant_{label}",
        api_id=config.API_ID,
        api_hash=config.API_HASH,
        session_string=session_string,
        in_memory=True,
    )


async def _quiet_stop(client: Any) -> None:
    if client is None:
        return
    try:
        await asyncio.wait_for(client.stop(), timeout=10)
    except Exception as exc:  # already stopped / not connected: harmless, but not invisible
        log.debug("Client stop raised %s", type(exc).__name__)


class Assistant:
    def __init__(
        self,
        label: str,
        session_string: str,
        client_factory: Callable[[str, str], Any],
        adapter_factory: Callable[[Any], Any],
    ) -> None:
        self.label = label
        self._session = session_string
        self._client_factory = client_factory
        self._adapter_factory = adapter_factory
        self.client: Any = None
        self.call: Any = None
        self.state = AssistantState.STOPPED
        self.account_id: int | None = None
        self.username: str | None = None
        self.last_error: str | None = None
        self.started_at: float | None = None
        self.failures = 0
        self.backoff = START_BACKOFF
        self.next_retry_at = 0.0
        self.disabled = False  # permanent failure (e.g. duplicate account): never auto-retried
        self.active_chats: set[int] = set()
        self.lock = asyncio.Lock()

    def __repr__(self) -> str:  # never include the session
        return f"<Assistant {self.label} {self.state.value}>"

    @property
    def session_string(self) -> str:
        return self._session

    async def start(
        self,
        on_stream_end: Callable[[int], Awaitable[None]],
        on_chat_closed: Callable[[int, str], Awaitable[None]],
    ) -> None:
        self.state = AssistantState.STARTING
        client = self._client_factory(self.label, self._session)
        try:
            await client.start()
            call = self._adapter_factory(client)
            call.subscribe(on_stream_end, on_chat_closed)
            await call.start()
            me = await client.get_me()
        except asyncio.CancelledError:
            await _quiet_stop(client)
            self.state = AssistantState.FAILED
            raise
        except Exception:
            await _quiet_stop(client)
            self.client = self.call = None
            self.state = AssistantState.FAILED
            raise
        self.client, self.call = client, call
        self.account_id = getattr(me, "id", None)
        self.username = getattr(me, "username", None)
        self.state = AssistantState.ONLINE
        self.started_at = time.time()
        self.failures = 0
        self.last_error = None
        self.backoff = START_BACKOFF

    async def teardown(self) -> None:
        client, self.client, self.call = self.client, None, None
        await _quiet_stop(client)

    async def stop(self) -> None:
        await self.teardown()
        self.state = AssistantState.STOPPED

    def describe(self) -> dict:
        return {
            "label": self.label,
            "state": self.state.value,
            "username": self.username,
            "active_chats": len(self.active_chats),
            "error": self.last_error,
            "uptime": (time.time() - self.started_at) if self.started_at and self.state is AssistantState.ONLINE else None,
        }


class AssistantPool:
    def __init__(
        self,
        client_factory: Callable[[str, str], Any] | None = None,
        adapter_factory: Callable[[Any], Any] | None = None,
    ) -> None:
        self._client_factory = client_factory or _default_client_factory
        self._adapter_factory = adapter_factory or CallAdapter
        self.assistants: list[Assistant] = []
        self._chat_assistant: dict[int, Assistant] = {}
        self._admin_lock = asyncio.Lock()
        self._monitor_task: asyncio.Task | None = None

        self.bot: Any = None  # the bot Client (set by bot.py); used to bring assistants into groups
        # Wired by bot.py to core.playback handlers (avoids an import cycle):
        self.on_stream_end: Callable[[int], Awaitable[None]] | None = None
        self.on_chat_closed: Callable[[int, str], Awaitable[None]] | None = None
        self.on_assistant_lost: Callable[[int, str], Awaitable[None]] | None = None

    # ---------------------------------------------------------------- lookup
    def get(self, label: str) -> Assistant | None:
        return next((a for a in self.assistants if a.label == label), None)

    def online(self) -> list[Assistant]:
        return [a for a in self.assistants if a.state is AssistantState.ONLINE]

    def assistant_for(self, chat_id: int) -> Assistant | None:
        return self._chat_assistant.get(chat_id)

    def active_chat_ids(self) -> list[int]:
        return list(self._chat_assistant)

    def status(self) -> list[dict]:
        return [a.describe() for a in self.assistants]

    # ---------------------------------------------------------------- start / add
    def _wire(self, assistant: Assistant) -> tuple[Callable, Callable]:
        async def stream_end(chat_id: int) -> None:
            if self._chat_assistant.get(chat_id) is assistant and self.on_stream_end:
                await self.on_stream_end(chat_id)

        async def chat_closed(chat_id: int, reason: str) -> None:
            if self._chat_assistant.get(chat_id) is assistant:
                self.release(chat_id)
                if self.on_chat_closed:
                    await self.on_chat_closed(chat_id, reason)

        return stream_end, chat_closed

    async def _start_assistant(self, assistant: Assistant, max_flood_wait: int = 60) -> None:
        stream_end, chat_closed = self._wire(assistant)
        try:
            await assistant.start(stream_end, chat_closed)
        except Exception as exc:
            wait = flood_wait_seconds(exc)
            if wait is None or wait > max_flood_wait:
                assistant.last_error = describe_error(exc)
                raise
            log.warning("Assistant '%s' hit FloodWait(%ss) while starting; waiting once", assistant.label, wait)
            await asyncio.sleep(wait + 1)
            try:
                await assistant.start(stream_end, chat_closed)
            except Exception as retry_exc:
                assistant.last_error = describe_error(retry_exc)
                raise

    async def add(self, session_string: str, label: str) -> Assistant:
        """Start and register a new assistant (used by /addassistant). Raises UserError."""
        label = (label or "").strip()
        session_string = (session_string or "").strip()
        if not LABEL_RE.match(label):
            raise UserError("Labels are 1-32 characters: letters, digits, '.', '_' or '-'.")
        if len(session_string) < 50 or any(ch.isspace() for ch in session_string):
            raise UserError("That doesn't look like a valid session string.")
        register_secret(session_string)

        async with self._admin_lock:
            if self.get(label):
                raise UserError(f"An assistant named '{label}' already exists.")
            assistant = Assistant(label, session_string, self._client_factory, self._adapter_factory)
            try:
                await self._start_assistant(assistant)
            except Exception as exc:
                log.warning("Could not start new assistant '%s': %s", label, describe_error(exc))
                raise UserError(explain_start_error(exc)) from exc
            twin = next(
                (a for a in self.assistants if a.account_id is not None and a.account_id == assistant.account_id),
                None,
            )
            if twin is not None:
                await assistant.stop()
                raise UserError(f"That account is already in the pool as '{twin.label}'.")
            self.assistants.append(assistant)
            log.info("Assistant '%s' added (@%s)", label, assistant.username or assistant.account_id)
            return assistant

    async def start_all(self, saved: list[dict]) -> None:
        """Boot-time: register every saved assistant; failures stay in the pool as FAILED and are
        retried by the monitor instead of being dropped."""
        for doc in saved:
            label = doc.get("label", "")
            if self.get(label):
                continue
            register_secret(doc.get("session_string"))
            assistant = Assistant(label, doc["session_string"], self._client_factory, self._adapter_factory)
            self.assistants.append(assistant)
            try:
                await self._start_assistant(assistant)
            except Exception as exc:
                assistant.state = AssistantState.FAILED
                assistant.next_retry_at = time.time() + assistant.backoff
                log.error("Assistant '%s' failed to start (%s); will retry", label, describe_error(exc))
                continue
            twin = next(
                (a for a in self.assistants if a is not assistant and a.account_id is not None
                 and a.account_id == assistant.account_id),
                None,
            )
            if twin is not None:
                await assistant.stop()
                assistant.state = AssistantState.FAILED
                assistant.disabled = True
                assistant.last_error = f"Duplicate of assistant '{twin.label}' (same Telegram account)"
                log.error("Assistant '%s' is the same account as '%s'; disabled", label, twin.label)

    # ---------------------------------------------------------------- routing
    def release(self, chat_id: int) -> None:
        assistant = self._chat_assistant.pop(chat_id, None)
        if assistant:
            assistant.active_chats.discard(chat_id)

    def pick(self, chat_id: int) -> Assistant:
        existing = self._chat_assistant.get(chat_id)
        if existing is not None:
            if existing.state is AssistantState.ONLINE:
                return existing
            self.release(chat_id)  # stale mapping to an assistant that went away
        if not self.assistants:
            raise NoAssistant()
        online = self.online()
        if not online:
            raise AssistantUnavailable()
        free = [a for a in online if len(a.active_chats) < config.STREAM_LIMIT_PER_ASSISTANT]
        if not free:
            raise PoolBusy()
        return min(free, key=lambda a: len(a.active_chats))

    async def play(self, chat_id: int, track: Any, volume: int = 100) -> Assistant:
        """Join (if needed) and play ``track`` in ``chat_id``."""
        assistant = self.pick(chat_id)
        fresh = chat_id not in assistant.active_chats
        if fresh:  # reserve the slot first so concurrent chats see the load
            assistant.active_chats.add(chat_id)
            self._chat_assistant[chat_id] = assistant
        try:
            if fresh:
                await self.ensure_in_chat(assistant, chat_id)
            await assistant.call.play(chat_id, track)
        except asyncio.CancelledError:
            if fresh:
                self.release(chat_id)
            raise
        except Exception:
            if fresh:
                self.release(chat_id)
                try:  # the join may have succeeded before the stream failed: don't leave a ghost in the call
                    await asyncio.wait_for(assistant.call.leave(chat_id), timeout=10)
                except Exception as leave_exc:
                    log.debug("Cleanup leave after failed start raised %s", type(leave_exc).__name__)
            raise
        if volume != 100:
            try:
                await assistant.call.set_volume(chat_id, volume)
            except Exception as exc:
                log.warning("Could not apply volume %s in chat %s: %s", volume, chat_id, type(exc).__name__)
        return assistant

    def _require(self, chat_id: int) -> Assistant:
        assistant = self._chat_assistant.get(chat_id)
        if assistant is None or assistant.state is not AssistantState.ONLINE or assistant.call is None:
            raise AssistantUnavailable("The assistant isn't connected to this chat's voice chat.")
        return assistant

    async def pause(self, chat_id: int) -> None:
        await self._require(chat_id).call.pause(chat_id)

    async def resume(self, chat_id: int) -> None:
        await self._require(chat_id).call.resume(chat_id)

    async def set_volume(self, chat_id: int, volume: int) -> bool:
        """True if applied; False if this py-tgcalls version has no volume control."""
        return await self._require(chat_id).call.set_volume(chat_id, volume)

    async def leave(self, chat_id: int) -> None:
        """Leave the chat's call and free its slot. Idempotent; the slot is freed even if leaving fails."""
        assistant = self._chat_assistant.get(chat_id)
        if assistant is None:
            return
        try:
            if assistant.call is not None and assistant.state is AssistantState.ONLINE:
                await assistant.call.leave(chat_id)
        except Exception as exc:
            log.warning("Leaving chat %s on '%s' failed: %s", chat_id, assistant.label, describe_error(exc))
        finally:
            self.release(chat_id)

    # ---------------------------------------------------------------- joining groups
    def _manual_hint(self, assistant: Assistant) -> str:
        who = f"@{assistant.username}" if assistant.username else f"'{assistant.label}'"
        return (
            f"The assistant {who} isn't in this group. Add it as a member, or make me an admin with the "
            "'Invite users' right so I can bring it in automatically."
        )

    async def ensure_in_chat(self, assistant: Assistant, chat_id: int) -> None:
        try:
            member = await asyncio.wait_for(assistant.client.get_chat_member(chat_id, "me"), timeout=15)
        except Exception as exc:
            wait = flood_wait_seconds(exc)
            if wait is not None:
                raise UserError(f"Telegram is rate-limiting the assistant. Try again in about {wait} seconds.") from exc
            if not mro_names(exc) & _NOT_A_MEMBER:
                # Unknown failure of a *check*: don't block playback; play() surfaces any real problem.
                log.warning("Membership check for chat %s failed: %s", chat_id, describe_error(exc))
                return
            await self._join(assistant, chat_id)
            return

        status = str(getattr(member, "status", "")).upper()
        if "BANNED" in status or "KICKED" in status:
            raise AssistantNotInChat("The assistant account is banned in this group. Unban it and try again.")
        if status.endswith("LEFT"):
            await self._join(assistant, chat_id)

    async def _join(self, assistant: Assistant, chat_id: int) -> None:
        bot = self.bot
        if bot is None:
            raise AssistantNotInChat(self._manual_hint(assistant))
        try:
            chat = await bot.get_chat(chat_id)
            target = getattr(chat, "username", None)
            if not target:
                # create_chat_invite_link adds a NEW link; export_chat_invite_link would revoke the group's current one.
                link = await bot.create_chat_invite_link(chat_id, name="Music assistant", member_limit=1)
                target = link.invite_link
        except Exception as exc:
            wait = flood_wait_seconds(exc)
            if wait is not None:
                raise UserError(f"Telegram is rate-limiting me. Try again in about {wait} seconds.") from exc
            log.info("Could not create an invite for chat %s: %s", chat_id, type(exc).__name__)
            raise AssistantNotInChat(self._manual_hint(assistant)) from exc

        try:
            await assistant.client.join_chat(target)
        except Exception as exc:
            names = mro_names(exc)
            if "UserAlreadyParticipant" in names:
                return
            wait = flood_wait_seconds(exc)
            if wait is not None:
                raise UserError(f"Telegram is rate-limiting the assistant. Try again in about {wait} seconds.") from exc
            if names & {"UserBannedInChannel"}:
                raise AssistantNotInChat("The assistant account is banned in this group. Unban it and try again.") from exc
            log.warning("Assistant '%s' could not join chat %s: %s", assistant.label, chat_id, describe_error(exc))
            raise AssistantNotInChat(self._manual_hint(assistant)) from exc
        await asyncio.sleep(1)  # let Telegram propagate the membership before joining the call

    # ---------------------------------------------------------------- health / recovery
    def start_monitor(self) -> None:
        if self._monitor_task is None or self._monitor_task.done():
            self._monitor_task = asyncio.create_task(self._monitor_loop(), name="assistant-monitor")

    async def stop_monitor(self) -> None:
        task, self._monitor_task = self._monitor_task, None
        if task is not None:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

    async def _monitor_loop(self) -> None:
        while True:
            await asyncio.sleep(config.HEALTH_INTERVAL)
            await self.run_health_checks()

    async def run_health_checks(self) -> None:
        for assistant in list(self.assistants):
            try:
                await self._check(assistant)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Health check for assistant '%s' crashed", assistant.label)

    async def _probe(self, assistant: Assistant) -> bool:
        client = assistant.client
        if client is None:
            return False
        if getattr(client, "is_connected", True) is False:
            return False
        try:
            await asyncio.wait_for(client.get_me(), timeout=15)
            return True
        except Exception as exc:
            if flood_wait_seconds(exc) is not None:
                return True  # rate-limited, not down
            log.warning("Probe of assistant '%s' failed: %s", assistant.label, describe_error(exc))
            return False

    async def _check(self, assistant: Assistant) -> None:
        if assistant.disabled or assistant.lock.locked():
            return
        if assistant.state is AssistantState.ONLINE:
            if await self._probe(assistant):
                assistant.failures = 0
                return
            assistant.failures += 1
            if assistant.failures >= FAILURE_THRESHOLD:
                await self._recover(assistant, "failed health checks")
        elif assistant.state in (AssistantState.FAILED, AssistantState.OFFLINE):
            if time.time() >= assistant.next_retry_at:
                await self._recover(assistant, "scheduled retry")

    async def _recover(self, assistant: Assistant, reason: str) -> None:
        async with assistant.lock:
            log.warning("Recovering assistant '%s' (%s)", assistant.label, reason)
            lost = list(assistant.active_chats)
            assistant.state = AssistantState.OFFLINE
            for chat_id in lost:
                self.release(chat_id)
            await assistant.teardown()
            for chat_id in lost:
                await self._notify_lost(chat_id, assistant.label)
            try:
                await self._start_assistant(assistant)
                log.info("Assistant '%s' is back online", assistant.label)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                assistant.state = AssistantState.FAILED
                assistant.last_error = describe_error(exc)
                wait = flood_wait_seconds(exc)
                assistant.backoff = min(assistant.backoff * 2, MAX_BACKOFF)
                assistant.next_retry_at = time.time() + (wait + 5 if wait is not None else assistant.backoff)
                log.error(
                    "Recovery of '%s' failed (%s); next attempt in %.0fs",
                    assistant.label, assistant.last_error, assistant.next_retry_at - time.time(),
                )

    async def _notify_lost(self, chat_id: int, label: str) -> None:
        if self.on_assistant_lost is None:
            return
        try:
            await self.on_assistant_lost(chat_id, label)
        except Exception:
            log.exception("on_assistant_lost handler failed for chat %s", chat_id)

    # ---------------------------------------------------------------- removal / shutdown
    async def remove(self, label: str) -> int | None:
        """Remove an assistant. Returns the number of voice chats it was disconnected from, or None if unknown."""
        async with self._admin_lock:
            assistant = self.get(label)
            if assistant is None:
                return None
            chats = list(assistant.active_chats)
            for chat_id in chats:
                await self.leave(chat_id)
                await self._notify_lost(chat_id, label)
            self.assistants.remove(assistant)
            await assistant.stop()
            log.info("Assistant '%s' removed (%d active chat(s) disconnected)", label, len(chats))
            return len(chats)

    async def shutdown(self, timeout: float = 20.0) -> None:
        await self.stop_monitor()
        chats = list(self._chat_assistant)
        if chats:
            try:
                results = await asyncio.wait_for(
                    asyncio.gather(*(self.leave(c) for c in chats), return_exceptions=True), timeout=timeout
                )
            except asyncio.TimeoutError:
                log.warning("Timed out leaving %d voice chat(s) during shutdown", len(chats))
                results = []
            for result in results:
                if isinstance(result, Exception):
                    log.warning("Leave during shutdown failed: %s", type(result).__name__)
        await asyncio.gather(*(a.stop() for a in self.assistants), return_exceptions=True)
        log.info("Assistant pool stopped")


pool = AssistantPool()
