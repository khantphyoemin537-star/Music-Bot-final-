# Testing

```bash
python -m unittest discover -s tests -t .      # 181 tests, ~2.5 s, no network, no third-party packages needed
python scripts/check_commands.py               # command / callback registration
python scripts/check_imports.py                # broken imports, cycles, requirements coverage
python scripts/verify_env.py [--online]        # run where the real libraries are installed
```

When the real `pyrogram` / `pytgcalls` / `motor` packages are missing, `tests/_bootstrap.py` puts minimal stand-ins from
`tests/stubs/` on the path. **The stubs prove nothing about compatibility with the real libraries.** They exist so the
bot's own logic can be tested offline. Exceptions raised by libraries are simulated by classes with the same *names*,
because the bot classifies errors by name.

## What the 181 tests cover

| Suite | Tests | Covers |
|---|---|---|
| `test_queue` | 16 | limits, loop modes (natural end vs skip), previous, shuffle, pause-aware timing, file cleanup incl. path guard, GC |
| `test_playback` | 27 | start/queue, failed-start rollback, queue limit, concurrent `/play`, skip vs natural end race (incl. event queued behind the lock), debounce, failing tracks, bounded retries, crash containment, pause/resume consistency, persistence + restore of volume/loop, DB outage, assistant lost, VC closed, `leave_all` |
| `test_assistants` | 26 | duplicates (label / account), half-started cleanup, secret-free errors, FloodWait, boot retry, least-loaded routing and limit, reservation rollback incl. cancellation, joining groups, banned assistant, removal, health recovery + backoff, event ownership, shutdown |
| `test_security` | 24 | SSRF cases (loopback, RFC1918, metadata, CGNAT, decimal IP, IPv4-mapped IPv6, mixed DNS answers), host look-alikes, URL structure, filename traversal, redaction, resolver routing, Telegram file handling |
| `test_db` | 14 | no duplicates, encryption at rest, legacy plaintext, wrong/missing key, settings validation, outage behaviour, owner access during outage |
| `test_ui` | 16 | HTML escaping everywhere, caption <= 1024, state reflection, 4-row keyboard, callback data <= 64 bytes and parseable, pagination |
| `test_panel` | 11 | photo -> text fallback, replace-on-new-track, in-place edits, views vs progress refresh, retire, deleted message handling |
| `test_plugins` | 44 | permissions (member / admin / sudo / anonymous admin / everyone mode), every button, stale and forged callbacks, `/play` flows and error screens, admin commands, broadcast pruning, `/setplaymode` privilege fix |
| `test_static` | 3 | every file compiles, command registration, import graph |

Additionally, the important guards were **mutation-checked**: removing the in-lock race re-check, the reservation
rollback, and the "next track becomes current only after start" rule each made tests fail. (One mutation initially
survived, which exposed a weak test; it was fixed and re-verified.) `check_commands.py` was verified to fail on a
missing `/pause`, an unprotected admin command, a duplicate handler and a button without a handler. The full suite was run
25 times in a row without a failure.

## What was NOT tested

* Anything against real Telegram (sending, editing, callbacks, FloodWait objects, invite links, joining voice chats).
* py-tgcalls: real method names/signatures, event classes, ffmpeg behaviour, `MediaStream` headers, volume.
* MongoDB / Motor on a real server (the fake collection implements only the calls the code uses).
* yt-dlp extraction, Spotify API responses, real HTTP probing of direct links (`direct_link._probe`).
* The Docker build and Render runtime behaviour (no Docker or network in the audit sandbox).
* Memory use and concurrency limits under real streams.
* Live voice-chat streaming. **It has not been tested with Telegram and is not claimed to work.**
