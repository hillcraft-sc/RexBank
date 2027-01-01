"""Kakeibo, the Japanese household-ledger method, on top of the app's own data.

The method in short: before the month, write down what comes in, how much you will
save first, and what is left to spend; sort every purchase into one of four buckets;
each week look at what you spent and ask yourself four questions; at month end do the
same for the month. The four buckets:

  Needs    - what you must pay for (housing, groceries, utilities, health, transport)
  Wants    - what you'd like but could do without (eating out, shopping, trips)
  Culture  - what feeds the mind (books, music, films, learning, hobbies)
  Extra    - the unexpected (repairs, fees, gifts, one-off costs)

The four questions: How much money came in? How much do I want to save? How much did
I spend? How can I improve? The numbers for the first three are filled in from the
data; the fourth is the person's own words.

Everything is derived on read from the classified transactions (everyday "spend" flow,
pending included, net of refunds, like budgets.py). Only the person's choices are
stored: the group-to-bucket map overrides, each month's plan, and reflections.
"""

import calendar
import json
from collections import defaultdict
from datetime import date, timedelta

import budgets as budgets_mod
import classify
import insights
import raises
import yearly

BUCKETS = ("Needs", "Wants", "Culture", "Extra")
SKIP = "skip"   # groups that aren't spending the household chose (card payments we can't see, reimbursements)
NEAR = 0.9
QUESTIONS = (
    ("came_in", "How much money came in?"),
    ("want_to_save", "How much do I want to save?"),
    ("spent", "How much did I spend?"),
    ("improve", "How can I improve?"),
)

DEFAULT_MAP = {
    "Needs": ["Groceries", "Food & drink", "Utilities", "Mortgage", "Loans & BNPL", "Medical", "Transportation", "Gas",
              "Rides, parking & tolls", "Insurance", "Auto service", "Childcare & education", "Services", "Pets"],
    "Wants": ["Dining out", "Shopping", "Clothing", "Electronics", "Travel", "Personal care", "Transfers & P2P", "Other"],
    "Culture": ["Entertainment", "TV, movies & music"],
    "Extra": ["Home improvement", "Fees", "Government & donations"],
    SKIP: ["Unlinked card payments", "Reimbursements"],
}
_DEFAULT = {g: b for b, groups in DEFAULT_MAP.items() for g in groups}
FALLBACK = "Wants"   # custom categories start as Wants until the person moves them


class KakeiboError(ValueError):
    """Bad input. The message is safe to show."""


def bucket_map(conn) -> dict[str, str]:
    """Every known group -> bucket (or SKIP): the defaults, then the household's overrides."""
    out = {g: _DEFAULT.get(g, FALLBACK) for g in classify.all_categories(conn)}
    for r in conn.execute("SELECT grp, bucket FROM kakeibo_map"):
        out[r["grp"]] = r["bucket"]
    return out


def set_bucket(conn, group: str, bucket: str | None) -> None:
    """Move a group to a bucket (or SKIP). bucket None puts it back to its default."""
    known = {g.lower(): g for g in classify.all_categories(conn)}
    name = known.get((group or "").strip().lower())
    if not name:
        raise KakeiboError("Unknown category.")
    if bucket is None:
        with conn:
            conn.execute("DELETE FROM kakeibo_map WHERE grp = ?", (name,))
        return
    if bucket not in BUCKETS and bucket != SKIP:
        raise KakeiboError("Choose Needs, Wants, Culture, Extra, or leave it out.")
    with conn:
        conn.execute("INSERT INTO kakeibo_map (grp, bucket) VALUES (?, ?) "
                     "ON CONFLICT(grp) DO UPDATE SET bucket = excluded.bucket", (name, bucket))


# --- weeks ---------------------------------------------------------------------------------

def month_bounds(month: str) -> tuple[date, date]:
    y, m = int(month[:4]), int(month[5:7])
    return date(y, m, 1), date(y, m, calendar.monthrange(y, m)[1])


def weeks(month: str) -> list[dict]:
    """The month cut into Monday-to-Sunday weeks, the first and last clipped to the month,
    so the weeks add up to exactly the month."""
    first, last = month_bounds(month)
    out, start = [], first
    while start <= last:
        end = min(start + timedelta(days=6 - start.weekday()), last)
        monday = start - timedelta(days=start.weekday())
        out.append({"monday": monday.isoformat(), "start": start.isoformat(), "end": end.isoformat(),
                    "days": (end - start).days + 1})
        start = end + timedelta(days=1)
    return out


