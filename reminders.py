"""Reminders: gentle, scheduled nudges to do the household's money habits.

Each kind has its own switch and schedule, kept in the settings table (so it survives a
rebuild and is edited on the Reminders page). Once an hour the app asks: is anything due
right now? A reminder is due when

  - its day and time have come, and no more than 12 hours have passed (a server that was
    down all day doesn't send yesterday's reminder late);
  - it's outside quiet hours (a reminder set for the night waits for morning);
  - the thing it asks for isn't already done (no reminder to write this week's reflection
    if it's written);
  - it hasn't been sent for this period already (the alerts_sent table remembers).

Messages never contain amounts. A bill reminder can open the payee's own pay page: the
household saves an https link per bill, and the app only ever opens it, never pays.
"""

import datetime
import json
import os
import re
from dataclasses import dataclass
from urllib.parse import urlsplit

import branding
import kakeibo
import monitor
import notify
import raises
import settings
import subscriptions
import yearly

WINDOW_HOURS = 12
DEFAULT_QUIET = (21, 7)
WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]

# kind -> label, what it does, schedule shape ("weekly" | "monthly" | "bills" | "yearly" | "daily" | "fresh"), defaults
KINDS = {
    "kakeibo_week": {"label": "Weekly reflection", "shape": "weekly",
                     "help": "Nudge to look back over the week and write what to improve. Skipped if you've already written it.",
                     "default": {"enabled": True, "weekday": 6, "time": "18:00"}},
    "kakeibo_plan": {"label": "Plan the month", "shape": "monthly",
                     "help": "Nudge to make the month's plan before spending starts. Skipped if there is one.",
                     "default": {"enabled": True, "day": 1, "time": "09:00"}},
    "month_close": {"label": "Close out last month", "shape": "monthly",
                    "help": "Nudge to write last month's reflection. Skipped if you've written it.",
                    "default": {"enabled": True, "day": 2, "time": "09:00"}},
    "goal_transfer": {"label": "Move this month's savings", "shape": "monthly",
                      "help": "Nudge to make the transfers in your savings plan. Names the goals, never the amounts.",
                      "default": {"enabled": False, "day": 1, "time": "10:00"}},
    "bills": {"label": "Bills coming up", "shape": "bills",
              "help": "For each bill you add below: a nudge a few days before it usually comes out, with a link to pay it if you saved one.",
              "default": {"enabled": False, "days_before": 2, "time": "09:00"}},
    "subscription_review": {"label": "Do you still use your subscriptions?", "shape": "monthly",
                            "help": "Once a month, a nudge naming the subscriptions on your list that are due for a look: do you still use and need them? Each one has its own review interval. Skipped if none are due.",
                            "default": {"enabled": True, "day": 5, "time": "09:00"}},
    "subscription_renewal": {"label": "Subscription renewing or ending", "shape": "renewal",
                             "help": "A few days before a subscription on your list renews or ends, a nudge that names it, so there is time to cancel.",
                             "default": {"enabled": True, "days_before": 3, "time": "09:00"}},
    # Naming the specific expense is what made reminders raise saving (Karlan et al., Management Science 2016).
    "yearly_bill": {"label": "Yearly bills coming up", "shape": "yearly",
                    "help": "A few weeks before a yearly or twice-yearly bill on your Month plan is due, a nudge that names it, so the money set aside for it is ready.",
                    "default": {"enabled": True, "weeks_before": 4, "time": "09:00"}},
    # Only once the household has decided to save part of raises (raises.py): keeping a commitment made in advance.
    "raise": {"label": "Pay went up", "shape": "daily",
              "help": "When a regular paycheck goes up and you've chosen to save part of raises (Month plan), a nudge to add it to this month's savings.",
              "default": {"enabled": True, "time": "10:00"}},
    # People start on goals more often right after a fresh start: a new year, month or week, a birthday
    # (Dai, Milkman & Riis, Management Science 2014). So a nudge then to start or raise a goal.
    "fresh_start": {"label": "A fresh start", "shape": "fresh",
                    "help": "On New Year's Day (or the 1st of every month, if you choose), a nudge to start a goal or save a little more first. New beginnings are when people most often start.",
                    "default": {"enabled": True, "every": "year", "time": "10:00"}},
}
FRESH_EVERY = ("year", "month")
TIME = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


