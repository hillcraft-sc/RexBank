"""Household goals and how they're going (Goals tab).

Three kinds:
  save     grow the balance of chosen accounts to a target amount, or to N months
           of essential costs (an emergency fund)
  payoff   bring chosen debts (cards, loans, the mortgage) down to zero
  payment  pay a payee at least an amount every month (e.g. the money freed up by
           a paid-off loan going to the next one)

Balances come from the accounts and manual loans (balances.current_positions);
pace comes from daily balance snapshots once there are 30+ days of them, and
until then from the accounts' own transactions (or the loan's payoff projection).
"""

import calendar
import datetime
import json
import re
from collections import defaultdict

import balances
import insights

KINDS = {"save": "Save up", "payoff": "Pay off", "payment": "Monthly payment"}
PACE_DAYS = 90


def list_goals(conn) -> list[dict]:
    rows = [dict(r) for r in conn.execute("SELECT * FROM goals ORDER BY sort, id")]
    for r in rows:
        r["accounts"] = json.loads(r["accounts"] or "[]")
    return rows


def _money(v) -> float | None:
    if v in (None, ""):
        return None
    return round(float(str(v).replace(",", "").replace("$", "")), 2)


def save(conn, body: dict, who: str | None) -> str | None:
    """Create or update a goal from the form. Returns an error message or None."""
    kind = body.get("kind")
    if kind not in KINDS:
        return "Pick a kind of goal."
    name = " ".join(str(body.get("name") or "").split())
    if not 1 <= len(name) <= 80:
        return "Give the goal a name (up to 80 characters)."
    try:
        target = _money(body.get("target"))
        months = float(body["target_months"]) if body.get("target_months") not in (None, "") else None
    except (TypeError, ValueError):
        return "Amounts must be numbers."
    target_date = body.get("target_date") or None
    if target_date:
        try:
            datetime.date.fromisoformat(target_date)
        except (TypeError, ValueError):
            return "The target date isn't a valid date."
    positions = {p["key"]: p for p in balances.current_positions(conn)}
    accounts = [a for a in (body.get("accounts") or []) if isinstance(a, str)]
    payee = " ".join(str(body.get("payee") or "").split())
    start_value = None
    start_date = None  # payment goals can start later (e.g. once another loan is paid off)
    if kind == "payment" and body.get("start_month"):
        try:
            start_date = datetime.date.fromisoformat(str(body["start_month"])[:7] + "-01").isoformat()
        except ValueError:
            return "The start month isn't valid."
    if kind == "save":
        accounts = [a for a in accounts if a in positions and positions[a]["kind"] == "asset"]
        if not accounts:
            return "Pick at least one account to save in."
        if months is not None:
            if not 0.5 <= months <= 36:
                return "Months of essentials can be from 0.5 to 36."
            target = None
        elif not target or target <= 0:
            return "Enter a target amount (or a number of months of essentials)."
    elif kind == "payoff":
        accounts = [a for a in accounts if a in positions and positions[a]["kind"] == "liability"]
        if not accounts:
            return "Pick at least one debt to pay off."
        target, months = 0.0, None
        start_value = round(sum(positions[a]["balance"] for a in accounts), 2)
    else:
        if not 2 <= len(payee) <= 60:
            return "Enter the payee as it appears on statements (e.g. ACME LOANS)."
        if not target or target <= 0:
            return "Enter the monthly amount."
        accounts, months = [], None
    person = " ".join(str(body.get("person") or "").split()) or None
    if person:
        import classify
        if person not in classify.household(conn):
            return "Pick someone in the household, or the household itself."
    goal_id = body.get("id")
    with conn:
        if goal_id:
            old = conn.execute("SELECT kind, start_value FROM goals WHERE id = ?", (goal_id,)).fetchone()
            if not old:
                return "That goal no longer exists."
            # Keep the starting balance of a payoff goal unless its debts changed.
            if kind == "payoff" and old["kind"] == "payoff" and old["start_value"]:
                prev = conn.execute("SELECT accounts FROM goals WHERE id = ?", (goal_id,)).fetchone()["accounts"]
                if sorted(json.loads(prev or "[]")) == sorted(accounts):
                    start_value = old["start_value"]
            conn.execute("""UPDATE goals SET kind=?, name=?, target=?, target_months=?, target_date=?, accounts=?,
                            payee=?, start_value=COALESCE(?, start_value),
                            start_date=COALESCE(?, start_date), updated_by=?, person=? WHERE id=?""",
                         (kind, name, target, months, target_date, json.dumps(accounts), payee or None,
                          start_value, start_date, who, person, goal_id))
        else:
            conn.execute("""INSERT INTO goals (kind, name, target, target_months, target_date, accounts, payee,
                            start_value, start_date, created_by, updated_by, sort, person)
                            VALUES (?, ?, ?, ?, ?, ?, ?, ?, COALESCE(?, date('now')), ?, ?,
                                    (SELECT COALESCE(MAX(sort), 0) + 1 FROM goals), ?)""",
                         (kind, name, target, months, target_date, json.dumps(accounts), payee or None,
                          start_value, start_date, who, who, person))
    return None


