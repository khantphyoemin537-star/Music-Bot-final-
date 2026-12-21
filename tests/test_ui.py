import tests._bootstrap  # noqa: F401
import re
import unittest

from core.queue import ChatPlayer, LoopMode
from tests.helpers import track
from utils import keyboards, ui
from utils.compat import mention
from utils.formatters import format_duration, progress_bar, truncate

EVIL = '<b>&"x</b><a href="http://evil">click</a> & <script>'


def playing(title="Song", **kw):
    p = ChatPlayer(-1001234567890, 50)
    t = track(title, **kw)
    p.begin(t)
    return p, t


class EscapingTests(unittest.TestCase):
    def assertNoRawMarkup(self, html: str):
        for danger in ("<script>", '<a href="http://evil">', "<b>&\"x</b>"):
            self.assertNotIn(danger, html)

    def test_player_card_escapes_remote_and_user_text(self):
        p, t = playing(EVIL, artist=EVIL, platform="youtube", webpage_url='http://x/?a="><script>')
        t.requested_by = EVIL
        html = ui.player_card(p, t)
        self.assertNoRawMarkup(html)
        self.assertIn("&lt;b&gt;", html)
        self.assertNotIn('"><script>', html)                       # href attribute is quote-escaped

    def test_other_views_escape(self):
        p, t = playing("now")
        t.requested_by = EVIL
        p.enqueue(track(EVIL))
        self.assertNoRawMarkup(ui.queue_view(p)[0])
        self.assertNoRawMarkup(ui.queued_card(track(EVIL), 1))
        self.assertNoRawMarkup(ui.track_failed(track(EVIL), EVIL))
        self.assertNoRawMarkup(ui.error(EVIL))
        self.assertNoRawMarkup(ui.assistants_view([{"label": EVIL, "state": "failed", "username": None,
                                                     "active_chats": 0, "error": EVIL, "uptime": None}], 2))
        self.assertNoRawMarkup(ui.assistant_lost(EVIL))

    def test_mention_is_safe_and_plain_without_a_real_user(self):
        self.assertEqual(mention(0, EVIL).count("<a"), 0)
        self.assertNoRawMarkup(mention(5, EVIL))
        self.assertIn("tg://user?id=5", mention(5, "n"))


class PlayerCardTests(unittest.TestCase):
    def test_caption_fits_telegram_limit_with_worst_case_text(self):
        p, t = playing("T" * 500, artist="A" * 500, platform="youtube", webpage_url="http://x/" + "u" * 300)
        t.requested_by = "N" * 500
        p.enqueue_many([track("q") for _ in range(30)])
        self.assertLess(len(re.sub(r"<[^>]+>", "", ui.player_card(p, t))), 1024)

    def test_state_is_reflected(self):
        p, t = playing("Song", duration=240)
        self.assertIn("Playing", ui.player_card(p, t))
        p.mark_paused()
        card = ui.player_card(p, t)
        self.assertIn("Paused", card)
        p.loop_mode, p.volume = LoopMode.QUEUE, 130
        card = ui.player_card(p, t)
        self.assertIn("Queue", card)
        self.assertIn("130%", card)

    def test_live_stream_has_no_total_duration(self):
        p, t = playing("Radio", duration=0)
        self.assertIn("LIVE", ui.player_card(p, t))

    def test_shows_title_artist_source_requester_and_queue_info(self):
        p, t = playing("Blinding Lights", artist="The Weeknd", platform="spotify", duration=200)
        p.enqueue(track("next"))
        card = ui.player_card(p, t)
        for needle in ("Blinding Lights", "The Weeknd", "Spotify", "3:20", "Tester", "1 track"):
            self.assertIn(needle, card)


class QueueViewTests(unittest.TestCase):
    def test_pagination_and_clamping(self):
        p, _ = playing("now")
        p.max_size = 100
        p.enqueue_many([track(f"track {i}") for i in range(20)])
        text, page, pages = ui.queue_view(p, 0)
        self.assertEqual((page, pages), (0, 3))
        self.assertIn("track 0", text)
        self.assertNotIn("track 8", text)
        text, page, _ = ui.queue_view(p, 99)
        self.assertEqual(page, 2)
        self.assertIn("track 19", text)
        self.assertEqual(ui.queue_view(p, -4)[1], 0)

    def test_empty_states(self):
        self.assertIn("NOTHING PLAYING", ui.queue_view(ChatPlayer(1, 5))[0])
        p, _ = playing("only")
        self.assertIn("queue is empty", ui.queue_view(p)[0])
        self.assertIn("NO ACTIVE VOICE CHAT", ui.no_voice_chat())


