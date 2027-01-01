"""The quarterly financial quarterly review: plan against actual for one calendar quarter.

Not the security audit (audit.py). Once a quarter, and whenever asked, this looks back
over three months and answers four things:

  1. How did money flow?        income, spending, what was kept, against the quarter before.
  2. Did the plan hold?         Kakeibo buckets against the monthly plans, budgets by month.
  3. Where do things stand?     net worth change, goals, the money score by month.
  4. What to change?            a short list of suggested adjustments, each tied to a number.

Everything is arithmetic on the classified transactions and the household's own settings
(no AI), so a report can be rebuilt and checked by hand. Finished reports are stored, so
the numbers in an old report don't move when the classification later improves. Amounts
never go into the notification, only the fact that the report is ready.
"""

import json
import os
import re
from collections import defaultdict
from datetime import date

import budgets
import classify
import insights
import kakeibo
import yearly
import taxes

QUARTER = re.compile(r"^(\d{4})-Q([1-4])$")
OVER_MONTHS = 2          # over plan in this many of the 3 months -> suggest changing the plan
LOW_SAVING_RATE = 0.10
SPEND_JUMP = 0.10        # spending this much above the previous quarter is worth a look

CHECKLIST = [
    "Insurance: do home, car, health and life cover still match what you own and who depends on you?",
    "Beneficiaries: are they current on retirement, investment and insurance accounts?",
    "Subscriptions: open the recurring list on the Advisor tab and cancel what you no longer use.",
    "Credit report: look through it for accounts you don't recognise (free once a year at most places).",
    "Automatic transfers: do the amounts you set up still match your savings plan?",
]


class AuditError(ValueError):
    """Bad input. The message is safe to show."""


def valid(quarter: str) -> str:
    if not isinstance(quarter, str) or not QUARTER.match(quarter):
        raise AuditError("A quarter looks like 2026-Q3.")
    return quarter


def months_of(quarter: str) -> list[str]:
    y, q = QUARTER.match(valid(quarter)).groups()
    first = (int(q) - 1) * 3 + 1
    return [f"{y}-{m:02d}" for m in range(first, first + 3)]


def quarter_of(day: date) -> str:
    return f"{day.year}-Q{(day.month - 1) // 3 + 1}"


def previous(quarter: str) -> str:
    y, q = QUARTER.match(valid(quarter)).groups()
    return f"{int(y) - 1}-Q4" if q == "1" else f"{y}-Q{int(q) - 1}"


def last_finished(today: date) -> str:
    return previous(quarter_of(today))


def label(quarter: str) -> str:
    y, q = QUARTER.match(quarter).groups()
    return f"{['January to March', 'April to June', 'July to September', 'October to December'][int(q) - 1]} {y}"


# --- numbers ---------------------------------------------------------------------------------------------------

def _flow(txns, months: list[str]) -> dict:
    """Income, everyday spending and debt payments per month and in total (posted only)."""
    per = {m: {"income": 0.0, "everyday": 0.0, "debt": 0.0} for m in months}
    groups = defaultdict(float)
    for t in txns:
        m = t["date"][:7]
        if t["pending"] or m not in per:
            continue
        if t["flow"] == "income":
            per[m]["income"] -= t["amount"]
        elif t["flow"] == "spend":
            per[m]["debt" if t["group"] in classify.DEBT_GROUPS else "everyday"] += t["amount"]
            groups[t["group"]] += t["amount"]
    tot = {k: round(sum(v[k] for v in per.values()), 2) for k in ("income", "everyday", "debt")}
    spent = tot["everyday"] + tot["debt"]
    return {"months": {m: {k: round(v, 2) for k, v in d.items()} for m, d in per.items()}, **tot,
            "spent": round(spent, 2), "kept": round(tot["income"] - spent, 2),
            "rate": round((tot["income"] - spent) / tot["income"], 4) if tot["income"] > 0 else None,
            "groups": {g: round(v, 2) for g, v in groups.items()}}


def _has_data(txns, months) -> bool:
    return any(t["date"][:7] in months and not t["pending"] for t in txns)


def _kakeibo(conn, txns, months) -> dict:
    bmap = kakeibo.bucket_map(conn)
    plans = {m: kakeibo.get_plan(conn, m) for m in months}
    skip = yearly.paid_ids(conn, txns)   # yearly bills come out of their set-aside, as on the Month plan
    rows = []
    for b in kakeibo.BUCKETS:
        spent = {m: kakeibo._spend(txns, bmap, m, skip)[0].get(b, 0.0) for m in months}
        planned = {m: plans[m][b.lower()] for m in months if plans[m] and plans[m].get(b.lower()) is not None}
        over = [m for m in planned if spent[m] > planned[m]]
        rows.append({"bucket": b, "spent": round(sum(spent.values()), 2),
                     "planned": round(sum(planned.values()), 2) if planned else None,
                     "months_planned": len(planned), "months_over": len(over), "over": over,
                     "average": round(sum(spent.values()) / len(months), 2),
                     "average_planned": round(sum(planned.values()) / len(planned), 2) if planned else None})
    return {"buckets": rows, "months_with_plan": sum(1 for p in plans.values() if p)}


