import tests._bootstrap  # noqa: F401
import asyncio
import time
import unittest
from unittest import mock

import database.mongo as db
from core import playback
from core.queue import LoopMode, players
from tests.helpers import SESSION, FakeAdapter, FakeDB, FakeNotifier, make_pool, track
from utils.errors import NothingPlaying, QueueFull, UserError

CHAT = -1001234567890


class PlaybackBase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        players._players.clear()
        self.fake_db = FakeDB()
        db.use_database(self.fake_db)
        self.pool = make_pool()
        await self.pool.add(SESSION, "main")
        self.adapter = FakeAdapter.instances[-1]
        self.notifier = FakeNotifier()
        self.patches = [
            mock.patch.object(playback, "pool", self.pool),
            mock.patch.object(playback, "notifier", self.notifier),
            mock.patch.object(playback, "ensure_playable", self._ensure_playable),
            mock.patch.object(playback, "STREAM_END_DEBOUNCE", 0.0),
        ]
        for p in self.patches:
            p.start()
        self.bad_titles: set[str] = set()

    async def asyncTearDown(self):
        for p in self.patches:
            p.stop()

    async def _ensure_playable(self, t):
        if t.title in self.bad_titles:
            raise UserError(f"{t.title} is unavailable")
        if not t.source:
            t.source = f"resolved://{t.title}"

    @property
    def player(self):
        return players.get(CHAT)

    def played(self):
        return [s for _, s in self.adapter.played]


class StartAndQueueTests(PlaybackBase):
    async def test_first_track_starts_rest_queue(self):
        result = await playback.play_tracks(CHAT, [track("a"), track("b"), track("c")])
        self.assertEqual(result.started.title, "a")
        self.assertEqual((result.queued, result.first_position), (2, 1))
        self.assertEqual(self.player.current.title, "a")
        self.assertEqual(self.played(), ["src://a"])

    async def test_second_play_only_queues(self):
        await playback.play_tracks(CHAT, [track("a")])
        result = await playback.play_tracks(CHAT, [track("b")])
        self.assertIsNone(result.started)
        self.assertEqual((result.queued, result.first_position), (1, 1))
        self.assertEqual(self.played(), ["src://a"])

    async def test_failed_start_leaves_no_phantom_state_and_can_recover(self):
        self.adapter.play_error = type("NoActiveGroupCall", (Exception,), {})()
        with self.assertRaises(UserError) as ctx:
            await playback.play_tracks(CHAT, [track("a")])
        self.assertIn("voice chat", ctx.exception.message)
        self.assertIsNone(self.player.current)
        self.assertIsNone(self.pool.assistant_for(CHAT))
        self.assertEqual(self.pool.get("main").active_chats, set())   # load counter rolled back
        self.adapter.play_error = None
        result = await playback.play_tracks(CHAT, [track("a")])        # chat is not stuck
        self.assertEqual(result.started.title, "a")

    async def test_first_failing_track_falls_through_to_next(self):
        self.bad_titles.add("a")
        result = await playback.play_tracks(CHAT, [track("a"), track("b")])
        self.assertEqual(result.started.title, "b")
        self.assertEqual([t.title for t, _ in result.failures], ["a"])

    async def test_queue_limit_is_enforced(self):            # MAX_QUEUE_SIZE=5 in the test env
        result = await playback.play_tracks(CHAT, [track(str(i)) for i in range(9)])
        self.assertEqual((result.queued, result.rejected), (5, 3))
        with self.assertRaises(QueueFull):
            await playback.play_tracks(CHAT, [track("one more")])

    async def test_concurrent_play_commands_do_not_double_start(self):
        await asyncio.gather(*(playback.play_tracks(CHAT, [track(f"t{i}")]) for i in range(4)))
        self.assertEqual(len(self.adapter.played), 1)
        self.assertEqual(len(self.player.queue), 3)


