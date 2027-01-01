"""Subscriptions and other services the household pays for, kept by hand and checked against the bank.

A subscription here is anything that bills on a schedule: a streaming service, a phone plan, a
newsletter, lawn care, a gym. The household types each one in (what it is, who bills it, which email
it was bought with, when it started and renews or ends). The bank data is then used to check the
list, never to build it:

  - an entry is matched to charges by name (or the text the household saved) and a similar amount,
    and reads "Seen", "Not seen lately", "Price changed" or "Not in your bank data";
  - a cancelled or ended entry that still charges is flagged;
  - recurring charges the bank shows that the list lacks are offered, ready to add.

Nothing about a match is stored: it is derived on read, so fixing a classification or adding an
account applies to all history. Cancelled entries stay as history; they are never deleted.

Reminders ask, every few months, whether each one is still used and needed (`due_for_review`), and
warn before a renewal or end date (`upcoming`). Both name the subscription and never an amount.
"""

import calendar
from datetime import date, timedelta
from urllib.parse import urlsplit

import classify
import insights

CADENCES = {"weekly": 7, "monthly": 30, "quarterly": 91, "yearly": 365}   # typical days between charges
PER_YEAR = {"weekly": 52, "monthly": 12, "quarterly": 4, "yearly": 1}
STATUSES = ("active", "paused", "cancelled")
REVIEW_MONTHS = (1, 3, 6, 12)
MAX_ENTRIES = 300
LATE_DAYS = 10   # a charge this long past its expected date reads "Not seen lately"


class SubscriptionError(ValueError):
    """Bad input. The message is safe to show."""


def _text(v, limit) -> str | None:
    v = " ".join(str(v or "").split())[:limit]
    return v or None


def _date(v, what) -> str | None:
    v = str(v or "").strip()
    if not v:
        return None
    try:
        return date.fromisoformat(v).isoformat()
    except ValueError:
        raise SubscriptionError(f"{what} should be a date like 2026-03-15.") from None


def add_months(d: date, n: int) -> date:
    y, m = divmod(d.month - 1 + n, 12)
    y, m = d.year + y, m + 1
    return d.replace(year=y, month=m, day=min(d.day, calendar.monthrange(y, m)[1]))


def _name(t) -> str:
    return t.get("custom_name") or classify.original_name(t)


# --- saving ------------------------------------------------------------------------------------

