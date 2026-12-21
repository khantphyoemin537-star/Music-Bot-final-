"""
Inline keyboards. Every button maps to a real handler in plugins/controls.py
(player) or plugins/admin.py (admin panel); scripts/check_commands.py verifies
that statically. Callback data stays well under Telegram's 64-byte limit.

Callback format:  ctrl:<action>:<chat_id>[:<arg>]     adm:<action>
"""

from __future__ import annotations

from pyrogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from core.queue import LoopMode

PLAYER_ACTIONS = (
    "pause", "resume", "prev", "skip", "stop", "loop", "shuffle", "queue", "volume",
    "volup", "voldn", "volset", "ppage", "qpage", "back", "close",
)
ADMIN_ACTIONS = ("home", "assistants", "stats", "sudoers", "leaveall", "leaveall_yes")

VOLUME_STEP = 10
VOLUME_PRESETS = (50, 100, 150, 200)


def _cb(action: str, chat_id: int, arg: int | None = None) -> str:
    return f"ctrl:{action}:{chat_id}" + (f":{arg}" if arg is not None else "")


def _btn(text: str, data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text, callback_data=data)


def player_keyboard(chat_id: int, is_paused: bool, loop_mode: LoopMode, volume: int) -> InlineKeyboardMarkup:
    """
    Four rows, as designed. A leading check mark marks the button that matches the
    current state (like a segmented control): paused -> Pause is checked,
    playing -> Resume (i.e. 'playing') is checked.
    """
    pause_label = ("✓ " if is_paused else "") + "⏸ Pause"
    resume_label = ("" if is_paused else "✓ ") + "▶ Resume"
    return InlineKeyboardMarkup(
        [
            [_btn(pause_label, _cb("pause", chat_id)), _btn(resume_label, _cb("resume", chat_id))],
            [
                _btn("⏮ Previous", _cb("prev", chat_id)),
                _btn("⏭ Skip", _cb("skip", chat_id)),
                _btn("⏹ Stop", _cb("stop", chat_id)),
            ],
            [
                _btn(f"🔁 Loop: {loop_mode.label}", _cb("loop", chat_id)),
                _btn("🔀 Shuffle", _cb("shuffle", chat_id)),
            ],
            [_btn("📜 Queue", _cb("queue", chat_id)), _btn(f"🔊 Volume {volume}%", _cb("volume", chat_id))],
        ]
    )


def volume_keyboard(chat_id: int, volume: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                _btn(f"🔉 −{VOLUME_STEP}", _cb("voldn", chat_id)),
                _btn(f"🔊 +{VOLUME_STEP}", _cb("volup", chat_id)),
            ],
            [_btn(("• " if volume == p else "") + f"{p}%", _cb("volset", chat_id, p)) for p in VOLUME_PRESETS],
            [_btn("‹ Back", _cb("back", chat_id))],
        ]
    )


def queue_keyboard(chat_id: int, page: int, pages: int, from_panel: bool) -> InlineKeyboardMarkup:
    nav_action = "ppage" if from_panel else "qpage"
    nav = []
    if page > 0:
        nav.append(_btn("‹ Prev", _cb(nav_action, chat_id, page - 1)))
    if page < pages - 1:
        nav.append(_btn("Next ›", _cb(nav_action, chat_id, page + 1)))
    rows = [nav] if nav else []
    rows.append([_btn("‹ Back", _cb("back", chat_id))] if from_panel else [_btn("✕ Close", _cb("close", chat_id))])
    return InlineKeyboardMarkup(rows)


def close_keyboard(chat_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[_btn("✕ Close", _cb("close", chat_id))]])


def start_keyboard(bot_username: str, support_chat: str = "") -> InlineKeyboardMarkup:
    rows = [
        [InlineKeyboardButton("➕ Add to a group", url=f"https://t.me/{bot_username}?startgroup=true")],
        [_btn("📖 Commands", "show_help")],
    ]
    if support_chat:
        rows.append([InlineKeyboardButton("💬 Support", url=support_chat)])
    return InlineKeyboardMarkup(rows)


def help_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[_btn("‹ Back", "show_start")]])


def admin_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [_btn("🤖 Assistants", "adm:assistants"), _btn("📊 Stats", "adm:stats")],
            [_btn("👑 Access", "adm:sudoers"), _btn("⏹ Leave all VCs", "adm:leaveall")],
        ]
    )


def admin_back_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[_btn("‹ Back", "adm:home")]])


def confirm_leaveall_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [[_btn("Yes, leave all", "adm:leaveall_yes"), _btn("Cancel", "adm:home")]]
    )
