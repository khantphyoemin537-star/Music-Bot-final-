from __future__ import annotations

import html


def esc(text: object) -> str:
    """HTML-escape any user/remote-controlled text before it goes into a message."""
    return html.escape("" if text is None else str(text), quote=False)


def esc_attr(text: object) -> str:
    """Escape for use inside an HTML attribute value (e.g. href)."""
    return html.escape("" if text is None else str(text), quote=True)


def format_duration(seconds: int | float | None) -> str:
    if not seconds:
        return "LIVE"
    seconds = int(seconds)
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    if h:
        return f"{h}:{m:02d}:{s:02d}"
    return f"{m}:{s:02d}"


def format_clock(seconds: int | float | None) -> str:
    """Like format_duration but 0 renders as 0:00 (used for elapsed time)."""
    seconds = max(0, int(seconds or 0))
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def truncate(text: str | None, length: int = 45) -> str:
    text = text or ""
    return text if len(text) <= length else text[: length - 1].rstrip() + "…"


def progress_bar(elapsed: int | float, total: int | float, width: int = 14) -> str:
    """Fixed-width bar; callers wrap it in <pre>/<code> so it stays aligned."""
    if not total:
        return "▰" * width
    ratio = max(0.0, min(1.0, elapsed / total))
    filled = int(round(ratio * width))
    return "▰" * filled + "▱" * (width - filled)


def format_uptime(seconds: int | float) -> str:
    seconds = max(0, int(seconds))
    d, rem = divmod(seconds, 86400)
    h, rem = divmod(rem, 3600)
    m, s = divmod(rem, 60)
    if d:
        return f"{d}d {h}h {m}m"
    if h:
        return f"{h}h {m}m {s}s"
    return f"{m}m {s}s"


def human_size(num_bytes: int | float) -> str:
    size = float(num_bytes)
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} GB"
