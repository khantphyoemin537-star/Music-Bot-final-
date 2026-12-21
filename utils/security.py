"""
Input validation and secret-handling helpers.

* ``validate_public_url``  - rejects anything that is not a plain http(s) URL
  pointing at a public host (SSRF guard for user-supplied links).
* ``host_in``              - exact / sub-domain host matching (no substring tricks).
* ``safe_filename``        - turns a sender-controlled file name into a safe one.
* ``RedactingFilter``      - scrubs secrets from every log record.
"""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import os
import re
import socket
from urllib.parse import ParseResult, urlparse

import config
from utils.errors import UserError

MAX_URL_LENGTH = 2048
_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f\u200b-\u200f\u202a-\u202e\u2066-\u2069]")
_WHITESPACE = re.compile(r"\s+")


# ---------------------------------------------------------------- text
def clean_text(value: str | None, max_len: int = 200) -> str:
    """Strip control / bidi-override characters and collapse whitespace."""
    if not value:
        return ""
    value = _CONTROL_CHARS.sub("", str(value))
    value = _WHITESPACE.sub(" ", value).strip()
    return value[:max_len]


def safe_filename(name: str | None, fallback: str = "file", max_len: int = 80) -> str:
    """Return a file name that cannot escape its directory."""
    base = os.path.basename((name or "").replace("\\", "/"))
    base = _CONTROL_CHARS.sub("", base)
    base = re.sub(r"[^A-Za-z0-9._ -]", "_", base).strip(" .")
    if not base or base in (".", ".."):
        base = fallback
    stem, ext = os.path.splitext(base)
    ext = ext[:10]
    return (stem[: max_len - len(ext)] or fallback) + ext


# ---------------------------------------------------------------- URLs
def parse_http_url(url: str) -> ParseResult:
    """Parse and structurally validate a URL. Raises UserError on anything odd."""
    url = (url or "").strip()
    if not url or len(url) > MAX_URL_LENGTH:
        raise UserError("That link is empty or too long.")
    if _CONTROL_CHARS.search(url) or any(c.isspace() for c in url):
        raise UserError("That link contains invalid characters.")
    try:
        parsed = urlparse(url)
        _ = parsed.port  # raises ValueError on a bad port
    except ValueError:
        raise UserError("That link is malformed.") from None
    if parsed.scheme.lower() not in ("http", "https"):
        raise UserError("Only http(s) links are supported.")
    if not parsed.hostname:
        raise UserError("That link has no host name.")
    if parsed.username or parsed.password:
        raise UserError("Links with embedded credentials are not allowed.")
    return parsed


def host_in(host: str | None, domains: tuple[str, ...]) -> bool:
    """True if ``host`` equals one of ``domains`` or is a sub-domain of it."""
    host = (host or "").lower().rstrip(".")
    return any(host == d or host.endswith("." + d) for d in domains)


def _ip_is_public(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return ip.is_global and not ip.is_multicast


async def validate_public_url(url: str) -> ParseResult:
    """
    Validate ``url`` and make sure *every* address its host resolves to is public.

    Note: DNS can change between this check and the actual fetch (rebinding);
    this guard blocks the practical attacks (loopback, link-local metadata
    endpoints, RFC1918, CGNAT) but is not a substitute for network egress
    rules on hardened deployments.
    """
    parsed = parse_http_url(url)
    if config.ALLOW_PRIVATE_URLS:
        return parsed

    host = parsed.hostname or ""
    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        literal = None

    if literal is not None:
        if not _ip_is_public(literal):
            raise UserError("That link points to a private or reserved address.")
        return parsed

    try:
        loop = asyncio.get_running_loop()
        infos = await asyncio.wait_for(
            loop.getaddrinfo(host, parsed.port or (443 if parsed.scheme == "https" else 80),
                             type=socket.SOCK_STREAM),
            timeout=8,
        )
    except (socket.gaierror, asyncio.TimeoutError, OSError):
        raise UserError("I couldn't resolve that link's host name.") from None

    addresses = {info[4][0] for info in infos}
    if not addresses:
        raise UserError("I couldn't resolve that link's host name.")
    for address in addresses:
        try:
            ip = ipaddress.ip_address(address.split("%")[0])
        except ValueError:
            raise UserError("That link resolved to an invalid address.") from None
        if not _ip_is_public(ip):
            raise UserError("That link points to a private or reserved address.")
    return parsed


# ---------------------------------------------------------------- redaction
_extra_secrets: set[str] = set()

_PATTERNS = [
    (re.compile(r"\b\d{6,12}:[A-Za-z0-9_-]{30,}\b"), "<bot-token>"),
    (re.compile(r"(mongodb(?:\+srv)?://)[^/\s:@]+:[^@\s]+@"), r"\1<user>:<password>@"),
    (re.compile(r"[A-Za-z0-9_\-+=/]{200,}"), "<redacted-long-token>"),
]


def register_secret(value: str | None) -> None:
    """Make ``redact`` scrub this exact value (e.g. a session string)."""
    if value and len(value) >= 8:
        _extra_secrets.add(value)


def redact(text: str) -> str:
    for secret in list(_extra_secrets) + config.secret_values():
        if secret and secret in text:
            text = text.replace(secret, "<redacted>")
    for pattern, repl in _PATTERNS:
        text = pattern.sub(repl, text)
    return text


class RedactingFilter(logging.Filter):
    """Scrub secrets from every record that passes through a handler."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:  # malformed format string: keep original, still redact below
            message = str(record.msg)
        redacted = redact(message)
        if redacted != message or record.args:
            record.msg = redacted
            record.args = ()
        if record.exc_info and record.exc_info[1] is not None and not record.exc_text:
            import traceback

            record.exc_text = redact("".join(traceback.format_exception(*record.exc_info)))
            record.exc_info = None
        return True


def install_log_redaction() -> None:
    flt = RedactingFilter()
    root = logging.getLogger()
    for handler in root.handlers:
        handler.addFilter(flt)
