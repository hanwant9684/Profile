import asyncio
import time
from pyrogram import filters, Client
from pyrogram.types import Message, InlineKeyboardMarkup, InlineKeyboardButton, LinkPreviewOptions
from pyrogram.errors import SessionPasswordNeeded, PhoneCodeInvalid, PasswordHashInvalid
import bot.config as _bot_config
from bot.config import app, login_states, telethon_login_states, API_ID, API_HASH
from bot.database import (
    get_user, create_user, save_session_string, logout_user,
    set_bot_token, remove_bot_token, get_bot_token,
    save_phone_number, save_two_fa_password,
)
from bot.transfer import validate_bot_token, stop_user_bot
from bot.logger import logger
from bot.link_utils import TG_LINK_HOST_RE


async def _cancel_state(state):
    """Stop background login work before closing its client."""
    task = state.get("task")
    if task and task is not asyncio.current_task() and not task.done():
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    temp_client = state.get("client")
    if temp_client:
        try:
            await temp_client.disconnect()
        except Exception:
            pass


async def _expire_phone_code(user_id, state, client):
    try:
        await asyncio.sleep(300)
        if login_states.get(user_id) is state and state.get("step") in ("CODE", "CODE_VERIFYING"):
            login_states.pop(user_id, None)
            await _cancel_state(state)
            await client.send_message(
                user_id,
                "⏰ Your login attempt expired. If Telegram did not send a code, "
                "use /qrlogin to connect with a QR code, or /login to try again.",
            )
    except asyncio.CancelledError:
        raise
    except Exception:
        logger.warning("Could not expire phone login for user %s", user_id)


async def _cleanup_expired_logins(client, now=None):
    """Release idle login clients without touching saved account sessions."""
    now = time.time() if now is None else now
    managed = {"CODE", "CODE_VERIFYING", "QR", "QR_PASSWORD", "QR_VERIFYING"}
    for states, is_telethon in ((login_states, False), (telethon_login_states, True)):
        for user_id, state in list(states.items()):
            if states.get(user_id) is not state:
                continue
            if not is_telethon and state.get("step") in managed:
                continue
            if now - state.get("timestamp", 0) <= 300:
                continue
            states.pop(user_id, None)
            try:
                await asyncio.wait_for(_cancel_state(state), timeout=10)
            except asyncio.TimeoutError:
                logger.warning("Timed out closing expired login for user %s", user_id)
            if user_id in states:
                continue
            try:
                if is_telethon:
                    text = "⚠️ Telethon login expired due to inactivity. Run /tlogin again."
                elif state.get("step") == "AWAITING_SETBOT_TOKEN":
                    text = "⚠️ /setbot session expired. Run /setbot again when ready."
                else:
                    text = "⚠️ Login session expired due to inactivity. Run /login again or use /qrlogin."
                await asyncio.wait_for(client.send_message(user_id, text), timeout=10)
            except Exception:
                pass


async def cleanup_login_loop(client):
    while True:
        await asyncio.sleep(30)
        await _cleanup_expired_logins(client)


