"""Stub of the parts of pyrogram that the bot imports."""
from . import enums, errors, filters, types  # noqa: F401


class Client:
    def __init__(self, *a, **k):
        pass

    @classmethod
    def on_message(cls, flt=None, group=0):
        def deco(fn):
            fn._handler = ("message", flt, group)
            return fn
        return deco

    @classmethod
    def on_callback_query(cls, flt=None, group=0):
        def deco(fn):
            fn._handler = ("callback", flt, group)
            return fn
        return deco

    async def send_message(self, chat_id, text, parse_mode=None, reply_markup=None, disable_web_page_preview=None):
        raise NotImplementedError


async def idle():
    return None
