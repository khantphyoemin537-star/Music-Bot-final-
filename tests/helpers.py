"""Fakes shared by the tests: in-memory Mongo, fake assistant client / call adapter, notifier."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

from core.queue import Track


# ---------------------------------------------------------------- fake Mongo
class FakeCursor:
    def __init__(self, docs):
        self._docs = list(docs)

    def __aiter__(self):
        self._it = iter(self._docs)
        return self

    async def __anext__(self):
        try:
            return dict(next(self._it))
        except StopIteration:
            raise StopAsyncIteration


class FakeCollection:
    def __init__(self, db):
        self.db, self.docs, self.indexes = db, [], []

    def _check(self):
        if self.db.down:
            raise RuntimeError("simulated MongoDB outage")

    def _match(self, doc, flt):
        return all(doc.get(k) == v for k, v in (flt or {}).items())

    async def update_one(self, flt, update, upsert=False):
        self._check()
        doc = next((d for d in self.docs if self._match(d, flt)), None)
        if doc is None:
            if not upsert:
                return
            doc = dict(flt)
            doc.update(update.get("$setOnInsert", {}))
            self.docs.append(doc)
        doc.update(update.get("$set", {}))

    async def find_one(self, flt):
        self._check()
        return next((dict(d) for d in self.docs if self._match(d, flt)), None)

    def find(self, flt=None, projection=None):
        self._check()
        return FakeCursor(d for d in self.docs if self._match(d, flt))

    async def delete_one(self, flt):
        self._check()
        for d in self.docs:
            if self._match(d, flt):
                self.docs.remove(d)
                return SimpleNamespace(deleted_count=1)
        return SimpleNamespace(deleted_count=0)

    async def count_documents(self, flt):
        self._check()
        return sum(1 for d in self.docs if self._match(d, flt))

    async def create_index(self, field, unique=False, name=None):
        self._check()
        self.indexes.append((field, unique))


class FakeDB:
    def __init__(self):
        self.down = False
        self._cols: dict[str, FakeCollection] = {}

    def __getitem__(self, name):
        if name not in self._cols:
            self._cols[name] = FakeCollection(self)
        return self._cols[name]


# ---------------------------------------------------------------- fake Telegram / py-tgcalls
class NoActiveGroupCall(Exception):
    pass


class UserNotParticipant(Exception):
    pass


class FloodWait(Exception):
    def __init__(self, value):
        super().__init__(f"FloodWait {value}")
        self.value = value


class FakeClient:
    """Stands in for a Pyrogram user client."""

    instances: list["FakeClient"] = []

    def __init__(self, label, session):
        self.label, self.session = label, session
        self.is_connected = True
        self.started = self.stopped = False
        self.member = True
        self.joined: list = []
        self.start_error: Exception | None = None
        self.me_error: Exception | None = None
        self.member_status = "MEMBER"
        FakeClient.instances.append(self)

    async def start(self):
        if self.start_error is not None:
            raise self.start_error
        self.started = True

    async def stop(self):
        self.stopped = True

    async def get_me(self):
        if self.me_error is not None:
            raise self.me_error
        return SimpleNamespace(id=abs(hash(self.session)) % 10**9, username=f"user_{self.label}")

    async def get_chat_member(self, chat_id, who):
        if not self.member:
            raise UserNotParticipant()
        return SimpleNamespace(status=self.member_status)

    async def join_chat(self, target):
        self.joined.append(target)
        self.member = True


class FakeAdapter:
    """Stands in for core.calls.CallAdapter."""

    instances: list["FakeAdapter"] = []

    def __init__(self, client):
        self.client = client
        self.played: list[tuple[int, str]] = []
        self.left: list[int] = []
        self.paused: set[int] = set()
        self.volumes: dict[int, int] = {}
        self.play_error: Exception | None = None
        self.pause_error: Exception | None = None
        self.start_error: Exception | None = None
        self.leave_error: Exception | None = None
        self.on_end = self.on_closed = None
        self.fail_sources: set[str] = set()
        FakeAdapter.instances.append(self)

    def subscribe(self, on_stream_end, on_chat_closed):
        self.on_end, self.on_closed = on_stream_end, on_chat_closed

    async def start(self):
        if self.start_error is not None:
            raise self.start_error

    async def play(self, chat_id, track):
        await asyncio.sleep(0)
        if self.play_error is not None:
            raise self.play_error
        if track.source in self.fail_sources:
            raise RuntimeError("ffmpeg exploded")
        self.played.append((chat_id, track.source))
        self.paused.discard(chat_id)

    async def pause(self, chat_id):
        if self.pause_error is not None:
            raise self.pause_error
        self.paused.add(chat_id)

    async def resume(self, chat_id):
        self.paused.discard(chat_id)

    async def set_volume(self, chat_id, volume):
        self.volumes[chat_id] = volume
        return True

    async def leave(self, chat_id):
        if self.leave_error is not None:
            raise self.leave_error
        self.left.append(chat_id)


class FakeBot:
    def __init__(self, username=None, can_invite=True):
        self.username, self.can_invite = username, can_invite
        self.links = 0

    async def get_chat(self, chat_id):
        return SimpleNamespace(username=self.username)

    async def create_chat_invite_link(self, chat_id, name=None, member_limit=None):
        if not self.can_invite:
            raise type("ChatAdminRequired", (Exception,), {})()
        self.links += 1
        return SimpleNamespace(invite_link="https://t.me/+abc123")


class FakeNotifier:
    def __init__(self):
        self.events: list[tuple] = []

    def __getattr__(self, name):
        async def hook(*args):
            self.events.append((name, *args))
        return hook

    def names(self):
        return [e[0] for e in self.events]


SESSION = "S" * 60


def make_pool():
    from core.assistants import AssistantPool

    FakeClient.instances.clear()
    FakeAdapter.instances.clear()
    return AssistantPool(client_factory=FakeClient, adapter_factory=FakeAdapter)


def track(title="t", source=None, duration=200, uid_user=7, **kw):
    return Track(title=title, duration=duration, requested_by="Tester", requested_by_id=uid_user,
                 source=source if source is not None else f"src://{title}", **kw)
