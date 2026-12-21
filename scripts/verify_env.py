#!/usr/bin/env python3
"""
Verify the *installed* libraries against what this bot needs. Run it where the bot runs:

    python scripts/verify_env.py              # offline checks (imports, APIs, ffmpeg, config)
    python scripts/verify_env.py --online     # + MongoDB ping, a real yt-dlp lookup, Spotify token

On Render use the service's Shell tab. It only introspects the installed packages; it never
starts a Telegram session or joins a voice chat. Exit code 1 if anything FAILs.

PASS = confirmed here. WARN = could not be confirmed / worth knowing. FAIL = the bot will not work.
"""

from __future__ import annotations

import argparse
import asyncio
import importlib
import inspect
import os
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

results: list[tuple[str, str, str]] = []


def record(level: str, title: str, detail: str = "") -> None:
    results.append((level, title, detail))
    print(f"[{level}] {title}" + (f" - {detail}" if detail else ""))


def dist(name: str) -> str | None:
    from importlib import metadata

    try:
        return metadata.version(name)
    except metadata.PackageNotFoundError:
        return None


def check_python() -> None:
    v = sys.version_info
    record("PASS" if v >= (3, 10) else "FAIL", f"Python {v.major}.{v.minor}.{v.micro}", "needs >= 3.10")


def check_distributions() -> None:
    for name, required in (("kurigram", True), ("py-tgcalls", True), ("motor", True), ("aiohttp", True),
                           ("yt-dlp", True), ("tgcrypto", False), ("cryptography", False), ("python-dotenv", True)):
        version = dist(name)
        if version:
            record("PASS", f"{name} {version}")
        else:
            record("FAIL" if required else "WARN", f"{name} is not installed")
    if dist("pyrogram"):
        record("FAIL", "the original 'pyrogram' distribution is installed next to Kurigram",
               "both provide the 'pyrogram' module and overwrite each other; `pip uninstall pyrogram` then reinstall kurigram")
    pymongo = dist("pymongo")
    if pymongo:
        record("PASS", f"pymongo {pymongo}")
    if dist("motor"):
        record("WARN", "Motor is installed",
               "MongoDB has announced Motor's deprecation in favour of PyMongo's async API; it works today, plan a migration")


def check_pyrogram() -> None:
    try:
        pyrogram = importlib.import_module("pyrogram")
    except ImportError as exc:
        record("FAIL", "import pyrogram", str(exc))
        return
    record("PASS", f"import pyrogram (version {getattr(pyrogram, '__version__', '?')})")
    client_methods = ["send_message", "send_photo", "edit_message_text", "edit_message_caption", "delete_messages",
                      "get_chat_member", "get_chat", "create_chat_invite_link", "join_chat", "download_media",
                      "get_me", "start", "stop", "on_message", "on_callback_query"]
    missing = [m for m in client_methods if not hasattr(pyrogram.Client, m)]
    record("FAIL" if missing else "PASS", "Client methods used by the bot", f"missing: {missing}" if missing else "all present")
    msg_methods = ["reply_text", "edit_text", "edit_caption", "edit_reply_markup", "delete", "copy"]
    types = pyrogram.types
    missing = [m for m in msg_methods if not hasattr(types.Message, m)]
    record("FAIL" if missing else "PASS", "Message methods used by the bot", f"missing: {missing}" if missing else "all present")
    record("PASS" if hasattr(types.CallbackQuery, "answer") else "FAIL", "CallbackQuery.answer")
    for enum_name in ("ParseMode", "ChatType", "ChatMemberStatus"):
        record("PASS" if hasattr(pyrogram.enums, enum_name) else "FAIL", f"pyrogram.enums.{enum_name}")
    try:
        params = inspect.signature(pyrogram.Client.send_message).parameters
        if "link_preview_options" in params:
            record("PASS", "link previews: link_preview_options (new API)")
        elif "disable_web_page_preview" in params:
            record("PASS", "link previews: disable_web_page_preview (legacy API)")
        else:
            record("WARN", "no link-preview option found", "previews stay enabled; harmless")
    except (TypeError, ValueError):
        record("WARN", "could not inspect Client.send_message")


