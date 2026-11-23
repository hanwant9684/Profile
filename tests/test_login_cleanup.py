import asyncio
import importlib
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

os.environ.setdefault("API_ID", "12345")
os.environ.setdefault("API_HASH", "test_hash")
os.environ.setdefault("BOT_TOKEN", "12345:test_token")

from bot import login, tlogin


class LoginCleanupTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        login.login_states.clear()
        login.telethon_login_states.clear()
        self.bot = SimpleNamespace(send_message=AsyncMock())

    async def asyncTearDown(self):
        login.login_states.clear()
        login.telethon_login_states.clear()

    async def test_idle_phone_and_telethon_are_closed_but_managed_and_fresh_stay(self):
        phone = SimpleNamespace(disconnect=AsyncMock())
        telethon = SimpleNamespace(disconnect=AsyncMock())
        recent = SimpleNamespace(disconnect=AsyncMock())
        login.login_states.update({
            1: {"step": "PASSWORD", "timestamp": 100, "client": phone},
            2: {"step": "CODE", "timestamp": 100},
            3: {"step": "QR", "timestamp": 100},
            4: {"step": "PHONE", "timestamp": 699, "client": recent},
        })
        login.telethon_login_states[5] = {"step": "CODE", "timestamp": 100, "client": telethon}
        await login._cleanup_expired_logins(self.bot, now=700)
        phone.disconnect.assert_awaited_once()
        telethon.disconnect.assert_awaited_once()
        recent.disconnect.assert_not_awaited()
        self.assertEqual(set(login.login_states), {2, 3, 4})
        self.assertEqual(login.telethon_login_states, {})
        notices = {c.args[0]: c.args[1] for c in self.bot.send_message.await_args_list}
        self.assertIn("/qrlogin", notices[1])
        self.assertIn("/tlogin", notices[5])

    async def test_new_attempt_is_not_removed_or_sent_stale_notice(self):
        replacement = {"step": "PHONE", "timestamp": 700}
        async def disconnect():
            login.telethon_login_states[7] = replacement
        old = SimpleNamespace(disconnect=AsyncMock(side_effect=disconnect))
        login.telethon_login_states[7] = {"step": "CODE", "timestamp": 100, "client": old}
        await login._cleanup_expired_logins(self.bot, now=700)
        self.assertIs(login.telethon_login_states[7], replacement)
        self.bot.send_message.assert_not_awaited()

    async def test_reaper_handles_absent_client_and_notification_failure(self):
        login.login_states[1] = {"step": "PHONE", "timestamp": 100}
        login.telethon_login_states[2] = {"step": "PHONE", "timestamp": 100}
        self.bot.send_message.side_effect = RuntimeError("bot offline")
        await login._cleanup_expired_logins(self.bot, now=700)
        self.assertEqual(login.login_states, {})
        self.assertEqual(login.telethon_login_states, {})

    async def test_telethon_connection_failure_releases_temporary_client(self):
        client = SimpleNamespace(connect=AsyncMock(), send_code_request=AsyncMock(side_effect=RuntimeError("unavailable")),
                                 disconnect=AsyncMock())
        message = SimpleNamespace(from_user=SimpleNamespace(id=123), text="+123456789",
                                  delete=AsyncMock(), reply=AsyncMock())
        login.telethon_login_states[123] = {"step": "PHONE", "timestamp": 100}
        with patch("telethon.TelegramClient", return_value=client):
            await tlogin.handle_tlogin_steps(self.bot, message)
        client.disconnect.assert_awaited_once()
        self.assertNotIn(123, login.telethon_login_states)

    async def test_duplicate_phone_messages_do_not_open_extra_clients(self):
        entered = asyncio.Event()
        proceed = asyncio.Event()
        async def connect():
            entered.set()
            await proceed.wait()
        client = SimpleNamespace(connect=AsyncMock(side_effect=connect),
                                 send_code_request=AsyncMock(return_value=SimpleNamespace(phone_code_hash="hash")),
                                 disconnect=AsyncMock())
        message = SimpleNamespace(from_user=SimpleNamespace(id=123), text="+123456789",
                                  delete=AsyncMock(), reply=AsyncMock())
        state = {"step": "PHONE", "timestamp": 100}
        login.telethon_login_states[123] = state
        with patch("telethon.TelegramClient", return_value=client) as factory:
            task = asyncio.create_task(tlogin.handle_tlogin_steps(self.bot, message))
            await asyncio.wait_for(entered.wait(), 1)
            await tlogin.handle_tlogin_steps(self.bot, message)
            proceed.set()
            await task
        factory.assert_called_once()
        self.assertEqual(state["step"], "CODE")
        await tlogin.cancel_tlogin(self.bot, message)
        client.disconnect.assert_awaited_once()

    async def test_expiration_during_code_request_does_not_revive_login(self):
        entered = asyncio.Event()
        proceed = asyncio.Event()
        async def send_code(_phone):
            entered.set()
            await proceed.wait()
            return SimpleNamespace(phone_code_hash="synthetic")
        client = SimpleNamespace(connect=AsyncMock(), send_code_request=AsyncMock(side_effect=send_code),
                                 disconnect=AsyncMock())
        message = SimpleNamespace(from_user=SimpleNamespace(id=123), text="+123456789",
                                  delete=AsyncMock(), reply=AsyncMock())
        state = {"step": "PHONE", "timestamp": 100}
        login.telethon_login_states[123] = state
        with patch("telethon.TelegramClient", return_value=client):
            task = asyncio.create_task(tlogin.handle_tlogin_steps(self.bot, message))
            await asyncio.wait_for(entered.wait(), 1)
            state["timestamp"] = 100
            await login._cleanup_expired_logins(self.bot, now=700)
            proceed.set()
            await task
        self.assertNotIn(123, login.telethon_login_states)
        self.assertGreaterEqual(client.disconnect.await_count, 1)
        message.reply.assert_not_awaited()

    async def test_duplicate_pyrogram_phone_messages_do_not_open_extra_clients(self):
        entered = asyncio.Event()
        proceed = asyncio.Event()
        async def connect():
            entered.set()
            await proceed.wait()
        client = SimpleNamespace(connect=AsyncMock(side_effect=connect),
                                 send_code=AsyncMock(return_value=SimpleNamespace(phone_code_hash="hash")),
                                 disconnect=AsyncMock())
        message = SimpleNamespace(from_user=SimpleNamespace(id=123), text="+123456789", reply=AsyncMock())
        state = {"step": "PHONE", "timestamp": 100}
        login.login_states[123] = state
        with patch.object(login, "Client", return_value=client) as factory, \
             patch.object(login, "save_phone_number", AsyncMock()):
            task = asyncio.create_task(login.handle_login_steps(self.bot, message))
            await asyncio.wait_for(entered.wait(), 1)
            await login.handle_login_steps(self.bot, message)
            proceed.set()
            await task
        factory.assert_called_once()
        self.assertEqual(state["step"], "CODE")
        await login.cancel_login(self.bot, message)
        client.disconnect.assert_awaited_once()

    async def test_cancel_while_connecting_closes_late_pyrogram_connection(self):
        entered = asyncio.Event()
        proceed = asyncio.Event()
        async def connect():
            entered.set()
            await proceed.wait()
        client = SimpleNamespace(connect=AsyncMock(side_effect=connect),
                                 send_code=AsyncMock(), disconnect=AsyncMock())
        message = SimpleNamespace(from_user=SimpleNamespace(id=123), text="+123456789",
                                  reply=AsyncMock())
        login.login_states[123] = {"step": "PHONE", "timestamp": 100}
        with patch.object(login, "Client", return_value=client):
            task = asyncio.create_task(login.handle_login_steps(self.bot, message))
            await asyncio.wait_for(entered.wait(), 1)
            await login.cancel_login(self.bot, message)
            proceed.set()
            await task
        self.assertEqual(client.disconnect.await_count, 2)
        client.send_code.assert_not_awaited()
        self.assertNotIn(123, login.login_states)

    async def test_telethon_login_success_and_cancel_still_work(self):
        client = SimpleNamespace(sign_in=AsyncMock(), disconnect=AsyncMock(),
                                 session=SimpleNamespace(save=MagicMock(return_value="synthetic")))
        message = SimpleNamespace(from_user=SimpleNamespace(id=123), text="1 2 3 4 5",
                                  delete=AsyncMock(), reply=AsyncMock())
        login.telethon_login_states[123] = {"step": "CODE", "timestamp": 100, "client": client,
                                           "phone": "+123456789", "phone_code_hash": "hash"}
        with patch.object(tlogin, "save_telethon_session", AsyncMock()) as save, \
             patch.object(tlogin, "get_download_engine", AsyncMock(return_value="telethon")):
            await tlogin.handle_tlogin_steps(self.bot, message)
        save.assert_awaited_once_with(123, "synthetic")
        self.assertNotIn(123, login.telethon_login_states)
        self.assertIn("connected", message.reply.await_args.args[0])
        login.telethon_login_states[123] = {"step": "PHONE", "timestamp": 100}
        await tlogin.cancel_tlogin(self.bot, message)
        self.assertNotIn(123, login.telethon_login_states)


