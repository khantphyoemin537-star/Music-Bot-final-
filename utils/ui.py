"""
All user-facing message layouts in one place, so the whole bot shares one
visual language:

  * a bold UPPERCASE title line with a single glyph;
  * the track title in bold, the artist/source in italics;
  * aligned facts inside <pre> blocks (monospace, dark panel in Telegram);
  * status lines that start with a restrained glyph (✓ ✕ !), never a row of emoji.

Every function returns an HTML string. Anything that comes from a user or a
remote service (titles, names, labels, error text) is escaped here with ``esc``;
callers pass raw text.
"""

from __future__ import annotations

import config
from core.queue import ChatPlayer, Track
from utils.compat import mention
from utils.formatters import (
    esc,
    esc_attr,
    format_clock,
    format_duration,
    format_uptime,
    progress_bar,
    truncate,
)
from utils.premium_emoji import pe

PLATFORM_LABELS = {"youtube": "YouTube", "spotify": "Spotify", "direct": "Direct link", "telegram": "Telegram"}
QUEUE_PAGE_SIZE = 8


# ---------------------------------------------------------------- status lines
def success(message: str) -> str:
    return f"{pe('check')} {esc(message)}"


def error(message: str) -> str:
    return f"{pe('cross')} {esc(message)}"


def warning(message: str) -> str:
    return f"{pe('warn')} {esc(message)}"


def info(message: str) -> str:
    return f"{pe('note')} {esc(message)}"


def _who(track: Track) -> str:
    """'Requested by <mention>' with a bounded name (captions are limited to 1024 characters)."""
    return f"Requested by {mention(track.requested_by_id, truncate(track.requested_by or 'someone', 32))}"


def _title(glyph: str, text: str) -> str:
    return f"{pe(glyph)} <b>{esc(text.upper())}</b>"


def _pre(rows: list[tuple[str, str]]) -> str:
    width = max(len(label) for label, _ in rows) + 2
    return "<pre>" + "\n".join(f"{esc(label.ljust(width))}{esc(value)}" for label, value in rows) + "</pre>"


def _source_line(track: Track) -> str:
    parts = [truncate(track.artist, 60), PLATFORM_LABELS.get(track.platform, track.platform)]
    if track.is_video:
        parts.append("Video")
    return " · ".join(esc(p) for p in parts if p)


# ---------------------------------------------------------------- player
def player_card(player: ChatPlayer, track: Track) -> str:
    paused = player.is_paused
    elapsed = player.elapsed()
    if track.duration:
        progress = f"{progress_bar(elapsed, track.duration)}\n{format_clock(elapsed)} / {format_duration(track.duration)}"
    else:
        progress = f"{progress_bar(1, 0)}\nLIVE · {format_clock(elapsed)}"

    up_next = len(player.queue)
    facts = [
        ("Status", "Paused" if paused else "Playing"),
        ("Up next", f"{up_next} track{'s' if up_next != 1 else ''}" if up_next else "Nothing queued"),
        ("Loop", player.loop_mode.label),
        ("Volume", f"{player.volume}%"),
    ]
    lines = [
        _title("pause" if paused else "play", "Paused" if paused else "Now playing"),
        "",
        f"<b>{esc(truncate(track.title, 70))}</b>",
        f"<i>{_source_line(track)}</i>",
        "",
        f"<pre>{esc(progress)}</pre>",
        _pre(facts),
        _who(track),
    ]
    if track.webpage_url and track.platform in ("youtube", "spotify"):
        lines.append(f'<a href="{esc_attr(track.webpage_url)}">Source</a>')
    return "\n".join(lines)


def queued_card(track: Track, position: int) -> str:
    rows = [("Position", f"#{position}"), ("Duration", format_duration(track.duration) if track.duration else "—")]
    return "\n".join(
        [
            _title("queue", "Added to queue"),
            "",
            f"<b>{esc(truncate(track.title, 70))}</b>",
            f"<i>{_source_line(track)}</i>",
            "",
            _pre(rows),
            _who(track),
        ]
    )