def save(conn, body: dict, who: str | None) -> int:
    name = _text(body.get("name"), 60)
    if not name or len(name) < 2:
        raise SubscriptionError("Give it a name, like Netflix or Lawn care.")
    amount = body.get("amount")
    if amount in (None, ""):
        amount = None
    else:
        try:
            amount = round(float(amount), 2)
        except (TypeError, ValueError):
            raise SubscriptionError("Enter the amount as a number, or leave it empty.") from None
        if not 0 <= amount <= 1_000_000:
            raise SubscriptionError("The amount should be between 0 and 1,000,000.")
    cadence = body.get("cadence") or "monthly"
    if cadence not in CADENCES:
        raise SubscriptionError("Pick how often it bills: weekly, monthly, quarterly or yearly.")
    status = body.get("status") or "active"
    if status not in STATUSES:
        raise SubscriptionError("Status is active, paused or cancelled.")
    months = body.get("review_months", 6)
    if months not in REVIEW_MONTHS:
        raise SubscriptionError("Review it every 1, 3, 6 or 12 months.")
    url = _text(body.get("url"), 300)
    if url:
        parts = urlsplit(url)
        if parts.scheme != "https" or not parts.hostname or parts.username or parts.password:
            raise SubscriptionError("The link must be a web address starting with https://.")
    started, ends, renews = (_date(body.get("started_on"), "Start date"), _date(body.get("ends_on"), "End date"),
                             _date(body.get("renews_on"), "Renewal date"))
    if started and ends and ends < started:
        raise SubscriptionError("The end date is before the start date.")
    row = (name, _text(body.get("description"), 300), _text(body.get("category"), 40), amount, cadence,
           _text(body.get("email_used"), 120), _text(body.get("purchased_from"), 60), url,
           started, ends, renews, 1 if body.get("auto_renews", True) else 0, status,
           _text(body.get("notes"), 1000), _text(body.get("match"), 60), months)
    sid = body.get("id")
    with conn:
        if sid is not None:
            classify._remember(conn, f"Changed the subscription {name}", who, subs=[int(sid)])
            n = conn.execute(
                "UPDATE subscriptions SET name=?, description=?, category=?, amount=?, cadence=?, email_used=?, purchased_from=?, "
                "url=?, started_on=?, ends_on=?, renews_on=?, auto_renews=?, status=?, notes=?, match=?, review_months=? WHERE id=?",
                (*row, sid)).rowcount
            if not n:
                raise SubscriptionError("That entry no longer exists. Reload and try again.")
            return int(sid)
        if conn.execute("SELECT COUNT(*) FROM subscriptions").fetchone()[0] >= MAX_ENTRIES:
            raise SubscriptionError(f"That's the most entries the list can hold ({MAX_ENTRIES}).")
        nxt = conn.execute("SELECT COALESCE(MAX(id), 0) + 1 FROM subscriptions").fetchone()[0]   # the id the insert below gets
        classify._remember(conn, f"Added the subscription {name}", who, subs=[nxt])
        cur = conn.execute(
            "INSERT INTO subscriptions (name, description, category, amount, cadence, email_used, purchased_from, url, started_on, "
            "ends_on, renews_on, auto_renews, status, notes, match, review_months, created_by) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (*row, who))
        return cur.lastrowid


def set_status(conn, sub_id, status: str, today: date | None = None, who: str | None = None) -> None:
    """Cancel, pause or resume. Cancelling with no end date records today as the end."""
    if status not in STATUSES:
        raise SubscriptionError("Status is active, paused or cancelled.")
    today = today or date.today()
    with conn:
        row = conn.execute("SELECT name FROM subscriptions WHERE id = ?", (sub_id,)).fetchone()
        if row:
            classify._remember(conn, f"{ {'active': 'Resumed', 'paused': 'Paused', 'cancelled': 'Cancelled'}[status] } the subscription {row['name']}", who, subs=[int(sub_id)])
        n = conn.execute("UPDATE subscriptions SET status = ?, ends_on = CASE WHEN ? = 'cancelled' AND ends_on IS NULL "
                         "THEN ? ELSE ends_on END WHERE id = ?", (status, status, today.isoformat(), sub_id)).rowcount
    if not n:
        raise SubscriptionError("That entry no longer exists. Reload and try again.")


def mark_reviewed(conn, sub_id, today: date | None = None) -> None:
    """"Still using it": the review clock starts over."""
    today = today or date.today()
    with conn:
        n = conn.execute("UPDATE subscriptions SET last_reviewed_on = ? WHERE id = ?", (today.isoformat(), sub_id)).rowcount
    if not n:
        raise SubscriptionError("That entry no longer exists. Reload and try again.")


# --- reading and checking against the bank -----------------------------------------------------

def _charges(txns):
    return [t for t in classify.collapse_splits(txns) if t["flow"] == "spend" and t["amount"] > 0 and not t["pending"]]


def _matching(sub, charges) -> list[dict]:
    needle = (sub["match"] or sub["name"]).lower()
    mine = [t for t in charges if needle in _name(t).lower() or needle in (t.get("name") or "").lower()]
    if sub["amount"]:
        # A price change is allowed, so the band is wide; it only keeps a different charge from the same store out.
        mine = [t for t in mine if sub["amount"] * 0.5 <= t["amount"] <= sub["amount"] * 1.6]
    return sorted(mine, key=lambda t: t["date"])


def _check(sub, charges, today: date) -> dict:
    """What the bank says about one entry: state, last charge, expected next charge."""
    mine = _matching(sub, charges)
    last = mine[-1] if mine else None
    out = {"state": "unknown", "last_charge": None, "last_amount": None, "price_change": None, "next_expected": None}
    if last:
        out.update(last_charge=last["date"], last_amount=round(last["amount"], 2))
        gap = CADENCES[sub["cadence"]]
        nxt = date.fromisoformat(last["date"]) + timedelta(days=gap)
        out["next_expected"] = nxt.isoformat()
        out["state"] = "seen" if today <= nxt + timedelta(days=LATE_DAYS) else "not_seen"
        if sub["amount"] and abs(last["amount"] - sub["amount"]) > max(0.5, sub["amount"] * 0.03):
            out["price_change"] = round(last["amount"] - sub["amount"], 2)
    if sub["status"] == "cancelled":
        # A cancelled entry should have stopped: a charge after its end date is the thing to catch.
        end = sub["ends_on"] or sub["created_at"][:10]
        after = [t for t in mine if t["date"] > end]
        out["state"] = "still_charging" if after and (today - date.fromisoformat(after[-1]["date"])).days <= 62 else "ended"
        if out["state"] == "still_charging":
            out["last_charge"], out["last_amount"] = after[-1]["date"], round(after[-1]["amount"], 2)
    elif sub["status"] == "paused":
        out["state"] = "paused"
    return out


def _step(d: date, cadence: str) -> date:
    return d + timedelta(days=7) if cadence == "weekly" else add_months(d, {"monthly": 1, "quarterly": 3, "yearly": 12}[cadence])


def expected_charges(conn, txns, account_id, today: date, end: date) -> tuple[list[dict], list[str]]:
    """Charges the list says are coming from one account before `end`, for the cash forecast.

    Active entries with an amount whose past charges the bank shows on that account and that still look
    current. The next date is the entry's renewal date when it has one, else one cycle after its last
    charge, rolled forward by its cadence; an end date stops it. The amount is the last one charged.

    The household's list wins over the forecast's own guess: also returns the names (lowercase) of entries
    that decide the matter, so the caller drops a detected bill of the same name. That covers the ones
    forecast here and cancelled or paused ones that have really stopped charging.
    """
    charges = [t for t in _charges(txns) if t["account_id"] == account_id]
    events, decided = [], []
    for sub in (dict(r) for r in conn.execute("SELECT * FROM subscriptions")):
        mine = _matching(sub, charges)
        if not mine:
            continue
        state = _check(sub, charges, today)["state"]
        needle = (sub["match"] or sub["name"]).lower()
        if sub["status"] != "active":
            if state in ("ended", "paused"):
                decided.append(needle)
            continue
        if state != "seen" or not sub["amount"]:
            continue
        decided.append(needle)
        d = date.fromisoformat(sub["renews_on"]) if sub["renews_on"] else _step(date.fromisoformat(mine[-1]["date"]), sub["cadence"])
        amount = round(mine[-1]["amount"], 2)
        while d <= today:
            d = _step(d, sub["cadence"])
        while d <= end and not (sub["ends_on"] and d.isoformat() > sub["ends_on"]):
            events.append({"date": d, "name": sub["name"], "amount": -amount, "kind": "subscription"})
            d = _step(d, sub["cadence"])
    return events, decided


def per_year(sub) -> float:
    return round((sub["amount"] or 0) * PER_YEAR[sub["cadence"]], 2)


def next_review(sub) -> str | None:
    """When the household should next be asked whether it still needs this."""
    base = sub["last_reviewed_on"] or sub["started_on"] or sub["created_at"][:10]
    return add_months(date.fromisoformat(base), sub["review_months"]).isoformat()


def listing(conn, txns, today: date | None = None, display_name=None) -> dict:
    """The whole page: entries with their bank check, totals, and recurring charges not on the list."""
    today = today or date.today()
    charges = _charges(txns) if txns is not None else []
    rows = [dict(r) for r in conn.execute("SELECT * FROM subscriptions ORDER BY name COLLATE NOCASE")]
    entries = []
    for s in rows:
        c = _check(s, charges, today) if txns is not None else {"state": "unknown"}
        entries.append({**{k: s[k] for k in ("id", "name", "description", "category", "amount", "cadence", "email_used", "purchased_from",
                                              "url", "started_on", "ends_on", "renews_on", "status", "notes", "match", "review_months",
                                              "last_reviewed_on")},
                        "auto_renews": bool(s["auto_renews"]), "per_year": per_year(s), "next_review": next_review(s),
                        "review_due": s["status"] == "active" and next_review(s) <= today.isoformat(), **c})
    live = [e for e in entries if e["status"] == "active"]
    return {"entries": entries,
            "totals": {"active": len(live), "per_month": round(sum(e["per_year"] for e in live) / 12, 2),
                       "per_year": round(sum(e["per_year"] for e in live), 2)},
            "missing": missing(rows, txns, today, display_name) if txns is not None else []}


def missing(rows, txns, today: date, display_name=None) -> list[dict]:
    """Recurring charges the bank shows that no entry (active or not) covers, ready to add."""
    known = [(r["match"] or r["name"]).lower() for r in rows]
    out = []
    for r in insights.detect_recurring(txns, today, display_name or _name):
        if r["status"] == "stopped?" or r["group"] in (classify.DEBT_GROUPS | {"Utilities", "Unlinked card payments", "Transfers & P2P"}):
            continue
        low = r["name"].lower()
        if any(k in low or low in k for k in known):
            continue
        out.append({"name": r["name"], "amount": r["typical"], "cadence": "monthly" if r["freq"] == "Monthly" else "yearly",
                    "last_charge": r["last_date"], "started_on": r["first_date"]})
    return out


# --- reminders ---------------------------------------------------------------------------------

def due_for_review(conn, today: date) -> list[dict]:
    """Active entries whose review date has come, oldest first."""
    rows = [dict(r) for r in conn.execute("SELECT * FROM subscriptions WHERE status = 'active'")]
    due = [r for r in rows if next_review(r) <= today.isoformat()]
    due.sort(key=lambda r: next_review(r))
    return due


def upcoming(conn, today: date, days_before: int) -> list[dict]:
    """Active entries whose renewal or end date is exactly days_before away (one nudge each), with which date it is."""
    out = []
    for r in conn.execute("SELECT * FROM subscriptions WHERE status = 'active'"):
        r = dict(r)
        for field, kind in (("renews_on", "renews"), ("ends_on", "ends")):
            if r[field] and (date.fromisoformat(r[field]) - today).days == days_before:
                out.append({**r, "kind": kind, "on": r[field]})
    return out
