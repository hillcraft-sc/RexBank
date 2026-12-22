"""Apple Wallet accounts (Apple Card, Apple Cash, Savings) sent by the iPhone app, which reads them on the phone
through Apple's FinanceKit after the person allows it. The server never talks to Apple: it only receives what the
app sends, stores it like any other imported account (a `manual-wallet-*` item the bank sync skips) and keeps
it up to date as the app sends changes.

Payload (see docs/api.md):
  {"replace_pending": true (optional, on the first part of a full sync), "accounts": [{"id", "name", "institution", "kind": "credit"|"checking"|"savings", "currency", "balance"}],
   "transactions": [{"id", "account", "date", "name", "merchant", "amount", "direction": "out"|"in", "pending", "mcc"}],
   "deleted": [{"account", "id"}]}
`amount` is never negative; `direction` says whether money left the account holder ("out": a purchase, a fee) or came
in ("in": a payment, a refund, a deposit). `balance` is what the person sees: money held, or for a card the amount owed."""

import math
import re

import db
from sources import base

SOURCE = "wallet"
MAX_ACCOUNTS = 20
MAX_TXNS = 20000
KINDS = {"credit": ("credit", "credit card"), "checking": ("depository", "checking"), "savings": ("depository", "savings")}
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

# Merchant category codes (ISO 18245) a card network puts on a purchase, to the app's categories. Ranges are inclusive.
_MCC = [
    ((5411, 5411), "FOOD_AND_DRINK", "FOOD_AND_DRINK_GROCERIES"), ((5422, 5499), "FOOD_AND_DRINK", "FOOD_AND_DRINK_GROCERIES"),
    ((5812, 5814), "FOOD_AND_DRINK", "FOOD_AND_DRINK_RESTAURANT"), ((5921, 5921), "FOOD_AND_DRINK", "FOOD_AND_DRINK_BEER_WINE_AND_LIQUOR"),
    ((5541, 5542), "TRANSPORTATION", "TRANSPORTATION_GAS"), ((4111, 4131), "TRANSPORTATION", "TRANSPORTATION_PUBLIC_TRANSIT"),
    ((4121, 4121), "TRANSPORTATION", "TRANSPORTATION_TAXIS_AND_RIDE_SHARES"), ((7523, 7523), "TRANSPORTATION", "TRANSPORTATION_PARKING"),
    ((3000, 3299), "TRAVEL", "TRAVEL_FLIGHTS"), ((3500, 3999), "TRAVEL", "TRAVEL_LODGING"), ((7011, 7011), "TRAVEL", "TRAVEL_LODGING"),
    ((4511, 4511), "TRAVEL", "TRAVEL_FLIGHTS"), ((7512, 7519), "TRAVEL", "TRAVEL_RENTAL_CARS"),
    ((5912, 5912), "MEDICAL", "MEDICAL_PHARMACIES_AND_SUPPLEMENTS"), ((8011, 8099), "MEDICAL", "MEDICAL_OTHER_MEDICAL"),
    ((4812, 4814), "RENT_AND_UTILITIES", "RENT_AND_UTILITIES_TELEPHONE"), ((4899, 4899), "RENT_AND_UTILITIES", "RENT_AND_UTILITIES_INTERNET_AND_CABLE"),
    ((4900, 4900), "RENT_AND_UTILITIES", "RENT_AND_UTILITIES_GAS_AND_ELECTRICITY"),
    ((6300, 6399), "GENERAL_SERVICES", "GENERAL_SERVICES_INSURANCE"), ((7832, 7841), "ENTERTAINMENT", "ENTERTAINMENT_TV_AND_MOVIES"),
    ((7991, 7999), "ENTERTAINMENT", "ENTERTAINMENT_OTHER_ENTERTAINMENT"), ((7941, 7941), "ENTERTAINMENT", "ENTERTAINMENT_SPORTING_EVENTS_AMUSEMENT_PARKS_AND_MUSEUMS"),
    ((7997, 7997), "PERSONAL_CARE", "PERSONAL_CARE_GYMS_AND_FITNESS_CENTERS"), ((7230, 7299), "PERSONAL_CARE", "PERSONAL_CARE_HAIR_AND_BEAUTY"),
    ((5300, 5399), "GENERAL_MERCHANDISE", "GENERAL_MERCHANDISE_SUPERSTORES"), ((5600, 5699), "GENERAL_MERCHANDISE", "GENERAL_MERCHANDISE_CLOTHING_AND_ACCESSORIES"),
    ((5200, 5251), "HOME_IMPROVEMENT", "HOME_IMPROVEMENT_HARDWARE"), ((5712, 5719), "HOME_IMPROVEMENT", "HOME_IMPROVEMENT_FURNITURE"),
    ((5731, 5734), "GENERAL_MERCHANDISE", "GENERAL_MERCHANDISE_ELECTRONICS"), ((5942, 5947), "GENERAL_MERCHANDISE", "GENERAL_MERCHANDISE_BOOKSTORES_AND_NEWSSTANDS"),
]


