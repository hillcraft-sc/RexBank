"""Spending alerts: budgets, unusual charges, new subscriptions, price increases
and card due dates.

find(conn, txns) returns the alerts that apply right now; monitor.run_checks
sends each one once (keys + cool-downs in alerts_sent). Like the other alerts,
messages carry no dollar amounts: percentages and names only, and the
notification opens the dashboard for details.

Settings (environment):
  SMART_ALERTS        which kinds are on; default "budget,unusual,subscription,price,due,goal"
  UNUSUAL_CHARGE_MIN  never call a charge unusual below this many dollars (default 250)
"""

import os
import statistics
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta

import budgets
import classify
import insights

KINDS = {k.strip() for k in os.environ.get("SMART_ALERTS", "budget,unusual,subscription,price,due,goal").split(",")}
UNUSUAL_MIN = float(os.environ.get("UNUSUAL_CHARGE_MIN", "250"))
RECENT_DAYS = 3          # only charges dated this recently can be "unusual" (no alerts for old history)
NOT_UNUSUAL = classify.DEBT_GROUPS | {"Unlinked card payments", "Reimbursements"}
SUBSCRIPTION_SEEN = "recurring-seen"  # marker: existing recurring charges have been recorded


@dataclass
class Alert:
    key: str
    cooldown_hours: float
    title: str
    message: str
    priority: str = "default"
    tags: str = "moneybag"


def _name(t) -> str:
    return t.get("custom_name") or classify.original_name(t)


def _month_name(today: date) -> str:
    return today.strftime("%B")


def budget_alerts(conn, txns, today: date) -> list[Alert]:
    st = budgets.status(conn, txns, today)
    left = st["days_in_month"] - today.day
    out = []
    for b in st["budgets"]:
        when = f"with {left} day{'s' if left != 1 else ''} left" if left else "on the last day of the month"
        if b["state"] == "over":
            out.append(Alert(f"budget-{b['category']}-{st['month']}-over", 24 * 40,
                             f"Budget: {b['category']} is over for {_month_name(today)}",
                             f"{b['category']} spending is at {b['pct']:.0f}% of this month's budget {when}. "
                             "See the Spending tab.", tags="chart_with_upwards_trend"))
        elif b["state"] == "near":
            out.append(Alert(f"budget-{b['category']}-{st['month']}-near", 24 * 40,
                             f"Budget: {b['category']} is almost used up",
                             f"{b['category']} spending is at {b['pct']:.0f}% of this month's budget {when}.",
                             tags="chart_with_upwards_trend"))
    return out


def unusual_charges(txns, today: date) -> list[Alert]:
    since = (today - timedelta(days=RECENT_DAYS)).isoformat()
    year_ago = (today - timedelta(days=365)).isoformat()
    history = defaultdict(list)
    for t in txns:
        if t["flow"] == "spend" and t["amount"] > 0 and not t["pending"] and year_ago <= t["date"] < since:
            history[t["group"]].append(t)
    out = []
    for t in txns:
        if t["flow"] != "spend" or t["amount"] < UNUSUAL_MIN or t["date"] < since or t["group"] in NOT_UNUSUAL:
            continue
        past = history.get(t["group"], [])
        amounts = [p["amount"] for p in past]
        if len(amounts) >= 5:
            p90 = statistics.quantiles(amounts, n=10)[-1]
            if t["amount"] < 3 * p90:
                continue
            typical = statistics.median(amounts)
            how = f"about {t['amount'] / typical:.0f}× a typical {t['group']} charge" if typical > 0 else "much larger than usual"
        elif t["amount"] < 4 * UNUSUAL_MIN:
            continue  # little history in this category: only flag big ones
        else:
            how = f"a large charge in a category you rarely use ({t['group']})"
        name = _name(t)
        # Merchants you've paid a similar amount before (yearly insurance, tuition) aren't surprising.
        if any(_name(p) == name and p["amount"] >= t["amount"] * 0.75 for p in past):
            continue
        where = f" on {t['institution']}" if t.get("institution") else ""
        member = (t.get("account_owner") or "").split()
        who = f" ({member[0].title()}'s card)" if member and t["account_type"] == "credit" else ""
        out.append(Alert(f"unusual-{t['account_id']}-{name}-{round(t['amount'])}", 24 * 14,
                         f"Unusual charge: {name}",
                         f"{name}{where}{who} on {t['date']}{' (pending)' if t['pending'] else ''} is {how}. "
                         "If you don't recognize it, check with the card issuer.", priority="high", tags="mag"))
    return out


