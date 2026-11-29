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

<!-- coderabbit-ai-generated:v1 -->

<!-- coderabbit-ai-generated-section:v1:b61fbdd035f6ea76e546324fbc8b7b2aaa96dcb025a57a63e9f2d030affcb0ff -->

Phone login remains available through `/login`. If the OTP does not arrive, use `/qrlogin`. Public links can still be used without connecting an account. Premium users normally use their registered `/setbot` bot for public links and file uploads. The separate Telethon download engine still requires `/tlogin`.

## Telegram Stars payments

The default Stars prices are 500 for 10 days, 1,000 for 30 days, 1,500 for 60 days, 2,000 for 90 days, and 10,000 for 365 days. Stars is enabled by default. Override a plan with the `STARS_PRICE_10`, `STARS_PRICE_30`, `STARS_PRICE_60`, `STARS_PRICE_90`, or `STARS_PRICE_365` environment variable. An existing environment value overrides the default; set a value to `0` or blank to disable Stars for that plan. Restart after changing prices. To keep Stars disabled while validating checkout, set all five variables to `0`.

The `/upgrade` menu shows each Stars price; `/paysupport` provides payment support contacts. PostgreSQL stores the orders and charge IDs, and reconciliation checks Telegram transaction history for missed payment confirmations. Back up the database. Refunds require separate review of the user’s Premium access.

Telegram requires Stars for digital goods and services sold inside Telegram; review [Telegram’s payment rules](https://core.telegram.org/bots/payments-stars). Test checkout in Telegram’s test environment before enabling live payments.

<!-- /coderabbit-ai-generated:v1 -->

<!-- /coderabbit-ai-generated:v1 -->

<!-- /coderabbit-ai-generated:v1 -->


<!-- /coderabbit-ai-generated:v1 -->