class WalletError(ValueError):
    """A payload the server won't take. The message is safe to show."""


def category_for(mcc) -> tuple[str, str] | None:
    try:
        code = int(mcc)
    except (TypeError, ValueError):
        return None
    for (lo, hi), primary, detailed in _MCC:
        if lo <= code <= hi:
            return primary, detailed
    return None


def _text(v, n) -> str:
    return " ".join(str(v or "").split())[:n]


def _money(v, what) -> float:
    try:
        x = float(v)
    except (TypeError, ValueError):
        raise WalletError(f"{what} should be a number.")
    if not math.isfinite(x) or abs(x) > 1e10:
        raise WalletError(f"{what} should be a number.")
    return x


def _accounts(body) -> dict[str, dict]:
    raw = body.get("accounts")
    if not isinstance(raw, list) or not raw or len(raw) > MAX_ACCOUNTS:
        raise WalletError("Send between one and %d accounts." % MAX_ACCOUNTS)
    out = {}
    for a in raw:
        if not isinstance(a, dict):
            raise WalletError("An account is not in the expected shape.")
        key = _text(a.get("id"), 80)
        kind = a.get("kind")
        if not key or kind not in KINDS:
            raise WalletError("Each account needs an id and a kind (credit, checking or savings).")
        out[key] = {"key": key, "name": _text(a.get("name"), 60) or "Apple account", "institution": _text(a.get("institution"), 60) or "Apple Wallet",
                    "kind": kind, "currency": (_text(a.get("currency"), 3) or "USD").upper(),
                    "balance": None if a.get("balance") is None else _money(a.get("balance"), "A balance")}
    return out


def account_id_for(account: dict) -> str:
    inst = " ".join(account["institution"].split())
    return f"{base.MANUAL_PREFIX}{SOURCE}-{base.slug(inst)}-{base.slug(account['key'])}"


