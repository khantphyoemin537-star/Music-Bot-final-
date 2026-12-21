# Deployment guide

## 1. Verify the installed libraries (do this first)

The audit environment had no network and none of the Telegram/py-tgcalls/Motor packages, so **nothing was checked
against the real libraries**. `scripts/verify_env.py` does that check where the bot actually runs:

```bash
pip install -r requirements.txt
python scripts/verify_env.py            # imports, method names, MediaStream parameters, ffmpeg, config
python scripts/verify_env.py --online   # + MongoDB ping, a real YouTube lookup, Spotify token
```

On Render open the service **Shell** tab and run it there. A FAIL means the bot will not work as-is. The most
likely failures, and what they mean:

| FAIL / WARN | Meaning |
|---|---|
| `original 'pyrogram' distribution is installed next to Kurigram` | both provide the `pyrogram` module; uninstall `pyrogram`, reinstall `kurigram` |
| `py-tgcalls operation 'play' / 'pause' ...` | the installed py-tgcalls names differ from what `core/calls.py` knows; the adapter lists what is missing |
| `stream-end events` | neither `on_update` nor `on_stream_end` exists: tracks would never advance |
| `MediaStream accepts 'headers'` etc. | parameter renamed in your py-tgcalls version; fix in `CallAdapter.build_stream` |
| `yt-dlp YouTube lookup` | YouTube blocked this server or yt-dlp needs a JavaScript runtime; see below |

Passing proves the *names* exist. It does **not** prove live streaming works. Test in a real group.

## 2. Environment variables

| Variable | Required | Default | Notes |
|---|---|---|---|
| `API_ID`, `API_HASH` | yes | | <https://my.telegram.org> |
| `BOT_TOKEN` | yes | | @BotFather |
| `OWNER_ID` | yes | | your numeric user id |
| `MONGO_URI` | yes | | Atlas connection string |
| `DB_NAME` | no | `music_bot` | |
| `SESSION_ENCRYPTION_KEY` | **recommended** | empty | Fernet key; encrypts assistant sessions in MongoDB. Losing it means re-adding assistants |
| `SPOTIFY_CLIENT_ID/SECRET` | no | | enables Spotify links |
| `DEFAULT_AUDIO_QUALITY` | no | `high` | `low\|medium\|high\|studio` |
| `MAX_QUEUE_SIZE` | no | `50` | upcoming tracks per chat |
| `STREAM_LIMIT_PER_ASSISTANT` | no | `2` | voice chats per assistant (now enforced) |
| `MAX_PLAYLIST_TRACKS` | no | `min(MAX_QUEUE_SIZE,100)` | per Spotify playlist/album |
| `MAX_TELEGRAM_FILE_MB` | no | `100` | |
| `PROGRESS_UPDATE_SECONDS` | no | `30` | `0` disables; otherwise >= 10 |
| `PLAY_TIMEOUT` / `RESOLVE_TIMEOUT` / `RESOLVE_CONCURRENCY` | no | `60` / `45` / `3` | |
| `HEALTH_INTERVAL` | no | `60` | assistant health-check period |
| `YT_COOKIES_FILE` | no | empty | path to a Netscape cookies file |
| `KEEPALIVE_URL` | no | empty | self-ping URL, see "Free plan" |
| `LOG_LEVEL`, `BOT_NAME`, `SUPPORT_CHAT`, `DOWNLOAD_DIR` | no | | |
| `PORT` | no | `10000` | Render injects it |

Invalid values stop the bot at startup with a list of every problem.

## 3. Render (Docker Web Service)

1. Push to GitHub. **New -> Blueprint** (uses `render.yaml`) or **New -> Web Service -> Docker**.
2. Enter the secret variables (`sync: false` ones) in the dashboard.
3. Deploy. The image installs ffmpeg, runs as a non-root user and binds `$PORT` for the health check (`/health`).
4. Open the Shell tab: `python scripts/verify_env.py --online`.
5. DM the bot `/addassistant ...`, add the assistant to a group, start a voice chat, `/play`.