def recurring_alerts(conn, txns, today: date) -> tuple[list[Alert], list[str]]:
    """New subscriptions and fresh price increases. Also returns the keys of all
    current subscriptions so the first run can record them without alerting."""
    recurring = insights.detect_recurring(txns, today, _name)
    labels = {r["account_id"]: f"{r['institution_name']} {r['name']}" for r in conn.execute(
        "SELECT a.account_id, a.name, i.institution_name FROM accounts a JOIN items i USING (item_id)")}
    out, seen = [], []
    for r in recurring:
        if r["status"] == "stopped?" or r["group"] in classify.DEBT_GROUPS:
            continue
        # The bank's name, so renaming a merchant doesn't make it look new.
        key = f"recurring-{r['original_name'] or r['name']}-{r['account_id']}"
        seen.append(key)
        if "subscription" in KINDS:
            out.append(Alert(key, 24 * 365 * 10, f"New recurring charge: {r['name']}",
                             f"{r['name']} now looks like a {r['freq'].lower()} charge on "
                             f"{labels.get(r['account_id'], 'one of your accounts')}. If it's a subscription you "
                             "didn't mean to keep, now's the time to cancel.", tags="repeat"))
        prev, last = r.get("prev_amount"), r["last_amount"]
        recent = (today - date.fromisoformat(r["last_date"])).days <= 10
        if "price" in KINDS and prev and recent and last - prev >= max(1, prev * 0.03):
            out.append(Alert(f"price-{r['name']}-{r['account_id']}-{r['last_date']}", 24 * 60,
                             f"Price increase: {r['name']}",
                             f"The latest {r['name']} charge ({r['last_date']}) is {(last / prev - 1) * 100:.0f}% "
                             "higher than the one before. Providers often have cheaper plans or retention offers.",
                             tags="arrow_up"))
    return out, seen


def _room_in_checking(conn, today: date):
    """(lowest forecast checking balance minus the cushion, the date of that low), or None without a forecast."""
    import forecast
    try:
        fc = forecast.build(conn, today)
    except Exception:   # a forecast problem must never stop the due-date alert itself
        return None
    if not fc or not fc.get("low"):
        return None
    return fc["low"]["balance"] - fc["threshold"], fc["low"]["date"]