class AdvanceTests(PlaybackBase):
    async def test_skip_moves_on_even_with_single_loop(self):
        await playback.play_tracks(CHAT, [track("a"), track("b")])
        await playback.set_loop(CHAT, LoopMode.SINGLE)
        await playback.skip(CHAT)
        self.assertEqual(self.player.current.title, "b")
        self.assertEqual(self.player.loop_mode, LoopMode.SINGLE)   # mode itself is kept

    async def test_natural_end_replays_with_single_loop(self):
        await playback.play_tracks(CHAT, [track("a"), track("b")])
        await playback.set_loop(CHAT, LoopMode.SINGLE)
        await playback.handle_stream_end(CHAT)
        self.assertEqual(self.player.current.title, "a")
        self.assertEqual(self.played(), ["src://a", "src://a"])

    async def test_queue_end_leaves_call_and_notifies(self):
        await playback.play_tracks(CHAT, [track("a")])
        await playback.handle_stream_end(CHAT)
        self.assertIsNone(self.player.current)
        self.assertEqual(self.adapter.left, [CHAT])
        self.assertIsNone(self.pool.assistant_for(CHAT))
        self.assertIn("queue_ended", self.notifier.names())

    async def test_skip_resets_paused_state(self):
        await playback.play_tracks(CHAT, [track("a"), track("b")])
        await playback.pause(CHAT)
        self.assertTrue(self.player.is_paused)
        await playback.skip(CHAT)
        self.assertFalse(self.player.is_paused)

    async def test_previous_goes_back_then_continues(self):
        await playback.play_tracks(CHAT, [track("a"), track("b")])
        await playback.skip(CHAT)
        await playback.previous(CHAT)
        self.assertEqual(self.player.current.title, "a")
        self.assertEqual([t.title for t in self.player.queue], ["b"])
        with self.assertRaises(UserError):
            await playback.previous(CHAT)                          # no earlier track

    async def test_skip_and_track_end_race_advances_once(self):
        await playback.play_tracks(CHAT, [track("a"), track("b"), track("c")])
        self.player.started_at = time.monotonic() - 60             # "a" has been playing a while
        with mock.patch.object(playback, "STREAM_END_DEBOUNCE", 1.0):
            await asyncio.gather(playback.skip(CHAT), playback.handle_stream_end(CHAT))
        self.assertEqual(self.player.current.title, "b")           # not "c": no double advance
        self.assertEqual(self.played(), ["src://a", "src://b"])

    async def test_stream_end_queued_behind_a_skip_is_discarded(self):
        """The end event passes the cheap pre-check, then waits for the lock while a skip runs."""
        await playback.play_tracks(CHAT, [track("a"), track("b"), track("c")])
        self.player.started_at = time.monotonic() - 60
        with mock.patch.object(playback, "STREAM_END_DEBOUNCE", 1.0):
            async with self.player.lock:
                late_end = asyncio.create_task(playback.handle_stream_end(CHAT))
                await asyncio.sleep(0)                      # late_end is now blocked on the lock
                await playback._advance_locked(self.player, natural=False)   # "skip" finishes: b plays
            await late_end
        self.assertEqual(self.player.current.title, "b")    # still b: the stale end event did nothing
        self.assertEqual(self.played(), ["src://a", "src://b"])

    async def test_stream_end_right_after_start_is_ignored(self):
        await playback.play_tracks(CHAT, [track("a"), track("b")])
        with mock.patch.object(playback, "STREAM_END_DEBOUNCE", 5.0):
            await playback.handle_stream_end(CHAT)                 # late event for a replaced stream
        self.assertEqual(self.player.current.title, "a")

    async def test_failing_next_track_is_skipped_and_reported(self):
        await playback.play_tracks(CHAT, [track("a"), track("bad"), track("c")])
        self.bad_titles.add("bad")
        await playback.handle_stream_end(CHAT)
        self.assertEqual(self.player.current.title, "c")
        failed = [e for e in self.notifier.events if e[0] == "track_failed"]
        self.assertEqual(len(failed), 1)
        self.assertEqual(failed[0][2].title, "bad")
        self.assertIn("track_started", self.notifier.names())

    async def test_ffmpeg_failure_on_next_track_is_contained(self):
        await playback.play_tracks(CHAT, [track("a"), track("b", source="src://boom"), track("c")])
        self.adapter.fail_sources.add("src://boom")
        await playback.handle_stream_end(CHAT)
        self.assertEqual(self.player.current.title, "c")

    async def test_consecutive_failures_are_bounded_then_session_ends(self):
        await playback.play_tracks(CHAT, [track(str(i)) for i in range(5)])
        self.bad_titles.update(str(i) for i in range(1, 5))
        with mock.patch.object(playback, "MAX_CONSECUTIVE_FAILURES", 3):
            await playback.handle_stream_end(CHAT)
        self.assertIsNone(self.player.current)
        self.assertEqual(self.player.queue.__len__(), 0)
        self.assertIsNone(self.pool.assistant_for(CHAT))
        ended = [e for e in self.notifier.events if e[0] == "queue_ended"]
        self.assertEqual(ended[-1][2], True)                       # aborted flag

    async def test_unexpected_crash_in_stream_end_resets_instead_of_wedging(self):
        await playback.play_tracks(CHAT, [track("a"), track("b")])
        with mock.patch.object(playback, "_advance_locked", side_effect=ValueError("boom")):
            await playback.handle_stream_end(CHAT)
        self.assertIsNone(self.player.current)
        self.assertIn("playback_error", self.notifier.names())


