"""Telegram Stars invoices and transactionally applied Premium payments."""
import asyncio
import logging
import os
import secrets

import httpx
from pyrogram import filters
from pyrogram.types import LabeledPrice

from bot import database
from bot.config import app, BOT_TOKEN
from bot.payments import PLANS

log = logging.getLogger(__name__)

DEFAULT_STARS_PRICES = {
    "10": 500,
    "30": 1000,
    "60": 1500,
    "90": 2000,
    "365": 10000,
}


def stars_price(days: str) -> int | None:
    """Use the plan default unless an environment override is supplied."""
    value = os.environ.get(f"STARS_PRICE_{days}", str(DEFAULT_STARS_PRICES.get(days, ""))).strip()
    if not value.isascii() or not value.isdigit():
        return None
    amount = int(value)
    return amount if 0 < amount <= 1000000 else None


async def save_order(payload: str, user_id: int, days: int, price: int):
    database._require_pool()
    async with database.pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO stars_orders (payload, telegram_id, plan_days, stars) VALUES ($1, $2, $3, $4)",
            payload, user_id, days, price,
        )


async def reserve_order(query) -> bool:
    database._require_pool()
    if not isinstance(query.invoice_payload, str) or query.currency != "XTR":
        return False
    async with database.pool.acquire() as conn:
        row = await conn.fetchrow(
            """UPDATE stars_orders SET status='processing', checkout_id=$5
               WHERE payload=$1 AND telegram_id=$2 AND stars=$3 AND $4='XTR'
                 AND (status='created' OR (status='processing' AND checkout_id=$5))
               RETURNING payload""",
            query.invoice_payload, query.from_user.id, query.total_amount, query.currency, query.id,
        )
    return row is not None


async def fulfill_order(payload: str, user_id: int, amount: int, charge_id: str) -> tuple[bool, int]:
    """Record the charge and extend Premium in one transaction; return (new, days)."""
    if not isinstance(payload, str) or not charge_id:
        raise ValueError("Missing payment reference")
    database._require_pool()
    async with database.pool.acquire() as conn:
        async with conn.transaction():
            order = await conn.fetchrow("SELECT * FROM stars_orders WHERE payload=$1 FOR UPDATE", payload)
            if not order or order['telegram_id'] != user_id or order['stars'] != amount:
                raise ValueError("Payment does not match its order")
            if order['status'] == 'paid':
                if order['charge_id'] != charge_id:
                    raise ValueError("Order already has a different charge")
                return False, order['plan_days']
            if order['status'] != 'processing':
                raise ValueError("Order was not approved at checkout")
            await conn.execute(
                """INSERT INTO users (telegram_id, role, premium_expiry_date, updated_at,
                                      is_agreed_terms, downloads_today, last_download_date, created_at)
                   VALUES ($1, 'premium', NOW() + ($2 || ' days')::INTERVAL,
                           NOW(), TRUE, 0, CURRENT_DATE, NOW())
                   ON CONFLICT (telegram_id) DO UPDATE SET
                     role=CASE WHEN users.role IN ('owner','admin') THEN users.role ELSE 'premium' END,
                     premium_expiry_date=GREATEST(users.premium_expiry_date, NOW()) + ($2 || ' days')::INTERVAL,
                     updated_at=NOW()""",
                user_id, str(order['plan_days']),
            )
            await conn.execute(
                "UPDATE stars_orders SET status='paid', charge_id=$2, paid_at=NOW() WHERE payload=$1",
                payload, charge_id,
            )
            return True, order['plan_days']


@app.on_callback_query(filters.regex(r"^pay_stars_(\d+)$"))
async def stars_invoice(client, query):
    days = query.matches[0].group(1)
    price = stars_price(days) if days in PLANS else None
    if price is None:
        await query.answer("Stars is not configured for this plan.", show_alert=True)
        return
    await query.answer()
    payload = "stars_" + secrets.token_urlsafe(24)
    try:
        await save_order(payload, query.from_user.id, int(days), price)
        await client.send_invoice(
            chat_id=query.from_user.id, title=f"Premium: {PLANS[days]['label']}",
            description=f"Premium access for {PLANS[days]['label']}", payload=payload,
            currency="XTR", prices=[LabeledPrice(label="Premium", amount=price)],
            provider_token="", start_parameter="premium",
        )
    except Exception:
        log.exception("Unable to create Stars invoice for user %s", query.from_user.id)
        await query.message.reply("Could not create the Stars invoice. Please try again or contact /paysupport.")


