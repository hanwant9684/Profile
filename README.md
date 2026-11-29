<!-- coderabbit-ai-generated:v1 -->

<!-- coderabbit-ai-generated-section:v1:5f8420d6f6f72afe90e4429e397f8aa8c42810d04894e5ab35bef55efaff2fc3 -->

# Profile

## Connect an account using a QR code

1. Send `/start` to the bot in a private chat, then send `/qrlogin`.
2. Open the bot on a computer, tablet, or second phone to display its QR code.
3. On a phone already logged in to the Telegram account you want to connect, open **Settings → Devices → Link Desktop Device**, scan the code and confirm the login.
4. If Telegram requires your two-step verification password, send it in the bot's private chat. Delete that message if the bot cannot remove it.

The QR code refreshes automatically and the attempt expires after five minutes. Use `/cancel_login` to cancel it. Keep the QR code private: anyone who scans and approves it can connect their account to the bot. QR login requires an existing logged-in Telegram app.

<!-- coderabbit-ai-generated:v1 -->

<!-- coderabbit-ai-generated-section:v1:4bce01c185ef969f9afc30417aa93af80a215c046b00409000c6f054d23687e3 -->

<!-- coderabbit-ai-generated:v1 -->

<!-- coderabbit-ai-generated-section:v1:2a109b39d9455dfd4ac78a50aa2cec0baac289f71fe6ff5f8619186c7463ecbd -->

Phone login remains available through `/login`. If the OTP does not arrive, use `/qrlogin`. Public links can still be used without connecting an account. Premium users normally use their registered `/setbot` bot for public links and file uploads. The separate Telethon download engine still requires `/tlogin`.

<!-- /coderabbit-ai-generated:v1 -->

<!-- /coderabbit-ai-generated:v1 -->


<!-- /coderabbit-ai-generated:v1 -->