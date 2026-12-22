"""Monthly category budgets: targets the household sets, and how this month is going.

A budget is a monthly amount for one spending category (built-in or custom).
Spending counts the same way as everywhere else on the dashboard: everyday
"spend" transactions in that category, net of refunds, pending included so the
numbers are current. Budgets are household-wide (all accounts and card members).
"""

import calendar
from collections import defaultdict
from datetime import date

import classify
import insights

NEAR = 0.9          # "almost there" alert/notice at 90% of the budget
PACE_FROM_DAY = 7   # don't project a month's total from fewer days than this
NO_SUGGEST = classify.DEBT_GROUPS | {"Reimbursements", "Unlinked card payments"}


def list_budgets(conn) -> dict[str, float]:
    return {r["category"]: r["monthly"] for r in conn.execute("SELECT category, monthly FROM budgets ORDER BY category")}


def save(conn, category: str, amount, who: str | None) -> str | None:
    """Set (or with amount 0/None, remove) a category's monthly budget. Returns an error message or None."""
    known = {c.lower(): c for c in classify.all_categories(conn)}
    name = known.get((category or "").strip().lower())
    if not name:
        return "Unknown category."
    if amount in (None, "", 0):
        with conn:
            if name in list_budgets(conn):
                classify._remember(conn, f"Removed the {name} limit", who, budget_cats=[name])
            conn.execute("DELETE FROM budgets WHERE category = ?", (name,))
        return None
    try:
        amount = round(float(amount), 2)
    except (TypeError, ValueError):
        return "Enter the budget as a dollar amount."
    if not 1 <= amount <= 1_000_000:
        return "Budgets can be from $1 to $1,000,000 a month."
    with conn:
        classify._remember(conn, f"Set the {name} limit to ${amount:,.0f} a month", who, budget_cats=[name])
        conn.execute("""INSERT INTO budgets (category, monthly, updated_by) VALUES (?, ?, ?)
                        ON CONFLICT(category) DO UPDATE SET monthly = excluded.monthly,
                          updated_by = excluded.updated_by, updated_at = datetime('now')""", (name, amount, who))
    return None


FILL_MONTHS = (3, 6, 12)
FILL_MIN = 25   # categories averaging less than this a month are not worth a limit


def fill_plan(conn, txns, months: int = 6, replace: bool = False, today: date | None = None) -> dict:
    """Limits worked out from what the household actually spent: each category's average over the last
    `months` full months (fewer if the data is newer), rounded to the nearest $5. Categories that already
    have a limit are left alone unless `replace`."""
    today = today or date.today()
    if months not in FILL_MONTHS:
        raise ValueError("Pick 3, 6 or 12 months.")
    posted = [t for t in txns if not t["pending"] and t["flow"] == "spend"]
    first = min((t["date"][:7] for t in posted), default=insights.month_key(today))
    span = [m for m in insights.full_months_back(months, today) if m >= first]
    total = defaultdict(float)
    for t in posted:
        if t["date"][:7] in span:
            total[t["group"]] += t["amount"]
    have = list_budgets(conn)
    rows = []
    for g, v in sorted(total.items(), key=lambda kv: -kv[1]):
        avg = v / len(span)
        if g in NO_SUGGEST or avg < FILL_MIN:
            continue
        proposed = max(5, int(round(avg / 5.0)) * 5)
        current = have.get(g)
        rows.append({"category": g, "average": round(avg, 2), "current": current, "proposed": proposed,
                     "change": current is None or (replace and current != proposed)})
    return {"months": len(span), "asked": months, "replace": replace, "rows": rows,
            "will_set": sum(1 for r in rows if r["change"])}


def fill(conn, txns, months: int, replace: bool, who: str | None, today: date | None = None) -> int:
    """Apply fill_plan as one change that Undo takes back whole. Returns how many limits were set."""
    plan = fill_plan(conn, txns, months, replace, today)
    todo = [r for r in plan["rows"] if r["change"]]
    if not todo:
        return 0
    with conn:
        classify._remember(conn, f"Filled in {len(todo)} limits from the last {plan['months']} months", who,
                           budget_cats=[r["category"] for r in todo])
        for r in todo:
            conn.execute("""INSERT INTO budgets (category, monthly, updated_by) VALUES (?, ?, ?)
                            ON CONFLICT(category) DO UPDATE SET monthly = excluded.monthly,
                              updated_by = excluded.updated_by, updated_at = datetime('now')""", (r["category"], r["proposed"], who))
    return len(todo)


def _typical(txns, today: date) -> tuple[dict, dict]:
    """Average monthly spending per category over the last 3 and 12 full months."""
    posted = [t for t in txns if not t["pending"] and t["flow"] == "spend"]
    first = min((t["date"][:7] for t in posted), default=insights.month_key(today))
    out = []
    for n in (3, 12):
        months = [m for m in insights.full_months_back(n, today) if m >= first]
        total = defaultdict(float)
        for t in posted:
            if t["date"][:7] in months:
                total[t["group"]] += t["amount"]
        out.append({g: v / len(months) for g, v in total.items()} if months else {})
    return out[0], out[1]


def status(conn, txns, today: date | None = None) -> dict:
    """This month's spending against each budget, plus suggested amounts for the rest."""
    today = today or date.today()
    month = insights.month_key(today)
    days = calendar.monthrange(today.year, today.month)[1]
    spent = defaultdict(float)
    for t in txns:
        if t["flow"] == "spend" and t["date"][:7] == month:
            spent[t["group"]] += t["amount"]
    avg3, avg12 = _typical(txns, today)
    rows = []
    for category, budget in list_budgets(conn).items():
        s = round(spent.get(category, 0.0), 2)
        projected = round(s / today.day * days, 2) if today.day >= PACE_FROM_DAY else None
        state = ("over" if s > budget else "near" if s >= budget * NEAR else
                 "pace" if projected and projected > budget * 1.1 else "ok")
        rows.append({"category": category, "budget": budget, "spent": s, "left": round(budget - s, 2),
                     "pct": round(s / budget * 100, 1), "projected": projected, "state": state,
                     "typical": round(avg3.get(category, 0.0), 2)})
    rows.sort(key=lambda r: -r["pct"])
    have = {r["category"].lower() for r in rows}
    suggestions = sorted(({"category": g, "typical": round(v, 2), "typical_12": round(avg12.get(g, 0.0), 2)}
                          for g, v in avg3.items()
                          if g.lower() not in have and g not in NO_SUGGEST and v >= 25),
                         key=lambda r: -r["typical"])
    return {"month": month, "day": today.day, "days_in_month": days, "budgets": rows, "suggestions": suggestions}