class ReminderError(ValueError):
    """Bad input. The message is safe to show."""


@dataclass
class Reminder:
    key: str
    title: str
    message: str
    tags: str = "bell"
    click: str | None = None


def _dashboard(fragment: str = "") -> str | None:
    base = notify.dashboard_url()
    return base + "/" + fragment if base else None


# --- settings ----------------------------------------------------------------------------------------

def config(conn) -> dict:
    """Every kind's settings (defaults filled in) and the quiet hours."""
    saved = settings.get(conn, "reminders", {}) or {}
    kinds = {}
    for k, spec in KINDS.items():
        kinds[k] = {**spec["default"], **{a: b for a, b in (saved.get("kinds", {}).get(k) or {}).items() if a in spec["default"]}}
    q = saved.get("quiet") or {}
    return {"kinds": kinds, "quiet": {"start": q.get("start", DEFAULT_QUIET[0]), "end": q.get("end", DEFAULT_QUIET[1])}}


def quiet(conn) -> tuple[int, int]:
    q = config(conn)["quiet"]
    return q["start"], q["end"]


def is_quiet(hour: int, start: int, end: int) -> bool:
    return (start <= hour or hour < end) if start > end else (start <= hour < end)


def save_config(conn, body: dict) -> None:
    """Validate and store the Reminders page. Unknown keys are ignored; bad values are refused."""
    out = {"kinds": {}, "quiet": {}}
    for k, spec in KINDS.items():
        cur = (body.get("kinds") or {}).get(k)
        if cur is None:
            continue
        d, new = spec["default"], {}
        new["enabled"] = bool(cur.get("enabled"))
        t = str(cur.get("time", d["time"]))
        if not TIME.match(t):
            raise ReminderError(f"“{spec['label']}”: the time should look like 18:00.")
        new["time"] = t
        if "weekday" in d:
            if not isinstance(cur.get("weekday", d["weekday"]), int) or not 0 <= cur.get("weekday", d["weekday"]) <= 6:
                raise ReminderError(f"“{spec['label']}”: pick a day of the week.")
            new["weekday"] = cur.get("weekday", d["weekday"])
        if "day" in d:
            v = cur.get("day", d["day"])
            if not isinstance(v, int) or not 1 <= v <= 28:
                raise ReminderError(f"“{spec['label']}”: the day of the month can be 1 to 28.")
            new["day"] = v
        if "days_before" in d:
            v = cur.get("days_before", d["days_before"])
            if not isinstance(v, int) or not 0 <= v <= 14:
                raise ReminderError(f"“{spec['label']}”: days before can be 0 to 14.")
            new["days_before"] = v
        if "every" in d:
            v = cur.get("every", d["every"])
            if v not in FRESH_EVERY:
                raise ReminderError(f"“{spec['label']}”: choose every year or every month.")
            new["every"] = v
        if "weeks_before" in d:
            v = cur.get("weeks_before", d["weeks_before"])
            if not isinstance(v, int) or not 1 <= v <= 8:
                raise ReminderError(f"“{spec['label']}”: weeks before can be 1 to 8.")
            new["weeks_before"] = v
        out["kinds"][k] = new
    q = body.get("quiet") or {}
    for side in ("start", "end"):
        v = q.get(side, DEFAULT_QUIET[0] if side == "start" else DEFAULT_QUIET[1])
        if not isinstance(v, int) or not 0 <= v <= 23:
            raise ReminderError("Quiet hours are whole hours from 0 to 23.")
        out["quiet"][side] = v
    cur = config(conn)
    merged = {"kinds": {**{k: v for k, v in cur["kinds"].items()}, **out["kinds"]}, "quiet": out["quiet"]}
    settings.put(conn, reminders=merged)