def summary(conn) -> list[dict]:
    """The tracked goals in a few words each, for the Household page and the advisor's profile."""
    out = []
    for g in list_goals(conn):
        if g["kind"] == "save":
            what = f"save {g['target']:,.0f}" if g["target"] else f"save {g['target_months'] or 0:g} months of essentials"
        elif g["kind"] == "payoff":
            what = "pay off"
        else:
            what = f"pay {g['payee']} {g['target'] or 0:,.0f} a month"
        out.append({"id": g["id"], "name": g["name"], "kind": g["kind"], "kind_label": KINDS[g["kind"]], "person": g["person"],
                    "accounts": g["accounts"], "what": what + (f" by {g['target_date']}" if g["target_date"] else "")})
    return out


def delete(conn, goal_id) -> bool:
    with conn:
        return conn.execute("DELETE FROM goals WHERE id = ?", (goal_id,)).rowcount > 0


# --- progress ------------------------------------------------------------------

def _months_until(day: datetime.date, today: datetime.date) -> float:
    return max(0.0, (day - today).days / 30.44)


def _history(conn, keys: list[str]) -> list[dict]:
    if not keys:
        return []
    q = ",".join("?" * len(keys))
    return [{"d": r[0], "v": round(r[1], 2)} for r in conn.execute(
        f"SELECT date, SUM(balance) FROM balance_snapshots WHERE key IN ({q}) GROUP BY date ORDER BY date", keys)]


def _pace_from_history(hist: list[dict], today: datetime.date) -> float | None:
    """Change per month over up to the last 90 days of snapshots (needs 30+ days)."""
    if len(hist) < 2:
        return None
    first_day = datetime.date.fromisoformat(hist[0]["d"])
    start = max(first_day, today - datetime.timedelta(days=PACE_DAYS))
    base = next((h for h in hist if h["d"] >= start.isoformat()), None)
    days = (datetime.date.fromisoformat(hist[-1]["d"]) - datetime.date.fromisoformat(base["d"])).days if base else 0
    if days < 30:
        return None
    return (hist[-1]["v"] - base["v"]) / days * 30.44


def _pace_from_transactions(txns, keys: list[str], today: datetime.date) -> float | None:
    """Net money into the accounts per month over the last 90 days (Plaid: negative = in)."""
    since = (today - datetime.timedelta(days=PACE_DAYS)).isoformat()
    rows = [t for t in txns if t["account_id"] in keys and not t["pending"] and t["date"] >= since]
    if not rows:
        return None
    return -sum(t["amount"] for t in rows) / PACE_DAYS * 30.44


def _payee_match(payee: str):
    pat = re.compile(re.escape(payee), re.I)
    return lambda t: bool(pat.search(f"{t.get('custom_name') or ''} {t['name'] or ''} {t['merchant_name'] or ''}"))


def buffer_target(own_buffer: dict | None, essentials_per_month: float) -> dict | None:
    """What the household's own toughest month called for (insights.own_buffer), offered as an emergency-fund
    target: the amount, and the same in months of essentials, next to the JPMorgan Chase Institute's "about six
    weeks of take-home pay" for comparison (a steady household's own gap can be small). None with no history."""
    if not own_buffer:
        return None
    amount = round(own_buffer["worst_gap"])
    months = round(amount / essentials_per_month * 2) / 2 if essentials_per_month > 0 else None
    return {"amount": amount, "month_label": own_buffer["worst_month_label"],
            "months": months if months and months >= 0.5 else None, "six_weeks": round(own_buffer["six_weeks"])}


