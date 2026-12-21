import tests._bootstrap  # noqa: F401
import asyncio
import unittest
from types import SimpleNamespace
from unittest import mock

import config
import database.mongo as db
from core import playback
from core.panel import panel
from core.queue import LoopMode, players
from plugins import admin, controls, play, queue_cmds
from tests.fakes_tg import FakeMsg, FakePanelBot, FakeQuery, FakeTgClient
from tests.helpers import SESSION, FakeAdapter, FakeClient, FakeDB, FakeNotifier, make_pool, track
from tests.test_playback import PlaybackBase
from utils import decorators

CHAT = -1001
CB = r"^ctrl:(\w+):(-?\d+)(?::(\d+))?$"


class PluginBase(PlaybackBase):
    @property
    def player(self):
        return players.get(CHAT)

    async def asyncSetUp(self):
        await super().asyncSetUp()
        decorators._admin_cache.clear()
        self.bot = FakePanelBot()
        panel.bind(self.bot)
        panel._panels.clear()
        self.patches.append(mock.patch.object(playback, "notifier", panel))
        self.patches[-1].start()
        self.client = FakeTgClient(admins={10})          # user 10 is a chat admin, user 5 is a plain member

    def last_reply(self, msg):
        return msg.replies[-1].body if msg.replies else None

    async def start_playing(self, *titles):
        await playback.play_tracks(CHAT, [track(t) for t in titles])
        await panel.show(CHAT)
        return panel._panels[CHAT].message_id


class TextCommandTests(PluginBase):
    async def test_non_admin_cannot_pause_and_nothing_changes(self):
        await self.start_playing("a")
        msg = FakeMsg(CHAT, user_id=5, text="/pause")
        await controls.pause_cmd(self.client, msg)
        self.assertIn("Only chat admins", self.last_reply(msg))
        self.assertFalse(self.player.is_paused)

    async def test_admin_can_pause_and_resume(self):
        await self.start_playing("a")
        await controls.pause_cmd(self.client, FakeMsg(CHAT, user_id=10, text="/pause"))
        self.assertTrue(self.player.is_paused)
        msg = FakeMsg(CHAT, user_id=10, text="/resume")
        await controls.resume_cmd(self.client, msg)
        self.assertFalse(self.player.is_paused)
        self.assertIn("Resumed", self.last_reply(msg))

    async def test_anonymous_admin_is_treated_as_admin(self):
        await self.start_playing("a", "b")
        msg = FakeMsg(CHAT, user_id=None, text="/skip", sender_chat=SimpleNamespace(id=CHAT, title="Group"))
        await controls.skip_cmd(self.client, msg)
        self.assertEqual(self.player.current.title, "b")

    async def test_other_channel_posting_as_sender_chat_is_not_admin(self):
        await self.start_playing("a", "b")
        msg = FakeMsg(CHAT, user_id=None, text="/skip", sender_chat=SimpleNamespace(id=-999, title="Other"))
        await controls.skip_cmd(self.client, msg)
        self.assertEqual(self.player.current.title, "a")

    async def test_sudo_and_everyone_mode_grant_control(self):
        await self.start_playing("a", "b")
        await db.add_sudo(77)
        await controls.skip_cmd(self.client, FakeMsg(CHAT, user_id=77, text="/skip"))
        self.assertEqual(self.player.current.title, "b")
        await db.set_chat_setting(CHAT, "play_mode", "everyone")
        await controls.pause_cmd(self.client, FakeMsg(CHAT, user_id=5, text="/pause"))
        self.assertTrue(self.player.is_paused)

    async def test_nothing_playing_gives_the_empty_state(self):
        msg = FakeMsg(CHAT, user_id=10, text="/skip")
        await controls.skip_cmd(self.client, msg)
        self.assertIn("NOTHING PLAYING", self.last_reply(msg))

    async def test_stop_clears_and_player_message_is_retired(self):
        await self.start_playing("a", "b")
        await controls.stop_cmd(self.client, FakeMsg(CHAT, user_id=10, text="/stop"))
        self.assertIsNone(self.player.current)
        self.assertIn("Playback stopped", self.bot.calls[-1][3])


