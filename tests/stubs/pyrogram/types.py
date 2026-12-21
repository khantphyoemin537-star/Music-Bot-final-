class _Obj:
    def __init__(self, *a, **k):
        self.args, self.kwargs = a, k


class InlineKeyboardButton:
    def __init__(self, text, callback_data=None, url=None):
        self.text, self.callback_data, self.url = text, callback_data, url


class InlineKeyboardMarkup:
    def __init__(self, inline_keyboard):
        self.inline_keyboard = inline_keyboard


class Message(_Obj):
    pass


class CallbackQuery(_Obj):
    pass
