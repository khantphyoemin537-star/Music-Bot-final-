import tests._bootstrap  # noqa: F401
import asyncio
import time
import unittest
from unittest import mock

import config
from core import assistants as assistants_mod
from core.assistants import AssistantState
from tests.helpers import SESSION, FakeAdapter, FakeBot, FakeClient, FloodWait, make_pool, track
from utils.errors import (AssistantNotInChat, AssistantUnavailable, NoAssistant, PoolBusy, UserError)

S2 = "T" * 60
S3 = "U" * 60


class PoolBase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.pool = make_pool()
        self.lost, self.closed, self.ended = [], [], []

        async def lost(chat_id, label):
            self.lost.append((chat_id, label))

        async def closed(chat_id, reason):
            self.closed.append((chat_id, reason))

        async def ended(chat_id):
            self.ended.append(chat_id)

        self.pool.on_assistant_lost, self.pool.on_chat_closed, self.pool.on_stream_end = lost, closed, ended


class AddTests(PoolBase):
    async def test_add_and_describe(self):
        a = await self.pool.add(SESSION, "main")
        self.assertEqual(a.state, AssistantState.ONLINE)
        self.assertEqual(self.pool.status()[0]["username"], "user_main")
        self.assertNotIn(SESSION, repr(a))                      # session never in repr

    async def test_duplicate_label_rejected(self):
        await self.pool.add(SESSION, "main")
        with self.assertRaises(UserError):
            await self.pool.add(S2, "main")
        self.assertEqual(len(self.pool.assistants), 1)

    async def test_same_account_under_other_label_rejected_and_stopped(self):
        await self.pool.add(SESSION, "main")
        with self.assertRaises(UserError) as ctx:
            await self.pool.add(SESSION, "again")
        self.assertIn("already in the pool", ctx.exception.message)
        self.assertEqual(len(self.pool.assistants), 1)
        self.assertTrue(FakeClient.instances[-1].stopped)        # duplicate client was shut down

    async def test_invalid_label_and_session(self):
        for label in ("", "bad label", "x" * 40, "../x"):
            with self.assertRaises(UserError):
                await self.pool.add(SESSION, label)
        for session in ("short", "has space " + "x" * 60):
            with self.assertRaises(UserError):
                await self.pool.add(session, "ok")

    async def test_half_started_assistant_is_cleaned_up(self):
        real = FakeAdapter.__init__

        def boom(self_, client):
            real(self_, client)
            self_.start_error = RuntimeError("tgcalls failed to start")

        with mock.patch.object(FakeAdapter, "__init__", boom):
            with self.assertRaises(UserError):
                await self.pool.add(SESSION, "main")
        self.assertEqual(self.pool.assistants, [])
        self.assertTrue(FakeClient.instances[-1].stopped)        # client not leaked

    async def test_bad_session_gets_friendly_message_without_leaking_it(self):
        err = type("AuthKeyUnregistered", (Exception,), {})(f"bad key {SESSION}")
        with mock.patch.object(FakeClient, "start", side_effect=err):
            with self.assertRaises(UserError) as ctx:
                await self.pool.add(SESSION, "main")
        self.assertIn("invalid", ctx.exception.message)
        self.assertNotIn(SESSION, ctx.exception.message)

    async def test_floodwait_on_start_is_waited_out_once(self):
        calls = {"n": 0}
        original = FakeClient.start

        async def flaky(self_):
            calls["n"] += 1
            if calls["n"] == 1:
                raise FloodWait(3)
            return await original(self_)

        sleep = mock.AsyncMock()
        with mock.patch.object(FakeClient, "start", flaky), mock.patch.object(assistants_mod.asyncio, "sleep", sleep):
            a = await self.pool.add(SESSION, "main")
        self.assertEqual(a.state, AssistantState.ONLINE)
        sleep.assert_awaited_with(4)

    async def test_start_all_keeps_failed_assistants_for_retry_and_disables_duplicates(self):
        FakeClient.start_fail_labels = {"broken"}
        orig = FakeClient.start

        async def start(self_):
            if self_.label == "broken":
                raise RuntimeError("network down")
            return await orig(self_)

        with mock.patch.object(FakeClient, "start", start):
            await self.pool.start_all([
                {"label": "ok", "session_string": SESSION},
                {"label": "broken", "session_string": S2},
                {"label": "twin", "session_string": SESSION},      # same account as "ok"
            ])
        states = {a.label: a.state for a in self.pool.assistants}
        self.assertEqual(states["ok"], AssistantState.ONLINE)
        self.assertEqual(states["broken"], AssistantState.FAILED)
        self.assertEqual(states["twin"], AssistantState.FAILED)
        self.assertTrue(self.pool.get("twin").disabled)
        self.assertFalse(self.pool.get("broken").disabled)


