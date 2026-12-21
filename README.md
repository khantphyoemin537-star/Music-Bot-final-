# Telegram Voice-Chat Music Bot

Streams music into Telegram group voice chats from YouTube, Spotify, direct audio/video links and files
sent in chat, with a minimalist player message and inline controls.

> **Status:** logic is unit-tested (181 tests, see [docs/TESTING.md](docs/TESTING.md)), but it has **not** been run
> against real Telegram, real py-tgcalls or a real MongoDB. Run `python scripts/verify_env.py` in your
> environment, then test `/play` in a real group before relying on it. Read the
> [known limitations](docs/DEPLOYMENT.md#known-limitations) first.

## How it works

A regular Telegram bot cannot join a voice chat; only user accounts can. So there are two identities:

* **The bot** (`BOT_TOKEN`): commands, buttons, messages.
* **Assistants**: ordinary user accounts that the bot logs into. They join the voice chat and stream audio through
  [py-tgcalls](https://github.com/pytgcalls/pytgcalls). Several assistants form a pool; each group is pinned to the
  least-loaded online assistant (`STREAM_LIMIT_PER_ASSISTANT` voice chats each).

Use accounts you own, and don't overload one account with many simultaneous voice chats.

## The player

```
♪ NOW PLAYING

Blinding Lights
The Weeknd · Spotify

▰▰▰▰▰▱▱▱▱▱▱▱▱▱
1:12 / 3:20
Status     Playing
Up next    4 tracks
Loop       Off
Volume     100%
Requested by Alex
```

```
[ ⏸ Pause ] [ ✓ ▶ Resume ]        ✓ marks the current state (playing / paused)
[ ⏮ Previous ] [ ⏭ Skip ] [ ⏹ Stop ]
[ 🔁 Loop: Off ] [ 🔀 Shuffle ]
[ 📜 Queue ] [ 🔊 Volume 100% ]
```

Every button performs a real action. Queue and Volume open inside the same message (with paging / −10 / +10 /
presets and a Back button). Album art is shown when the source has a thumbnail. The progress bar refreshes every
`PROGRESS_UPDATE_SECONDS` (default 30; Telegram limits message edits, so it is not real-time).

## Commands

| Playback | |
|---|---|
| `/play <song \| link>` | YouTube search or link, Spotify track/playlist/album, direct audio/video link; or reply to an audio/video file |
| `/vplay <song \| link>` | same, streaming video (YouTube: progressive ≤480p) |
| `/pause` `/resume` `/skip` `/previous` `/stop` | controls (also available as buttons) |
| `/queue` `/shuffle` `/clearqueue` | queue management |
| `/loop [off\|single\|queue]` | no argument cycles the modes |
| `/volume [1-200]` | no argument shows the current volume |
| `/setplaymode everyone\|admin` | who may use the controls (chat admins only can change it) |

| Owner / sudo | |
|---|---|
| `/admin` | button panel: assistants, stats, access, emergency stop |
| `/addassistant <session> [label]` (DM) | the message is deleted immediately |
| `/removeassistant <label>` (DM) | leaves that assistant's voice chats first |
| `/assistants` `/stats` `/sudoers` | status screens |
| `/addsudo <id>` `/delsudo <id>` (owner, DM) | access management |
| `/broadcast [users\|all]` (DM, reply) | send a message to groups (default), users, or both |
| `/leaveallvc` (DM) | leave every voice chat |

Controls are for chat admins, sudoers and the owner unless an admin runs `/setplaymode everyone`.

## Quick start

1. Credentials: `API_ID`/`API_HASH` from <https://my.telegram.org>, `BOT_TOKEN` from @BotFather, `OWNER_ID` (your numeric
   Telegram id), `MONGO_URI` (e.g. a free MongoDB Atlas cluster). Optional: Spotify app credentials.
2. `cp .env.example .env` and fill it in. Generate an encryption key for stored sessions (recommended):
   `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`
3. `pip install -r requirements.txt` (needs `ffmpeg` on the machine), then `python scripts/verify_env.py --online`.
4. Create an assistant session **locally**: `python generate_session.py`.
5. `python bot.py`, DM the bot as the owner: `/addassistant <session_string> main`.
6. Add the assistant account to your group (or give the bot the *Invite users* admin right and it will bring the
   assistant in itself), start a voice chat, send `/play lofi hip hop`.

Deploying to Render: [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md).

## Layout

```
bot.py                 entrypoint: startup order, health server, graceful shutdown
config.py              validated environment loading
core/calls.py          the ONLY module that touches py-tgcalls (API detection + adapter)
core/assistants.py     assistant pool: lifecycle, health checks, recovery, limits, joining groups
core/queue.py          per-chat queue / history / loop / volume state (pure, unit-tested)
core/playback.py       state machine: per-chat locks, start/skip/stop, track-end handling
core/panel.py          the player message (send / edit / retire / progress refresh)
database/mongo.py      MongoDB layer: indexes, outage isolation, optional session encryption
platforms/             youtube, spotify, direct_link, telegram_file, resolver
plugins/               start, play, controls, queue_cmds, admin
utils/                 ui (all message layouts), keyboards, compat, decorators, security, errors, ...
scripts/               verify_env.py, check_commands.py, check_imports.py
tests/                 181 tests + stubs for the third-party libraries
docs/                  AUDIT.md, DEPLOYMENT.md, CHANGELOG.md, TESTING.md
```

## Premium custom emoji

Optional. Run `python utils/get_emoji_id.py` with your own Premium account and paste ids into
`utils/premium_emoji.py`. Every slot falls back to a plain symbol.
