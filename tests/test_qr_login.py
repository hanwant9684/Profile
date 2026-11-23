import asyncio
import os
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

os.environ.setdefault("API_ID", "12345")
os.environ.setdefault("API_HASH", "test_hash")
os.environ.setdefault("BOT_TOKEN", "12345:test_token")

from pyrogram import Client
from pyrogram.errors import PhoneCodeInvalid
from telethon import errors, functions, types
from telethon.tl.custom.qrlogin import QRLogin
from bot import database, login, qr_login


class QrLoginTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        login.login_states.clear()
        qr_login.telethon_login_states.clear()
        self.photo = SimpleNamespace(delete=AsyncMock(), edit_media=AsyncMock())
        self.message = SimpleNamespace(
            from_user=SimpleNamespace(id=123), text="/qrlogin",
            reply=AsyncMock(), reply_photo=AsyncMock(return_value=self.photo),
            delete=AsyncMock(),
        )
        self.account = SimpleNamespace(id=9876543210, bot=False)
        self.qr = SimpleNamespace(
            url="tg://login?token=synthetic",
            wait=AsyncMock(return_value=self.account),
            recreate=AsyncMock(),
        )
        self.client = SimpleNamespace(
            session=SimpleNamespace(dc_id=2, auth_key=SimpleNamespace(key=bytes(range(256)))),
            connect=AsyncMock(), disconnect=AsyncMock(),
            qr_login=AsyncMock(return_value=self.qr),
            sign_in=AsyncMock(return_value=self.account),
        )
        self.user = {"telegram_id": 123, "phone_session_string": None, "role": "free"}
        self.patches = [
            patch.object(qr_login, "get_user", AsyncMock(return_value=self.user)),
            patch.object(qr_login, "save_qr_session", AsyncMock(return_value=True)),
            patch.object(qr_login, "_show_login_success", AsyncMock()),
            patch.object(qr_login, "TelegramClient", return_value=self.client),
        ]
        for p in self.patches:
            p.start()
            self.addCleanup(p.stop)

    async def asyncTearDown(self):
        for state in list(login.login_states.values()):
            await login._cancel_state(state)
        login.login_states.clear()
        qr_login.telethon_login_states.clear()

    async def run_qr(self):
        await qr_login.qr_login_command(None, self.message)
        state = login.login_states[123]
        await state["task"]
        return state

    async def test_authorization_creates_real_pyrogram_storage_session(self):
        await self.run_qr()
        self.photo.delete.assert_awaited_once()
        self.assertNotIn(123, login.login_states)
        self.client.disconnect.assert_awaited()
        session_string = qr_login.save_qr_session.await_args.args[1]
        # Round trip through the installed Pyrogram storage implementation.
        probe = Client("qr_test", api_id=12345, api_hash="test_hash",
                       in_memory=True, session_string=session_string)
        await probe.storage.open()
        try:
            self.assertEqual(await probe.storage.dc_id(), 2)
            self.assertEqual(await probe.storage.api_id(), 12345)
            self.assertEqual(await probe.storage.user_id(), self.account.id)
            self.assertEqual(await probe.storage.auth_key(), bytes(range(256)))
            self.assertFalse(await probe.storage.is_bot())
        finally:
            await probe.storage.close()
        qr_login._show_login_success.assert_awaited_once()

    async def test_refresh_after_expiry_and_complete(self):
        self.qr.wait.side_effect = [asyncio.TimeoutError(), self.account]
        await self.run_qr()
        self.qr.recreate.assert_awaited_once()
        self.photo.edit_media.assert_awaited_once()
        qr_login._show_login_success.assert_awaited_once()

    async def test_password_challenge_wrong_then_correct(self):
        self.qr.wait.side_effect = errors.SessionPasswordNeededError(request=None)
        await self.run_qr()
        state = login.login_states[123]
        self.assertEqual(state["step"], "QR_PASSWORD")
        self.photo.delete.assert_awaited_once()
        self.client.sign_in.side_effect = [
            errors.PasswordHashInvalidError(request=None), self.account
        ]
        self.message.text = "synthetic password"
        await qr_login.handle_qr_password(123, state, self.message)
        self.assertEqual(state["step"], "QR_PASSWORD")
        qr_login.save_qr_session.assert_not_awaited()
        await qr_login.handle_qr_password(123, state, self.message)
        self.assertEqual(self.message.delete.await_count, 2)
        self.assertNotIn(123, login.login_states)
        qr_login._show_login_success.assert_awaited_once()

    async def test_save_failure_never_reports_success(self):
        qr_login.save_qr_session.return_value = False
        await self.run_qr()
        qr_login._show_login_success.assert_not_awaited()
        self.assertIn("Could not save", self.message.reply.await_args.args[0])
        self.assertNotIn(123, login.login_states)

    async def test_password_prompt_failure_releases_client(self):
        self.qr.wait.side_effect = errors.SessionPasswordNeededError(request=None)
        self.message.reply.side_effect = [RuntimeError("send failed"), None]
        state = await self.run_qr()
        self.assertNotIn(123, login.login_states)
        self.client.disconnect.assert_awaited()
        self.assertTrue(state["task"].done())

    async def test_cancel_pending_qr_closes_client_and_deletes_photo(self):
        async def wait_for_scan():
            await asyncio.Event().wait()
        self.qr.wait.side_effect = wait_for_scan
        await qr_login.qr_login_command(None, self.message)
        state = login.login_states[123]
        for _ in range(20):
            if self.message.reply_photo.await_count:
                break
            await asyncio.sleep(0)
        await login.cancel_login(None, self.message)
        self.assertTrue(state["task"].done())
        self.assertNotIn(123, login.login_states)
        self.photo.delete.assert_awaited_once()
        self.client.disconnect.assert_awaited()
        qr_login.save_qr_session.assert_not_awaited()

    async def test_qr_timeout_cleans_up(self):
        async def wait_for_scan():
            await asyncio.Event().wait()
        self.qr.wait.side_effect = wait_for_scan
        with patch.object(qr_login, "QR_TIMEOUT", 0.01):
            await self.run_qr()
        self.assertNotIn(123, login.login_states)
        self.assertIn("expired", self.message.reply.await_args.args[0])
        self.photo.delete.assert_awaited_once()

    async def test_otp_expiry_independent_of_download_cleanup(self):
        old_client = SimpleNamespace(disconnect=AsyncMock())
        bot_client = SimpleNamespace(send_message=AsyncMock())
        state = {"step": "CODE", "client": old_client}
        login.login_states[123] = state
        with patch.object(login.asyncio, "sleep", new=AsyncMock()):
            await login._expire_phone_code(123, state, bot_client)
        self.assertNotIn(123, login.login_states)
        old_client.disconnect.assert_awaited_once()
        self.assertIn("/qrlogin", bot_client.send_message.await_args.args[1])

    async def test_existing_session_and_bot_setup_are_not_replaced(self):
        self.user["phone_session_string"] = "existing"
        await qr_login.qr_login_command(None, self.message)
        qr_login.TelegramClient.assert_not_called()
        self.user["phone_session_string"] = None
        login.login_states[123] = {"step": "AWAITING_BOT_TOKEN"}
        await qr_login.qr_login_command(None, self.message)
        qr_login.TelegramClient.assert_not_called()
        self.assertEqual(login.login_states[123]["step"], "AWAITING_BOT_TOKEN")

    async def test_phone_login_is_cancelled_before_qr(self):
        old_client = SimpleNamespace(disconnect=AsyncMock())
        old_state = {"step": "CODE", "client": old_client}
        login.login_states[123] = old_state
        await self.run_qr()
        old_client.disconnect.assert_awaited_once()

    async def test_phone_login_still_accepts_a_valid_code(self):
        phone_client = SimpleNamespace(
            connect=AsyncMock(), send_code=AsyncMock(
                return_value=SimpleNamespace(phone_code_hash="synthetic")
            ), sign_in=AsyncMock(), export_session_string=AsyncMock(return_value="saved"),
            disconnect=AsyncMock(),
        )
        bot = SimpleNamespace(send_message=AsyncMock())
        with patch.object(login, "Client", return_value=phone_client), \
             patch.object(login, "save_phone_number", AsyncMock()), \
             patch.object(login, "save_session_string", AsyncMock()) as save, \
             patch.object(login, "_show_login_success", AsyncMock()) as success:
            login.login_states[123] = {"step": "PHONE"}
            self.message.text = "+123456789"
            await login.handle_login_steps(bot, self.message)
            self.assertEqual(login.login_states[123]["step"], "CODE")
            self.message.text = "1 2 3 4 5"
            await login.handle_login_steps(bot, self.message)
            phone_client.sign_in.assert_awaited_once_with("+123456789", "synthetic", "12345")
            save.assert_awaited_once_with(123, "saved")
            success.assert_awaited_once()
            self.assertNotIn(123, login.login_states)

    async def test_invalid_otp_still_allows_retry(self):
        phone_client = SimpleNamespace(sign_in=AsyncMock(side_effect=PhoneCodeInvalid()))
        state = {"step": "CODE", "client": phone_client, "phone": "+123456789",
                 "phone_code_hash": "synthetic"}
        login.login_states[123] = state
        self.message.text = "1 2 3 4 5"
        await login.handle_login_steps(None, self.message)
        self.assertEqual(state["step"], "CODE")
        self.assertIn("Invalid code", self.message.reply.await_args.args[0])

    async def test_unregistered_and_separate_telethon_login(self):
        qr_login.get_user.return_value = None
        await qr_login.qr_login_command(None, self.message)
        self.assertIn("/start", self.message.reply.await_args.args[0])
        qr_login.get_user.return_value = self.user
        qr_login.telethon_login_states[123] = {"step": "CODE"}
        await qr_login.qr_login_command(None, self.message)
        self.assertIn("/cancel_tlogin", self.message.reply.await_args.args[0])
        qr_login.TelegramClient.assert_not_called()