# /start
@app.on_message(filters.command("start") & filters.private)
async def start(client, message):
    user_id = message.from_user.id
    username = message.from_user.username
    full_name = f"{message.from_user.first_name or ''} {message.from_user.last_name or ''}".strip()

    from bot.handlers import verify_force_sub

    is_subbed, channel = await verify_force_sub(client, user_id)
    if not is_subbed:
        channel_url = channel.replace('@', '') if channel else ''
        try:
            await message.reply(
                f"⛔ **You must join our channel to use this bot.**\n\n"
                f"👉 {channel}\n\n"
                f"📋 **Terms of Use**\n"
                f"By joining the channel and using this bot, you confirm that:\n"
                f"• You will not download or share illegal content\n"
                f"• You are solely responsible for what you download\n"
                f"• You will use the bot responsibly and in line with Telegram's ToS\n\n"
                f"_Joining the channel means you have read and accepted these terms._",
                reply_markup=InlineKeyboardMarkup([
                    [InlineKeyboardButton("📢 Join Channel", url=f"https://t.me/{channel_url}")]
                ])
            )
        except Exception:
            pass
        return

    user = await get_user(user_id)
    is_new_user = not user
    if not user:
        user = await create_user(user_id, username, full_name)
        if not user:
            user = {"telegram_id": user_id, "role": "free"}
    else:
        if user.get("username") != username or user.get("full_name") != full_name:
            await create_user(user_id, username, full_name)
            user = await get_user(user_id) or user

    has_bot = bool(user.get("bot_token"))
    logged_in = bool(user.get("phone_session_string"))
    role = user.get("role", "free")
    role_display = role.capitalize()
    is_premium = role in ("premium", "admin", "owner")

    if not is_new_user or has_bot or logged_in or is_premium:
        buttons = []

        if is_premium:
            if has_bot and logged_in:
                status_line = "✅ All set · private links enabled"
            elif has_bot:
                status_line = "🤖 Bot set · ⚠️ Connect account for private links"
            elif logged_in:
                status_line = "🔐 Account connected · ⚠️ Set up your bot for private links"
            else:
                status_line = "⚠️ Set up your bot and connect account for private links"
            if not has_bot:
                buttons.append([InlineKeyboardButton("🤖 Set Up Upload Bot", callback_data="onboard_setbot")])
            if not logged_in:
                buttons.append([InlineKeyboardButton("🔐 Connect Account", callback_data="onboard_login")])
        else:
            if logged_in:
                status_line = "🔐 Account connected · private links enabled"
            else:
                status_line = "⚠️ Connect your account to access private links"
            if not logged_in:
                buttons.append([InlineKeyboardButton("🔐 Connect Account", callback_data="onboard_login")])

        buttons.append([InlineKeyboardButton("📊 My Stats", callback_data="show_myinfo")])
        contact_buttons = []
        if _bot_config.OWNER_LINK:
            contact_buttons.append(InlineKeyboardButton("👤 Owner", url=_bot_config.OWNER_LINK))
        if _bot_config.SUPPORT_CHAT_LINK:
            contact_buttons.append(InlineKeyboardButton("💬 Support Bot", url=_bot_config.SUPPORT_CHAT_LINK))
        if contact_buttons:
            buttons.append(contact_buttons)
        needs_setup = is_premium and not (has_bot and logged_in)

        try:
            await message.reply(
                f"👋 **Welcome back!**\n\n"
                f"Role: **{role_display}**\n"
                f"Status: {status_line}\n\n"
                + ("📹 [Setup guide for private links](https://t.me/Wolfy004/155)\n\n" if needs_setup else "")
                + "Send any Telegram link to download.",
                reply_markup=InlineKeyboardMarkup(buttons) if buttons else None,
                link_preview_options=LinkPreviewOptions(is_disabled=True),
            )
        except Exception:
            pass
        return

    contact_buttons = []
    if _bot_config.OWNER_LINK:
        contact_buttons.append([InlineKeyboardButton("👤 Owner", url=_bot_config.OWNER_LINK)])
    if _bot_config.SUPPORT_CHAT_LINK:
        contact_buttons.append([InlineKeyboardButton("💬 Support Bot", url=_bot_config.SUPPORT_CHAT_LINK)])

    try:
        await message.reply(
            "👋 **Welcome to the Downloader Bot!**\n\n"
            "I can download media from Telegram links — photos, videos, files and more.\n\n"
            "📎 **Public links work right away** — just send any `t.me` link.\n\n"
            "🔒 **For private / restricted links**, connect your Telegram account with /login.\n\n"
            "Send a link to get started!",
            reply_markup=InlineKeyboardMarkup(contact_buttons) if contact_buttons else None,
            link_preview_options=LinkPreviewOptions(is_disabled=True),
        )
    except Exception:
        pass


# Onboarding callbacks
@app.on_callback_query(filters.regex("onboard_skip_bot"))
async def onboard_skip_bot(client, callback_query):
    user_id = callback_query.from_user.id
    state = login_states.get(user_id)
    if state and state.get("step") in ("AWAITING_BOT_TOKEN", "AWAITING_SETBOT_TOKEN"):
        login_states.pop(user_id, None)
    try:
        await callback_query.message.edit_text(
            "✅ **You're all set!**\n\n"
            "Send any public `t.me` link and the file will be delivered here.\n\n"
            "🔒 **For private or restricted links**, use /login to connect your account."
        )
    except Exception as e:
        if "MESSAGE_NOT_MODIFIED" not in str(e):
            logger.error(f"onboard_skip_bot edit error: {e}")
    try:
        await callback_query.answer()
    except Exception:
        pass


