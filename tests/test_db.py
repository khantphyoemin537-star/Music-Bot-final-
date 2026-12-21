import tests._bootstrap  # noqa: F401
import unittest

import config
import database.mongo as db
from tests.helpers import FakeDB
from utils.errors import DatabaseUnavailable


class DbBase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.fake = FakeDB()
        db.use_database(self.fake)
        db._state.fernet, db._state.fernet_loaded = None, False

    async def asyncTearDown(self):
        db._state.fernet, db._state.fernet_loaded = None, False


class RecordTests(DbBase):
    async def test_no_duplicate_records(self):
        for _ in range(3):
            await db.add_served_chat(-100, "Group")
            await db.add_served_user(5)
            await db.add_sudo(9)
        self.assertEqual(await db.count_chats(), 1)
        self.assertEqual(await db.count_users(), 1)
        self.assertEqual(await db.get_sudoers(), [9])

    async def test_assistant_roundtrip_and_removal(self):
        await db.add_assistant("S" * 60, "main", 42)
        await db.add_assistant("T" * 60, "main", 43)               # same label replaces, no duplicate
        saved = await db.get_assistants()
        self.assertEqual([(a["label"], a["session_string"], a["account_id"]) for a in saved], [("main", "T" * 60, 43)])
        self.assertTrue(await db.remove_assistant("main"))
        self.assertFalse(await db.remove_assistant("main"))

    async def test_sessions_are_encrypted_at_rest_when_key_is_set(self):
        from cryptography.fernet import Fernet

        config.SESSION_ENCRYPTION_KEY = Fernet.generate_key().decode()
        try:
            await db.add_assistant("PLAINTEXT-SESSION-" + "x" * 40, "main")
            raw = self.fake["assistants"].docs[0]["session_string"]
            self.assertTrue(raw.startswith("enc:v1:"))
            self.assertNotIn("PLAINTEXT-SESSION", raw)
            self.assertEqual((await db.get_assistants())[0]["session_string"], "PLAINTEXT-SESSION-" + "x" * 40)
        finally:
            config.SESSION_ENCRYPTION_KEY = ""

    async def test_legacy_plaintext_sessions_still_load_after_enabling_encryption(self):
        await db.add_assistant("LEGACY-" + "x" * 50, "old")          # stored without a key
        from cryptography.fernet import Fernet

        config.SESSION_ENCRYPTION_KEY = Fernet.generate_key().decode()
        db._state.fernet, db._state.fernet_loaded = None, False
        try:
            self.assertEqual((await db.get_assistants())[0]["session_string"], "LEGACY-" + "x" * 50)
        finally:
            config.SESSION_ENCRYPTION_KEY = ""

    async def test_encrypted_sessions_without_key_are_skipped_not_fatal(self):
        from cryptography.fernet import Fernet

        config.SESSION_ENCRYPTION_KEY = Fernet.generate_key().decode()
        await db.add_assistant("x" * 60, "enc")
        config.SESSION_ENCRYPTION_KEY = ""
        db._state.fernet, db._state.fernet_loaded = None, False
        self.assertEqual(await db.get_assistants(), [])

    async def test_invalid_encryption_key_fails_fast(self):
        config.SESSION_ENCRYPTION_KEY = "not-a-valid-key"
        try:
            with self.assertRaises(config.ConfigError):
                db._get_fernet()
        finally:
            config.SESSION_ENCRYPTION_KEY = ""


class SettingsTests(DbBase):
    async def test_defaults_then_persisted_values(self):
        self.assertEqual((await db.get_chat_settings(1))["volume"], 100)
        self.assertTrue(await db.set_chat_setting(1, "volume", 140))
        self.assertTrue(await db.set_chat_setting(1, "loop_mode", "queue"))
        s = await db.get_chat_settings(1)
        self.assertEqual((s["volume"], s["loop_mode"]), (140, "queue"))

    async def test_invalid_settings_are_rejected(self):
        for key, value in (("volume", 0), ("volume", 201), ("loop_mode", "forever"), ("$where", 1), ("play_mode", "x")):
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                await db.set_chat_setting(1, key, value)

    async def test_corrupt_stored_value_falls_back_to_default(self):
        self.fake["settings"].docs.append({"chat_id": 1, "volume": "loud", "loop_mode": "queue"})
        s = await db.get_chat_settings(1)
        self.assertEqual((s["volume"], s["loop_mode"]), (100, "queue"))


class OutageTests(DbBase):
    async def test_noncritical_operations_degrade_gracefully(self):
        self.fake.down = True
        self.assertEqual(await db.get_served_chats(), [])
        self.assertEqual(await db.count_users(), 0)
        self.assertFalse(await db.set_chat_setting(1, "volume", 90))
        self.assertEqual((await db.get_chat_settings(1))["volume"], 100)
        await db.add_served_chat(1, "x")                              # must not raise
        self.assertFalse(db.status()["connected"])

    async def test_critical_operations_raise_a_typed_error(self):
        self.fake.down = True
        with self.assertRaises(DatabaseUnavailable):
            await db.add_assistant("x" * 60, "a")
        with self.assertRaises(DatabaseUnavailable):
            await db.get_assistants()
        with self.assertRaises(DatabaseUnavailable):
            await db.add_sudo(5)

    async def test_owner_keeps_access_during_outage_others_fail_closed(self):
        await db.add_sudo(77)
        self.fake.down = True
        self.assertTrue(await db.is_sudo(config.OWNER_ID))
        self.assertFalse(await db.is_sudo(77))

    async def test_recovery_after_outage(self):
        self.fake.down = True
        await db.get_served_chats()
        self.assertFalse(db.status()["connected"])
        self.fake.down = False
        await db.add_served_chat(2, "y")
        self.assertTrue(db.status()["connected"])
        self.assertEqual(await db.get_served_chats(), [2])

    async def test_not_connected_at_all_is_handled(self):
        db._state.db = None
        self.assertEqual(await db.get_sudoers(), [])
        with self.assertRaises(DatabaseUnavailable):
            await db.add_sudo(1)
        self.assertTrue(await db.is_sudo(config.OWNER_ID))


if __name__ == "__main__":
    unittest.main()