`GET /health` is liveness only. `GET /status` returns counts (database up, assistants online, active playback) and no names.

### Choose the plan deliberately

`render.yaml` still says `plan: free` (your original choice). **Do not assume a free instance can sustain voice streaming:**

* **It sleeps.** Free web services spin down after ~15 minutes without inbound HTTP traffic. A voice chat is not HTTP
  traffic, so music can stop mid-song. Set `KEEPALIVE_URL=https://<service>.onrender.com/health` (the bot pings it every
  10 minutes) or use an external pinger. This is best-effort and depends on Render's current free-tier rules.
* **512 MB RAM.** Each stream is an ffmpeg process; a few simultaneous voice chats plus Python can exhaust memory and the
  instance is restarted, which drops every stream. Keep `STREAM_LIMIT_PER_ASSISTANT` at 1-2.
* **Restarts and deploys end playback.** Queues are in memory.
* **Instance-hours.** The free allowance (750 h/month) is enough for one always-on service only.

For real groups use at least the paid *Starter* plan; budget RAM per concurrent stream conservatively (an unmeasured guess: 100-150 MB each) and measure your real
usage with `/stats`, which shows process memory.

## YouTube from a datacenter IP

YouTube often shows "Sign in to confirm you're not a bot" to cloud IPs. Export cookies from a browser **logged into a
throw-away Google account** (not your main one) in Netscape format, store them as a Render *Secret File*
(`/etc/secrets/cookies.txt`) and set `YT_COOKIES_FILE=/etc/secrets/cookies.txt`. Keep `yt-dlp` current (rebuild the image
regularly). **[verify]** Recent yt-dlp versions may also require an external JavaScript runtime (deno/node/bun) for YouTube;
`verify_env.py --online` reports whether a real lookup works, and if it does not, see the yt-dlp wiki page "EJS".

## Upgrading an existing deployment

* Same MongoDB collections; nothing to migrate. Unique indexes are created at startup; if you have duplicate documents
  from the old code the bot logs a warning (remove the duplicates and restart).
* Existing plaintext sessions keep working. To encrypt them: set `SESSION_ENCRYPTION_KEY`, then `/removeassistant` and
  `/addassistant` each one again (the old string is overwritten by an encrypted one).
* `STREAM_LIMIT_PER_ASSISTANT` is now actually enforced; the new default is 2 (the old `.env.example` suggested 1 but
  nothing used it).

## Known limitations

* **Not live-tested.** Verified: logic via 181 stub-based tests, syntax, imports, command registration. Not verified:
  real Telegram, real py-tgcalls (stream-end/chat-closed event class names are matched by name and unconfirmed),
  real MongoDB/Motor, real yt-dlp/Spotify responses, the Docker build, Render behaviour.
* A human must start the voice chat first; assistants do not create one (`/play` says so).
* Queues are in memory only; a restart clears them (volume, loop mode and play mode are persisted).
* Elapsed time is computed locally from play/pause events, not read from py-tgcalls, so it can drift if a stream stalls.
* Stream-end events within 2 s of a track starting are ignored (guards against late events); a track shorter than 2 s
  could therefore stall until skipped.
* Admin status is cached for 30 s: a just-demoted admin keeps control that long.
* SSRF protection resolves the host before fetching; DNS rebinding between check and fetch is not prevented. Use network
  egress rules if untrusted users can reach the bot.
* Motor (the MongoDB driver) is being retired upstream in favour of PyMongo's async API **[verify]**; it works today, plan a migration.
* Spotify only supplies metadata; audio comes from a YouTube match, which may occasionally be a different version.
* One running instance per bot token/assistant set; two copies fight over the same sessions.
* `/vplay` for YouTube uses a single progressive stream (typically 360p) because ffmpeg receives one input.