def status(conn, txns, essentials_per_month: float, loans: list[dict], today: datetime.date | None = None,
           own_buffer: dict | None = None) -> dict:
    today = today or datetime.date.today()
    positions = {p["key"]: p for p in balances.current_positions(conn)}
    out = []
    for g in list_goals(conn):
        r = {"id": g["id"], "kind": g["kind"], "kind_label": KINDS[g["kind"]], "name": g["name"],
             "target_date": g["target_date"], "start_date": g["start_date"], "accounts": g["accounts"],
             "payee": g["payee"], "target_input": g["target"], "target_months": g["target_months"], "person": g["person"]}
        if g["kind"] in ("save", "payoff"):
            present = [k for k in g["accounts"] if k in positions]
            r["account_labels"] = [positions[k]["label"] for k in present]
            r["missing_accounts"] = len(g["accounts"]) - len(present)
            current = round(sum(positions[k]["balance"] for k in present), 2)
            hist = _history(conn, present)
            r["history"] = hist[-365:]
            pace = _pace_from_history(hist, today)
            r["pace_source"] = "balances" if pace is not None else None
        if g["kind"] == "save":
            target = g["target"] if g["target"] is not None else round((g["target_months"] or 0) * essentials_per_month, 2)
            if pace is None:
                pace = _pace_from_transactions(txns, present, today)
                r["pace_source"] = "transactions" if pace is not None else None
            remaining = max(0.0, target - current)
            r.update(current=current, target=target, pct=round(min(100.0, current / target * 100), 1) if target else 0,
                     remaining=round(remaining, 2), pace=round(pace, 2) if pace is not None else None)
            r["projected"] = (None if remaining == 0 or not pace or pace <= 0 else
                              (today + datetime.timedelta(days=remaining / pace * 30.44)).isoformat())
            if g["target_date"] and remaining > 0:
                months_left = _months_until(datetime.date.fromisoformat(g["target_date"]), today)
                r["needed_per_month"] = round(remaining / months_left, 2) if months_left >= 0.5 else round(remaining, 2)
            r["state"] = _state(remaining == 0, r.get("projected"), g["target_date"], pace)
        elif g["kind"] == "payoff":
            start = g["start_value"] or current
            if pace is None:
                # Until there's balance history: a matching loan's own payoff projection.
                names = {positions[k]["label"].lower() for k in present} | {k.split(":", 1)[-1].lower() for k in present}
                loan = next((l for l in loans if l["name"].lower() in names or any(l["name"].lower() in n for n in names)), None)
                if loan and loan.get("months_left") and current > 0:
                    pace = -current / loan["months_left"]
                    r["pace_source"] = "loan schedule"
            paid = max(0.0, start - current)
            r.update(current=current, target=0.0, start=start, paid=round(paid, 2),
                     pct=round(min(100.0, paid / start * 100), 1) if start else (100.0 if current == 0 else 0.0),
                     remaining=current, pace=round(-pace, 2) if pace is not None else None)  # pace shown as paid per month
            down = -pace if pace is not None else None
            r["projected"] = (None if current == 0 or not down or down <= 0 else
                              (today + datetime.timedelta(days=current / down * 30.44)).isoformat())
            if g["target_date"] and current > 0:
                months_left = _months_until(datetime.date.fromisoformat(g["target_date"]), today)
                r["needed_per_month"] = round(current / months_left, 2) if months_left >= 0.5 else round(current, 2)
            r["state"] = _state(current <= 0.5, r.get("projected"), g["target_date"], down)
        else:
            match = _payee_match(g["payee"] or "")
            start_month = (g["start_date"] or today.isoformat())[:7]
            if start_month > insights.month_key(today):
                r.update(target=g["target"], current=0.0, pct=0.0, months=[], months_met=0, months_counted=0,
                         streak=0, days_left=0, state="scheduled", starts=start_month)
                out.append(r)
                continue
            per_month = defaultdict(float)
            for t in txns:
                if t["amount"] > 0 and t["flow"] in ("spend", "internal") and t["date"][:7] >= start_month and match(t):
                    per_month[t["date"][:7]] += t["amount"]
            this = insights.month_key(today)
            months = [m for m in insights.full_months_back(12, today) if m >= start_month] + [this]
            series = [{"month": m, "paid": round(per_month.get(m, 0.0), 2)} for m in months]
            # A goal set mid-month is judged from its first full month.
            start_day = int((g["start_date"] or today.isoformat())[8:10])
            judge_from = start_month if start_day <= 5 else insights.add_months(start_month, 1)
            full = [s for s in series if s["month"] != this and s["month"] >= judge_from]
            met = [s for s in full if s["paid"] >= g["target"] - 0.5]
            streak = 0
            for s in reversed(full):
                if s["paid"] < g["target"] - 0.5:
                    break
                streak += 1
            paid_now = per_month.get(this, 0.0)
            days_in = calendar.monthrange(today.year, today.month)[1]
            r.update(target=g["target"], current=round(paid_now, 2), pct=round(min(100.0, paid_now / g["target"] * 100), 1),
                     months=series, months_met=len(met), months_counted=len(full), streak=streak,
                     days_left=days_in - today.day)
            r["state"] = ("done" if paid_now >= g["target"] - 0.5 else
                          "behind" if full and full[-1]["paid"] < g["target"] - 0.5 else "pending")
        out.append(r)
    return {"goals": out, "kinds": KINDS, "essentials_per_month": round(essentials_per_month, 2),
            "own_buffer": buffer_target(own_buffer, essentials_per_month),
            "positions": [{"key": p["key"], "label": p["label"], "kind": p["kind"], "category": p["category"],
                           "balance": round(p["balance"], 2)} for p in positions.values()]}


def _state(done: bool, projected: str | None, target_date: str | None, pace: float | None) -> str:
    if done:
        return "done"
    if not pace or pace <= 0:
        return "stalled" if pace is not None else "unknown"
    if target_date and projected:
        return "on_track" if projected <= target_date else "behind"
    return "on_track"
