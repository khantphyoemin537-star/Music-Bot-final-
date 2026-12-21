# Audit Report — original `tgmusicbot` (before upgrade)

Scope: every file in the uploaded ZIP (27 Python files, ~1,760 lines) was read in full.
Method: manual read + `compileall` + grep verification of each claim below.
**Limits of this audit:** the sandbox used for the audit has no network access and none of
`kurigram`, `py-tgcalls`, `motor`, `aiohttp`, `yt-dlp` installed, so library behaviour could
**not** be verified against real installed versions, and nothing could be tested against Telegram.
Items that depend on library behaviour are marked **[verify]**.

## Corrections to the earlier summary
| Earlier claim | What the code actually does |
|---|---|
| `/pause /resume /skip /stop` are present | **Not implemented as commands.** Only inline-button callbacks exist; README and `/help` advertise commands that do nothing. |
| Volume "saved in MongoDB but not reloaded at startup" | Volume and loop mode are **never saved** (`set_chat_setting` is only called for `play_mode`). The docs claiming persistence were wrong. |
| `add_served_user()` not called from handlers | Called once, in private `/start`. Users who only use groups are never counted. |
| Python syntax OK | Confirmed (`compileall`). |

## Findings

### Critical
| ID | Finding |
|---|---|
| C1 | `/pause /resume /skip /stop` advertised but not registered (buttons only). |
| C2 | **[verify]** `Client(...)` (bot.py) and `AsyncIOMotorClient(...)` (database/mongo.py) are built at import time, *before* `asyncio.run()` creates the loop. Pyrogram-family clients and Motor both bind to the loop that exists at construction; a mismatch causes handlers that never fire or "attached to a different loop" errors. |
| C3 | Failed starts leave phantom state: `player.current` is set *before* `pool.play()`, and `_chat_assistant[chat]` is set before `call.play()`; neither is rolled back. The chat then only ever queues, and the assistant's load counter leaks. |
| C4 | No error handling around playback start in `/play`: "no active voice chat", "assistant not in group", ffmpeg errors propagate; the user is left on "Searching…". |
| C5 | `handle_stream_end` is unguarded and there is no per-chat lock: a failure inside it corrupts state, and a manual Skip racing a natural track end advances the queue twice. |
| C6 | `/addassistant <session>` leaves the session string in chat history; sessions are stored in MongoDB in plaintext. |
| C7 | Path traversal: Telegram `file_name` (sender-controlled) is joined into the download path (`../../app/bot.py`). |
| C8 | SSRF: user URLs are HEAD-requested by the bot and fetched by ffmpeg/yt-dlp with no host validation (loopback health server, cloud metadata, private networks). Host checks use substring matching (`"youtube.com" in url`), so `http://evil/?x=youtube.com` is sent to yt-dlp's generic extractor. |
| C9 | Titles, filenames, usernames and URLs are interpolated into HTML-parse-mode messages unescaped → parse failures and link injection. `User.mention` markup style may not match the HTML text it is embedded in **[verify]**. |

### High
| ID | Finding |
|---|---|
| H1 | `MAX_QUEUE_SIZE` is never enforced. |
| H2 | `STREAM_LIMIT_PER_ASSISTANT` is never enforced (README tells operators to tune it). |
| H3 | Volume / loop mode not persisted or restored. |
| H4 | Skip with loop=SINGLE replays the same track; `is_paused` is not reset when a new track starts, so the Pause/Resume button shows the wrong state. |
| H5 | Assistants: duplicate labels and duplicate accounts accepted; `/removeassistant` leaves chat mappings pointing at a stopped client; no health monitoring, no reconnect, no FloodWait handling; a half-started client leaks if `call.start()` fails; `Assistant.stop()` swallows all errors. |
| H6 | The assistant must be added to each group by hand; if it is missing the failure is a raw exception. |
| H7 | Telegram downloads are never deleted; any `document` is accepted (no MIME/size check). |
| H8 | `message.from_user` is dereferenced unconditionally (anonymous admins crash `/shuffle /loop /volume /clearqueue /setplaymode`); `message.text` is None for a media message with `/play` in the caption. |
| H9 | Spotify: only the first 50 playlist/album tracks; every track is resolved through yt-dlp *sequentially before replying*; failures are silently dropped (`except Exception: continue`). **[verify]** Spotify has been changing Web API access rules for new apps. |
| H10 | MongoDB: no indexes or unique constraints, no failure handling (a DB error inside a filter/handler drops the update), no resilience when the DB is down at boot. |
| H11 | Render/Docker: health server starts after the (slow) assistant boot; no graceful shutdown of the web server/DB; no `.dockerignore` (a local `.env` would be baked into the image); container runs as root; `tgcrypto` may need a compiler on `python:3.12-slim`; `render.yaml` uses the legacy `env:` key; free plan sleeps without inbound HTTP traffic. |
| H12 | Silent `except Exception: pass/continue` in assistants, controls, spotify. |

### Medium
| ID | Finding |
|---|---|
| M1 | YouTube stream URLs are resolved at enqueue time and expire after a few hours; long queues break. |
| M2 | yt-dlp runs in the default thread pool with unbounded concurrency and no timeout; no cookie support for datacenter-IP bot checks. |
| M3 | The `close` button has no permission check; stale player messages are not detected; `query.message` may be None. |
| M4 | `/broadcast`: no FloodWait handling, dead chats never pruned, chats only. |
| M5 | `/leaveallvc` only walks chats that have `current` set. |
| M6 | **[verify]** `disable_web_page_preview` is deprecated in newer Kurigram releases. |
| M7 | UI: queue shown as a 200-character popup; "Now playing" always shows an un-paused keyboard; no thumbnail, progress, Previous or Volume control. |
| M8 | `ChatPlayer` objects are never dropped. |

### Unverifiable assumptions in the original (and still unverified after the upgrade)
* `from pytgcalls.types import Browsers` — may not exist; an `ImportError` would stop the whole bot.
* `call.on_stream_end()` — present in py-tgcalls 1.x; 2.x uses `on_update`.
* `MediaStream(..., headers=...)`, `MediaStream.Flags.IGNORE`, `AudioQuality.STUDIO`, `VideoQuality.SD_480p`.
* `py-tgcalls>=2.3.0` — whether that release exists and which `pyrogram`-family package it pulls in.
* Motor is deprecated upstream in favour of PyMongo's async API (**[verify]** current status).
* Recent yt-dlp releases may require an external JavaScript runtime for YouTube **[verify]**.

`scripts/verify_env.py` (added in the upgrade) turns every item above into a checkable PASS/FAIL on the
machine/container that actually has the libraries installed.
