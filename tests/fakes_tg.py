"""Fake Telegram objects (Message, CallbackQuery, bot client) for handler-level tests."""
from __future__ import annotations

import itertools
import re
from types import SimpleNamespace

from pyrogram.enums import ChatMemberStatus, ChatType

_ids = itertools.count(1000)


class FakeMsg:
    def __init__(self, chat_id=-1001, user_id=5, text="", caption=None, private=False, sender_chat=None,
                 reply=None, first_name="Bob"):
        self.id = next(_ids)
        self.chat = SimpleNamespace(id=chat_id, type=ChatType.PRIVATE if private else ChatType.SUPERGROUP, title="Group")
        self.from_user = SimpleNamespace(id=user_id, first_name=first_name, last_name=None) if user_id is not None else None
        self.sender_chat, self.text, self.caption, self.reply_to_message = sender_chat, text, caption, reply
        self.photo = self.video = self.animation = self.document = self.audio = None
        self.body, self.markup, self.replies, self.deleted, self.edits = text, None, [], False, []

    async def reply_text(self, text, **kw):
        m = FakeMsg(chat_id=self.chat.id, user_id=None)
        m.text = m.body = text
        m.markup = kw.get("reply_markup")
        self.replies.append(m)
        return m

    async def edit_text(self, text, **kw):
        self.text = self.body = text
        self.markup = kw.get("reply_markup")
        self.edits.append(text)
        return self

    edit_caption = edit_text

    async def edit_reply_markup(self, markup=None):
        self.markup = markup

    async def delete(self):
        self.deleted = True

    async def copy(self, chat_id):
        return SimpleNamespace(id=1)


class FakeQuery:
    def __init__(self, data, message, user_id=5):
        self.data, self.message = data, message
        self.from_user = SimpleNamespace(id=user_id, first_name="Bob", last_name=None)
        self.answers: list[tuple[str, bool]] = []
        self.matches = []

    def with_pattern(self, pattern):
        self.matches = [re.match(pattern, self.data)]
        return self

    async def answer(self, text="", show_alert=False):
        self.answers.append((text, show_alert))


class FakeTgClient:
    """Bot client used by permission checks."""

    def __init__(self, admins=()):
        self.admins = set(admins)
        self.sent: list[tuple] = []
        self.messages: list[FakeMsg] = []

    async def get_chat_member(self, chat_id, user_id):
        status = ChatMemberStatus.ADMINISTRATOR if user_id in self.admins else ChatMemberStatus.MEMBER
        return SimpleNamespace(status=status)

    async def send_message(self, chat_id, text, **kw):
        m = FakeMsg(chat_id=chat_id, user_id=None)
        m.text = m.body = text
        self.sent.append((chat_id, text))
        self.messages.append(m)
        return m

    def all_text(self) -> str:
        """Everything this client ever showed in chat, including later edits."""
        return "\n".join(t for m in self.messages for t in [m.body, *m.edits])


class MessageIdInvalid(Exception):
    pass


class FakePanelBot:
    """Records what the PanelManager does to Telegram."""

    def __init__(self):
        self.calls: list[tuple] = []
        self.fail_photo = False
        self.gone: set[int] = set()
        self._next = itertools.count(500)

    async def send_photo(self, chat_id, photo, caption=None, parse_mode=None, reply_markup=None):
        if self.fail_photo:
            raise RuntimeError("WEBPAGE_CURL_FAILED")
        mid = next(self._next)
        self.calls.append(("photo", chat_id, mid, caption))
        return SimpleNamespace(id=mid)

    async def send_message(self, chat_id, text, parse_mode=None, reply_markup=None, **kw):
        mid = next(self._next)
        self.calls.append(("text", chat_id, mid, text))
        return SimpleNamespace(id=mid)

    async def edit_message_text(self, chat_id, message_id, text, parse_mode=None, reply_markup=None, **kw):
        if message_id in self.gone:
            raise MessageIdInvalid()
        self.calls.append(("edit_text", chat_id, message_id, text, reply_markup))

    async def edit_message_caption(self, chat_id, message_id, caption, parse_mode=None, reply_markup=None):
        if message_id in self.gone:
            raise MessageIdInvalid()
        self.calls.append(("edit_caption", chat_id, message_id, caption, reply_markup))

    async def delete_messages(self, chat_id, ids):
        self.calls.append(("delete", chat_id, ids))

    def kinds(self):
        return [c[0] for c in self.calls]