# --- bills ----------------------------------------------------------------------------------------------------

def list_bills(conn) -> list[dict]:
    return [dict(r) for r in conn.execute("SELECT name, url FROM pay_links ORDER BY name COLLATE NOCASE")]


def save_bill(conn, name: str, url: str | None) -> None:
    name = " ".join(str(name or "").split())
    if not 2 <= len(name) <= 60:
        raise ReminderError("Enter the bill's name as it appears in Repeating charges (2 to 60 characters).")
    url = (url or "").strip() or None
    if url:
        parts = urlsplit(url)
        if len(url) > 300 or parts.scheme != "https" or not parts.hostname or parts.username or parts.password:
            raise ReminderError("The pay link must be a web address starting with https:// and no more than 300 characters.")
    with conn:
        conn.execute("INSERT INTO pay_links (name, url) VALUES (?, ?) ON CONFLICT(name) DO UPDATE SET url = excluded.url", (name, url))


def remove_bill(conn, name: str) -> bool:
    with conn:
        return conn.execute("DELETE FROM pay_links WHERE name = ?", (name,)).rowcount > 0


def _next_due(last: str, today: datetime.date) -> datetime.date:
    """When a monthly bill whose last charge was on `last` will probably come out next."""
    day = int(last[8:10])
    y, m = today.year, today.month
    for _ in range(2):
        d = datetime.date(y, m, min(day, _month_days(y, m)))
        if d >= today:
            return d
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return d


def _month_days(y: int, m: int) -> int:
    return (datetime.date(y + (m == 12), m % 12 + 1, 1) - datetime.timedelta(days=1)).day


# --- what's due -------------------------------------------------------------------------------------------------

def _scheduled(spec_shape: str, cfg: dict, now: datetime.datetime) -> datetime.datetime | None:
    """Today's send time for a weekly or monthly reminder, or None if today isn't its day."""
    h, m = map(int, cfg["time"].split(":"))
    if spec_shape == "weekly" and now.weekday() != cfg["weekday"]:
        return None
    if spec_shape == "monthly" and now.day != cfg["day"]:
        return None
    return now.replace(hour=h, minute=m, second=0, microsecond=0)