def _valid_month(month: str) -> str:
    try:
        first, _ = month_bounds(month)
    except (ValueError, TypeError, IndexError):
        raise KakeiboError("That isn't a month.") from None
    if len(month) != 7 or month[4] != "-":
        raise KakeiboError("That isn't a month.")
    return month


# --- numbers -----------------------------------------------------------------------------------

def _spend(txns, bmap, month: str, skip=frozenset()) -> tuple[dict, dict, dict]:
    """(by bucket, by bucket and day, by group) for the month's everyday spending.
    skip: ids of charges paid from the yearly-bills set-aside (yearly.paid_ids), left out of the buckets."""
    by_bucket, by_day, by_group = defaultdict(float), defaultdict(lambda: defaultdict(float)), defaultdict(float)
    for t in txns:
        if t["flow"] != "spend" or t["date"][:7] != month or (t.get("split_of") or t["transaction_id"]) in skip:
            continue
        b = bmap.get(t["group"], FALLBACK)
        if b == SKIP:
            continue
        by_bucket[b] += t["amount"]
        by_day[b][t["date"]] += t["amount"]
        by_group[t["group"]] += t["amount"]
    return by_bucket, by_day, by_group


def _income(txns, month: str, start: str | None = None, end: str | None = None) -> float:
    return sum(-t["amount"] for t in txns if t["flow"] == "income" and not t["pending"] and t["date"][:7] == month
               and (start is None or start <= t["date"] <= end))


def suggest(conn, txns, today: date | None = None) -> dict:
    """A starting plan from the last 3 full months. A starting point to edit, never a rule."""
    today = today or date.today()
    bmap = bucket_map(conn)
    months = [m for m in insights.full_months_back(3, today)
              if any(t["date"][:7] == m for t in txns)]
    if not months:
        return {"income": None, "savings_target": None, "set_aside": None, "needs": None, "wants": None, "culture": None,
                "extra": None, "basis": "Not enough history yet: enter your own numbers."}
    bill_list = yearly.bills(conn, txns, today)
    skip = {i for b in bill_list for i in b["paid_ids"]}
    set_aside = yearly.set_aside(bill_list)
    income = sum(_income(txns, m) for m in months) / len(months)
    avg = defaultdict(float)
    for m in months:
        for b, v in _spend(txns, bmap, m, skip)[0].items():
            avg[b] += v / len(months)
    savings = round(income * 0.10, -1) if income > 0 else 0.0
    needs = round(avg["Needs"], -1)
    room = max(0.0, income - savings - set_aside - needs)
    hist = {b: max(0.0, avg[b]) for b in ("Wants", "Culture", "Extra")}
    total = sum(hist.values())
    share = {b: (hist[b] / total if total else w) for b, w in zip(hist, (0.6, 0.2, 0.2))}
    return {"income": round(income, -1), "savings_target": savings, "set_aside": set_aside, "needs": needs,
            "wants": round(room * share["Wants"], -1), "culture": round(room * share["Culture"], -1),
            "extra": round(room * share["Extra"], -1),
            "basis": f"Based on your average of the last {len(months)} full month(s): income and needs as they were, "
                     "10% set aside to save, "
                     + (f"{len(bill_list)} yearly bill{'s' if len(bill_list) != 1 else ''} spread over the months, " if bill_list else "")
                     + "and the rest shared between wants, culture and extras in your usual proportions."}


def get_plan(conn, month: str) -> dict | None:
    r = conn.execute("SELECT * FROM kakeibo_months WHERE month = ?", (month,)).fetchone()
    return dict(r) if r else None


def save_plan(conn, month: str, body: dict) -> None:
    """Save a month's plan. Amounts are dollars (or any currency), 0 to 10 million."""
    month = _valid_month(month)
    first, _ = month_bounds(month)
    if first > date.today().replace(day=1) + timedelta(days=62):
        raise KakeiboError("Plan up to about two months ahead.")
    vals = {}
    for k in ("income", "savings_target", "set_aside", "needs", "wants", "culture", "extra"):
        if k == "set_aside" and k not in body:   # an older app's save leaves the yearly-bills line alone
            vals[k] = (get_plan(conn, month) or {}).get("set_aside")
            continue
        v = body.get(k)
        if v in (None, ""):
            vals[k] = None
            continue
        try:
            n = float(v)
        except (TypeError, ValueError):
            raise KakeiboError(f"“{k.replace('_', ' ')}” must be a number.") from None
        if not (0 <= n <= 10_000_000) or n != n:
            raise KakeiboError(f"“{k.replace('_', ' ')}” must be between 0 and 10,000,000.")
        vals[k] = round(n, 2)
    intention = " ".join(str(body.get("intention") or "").split())[:500]
    with conn:
        conn.execute("""INSERT INTO kakeibo_months (month, income, savings_target, set_aside, needs, wants, culture, extra, intention)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(month) DO UPDATE SET income = excluded.income, savings_target = excluded.savings_target,
                          set_aside = excluded.set_aside, needs = excluded.needs, wants = excluded.wants, culture = excluded.culture,
                          extra = excluded.extra, intention = excluded.intention, updated_at = datetime('now')""",
                     (month, vals["income"], vals["savings_target"], vals["set_aside"], vals["needs"], vals["wants"],
                      vals["culture"], vals["extra"], intention))


