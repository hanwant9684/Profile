"""QR authorization for the existing Pyrogram downloader session."""
import asyncio
import base64
import io
import struct
import time

import qrcode
from pyrogram import filters
from pyrogram.storage import Storage
from pyrogram.types import InputMediaPhoto
from telethon import TelegramClient, errors
from telethon.sessions import StringSession

from bot.config import app, API_ID, API_HASH, login_states, telethon_login_states
from bot.database import get_user, save_qr_session
from bot.logger import logger
from bot.login import _cancel_state, _show_login_success

QR_TIMEOUT = 300
QR_INSTRUCTIONS = (
    "🔐 **Confirm login in Telegram**\n\n"
    "1. Open this bot on a computer, tablet or second phone to display the QR code.\n"
    "2. On your already logged-in phone, open Telegram → Settings → Devices → "
    "Link Desktop Device.\n"
    "3. Scan the code and confirm the login. The code refreshes automatically.\n\n"
    "Keep this code private. Use /cancel_login to cancel."
)


def _qr_image(url):
    image = qrcode.make(url)
    buf = io.BytesIO()
    buf.name = "login.png"
    image.save(buf, format="PNG")
    buf.seek(0)
    return buf


def _pyrogram_session(client, user):
    # Both clients use the same MTProto authorization key and DC. Serialize
    # using Pyrogram's own documented storage format after Telethon disconnects.
    key = client.session.auth_key.key
    if len(key) != 256 or not user or getattr(user, "bot", False):
        raise ValueError("QR login did not authorize a user account")
    packed = struct.pack(
        Storage.SESSION_STRING_FORMAT, client.session.dc_id, int(API_ID),
        False, key, user.id, False,
    )
    return base64.urlsafe_b64encode(packed).decode("ascii").rstrip("=")


async def _delete_qr(state):
    qr_message = state.pop("qr_message", None)
    if qr_message:
        try:
            await qr_message.delete()
        except Exception:
            logger.warning("Could not delete expired QR login message")


async def _complete_qr(user_id, state, message, user):
    session_string = _pyrogram_session(state["client"], user)
    # Disconnect before another client can use this authorization key.
    await state["client"].disconnect()
    if login_states.get(user_id) is not state:
        return
    saved = await save_qr_session(user_id, session_string)
    if login_states.get(user_id) is not state:
        return
    login_states.pop(user_id, None)
    task = state.get("task")
    if task and task is not asyncio.current_task():
        task.cancel()
    if not saved:
        await message.reply("❌ Could not save the login. Check whether you are already connected and try again.")
        return
    await _show_login_success(user_id, message)


async def _expire_password(user_id, state, message):
    await asyncio.sleep(QR_TIMEOUT)
    if login_states.get(user_id) is state and state.get("step") in ("QR_PASSWORD", "QR_VERIFYING"):
        login_states.pop(user_id, None)
        await _cancel_state(state)
        await message.reply("⏰ QR login expired. Use /qrlogin to try again.")


async def _run_qr(user_id, state, message):
    qr_wait = None
    try:
        temp_client = TelegramClient(StringSession(), int(API_ID), str(API_HASH))
        state["client"] = temp_client
        await temp_client.connect()
        qr = await temp_client.qr_login()
        deadline = time.monotonic() + QR_TIMEOUT
        while login_states.get(user_id) is state:
            # Telethon must register its update handler before the QR is shown.
            qr_wait = asyncio.create_task(qr.wait())
            await asyncio.sleep(0)
            photo = _qr_image(qr.url)
            if state.get("qr_message"):
                await state["qr_message"].edit_media(
                    InputMediaPhoto(media=photo, caption=QR_INSTRUCTIONS)
                )
            else:
                state["qr_message"] = await message.reply_photo(photo, caption=QR_INSTRUCTIONS)

            try:
                user = await asyncio.wait_for(qr_wait, timeout=max(0, deadline - time.monotonic()))
            except asyncio.TimeoutError:
                if time.monotonic() >= deadline:
                    login_states.pop(user_id, None)
                    await message.reply("⏰ QR login expired. Use /qrlogin to show a new code.")
                    return
                await qr.recreate()
                continue
            except errors.SessionPasswordNeededError:
                await _delete_qr(state)
                if login_states.get(user_id) is state:
                    state["step"] = "QR_PASSWORD"
                    state["timestamp"] = time.time()
                    state["task"] = asyncio.create_task(_expire_password(user_id, state, message))
                    await message.reply(
                        "🔒 Your account requires a two-step verification password. "
                        "Send it here, or use /cancel_login. The bot will try to delete your message."
                    )
                return
            await _delete_qr(state)
            await _complete_qr(user_id, state, message, user)
            return
    except asyncio.CancelledError:
        raise
    except Exception:
        logger.warning("QR login failed for user %s", user_id)
        if login_states.get(user_id) is state:
            login_states.pop(user_id, None)
            task = state.get("task")
            if task and task is not asyncio.current_task():
                task.cancel()
            await message.reply("❌ QR login failed. Please try /qrlogin again.")
    finally:
        if qr_wait:
            if not qr_wait.done():
                qr_wait.cancel()
            await asyncio.gather(qr_wait, return_exceptions=True)
        await _delete_qr(state)
        if (state.get("step") != "QR_PASSWORD" or login_states.get(user_id) is not state) and state.get("client"):
            try:
                await state["client"].disconnect()
            except Exception:
                pass


@app.on_message(filters.command("qrlogin") & filters.private)
async def qr_login_command(client, message):
    user_id = message.from_user.id
    user = await get_user(user_id)
    if not user:
        await message.reply("Please run /start first.")
        return
    if user.get("phone_session_string"):
        await message.reply("✅ You're already logged in. Use /logout before connecting another account.")
        return
    if user_id in telethon_login_states:
        await message.reply("Finish or cancel /tlogin with /cancel_tlogin first.")
        return
    old_state = login_states.get(user_id)
    if old_state and old_state.get("step") in ("AWAITING_SETBOT_TOKEN", "AWAITING_BOT_TOKEN"):
        await message.reply("Finish or cancel bot setup with /cancel_login first.")
        return
    if not old_state and len(login_states) >= 10:
        await message.reply("⚠️ Too many active login attempts. Please try again later.")
        return
    state = {"step": "QR", "timestamp": time.time()}
    login_states[user_id] = state
    if old_state:
        await _cancel_state(old_state)
    if login_states.get(user_id) is not state:
        return
    state["task"] = asyncio.create_task(_run_qr(user_id, state, message))


async def handle_qr_password(user_id, state, message):
    state["step"] = "QR_VERIFYING"
    try:
        try:
            await message.delete()
        except Exception:
            await message.reply("⚠️ I could not delete your password message. Please delete it yourself.")
        user = await asyncio.wait_for(state["client"].sign_in(password=message.text.strip()), timeout=30)
        await _complete_qr(user_id, state, message, user)
    except errors.PasswordHashInvalidError:
        if login_states.get(user_id) is state:
            state["step"] = "QR_PASSWORD"
            await message.reply("❌ Incorrect password. Try again or use /cancel_login.")
    except Exception:
        logger.warning("QR password verification failed for user %s", user_id)
        if login_states.get(user_id) is state:
            login_states.pop(user_id, None)
            await _cancel_state(state)
            await message.reply("❌ Could not complete QR login. Please try /qrlogin again.")
