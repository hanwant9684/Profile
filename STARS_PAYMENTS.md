<!-- coderabbit-ai-generated:v1 -->

# Telegram Stars payments

Stars are disabled for each plan until its price is set to a positive integer. Set these variables in the bot environment (for example, in `.env`):

```dotenv
STARS_PRICE_10=
STARS_PRICE_30=
STARS_PRICE_60=
STARS_PRICE_90=
STARS_PRICE_365=
```

Fill each value with the number of Stars you wish to charge; leave a value blank to hide Stars for that plan. Restart the bot after changing prices. The Stars button shows the full price before checkout. Open `/upgrade`, select a plan, and choose Telegram Stars. `/paysupport` provides payment support contacts.

Orders and charge IDs are stored in PostgreSQL. Automatic reconciliation checks Telegram transaction history for paid orders whose confirmation was missed. Keep the database backed up: it contains the order and charge records needed to match payments. A refund requires review of the customer's Premium access separately.

Telegram requires Stars for digital goods and services sold inside Telegram. Review [Telegram's payment rules](https://core.telegram.org/bots/payments-stars) before operating other in-bot payment methods. Test the checkout in Telegram's test environment before enabling live prices.