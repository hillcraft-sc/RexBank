"""Yearly and other non-monthly bills, and one-off costs: set a little aside every month.

Bills that come once or twice a year (insurance, registrations, memberships, property tax)
are easy to forget until they land. Each one gets a monthly share (its amount divided by how
many months apart it comes), the shares add up to the month plan's "Yearly bills" line, and
the month a bill is paid its charge comes out of that line instead of a bucket. Reminders
name the bill that is coming up.

Why: reminders that named a specific upcoming expense raised saving about 16% where generic
ones did nothing (Karlan, McConnell, Mullainathan & Zinman, Management Science 2016), and
people underestimate one-off costs because they treat each as unique; seeing them as one set
helps (Sussman & Alter, Journal of Consumer Research 2012).

Two sources, both derived on read: yearly charges the app finds on its own
(`insights.detect_recurring`, freq "Yearly"), which the household can hide, and bills the
household adds (name, amount, how often, next due date). An added bill is matched to its
charges by name and a similar amount, so a payment moves its next due date on.
"""

import calendar
from datetime import date, timedelta

import classify
import insights

EVERY = (3, 6, 12, 24)          # months between payments the household can pick
MATCH_BEFORE, MATCH_AFTER = 60, 30   # a charge this many days before/after a due date pays it


class YearlyError(ValueError):
    """Bad input. The message is safe to show."""


def _name(t) -> str:
    return t.get("custom_name") or classify.original_name(t)


def add_months(d: date, n: int) -> date:
    y, m = divmod(d.month - 1 + n, 12)
    y, m = d.year + y, m + 1
    return d.replace(year=y, month=m, day=min(d.day, calendar.monthrange(y, m)[1]))


def _months_between(a: date, b: date) -> int:
    """Whole months from a to b, at least 1 (a bill due this month still needs this month's share)."""
    return max(1, (b.year - a.year) * 12 + b.month - a.month)


def _whole_id(t) -> str:
    return t.get("split_of") or t["transaction_id"]


def _spend_charges(txns):
    return [t for t in classify.collapse_splits(txns) if t["flow"] == "spend" and t["amount"] > 0 and not t["pending"]]


def _manual_paid(bill: dict, charges, today: date) -> tuple[list[dict], date]:
    """The charges that paid an added bill, and its next unpaid due date."""
    match = (bill["match"] or bill["name"]).lower()
    amt = bill["amount"]
    mine = [t for t in charges if match in _name(t).lower() and amt * 0.5 <= t["amount"] <= amt * 1.5]
    anchor = date.fromisoformat(bill["next_due"])
    step = bill["every_months"]
    # Walk the due dates back to about two years ago, then forward to the first unpaid one.
    d = anchor
    while d > today - timedelta(days=760):
        d = add_months(d, -step)
    paid = []
    while True:
        hit = [t for t in mine if d - timedelta(days=MATCH_BEFORE) <= date.fromisoformat(t["date"]) <= d + timedelta(days=MATCH_AFTER)]
        if hit:
            paid.extend(hit)
        elif d >= today - timedelta(days=MATCH_AFTER):
            return paid, d
        d = add_months(d, step)
        if d > today + timedelta(days=366 * 3):   # can't happen with a sane anchor; stop anyway
            return paid, d


def bills(conn, txns, today: date | None = None) -> list[dict]:
    """Every non-monthly bill: found and added, hidden ones left out, soonest first.

    Each has: id (added ones), name, amount, every_months, next_due, months_away, per_month,
    detected, and paid_ids (the charges that paid it, so the month plan can take them out of
    the buckets)."""
    today = today or date.today()
    rows = [dict(r) for r in conn.execute("SELECT * FROM yearly_bills ORDER BY id")]
    hidden = {r["name"].lower() for r in rows if r["detected"]}
    out = []
    for r in insights.detect_recurring(txns, today, _name, with_ids=True):
        if r["freq"] != "Yearly" or r["name"].lower() in hidden:
            continue
        nxt = add_months(date.fromisoformat(r["last_date"]), 12)
        out.append({"id": None, "name": r["name"], "amount": r["last_amount"], "every_months": 12, "next_due": nxt,
                    "detected": True, "group": r["group"], "paid_ids": r["ids"]})
    charges = _spend_charges(txns)
    for r in rows:
        if r["detected"]:
            continue
        paid, nxt = _manual_paid(r, charges, today)
        out.append({"id": r["id"], "name": r["name"], "amount": r["amount"], "every_months": r["every_months"],
                    "next_due": nxt, "detected": False, "match": r["match"], "group": None,
                    "paid_ids": [_whole_id(t) for t in paid]})
    for b in out:
        b["per_month"] = round(b["amount"] / b["every_months"], 2)
        b["months_away"] = _months_between(today, b["next_due"]) if b["next_due"] >= today else 0
        b["next_due"] = b["next_due"].isoformat()
    out.sort(key=lambda b: (b["next_due"], b["name"].lower()))
    return out


