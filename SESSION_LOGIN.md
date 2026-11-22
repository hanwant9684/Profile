<!-- coderabbit-ai-generated:v1 -->

# Session-string login

1. Send `/start` to the bot in a private chat.
2. Obtain an active **Pyrogram-compatible user session string** from a trusted source. Telethon StringSession and bot sessions are not supported by `/session`.
3. Send `/session YOUR_SESSION_STRING` to the bot in that private chat. The bot validates the session with Telegram and tries to delete the message. If deletion fails, delete it yourself.
4. If you are already connected, use `/logout` before importing a different session. If a phone login is waiting for an OTP, a successful import cancels that login.

The session gives access to the Telegram account. Keep it private and use only a bot and session generator you trust. Revoke a leaked session from Telegram's active sessions. The session is stored in the bot's existing database session field; imported sessions do not need a stored phone number. They remain subject to existing account access, quotas, upload bot and download-engine requirements. The optional Telethon engine still needs its separate `/tlogin` session.

The bot needs its existing `API_ID`, `API_HASH`, `BOT_TOKEN` and `DATABASE_URL` configuration to run. Session validation requires Telegram to be reachable.
