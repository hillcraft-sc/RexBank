"""A made-up household for trying the app, screenshots and tests: one checking account,
one savings account and one credit card at "Demo Bank", twelve months of paychecks,
rent, bills, groceries, eating out, subscriptions, card payments and savings transfers.

Deterministic for a given date, so tests can check numbers. It never touches real
accounts: everything lives under the item "manual-demo-bank", and `clear()` removes it.
"""

import datetime
import random

import db

from .base import MANUAL_PREFIX, Account, Statement, store

ITEM = f"{MANUAL_PREFIX}demo-demo-bank"
PAY = 2150.00
RENT = 1650.00
SAVE_EACH_MONTH = 400.00
CARD_OWNERS = ("Alex", "Blair")


def clear(conn) -> int:
    ids = [r[0] for r in conn.execute("SELECT account_id FROM accounts WHERE item_id = ?", (ITEM,))]
    with conn:
        for a in ids:
            conn.execute("DELETE FROM transactions WHERE account_id = ?", (a,))
            conn.execute("DELETE FROM accounts WHERE account_id = ?", (a,))
        conn.execute("DELETE FROM items WHERE item_id = ?", (ITEM,))
    return len(ids)


def has_real_data(conn) -> bool:
    """True when any account other than the demo household exists (security audit F7)."""
    return conn.execute("SELECT 1 FROM items WHERE item_id != ? LIMIT 1", (ITEM,)).fetchone() is not None


def _months(today: datetime.date, n: int):
    y, m = today.year, today.month
    for i in range(n - 1, -1, -1):
        yy, mm = y, m - i
        while mm < 1:
            mm += 12
            yy -= 1
        yield datetime.date(yy, mm, 1)


def build(today: datetime.date, seed: int = 7) -> tuple[Statement, Statement, Statement]:
    rnd = random.Random(seed)
    chk, sav, card = [], [], []
    card_spend_by_month: dict[str, float] = {}

    def add(lst, day, name, amount, **extra):
        if day <= today:
            lst.append({"date": day.isoformat(), "name": name, "amount": round(amount, 2), **extra})

    for first in _months(today, 12):
        key = first.strftime("%Y-%m")
        # Money in: paid on the 1st and 15th.
        for d in (1, 15):
            add(chk, first.replace(day=d), "ACME CORP PAYROLL", -PAY,
                category_primary="INCOME", category_detailed="INCOME_WAGES")
        add(sav, first.replace(day=28), "Interest paid", -round(rnd.uniform(3, 6), 2),
            category_primary="INCOME", category_detailed="INCOME_INTEREST_EARNED")
        # Fixed bills from checking.
        add(chk, first.replace(day=1), "OAKWOOD APARTMENTS RENT", RENT,
            category_primary="RENT_AND_UTILITIES", category_detailed="RENT_AND_UTILITIES_RENT")
        add(chk, first.replace(day=9), "CITY ELECTRIC", round(rnd.uniform(70, 130), 2),
            category_primary="RENT_AND_UTILITIES", category_detailed="RENT_AND_UTILITIES_GAS_AND_ELECTRICITY")
        add(chk, first.replace(day=12), "FIBERNET INTERNET", 69.99,
            category_primary="RENT_AND_UTILITIES", category_detailed="RENT_AND_UTILITIES_INTERNET_AND_CABLE")
        # Savings transfer, both sides.
        add(chk, first.replace(day=2), "Transfer to savings", SAVE_EACH_MONTH,
            category_primary="TRANSFER_OUT", category_detailed="TRANSFER_OUT_ACCOUNT_TRANSFER")
        add(sav, first.replace(day=2), "Transfer from checking", -SAVE_EACH_MONTH,
            category_primary="TRANSFER_IN", category_detailed="TRANSFER_IN_ACCOUNT_TRANSFER")
        # Card spending.
        subs = [("STREAMFLIX", 15.49, "ENTERTAINMENT", "ENTERTAINMENT_TV_AND_MOVIES"),
                ("TUNEBOX MUSIC", 10.99, "ENTERTAINMENT", "ENTERTAINMENT_MUSIC_AND_AUDIO"),
                ("IRONWORKS GYM", 39.00, "PERSONAL_CARE", "PERSONAL_CARE_GYMS_AND_FITNESS_CENTERS")]
        for i, (n, v, p, dd) in enumerate(subs):
            add(card, first.replace(day=5 + i), n, v, category_primary=p, category_detailed=dd,
                account_owner=CARD_OWNERS[i % 2])
        for week in range(4):
            base = first + datetime.timedelta(days=week * 7 + rnd.randint(0, 2))
            for store_name in ("GREENFIELD MARKET", "CORNER GROCERY"):
                if rnd.random() < 0.6:
                    v = round(rnd.uniform(35, 120), 2)
                    add(card, base, store_name, v, category_primary="FOOD_AND_DRINK",
                        category_detailed="FOOD_AND_DRINK_GROCERIES", account_owner=rnd.choice(CARD_OWNERS))
            for _ in range(rnd.randint(1, 3)):
                v = round(rnd.uniform(9, 62), 2)
                day = base + datetime.timedelta(days=rnd.randint(0, 6))
                add(card, day, rnd.choice(["LUNA CAFE", "SAKURA SUSHI", "RIVER GRILL", "BEAN COUNTER COFFEE"]), v,
                    category_primary="FOOD_AND_DRINK", category_detailed="FOOD_AND_DRINK_RESTAURANT",
                    account_owner=rnd.choice(CARD_OWNERS))
            if rnd.random() < 0.7:
                v = round(rnd.uniform(28, 55), 2)
                add(card, base, "QUICKFILL FUEL", v, category_primary="TRANSPORTATION",
                    category_detailed="TRANSPORTATION_GAS", account_owner=rnd.choice(CARD_OWNERS))
        card_spend_by_month[key] = sum(t["amount"] for t in card if t["date"].startswith(key))
    # Each month's card bill is paid from checking on the 20th of the next month, both sides.
    months = sorted(card_spend_by_month)
    for i, key in enumerate(months[:-1]):
        pay_day = datetime.date(int(months[i + 1][:4]), int(months[i + 1][5:]), 20)
        v = round(card_spend_by_month[key], 2)
        add(chk, pay_day, "CREDIT CARD PAYMENT", v, category_primary="LOAN_PAYMENTS",
            category_detailed="LOAN_PAYMENTS_CREDIT_CARD_PAYMENT")
        add(card, pay_day, "PAYMENT THANK YOU", -v, category_primary="LOAN_PAYMENTS",
            category_detailed="LOAN_PAYMENTS_CREDIT_CARD_PAYMENT")

    def bal(lst, start):
        return round(start - sum(t["amount"] for t in lst), 2)
    paid_card = sum(t["amount"] for t in card)
    return (
        Statement("Demo Bank", Account("chk", "Demo Checking", "depository", "checking", "0001", balance=bal(chk, 2400)), chk),
        Statement("Demo Bank", Account("sav", "Demo Savings", "depository", "savings", "0002", balance=bal(sav, 8000)), sav),
        Statement("Demo Bank", Account("card", "Demo Rewards Card", "credit", "credit card", "0003",
                                       balance=round(paid_card, 2)), card),
    )


def seed(conn, today: datetime.date | None = None, seed: int = 7) -> dict:
    """Replace any earlier demo data with a fresh year ending today."""
    today = today or datetime.date.today()
    clear(conn)
    results = [store(conn, s, "demo") for s in build(today, seed)]
    return {"accounts": len(results), "rows": sum(r["rows"] for r in results),
            "first_date": min(r["first_date"] for r in results), "last_date": max(r["last_date"] for r in results)}
