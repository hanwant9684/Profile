import os
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

os.environ.setdefault("API_ID", "12345")
os.environ.setdefault("API_HASH", "test_api_hash")
os.environ.setdefault("BOT_TOKEN", "12345:test_token")

from bot import database, login


class SessionCommandTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        login.login_states.clear()
        self.message = SimpleNamespace(
            text="/session secret-session", from_user=SimpleNamespace(id=123),
            chat=SimpleNamespace(type="private", id=456), delete=AsyncMock(), reply=AsyncMock(),
        )
        self.user = {"telegram_id": 123, "phone_session_string": None, "role": "free"}
        self.probe = SimpleNamespace(
            connect=AsyncMock(return_value=True), get_me=AsyncMock(return_value=SimpleNamespace(is_bot=False)),
            disconnect=AsyncMock(), is_connected=True,
        )
        self.patches = [
            patch.object(login, "get_user", AsyncMock(return_value=self.user)),
            patch.object(login, "get_bot_token", AsyncMock(return_value=None)),
            patch.object(login, "save_imported_session", AsyncMock(return_value=True)),
            patch.object(login, "Client", return_value=self.probe),
        ]
        for item in self.patches:
            item.start()
            self.addCleanup(item.stop)
        self.addCleanup(login.login_states.clear)

    async def test_valid_session_cancels_phone_login_and_finishes(self):
        old = SimpleNamespace(disconnect=AsyncMock())
        login.login_states[123] = {"step": "CODE", "client": old}
        await login.session_command(None, self.message)
        self.message.delete.assert_awaited_once()
        login.save_imported_session.assert_awaited_once_with(123, "secret-session")
        self.probe.disconnect.assert_awaited_once()
        old.disconnect.assert_awaited_once()
        self.assertNotIn(123, login.login_states)
        self.assertIn("Account connected", self.message.reply.await_args.args[0])

    async def test_invalid_unauthorized_bot_and_network_sessions_are_not_saved(self):
        for case in ("invalid", "unauthorized", "bot", "network"):
            with self.subTest(case=case):
                login.save_imported_session.reset_mock()
                self.probe.connect = AsyncMock(return_value=case != "unauthorized")
                self.probe.get_me = AsyncMock(return_value=SimpleNamespace(is_bot=case == "bot"))
                if case in ("invalid", "network"):
                    self.probe.connect.side_effect = ValueError("secret-session")
                await login.session_command(None, self.message)
                login.save_imported_session.assert_not_awaited()
                self.assertNotIn("secret-session", self.message.reply.await_args.args[0])

    async def test_existing_session_and_bot_setup_are_preserved(self):
        self.user["phone_session_string"] = "existing"
        await login.session_command(None, self.message)
        login.Client.assert_not_called()
        self.user["phone_session_string"] = None
        login.login_states[123] = {"step": "AWAITING_SETBOT_TOKEN"}
        await login.session_command(None, self.message)
        login.Client.assert_not_called()
        self.assertEqual(login.login_states[123]["step"], "AWAITING_SETBOT_TOKEN")

    async def test_failed_save_keeps_phone_login_and_never_claims_success(self):
        old = SimpleNamespace(disconnect=AsyncMock())
        login.login_states[123] = {"step": "CODE", "client": old}
        login.save_imported_session.return_value = False
        await login.session_command(None, self.message)
        old.disconnect.assert_not_awaited()
        self.assertIn(123, login.login_states)
        self.assertIn("Could not save", self.message.reply.await_args.args[0])

    async def test_private_only_missing_argument_and_deletion_failure(self):
        self.message.chat.type = "group"
        bot = SimpleNamespace(send_message=AsyncMock())
        await login.session_command(bot, self.message)
        self.message.delete.assert_awaited_once()
        bot.send_message.assert_awaited_once()
        login.Client.assert_not_called()
        self.message.chat.type = "private"
        self.message.text = "/session"
        await login.session_command(None, self.message)
        self.assertIn("PYROGRAM", self.message.reply.await_args.args[0])
        self.message.text = "/session secret-session"
        self.message.delete.side_effect = RuntimeError("no permission")
        await login.session_command(None, self.message)
        self.assertTrue(any("could not delete" in call.args[0] for call in self.message.reply.await_args_list))

    async def test_new_user_is_asked_to_start(self):
        login.get_user.return_value = None
        await login.session_command(None, self.message)
        self.assertIn("/start", self.message.reply.await_args.args[0])
        login.Client.assert_not_called()

    async def test_premium_user_is_prompted_for_upload_bot(self):
        self.user["role"] = "premium"
        await login.session_command(None, self.message)
        self.assertEqual(login.login_states[123]["step"], "AWAITING_BOT_TOKEN")
        self.assertIn("upload bot", self.message.reply.await_args.args[0])


class DatabaseTests(unittest.IsolatedAsyncioTestCase):
    async def test_import_updates_only_empty_session_and_clears_old_phone_metadata(self):
        conn = SimpleNamespace(execute=AsyncMock(return_value="UPDATE 1"))
        context = MagicMock()
        context.__aenter__ = AsyncMock(return_value=conn)
        context.__aexit__ = AsyncMock(return_value=None)
        pool = SimpleNamespace(acquire=MagicMock(return_value=context))
        with patch.object(database, "pool", pool):
            self.assertTrue(await database.save_imported_session(123, "secret-session"))
            sql, session, _, user_id = conn.execute.await_args.args
            self.assertIn("phone_number = NULL", sql)
            self.assertIn("two_fa_password = NULL", sql)
            self.assertIn("phone_session_string IS NULL", sql)
            self.assertEqual((session, user_id), ("secret-session", 123))
            conn.execute.return_value = "UPDATE 0"
            self.assertFalse(await database.save_imported_session(123, "other"))
            conn.execute.side_effect = RuntimeError("database unavailable")
            self.assertFalse(await database.save_imported_session(123, "other"))


if __name__ == "__main__":
    unittest.main()
