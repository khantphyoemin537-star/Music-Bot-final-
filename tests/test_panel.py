import tests._bootstrap  # noqa: F401
import unittest

from core.panel import PanelManager
from core.queue import players
from tests.fakes_tg import FakePanelBot
from tests.helpers import track
from utils.errors import UserError

CHAT = -1001


class PanelTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        players._players.clear()
        self.bot = FakePanelBot()
        self.panel = PanelManager()
        self.panel.bind(self.bot)
        self.player = players.get(CHAT)
        self.player.begin(track("Song", thumbnail="https://img.example/a.jpg"))

    async def test_new_track_sends_photo_and_keeps_ids(self):
        await self.panel.show(CHAT)
        self.assertEqual(self.bot.kinds(), ["photo"])
        mid = self.bot.calls[0][2]
        self.assertTrue(self.panel.is_current(CHAT, mid))
        self.assertTrue(self.panel._panels[CHAT].is_media)

    async def test_falls_back_to_text_when_telegram_rejects_the_image(self):
        self.bot.fail_photo = True
        await self.panel.show(CHAT)
        self.assertEqual(self.bot.kinds(), ["text"])
        self.assertFalse(self.panel._panels[CHAT].is_media)

    async def test_no_thumbnail_sends_text(self):
        self.player.current.thumbnail = None
        await self.panel.show(CHAT)
        self.assertEqual(self.bot.kinds(), ["text"])

    async def test_next_track_deletes_old_player_message(self):
        await self.panel.show(CHAT)
        old = self.bot.calls[0][2]
        await self.panel.show(CHAT)
        self.assertEqual(self.bot.kinds(), ["photo", "delete", "photo"])
        self.assertEqual(self.bot.calls[1][2], old)
        self.assertFalse(self.panel.is_current(CHAT, old))

    async def test_refresh_edits_caption_for_photo_and_text_for_text_panels(self):
        await self.panel.show(CHAT)
        self.player.mark_paused()
        await self.panel.refresh(CHAT)
        self.assertEqual(self.bot.calls[-1][0], "edit_caption")
        self.assertIn("PAUSED", self.bot.calls[-1][3])
        self.player.current.thumbnail = None
        await self.panel.show(CHAT)
        await self.panel.refresh(CHAT)
        self.assertEqual(self.bot.calls[-1][0], "edit_text")

    async def test_views_replace_the_card_and_progress_does_not_clobber_them(self):
        await self.panel.show(CHAT)
        self.player.enqueue(track("next"))
        await self.panel.show_queue(CHAT, 0)
        self.assertIn("QUEUE", self.bot.calls[-1][3])
        self.assertEqual(self.panel._panels[CHAT].view, "queue")
        await self.panel.show_volume(CHAT)
        self.assertEqual(self.panel._panels[CHAT].view, "volume")
        await self.panel.refresh(CHAT)
        self.assertEqual(self.panel._panels[CHAT].view, "player")

    async def test_retire_replaces_player_with_final_line_and_no_keyboard(self):
        await self.panel.show(CHAT)
        await self.panel.queue_ended(CHAT)
        kind, _, _, text, markup = self.bot.calls[-1]
        self.assertEqual(kind, "edit_caption")
        self.assertIn("Queue finished", text)
        self.assertIsNone(markup)
        self.assertNotIn(CHAT, self.panel._panels)

    async def test_deleted_panel_message_falls_back_to_a_fresh_message(self):
        await self.panel.show(CHAT)
        self.bot.gone.add(self.bot.calls[0][2])
        await self.panel.stopped(CHAT)
        self.assertEqual(self.bot.kinds()[-1], "text")
        self.assertIn("Playback stopped", self.bot.calls[-1][3])

    async def test_edit_of_deleted_message_forgets_it(self):
        await self.panel.show(CHAT)
        self.bot.gone.add(self.bot.calls[0][2])
        await self.panel.refresh(CHAT)
        self.assertNotIn(CHAT, self.panel._panels)

    async def test_track_failed_notifies_with_safe_text(self):
        await self.panel.track_failed(CHAT, track("<b>x</b>"), UserError("That video is private."))
        self.assertIn("&lt;b&gt;", self.bot.calls[-1][3])
        self.assertIn("private", self.bot.calls[-1][3])

    async def test_nothing_is_sent_when_nothing_is_playing(self):
        self.player.reset_session()
        await self.panel.show(CHAT)
        await self.panel.refresh(CHAT)
        self.assertEqual(self.bot.calls, [])


if __name__ == "__main__":
    unittest.main()