class RoutingTests(PoolBase):
    async def test_errors_when_no_assistant_or_all_offline(self):
        with self.assertRaises(NoAssistant):
            self.pool.pick(1)
        a = await self.pool.add(SESSION, "main")
        a.state = AssistantState.OFFLINE
        with self.assertRaises(AssistantUnavailable):
            self.pool.pick(1)

    async def test_least_loaded_and_limit(self):
        await self.pool.add(SESSION, "a")
        await self.pool.add(S2, "b")
        for chat in (-1, -2, -3, -4):
            await self.pool.play(chat, track("x"))
        counts = sorted(len(x.active_chats) for x in self.pool.assistants)
        self.assertEqual(counts, [2, 2])                          # spread evenly (limit is 2 in tests)
        with self.assertRaises(PoolBusy):
            await self.pool.play(-5, track("x"))

    async def test_existing_chat_keeps_its_assistant(self):
        await self.pool.add(SESSION, "a")
        await self.pool.add(S2, "b")
        first = await self.pool.play(-1, track("x"))
        again = await self.pool.play(-1, track("y"))
        self.assertIs(first, again)
        self.assertEqual(len(first.active_chats), 1)

    async def test_failed_play_rolls_back_reservation_and_leaves_ghost_call(self):
        a = await self.pool.add(SESSION, "a")
        adapter = FakeAdapter.instances[-1]
        adapter.play_error = RuntimeError("ffmpeg")
        with self.assertRaises(RuntimeError):
            await self.pool.play(-1, track("x"))
        self.assertEqual(a.active_chats, set())
        self.assertIsNone(self.pool.assistant_for(-1))
        self.assertEqual(adapter.left, [-1])                      # best-effort leave after failed join

    async def test_cancelled_play_releases_slot(self):
        a = await self.pool.add(SESSION, "a")
        adapter = FakeAdapter.instances[-1]

        async def hang(chat_id, t):
            await asyncio.sleep(30)

        adapter.play = hang
        task = asyncio.create_task(self.pool.play(-1, track("x")))
        await asyncio.sleep(0.05)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual(a.active_chats, set())

    async def test_leave_is_idempotent_and_frees_slot_even_if_leave_fails(self):
        a = await self.pool.add(SESSION, "a")
        adapter = FakeAdapter.instances[-1]
        await self.pool.play(-1, track("x"))
        adapter.leave_error = RuntimeError("telegram hiccup")
        await self.pool.leave(-1)
        self.assertEqual(a.active_chats, set())
        await self.pool.leave(-1)                                  # second call is a no-op

    async def test_volume_applied_after_play(self):
        await self.pool.add(SESSION, "a")
        await self.pool.play(-1, track("x"), volume=130)
        self.assertEqual(FakeAdapter.instances[-1].volumes[-1], 130)


class MembershipTests(PoolBase):
    async def test_assistant_is_brought_into_group_with_single_use_invite(self):
        a = await self.pool.add(SESSION, "a")
        self.pool.bot = FakeBot(username=None)
        FakeClient.instances[-1].member = False
        await self.pool.play(-1, track("x"))
        self.assertEqual(FakeClient.instances[-1].joined, ["https://t.me/+abc123"])
        self.assertEqual(self.pool.bot.links, 1)

    async def test_public_group_joined_by_username(self):
        await self.pool.add(SESSION, "a")
        self.pool.bot = FakeBot(username="somegroup")
        FakeClient.instances[-1].member = False
        await self.pool.play(-1, track("x"))
        self.assertEqual(FakeClient.instances[-1].joined, ["somegroup"])
        self.assertEqual(self.pool.bot.links, 0)

    async def test_manual_instructions_when_bot_cannot_invite(self):
        await self.pool.add(SESSION, "a")
        self.pool.bot = FakeBot(can_invite=False)
        FakeClient.instances[-1].member = False
        with self.assertRaises(AssistantNotInChat) as ctx:
            await self.pool.play(-1, track("x"))
        self.assertIn("@user_a", ctx.exception.message)
        self.assertIn("Invite users", ctx.exception.message)
        self.assertIsNone(self.pool.assistant_for(-1))

    async def test_banned_assistant_gets_clear_error(self):
        await self.pool.add(SESSION, "a")
        FakeClient.instances[-1].member_status = "BANNED"
        with self.assertRaises(AssistantNotInChat) as ctx:
            await self.pool.play(-1, track("x"))
        self.assertIn("banned", ctx.exception.message)