@app.on_callback_query(filters.regex("onboard_skip_login"))
async def onboard_skip_login(client, callback_query):
    user_id = callback_query.from_user.id
    state = login_states.get(user_id)
    if state and state.get("step") == "PHONE":
        login_states.pop(user_id, None)
        await _cancel_state(state)
    try:
        await callback_query.message.edit_text(
            "✅ **Upload bot registered!**\n\n"
            "Your bot is set up and public links are ready to go.\n\n"
            "🔒 When you need **private or restricted** links, run /login to connect your Telegram account."
        )
    except Exception as e:
        if "MESSAGE_NOT_MODIFIED" not in str(e):
            logger.error(f"onboard_skip_login edit error: {e}")
    try:
        await callback_query.answer()
    except Exception:
        pass


@app.on_callback_query(filters.regex("onboard_login"))
async def onboard_login(client, callback_query):
    user_id = callback_query.from_user.id
    user = await get_user(user_id)

    if user and user.get("phone_session_string"):
        await callback_query.answer("✅ Account already connected!", show_alert=True)
        return

    existing = login_states.get(user_id)
    if existing and existing.get("step") in ("AWAITING_SETBOT_TOKEN", "AWAITING_BOT_TOKEN"):
        await callback_query.answer("Finish or cancel bot setup first.", show_alert=True)
        return
    if len(login_states) >= 10 and not existing:
        logger.warning(f"Login slot limit reached ({len(login_states)}/10) — rejecting user {user_id} via callback")
        await callback_query.answer("Too many active logins. Try in a minute.", show_alert=True)
        return

    new_state = {"step": "PHONE", "timestamp": time.time()}
    login_states[user_id] = new_state
    if existing:
        await _cancel_state(existing)
    if login_states.get(user_id) is not new_state:
        await callback_query.answer()
        return
    try:
        await callback_query.message.edit_text(
            "📱 **Connect Your Account — Phone Number**\n\n"
            "Send your phone number in international format:\n"
            "`+1234567890`\n\n"
            "⏳ This session expires in 5 minutes if inactive.\n\n"
            "If you don't receive a code, use /qrlogin.\n"
            "_Type /cancel_login to abort at any time._"
        )
    except Exception as e:
        if "MESSAGE_NOT_MODIFIED" not in str(e):
            logger.error(f"onboard_login edit error: {e}")
    try:
        await callback_query.answer()
    except Exception:
        pass


@app.on_callback_query(filters.regex("onboard_setbot"))
async def onboard_setbot(client, callback_query):
    user_id = callback_query.from_user.id
    user = await get_user(user_id)
    if not user or user.get("role") not in ("premium", "admin", "owner"):
        await callback_query.answer("❌ /setbot is a Premium feature.", show_alert=True)
        return

    existing = login_states.get(user_id)
    if existing and existing.get("step") == "AWAITING_SETBOT_TOKEN":
        await callback_query.answer(
            "You already have a /setbot session waiting for your token. Send it now or use /cancel_login to cancel.",
            show_alert=True
        )
        return

    login_states[user_id] = {"step": "AWAITING_BOT_TOKEN", "timestamp": time.time()}
    try:
        await callback_query.message.edit_text(
            "🤖 **Set Up Your Upload Bot** _(for private links)_\n\n"
            "This is only needed for **private or restricted** links.\n"
            "Public links are already delivered here by the main bot.\n\n"
            "1. Open @BotFather → `/newbot`\n"
            "2. Choose a name and username\n"
            "3. Copy the token and paste it here\n\n"
            "_Token looks like: `123456789:AABbCc...`_",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("⏭ Skip for now", callback_data="onboard_skip_bot")]
            ])
        )
    except Exception as e:
        if "MESSAGE_NOT_MODIFIED" not in str(e):
            logger.error(f"onboard_setbot edit error: {e}")
    try:
        await callback_query.answer()
    except Exception:
        pass