class TelethonQrProtocolTests(unittest.IsolatedAsyncioTestCase):
    async def test_qr_wait_handles_update_and_data_center_migration(self):
        class ProtocolClient:
            api_id = 12345
            api_hash = "test_hash"

            def __init__(self):
                self.handler = None
                self._switch_dc = AsyncMock()
                self._on_login = AsyncMock()
                self.requests = []

            def add_event_handler(self, callback, event):
                self.handler = callback

            def remove_event_handler(self, callback):
                self.handler = None

            async def __call__(self, request):
                self.requests.append(request)
                if isinstance(request, functions.auth.ExportLoginTokenRequest):
                    return types.auth.LoginTokenMigrateTo(dc_id=4, token=b"token")
                if isinstance(request, functions.auth.ImportLoginTokenRequest):
                    return types.auth.LoginTokenSuccess(
                        authorization=types.auth.Authorization(user=types.User(id=42))
                    )
                raise AssertionError("Unexpected request")

        client = ProtocolClient()
        qr = QRLogin(client, [])
        waiting = asyncio.create_task(qr.wait(timeout=1))
        await asyncio.sleep(0)
        self.assertIsNotNone(client.handler)
        await client.handler(types.UpdateLoginToken())
        user = await waiting
        self.assertEqual(user.id, 42)
        client._switch_dc.assert_awaited_once_with(4)
        client._on_login.assert_awaited_once()
        self.assertIsNone(client.handler)
        self.assertEqual(client.requests[1].token, b"token")


class DatabaseTests(unittest.IsolatedAsyncioTestCase):
    async def test_qr_save_cannot_overwrite_a_connected_account(self):
        conn = SimpleNamespace(execute=AsyncMock(return_value="UPDATE 1"))
        context = MagicMock()
        context.__aenter__ = AsyncMock(return_value=conn)
        context.__aexit__ = AsyncMock(return_value=None)
        pool = SimpleNamespace(acquire=MagicMock(return_value=context))
        with patch.object(database, "pool", pool):
            self.assertTrue(await database.save_qr_session(123, "synthetic"))
            self.assertIn("phone_session_string IS NULL", conn.execute.await_args.args[0])
            conn.execute.return_value = "UPDATE 0"
            self.assertFalse(await database.save_qr_session(123, "synthetic"))
            conn.execute.side_effect = RuntimeError("database unavailable")
            self.assertFalse(await database.save_qr_session(123, "synthetic"))


if __name__ == "__main__":
    unittest.main()