def _budgets(conn, txns, months) -> list[dict]:
    spent = defaultdict(lambda: defaultdict(float))
    for t in txns:
        if t["flow"] == "spend" and not t["pending"] and t["date"][:7] in months:
            spent[t["group"]][t["date"][:7]] += t["amount"]
    out = []
    for cat, amount in budgets.list_budgets(conn).items():
        by = {m: round(spent[cat].get(m, 0.0), 2) for m in months}
        over = [m for m, v in by.items() if v > amount]
        out.append({"category": cat, "budget": amount, "by_month": by, "average": round(sum(by.values()) / len(months), 2),
                    "months_over": len(over)})
    out.sort(key=lambda r: (-r["months_over"], r["category"]))
    return out


def _net_worth(conn, months) -> dict | None:
    start, end = f"{months[0]}-01", f"{months[-1]}-31"
    rows = {r["date"]: r["net"] for r in conn.execute(
        """SELECT date, ROUND(SUM(CASE WHEN kind='asset' THEN balance ELSE -balance END), 2) AS net
           FROM balance_snapshots WHERE date <= ? GROUP BY date ORDER BY date""", (end,))}
    if not rows:
        return None
    before = [d for d in rows if d < start]
    inside = [d for d in rows if start <= d <= end]
    first = max(before) if before else (min(inside) if inside else None)
    last = max(inside) if inside else None
    if first is None or last is None or first == last:
        return None
    return {"from": first, "to": last, "start": rows[first], "end": rows[last], "change": round(rows[last] - rows[first], 2)}


def _scores(conn, months) -> list[dict]:
    q = ",".join("?" * len(months))
    return [{"month": r["month"], "score": r["score"]} for r in conn.execute(
        f"SELECT month, score FROM score_history WHERE month IN ({q}) ORDER BY month", months)]


def _goals(goal_status) -> list[dict]:
    keep = ("name", "kind_label", "state", "pct", "projected", "target_date", "needed_per_month")
    return [{k: g.get(k) for k in keep} for g in (goal_status or {}).get("goals", []) if g["kind"] != "payment"]


# --- suggestions ----------------------------------------------------------------------------------------------

def _suggestions(flow, prev_flow, kk, buds, nw, scores, goals, advice, taxes_on) -> list[dict]:
    out = []

    def add(severity, title, detail):
        out.append({"severity": severity, "title": title, "detail": detail})

    if flow["rate"] is not None and flow["rate"] < LOW_SAVING_RATE:
        add("action" if flow["rate"] < 0 else "watch",
            "Spending took nearly all of what came in" if flow["rate"] >= 0 else "Spending was more than income",
            f"You kept {flow['rate'] * 100:.0f}% of income this quarter. A reasonable aim is 10% or more, ideally 20%. "
            "Pick one or two of the categories below and set a budget for them.")
    if prev_flow and prev_flow["everyday"] > 0 and flow["everyday"] > prev_flow["everyday"] * (1 + SPEND_JUMP):
        rise = sorted(((v - prev_flow["groups"].get(g, 0.0), g) for g, v in flow["groups"].items()), reverse=True)[:3]
        rise = [(d, g) for d, g in rise if d > 0]
        add("watch", "Everyday spending rose compared with the quarter before",
            f"It went from {insights.money(prev_flow['everyday'])} to {insights.money(flow['everyday'])}."
            + (" The biggest increases: " + ", ".join(f"{g} (up {insights.money(d)})" for d, g in rise) + "." if rise else ""))
    for b in kk["buckets"]:
        if b["months_over"] >= OVER_MONTHS:
            add("watch", f"{b['bucket']} went over plan in {b['months_over']} of {b['months_planned']} planned months",
                f"It averaged {insights.money(b['average'])} a month against a plan of {insights.money(b['average_planned'])}. "
                "Either the plan is too tight (raise it, and take the difference from another bucket) or the habit needs a look.")
    if kk["months_with_plan"] == 0:
        add("info", "No Kakeibo plan was set for any month",
            "A plan before the month starts is what makes a review like this meaningful. Set one on the Kakeibo tab.")
    for b in buds:
        if b["months_over"] >= OVER_MONTHS:
            add("watch", f"The {b['category']} budget was passed in {b['months_over']} of 3 months",
                f"Budget {insights.money(b['budget'])}, actual average {insights.money(b['average'])}. "
                "Raise the budget to what is realistic, or decide what to cut.")
    for g in goals:
        if g["state"] in ("behind", "stalled"):
            need = f" It needs about {insights.money(g['needed_per_month'])} a month." if g.get("needed_per_month") else ""
            add("watch", f"Goal “{g['name']}” is {'behind pace' if g['state'] == 'behind' else 'not moving'}",
                "At the recent pace it won't reach its target on time." + need + " The savings plan on the Goals tab shows how to share your monthly amount.")
    if advice:
        ess = advice.get("essentials_per_month") or 0
        if ess > 0 and advice["savings"] / ess < 3:
            add("action", "Savings cover less than 3 months of essential costs",
                f"{insights.money(advice['savings'])} against about {insights.money(ess)} a month of essentials. Build this before other goals.")
    if len(scores) >= 2 and scores[-1]["score"] - scores[0]["score"] <= -5:
        add("watch", "The money score fell during the quarter", f"From {scores[0]['score']} to {scores[-1]['score']}. The Overview tab shows which part dropped.")
    if nw and nw["change"] < 0:
        add("watch", "Net worth went down", f"By {insights.money(-nw['change'])} between {nw['from']} and {nw['to']}. Check whether that was a market move or spending.")
    if not out:
        add("good", "Nothing stands out", "Income covered spending, plans held, and goals are on pace. Keep going.")
    order = {"action": 0, "watch": 1, "info": 2, "good": 3}
    out.sort(key=lambda s: order[s["severity"]])
    return out