class StartupTests(unittest.IsolatedAsyncioTestCase):
    async def test_cleanup_starts_without_a_download(self):
        import main
        import bot.cloud_backup
        import bot.config
        import bot.database
        import bot.webhook_server

        started = asyncio.Event()

        async def cleanup(_client):
            started.set()

        async def idle():
            await asyncio.wait_for(started.wait(), timeout=1)

        idle_module = importlib.import_module("pyrogram.methods.utilities.idle")
        previous_directory = os.getcwd()
        with tempfile.TemporaryDirectory() as directory:
            try:
                os.chdir(directory)
                with patch.object(bot.config.app, "start", AsyncMock()), \
                     patch.object(bot.config.app, "stop", AsyncMock()), \
                     patch.object(bot.config.app, "get_me", AsyncMock(return_value=SimpleNamespace(username="test_bot"))), \
                     patch.object(bot.database, "init_db", AsyncMock()), \
                     patch.object(bot.database, "periodic_premium_sweep", AsyncMock()), \
                     patch.object(bot.cloud_backup, "periodic_cloud_backup", AsyncMock()), \
                     patch.object(login, "cleanup_login_loop", side_effect=cleanup), \
                     patch.object(bot.webhook_server, "start_webhook_thread", return_value=SimpleNamespace(name="test")), \
                     patch.object(idle_module, "idle", side_effect=idle):
                    await main.main()
            finally:
                os.chdir(previous_directory)
        self.assertTrue(started.is_set())


if __name__ == "__main__":
    unittest.main()
