"""Shared pieces for file-based sources: the Statement shape, stable ids, a keyword
categorizer, and the one function that writes a statement to the database."""

import hashlib
import re
from dataclasses import dataclass, field

import db

MANUAL_PREFIX = "manual-"


class SourceError(ValueError):
    """A file the source can't read. The message is safe to show to the person."""


@dataclass
class Account:
    key: str                      # stable per account (account number, card name...)
    name: str
    type: str = "depository"      # Plaid types: depository, credit, loan, investment
    subtype: str = "checking"
    mask: str | None = None
    currency: str = "USD"
    balance: float | None = None  # current balance as Plaid shows it (owed amount for credit)


@dataclass
class Statement:
    institution: str
    account: Account
    txns: list[dict] = field(default_factory=list)  # date, name, amount (Plaid sign), + optional fitid, category, merchant_name, pending


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-") or "x"


# --- categories ----------------------------------------------------------------
# (regex over "description category-column", primary, detailed). First match wins.
_RULES = [
    (r"payroll|direct dep|salary|paycheck", "INCOME", "INCOME_WAGES"),
    (r"interest (paid|earned|payment)|^interest$|savings interest", "INCOME", "INCOME_INTEREST_EARNED"),
    (r"dividend", "INCOME", "INCOME_DIVIDENDS"),
    (r"tax refund|irs treas", "INCOME", "INCOME_TAX_REFUND"),
    (r"payment thank you|autopay|(card|visa|mastercard|amex|discover).*(payment|pmt)|credit card payment",
     "LOAN_PAYMENTS", "LOAN_PAYMENTS_CREDIT_CARD_PAYMENT"),
    (r"mortgage", "LOAN_PAYMENTS", "LOAN_PAYMENTS_MORTGAGE_PAYMENT"),
    (r"\brent\b|apartments?|property mgmt", "RENT_AND_UTILITIES", "RENT_AND_UTILITIES_RENT"),
    (r"electric|power co|water (bill|dept|utility)|sewer|gas (bill|company|utility)|utilities",
     "RENT_AND_UTILITIES", "RENT_AND_UTILITIES_GAS_AND_ELECTRICITY"),
    (r"internet|comcast|xfinity|spectrum|verizon|t-mobile|at&t|mobile|wireless",
     "RENT_AND_UTILITIES", "RENT_AND_UTILITIES_INTERNET_AND_CABLE"),
    (r"grocer|supermarket|kroger|safeway|trader joe|whole foods|aldi|publix|wegmans|market",
     "FOOD_AND_DRINK", "FOOD_AND_DRINK_GROCERIES"),
    (r"restaurant|dining|cafe|coffee|starbucks|pizza|grill|diner|bakery|taqueria|sushi|burger|bar &",
     "FOOD_AND_DRINK", "FOOD_AND_DRINK_RESTAURANT"),
    (r"shell|chevron|exxon|mobil|bp |fuel|gas station|speedway|sunoco", "TRANSPORTATION", "TRANSPORTATION_GAS"),
    (r"uber|lyft|transit|parking|toll", "TRANSPORTATION", "TRANSPORTATION_PUBLIC_TRANSIT"),
    (r"netflix|hulu|disney|hbo|max\.com|peacock|prime video", "ENTERTAINMENT", "ENTERTAINMENT_TV_AND_MOVIES"),
    (r"spotify|apple music|pandora|audible", "ENTERTAINMENT", "ENTERTAINMENT_MUSIC_AND_AUDIO"),
    (r"pharmacy|cvs|walgreens|dental|dentist|doctor|clinic|hospital|medical",
     "MEDICAL", "MEDICAL_PHARMACIES_AND_SUPPLEMENTS"),
    (r"insurance|geico|state farm|allstate|progressive", "GENERAL_SERVICES", "GENERAL_SERVICES_INSURANCE"),
    (r"gym|fitness|yoga", "PERSONAL_CARE", "PERSONAL_CARE_GYMS_AND_FITNESS_CENTERS"),
    (r"amazon|target|walmart|best buy|ebay|etsy", "GENERAL_MERCHANDISE", "GENERAL_MERCHANDISE_SUPERSTORES"),
    (r"overdraft|service fee|monthly fee|atm fee|late fee", "BANK_FEES", "BANK_FEES_OTHER_BANK_FEES"),
    (r"transfer|xfer", None, None),  # direction decides, below
]