def playlist_queued(started: Track | None, queued: int, rejected: int, first_position: int, limit: int) -> str:
    lines = [_title("queue", "Playlist added"), ""]
    if started is not None:
        lines.append(f"Now playing <b>{esc(truncate(started.title, 60))}</b>")
    if queued:
        where = f" starting at #{first_position}" if first_position else ""
        lines.append(f"{queued} track{'s' if queued != 1 else ''} queued{where}")
    if rejected:
        lines.append(f"{pe('warn')} {rejected} skipped, the queue is limited to {limit} tracks")
    return "\n".join(lines)


def track_failed(track: Track, reason: str) -> str:
    return f"{pe('cross')} Skipped <b>{esc(truncate(track.title, 50))}</b>\n<i>{esc(reason)}</i>"


# ---------------------------------------------------------------- queue
def queue_view(player: ChatPlayer, page: int = 0) -> tuple[str, int, int]:
    """Returns (html, clamped_page, page_count)."""
    current = player.current
    if current is None:
        return empty_queue(), 0, 1

    upcoming = list(player.queue)
    pages = max(1, -(-len(upcoming) // QUEUE_PAGE_SIZE))
    page = max(0, min(page, pages - 1))
    start = page * QUEUE_PAGE_SIZE

    lines = [
        _title("queue", "Queue"),
        "",
        "<i>Now playing</i>",
        f"<b>{esc(truncate(current.title, 60))}</b>  ·  {esc(format_duration(current.duration))}",
        "",
    ]
    if not upcoming:
        lines.append("The queue is empty. Add more with /play.")
    else:
        rows = []
        for index, track in enumerate(upcoming[start : start + QUEUE_PAGE_SIZE], start=start + 1):
            rows.append(f"{index:>2}  {truncate(track.title, 30):<30}  {format_duration(track.duration):>5}")
        total = sum(t.duration for t in upcoming)
        lines.append(f"<i>Up next · {len(upcoming)} track{'s' if len(upcoming) != 1 else ''}"
                     f"{' · ' + format_uptime_short(total) if total else ''}</i>")
        lines.append("<pre>" + "\n".join(esc(r) for r in rows) + "</pre>")
        if pages > 1:
            lines.append(f"Page {page + 1} of {pages}")
    return "\n".join(lines), page, pages


def format_uptime_short(seconds: int) -> str:
    minutes = seconds // 60
    hours, minutes = divmod(minutes, 60)
    return f"{hours}h {minutes}m" if hours else f"{minutes} min"


def empty_queue() -> str:
    return "\n".join(
        [
            _title("queue", "Nothing playing"),
            "",
            "The queue is empty.",
            "Start with /play followed by a song name or link.",
        ]
    )


def no_voice_chat() -> str:
    return "\n".join(
        [
            _title("warn", "No active voice chat"),
            "",
            "Start a voice chat in this group, then send /play again.",
        ]
    )


def volume_panel(player: ChatPlayer) -> str:
    return "\n".join(
        [
            _title("volume", "Volume"),
            "",
            f"<b>{player.volume}%</b>",
            f"<pre>{esc(progress_bar(player.volume, 200, 14))}</pre>",
            "Range 1–200%.",
        ]
    )


# ---------------------------------------------------------------- end states
def stopped() -> str:
    return f"{pe('stop')} <b>Playback stopped</b>\nThe queue was cleared."


def queue_finished(aborted: bool = False) -> str:
    if aborted:
        return f"{pe('warn')} <b>Playback stopped</b>\nSeveral tracks in a row could not be played, so I left the voice chat."
    return f"{pe('stop')} <b>Queue finished</b>\nI left the voice chat."


def assistant_lost(label: str) -> str:
    return (
        f"{pe('warn')} <b>Playback interrupted</b>\n"
        f"The assistant <code>{esc(label)}</code> disconnected. Queue cleared; use /play to start again."
    )


def call_closed() -> str:
    return f"{pe('stop')} <b>Voice chat ended</b>\nPlayback stopped and the queue was cleared."


# ---------------------------------------------------------------- start / help
def start_text() -> str:
    return "\n".join(
        [
            f"{pe('sparkle')} <b>{esc(config.BOT_NAME)}</b>",
            "",
            "Music for group voice chats.",
            "YouTube · Spotify · direct links · your own files.",
            "",
            "Add me to a group, start a voice chat and send <code>/play</code> with a song name or link.",
        ]
    )


def start_text_group() -> str:
    return f"{pe('note')} Send <code>/play</code> with a song name or link to start the music. /help lists everything."


def help_text(is_sudo: bool = False) -> str:
    sections = [
        f"{pe('sparkle')} <b>{esc(config.BOT_NAME.upper())} · COMMANDS</b>",
        "",
        "<b>Play</b>",
        "/play <i>song, link or reply to a file</i>",
        "/vplay <i>same, with video</i>",
        "",
        "<b>Control</b>",
        "/pause · /resume · /skip · /previous · /stop",
        "/queue · /shuffle · /clearqueue",
        "/loop <i>off | single | queue</i>",
        "/volume <i>1–200</i>",
        "/setplaymode <i>everyone | admin</i>",
        "",
        "<i>Controls are for chat admins unless an admin runs</i> /setplaymode everyone<i>.</i>",
    ]
    if is_sudo:
        sections += [
            "",
            "<b>Owner &amp; sudo</b>",
            "/admin · /stats · /assistants",
            "/addassistant <i>&lt;session&gt; [label]</i> · /removeassistant <i>&lt;label&gt;</i>",
            "/addsudo · /delsudo · /sudoers",
            "/broadcast <i>(reply; add</i> users <i>or</i> all<i>)</i> · /leaveallvc",
        ]
    return "\n".join(sections)


# ---------------------------------------------------------------- admin
_STATE_GLYPH = {"online": "●", "starting": "◌", "offline": "○", "failed": "✕", "stopped": "○"}


def assistants_view(statuses: list[dict], limit: int) -> str:
    if not statuses:
        return "\n".join(
            [
                _title("owner", "Assistants"),
                "",
                "No assistant accounts yet.",
                "Add one in a private chat: <code>/addassistant &lt;session&gt; [label]</code>",
            ]
        )
    rows = [
        f"{_STATE_GLYPH.get(s['state'], '○')} {s['label'][:14]:<14} {s['state']:<8} {s['active_chats']}/{limit} VC"
        for s in statuses
    ]
    online = sum(1 for s in statuses if s["state"] == "online")
    lines = [
        _title("owner", "Assistants"),
        "",
        f"{online} of {len(statuses)} online",
        "<pre>" + "\n".join(esc(r) for r in rows) + "</pre>",
    ]
    problems = [s for s in statuses if s.get("error") and s["state"] != "online"]
    for s in problems:
        lines.append(f"{pe('warn')} <code>{esc(s['label'])}</code>: {esc(s['error'])}")
    return "\n".join(lines)


def stats_view(data: dict) -> str:
    rows = [
        ("Users", str(data["users"])),
        ("Chats", str(data["chats"])),
        ("Playing now", str(data["playing"])),
        ("Assistants", f"{data['assistants_online']}/{data['assistants_total']} online"),
        ("Database", data["database"]),
        ("Uptime", format_uptime(data["uptime"])),
    ]
    if data.get("memory"):
        rows.append(("Memory", data["memory"]))
    lines = [_title("sparkle", "Statistics"), "", _pre(rows)]
    if data.get("versions"):
        lines.append(f"<i>{esc(data['versions'])}</i>")
    return "\n".join(lines)


def sudoers_view(owner_id: int, sudoers: list[int]) -> str:
    lines = [_title("owner", "Access"), "", f"Owner  <code>{owner_id}</code>", ""]
    if sudoers:
        lines.append(f"<b>Sudo users</b> ({len(sudoers)})")
        lines += [f"<code>{uid}</code>" for uid in sudoers]
    else:
        lines.append("No sudo users yet. Owner can add one with /addsudo.")
    return "\n".join(lines)


def admin_home(playing: int, online: int, total: int) -> str:
    return "\n".join(
        [
            _title("owner", "Admin"),
            "",
            _pre([("Playing now", str(playing)), ("Assistants", f"{online}/{total} online")]),
            "Choose a section below.",
        ]
    )