class ControlTests(PlaybackBase):
    async def test_pause_resume_are_idempotent_and_flag_only_after_success(self):
        await playback.play_tracks(CHAT, [track("a")])
        self.assertTrue(await playback.pause(CHAT))
        self.assertFalse(await playback.pause(CHAT))
        self.assertTrue(await playback.resume(CHAT))
        self.assertFalse(await playback.resume(CHAT))
        self.adapter.pause_error = RuntimeError("telegram said no")
        with self.assertRaises(RuntimeError):
            await playback.pause(CHAT)
        self.assertFalse(self.player.is_paused)                    # state not desynced

    async def test_nothing_playing_errors(self):
        for fn in (playback.pause, playback.resume, playback.skip, playback.previous, playback.stop):
            with self.assertRaises(NothingPlaying):
                await fn(CHAT)

    async def test_stop_clears_everything(self):
        await playback.play_tracks(CHAT, [track("a"), track("b")])
        self.assertTrue(await playback.stop(CHAT))
        self.assertIsNone(self.player.current)
        self.assertEqual(len(self.player.queue), 0)
        self.assertEqual(self.adapter.left, [CHAT])
        self.assertIn("stopped", self.notifier.names())

    async def test_volume_and_loop_are_persisted_and_restored(self):
        await playback.play_tracks(CHAT, [track("a")])
        volume, applied = await playback.set_volume(CHAT, 150)
        self.assertEqual((volume, applied), (150, True))
        self.assertEqual(self.adapter.volumes[CHAT], 150)
        await playback.set_loop(CHAT, LoopMode.QUEUE)
        await playback.stop(CHAT)
        players._players.clear()                                   # simulate a restart
        await playback.play_tracks(CHAT, [track("again")])
        self.assertEqual(self.player.volume, 150)
        self.assertEqual(self.player.loop_mode, LoopMode.QUEUE)
        self.assertEqual(self.adapter.volumes[CHAT], 150)          # re-applied to the new stream

    async def test_volume_validation(self):
        for bad in (0, 201, -5):
            with self.assertRaises(UserError):
                await playback.set_volume(CHAT, bad)

    async def test_settings_survive_database_outage(self):
        self.fake_db.down = True
        await playback.play_tracks(CHAT, [track("a")])             # still plays, defaults used
        volume, _ = await playback.set_volume(CHAT, 80)            # applied live even though not saved
        self.assertEqual(volume, 80)
        self.assertEqual(self.adapter.volumes[CHAT], 80)

    async def test_assistant_lost_resets_and_notifies(self):
        await playback.play_tracks(CHAT, [track("a"), track("b")])
        await playback.handle_assistant_lost(CHAT, "main")
        self.assertIsNone(self.player.current)
        self.assertEqual(len(self.player.queue), 0)
        self.assertIn("assistant_lost", self.notifier.names())

    async def test_call_closed_resets_and_notifies(self):
        await playback.play_tracks(CHAT, [track("a")])
        await playback.handle_call_closed(CHAT, "CLOSED_VOICE_CHAT")
        self.assertIsNone(self.player.current)
        self.assertIn("call_closed", self.notifier.names())

    async def test_leave_all_covers_every_chat(self):
        await playback.play_tracks(CHAT, [track("a")])
        await playback.play_tracks(CHAT - 1, [track("b")])
        self.assertEqual(await playback.leave_all(), 2)
        self.assertEqual(sorted(self.adapter.left), sorted([CHAT, CHAT - 1]))
        self.assertEqual(self.pool.get("main").active_chats, set())


if __name__ == "__main__":
    unittest.main()