def categorize(name: str, category_text: str = "", amount: float = 0.0, acct_type: str = "depository"):
    """Best-effort Plaid-style (primary, detailed) from a description and the file's own
    category column. Plaid sign: positive amount = money out. Anything unrecognized is
    "OTHER", which the rules and the Tidy tool can fix later; nothing is stored beyond
    this guess, so a better guess later applies to new imports only."""
    text = f"{name or ''} {category_text or ''}".lower()
    for pattern, primary, detailed in _RULES:
        if re.search(pattern, text):
            if primary is None:
                return (("TRANSFER_OUT", "TRANSFER_OUT_ACCOUNT_TRANSFER") if amount > 0
                        else ("TRANSFER_IN", "TRANSFER_IN_ACCOUNT_TRANSFER"))
            if primary == "INCOME" and amount > 0:
                continue  # money going out is never income
            if (detailed == "LOAN_PAYMENTS_CREDIT_CARD_PAYMENT" and acct_type != "credit" and amount < 0):
                continue
            return primary, detailed
    if amount < 0 and acct_type == "depository":
        return "INCOME", "INCOME_OTHER_INCOME"
    return "OTHER", "OTHER_OTHER"


# --- storing -------------------------------------------------------------------

def txn_id(prefix: str, account_id: str, t: dict, counter: int) -> str:
    """A bank's own id (OFX FITID) when there is one, else a hash of the row's contents.
    The counter keeps genuinely identical rows (two coffees, same day) distinct."""
    if t.get("fitid"):
        basis = f"{account_id}|{t['fitid']}"
    else:
        basis = f"{account_id}|{t['date']}|{t['name']}|{t['amount']:.2f}|{counter}"
    return f"{prefix}-" + hashlib.sha256(basis.encode()).hexdigest()[:24]


def store(conn, stmt: Statement, source: str, allow_empty: bool = False, replace_pending: bool = False) -> dict:
    """Upsert one statement. Importing the same file again updates rows instead of
    duplicating them. Returns a summary without amounts."""
    if not stmt.txns and not allow_empty:
        raise SourceError("The file has no transactions.")
    inst = " ".join(stmt.institution.split()) or "Imported account"
    item_id = f"{MANUAL_PREFIX}{source}-{slug(inst)}"
    account_id = f"{MANUAL_PREFIX}{source}-{slug(inst)}-{slug(stmt.account.key)}"
    existing = {r[0] for r in conn.execute("SELECT transaction_id FROM transactions WHERE account_id = ?", (account_id,))}
    seen: dict[tuple, int] = {}
    rows = []
    for t in stmt.txns:
        k = (t["date"], t["name"], round(t["amount"], 2))
        seen[k] = seen.get(k, 0) + 1
        primary, detailed = (t.get("category_primary"), t.get("category_detailed"))
        if not primary:
            primary, detailed = categorize(t["name"], t.get("category", ""), t["amount"], stmt.account.type)
        rows.append({
            "transaction_id": txn_id(source, account_id, t, seen[k]), "account_id": account_id,
            "date": t["date"], "authorized_date": t["date"], "name": t["name"],
            "merchant_name": t.get("merchant_name"), "amount": round(t["amount"], 2),
            "iso_currency_code": stmt.account.currency,
            "personal_finance_category": {"primary": primary, "detailed": detailed},
            "payment_channel": "other", "pending": bool(t.get("pending")),
            "account_owner": t.get("account_owner"),
        })
    a = stmt.account
    if a.balance is None:  # a re-import of transactions alone must not erase a known balance
        old = conn.execute("SELECT balance_current FROM accounts WHERE account_id = ?", (account_id,)).fetchone()
        a.balance = old[0] if old else None
    with conn:
        if replace_pending:  # a feed re-sends pending rows, and they may post under a new id
            conn.execute("DELETE FROM transactions WHERE account_id = ? AND pending = 1", (account_id,))
        db.upsert_item(conn, item_id, f"manual_{source}", inst)
        db.upsert_account(conn, item_id, {
            "account_id": account_id, "name": a.name, "mask": a.mask, "type": a.type, "subtype": a.subtype,
            "balances": {"current": a.balance, "iso_currency_code": a.currency} if a.balance is not None
            else {"iso_currency_code": a.currency}})
        for r in rows:
            db.upsert_transaction(conn, r)
        conn.execute("UPDATE items SET last_synced_at = datetime('now'), last_error = NULL WHERE item_id = ?", (item_id,))
    ids = {r["transaction_id"] for r in rows}
    dates = sorted(r["date"] for r in rows)
    return {"account": a.name, "institution": inst, "rows": len(rows), "added": len(ids - existing),
            "updated": len(ids & existing), "first_date": dates[0] if dates else None,
            "last_date": dates[-1] if dates else None}
