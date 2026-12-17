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
            conn.execute("DELETE FROM budgets WHERE category = ?", (name,))
        return None
    try:
        amount = round(float(amount), 2)
    except (TypeError, ValueError):
        return "Enter the budget as a dollar amount."
    if not 1 <= amount <= 1_000_000:
        return "Budgets can be from $1 to $1,000,000 a month."
    with conn:
        conn.execute("""INSERT INTO budgets (category, monthly, updated_by) VALUES (?, ?, ?)
                        ON CONFLICT(category) DO UPDATE SET monthly = excluded.monthly,
                          updated_by = excluded.updated_by, updated_at = datetime('now')""", (name, amount, who))
    return None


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
