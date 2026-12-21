"""
One-off utility -- run this LOCALLY with the owner's own Telegram Premium
account (not the bot, not an assistant) to discover custom_emoji_id values.

How to use:
  1. pip install kurigram tgcrypto
  2. python utils/get_emoji_id.py
  3. Log in with your Premium account when prompted (phone number + code).
  4. In Telegram, open "Saved Messages" and send any premium/animated emoji.
  5. This script prints its custom_emoji_id -- copy that into
     utils/premium_emoji.py under PREMIUM_EMOJIS.
  6. Ctrl+C to stop, then delete the generated .session file if this was a
     one-time machine.
"""

import asyncio

from pyrogram import Client, filters
from pyrogram.enums import MessageEntityType

API_ID = int(input("API_ID: ").strip())
API_HASH = input("API_HASH: ").strip()

app = Client("emoji_id_finder", api_id=API_ID, api_hash=API_HASH)


@app.on_message(filters.me & filters.chat("me"))
async def catch(_, message):
    if not message.entities:
        return
    for entity in message.entities:
        if entity.type == MessageEntityType.CUSTOM_EMOJI:
            piece = message.text[entity.offset : entity.offset + entity.length]
            print(f"{piece}  ->  custom_emoji_id = {entity.custom_emoji_id}")


async def main():
    async with app:
        print("Listening on Saved Messages... send a premium emoji there now.")
        await asyncio.Event().wait()


if __name__ == "__main__":
    asyncio.run(main())
