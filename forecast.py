"""Checking balance forecast for the next few weeks.

Starts from main checking's balance and applies, day by day:
  - paychecks: income streams into checking with a regular cadence
  - recurring bills paid from checking (mortgage, loans, utilities...)
  - subscriptions from the hand-kept list that the bank shows charging checking (renewal date, else last charge + cycle);
    they replace a bill of the same name that was guessed from the bank, and a cancelled one that stopped is dropped
  - card autopays from checking: each linked card's statement balance, on the
    day of the month it's usually paid
  - everyday spending from checking: the recent daily average of everything
    else (spread evenly, since its timing isn't predictable)
Everything is an estimate; the result lists its assumptions.
"""

import datetime
import os
import statistics
from collections import defaultdict

import classify
import insights
import settings
import subscriptions

HORIZON_DAYS = int(os.environ.get("FORECAST_DAYS", "35"))
THRESHOLD = float(os.environ.get("LOW_BALANCE_THRESHOLD", "500"))
LOOKBACK_DAYS = 120


def _name(t) -> str:
    return t.get("custom_name") or classify.original_name(t)


def _add_months(d: datetime.date, n: int) -> datetime.date:
    y, m = d.year + (d.month - 1 + n) // 12, (d.month - 1 + n) % 12 + 1
    for day in (d.day, 30, 29, 28):
        try:
            return datetime.date(y, m, day)
        except ValueError:
            continue


def _paychecks(rows, checking_id, today, end):
    since = today - datetime.timedelta(days=LOOKBACK_DAYS)
    streams = defaultdict(list)
    for t in rows:
        if (t["account_id"] == checking_id and t["flow"] == "income" and not t["pending"]
                and datetime.date.fromisoformat(t["date"]) >= since):
            streams[_name(t)].append(t)
    events = []
    for name, ts in streams.items():
        if len(ts) < 3:
            continue
        dates = sorted(datetime.date.fromisoformat(t["date"]) for t in ts)
        gaps = [(b - a).days for a, b in zip(dates, dates[1:]) if (b - a).days > 2]
        if not gaps:
            continue
        cadence = statistics.median(gaps)
        if cadence > 35 or (today - dates[-1]).days > cadence * 2 + 7:  # irregular or stopped
            continue
        amount = statistics.median(-t["amount"] for t in sorted(ts, key=lambda t: t["date"])[-4:])
        nxt = dates[-1] + datetime.timedelta(days=round(cadence))
        while nxt <= end:
            if nxt > today:
                events.append({"date": nxt, "name": name, "amount": round(amount, 2), "kind": "paycheck"})
            nxt += datetime.timedelta(days=round(cadence))
    return events


def _bills(rows, checking_id, today, end):
    events, names = [], set()
    for r in insights.detect_recurring(rows, today, _name):
        if r["account_id"] != checking_id or r["status"] == "stopped?":
            continue
        names.add(r["name"])
        last = datetime.date.fromisoformat(r["last_date"])
        step = 1 if r["freq"] == "Monthly" else 12
        nxt = _add_months(last, step)
        while nxt <= end:
            if nxt > today:
                events.append({"date": nxt, "name": r["name"], "amount": -r["typical"], "kind": "bill"})
            nxt = _add_months(nxt, step)
    return events, names


def _card_autopays(conn, rows, checking_id, today, end):
    cards = {r["account_id"]: dict(r) for r in conn.execute(
        """SELECT a.account_id, a.name, a.mask, a.balance_current, i.institution_name,
                  c.last_statement_balance, c.last_statement_date
           FROM accounts a JOIN items i USING (item_id) LEFT JOIN credit_liabilities c USING (account_id)
           WHERE a.type = 'credit'""")}
    since = (today - datetime.timedelta(days=LOOKBACK_DAYS)).isoformat()
    paid = defaultdict(list)  # card -> (date, amount) of checking payments that paired with it
    for t in rows:
        if (t["account_id"] == checking_id and t["flow"] == "internal" and t["amount"] > 0
                and t.get("pair_account") in cards and t["date"] >= since):
            paid[t["pair_account"]].append((datetime.date.fromisoformat(t["date"]), t["amount"]))
    events, skipped, extra_daily = [], [], 0.0
    for card_id, payments in paid.items():
        card = cards[card_id]
        label = f"{card['institution_name']} {card['name']} payment"
        dates = [d for d, _ in payments]
        if len(dates) < 2:
            continue
        if len(dates) > 6:  # paid several times a month: spread its recent rate evenly instead
            recent = [a for d, a in payments if (today - d).days <= 90]
            extra_daily += sum(recent) / 90
            skipped.append(label)
            continue
        day = round(statistics.median(d.day for d in dates))
        last_paid = max(dates)
        stmt = card["last_statement_balance"]
        nxt = _add_months(datetime.date(today.year, today.month, 1), 0).replace(day=min(day, 28))
        if nxt <= today or (last_paid.year, last_paid.month) == (nxt.year, nxt.month):
            nxt = _add_months(nxt, 1)
        first = True
        while nxt <= end:
            # The first upcoming payment is the closed statement; later ones are estimated
            # from the current balance (what's been charged since).
            amount = (stmt if first and stmt else card["balance_current"]) or 0
            if amount > 0:
                events.append({"date": nxt, "name": label, "amount": -round(amount, 2), "kind": "card",
                               "estimate": not first})
            first = False
            nxt = _add_months(nxt, 1)
    return events, skipped, extra_daily


