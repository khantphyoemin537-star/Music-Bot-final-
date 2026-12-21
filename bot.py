"""
Entrypoint. Run with:  python bot.py

Startup order (chosen so Render's health check passes quickly and a slow
dependency can never block the process):
  1. configuration + logging (secrets are redacted from every log line);
  2. the HTTP health server on $PORT (Render needs a bound port);
  3. MongoDB (a failure is logged and retried in the background, not fatal);
  4. the bot client - created inside the running event loop;
  5. assistants load in the background (they depend on the database);
  6. assistant health monitor, player housekeeping, optional keep-alive ping.

Shutdown (SIGTERM from Render, Ctrl+C): leave all voice chats, stop assistants,
stop the bot, close MongoDB, stop the health server - each step time-bounded.
"""

from __future__ import annotations

import asyncio
import logging
import os
import sys

try:
    import config
except RuntimeError as exc:  # ConfigError: print something readable instead of a traceback
    print(f"\nConfiguration error: {exc}\n", file=sys.stderr)
    raise SystemExit(1)

import database.mongo as db
from core import calls, playback
from core.assistants import pool
from core.panel import panel
from core.queue import players
from utils.errors import DatabaseUnavailable
from utils.security import install_log_redaction

logging.basicConfig(
    level=getattr(logging, config.LOG_LEVEL, logging.INFO),
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
)
install_log_redaction()
logging.getLogger("pyrogram").setLevel(logging.WARNING)
log = logging.getLogger("bot")


# ---------------------------------------------------------------- health server
class HealthServer:
    """Tiny aiohttp server so Render sees a bound port. /health is liveness only;
    /status adds counts (no names, no secrets)."""

    def __init__(self) -> None:
        self.runner = None

    async def _health(self, _request):
        from aiohttp import web

        return web.json_response({"status": "ok"})

    async def _status(self, _request):
        from aiohttp import web

        statuses = pool.status()
        return web.json_response(
            {
                "status": "ok",
                "database": db.status()["connected"],
                "assistants_total": len(statuses),
                "assistants_online": sum(1 for s in statuses if s["state"] == "online"),
                "active_playback": len(players.active_chats()),
            }
        )

    async def start(self) -> None:
        from aiohttp import web

        app = web.Application()
        app.router.add_get("/", self._health)
        app.router.add_get("/health", self._health)
        app.router.add_get("/status", self._status)
        self.runner = web.AppRunner(app, access_log=None)
        await self.runner.setup()
        await web.TCPSite(self.runner, "0.0.0.0", config.PORT).start()
        log.info("Health server listening on :%s", config.PORT)

    async def stop(self) -> None:
        if self.runner is not None:
            await self.runner.cleanup()


# ---------------------------------------------------------------- background tasks
def _spawn(coro, name: str) -> asyncio.Task:
    task = asyncio.create_task(coro, name=name)

    def _done(t: asyncio.Task) -> None:
        if not t.cancelled() and t.exception() is not None:
            log.error("Background task %s crashed", name, exc_info=t.exception())

    task.add_done_callback(_done)
    return task


async def bootstrap_assistants() -> None:
    """Load saved assistants once the database is reachable (retries with backoff)."""
    delay = 5.0
    while True:
        try:
            saved = await db.get_assistants()
            break
        except DatabaseUnavailable:
            log.error("Database unavailable while loading assistants; retrying in %.0fs", delay)
            await asyncio.sleep(delay)
            await db.reconnect_if_needed()
            delay = min(delay * 2, 120.0)
    if saved:
        log.info("Starting %d saved assistant(s)...", len(saved))
        await pool.start_all(saved)
    else:
        log.warning("No assistants configured yet: /play can't join voice chats until the owner runs /addassistant.")


async def db_watchdog() -> None:
    while True:
        await asyncio.sleep(60)
        if not db.status()["connected"]:
            if await db.reconnect_if_needed():
                log.info("Database connection restored")


async def keepalive_loop(url: str) -> None:
    import aiohttp

    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20)) as session:
        while True:
            await asyncio.sleep(600)
            try:
                async with session.get(url) as response:
                    log.debug("Keep-alive ping -> HTTP %s", response.status)
            except Exception as exc:
                log.warning("Keep-alive ping failed: %s", type(exc).__name__)


def purge_downloads() -> int:
    """Delete leftover Telegram downloads (the in-memory queue is empty at boot/shutdown)."""
    removed = 0
    try:
        for name in os.listdir(config.DOWNLOAD_DIR):
            path = os.path.join(config.DOWNLOAD_DIR, name)
            if name.startswith("tg_") and os.path.isfile(path):
                try:
                    os.remove(path)
                    removed += 1
                except OSError as exc:
                    log.warning("Could not delete %s: %s", name, exc)
    except FileNotFoundError:
        pass
    return removed


def _log_call_api() -> None:
    try:
        api = calls.inspect_api()
    except Exception as exc:
        log.error("Could not inspect py-tgcalls: %s", exc)
        return
    if api["missing_required"] or api["event_mechanism"] is None:
        log.error(
            "py-tgcalls API check FAILED (missing: %s, events: %s). Run scripts/verify_env.py.",
            api["missing_required"], api["event_mechanism"],
        )
    else:
        log.info("py-tgcalls API check OK: %s", api["operations"])


# ---------------------------------------------------------------- main
async def main() -> None:
    from pyrogram import Client, idle

    config.ensure_dirs()
    purge_downloads()

    health = HealthServer()
    await health.start()

    if not await db.connect():
        log.error("MongoDB is not reachable yet; continuing in degraded mode and retrying in the background")

    # Created here (inside the running loop), never at import time.
    bot = Client(
        name="music_bot",
        api_id=config.API_ID,
        api_hash=config.API_HASH,
        bot_token=config.BOT_TOKEN,
        plugins=dict(root="plugins"),
        in_memory=True,
    )
    await bot.start()

    pool.bot = bot
    pool.on_stream_end = playback.handle_stream_end
    pool.on_chat_closed = playback.handle_call_closed
    pool.on_assistant_lost = playback.handle_assistant_lost
    panel.bind(bot)
    playback.notifier = panel
    _log_call_api()

    panel.start()
    pool.start_monitor()
    tasks = [_spawn(bootstrap_assistants(), "bootstrap-assistants"), _spawn(db_watchdog(), "db-watchdog")]
    if config.KEEPALIVE_URL:
        tasks.append(_spawn(keepalive_loop(config.KEEPALIVE_URL), "keepalive"))

    me = await bot.get_me()
    log.info("%s is up as @%s", config.BOT_NAME, me.username)

    await idle()

    log.info("Shutting down...")
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    await panel.stop()
    try:
        await asyncio.wait_for(playback.leave_all(), timeout=20)
    except asyncio.TimeoutError:
        log.warning("Timed out while leaving voice chats")
    try:
        await asyncio.wait_for(pool.shutdown(), timeout=25)
    except asyncio.TimeoutError:
        log.warning("Timed out while stopping assistants")
    purge_downloads()
    try:
        await asyncio.wait_for(bot.stop(), timeout=10)
    except Exception as exc:
        log.warning("Bot stop raised %s", type(exc).__name__)
    await db.close()
    await health.stop()
    log.info("Bye")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