class QueueCommandTests(PluginBase):
    async def test_loop_volume_shuffle_clear(self):
        await self.start_playing("a", "b", "c", "d")
        msg = FakeMsg(CHAT, user_id=10, text="/loop queue")
        await queue_cmds.loop_cmd(self.client, msg)
        self.assertEqual(self.player.loop_mode, LoopMode.QUEUE)
        await queue_cmds.loop_cmd(self.client, FakeMsg(CHAT, user_id=10, text="/loop bogus"))
        self.assertEqual(self.player.loop_mode, LoopMode.QUEUE)
        await queue_cmds.loop_cmd(self.client, FakeMsg(CHAT, user_id=10, text="/loop"))   # cycles queue -> off
        self.assertEqual(self.player.loop_mode, LoopMode.OFF)

        msg = FakeMsg(CHAT, user_id=10, text="/volume 150%")
        await queue_cmds.volume_cmd(self.client, msg)
        self.assertEqual(self.player.volume, 150)
        msg = FakeMsg(CHAT, user_id=10, text="/volume 999")
        await queue_cmds.volume_cmd(self.client, msg)
        self.assertEqual(self.player.volume, 150)
        self.assertIn("Usage", self.last_reply(msg))

        await queue_cmds.shuffle_cmd(self.client, FakeMsg(CHAT, user_id=10, text="/shuffle"))
        msg = FakeMsg(CHAT, user_id=10, text="/clearqueue")
        await queue_cmds.clear_queue_cmd(self.client, msg)
        self.assertEqual(len(self.player.queue), 0)
        self.assertEqual(self.player.current.title, "a")           # current track keeps playing

    async def test_volume_without_argument_is_readable_by_anyone(self):
        msg = FakeMsg(CHAT, user_id=5, text="/volume")
        await queue_cmds.volume_cmd(self.client, msg)
        self.assertIn("100%", self.last_reply(msg))

    async def test_anonymous_admin_no_longer_crashes_control_commands(self):
        await self.start_playing("a", "b", "c")
        anon = SimpleNamespace(id=CHAT, title="Group")
        for text, handler in (("/shuffle", queue_cmds.shuffle_cmd), ("/loop", queue_cmds.loop_cmd),
                              ("/volume 90", queue_cmds.volume_cmd), ("/clearqueue", queue_cmds.clear_queue_cmd)):
            await handler(self.client, FakeMsg(CHAT, user_id=None, text=text, sender_chat=anon))   # must not raise

    async def test_queue_command_shows_paginated_queue(self):
        await self.start_playing("a", "b")
        msg = FakeMsg(CHAT, user_id=5, text="/queue")
        await queue_cmds.queue_cmd(self.client, msg)
        self.assertIn("QUEUE", self.last_reply(msg))

    async def test_setplaymode_requires_a_real_admin_even_in_everyone_mode(self):
        await db.set_chat_setting(CHAT, "play_mode", "everyone")
        msg = FakeMsg(CHAT, user_id=5, text="/setplaymode admin")          # plain member, everyone-mode on
        await queue_cmds.set_play_mode_cmd(self.client, msg)
        self.assertIn("Only chat admins", self.last_reply(msg))
        self.assertEqual((await db.get_chat_settings(CHAT))["play_mode"], "everyone")
        await queue_cmds.set_play_mode_cmd(self.client, FakeMsg(CHAT, user_id=10, text="/setplaymode admin"))
        self.assertEqual((await db.get_chat_settings(CHAT))["play_mode"], "admin_only")

    async def test_setplaymode_reports_when_it_could_not_save(self):
        self.fake_db.down = True
        msg = FakeMsg(CHAT, user_id=10, text="/setplaymode everyone")
        await queue_cmds.set_play_mode_cmd(self.client, msg)
        self.assertIn("Nothing was changed", self.last_reply(msg))


