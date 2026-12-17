"""Import transactions from statement files, for cards Plaid can't connect.

Apple Card: in the iPhone Wallet app, tap Apple Card > Card Balance > a monthly
statement > Export > CSV. Columns: Transaction Date, Clearing Date,
Description, Merchant, Category, Type, Amount (USD), Purchased By.

Imported cards live in the normal tables as a "manual" item (item_id starts
with "manual-"), so classification, renames, insights and the chat treat them
like any other card. Sync skips manual items. Each household member's Apple
Card is its own account under that item ("Apple Card (Alex)", "Apple Card
(Blair)"). Each row gets a stable id from its contents, so importing the
same statement again updates instead of duplicating.
"""

import csv
import hashlib
import io
import re
from datetime import datetime

import db
import household_config

MANUAL_PREFIX = "manual-"
APPLE_ITEM = MANUAL_PREFIX + "apple-card"
# One card, named by legacy_apple_owner in the household's sorting rules, keeps its original account
# id and row ids, so statements imported before cards had owners don't duplicate.
APPLE_ACCOUNT = MANUAL_PREFIX + "apple-card-account"


def legacy_owner() -> str:
    return household_config.load()["legacy_apple_owner"]   # the rules import_apple_card loaded


def owner_slug(owner: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", (owner or "").strip().lower()).strip("-")
    if not slug or len(slug) > 30:
        raise ImportError_("Choose whose card this is (a name of up to 30 letters).")
    return slug


def apple_account_id(owner: str) -> str:
    slug = owner_slug(owner)
    return APPLE_ACCOUNT if slug == legacy_owner() else f"{MANUAL_PREFIX}apple-card-{slug}"
APPLE_COLUMNS = ["Transaction Date", "Clearing Date", "Description", "Merchant", "Category", "Type",
                 "Amount (USD)", "Purchased By"]

# Apple's category -> Plaid personal_finance_category (primary, detailed), so the
# existing grouping applies. Unknown categories fall back to Other.
APPLE_CATEGORIES = {
    "restaurants": ("FOOD_AND_DRINK", "FOOD_AND_DRINK_RESTAURANT"),
    "food & drinks": ("FOOD_AND_DRINK", "FOOD_AND_DRINK_RESTAURANT"),
    "grocery": ("FOOD_AND_DRINK", "FOOD_AND_DRINK_GROCERIES"),
    "groceries": ("FOOD_AND_DRINK", "FOOD_AND_DRINK_GROCERIES"),
    "alcohol": ("FOOD_AND_DRINK", "FOOD_AND_DRINK_BEER_WINE_AND_LIQUOR"),
    "gas": ("TRANSPORTATION", "TRANSPORTATION_GAS"),
    "transportation": ("TRANSPORTATION", "TRANSPORTATION_OTHER_TRANSPORTATION"),
    "shopping": ("GENERAL_MERCHANDISE", "GENERAL_MERCHANDISE_OTHER_GENERAL_MERCHANDISE"),
    "entertainment": ("ENTERTAINMENT", "ENTERTAINMENT_OTHER_ENTERTAINMENT"),
    "travel": ("TRAVEL", "TRAVEL_OTHER_TRAVEL"),
    "airlines": ("TRAVEL", "TRAVEL_FLIGHTS"),
    "hotels": ("TRAVEL", "TRAVEL_LODGING"),
    "medical": ("MEDICAL", "MEDICAL_OTHER_MEDICAL"),
    "health": ("MEDICAL", "MEDICAL_OTHER_MEDICAL"),
    "utilities": ("RENT_AND_UTILITIES", "RENT_AND_UTILITIES_OTHER_UTILITIES"),
    "insurance": ("GENERAL_SERVICES", "GENERAL_SERVICES_INSURANCE"),
    "services": ("GENERAL_SERVICES", "GENERAL_SERVICES_OTHER_GENERAL_SERVICES"),
    "installment": ("GENERAL_MERCHANDISE", "GENERAL_MERCHANDISE_ELECTRONICS"),
    "other": ("OTHER", "OTHER_OTHER"),
}
# Type decides direction; Plaid convention: positive = money out, negative = in.
OUT_TYPES = {"purchase", "installment", "debit", "interest", "fee"}
IN_TYPES = {"payment", "credit", "refund", "return", "daily cash adjustment"}


class ImportError_(ValueError):
    """A problem with the uploaded file, safe to show to the user."""


def _money(text: str) -> float:
    cleaned = (text or "").replace("$", "").replace(",", "").strip()
    if cleaned.startswith("(") and cleaned.endswith(")"):  # accounting-style negative
        cleaned = "-" + cleaned[1:-1]
    return float(cleaned)


def _date(text: str) -> str:
    for fmt in ("%m/%d/%Y", "%Y-%m-%d", "%m/%d/%y"):
        try:
            return datetime.strptime(text.strip(), fmt).date().isoformat()
        except ValueError:
            pass
    raise ValueError(f"unrecognized date {text!r}")


def parse_apple_card_csv(text: str, owner: str) -> list[dict]:
    """Return Plaid-shaped transaction dicts for an Apple Card statement CSV."""
    account_id, slug = apple_account_id(owner), owner_slug(owner)
    reader = csv.DictReader(io.StringIO(text.lstrip("﻿")))
    if not reader.fieldnames or [f.strip() for f in reader.fieldnames][:8] != APPLE_COLUMNS:
        raise ImportError_("This doesn't look like an Apple Card CSV export (expected the columns "
                           + ", ".join(APPLE_COLUMNS) + ").")
    out, seen = [], {}
    for line, row in enumerate(reader, start=2):
        row = {k.strip(): (v or "").strip() for k, v in row.items() if k}
        if not any(row.values()):
            continue
        try:
            when = _date(row["Transaction Date"])
            cleared = _date(row["Clearing Date"]) if row["Clearing Date"] else when
            amount = _money(row["Amount (USD)"])
        except ValueError as e:
            raise ImportError_(f"Row {line}: {e}.") from None
        kind = row["Type"].lower()
        if kind in OUT_TYPES:
            amount = abs(amount)
        elif kind in IN_TYPES:
            amount = -abs(amount)
        # else: keep the file's sign (positive = purchase)
        if kind == "payment":
            category = ("LOAN_PAYMENTS", "LOAN_PAYMENTS_CREDIT_CARD_PAYMENT")
        elif kind == "interest":
            category = ("BANK_FEES", "BANK_FEES_INTEREST_CHARGE")
        elif kind == "fee":
            category = ("BANK_FEES", "BANK_FEES_OTHER_BANK_FEES")
        else:
            category = APPLE_CATEGORIES.get(row["Category"].lower(), ("OTHER", "OTHER_OTHER"))
        # Stable id from the row's contents; the counter keeps identical rows distinct.
        key = "|".join([when, cleared, row["Description"], row["Merchant"], row["Type"], f"{amount:.2f}"])
        seen[key] = seen.get(key, 0) + 1
        # The legacy card's ids omit the owner so its earlier imports still match.
        basis = f"{key}|{seen[key]}" if slug == legacy_owner() else f"{slug}|{key}|{seen[key]}"
        txn_id = "apple-" + hashlib.sha256(basis.encode()).hexdigest()[:24]
        out.append({
            "transaction_id": txn_id, "account_id": account_id, "date": when, "authorized_date": when,
            "name": row["Description"] or row["Merchant"], "merchant_name": row["Merchant"] or None,
            "amount": round(amount, 2), "iso_currency_code": "USD",
            "personal_finance_category": {"primary": category[0], "detailed": category[1]},
            "payment_channel": "other", "pending": False,
            "account_owner": row.get("Purchased By") or None,
            "apple_category": row["Category"], "apple_type": row["Type"], "clearing_date": cleared,
        })
    if not out:
        raise ImportError_("The file has no transactions.")
    return out


def import_apple_card(conn, text: str, owner: str) -> dict:
    """Parse and upsert one person's Apple Card statement. Returns a summary (no amounts)."""
    household_config.load(conn)
    rows = parse_apple_card_csv(text, owner)
    account_id, display = apple_account_id(owner), " ".join(owner.split()).title()
    existing = {r[0] for r in conn.execute(
        "SELECT transaction_id FROM transactions WHERE account_id = ?", (account_id,))}
    with conn:
        db.upsert_item(conn, APPLE_ITEM, "manual_apple_card", "Apple Card")
        # Creates the account, or renames the original "Apple Card" to "Apple Card (<owner>)".
        db.upsert_account(conn, APPLE_ITEM, {"account_id": account_id, "name": f"Apple Card ({display})", "mask": None,
                                             "type": "credit", "subtype": "credit card", "balances": {}})
        for t in rows:
            db.upsert_transaction(conn, t)
        conn.execute("UPDATE items SET last_synced_at = datetime('now'), last_error = NULL WHERE item_id = ?",
                     (APPLE_ITEM,))
    ids = {t["transaction_id"] for t in rows}
    dates = sorted(t["date"] for t in rows)
    return {"card": f"Apple Card ({display})", "rows": len(rows), "added": len(ids - existing), "updated": len(ids & existing),
            "first_date": dates[0], "last_date": dates[-1]}


def is_manual(item_id: str) -> bool:
    return item_id.startswith(MANUAL_PREFIX)