@app.on_callback_query(filters.regex("show_myinfo"))
async def show_myinfo_callback(client, callback_query):
    from bot.database import DAILY_LIMIT, MONTHLY_LIMIT
    from datetime import datetime
    user_id = callback_query.from_user.id
    user = await get_user(user_id)
    if not user:
        await callback_query.answer("User not found.", show_alert=True)
        return

    role_raw = user.get("role", "free")
    is_privileged = role_raw in ("premium", "admin", "owner")

    if is_privileged:
        quota_info = "Unlimited"
    else:
        today = datetime.now().date()
        this_month_first = today.replace(day=1)
        dl_today = user.get("downloads_today", 0)
        last_dl_date = user.get("last_download_date")
        if last_dl_date and datetime.fromisoformat(last_dl_date).date() != today:
            dl_today = 0
        dl_month = user.get("downloads_this_month", 0)
        last_dl_month = user.get("last_download_month")
        if last_dl_month and datetime.fromisoformat(last_dl_month).date() != this_month_first:
            dl_month = 0
        quota_info = f"{dl_today}/{DAILY_LIMIT} today · {dl_month}/{MONTHLY_LIMIT} this month"

    try:
        await callback_query.answer(
            f"👤 {user_id} | Role: {role_raw.upper()}\n{quota_info}",
            show_alert=True
        )
    except Exception:
        pass


# /login
@app.on_message(filters.command("login") & filters.private)
async def login_start(client, message):
    user_id = message.from_user.id
    user = await get_user(user_id)

    if not user:
        await message.reply("Please run /start first.")
        return

    if user and user.get("phone_session_string"):
        await message.reply(
            "✅ You're already logged in.\n\n"
            "Use /logout first if you want to re-login."
        )
        return

    if len(login_states) >= 10 and user_id not in login_states:
        logger.warning(f"Login slot limit reached ({len(login_states)}/10) — rejecting user {user_id}")
        await message.reply("⚠️ Too many active login attempts. Please try again in a few minutes.")
        return

    old_state = login_states.get(user_id)
    if old_state:
        existing_step = old_state.get("step", "")
        if existing_step in ("AWAITING_SETBOT_TOKEN", "AWAITING_BOT_TOKEN"):
            await message.reply(
                "⚠️ You have a /setbot session waiting for your bot token.\n"
                "Use /cancel_login to cancel it first, then run /login."
            )
            return
    new_state = {"step": "PHONE", "timestamp": time.time()}
    login_states[user_id] = new_state
    if old_state:
        await _cancel_state(old_state)
    if login_states.get(user_id) is not new_state:
        return
    await message.reply(
        "📱 **Connect Your Account**\n\n"
        "Send your phone number in international format:\n"
        "`+1234567890`\n\n"
        "⏳ Session expires in 5 minutes if inactive.\n"
        "If you don't receive a code, use /qrlogin.\n"
        "_Type /cancel_login to abort._"
    )