class CallbackTests(PluginBase):
    async def press(self, action, user_id=10, message_id=None, arg=None, chat=CHAT, msg_chat=CHAT):
        mid = message_id if message_id is not None else panel._panels[CHAT].message_id
        message = FakeMsg(msg_chat, user_id=None)
        message.id = mid
        data = f"ctrl:{action}:{chat}" + (f":{arg}" if arg is not None else "")
        query = FakeQuery(data, message, user_id).with_pattern(CB)
        await controls.controls_cb(self.client, query)
        return query, message

    async def test_buttons_do_real_work(self):
        await self.start_playing("a", "b", "c")
        q, _ = await self.press("pause")
        self.assertTrue(self.player.is_paused)
        self.assertEqual(q.answers[-1], ("Paused", False))
        q, _ = await self.press("pause")
        self.assertEqual(q.answers[-1][0], "Already paused")
        await self.press("resume")
        self.assertFalse(self.player.is_paused)
        await self.press("loop")
        self.assertEqual(self.player.loop_mode, LoopMode.SINGLE)
        await self.press("shuffle")
        self.assertEqual({t.title for t in self.player.queue}, {"b", "c"})     # order is random, content is not
        await self.press("skip")
        self.assertIn(self.player.current.title, {"b", "c"})
        await self.press("prev")
        self.assertEqual(self.player.current.title, "a")
        await self.press("stop")
        self.assertIsNone(self.player.current)

    async def test_volume_panel_buttons(self):
        await self.start_playing("a")
        await self.press("volume")
        self.assertEqual(panel._panels[CHAT].view, "volume")
        await self.press("volup")
        self.assertEqual(self.player.volume, 110)
        await self.press("voldn")
        await self.press("voldn")
        self.assertEqual(self.player.volume, 90)
        await self.press("volset", arg=200)
        self.assertEqual(self.player.volume, 200)
        await self.press("volup")
        self.assertEqual(self.player.volume, 200)                  # clamped
        await self.press("back")
        self.assertEqual(panel._panels[CHAT].view, "player")

    async def test_queue_view_is_open_to_everyone_but_controls_are_not(self):
        await self.start_playing("a", "b")
        q, _ = await self.press("queue", user_id=5)                # plain member may look at the queue
        self.assertEqual(panel._panels[CHAT].view, "queue")
        q, _ = await self.press("skip", user_id=5)                 # ...but not skip
        self.assertEqual(q.answers[-1], ("Only chat admins can do that.", True))
        self.assertEqual(self.player.current.title, "a")

    async def test_stale_player_message_is_rejected_and_loses_its_keyboard(self):
        await self.start_playing("a", "b")
        q, message = await self.press("skip", message_id=424242)
        self.assertIn("outdated", q.answers[-1][0])
        self.assertTrue(q.answers[-1][1])
        self.assertIsNone(message.markup)
        self.assertEqual(self.player.current.title, "a")           # nothing was skipped

    async def test_buttons_after_playback_ended(self):
        await self.start_playing("a")
        mid = panel._panels[CHAT].message_id
        await playback.stop(CHAT)
        q, message = await self.press("skip", message_id=mid)
        self.assertEqual(q.answers[-1][0], "Nothing is playing right now.")
        self.assertIsNone(message.markup)

    async def test_forged_or_mismatched_chat_id_is_refused(self):
        await self.start_playing("a", "b")
        q, _ = await self.press("skip", chat=CHAT, msg_chat=-555)
        self.assertEqual(q.answers[-1][0], "This button is no longer valid.")
        self.assertEqual(self.player.current.title, "a")

    async def test_inaccessible_message_is_handled(self):
        await self.start_playing("a")
        query = FakeQuery(f"ctrl:skip:{CHAT}", None).with_pattern(CB)
        await controls.controls_cb(self.client, query)
        self.assertIn("no longer valid", query.answers[-1][0])

    async def test_close_needs_permission(self):
        await self.start_playing("a")
        msg = FakeMsg(CHAT, user_id=None)
        denied = FakeQuery(f"ctrl:close:{CHAT}", msg, 5).with_pattern(CB)
        await controls.controls_cb(self.client, denied)
        self.assertFalse(msg.deleted)
        allowed = FakeQuery(f"ctrl:close:{CHAT}", msg, 10).with_pattern(CB)
        await controls.controls_cb(self.client, allowed)
        self.assertTrue(msg.deleted)

    async def test_command_message_queue_paging(self):
        await self.start_playing("now")
        self.player.max_size = 100
        self.player.enqueue_many([track(f"q{i}") for i in range(12)])
        msg = FakeMsg(CHAT, user_id=None)
        query = FakeQuery(f"ctrl:qpage:{CHAT}:1", msg, 5).with_pattern(CB)
        await controls.controls_cb(self.client, query)
        self.assertIn("Page 2 of 2", msg.body)

    async def test_playback_errors_become_toasts_not_exceptions(self):
        await self.start_playing("a")
        self.adapter.pause_error = RuntimeError("telegram said no")
        q, _ = await self.press("pause")
        self.assertTrue(q.answers[-1][1])
        self.assertIn("Playback failed", q.answers[-1][0])