# --- build, store ---------------------------------------------------------------------------------------------

def _reviews(months: list[str]) -> list[dict]:
    """The top recommendations of the monthly reviews written about these months (each is written early the
    following month), so the quarterly review builds on what the reviews said."""
    import db
    folder = db.household_dir(os.environ.get("PLAID_ENV", "production")) / "reviews"
    if not folder.exists():
        return []
    following = {insights.add_months(m, 1) for m in months}
    out = []
    for f in sorted(folder.glob("*.md")):
        if f.name[:7] not in following:
            continue
        points, inside = [], False
        for line in f.read_text(errors="replace").splitlines():
            if line.startswith("## "):
                inside = line[3:].strip().lower().startswith("top recommendations")
                continue
            m = re.match(r"\s{0,1}(?:\d+[.)]|[-*])\s+(.*)", line) if inside else None
            if m:
                points.append(re.sub(r"[*_`]", "", m.group(1)).strip()[:300])
        out.append({"review": f.name[:-3], "month": insights.add_months(f.name[:7], -1), "points": points[:5]})
    return out


def build(conn, txns, quarter: str, today: date | None = None, goal_status: dict | None = None, advice: dict | None = None) -> dict:
    """The report for one quarter, from the classified transactions and the household's settings."""
    today = today or date.today()
    months = months_of(quarter)
    prev_months = months_of(previous(quarter))
    flow = _flow(txns, months)
    prev_flow = _flow(txns, prev_months) if _has_data(txns, prev_months) else None
    kk, buds, nw, sc, goals = _kakeibo(conn, txns, months), _budgets(conn, txns, months), _net_worth(conn, months), _scores(conn, months), _goals(goal_status)
    on = taxes.enabled()
    items = list(CHECKLIST) + (["Taxes: are your estimated payments and withholding on track for the year?"] if on else [])
    return {"quarter": quarter, "label": label(quarter), "months": months, "generated": today.isoformat(),
            "partial": months[-1] >= today.isoformat()[:7],
            "flow": flow, "previous": ({k: prev_flow[k] for k in ("income", "everyday", "debt", "spent", "kept", "rate")} if prev_flow else None),
            "kakeibo": kk, "budgets": buds, "net_worth": nw, "scores": sc, "goals": goals,
            "written": kakeibo.written(conn, months), "reviews": _reviews(months),
            "suggestions": _suggestions(flow, prev_flow, kk, buds, nw, sc, goals, advice, on), "checklist": items}


def save(conn, report: dict) -> None:
    with conn:
        conn.execute("INSERT INTO quarterly_audits (quarter, report) VALUES (?, ?) "
                     "ON CONFLICT(quarter) DO UPDATE SET report = excluded.report, created_at = datetime('now')",
                     (report["quarter"], json.dumps(report)))


def get(conn, quarter: str) -> dict | None:
    r = conn.execute("SELECT report FROM quarterly_audits WHERE quarter = ?", (valid(quarter),)).fetchone()
    return json.loads(r["report"]) if r else None


def list_reports(conn) -> list[dict]:
    return [{"quarter": r["quarter"], "label": label(r["quarter"]), "created": r["created_at"]}
            for r in conn.execute("SELECT quarter, created_at FROM quarterly_audits ORDER BY quarter DESC")]


def generate(conn, quarter: str | None = None, today: date | None = None, force: bool = False) -> tuple[dict, bool]:
    """Build and store a report; (report, created). Without force, an existing report for a
    finished quarter is kept as it was."""
    import fin   # lazy: fin imports most of the app
    import goals as goals_mod
    today = today or date.today()
    quarter = valid(quarter) if quarter else last_finished(today)
    if months_of(quarter)[0] > today.isoformat()[:7]:
        raise AuditError("That quarter hasn't started yet.")
    if not force and months_of(quarter)[-1] < today.isoformat()[:7]:
        old = get(conn, quarter)
        if old:
            return old, False
    advice = insights.build(conn, fin.display_name, today)
    txns = classify.classify(conn)
    status = goals_mod.status(conn, txns, advice["essentials_per_month"], advice["loans"], today)
    report = build(conn, txns, quarter, today, status, advice)
    save(conn, report)
    return report, True