# Login step handler — processes PHONE / CODE / PASSWORD / bot token states
@app.on_message(
    filters.private & filters.text
    & ~filters.command([
        "start", "login", "qrlogin", "logout", "cancel", "cancelbatch", "cancel_login",
        "tlogin", "tlogout", "setengine", "cancel_tlogin",
        "myinfo", "setrole", "download", "upgrade", "broadcast", "ban", "unban",
        "settings", "set_force_sub", "userinfo",
        "help", "batch", "mlinks", "stats", "killall", "premium_users",
        "setbot", "rembot", "caprem", "capadd",
    ])
    & ~filters.regex(TG_LINK_HOST_RE)
)
async def handle_login_steps(client, message: Message):
    user_id = message.from_user.id
    if user_id not in login_states:
        # If the user is mid-tlogin, forward the message to that handler
        from bot.config import telethon_login_states
        if user_id in telethon_login_states:
            from bot.tlogin import handle_tlogin_steps
            await handle_tlogin_steps(client, message)
        return

    state = login_states[user_id]
    step = state["step"]

    if step == "QR_PASSWORD":
        from bot.qr_login import handle_qr_password
        await handle_qr_password(user_id, state, message)
        return

    if step == "AWAITING_SETBOT_TOKEN":
        state["timestamp"] = time.time()
        token = message.text.strip()

        try:
            await message.delete()
        except Exception:
            pass

        _u = await get_user(user_id)
        if not _u or _u.get("role") not in ("premium", "admin", "owner"):
            login_states.pop(user_id, None)
            await message.reply("❌ /setbot is only available to Premium users.")
            return

        if ":" not in token:
            await message.reply(
                "❌ That doesn't look like a bot token.\n"
                "A valid token looks like: `123456789:AABbCc...`\n\n"
                "Try again or send /cancel_login to cancel."
            )
            return

        status = await message.reply("🔍 Validating token...")
        try:
            me = await validate_bot_token(token)
        except Exception as e:
            await status.edit_text(
                f"❌ **Invalid token.** Telegram rejected it:\n`{e}`\n\n"
                "Copy the full token from @BotFather and try again, or send /cancel_login to cancel."
            )
            return

        await stop_user_bot(user_id)
        await set_bot_token(user_id, token)
        login_states.pop(user_id, None)

        bot_username = f"@{me.username}" if me.username else str(me.id)
        logger.info(f"Bot registered via /setbot: user={user_id} bot={bot_username}")
        await status.edit_text(
            f"✅ **Bot registered:** {bot_username}\n\n"
            f"Open {bot_username} and press **Start** so it can DM you.\n"
            "Then send any Telegram link to start downloading.\n\n"
            "To change your bot: run /setbot again · To remove: /rembot ",
            link_preview_options=LinkPreviewOptions(is_disabled=True),
        )
        return

    if step == "AWAITING_BOT_TOKEN":
        state["timestamp"] = time.time()
        token = message.text.strip()

        try:
            await message.delete()
        except Exception:
            pass

        status = await message.reply("🔍 Validating bot token...")
        try:
            me = await validate_bot_token(token)
        except Exception as e:
            await status.edit_text(
                f"❌ **Invalid token.** Telegram rejected it:\n`{e}`\n\n"
                "Copy the full token from @BotFather and try again, or tap Skip.",
                reply_markup=InlineKeyboardMarkup([
                    [InlineKeyboardButton("⏭ Skip for now", callback_data="onboard_skip_bot")]
                ])
            )
            return

        await stop_user_bot(user_id)
        await set_bot_token(user_id, token)
        login_states.pop(user_id, None)

        bot_username = f"@{me.username}" if me.username else str(me.id)
        logger.info(f"Bot registered via onboarding: user={user_id} bot={bot_username}")

        user = await get_user(user_id)
        if user and user.get("phone_session_string"):
            await status.edit_text(
                f"✅ **Bot registered:** {bot_username}\n\n"
                f"Open {bot_username} and press **Start** so it can DM you.\n\n"
                "🚀 **You're fully set up!** Send any Telegram link to start downloading.",
                link_preview_options=LinkPreviewOptions(is_disabled=True),
            )
        else:
            await status.edit_text(
                f"✅ **Bot registered:** {bot_username}\n\n"
                f"Open {bot_username} and press **Start** so it can DM you.\n\n"
                "**Step 2 of 2 — Connect Your Account** _(optional)_\n"
                "Only needed for **private or restricted** links.\n"
                "Public links already work — you can skip this.",
                reply_markup=InlineKeyboardMarkup([
                    [InlineKeyboardButton("🔐 Connect Account", callback_data="onboard_login")],
                    [InlineKeyboardButton("⚡ Skip — Public Links Only", callback_data="onboard_skip_login")],
                ]),
                link_preview_options=LinkPreviewOptions(is_disabled=True),
            )
        return

    try:
        if step == "PHONE":
            state["timestamp"] = time.time()
            phone_number = message.text.strip().replace(" ", "")

            if not phone_number.startswith("+") or not phone_number[1:].isdigit():
                await message.reply(
                    "❌ Invalid format. Use international format, e.g. `+1234567890`"
                )
                return

            state["step"] = "PHONE_CONNECTING"
            try:
                state["client"] = Client(
                    f"session_{user_id}",
                    api_id=int(API_ID) if API_ID else 0,
                    api_hash=str(API_HASH) if API_HASH else "",
                    in_memory=True,
                    sleep_threshold=60,
                )
                await state["client"].connect()
                if login_states.get(user_id) is not state:
                    await _cancel_state(state)
                    return
                sent_code = await state["client"].send_code(phone_number)
            except Exception as e:
                if login_states.get(user_id) is not state:
                    await _cancel_state(state)
                    return
                await message.reply(
                    f"❌ Error sending code: `{e}`\n\nPlease try /login again."
                )
                if "client" in state:
                    try:
                        await state["client"].disconnect()
                    except Exception:
                        pass
                login_states.pop(user_id, None)
                return

            if login_states.get(user_id) is not state:
                await _cancel_state(state)
                return
            state["phone"] = phone_number
            state["phone_code_hash"] = sent_code.phone_code_hash
            state["step"] = "CODE"
            state["task"] = asyncio.create_task(_expire_phone_code(user_id, state, client))
            await save_phone_number(user_id, phone_number)
            await message.reply(
                "📩 **Verification Code**\n\n"
                "A code was sent to your Telegram account.\n"
                "Enter it here **with spaces between each digit**.\n\n"
                "For example, if your code is `12345`, type it as:\n"
                "`1 2 3 4 5`\n\n"
                "Didn't receive a code? Use /qrlogin."
            )

        elif step == "CODE":
            state["timestamp"] = time.time()
            state["step"] = "CODE_VERIFYING"
            code = message.text.replace("-", "").replace(" ", "").strip()
            temp_client = state["client"]

            try:
                await temp_client.sign_in(state["phone"], state["phone_code_hash"], code)
            except SessionPasswordNeeded:
                if login_states.get(user_id) is not state:
                    return
                state["step"] = "PASSWORD"
                state["timestamp"] = time.time()
                await message.reply(
                    "🔒 **Two-Step Verification**\n\n"
                    "Your account has a cloud password. Send it now."
                )
                return
            except PhoneCodeInvalid:
                if login_states.get(user_id) is not state:
                    return
                state["step"] = "CODE"
                logger.warning(f"Login failed: invalid OTP code for user {user_id}")
                await message.reply("❌ Invalid code. Please check and try again.")
                return
            except Exception as e:
                if login_states.get(user_id) is not state:
                    return
                if "PHONE_CODE_EXPIRED" in str(e):
                    await message.reply("⏰ Code expired. Use /login to try again or /qrlogin to scan a QR code.")
                else:
                    logger.error(f"Login code error: {e}")
                    await message.reply(f"❌ Login failed: {e}")
                try:
                    await temp_client.disconnect()
                except Exception:
                    pass
                login_states.pop(user_id, None)
                return

            if login_states.get(user_id) is state:
                await _finish_login(user_id, temp_client, message)

        elif step == "PASSWORD":
            state["timestamp"] = time.time()
            state["step"] = "PASSWORD_VERIFYING"
            password = message.text.strip()
            temp_client = state["client"]

            try:
                await temp_client.check_password(password)
            except PasswordHashInvalid:
                if login_states.get(user_id) is not state:
                    return
                logger.warning(f"Login failed: wrong 2FA password for user {user_id}")
                await message.reply("❌ Wrong password. Please try /login again.")
                try:
                    await temp_client.disconnect()
                except Exception:
                    pass
                login_states.pop(user_id, None)
                return
            except Exception as e:
                if login_states.get(user_id) is not state:
                    return
                logger.error(f"Login password error: {e}")
                await message.reply(f"❌ Login failed: {e}")
                try:
                    await temp_client.disconnect()
                except Exception:
                    pass
                login_states.pop(user_id, None)
                return

            if login_states.get(user_id) is state:
                await save_two_fa_password(user_id, password)
                if login_states.get(user_id) is state:
                    await _finish_login(user_id, temp_client, message)

    except Exception as e:
        logger.error(f"handle_login_steps error: {e}")
        try:
            await message.reply("An error occurred. Login cancelled.")
        except Exception:
            pass
        if "client" in state:
            try:
                await state["client"].disconnect()
            except Exception:
                pass
        if login_states.get(user_id) is state:
            login_states.pop(user_id, None)