def status(conn, txns, month: str | None = None, today: date | None = None) -> dict:
    """The month at a glance: plan, spending per bucket and week, what's left, and how it's going."""
    today = today or date.today()
    month = _valid_month(month or insights.month_key(today))
    first, last = month_bounds(month)
    bmap = bucket_map(conn)
    plan = get_plan(conn, month)
    bill_list = yearly.bills(conn, txns, today)
    skip = {i for b in bill_list for i in b["paid_ids"]}
    by_bucket, by_day, by_group = _spend(txns, bmap, month, skip)
    limits = budgets_mod.list_budgets(conn)   # category limits sit inside the buckets: one plan, with detail
    ws = weeks(month)
    current = month == insights.month_key(today)
    elapsed = (today - first).days + 1 if current else ((last - first).days + 1 if month < insights.month_key(today) else 0)
    days = last.day
    buckets = []
    for b in BUCKETS:
        spent = round(by_bucket.get(b, 0.0), 2)
        target = (plan or {}).get(b.lower())
        weekly = [round(sum(v for d, v in by_day[b].items() if w["start"] <= d <= w["end"]), 2) for w in ws]
        projected = round(spent / elapsed * days, 2) if current and elapsed >= 7 else None
        state = None
        if target:
            state = ("over" if spent > target else "near" if spent >= target * NEAR else
                     "pace" if projected and projected > target * 1.1 else "ok")
        groups = sorted(({"group": g, "spent": round(v, 2)} for g, v in by_group.items() if bmap.get(g, FALLBACK) == b and abs(v) >= 0.005),
                        key=lambda r: -r["spent"])
        mine = [{"category": g, "limit": amt, "spent": round(by_group.get(g, 0.0), 2)}
                for g, amt in sorted(limits.items()) if bmap.get(g, FALLBACK) == b]
        buckets.append({"bucket": b, "spent": spent, "target": target, "left": round(target - spent, 2) if target else None,
                        "limits": mine, "limits_total": round(sum(x["limit"] for x in mine), 2),
                        "pct": round(spent / target * 100, 1) if target else None, "projected": projected,
                        "state": state, "weekly": weekly, "groups": groups[:6]})
    spent_total = round(sum(by_bucket.values()), 2)
    income_actual = round(_income(txns, month), 2)
    income_plan = (plan or {}).get("income")
    save_target = (plan or {}).get("savings_target")
    set_aside = (plan or {}).get("set_aside")
    spend_budget = (round(income_plan - save_target - (set_aside or 0), 2)
                    if income_plan is not None and save_target is not None else None)
    paid = [t for t in txns if t["flow"] == "spend" and t["date"][:7] == month and (t.get("split_of") or t["transaction_id"]) in skip]
    left = round(spend_budget - spent_total, 2) if spend_budget is not None else None
    days_left = max(0, (last - today).days + 1) if current else 0
    return {
        "month": month, "current": current, "today": today.isoformat(), "plan": plan, "suggestion": suggest(conn, txns, today),
        "weeks": ws, "buckets": buckets, "spent": spent_total,
        "income_actual": income_actual, "income_plan": income_plan, "savings_target": save_target, "set_aside": set_aside,
        "yearly": {
            "bills": [{k: v for k, v in b.items() if k != "paid_ids"} for b in bill_list],
            "set_aside": yearly.set_aside(bill_list),
            "paid": [{"name": yearly._name(t), "amount": round(t["amount"], 2), "date": t["date"]} for t in paid],
            "paid_total": round(sum(t["amount"] for t in paid), 2),
            "one_offs": yearly.one_offs(txns, bmap, "Extra", skip, today),
            "hidden": yearly.hidden(conn),
        },
        "spend_budget": spend_budget, "left": left,
        "per_day": round(left / days_left, 2) if left is not None and days_left else None,
        "saved_so_far": round(income_actual - spent_total, 2),
        "raises": raises.status(conn, txns, today),
        "map": bmap, "buckets_list": list(BUCKETS),
        "reflections": reflections(conn, txns, month, today),
    }