@app.on_pre_checkout_query()
async def stars_checkout(client, query):
    try:
        accepted = await asyncio.wait_for(reserve_order(query), timeout=5)
    except Exception:
        log.exception("Stars checkout verification failed")
        accepted = False
    await query.answer(
        ok=accepted,
        error_message=None if accepted else "Unable to verify this invoice. Please create a new one with /upgrade or contact /paysupport.",
    )


@app.on_message(filters.successful_payment & filters.private, group=-2)
async def stars_success(client, message):
    payment = message.successful_payment
    if payment.currency != 'XTR':
        return
    try:
        new, days = await fulfill_order(payment.invoice_payload, message.from_user.id,
                                        payment.total_amount, payment.telegram_payment_charge_id)
    except Exception:
        log.exception("Stars payment requires reconciliation: charge=%s", payment.telegram_payment_charge_id)
        await message.reply("Your payment was received but activation needs checking. Contact /paysupport and provide the Telegram payment receipt.")
        return
    if new:
        try:
            await message.reply(f"⭐ Payment received. Premium has been extended by {days} days. Use /myinfo to check it.")
        except Exception:
            log.warning("Could not notify user about confirmed Stars payment")


@app.on_message(filters.command("paysupport") & filters.private)
async def payment_support(client, message):
    from bot.payment_handlers import _contact_rows
    from pyrogram.types import InlineKeyboardMarkup
    rows = _contact_rows()
    await message.reply(
        "For payment help, contact support with your Telegram payment receipt. Please don't send passwords or session strings.",
        reply_markup=InlineKeyboardMarkup(rows) if rows else None,
    )


async def reconcile_stars():
    """Recover successfully charged orders if the bot missed a payment update."""
    while True:
        try:
            database._require_pool()
            async with database.pool.acquire() as conn:
                pending = await conn.fetchval("SELECT EXISTS (SELECT 1 FROM stars_orders WHERE status='processing')")
            if pending:
                async with httpx.AsyncClient(timeout=20) as http:
                    offset = 0
                    incoming = []
                    refunded = set()
                    while True:
                        response = await http.post(
                            f"https://api.telegram.org/bot{BOT_TOKEN}/getStarTransactions",
                            json={"offset": offset, "limit": 100},
                        )
                        response.raise_for_status()
                        data = response.json()
                        if not data.get('ok'):
                            raise RuntimeError("Telegram could not return Stars transactions")
                        transactions = data.get('result', {}).get('transactions', [])
                        for item in transactions:
                            if (item.get('receiver') or {}).get('type') == 'user':
                                refunded.add(item.get('id'))
                            source = item.get('source') or {}
                            payload = source.get('invoice_payload')
                            if (source.get('type') != 'user' or source.get('transaction_type') != 'invoice_payment'
                                    or not isinstance(payload, str) or not payload.startswith('stars_')):
                                continue
                            user_id = source.get('user', {}).get('id')
                            charge = item.get('id')
                            if (not isinstance(user_id, int) or not isinstance(item.get('amount'), int)
                                    or item.get('nanostar_amount', 0) != 0 or not charge):
                                continue
                            incoming.append((payload, user_id, item['amount'], charge))
                        if len(transactions) < 100:
                            break
                        offset += len(transactions)
                    for payload, user_id, amount, charge in incoming:
                        if charge in refunded:
                            continue
                        try:
                            new, days = await fulfill_order(payload, user_id, amount, charge)
                            if new:
                                try:
                                    await app.send_message(user_id, f"⭐ Payment confirmed. Premium has been extended by {days} days. Use /myinfo to check it.")
                                except Exception:
                                    log.warning("Could not notify user %s about recovered Stars payment", user_id)
                        except ValueError:
                            log.warning("Stars transaction %s did not match an approved order", charge)
        except Exception as exc:
            # HTTP errors can contain the bot token in the request URL.
            log.error("Stars reconciliation failed (%s); will retry", type(exc).__name__)
        await asyncio.sleep(60)