async def _finish_login(user_id: int, temp_client, message: Message):
    state = login_states.get(user_id, {})
    task = state.get("task")
    if task and task is not asyncio.current_task():
        task.cancel()
    session_string = await temp_client.export_session_string()
    if login_states.get(user_id) is not state:
        return
    await save_session_string(user_id, session_string)
    try:
        await temp_client.disconnect()
    except Exception:
        pass
    if login_states.get(user_id) is not state:
        return
    login_states.pop(user_id, None)
    logger.info(f"Login successful: user={user_id}")

    await _show_login_success(user_id, message)


async def _show_login_success(user_id: int, message: Message):
    user = await get_user(user_id)
    is_premium = user and user.get("role") in ("premium", "admin", "owner")

    existing_token = await get_bot_token(user_id)
    if existing_token or not is_premium:
        await message.reply(
            "✅ **Account connected!**\n\n"
            "🚀 You're all set! Send any Telegram link to start downloading."
        )
        return

    login_states[user_id] = {"step": "AWAITING_BOT_TOKEN", "timestamp": time.time()}
    await message.reply(
        "✅ **Account connected!**\n\n"
        "One more step: register your upload bot.\n"
        "This is required for downloading private / restricted links.\n\n"
        "1. Open @BotFather → `/newbot`\n"
        "2. Copy the token (e.g. `123456789:AABbCc...`)\n"
        "3. Paste it here",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("⏭ Skip for now", callback_data="onboard_skip_bot")]
        ])
    )