def due(conn, now: datetime.datetime, txns=None, display_name=None) -> list[Reminder]:
    """The reminders that should go out at `now` (local time). Doesn't send or record anything."""
    cfg = config(conn)
    qs, qe = cfg["quiet"]["start"], cfg["quiet"]["end"]
    if is_quiet(now.hour, qs, qe):
        return []
    today = now.date()
    out = []
    for kind, spec in KINDS.items():
        c = cfg["kinds"][kind]
        if not c["enabled"]:
            continue
        if spec["shape"] in ("weekly", "monthly"):
            at = _scheduled(spec["shape"], c, now)
            if at is None or not (at <= now < at + datetime.timedelta(hours=WINDOW_HOURS)):
                continue
        else:
            at = now.replace(hour=int(c["time"][:2]), minute=int(c["time"][3:]), second=0, microsecond=0)
            if not (at <= now < at + datetime.timedelta(hours=WINDOW_HOURS)):
                continue
        month = f"{today.year}-{today.month:02d}"
        if kind == "kakeibo_week":
            monday = today - datetime.timedelta(days=today.weekday())
            if not conn.execute("SELECT 1 FROM kakeibo_reflections WHERE period = ?", (f"week:{monday.isoformat()}",)).fetchone():
                out.append(Reminder(f"rem:{kind}:{monday.isoformat()}", f"{branding.APP_NAME}: weekly reflection",
                                    "Take a few minutes to look back over the week and write how you can improve.", "pencil2", _dashboard("#kakeibo")))
        elif kind == "kakeibo_plan":
            if kakeibo.get_plan(conn, month) is None:
                out.append(Reminder(f"rem:{kind}:{month}", f"{branding.APP_NAME}: plan the month",
                                    "No plan for this month yet. Decide what comes in, what you'll save first, and how to share the rest.",
                                    "calendar", _dashboard("#kakeibo")))
        elif kind == "month_close":
            prev = (today.replace(day=1) - datetime.timedelta(days=1)).strftime("%Y-%m")
            if not conn.execute("SELECT 1 FROM kakeibo_reflections WHERE period = ?", (f"month:{prev}",)).fetchone() \
                    and conn.execute("SELECT 1 FROM transactions WHERE date LIKE ? LIMIT 1", (prev + "%",)).fetchone():
                out.append(Reminder(f"rem:{kind}:{prev}", f"{branding.APP_NAME}: close out last month",
                                    "Last month is over. Look at how it went and write what to do differently.", "memo", _dashboard("#kakeibo")))
        elif kind == "goal_transfer":
            names = [r["name"] for r in conn.execute("SELECT name FROM goals WHERE kind IN ('save', 'payoff') ORDER BY sort, id")]
            plan = kakeibo.get_plan(conn, month) or {}
            bills = [b["name"] for b in yearly.bills(conn, txns, today)] if txns is not None and plan.get("set_aside") else []
            if names or bills:
                text = ("Time to make this month's transfers for: " + ", ".join(names[:6]) + ("…" if len(names) > 6 else "") + "." if names
                        else "Time to make this month's transfers.")
                if bills:
                    text += " Also set aside for yearly bills: " + ", ".join(bills[:4]) + ("…" if len(bills) > 4 else "") + "."
                out.append(Reminder(f"rem:{kind}:{month}", f"{branding.APP_NAME}: move this month's savings", text,
                                    "moneybag", _dashboard("#goals")))
        elif kind == "bills":
            out.extend(_bill_reminders(conn, today, c["days_before"], txns, display_name))
        elif kind == "yearly_bill":
            out.extend(_yearly_reminders(conn, today, c["weeks_before"], txns))
        elif kind == "subscription_review":
            names = [r["name"] for r in subscriptions.due_for_review(conn, today)]
            if names:
                text = ("Time to look at: " + ", ".join(names[:5]) + ("…" if len(names) > 5 else "") +
                        ". Do you still use and need each one? Mark it reviewed, or cancel it.")
                out.append(Reminder(f"rem:{kind}:{month}", f"{branding.APP_NAME}: still using your subscriptions?", text,
                                    "mag", _dashboard("#subscriptions")))
        elif kind == "subscription_renewal":
            for r in subscriptions.upcoming(conn, today, c["days_before"]):
                d = datetime.date.fromisoformat(r["on"])
                when = f"{d.strftime('%B')} {d.day}{_ord(d.day)}"
                text = (f"{r['name']} {'renews' if r['kind'] == 'renews' else 'ends'} around {when}. " +
                        ("Cancel before then if you no longer need it." if r["kind"] == "renews" and r["auto_renews"]
                         else "Decide whether you want to keep it."))
                out.append(Reminder(f"rem:subrenew:{r['id']}:{r['kind']}:{r['on']}", f"{branding.APP_NAME}: {r['name']} {'renews' if r['kind'] == 'renews' else 'ends'} soon",
                                    text, "calendar", _dashboard("#subscriptions")))
        elif kind == "fresh_start":
            r = _fresh_start(conn, today, c["every"])
            if r:
                out.append(r)
        elif kind == "raise" and txns is not None:
            st = raises.status(conn, txns, today)
            if st["share"]:
                for r in st["pending"]:
                    out.append(Reminder(f"rem:raise:{r['id']}", f"{branding.APP_NAME}: pay went up",
                                        f"A paycheck from {r['name']} went up. You decided to save part of every raise: "
                                        "open the Month plan to add it to this month's savings.", "chart_with_upwards_trend",
                                        _dashboard("#kakeibo")))
    return out