def build(conn, today: datetime.date | None = None) -> dict | None:
    today = today or datetime.date.today()
    end = today + datetime.timedelta(days=HORIZON_DAYS)
    threshold = settings.low_balance(conn, THRESHOLD)  # a value saved on the Settings page wins over the environment
    checking = insights.primary_checking(conn)
    if not checking:
        return None
    rows = classify.classify(conn)
    start = checking["balance_available"] if checking["balance_available"] is not None else checking["balance_current"]
    if start is None:  # e.g. a CSV import with no balance: nothing to project from
        return None
    paychecks = _paychecks(rows, checking["account_id"], today, end)
    bills, bill_names = _bills(rows, checking["account_id"], today, end)
    cards, skipped, card_daily = _card_autopays(conn, rows, checking["account_id"], today, end)
    # The hand-kept subscriptions list wins over what the forecast guessed from the bank: a listed entry sets
    # its own dates and amount, and a cancelled one that stopped is dropped.
    subs, decided = subscriptions.expected_charges(conn, rows, checking["account_id"], today, end)
    bills = [b for b in bills if not any(n in b["name"].lower() or b["name"].lower() in n for n in decided)]

    # Everyday spending from checking: the last 90 days of spending that isn't a
    # recurring bill, averaged per day.
    since = (today - datetime.timedelta(days=90)).isoformat()
    other = sum(t["amount"] for t in rows if t["account_id"] == checking["account_id"] and t["flow"] == "spend"
                and not t["pending"] and t["date"] >= since and _name(t) not in bill_names
                and not any(n in _name(t).lower() for n in decided))
    daily = max(0.0, other / 90) + card_daily

    events = sorted(paychecks + bills + subs + cards, key=lambda e: e["date"])
    by_day = defaultdict(list)
    for e in events:
        by_day[e["date"]].append(e)
    bal, days = start, []
    for i in range(1, HORIZON_DAYS + 1):
        d = today + datetime.timedelta(days=i)
        bal += sum(e["amount"] for e in by_day[d]) - daily
        for e in by_day[d]:
            e["balance_after"] = round(bal, 2)
        days.append({"date": d.isoformat(), "balance": round(bal, 2)})
    low = min(days, key=lambda x: x["balance"]) if days else None
    return {
        "as_of": today.isoformat(), "account": f"{checking['institution_name']} {checking['name']} ··{checking['mask'] or ''}",
        "start_balance": round(start, 2), "threshold": threshold, "horizon_days": HORIZON_DAYS,
        "daily_everyday_spending": round(daily, 2), "days": days, "low": low,
        "below_threshold": bool(low and low["balance"] < threshold),
        "events": [{**e, "date": e["date"].isoformat()} for e in events],
        "assumptions": [
            "Paychecks repeat at their recent cadence and median amount.",
            "Recurring bills from checking repeat on the same day of the month at their typical amount.",
            "Subscriptions on your list that charge checking use their renewal date (or a cycle after the last charge) and the last amount charged; a cancelled one that stopped is left out.",
            "Card autopays: the next one is the last statement balance; later ones use the current card balance.",
            f"Other spending from checking averages {round(daily, 2)} dollars a day (last 90 days), spread evenly.",
        ] + ([f"Spread evenly instead of by date (paid several times a month): {', '.join(skipped)}."] if skipped else []),
    }