class PlayCommandTests(PluginBase):
    def resolver(self, tracks):
        return mock.patch.object(play.resolver, "resolve", mock.AsyncMock(return_value=tracks))

    async def test_play_starts_shows_player_and_records_chat_and_user(self):
        msg = FakeMsg(CHAT, user_id=5, text="/play lofi")
        with self.resolver([track("Lofi")]):
            await play.play_cmd(self.client, msg)
        self.assertEqual(self.player.current.title, "Lofi")
        self.assertEqual((self.player.current.requested_by, self.player.current.requested_by_id), ("Bob", 5))
        self.assertTrue(msg.replies[0].deleted)                    # "Searching…" replaced by the player
        self.assertEqual(self.bot.kinds(), ["text"])                # player message was sent
        self.assertEqual(await db.count_chats(), 1)
        self.assertEqual(await db.count_users(), 1)

    async def test_second_play_shows_queue_card_with_position(self):
        await self.start_playing("a")
        msg = FakeMsg(CHAT, user_id=5, text="/play b")
        with self.resolver([track("b")]):
            await play.play_cmd(self.client, msg)
        self.assertIn("ADDED TO QUEUE", msg.replies[0].body)
        self.assertIn("#1", msg.replies[0].body)

    async def test_playlist_summary(self):
        msg = FakeMsg(CHAT, user_id=5, text="/play https://open.spotify.com/playlist/x")
        with self.resolver([track(str(i)) for i in range(4)]):
            await play.play_cmd(self.client, msg)
        self.assertIn("3 tracks queued", msg.replies[0].body)

    async def test_no_active_voice_chat_has_its_own_screen(self):
        self.adapter.play_error = type("NoActiveGroupCall", (Exception,), {})()
        msg = FakeMsg(CHAT, user_id=5, text="/play x")
        with self.resolver([track("x")]):
            await play.play_cmd(self.client, msg)
        self.assertIn("NO ACTIVE VOICE CHAT", msg.replies[0].body)
        self.assertIsNone(self.player.current)

    async def test_resolver_error_is_shown_and_nothing_is_queued(self):
        msg = FakeMsg(CHAT, user_id=5, text="/play x")
        with mock.patch.object(play.resolver, "resolve", mock.AsyncMock(side_effect=playback.UserError("That video is private."))):
            await play.play_cmd(self.client, msg)
        self.assertIn("private", msg.replies[0].body)
        self.assertIsNone(self.player.current)

    async def test_unexpected_resolver_crash_gives_generic_message_without_internals(self):
        msg = FakeMsg(CHAT, user_id=5, text="/play x")
        with mock.patch.object(play.resolver, "resolve", mock.AsyncMock(side_effect=KeyError("secret internal detail"))):
            await play.play_cmd(self.client, msg)
        self.assertNotIn("secret internal detail", msg.replies[0].body)
        self.assertIn("Playback failed", msg.replies[0].body)

    async def test_queue_full_message(self):
        await self.start_playing("a", *[str(i) for i in range(5)])      # queue limit is 5 in tests
        msg = FakeMsg(CHAT, user_id=5, text="/play more")
        with self.resolver([track("more")]):
            await play.play_cmd(self.client, msg)
        self.assertIn("queue is full", msg.replies[0].body)

    async def test_media_message_with_play_in_caption_does_not_crash(self):
        msg = FakeMsg(CHAT, user_id=5, text=None, caption="/play")
        msg.text = None
        with self.resolver([track("From file")]):
            await play.play_cmd(self.client, msg)
        self.assertEqual(self.player.current.title, "From file")

    async def test_anonymous_admin_can_play(self):
        msg = FakeMsg(CHAT, user_id=None, text="/play x", sender_chat=SimpleNamespace(id=CHAT, title="The Group"))
        with self.resolver([track("x")]):
            await play.play_cmd(self.client, msg)
        self.assertEqual(self.player.current.requested_by, "The Group")

    async def test_downloaded_file_is_removed_when_playback_cannot_start(self):
        import os
        path = os.path.join(config.DOWNLOAD_DIR, "tg_orphan.mp3")
        with open(path, "wb") as fh:
            fh.write(b"x")
        self.adapter.play_error = RuntimeError("boom")
        msg = FakeMsg(CHAT, user_id=5, text="/play")
        with self.resolver([track("f", local_path=path)]):
            await play.play_cmd(self.client, msg)
        self.assertFalse(os.path.exists(path))


