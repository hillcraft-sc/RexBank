"""Smoke test: the fresh-start reminder (Dai, Milkman & Riis 2014). On by default for New Year's Day only;
"every month" adds the 1st of each month; no amounts; the setting is validated.

  FIN_DATA_DIR=$(mktemp -d) .venv/bin/python smoke/fresh_start.py
"""

import os
import sys
import tempfile
from datetime import datetime
from pathlib import Path

os.environ["FIN_DATA_DIR"] = tempfile.mkdtemp()
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import db  # noqa: E402
import reminders  # noqa: E402

failures = []


def check(ok, what):
    print(("PASS " if ok else "FAIL ") + what)
    if not ok:
        failures.append(what)


conn = db.connect("production")


def fresh(when):
    return [r for r in reminders.due(conn, when) if r.key.startswith("rem:fresh")]


jan = fresh(datetime(2027, 1, 1, 10, 30))
check(len(jan) == 1 and "new year" in jan[0].title and "$" not in jan[0].message, "New Year's Day: one nudge, no amounts")
check("add it as a goal" in jan[0].message, "with no goals yet it suggests picking one")
check(fresh(datetime(2027, 1, 1, 8, 0)) == [], "not before its time")
check(fresh(datetime(2027, 2, 1, 10, 30)) == [] and fresh(datetime(2027, 1, 2, 10, 30)) == [], "by default, only New Year's Day")
reminders.save_config(conn, {"kinds": {"fresh_start": {"enabled": True, "every": "month", "time": "10:00"}}})
feb = fresh(datetime(2027, 2, 1, 10, 30))
check(len(feb) == 1 and "fresh month" in feb[0].title and feb[0].key == "rem:fresh:2027-02-01", "every month: the 1st of February too")
conn.execute("INSERT INTO goals (kind, name, target, accounts, start_date) VALUES ('save', 'Holiday', 1000, '[]', '2027-01-01')")
check("Is there one goal to start" in fresh(datetime(2027, 3, 1, 10, 30))[0].message, "with goals it asks about starting one or saving more")
try:
    reminders.save_config(conn, {"kinds": {"fresh_start": {"enabled": True, "every": "week", "time": "10:00"}}})
    check(False, "only year or month")
except reminders.ReminderError:
    check(True, "only year or month")
reminders.save_config(conn, {"kinds": {"fresh_start": {"enabled": False, "every": "year", "time": "10:00"}}})
check(fresh(datetime(2028, 1, 1, 10, 30)) == [], "off means off")

print()
print("FAILED: " + "; ".join(failures) if failures else "All checks passed.")
sys.exit(1 if failures else 0)