class LifecycleTests(PoolBase):
    async def test_remove_leaves_chats_notifies_and_stops_client(self):
        await self.pool.add(SESSION, "a")
        client, adapter = FakeClient.instances[-1], FakeAdapter.instances[-1]
        await self.pool.play(-1, track("x"))
        self.assertEqual(await self.pool.remove("a"), 1)
        self.assertEqual(adapter.left, [-1])
        self.assertEqual(self.lost, [(-1, "a")])
        self.assertTrue(client.stopped)
        self.assertEqual(self.pool.assistants, [])
        self.assertIsNone(self.pool.assistant_for(-1))
        self.assertIsNone(await self.pool.remove("a"))

    async def test_dead_assistant_is_recovered_and_chats_are_told(self):
        a = await self.pool.add(SESSION, "a")
        await self.pool.play(-1, track("x"))
        FakeClient.instances[-1].me_error = ConnectionError("socket closed")
        await self.pool.run_health_checks()
        self.assertEqual(a.state, AssistantState.ONLINE)          # 1 failed probe: not yet
        await self.pool.run_health_checks()                       # 2nd: threshold -> recover
        self.assertEqual(a.state, AssistantState.ONLINE)
        self.assertEqual(len(FakeClient.instances), 2)            # a brand-new client was started
        self.assertEqual(self.lost, [(-1, "a")])
        self.assertIsNone(self.pool.assistant_for(-1))
        self.assertTrue(FakeClient.instances[0].stopped)

    async def test_flood_wait_during_probe_is_not_an_outage(self):
        await self.pool.add(SESSION, "a")
        FakeClient.instances[-1].me_error = FloodWait(30)
        for _ in range(4):
            await self.pool.run_health_checks()
        self.assertEqual(len(FakeClient.instances), 1)

    async def test_failed_recovery_backs_off_then_retries(self):
        a = await self.pool.add(SESSION, "a")
        FakeClient.instances[-1].me_error = ConnectionError("down")
        orig = FakeClient.start

        async def still_down(self_):
            raise ConnectionError("still down")

        await self.pool.run_health_checks()
        with mock.patch.object(FakeClient, "start", still_down):
            await self.pool.run_health_checks()
        self.assertEqual(a.state, AssistantState.FAILED)
        self.assertGreater(a.next_retry_at, time.time())
        self.assertEqual(a.backoff, 60.0)
        count = len(FakeClient.instances)
        await self.pool.run_health_checks()                       # too early: no new attempt
        self.assertEqual(len(FakeClient.instances), count)
        with mock.patch("core.assistants.time.time", return_value=a.next_retry_at + 1):
            await self.pool.run_health_checks()                   # backoff elapsed: retried and healthy
        self.assertEqual(a.state, AssistantState.ONLINE)

    async def test_disabled_assistant_is_never_retried(self):
        await self.pool.start_all([{"label": "ok", "session_string": SESSION}, {"label": "twin", "session_string": SESSION}])
        n = len(FakeClient.instances)
        with mock.patch("core.assistants.time.time", return_value=time.time() + 10_000):
            await self.pool.run_health_checks()
        self.assertEqual(len(FakeClient.instances), n)

    async def test_events_only_count_for_the_owning_assistant(self):
        await self.pool.add(SESSION, "a")
        await self.pool.add(S2, "b")
        await self.pool.play(-1, track("x"))
        owner = self.pool.assistant_for(-1)
        owner_adapter = next(ad for ad in FakeAdapter.instances if ad.client.label == owner.label)
        other_adapter = next(ad for ad in FakeAdapter.instances if ad.client.label != owner.label)
        await other_adapter.on_end(-1)                             # not the owner: ignored
        self.assertEqual(self.ended, [])
        await owner_adapter.on_end(-1)
        self.assertEqual(self.ended, [-1])
        await owner_adapter.on_closed(-1, "CLOSED_VOICE_CHAT")
        self.assertEqual(self.closed, [(-1, "CLOSED_VOICE_CHAT")])
        self.assertIsNone(self.pool.assistant_for(-1))             # mapping released on close

    async def test_shutdown_leaves_all_chats_and_stops_clients(self):
        await self.pool.add(SESSION, "a")
        await self.pool.play(-1, track("x"))
        await self.pool.play(-2, track("y"))
        await self.pool.shutdown()
        self.assertEqual(sorted(FakeAdapter.instances[0].left), [-2, -1])
        self.assertTrue(FakeClient.instances[0].stopped)


if __name__ == "__main__":
    unittest.main()
