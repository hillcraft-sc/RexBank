"""Smoke test: when reminders are due, once only, never at night, never when the thing is done.

  FIN_DATA_DIR=$(mktemp -d) .venv/bin/python smoke/reminders.py
"""

import os
import sys
import tempfile
from datetime import date, datetime
from pathlib import Path

os.environ["FIN_DATA_DIR"] = tempfile.mkdtemp()
os.environ.pop("DASHBOARD_URL", None)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import classify  # noqa: E402
import db  # noqa: E402
import kakeibo  # noqa: E402
import reminders as rem  # noqa: E402

failures = []


def check(ok, what):
    print(("PASS " if ok else "FAIL ") + what)
    if not ok:
        failures.append(what)


def raises(fn, *a, **k):
    try:
        fn(*a, **k)
    except rem.ReminderError as e:
        return str(e)
    return None


conn = db.connect("production")
conn.execute("INSERT INTO items (item_id, institution_name) VALUES ('i', 'Bank')")
conn.execute("INSERT INTO accounts (account_id, item_id, name, type, subtype) VALUES ('chk', 'i', 'Checking', 'depository', 'checking')")
n = [0]


def add(day, amount, name, primary="RENT_AND_UTILITIES", detailed="RENT_AND_UTILITIES_INTERNET_AND_CABLE"):
    n[0] += 1
    db.upsert_transaction(conn, {"transaction_id": f"t{n[0]}", "account_id": "chk", "date": day, "name": name, "amount": amount,
                                 "iso_currency_code": "USD", "pending": False,
                                 "personal_finance_category": {"primary": primary, "detailed": detailed}})


# 2026-12-06 is a Sunday; 2026-12-01 a Tuesday.
SUN_EVENING = datetime(2026, 12, 6, 18, 30)
c = rem.config(conn)
check(c["kinds"]["kakeibo_week"]["enabled"] and not c["kinds"]["bills"]["enabled"] and c["quiet"] == {"start": 21, "end": 7}, "defaults")

# ---- weekly reflection ------------------------------------------------------------------------------------------------
sent = []
send = lambda t, m, tags="", click=None: sent.append((t, m, click))
check([r.key for r in rem.due(conn, SUN_EVENING)] == ["rem:kakeibo_week:2026-11-30"], "Sunday 18:30: the weekly reflection is due (keyed by the week's Monday)")
check(rem.due(conn, datetime(2026, 12, 6, 17, 59)) == [], "not before its time")
check(rem.due(conn, datetime(2026, 12, 7, 18, 30)) == [], "not on another day")
check(rem.due(conn, datetime(2026, 12, 7, 6, 30)) == [], "…and a Monday morning doesn't reach back to Sunday evening")
check([r.key for r in rem.due(conn, datetime(2026, 12, 6, 23, 0))] == [], "inside quiet hours nothing is sent")
check(rem.run(conn, SUN_EVENING, send) == ["RexBank: weekly reflection"] and len(sent) == 1, "run sends it")
check(rem.run(conn, SUN_EVENING.replace(minute=45), send) == [] and len(sent) == 1, "…once only")
check(all("$" not in m and not any(ch.isdigit() for ch in m) for _, m, _ in sent), "no amounts or numbers in the message")
conn.execute("INSERT INTO kakeibo_reflections (period, answers) VALUES ('week:2026-12-07', '{}')")
check(rem.due(conn, datetime(2026, 12, 13, 18, 30)) == [r for r in rem.due(conn, datetime(2026, 12, 13, 18, 30)) if r.key != "rem:kakeibo_week:2026-12-07"],
      "a written reflection isn't reminded")
check([r.key for r in rem.due(conn, datetime(2026, 12, 13, 18, 30))] == [], "…the following Sunday has nothing else due")

# ---- monthly --------------------------------------------------------------------------------------------------------------
add("2026-11-10", 50, "SOMETHING")
d1 = datetime(2026, 12, 1, 9, 30)
check([r.key for r in rem.due(conn, d1)] == ["rem:kakeibo_plan:2026-12"], "the 1st: plan the month (last month's close-out waits for the 2nd)")
kakeibo.save_plan(conn, "2026-12", {"income": 1})
check(rem.due(conn, d1) == [], "a plan exists: no reminder")
d2 = datetime(2026, 12, 2, 9, 30)
check([r.key for r in rem.due(conn, d2)] == ["rem:month_close:2026-11"], "the 2nd: close out November")
conn.execute("INSERT INTO kakeibo_reflections (period, answers) VALUES ('month:2026-11', '{}')")
check(rem.due(conn, d2) == [], "…not if it's written")
check(rem.due(conn, datetime(2027, 2, 2, 9, 30)) == [], "…and not for a month with no data at all")