class KeyboardTests(unittest.TestCase):
    CHAT = -1001234567890123

    def rows(self, **kw):
        args = dict(is_paused=False, loop_mode=LoopMode.OFF, volume=100)
        args.update(kw)
        return keyboards.player_keyboard(self.CHAT, **args).inline_keyboard

    def test_layout_matches_the_design(self):
        rows = self.rows()
        shape = [[b.text for b in row] for row in rows]
        self.assertEqual(len(rows), 4)
        self.assertEqual([len(r) for r in rows], [2, 3, 2, 2])
        flat = " | ".join(" | ".join(r) for r in shape)
        for label in ("Pause", "Resume", "Previous", "Skip", "Stop", "Loop", "Shuffle", "Queue", "Volume"):
            self.assertIn(label, flat)

    def test_buttons_reflect_state(self):
        playing_rows, paused_rows = self.rows(), self.rows(is_paused=True)
        self.assertTrue(playing_rows[0][1].text.startswith("✓"))    # "playing" checked
        self.assertTrue(paused_rows[0][0].text.startswith("✓"))     # "paused" checked
        self.assertIn("Queue", self.rows(loop_mode=LoopMode.QUEUE)[2][0].text)
        self.assertIn("Track", self.rows(loop_mode=LoopMode.SINGLE)[2][0].text)
        self.assertIn("150%", self.rows(volume=150)[3][1].text)

    def test_callback_data_fits_telegram_and_parses(self):
        pattern = re.compile(r"^ctrl:(\w+):(-?\d+)(?::(\d+))?$")
        markups = [
            keyboards.player_keyboard(self.CHAT, False, LoopMode.OFF, 100),
            keyboards.volume_keyboard(self.CHAT, 100),
            keyboards.queue_keyboard(self.CHAT, 1, 3, True),
            keyboards.queue_keyboard(self.CHAT, 0, 3, False),
            keyboards.close_keyboard(self.CHAT),
        ]
        seen = set()
        for markup in markups:
            for row in markup.inline_keyboard:
                for button in row:
                    data = button.callback_data
                    self.assertLessEqual(len(data.encode()), 64, data)
                    match = pattern.match(data)
                    self.assertIsNotNone(match, data)
                    self.assertIn(match.group(1), keyboards.PLAYER_ACTIONS)
                    self.assertEqual(int(match.group(2)), self.CHAT)
                    seen.add(match.group(1))
        self.assertTrue({"pause", "resume", "prev", "skip", "stop", "loop", "shuffle", "queue", "volume",
                         "volup", "voldn", "volset", "ppage", "qpage", "back", "close"} <= seen)

    def test_queue_navigation_buttons_only_when_useful(self):
        first = [b.text for r in keyboards.queue_keyboard(self.CHAT, 0, 3, True).inline_keyboard for b in r]
        self.assertNotIn("‹ Prev", first)
        self.assertIn("Next ›", first)
        single = [b.text for r in keyboards.queue_keyboard(self.CHAT, 0, 1, True).inline_keyboard for b in r]
        self.assertEqual(single, ["‹ Back"])

    def test_admin_keyboards_use_known_actions(self):
        for markup in (keyboards.admin_keyboard(), keyboards.admin_back_keyboard(), keyboards.confirm_leaveall_keyboard()):
            for row in markup.inline_keyboard:
                for b in row:
                    self.assertIn(b.callback_data.split(":")[1], keyboards.ADMIN_ACTIONS)


class MiscTests(unittest.TestCase):
    def test_help_shows_admin_section_only_for_sudo(self):
        self.assertNotIn("/addassistant", ui.help_text(False))
        self.assertIn("/addassistant", ui.help_text(True))

    def test_formatters(self):
        self.assertEqual(format_duration(200), "3:20")
        self.assertEqual(format_duration(3725), "1:02:05")
        self.assertEqual(format_duration(0), "LIVE")
        self.assertEqual(progress_bar(0, 100, 10), "▱" * 10)
        self.assertEqual(progress_bar(100, 100, 10), "▰" * 10)
        self.assertEqual(progress_bar(500, 100, 10), "▰" * 10)     # never overflows
        self.assertEqual(len(truncate("x" * 100, 10)), 10)


if __name__ == "__main__":
    unittest.main()