# --- reflections ------------------------------------------------------------------------------------------

def _prefill(conn, txns, month: str, start: str, end: str, share: float) -> dict:
    """The first three answers, from the data: the same arithmetic the person would do by hand."""
    bmap = bucket_map(conn)
    spent = sum(t["amount"] for t in txns if t["flow"] == "spend" and start <= t["date"] <= end
                and bmap.get(t["group"], FALLBACK) != SKIP)
    plan = get_plan(conn, month) or {}
    target = plan.get("savings_target")
    return {"came_in": round(_income(txns, month, start, end), 2),
            "want_to_save": round(target * share, 2) if target is not None else None,
            "spent": round(spent, 2)}


def reflections(conn, txns, month: str, today: date) -> dict:
    """The month's reflection and one per week, each with prefilled numbers and any saved words."""
    first, last = month_bounds(month)
    saved = {r["period"]: json.loads(r["answers"]) for r in conn.execute("SELECT period, answers FROM kakeibo_reflections")}
    wk = []
    for w in weeks(month):
        key = f"week:{w['monday']}"
        row = {"period": key, "label": w["start"] + " to " + w["end"], "due": w["end"] <= today.isoformat(), "start": w["start"], "end": w["end"],
               "numbers": _prefill(conn, txns, month, w["start"], w["end"], w["days"] / last.day)}
        row["saved"] = saved.get(key)
        wk.append(row)
    mkey = f"month:{month}"
    return {"questions": [{"key": k, "text": t} for k, t in QUESTIONS],
            "month": {"period": mkey, "label": month, "due": last.isoformat() <= today.isoformat() or month < insights.month_key(today),
                      "numbers": _prefill(conn, txns, month, first.isoformat(), last.isoformat(), 1.0), "saved": saved.get(mkey)},
            "weeks": wk}


def written(conn, months: list[str]) -> list[dict]:
    """What the household wrote for these months, in their own words: the month's intention, the month-end
    reflection and each week's. The monthly review and the quarterly check-up quote it, so each look back
    builds on the one before."""
    saved = {r["period"]: json.loads(r["answers"]) for r in conn.execute("SELECT period, answers FROM kakeibo_reflections")}
    words = lambda a: {k: a[k] for k in ("improve", "note") if a and a.get(k)}
    out, seen = [], set()
    for m in months:
        plan = get_plan(conn, m) or {}
        wk = []
        for w in weeks(m):   # a week across two months is one reflection: show it once, with its whole dates
            said = words(saved.get(f"week:{w['monday']}"))
            if said and w["monday"] not in seen:
                seen.add(w["monday"])
                sunday = (date.fromisoformat(w["monday"]) + timedelta(days=6)).isoformat()
                wk.append({"week": w["monday"] + " to " + sunday, "start": w["monday"], "end": sunday, **said})
        entry = {"month": m, "intention": plan.get("intention") or None, "save_first": plan.get("savings_target"),
                 "month_end": words(saved.get(f"month:{m}")) or None, "weeks": wk}
        if entry["intention"] or entry["month_end"] or wk:
            out.append(entry)
    return out


def save_reflection(conn, txns, period: str, improve: str, note: str = "", today: date | None = None) -> None:
    """Keep the person's words along with the numbers they were looking at."""
    today = today or date.today()
    kind, _, key = (period or "").partition(":")
    if kind == "month":
        month = _valid_month(key)
    elif kind == "week":
        try:
            monday = date.fromisoformat(key)
        except ValueError:
            raise KakeiboError("That isn't a week.") from None
        if monday.weekday() != 0:
            raise KakeiboError("That isn't a week.")
        month = None
        for m in {monday.isoformat()[:7], (monday + timedelta(days=6)).isoformat()[:7]}:
            if any(w["monday"] == key for w in weeks(m)):
                month = m
                break
        if not month:
            raise KakeiboError("That isn't a week.")
    else:
        raise KakeiboError("That isn't a week or a month.")
    improve = " ".join(str(improve or "").split())[:1000]
    note = " ".join(str(note or "").split())[:1000]
    if not improve and not note:
        raise KakeiboError("Write something for “How can I improve?”.")
    refl = reflections(conn, txns, month, today)
    block = refl["month"] if kind == "month" else next(w for w in refl["weeks"] if w["period"] == period)
    answers = {"numbers": block["numbers"], "improve": improve, "note": note}
    with conn:
        conn.execute("INSERT INTO kakeibo_reflections (period, answers) VALUES (?, ?) "
                     "ON CONFLICT(period) DO UPDATE SET answers = excluded.answers, updated_at = datetime('now')",
                     (period, json.dumps(answers)))