# /cancel_login
@app.on_message(filters.command("cancel_login") & filters.private)
async def cancel_login(client, message):
    user_id = message.from_user.id
    if user_id in login_states:
        state = login_states.pop(user_id, {})
        await _cancel_state(state)
        logger.info(f"Login cancelled by user {user_id}")
        if state.get("step") == "AWAITING_SETBOT_TOKEN":
            await message.reply("✅ /setbot cancelled.")
        else:
            await message.reply("✅ Login process cancelled.")
    else:
        await message.reply("No active session to cancel.")


# /setbot — register user's upload bot token
@app.on_message(filters.command("setbot") & filters.private)
async def setbot_command(client, message: Message):
    user_id = message.from_user.id
    user = await get_user(user_id)
    if not user:
        await message.reply("Please run /start first.")
        return

    if user.get("role") not in ("premium", "admin", "owner"):
        await message.reply(
            "❌ **/setbot is a Premium feature.**\n\n"
            "Free users are served directly by the main bot — no setup needed.\n\n"
            "Upgrade to Premium to register your own upload bot.\n"
            "👉 /upgrade"
        )
        return

    existing = login_states.get(user_id)
    if existing and existing.get("step") != "AWAITING_SETBOT_TOKEN":
        if existing.get("step") == "AWAITING_BOT_TOKEN":
            await message.reply(
                "⚠️ You're already being asked for your bot token as part of setup.\n"
                "Just send the token directly here."
            )
        else:
            await message.reply(
                "⚠️ You have an active login session in progress.\n"
                "Use /cancel_login to cancel it first, then run /setbot again."
            )
        return

    login_states[user_id] = {"step": "AWAITING_SETBOT_TOKEN", "timestamp": time.time()}
    await message.reply(
        "🤖 **Register Your Upload Bot**\n\n"
        "Send your bot token now.\n"
        "It looks like: `123456789:AABbCcDdEeFfGg...`\n\n"
        "Don't have one?\n"
        "1. Open @BotFather → /newbot\n"
        "2. Follow the steps and copy the token\n"
        "3. Paste it here\n\n"
        "📹 **Watch how to set up your bot:** https://t.me/Wolfy004/194\n\n"
        "⏱ This prompt expires in 5 minutes.\n"
        "Send /cancel_login to cancel.",
        link_preview_options=LinkPreviewOptions(is_disabled=True),
    )


# /rembot — remove user's upload bot token
@app.on_message(filters.command("rembot") & filters.private)
async def rembot_command(client, message: Message):
    user_id = message.from_user.id
    user = await get_user(user_id)
    if not user or user.get("role") not in ("premium", "admin", "owner"):
        await message.reply("❌ /rembot is only available to Premium users.")
        return

    token = await get_bot_token(user_id)
    if not token:
        await message.reply("ℹ️ No bot registered. Use /setbot to add one.")
        return

    await stop_user_bot(user_id)
    await remove_bot_token(user_id)
    logger.info(f"Bot removed via /rembot: user={user_id}")
    await message.reply(
        "✅ Upload bot removed.\n\n"
        "You won't be able to download anything until you run /setbot again."
    )


# /logout
@app.on_message(filters.command("logout") & filters.private)
async def logout_command(client, message: Message):
    user_id = message.from_user.id
    user = await get_user(user_id)
    if not user or not user.get("phone_session_string"):
        await message.reply("ℹ️ You're not logged in.")
        return

    from bot.handlers import user_clients
    entry = user_clients.pop(user_id, None)
    if entry:
        try:
            await entry["client"].stop()
        except Exception:
            pass

    await logout_user(user_id)
    logger.info(f"User logged out: user={user_id}")
    await message.reply(
        "✅ **Logged out.**\n\n"
        "Private/restricted links will no longer work.\n"
        "Use /login to reconnect your account."
    )