def due_dates(conn, txns, today: date) -> list[Alert]:
    """Card payments due within 3 days with no payment since the statement, unless
    the card looks like it's on autopay; overdue cards always.

    Before urging a full payment, the forecast is checked: payment reminders cut card late fees but raised
    overdraft fees, mostly for people already near zero (Medina, Review of Financial Studies 2021). If paying
    the whole statement from checking would take it below the cushion, the alert says so instead."""
    out = []
    room = None
    since = (today - timedelta(days=75)).isoformat()
    for c in conn.execute(
            """SELECT a.account_id, a.name, i.institution_name, c.next_payment_due_date, c.minimum_payment_amount,
                      c.last_statement_balance, c.last_statement_date, c.last_payment_date, c.is_overdue
               FROM credit_liabilities c JOIN accounts a USING (account_id) JOIN items i USING (item_id)"""):
        label = f"{c['institution_name']} {c['name']}"
        due = c["next_payment_due_date"]
        if c["is_overdue"]:
            out.append(Alert(f"overdue-{c['account_id']}-{due}", 24 * 3, f"Overdue: {label}",
                             f"{c['institution_name']} reports the {c['name']} payment as overdue. Pay at least the "
                             "minimum as soon as possible to avoid fees and credit damage.", priority="high", tags="warning"))
            continue
        stmt_balance = c["last_statement_balance"] or 0
        # Something is due: a minimum, or (cards that report no minimum, like pay-in-full cards) a statement balance.
        if not due or not ((c["minimum_payment_amount"] or 0) > 0 or stmt_balance > 0):
            continue
        days = (date.fromisoformat(due) - today).days
        if not 0 <= days <= 3:
            continue
        stmt = c["last_statement_date"]
        if not stmt:
            continue
        paid = [t for t in txns if t["account_id"] == c["account_id"] and t["flow"] == "internal" and t["amount"] < 0]
        if (c["last_payment_date"] or "") >= stmt or any(t["date"] >= stmt for t in paid):
            continue  # already paid this statement
        recent_days = [date.fromisoformat(t["date"]).day for t in paid if t["date"] >= since]
        if len(recent_days) >= 2 and max(recent_days) - min(recent_days) <= 3:
            continue  # paid on the same day each month: autopay
        when = "today" if days == 0 else "tomorrow" if days == 1 else f"in {days} days ({due})"
        if room is None:
            room = _room_in_checking(conn, today) or (None, None)
        spare, low_date = room
        if spare is not None and stmt_balance > spare:
            advice = (f"Paying the whole statement from checking would take it below your cushion (lowest around {low_date}). "
                      "Pay what checking can cover, at least the minimum, or move money from savings first so it doesn't overdraw.")
        else:
            advice = "Paying the full statement balance, not just the minimum, avoids interest."
        out.append(Alert(f"due-{c['account_id']}-{due}", 24 * 7, f"Card payment due: {label}",
                         f"The {label} payment is due {when} and no payment has posted since the last statement. " + advice,
                         tags="credit_card"))
    return out


def goal_alerts(conn, txns, today: date) -> list[Alert]:
    """A goal reached (once), or a monthly-payment goal that came up short last month."""
    import fin
    import goals
    advice = insights.build(conn, fin.display_name, today)
    out = []
    for g in goals.status(conn, txns, advice["essentials_per_month"], advice["loans"], today)["goals"]:
        if g["kind"] in ("save", "payoff") and g["state"] == "done":
            out.append(Alert(f"goal-{g['id']}-done", 24 * 365 * 10, f"Goal reached: {g['name']}",
                             ("Paid off. " if g["kind"] == "payoff" else "Target reached. ")
                             + "Nice work. See the Goals tab for what's next.", tags="tada"))
        elif g["kind"] == "payment" and g["state"] == "behind" and g["months"]:
            last = [m for m in g["months"] if m["month"] != insights.month_key(today)]
            if last:
                pct = last[-1]["paid"] / g["target"] * 100 if g["target"] else 0
                out.append(Alert(f"goal-{g['id']}-{last[-1]['month']}-short", 24 * 40, f"Goal: {g['name']}",
                                 f"Payments to {g['payee']} last month reached {pct:.0f}% of the monthly goal.",
                                 tags="dart"))
    return out


def find(conn, txns, today: date | None = None) -> tuple[list[Alert], list[str]]:
    """(alerts that apply now, subscription keys to record silently on the first run)."""
    today = today or date.today()
    alerts, seen = [], []
    if "budget" in KINDS:
        alerts += budget_alerts(conn, txns, today)
    if "unusual" in KINDS:
        alerts += unusual_charges(txns, today)
    if KINDS & {"subscription", "price"}:
        found, seen = recurring_alerts(conn, txns, today)
        alerts += found
    if "due" in KINDS:
        alerts += due_dates(conn, txns, today)
    if "goal" in KINDS:
        alerts += goal_alerts(conn, txns, today)
    return alerts, seen
