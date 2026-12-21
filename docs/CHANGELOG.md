# Changelog - upgrade of the original project

IDs refer to the findings in [AUDIT.md](AUDIT.md). The original architecture (bot + assistant pool + py-tgcalls +
MongoDB, same folders, same collections) is preserved.

## Bugs fixed

| ID | Fix |
|---|---|
| C1 | `/pause /resume /skip /stop` (+ `/previous`) are real commands, sharing one code path with the buttons. |
| C2 | The bot `Client` and the Motor client are created inside the running event loop (`bot.main()`, `database.connect()`), never at import time. |
| C3 | A track becomes `current` only after the stream started; the assistant slot is reserved first and rolled back on any failure (including cancellation); a half-joined call is left. |
| C4 | Every start/skip/stop/pause path is wrapped; errors are classified into friendly messages ("no active voice chat", "assistant not in group", ...). Unexpected errors are logged with a traceback and shown generically. |
| C5 | Per-chat `asyncio.Lock` around every state transition + stream-end debounce; stream-end handler cannot raise into the library and resets the session if it crashes. |
| C6 | `/addassistant` deletes the message holding the session; sessions are optionally Fernet-encrypted in MongoDB; every log line is scrubbed of tokens, URIs and registered sessions. |
| C7 | Telegram downloads use a generated name inside `DOWNLOAD_DIR`; cleanup refuses paths outside it. |
| C8 | URLs are validated (scheme, credentials, length) and every resolved address must be public; redirects are followed manually and re-validated; hosts are matched exactly (no `"youtube.com" in url`), and only YouTube hosts reach yt-dlp. |
| C9 | All user/remote text is HTML-escaped; mentions are built explicitly instead of `User.mention`. |
| H1/H2 | `MAX_QUEUE_SIZE` and `STREAM_LIMIT_PER_ASSISTANT` are enforced. |
| H3 | Volume and loop mode are persisted and restored per chat (the old docs claimed this but nothing did it). |
| H4 | Skip always moves on (even with loop=SINGLE); pause state resets with each new track. |
| H5 | No duplicate labels/accounts; removal leaves the assistant's voice chats and tells the chats; health probes + reconnect with exponential backoff, FloodWait-aware; failed starts are cleaned up; boot-time failures are retried instead of dropped. |
| H6 | The assistant is brought into the group automatically when the bot can create an invite (single-use link; the group's existing link is not revoked), otherwise exact instructions are shown. |
| H7 | Files deleted when a track leaves the queue/history and on start/shutdown; MIME/size checks. |
| H8 | Anonymous admins work in every command; `/play` works from media captions. |
| H9 | Spotify: pagination up to `MAX_PLAYLIST_TRACKS`, lazy per-track YouTube matching (fast replies, no stale URLs), HTTP errors reported instead of swallowed. |
| H10 | Unique indexes, upsert-race retry, non-critical DB failures return defaults, critical ones raise a typed error; boot continues without a database and retries in the background. |
| H11 | Health server starts first; graceful shutdown of everything with timeouts; `.dockerignore`; non-root multi-stage image; `runtime: docker`. |
| H12 | No blanket `except: pass`; every caught exception is logged or deliberately benign (and commented). |
| M1/M2 | Expired stream URLs are re-resolved; yt-dlp has timeout + bounded concurrency + cookie support. |
| M3 | Player buttons verify permission, chat id and that the pressed message is the live player. |
| M4/M5 | Broadcast handles FloodWait, prunes dead chats/users, supports users; `/leaveallvc` covers every chat the pool knows. |
| M6 | Link-preview option is detected from the installed library. |
| M7/M8 | New player UI; idle players are garbage-collected. |
| new | `/vplay` on YouTube used an audio-only URL; it now resolves a progressive audio+video stream. |
| new | `/setplaymode` could be changed by any member while the chat was in "everyone" mode; now chat admins/sudo only. |
| new | The photo caption could exceed Telegram's 1024-character limit with long artist/requester names; fields are bounded. |
| new | `Browsers` import from py-tgcalls (unverified, would stop the bot) removed. |

## New features

* Premium-minimal player message with thumbnail, progress, state, loop, volume, requester; four-row keyboard where
  every button works; queue and volume screens inside the same message; **Previous** (10-track history).
* Redesigned `/start`, `/help`, `/queue`, `/assistants`, `/stats`, errors, empty and "no voice chat" screens; `/admin` panel.
* Auto-recovery and health monitoring of assistants; chats are told when their assistant drops.
* `scripts/verify_env.py`, `scripts/check_commands.py`, `scripts/check_imports.py`; 181 tests.

## Behaviour changes to be aware of

* `STREAM_LIMIT_PER_ASSISTANT` is enforced; default is 2.
* `/addassistant` label is optional (auto `assistantN`); `/broadcast` accepts `users` / `all`.
* New env vars: `SESSION_ENCRYPTION_KEY`, `YT_COOKIES_FILE`, `KEEPALIVE_URL`, `MAX_PLAYLIST_TRACKS`,
  `MAX_TELEGRAM_FILE_MB`, `PROGRESS_UPDATE_SECONDS`, `PLAY_TIMEOUT`, `RESOLVE_TIMEOUT`, `RESOLVE_CONCURRENCY`,
  `HEALTH_INTERVAL`, `LOG_LEVEL`.
* New dependency: `cryptography` (optional encryption).
* Not changed on purpose: the `py-tgcalls>=2.3.0` bound, `plan: free` in `render.yaml`, sudoers may manage assistants.