def _fresh_start(conn, today: datetime.date, every: str) -> Reminder | None:
    """On January 1st (or every 1st), invite starting a goal or saving more first. No amounts."""
    if today.day != 1 or (every == "year" and today.month != 1):
        return None
    has_goal = conn.execute("SELECT 1 FROM goals WHERE kind IN ('save', 'payoff') LIMIT 1").fetchone()
    if today.month == 1:
        title, text = f"{branding.APP_NAME}: a new year", "A new year is a natural moment to start. "
    else:
        title, text = f"{branding.APP_NAME}: a fresh month", "A new month is a good moment for a fresh start. "
    text += ("Is there one goal to start, or can you save a little more first this month?" if has_goal else
             "Pick one thing to save for and add it as a goal: one goal at a time is easiest to keep.")
    return Reminder(f"rem:fresh:{today.isoformat()}", title, text, "sunrise", _dashboard("#goals"))


def _yearly_reminders(conn, today, weeks_before, txns) -> list[Reminder]:
    """One nudge per yearly bill, weeks_before its next due date, naming it (never the amount)."""
    if txns is None:
        return []
    out = []
    for b in yearly.bills(conn, txns, today):
        due_on = datetime.date.fromisoformat(b["next_due"])
        if (due_on - today).days != weeks_before * 7:
            continue
        when = f"{due_on.strftime('%B')} {due_on.day}{_ord(due_on.day)}"
        out.append(Reminder(f"rem:yearly:{b['name']}:{b['next_due']}", f"{branding.APP_NAME}: {b['name']} due in {weeks_before} week{'s' if weeks_before != 1 else ''}",
                            f"{b['name']} is due around {when}. Check that the money set aside for it is ready.",
                            "calendar", _dashboard("#kakeibo")))
    return out


def _bill_reminders(conn, today, days_before, txns, display_name) -> list[Reminder]:
    bills = list_bills(conn)
    if not bills or txns is None:
        return []
    import insights
    found = {r["name"].lower(): r for r in insights.detect_recurring(txns, today, display_name) if r["freq"] == "Monthly" and r["status"] != "stopped?"}
    out = []
    for b in bills:
        r = found.get(b["name"].lower())
        if not r:
            continue
        d = _next_due(r["last_date"], today)
        gap = (d - today).days
        if gap == days_before and r["last_date"] < (d - datetime.timedelta(days=15)).isoformat():
            when = "today" if gap == 0 else "tomorrow" if gap == 1 else f"in {gap} days"
            out.append(Reminder(f"rem:bill:{b['name']}:{d.isoformat()}", f"{branding.APP_NAME}: {b['name']} due {when}",
                                f"{b['name']} usually comes out on the {d.day}{_ord(d.day)}." + (" Tap to open its pay page." if b["url"] else ""),
                                "credit_card", b["url"] or _dashboard("")))
    return out


def _ord(n: int) -> str:
    return "th" if 11 <= n % 100 <= 13 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")


def run(conn, now: datetime.datetime | None = None, send=None, txns=None, display_name=None) -> list[str]:
    """Send what's due, once each. Returns the titles sent."""
    import settings
    send = send or notify.send
    now = now or settings.local_now(conn)   # the household's clock
    sent = []
    for r in due(conn, now, txns, display_name):
        if not monitor._due(conn, r.key, 24 * 400):
            continue
        send(r.title, r.message, tags=r.tags, click=r.click)
        monitor._mark(conn, r.key)
        sent.append(r.title)
    return sent


def test_message() -> tuple[str, str]:
    return f"{branding.APP_NAME}: test reminder", "If you can read this, reminders reach you."
