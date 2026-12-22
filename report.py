"""A report the household asks for: one measure, grouped one way, over any dates, narrowed by category, person or account.

It reads the same classified transactions as every other view (nothing is stored), so a correction to a category or a rename
shows here at once. Spending is net of refunds; transfers between the household's own accounts are never counted. Pending
transactions are left out, as on the other totals.
"""

import csv
import io
import json
import re
from collections import defaultdict
from datetime import date

import classify

MEASURES = {"spending": "Spending", "income": "Income"}
GROUPS = {"category": "Category", "merchant": "Merchant", "month": "Month", "person": "Person", "account": "Account"}
MAX_ROWS = 100
PERIODS = {"last3": "Last 3 months", "last6": "Last 6 months", "last12": "Last 12 months", "ytd": "This year so far", "custom": "Custom dates"}
SAVED_KEYS = ("measure", "group_by", "period", "start", "end", "categories", "person", "account")
MAX_SAVED = 50


class ReportError(ValueError):
    """Bad input. The message is safe to show."""


def _date(value, what: str) -> date:
    try:
        return date.fromisoformat(str(value))
    except ValueError:
        raise ReportError(f"{what} should be a date like 2026-03-31.") from None


def default_range(today: date, months: int = 6) -> tuple[date, date]:
    """The last `months` months, starting on the first of the month."""
    y, m = divmod(today.year * 12 + today.month - 1 - (months - 1), 12)
    return date(y, m + 1, 1), today


def period_range(period: str, today: date) -> tuple[date, date] | None:
    """The dates a named period means today (None for custom dates), so a saved report always runs on fresh dates."""
    if period in ("last3", "last6", "last12"):
        return default_range(today, int(period[4:]))
    if period == "ytd":
        return date(today.year, 1, 1), today
    return None


def build(conn, params: dict, today: date | None = None) -> dict:
    today = today or date.today()
    measure = params.get("measure") or "spending"
    group_by = params.get("group_by") or "category"
    if measure not in MEASURES:
        raise ReportError("Measure should be spending or income.")
    if group_by not in GROUPS:
        raise ReportError("Group by category, merchant, month, person or account.")
    period = params.get("period") or ""
    if period and period not in PERIODS:
        raise ReportError("Period should be one of: " + ", ".join(PERIODS) + ".")
    d_start, d_end = period_range(period, today) or default_range(today)
    if period != "custom" and period:
        pass   # a named period decides the dates; start and end are only for custom dates
    elif params.get("start"):
        d_start = _date(params["start"], "The start")
    if period in ("", "custom") and params.get("end"):
        d_end = _date(params["end"], "The end")
    if d_end < d_start:
        raise ReportError("The end date is before the start date.")
    if (d_end - d_start).days > 366 * 15:
        raise ReportError("Pick a period of up to 15 years.")
    wanted = {c.strip().lower() for c in str(params.get("categories") or "").split(",") if c.strip()}
    person, account = (params.get("person") or "").strip(), (params.get("account") or "").strip()

    names = {r["account_id"]: f"{r['institution_name']} · {r['name']}" for r in conn.execute(
        "SELECT a.account_id, a.name, i.institution_name FROM accounts a JOIN items i USING (item_id)")}
    flow = "spend" if measure == "spending" else "income"
    totals, counts = defaultdict(float), defaultdict(int)
    for t in classify.classify(conn):
        if t["flow"] != flow or t["pending"] or not d_start.isoformat() <= t["date"] <= d_end.isoformat():
            continue
        if wanted and (t.get("group") or "Other").lower() not in wanted:
            continue
        if person and t.get("spent_by") != person:
            continue
        if account and t["account_id"] != account:
            continue
        key = {"category": lambda: t.get("group") or "Other",
               "merchant": lambda: t.get("custom_name") or t.get("original_name") or classify.original_name(t),
               "month": lambda: t["date"][:7],
               "person": lambda: t.get("spent_by") or "Shared",
               "account": lambda: names.get(t["account_id"], t["account_id"])}[group_by]()
        totals[key] += t["amount"] if flow == "spend" else -t["amount"]
        counts[key] += 1
    items = [(k, round(v, 2), counts[k]) for k, v in totals.items()]
    if group_by == "month":   # in time order, with the empty months between filled in so a gap is visible
        have = {k for k, _, _ in items}
        y, m = d_start.year, d_start.month
        while (y, m) <= (d_end.year, d_end.month):
            have.add(f"{y:04d}-{m:02d}")
            y, m = (y, m + 1) if m < 12 else (y + 1, 1)
        by = {k: (v, n) for k, v, n in items}
        items = [(k, *by.get(k, (0.0, 0))) for k in sorted(have)]
    else:
        items.sort(key=lambda r: (-r[1], r[0]))
    total = round(sum(v for _, v, _ in items), 2)
    if len(items) > MAX_ROWS:
        rest = items[MAX_ROWS - 1:]
        items = items[:MAX_ROWS - 1] + [(f"{len(rest)} others", round(sum(v for _, v, _ in rest), 2), sum(n for _, _, n in rest))]
    rows = [{"key": k, "label": k, "total": v, "count": n, "share": round(v / total * 100, 1) if total else 0.0} for k, v, n in items]
    return {"measure": measure, "group_by": group_by, "start": d_start.isoformat(), "end": d_end.isoformat(),
            "total": total, "count": sum(r["count"] for r in rows), "rows": rows,
            "average": round(total / len(rows), 2) if group_by == "month" and rows else None}