def sync(conn, body: dict, owner: str | None = None) -> dict:
    """Store what the app sent. Safe to repeat: rows keep the id Apple gave them, so a second sync updates, never duplicates."""
    if not isinstance(body, dict):
        raise WalletError("Nothing to save.")
    accounts = _accounts(body)
    owner = " ".join(str(owner or "").split()).title()[:30] or None
    replace_pending = body.get("replace_pending") is True   # the first part of a full sync: pending rows Apple dropped go away
    raw = body.get("transactions") or []
    deleted = body.get("deleted") or []
    if not isinstance(raw, list) or not isinstance(deleted, list) or len(raw) > MAX_TXNS or len(deleted) > MAX_TXNS:
        raise WalletError("That is more than one sync can hold. The app sends it in smaller parts.")
    by_account: dict[str, list[dict]] = {k: [] for k in accounts}
    for t in raw:
        if not isinstance(t, dict) or t.get("account") not in accounts:
            raise WalletError("A transaction names an account that wasn't sent.")
        tid = _text(t.get("id"), 80)
        if not tid or not _DATE.match(str(t.get("date") or "")):
            raise WalletError("Each transaction needs an id and a date (YYYY-MM-DD).")
        if t.get("direction") not in ("out", "in"):
            raise WalletError("Each transaction needs a direction, out or in.")
        amount = _money(t.get("amount"), "An amount")
        if amount < 0:
            raise WalletError("Amounts are sent without a sign; the direction says which way.")
        cat = category_for(t.get("mcc"))
        row = {"date": t["date"], "name": _text(t.get("name") or t.get("merchant"), 120) or "Apple Wallet transaction",
               "merchant_name": _text(t.get("merchant"), 120) or None,
               "amount": amount if t["direction"] == "out" else -amount, "fitid": tid, "pending": bool(t.get("pending")),
               "account_owner": owner}
        if cat and t["direction"] == "out":
            row["category_primary"], row["category_detailed"] = cat
        by_account[t["account"]].append(row)

    results, added, updated = [], 0, 0
    for key, a in accounts.items():
        typ, sub = KINDS[a["kind"]]
        shown = f"{a['name']} ({owner})" if owner else a["name"]   # two people's "Apple Card" must be told apart
        stmt = base.Statement(institution=a["institution"], account=base.Account(
            key=key, name=shown, type=typ, subtype=sub, currency=a["currency"], balance=a["balance"]), txns=by_account[key])
        r = base.store(conn, stmt, SOURCE, allow_empty=True, replace_pending=replace_pending)
        added += r["added"]; updated += r["updated"]
        if owner:   # the account is that person's, which also drives "who spent it" for rows with no card member
            with conn:
                conn.execute("""INSERT INTO account_users (account_id, used_by, updated_by) VALUES (?, ?, 'wallet')
                                ON CONFLICT(account_id) DO UPDATE SET used_by = excluded.used_by,
                                updated_by = excluded.updated_by, updated_at = datetime('now')""",
                             (account_id_for(a), owner))
        results.append({"account": a["name"], "rows": r["rows"]})
    removed = 0
    for d in deleted:
        if not isinstance(d, dict) or d.get("account") not in accounts:
            continue
        acct_id = account_id_for(accounts[d["account"]])
        tid = base.txn_id(SOURCE, acct_id, {"fitid": _text(d.get("id"), 80)}, 1)
        with conn:
            removed += conn.execute("DELETE FROM transactions WHERE transaction_id = ? AND account_id = ?", (tid, acct_id)).rowcount
    return {"accounts": results, "added": added, "updated": updated, "removed": removed}


def remove(conn, body: dict) -> int:
    """Forget the accounts one phone sent (named by the ids it used), with their transactions, and the Wallet
    "bank" itself once none of its accounts are left. Another phone's accounts are never touched. Returns how many
    accounts were removed."""
    raw = body.get("accounts") if isinstance(body, dict) else None
    if not isinstance(raw, list) or not raw or len(raw) > MAX_ACCOUNTS:
        raise WalletError("Say which accounts to remove.")
    ids, items = [], set()
    for a in raw:
        if not isinstance(a, dict) or not _text(a.get("id"), 80):
            raise WalletError("Say which accounts to remove.")
        acct = {"key": _text(a.get("id"), 80), "institution": _text(a.get("institution"), 60) or "Apple Wallet"}
        ids.append(account_id_for(acct))
        items.add(f"{base.MANUAL_PREFIX}{SOURCE}-{base.slug(' '.join(acct['institution'].split()))}")
    removed = 0
    with conn:
        for acct_id in ids:
            if not conn.execute("SELECT 1 FROM accounts WHERE account_id = ?", (acct_id,)).fetchone():
                continue
            conn.execute("DELETE FROM txn_splits WHERE transaction_id IN (SELECT transaction_id FROM transactions WHERE account_id = ?)", (acct_id,))
            conn.execute("DELETE FROM account_users WHERE account_id = ?", (acct_id,))
            conn.execute("DELETE FROM transactions WHERE account_id = ?", (acct_id,))
            conn.execute("DELETE FROM credit_liabilities WHERE account_id = ?", (acct_id,))
            conn.execute("DELETE FROM accounts WHERE account_id = ?", (acct_id,))
            removed += 1
        for item in items:
            if not conn.execute("SELECT 1 FROM accounts WHERE item_id = ?", (item,)).fetchone():
                conn.execute("DELETE FROM items WHERE item_id = ?", (item,))
    return removed