class AdminTests(PluginBase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.pool.assistants.clear()                               # start from an empty pool
        self.patches.append(mock.patch.object(admin, "pool", self.pool))
        self.patches[-1].start()

    async def test_sudo_filter_fails_closed_and_owner_always_passes(self):
        owner = FakeMsg(-1, user_id=config.OWNER_ID, private=True)
        stranger = FakeMsg(-1, user_id=999, private=True)
        anonymous = FakeMsg(-1, user_id=None, private=True)
        self.assertTrue(await decorators._sudo_filter(None, None, owner))
        self.assertFalse(await decorators._sudo_filter(None, None, stranger))
        self.assertFalse(await decorators._sudo_filter(None, None, anonymous))
        self.fake_db.down = True
        self.assertTrue(await decorators._sudo_filter(None, None, owner))
        self.assertFalse(await decorators._sudo_filter(None, None, FakeMsg(-1, user_id=999)))

    async def test_addassistant_deletes_the_message_with_the_session_and_never_echoes_it(self):
        msg = FakeMsg(config.OWNER_ID, user_id=config.OWNER_ID, text=f"/addassistant {SESSION} helper", private=True)
        client = FakeTgClient()
        await admin.add_assistant_cmd(client, msg)
        self.assertTrue(msg.deleted)
        self.assertIsNotNone(self.pool.get("helper"))
        saved = await db.get_assistants()
        self.assertEqual([(a["label"], a["session_string"]) for a in saved], [("helper", SESSION)])
        self.assertIn("is online", client.messages[-1].body)
        self.assertNotIn(SESSION, client.all_text())

    async def test_addassistant_failure_message_is_friendly(self):
        msg = FakeMsg(1, user_id=config.OWNER_ID, text="/addassistant tooshort", private=True)
        client = FakeTgClient()
        await admin.add_assistant_cmd(client, msg)
        self.assertEqual(len(self.pool.assistants), 0)
        self.assertEqual(await db.get_assistants(), [])
        self.assertIn("valid session string", client.messages[-1].body)

    async def test_addassistant_warns_when_database_is_down(self):
        self.fake_db.down = True
        msg = FakeMsg(1, user_id=config.OWNER_ID, text=f"/addassistant {SESSION}", private=True)
        client = FakeTgClient()
        await admin.add_assistant_cmd(client, msg)
        self.assertIsNotNone(self.pool.get("assistant1"))           # auto label
        self.assertIn("NOT saved", client.messages[-1].body)
        self.assertIn("is online", client.messages[-1].body)

    async def test_removeassistant_reports_disconnected_chats(self):
        await self.pool.add(SESSION, "helper")
        await db.add_assistant(SESSION, "helper")
        await playback.play_tracks(CHAT, [track("a")])
        msg = FakeMsg(1, user_id=config.OWNER_ID, text="/removeassistant helper", private=True)
        await admin.remove_assistant_cmd(self.client, msg)
        self.assertIn("disconnected from 1 voice chat", self.last_reply(msg))
        self.assertIsNone(self.pool.get("helper"))
        self.assertEqual(await db.get_assistants(), [])
        msg = FakeMsg(1, user_id=config.OWNER_ID, text="/removeassistant helper", private=True)
        await admin.remove_assistant_cmd(self.client, msg)
        self.assertIn("No assistant named", self.last_reply(msg))

    async def test_addsudo_validation(self):
        for text in ("/addsudo", "/addsudo abc", "/addsudo -100123", "/addsudo 0"):
            msg = FakeMsg(1, user_id=config.OWNER_ID, text=text, private=True)
            await admin.add_sudo_cmd(self.client, msg)
            self.assertIn("Usage", self.last_reply(msg))
        msg = FakeMsg(1, user_id=config.OWNER_ID, text=f"/addsudo {config.OWNER_ID}", private=True)
        await admin.add_sudo_cmd(self.client, msg)
        self.assertIn("already has full access", self.last_reply(msg))
        await admin.add_sudo_cmd(self.client, FakeMsg(1, user_id=config.OWNER_ID, text="/addsudo 4242", private=True))
        self.assertEqual(await db.get_sudoers(), [4242])
        await admin.del_sudo_cmd(self.client, FakeMsg(1, user_id=config.OWNER_ID, text="/delsudo 4242", private=True))
        self.assertEqual(await db.get_sudoers(), [])

    async def test_broadcast_prunes_dead_chats_and_survives_floodwait(self):
        for cid in (-1, -2, -3):
            await db.add_served_chat(cid, "g")
        outcomes = {-1: None, -2: type("ChatWriteForbidden", (Exception,), {})(), -3: None}
        flood = type("FloodWait", (Exception,), {"value": 1})()
        calls = {"n": 0}

        async def copy(target):
            calls["n"] += 1
            if target == -3 and calls["n"] == 3:
                raise flood                                        # first attempt at -3 hits a FloodWait
            if outcomes[target] is not None:
                raise outcomes[target]

        source = SimpleNamespace(copy=copy)
        msg = FakeMsg(1, user_id=config.OWNER_ID, text="/broadcast", private=True, reply=source)
        with mock.patch("utils.compat.asyncio.sleep", mock.AsyncMock()):
            await admin.broadcast_cmd(self.client, msg)
        self.assertEqual(sorted(await db.get_served_chats()), [-3, -1])      # -2 (write-forbidden) was pruned
        self.assertIn("Sent: 2", msg.replies[0].edits[-1])
        self.assertFalse(admin._broadcast_running)

    async def test_broadcast_requires_a_reply_and_valid_target(self):
        for text, reply in (("/broadcast", None), ("/broadcast nonsense", SimpleNamespace(copy=None))):
            msg = FakeMsg(1, user_id=config.OWNER_ID, text=text, private=True, reply=reply)
            await admin.broadcast_cmd(self.client, msg)
            self.assertIn("Reply to the message", self.last_reply(msg))

    async def test_stats_and_assistants_views_render(self):
        await self.pool.add(SESSION, "helper")
        for handler, text, needle in ((admin.stats_cmd, "/stats", "STATISTICS"), (admin.list_assistants_cmd, "/assistants", "ASSISTANTS")):
            msg = FakeMsg(1, user_id=config.OWNER_ID, text=text)
            await handler(self.client, msg)
            self.assertIn(needle, self.last_reply(msg))

    async def test_leave_all_vc_command(self):
        await self.pool.add(SESSION, "helper")
        await playback.play_tracks(CHAT, [track("a")])
        msg = FakeMsg(1, user_id=config.OWNER_ID, text="/leaveallvc", private=True)
        await admin.leave_all_vc_cmd(self.client, msg)
        self.assertIn("Left 1 voice chat", self.last_reply(msg))
        self.assertIsNone(self.player.current)

    async def test_admin_panel_callbacks_require_sudo(self):
        msg = FakeMsg(1, user_id=None, private=True)
        denied = FakeQuery("adm:stats", msg, user_id=999).with_pattern(r"^adm:(\w+)$")
        await admin.admin_cb(self.client, denied)
        self.assertEqual(denied.answers[-1], ("Not allowed.", True))
        self.assertEqual(msg.edits, [])
        allowed = FakeQuery("adm:stats", msg, user_id=config.OWNER_ID).with_pattern(r"^adm:(\w+)$")
        await admin.admin_cb(self.client, allowed)
        self.assertIn("STATISTICS", msg.body)


if __name__ == "__main__":
    unittest.main()