# --- download ---------------------------------------------------------------------------------------------------

def _safe_cell(text) -> str:
    """A spreadsheet runs a cell that starts with = + - @ as a formula: merchant names are other people's text, so defuse them."""
    text = str(text)
    return "'" + text if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text


def to_csv(rep: dict) -> tuple[str, str]:
    """(file name, CSV text) for a built report: one row per group and a total row."""
    out = io.StringIO()
    w = csv.writer(out, lineterminator="\r\n")
    w.writerow([GROUPS[rep["group_by"]], MEASURES[rep["measure"]], "Share (%)", "Transactions"])
    for r in rep["rows"]:
        w.writerow([_safe_cell(r["label"]), f"{r['total']:.2f}", f"{r['share']:.1f}", r["count"]])
    w.writerow(["Total", f"{rep['total']:.2f}", "100.0" if rep["total"] else "0.0", rep["count"]])
    name = f"report-{rep['measure']}-by-{rep['group_by']}-{rep['start']}-to-{rep['end']}.csv"
    return re.sub(r"[^A-Za-z0-9._-]", "-", name), out.getvalue()


# --- saved reports ----------------------------------------------------------------------------------------------

def clean_params(params: dict) -> dict:
    return {k: str(params[k]).strip()[:300] for k in SAVED_KEYS if params.get(k) not in (None, "")}


def list_saved(conn) -> list[dict]:
    return [{"id": r["id"], "name": r["name"], "params": json.loads(r["params"]), "by": r["created_by"]}
            for r in conn.execute("SELECT id, name, params, created_by FROM saved_reports ORDER BY name COLLATE NOCASE")]


def save_saved(conn, name: str, params: dict, who: str | None) -> int:
    """Save (or replace, by name) a report's choices. They are checked by running it once."""
    name = " ".join((name or "").split())[:60]
    if len(name) < 2:
        raise ReportError("Give the report a name.")
    params = clean_params(params)
    build(conn, params)   # raises ReportError for anything the report would refuse
    with conn:
        if not conn.execute("SELECT 1 FROM saved_reports WHERE name = ?", (name,)).fetchone() \
                and conn.execute("SELECT COUNT(*) FROM saved_reports").fetchone()[0] >= MAX_SAVED:
            raise ReportError(f"That's the most saved reports ({MAX_SAVED}). Delete one first.")
        conn.execute("""INSERT INTO saved_reports (name, params, created_by) VALUES (?, ?, ?)
                        ON CONFLICT(name) DO UPDATE SET params = excluded.params, created_by = excluded.created_by""",
                     (name, json.dumps(params), who))
        return conn.execute("SELECT id FROM saved_reports WHERE name = ?", (name,)).fetchone()[0]


def delete_saved(conn, report_id) -> bool:
    with conn:
        return conn.execute("DELETE FROM saved_reports WHERE id = ?", (report_id,)).rowcount > 0
