"""
Run this LOCALLY (not on Render) to log into an assistant userbot account and
print a session string. Paste the result into /addassistant in the bot's DM.

  pip install kurigram tgcrypto
  python generate_session.py

You'll be asked for your API_ID/API_HASH (same ones the bot uses, from
https://my.telegram.org) and then to log in with the phone number, login
code, and 2FA password (if set) of the account you want to use as an
assistant.

Keep the printed string secret -- it grants full access to that account.
Use an account you own and are comfortable running as an automated voice
chat participant; being added to many voice chats at once can draw
Telegram's anti-spam attention, so don't overload a single account.
"""

from pyrogram import Client

api_id = int(input("API_ID: ").strip())
api_hash = input("API_HASH: ").strip()

with Client("assistant_session_gen", api_id=api_id, api_hash=api_hash, in_memory=True) as app:
    session_string = app.export_session_string()
    print("\nYour session string (keep it secret):\n")
    print(session_string)
