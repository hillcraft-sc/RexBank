"""Save more when pay rises.

A household can decide ahead of time to save a share of any raise ("when pay goes up, put half of the
increase toward savings"). The app notices when a regular paycheck goes up and keeps it: it shows the
raise and the amount the rule sets aside on the Month plan, where one click adds it to the month's
"Save first", and a reminder says when one shows up. Without a rule, the Advisor mentions the raise.

Why: in Thaler & Benartzi's "Save More Tomorrow" (Journal of Political Economy 2004), employees who
committed in advance to save part of future raises went from 3.5% to 13.6% of pay saved over 40 months,
and most stayed in through four raises. The Department of Labor's CLEAR review rates the causal evidence
low (joiners and non-joiners weren't comparable), so the app presents it as the household's own choice.

A raise is two paychecks in a row from the same payer, each at least 2% (and 20) above the median of the
paychecks in the six months before; one large check alone (a bonus) doesn't count. Only regular streams
(at least six paychecks, at most about monthly) are looked at. Derived on read; only the rule and the
raises already acted on are stored (settings: raise_rule, raises_done).
"""

import statistics
from datetime import date, timedelta

import classify
import settings

SHARES = (0, 25, 50, 75, 100)
LOOKBACK = 300      # days of paychecks to look at
MIN_RISE = 0.02


class RaiseError(ValueError):
    """Bad input. The message is safe to show."""


def _name(t) -> str:
    return t.get("custom_name") or classify.original_name(t)


def detect(txns, today: date | None = None) -> list[dict]:
    """Paycheck streams whose last two checks went up. Each: id, name, old and new per-check amounts,
    per_month (the rise over a month at this cadence), and since (the first higher check)."""
    today = today or date.today()
    since = (today - timedelta(days=LOOKBACK)).isoformat()
    streams = {}
    for t in txns:
        if t["flow"] == "income" and not t["pending"] and t["amount"] < 0 and t["date"] >= since:
            streams.setdefault(_name(t), []).append(t)
    out = []
    for name, ts in streams.items():
        ts.sort(key=lambda t: t["date"])
        if len(ts) < 6:
            continue
        dates = [date.fromisoformat(t["date"]) for t in ts]
        gaps = [(b - a).days for a, b in zip(dates, dates[1:]) if (b - a).days > 2]
        if not gaps:
            continue
        cadence = statistics.median(gaps)
        if cadence > 35 or (today - dates[-1]).days > cadence * 2 + 7:   # irregular, or stopped
            continue
        recent = ts[-2:]
        first_new = date.fromisoformat(recent[0]["date"])
        before = [-t["amount"] for t in ts[:-2] if first_new - timedelta(days=183) <= date.fromisoformat(t["date"]) < first_new - timedelta(days=2)]
        if len(before) < 3:
            continue
        old = statistics.median(before)
        new_checks = [-t["amount"] for t in recent]
        if not all(a >= old * (1 + MIN_RISE) and a - old >= 20 for a in new_checks):
            continue
        new = statistics.median(new_checks)
        per_month = (new - old) * (365 / 12) / cadence
        out.append({"id": f"{name}:{recent[0]['date']}", "name": name, "old": round(old, 2), "new": round(new, 2),
                    "per_month": round(per_month, 2), "since": recent[0]["date"]})
    return sorted(out, key=lambda r: r["since"])


def rule(conn) -> int:
    """The share of a raise (percent) the household decided to save; 0 if none."""
    v = (settings.get(conn, "raise_rule") or {}).get("share", 0)
    return v if v in SHARES else 0


def set_rule(conn, share) -> None:
    if share not in SHARES:
        raise RaiseError("Pick a share: none, 25%, 50%, 75% or all of it.")
    settings.put(conn, raise_rule={"share": share})


def done(conn) -> set[str]:
    return set(settings.get(conn, "raises_done") or [])


def status(conn, txns, today: date | None = None) -> dict:
    """The rule, and raises not yet acted on, each with what the rule would set aside each month."""
    share = rule(conn)
    seen = done(conn)
    pending = [{**r, "save": round(r["per_month"] * share / 100) if share else None}
               for r in detect(txns, today) if r["id"] not in seen]
    return {"share": share, "shares": list(SHARES), "pending": pending}


def act(conn, txns, raise_id: str, month: str, add_to_plan: bool, today: date | None = None) -> float:
    """Mark a raise as dealt with; with add_to_plan, add the rule's share of it to the month's Save first.
    Returns the amount added (0 when only dismissed)."""
    import kakeibo
    r = next((x for x in status(conn, txns, today)["pending"] if x["id"] == raise_id), None)
    if not r:
        raise RaiseError("That raise isn't waiting any more. Reload and try again.")
    added = 0.0
    if add_to_plan:
        if not r["save"]:
            raise RaiseError("Choose how much of a raise to save first.")
        plan = kakeibo.get_plan(conn, month)
        if not plan:
            raise RaiseError("Make this month's plan first, then add the raise to it.")
        body = {k: plan.get(k) for k in ("income", "needs", "wants", "culture", "extra", "set_aside", "intention")}
        body["savings_target"] = round((plan.get("savings_target") or 0) + r["save"], 2)
        kakeibo.save_plan(conn, month, body)
        added = r["save"]
    settings.put(conn, raises_done=sorted(done(conn) | {raise_id})[-50:])
    return added
