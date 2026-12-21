import tests._bootstrap  # noqa: F401
import os
import unittest
from unittest import mock

import config
from core.queue import ChatPlayer, LoopMode, PlayerRegistry, Track
from tests.helpers import track
from utils.errors import QueueFull


def player(max_size=3):
    return ChatPlayer(1, max_size)


class QueueTests(unittest.TestCase):
    def test_limit_is_enforced(self):
        p = player(3)
        for i in range(3):
            p.enqueue(track(f"t{i}"))
        with self.assertRaises(QueueFull):
            p.enqueue(track("overflow"))
        self.assertEqual(len(p.queue), 3)

    def test_enqueue_many_reports_rejected(self):
        p = player(3)
        added, rejected = p.enqueue_many([track(str(i)) for i in range(5)])
        self.assertEqual((added, rejected), (3, 2))

    def test_advance_does_not_make_next_current_until_begin(self):
        p = player()
        a, b = track("a"), track("b")
        p.begin(a)
        p.enqueue(b)
        nxt = p.advance(natural=True)
        self.assertIs(nxt, b)
        self.assertIsNone(p.current)           # failed start can't leave phantom state
        self.assertEqual(list(p.history), [a])
        p.begin(nxt)
        self.assertIs(p.current, b)

    def test_single_loop_replays_on_natural_end_but_skip_moves_on(self):
        p = player()
        a, b = track("a"), track("b")
        p.begin(a)
        p.enqueue(b)
        p.loop_mode = LoopMode.SINGLE
        self.assertIs(p.advance(natural=True), a)    # natural end: replay
        p.begin(a)
        self.assertIs(p.advance(natural=False), b)   # manual skip: next track

    def test_queue_loop_recycles_tracks(self):
        p = player()
        a, b = track("a"), track("b")
        p.begin(a)
        p.enqueue(b)
        p.loop_mode = LoopMode.QUEUE
        self.assertIs(p.advance(natural=True), b)
        p.begin(b)
        self.assertIs(p.advance(natural=True), a)    # a went to the back
        p.begin(a)
        self.assertIs(p.advance(natural=False), b)

    def test_off_mode_ends_when_empty(self):
        p = player()
        p.begin(track("a"))
        self.assertIsNone(p.advance(natural=True))

    def test_previous_replays_interrupted_track_next(self):
        p = player()
        a, b, c = track("a"), track("b"), track("c")
        p.begin(a)
        p.enqueue(b)
        p.enqueue(c)
        p.begin(p.advance(natural=False))            # now b
        prev = p.take_previous()
        self.assertIs(prev, a)
        self.assertEqual([t.title for t in p.queue], ["b", "c"])
        self.assertIsNone(p.take_previous())          # nothing earlier

    def test_shuffle_keeps_items_and_needs_two(self):
        p = player(10)
        self.assertFalse(p.shuffle())
        items = [track(str(i)) for i in range(8)]
        p.enqueue_many(items)
        self.assertTrue(p.shuffle())
        self.assertEqual({t.uid for t in p.queue}, {t.uid for t in items})

    def test_remove_at_is_one_indexed(self):
        p = player()
        a, b = track("a"), track("b")
        p.enqueue_many([a, b])
        self.assertIs(p.remove_at(2), b)
        self.assertIsNone(p.remove_at(5))

    def test_elapsed_is_pause_aware(self):
        p = player()
        with mock.patch("core.queue.time.monotonic") as clock:
            clock.return_value = 1000.0
            p.begin(track("a", duration=300))
            clock.return_value = 1010.0
            self.assertEqual(p.elapsed(), 10)
            p.mark_paused()
            clock.return_value = 1100.0
            self.assertEqual(p.elapsed(), 10)         # frozen while paused
            p.mark_resumed()
            clock.return_value = 1105.0
            self.assertEqual(p.elapsed(), 15)         # 10 + 5 after resume
            clock.return_value = 5000.0
            self.assertEqual(p.elapsed(), 300)        # clamped to duration

    def test_downloaded_files_are_deleted_when_no_longer_referenced(self):
        path = os.path.join(config.DOWNLOAD_DIR, "tg_unit.mp3")
        with open(path, "wb") as fh:
            fh.write(b"x")
        t = track("file", local_path=path)
        p = player()
        p.begin(t)
        p.enqueue(track("next"))
        p.advance(natural=False)                       # t -> history: file kept (Previous needs it)
        self.assertTrue(os.path.exists(path))
        p.reset_session()
        self.assertFalse(os.path.exists(path))

    def test_cleanup_refuses_paths_outside_download_dir(self):
        outside = "/tmp/tgmusicbot_outside.txt"
        with open(outside, "w") as fh:
            fh.write("keep me")
        t = track("evil", local_path=outside)
        t.cleanup()
        self.assertTrue(os.path.exists(outside))
        os.remove(outside)

    def test_discard_releases_failed_track_file(self):
        path = os.path.join(config.DOWNLOAD_DIR, "tg_fail.mp3")
        with open(path, "wb") as fh:
            fh.write(b"x")
        t = track("f", local_path=path)
        p = player()
        p.discard(t)
        self.assertFalse(os.path.exists(path))

    def test_history_is_bounded(self):
        p = player(50)
        for i in range(25):
            p.begin(track(str(i)))
            p.advance(natural=False)
        self.assertLessEqual(len(p.history), 10)

    def test_registry_gc_drops_only_idle_players(self):
        reg = PlayerRegistry()
        idle, busy = reg.get(1), reg.get(2)
        busy.begin(track("x"))
        idle.last_active -= 7200
        busy.last_active -= 7200
        self.assertEqual(reg.gc(3600), 1)
        self.assertIsNone(reg.peek(1))
        self.assertIsNotNone(reg.peek(2))

    def test_lazy_track_needs_resolution(self):
        self.assertTrue(Track("t", 0, "u", 1).needs_resolution())
        fresh = Track("t", 0, "u", 1, source="http://x", platform="youtube", resolved_at=__import__("time").time())
        self.assertFalse(fresh.needs_resolution())
        stale = Track("t", 0, "u", 1, source="http://x", platform="youtube", resolved_at=1.0)
        self.assertTrue(stale.needs_resolution())
        direct = Track("t", 0, "u", 1, source="http://x", platform="direct")
        self.assertFalse(direct.needs_resolution())


if __name__ == "__main__":
    unittest.main()