def check_pytgcalls() -> None:
    try:
        from core import calls
    except Exception as exc:
        record("FAIL", "import core.calls", f"{type(exc).__name__}: {exc}")
        return
    try:
        api = calls.inspect_api()
    except Exception as exc:
        record("FAIL", "py-tgcalls API inspection", str(exc))
        return
    for op, name in api["operations"].items():
        level = "PASS" if name else ("WARN" if op == "volume" else "FAIL")
        record(level, f"py-tgcalls operation '{op}'", name or "not offered by this version")
    record("PASS" if api["event_mechanism"] else "FAIL", "stream-end events", api["event_mechanism"] or "neither on_update nor on_stream_end exists")
    params = api["media_stream_params"]
    for needed in ("audio_parameters", "video_parameters", "video_flags", "headers"):
        record("PASS" if needed in params else "FAIL", f"MediaStream accepts '{needed}'")
    record("PASS" if api["has_flags_ignore"] else "FAIL", "MediaStream.Flags.IGNORE")
    record("PASS" if api["audio_quality_members"] else "FAIL", "AudioQuality members", ", ".join(api["audio_quality_members"]))
    record("PASS" if api["has_sd_480p"] else "WARN", "VideoQuality.SD_480p")
    record("WARN", "event class names are matched by name",
           "StreamEnded/StreamAudioEnded/StreamVideoEnded and ChatUpdate; cannot be confirmed without a live call")


def check_system() -> None:
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg:
        out = subprocess.run([ffmpeg, "-version"], capture_output=True, text=True).stdout.splitlines()
        record("PASS", "ffmpeg", out[0] if out else ffmpeg)
    else:
        record("FAIL", "ffmpeg not found on PATH")
    runtimes = [r for r in ("deno", "node", "bun") if shutil.which(r)]
    record("PASS" if runtimes else "WARN", "JavaScript runtime for yt-dlp",
           ", ".join(runtimes) if runtimes else "none found; recent yt-dlp releases may need one for YouTube "
           "(see https://github.com/yt-dlp/yt-dlp/wiki/EJS). Use --online to find out for sure")


def check_config() -> None:
    try:
        import config
    except Exception as exc:
        record("FAIL", "configuration", str(exc).replace("\n", " "))
        return
    record("PASS", "required environment variables present")
    record("PASS" if config.SESSION_ENCRYPTION_KEY else "WARN", "SESSION_ENCRYPTION_KEY",
           "set" if config.SESSION_ENCRYPTION_KEY else "not set: assistant sessions are stored unencrypted in MongoDB")
    record("PASS" if (config.SPOTIFY_CLIENT_ID and config.SPOTIFY_CLIENT_SECRET) else "WARN", "Spotify credentials",
           "set" if config.SPOTIFY_CLIENT_ID else "not set: Spotify links are disabled")
    if config.YT_COOKIES_FILE:
        record("PASS" if os.path.isfile(config.YT_COOKIES_FILE) else "FAIL", "YT_COOKIES_FILE", config.YT_COOKIES_FILE)


async def check_online() -> None:
    try:
        import config
    except Exception:
        return
    import database.mongo as db

    ok = await db.connect(attempts=1)
    record("PASS" if ok else "FAIL", "MongoDB ping + indexes", "" if ok else "not reachable with MONGO_URI")
    await db.close()

    try:
        from platforms import youtube

        info = await youtube._run("ytsearch1:lofi hip hop", False)
        record("PASS", "yt-dlp YouTube lookup", f"got a stream for: {info.get('title', '?')[:50]}")
    except Exception as exc:
        record("FAIL", "yt-dlp YouTube lookup", getattr(exc, "message", str(exc)))

    if config.SPOTIFY_CLIENT_ID and config.SPOTIFY_CLIENT_SECRET:
        try:
            import aiohttp
            from platforms import spotify

            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15)) as session:
                await spotify._get_token(session)
            record("PASS", "Spotify client-credentials token")
        except Exception as exc:
            record("FAIL", "Spotify client-credentials token", getattr(exc, "message", str(exc)))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--online", action="store_true", help="also test MongoDB, YouTube and Spotify over the network")
    args = parser.parse_args()

    check_python()
    check_distributions()
    check_pyrogram()
    check_config()
    check_pytgcalls()
    check_system()
    if args.online:
        asyncio.run(check_online())

    fails = sum(1 for level, _, _ in results if level == "FAIL")
    warns = sum(1 for level, _, _ in results if level == "WARN")
    print(f"\n{len(results) - fails - warns} passed, {warns} warning(s), {fails} failure(s)")
    print("NOTE: passing does not prove live voice-chat streaming works; test /play in a real group.")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