# ---- goals, settings ---------------------------------------------------------------------------------------------------------
check(raises(rem.save_config, conn, {"kinds": {"goal_transfer": {"enabled": True, "time": "9am"}}}) and
      raises(rem.save_config, conn, {"kinds": {"goal_transfer": {"enabled": True, "time": "09:00", "day": 31}}}) and
      raises(rem.save_config, conn, {"kinds": {"kakeibo_week": {"enabled": True, "time": "09:00", "weekday": 9}}}) and
      raises(rem.save_config, conn, {"kinds": {}, "quiet": {"start": 25}}) and
      raises(rem.save_config, conn, {"kinds": {"bills": {"enabled": True, "time": "09:00", "days_before": 40}}}), "bad times, days and hours are refused")
check(rem.config(conn)["kinds"]["goal_transfer"]["enabled"] is False, "…and nothing was saved")
rem.save_config(conn, {"kinds": {"goal_transfer": {"enabled": True, "time": "10:00", "day": 1}}, "quiet": {"start": 22, "end": 8}})
d1b = datetime(2026, 12, 1, 10, 30)
check(rem.due(conn, d1b) == [], "no goals yet: nothing to move")
conn.execute("INSERT INTO goals (kind, name, target, accounts, start_date, created_by, updated_by, sort) VALUES ('save', 'Roof', 5000, '[]', '2026-01-01', 't', 't', 1)")
conn.commit()
r = rem.due(conn, d1b)
check([x.key for x in r] == ["rem:goal_transfer:2026-12"] and "Roof" in r[0].message, "goal transfer names the goal")
check(rem.due(conn, datetime(2026, 12, 1, 7, 30)) == [], "custom quiet hours apply (22 to 8)")
check(rem.config(conn)["kinds"]["kakeibo_week"]["weekday"] == 6, "saving one kind keeps the others")
check(rem.is_quiet(23, 21, 7) and rem.is_quiet(3, 21, 7) and not rem.is_quiet(12, 21, 7) and rem.is_quiet(1, 0, 5) and not rem.is_quiet(5, 0, 5), "quiet-hours arithmetic")

# ---- bills -----------------------------------------------------------------------------------------------------------------------
for m in ("2026-08", "2026-09", "2026-10", "2026-11"):
    add(f"{m}-14", 60, "FASTNET INTERNET")
txns = classify.classify(conn)
disp = lambda t: t.get("custom_name") or classify.original_name(t)
check(raises(rem.save_bill, conn, "Fastnet", "http://pay.example") and raises(rem.save_bill, conn, "Fastnet", "https://user:pw@pay.example")
      and raises(rem.save_bill, conn, "Fastnet", "javascript:alert(1)") and raises(rem.save_bill, conn, "x", None), "bill names and links are checked (https only, no embedded login)")
rem.save_bill(conn, "fastnet internet", "https://pay.fastnet.example/login")
rem.save_config(conn, {"kinds": {"bills": {"enabled": True, "time": "09:00", "days_before": 2}}, "quiet": {"start": 21, "end": 7}})
b = rem.due(conn, datetime(2026, 12, 12, 9, 30), txns, disp)
check(len(b) == 1 and b[0].key == "rem:bill:fastnet internet:2026-12-14" and b[0].click == "https://pay.fastnet.example/login" and "in 2 days" in b[0].title, f"bill reminder two days ahead with its pay link ({[x.title for x in b]})")
check(rem.due(conn, datetime(2026, 12, 11, 9, 30), txns, disp) == [] and rem.due(conn, datetime(2026, 12, 13, 9, 30), txns, disp) == [], "…only on the day set")
add("2026-12-14", 60, "FASTNET INTERNET")
check(rem.due(conn, datetime(2026, 12, 12, 9, 30), classify.classify(conn), disp) == [], "a bill already paid this month isn't reminded")
check(rem.due(conn, datetime(2026, 12, 12, 9, 30), None, disp) == [], "without transactions, bill reminders are skipped quietly")
rem.remove_bill(conn, "fastnet internet")
check(rem.list_bills(conn) == [], "a bill can be removed")
check(rem._next_due("2026-01-31", date(2026, 2, 10)) == date(2026, 2, 28) and rem._next_due("2026-11-14", date(2026, 12, 15)) == date(2027, 1, 14),
      "next due date: short months and year end")

if failures:
    print(f"\n{len(failures)} check(s) failed.")
    sys.exit(1)
print("\nAll checks passed.")
