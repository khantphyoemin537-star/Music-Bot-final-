"""
Renders Telegram Premium custom emoji inside bot messages.

Any bot (Premium or not) can send a custom-emoji entity through HTML
parse_mode's <tg-emoji emoji-id="..."> tag, but it needs valid
custom_emoji_id values. Use utils/get_emoji_id.py with your own Premium account
to discover real ids and paste them into PREMIUM_EMOJIS. Every slot has a plain
Unicode fallback, so the bot looks and works fine without any ids.

The fallbacks are deliberately restrained, monochrome-style glyphs to keep the
interface minimal; replace them with anything you like.

    from utils.premium_emoji import pe
    text = f"{pe('play')} <b>Now playing</b>"
"""

from __future__ import annotations

# name -> (custom_emoji_id or None, unicode fallback)
PREMIUM_EMOJIS: dict[str, tuple[str | None, str]] = {
    "play": (None, "▶"),
    "pause": (None, "⏸"),
    "skip": (None, "⏭"),
    "stop": (None, "⏹"),
    "note": (None, "♪"),
    "queue": (None, "☰"),
    "loop": (None, "↻"),
    "shuffle": (None, "⇄"),
    "volume": (None, "◖"),
    "check": (None, "✓"),
    "cross": (None, "✕"),
    "warn": (None, "!"),
    "owner": (None, "♛"),
    "sparkle": (None, "✦"),
    "info": (None, "◆"),
}


def pe(name: str) -> str:
    """Returns an HTML snippet for message text using parse_mode=HTML."""
    emoji_id, fallback = PREMIUM_EMOJIS.get(name, (None, "•"))
    if emoji_id:
        return f'<tg-emoji emoji-id="{emoji_id}">{fallback}</tg-emoji>'
    return fallback
