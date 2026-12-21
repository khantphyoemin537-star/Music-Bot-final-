class PyTgCalls:
    def __init__(self, client):
        self.client = client

    async def start(self):
        pass

    async def play(self, chat_id, stream):
        pass

    async def pause(self, chat_id):
        pass

    async def resume(self, chat_id):
        pass

    async def change_volume_call(self, chat_id, volume):
        pass

    async def leave_call(self, chat_id):
        pass

    def on_update(self, flt=None):
        def deco(fn):
            return fn
        return deco