def hidden(conn) -> list[str]:
    """Found yearly charges the household said aren't bills to plan for."""
    return [r["name"] for r in conn.execute("SELECT name FROM yearly_bills WHERE detected = 1 ORDER BY name COLLATE NOCASE")]


def paid_ids(conn, txns, today: date | None = None) -> set[str]:
    """Ids of every charge that paid a non-monthly bill (whole-transaction ids)."""
    return {i for b in bills(conn, txns, today) for i in b["paid_ids"]}


def set_aside(bill_list) -> float:
    """What to put aside each month: the bills' monthly shares, rounded up to a whole amount."""
    total = sum(b["per_month"] for b in bill_list)
    return float(-(-total // 1)) if total else 0.0


def one_offs(txns, bmap, extra_bucket: str, skip_ids: set, today: date | None = None) -> dict:
    """The last 12 full months of one-off costs (the Extra bucket), seen as one set."""
    today = today or date.today()
    months = set(insights.full_months_back(12, today))
    items = [t for t in txns   # parts of a split count in their own bucket
             if t["flow"] == "spend" and t["date"][:7] in months and bmap.get(t["group"]) == extra_bucket
             and _whole_id(t) not in skip_ids]
    total = round(sum(t["amount"] for t in items), 2)
    top = sorted((t for t in items if t["amount"] > 0), key=lambda t: -t["amount"])[:5]
    return {"total": total, "per_month": round(total / 12, 2), "months": len(months),
            "top": [{"name": _name(t), "amount": round(t["amount"], 2), "date": t["date"]} for t in top]}


# --- the household's own bills ----------------------------------------------------------------------------

def save_bill(conn, body: dict, who: str | None) -> None:
    name = " ".join(str(body.get("name") or "").split())[:60]
    if not name:
        raise YearlyError("Give the bill a name, like Car insurance.")
    try:
        amount = round(float(body.get("amount")), 2)
    except (TypeError, ValueError):
        raise YearlyError("Enter the bill's amount.") from None
    if not 1 <= amount <= 1_000_000:
        raise YearlyError("The amount should be between 1 and 1,000,000.")
    every = body.get("every_months")
    if every not in EVERY:
        raise YearlyError("Pick how often it comes: every 3, 6, 12 or 24 months.")
    try:
        due = date.fromisoformat(str(body.get("next_due") or ""))
    except ValueError:
        raise YearlyError("Enter the next due date.") from None
    if abs((due - date.today()).days) > 366 * 2:
        raise YearlyError("The next due date should be within two years of today.")
    match = " ".join(str(body.get("match") or "").split())[:60] or None
    bid = body.get("id")
    with conn:
        if bid is not None:
            n = conn.execute("UPDATE yearly_bills SET name = ?, amount = ?, every_months = ?, next_due = ?, match = ? "
                             "WHERE id = ? AND detected = 0", (name, amount, every, due.isoformat(), match, bid)).rowcount
            if not n:
                raise YearlyError("That bill no longer exists. Reload and try again.")
        else:
            if conn.execute("SELECT COUNT(*) FROM yearly_bills WHERE detected = 0").fetchone()[0] >= 100:
                raise YearlyError("That's the most bills the plan can hold (100).")
            conn.execute("INSERT INTO yearly_bills (name, amount, every_months, next_due, match, detected, created_by) "
                         "VALUES (?, ?, ?, ?, ?, 0, ?)", (name, amount, every, due.isoformat(), match, who))


def delete_bill(conn, bill_id) -> bool:
    with conn:
        return conn.execute("DELETE FROM yearly_bills WHERE id = ? AND detected = 0", (bill_id,)).rowcount > 0


def hide_found(conn, name: str, hide: bool, who: str | None) -> None:
    """Leave a found yearly charge out of the plan (or bring it back)."""
    name = " ".join(str(name or "").split())[:120]
    if not name:
        raise YearlyError("Which charge?")
    with conn:
        conn.execute("DELETE FROM yearly_bills WHERE detected = 1 AND lower(name) = lower(?)", (name,))
        if hide:
            conn.execute("INSERT INTO yearly_bills (name, detected, every_months, created_by) VALUES (?, 1, 12, ?)", (name, who))
