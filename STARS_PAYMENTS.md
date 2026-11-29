<!-- coderabbit-ai-generated:v1 -->

# Telegram Stars payments

<!-- coderabbit-ai-generated:v1 -->

<!-- coderabbit-ai-generated-section:v1:e6cbb930cff5c10c4bcfa91b3625ba14e23e2e38342f1084059bce555f521e83 -->

The default Stars prices are 500 for 10 days, 1,000 for 30 days, 1,500 for 60 days, 2,000 for 90 days, and 10,000 for 365 days. The Stars option is enabled by default.

To override prices, set these variables in the bot environment (for example, in `.env`):

```dotenv
STARS_PRICE_10=500
STARS_PRICE_30=1000
STARS_PRICE_60=1500
STARS_PRICE_90=2000
STARS_PRICE_365=10000
```

Leave a value blank or set it to 0 to hide Stars for that plan; an existing environment value overrides the default. To disable all Stars options while validating checkout, set all five variables to 0. Restart the bot after changing prices. The Stars button shows the full price before checkout. Open `/upgrade`, select a plan, and choose Telegram Stars. `/paysupport` provides payment support contacts.

<!-- /coderabbit-ai-generated:v1 -->

Orders and charge IDs are stored in PostgreSQL. Automatic reconciliation checks Telegram transaction history for paid orders whose confirmation was missed. Keep the database backed up: it contains the order and charge records needed to match payments. A refund requires review of the customer's Premium access separately.

Telegram requires Stars for digital goods and services sold inside Telegram. Review [Telegram's payment rules](https://core.telegram.org/bots/payments-stars) before operating other in-bot payment methods. Test the checkout in Telegram's test environment before enabling live prices.