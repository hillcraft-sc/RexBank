"""Smoke test: yearly bills (found and added), their monthly set-aside, the month plan's "Yearly bills"
line, one-off costs, and the reminder that names a bill. Hand-computed numbers.

  FIN_DATA_DIR=$(mktemp -d) .venv/bin/python smoke/yearly.py
"""

import os
import sys
import tempfile
from datetime import date, datetime, timedelta
from pathlib import Path

os.environ["FIN_DATA_DIR"] = tempfile.mkdtemp()
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import classify  # noqa: E402
import db  # noqa: E402
import kakeibo  # noqa: E402
import reminders  # noqa: E402
import yearly  # noqa: E402

failures = []


def check(ok, what):
    print(("PASS " if ok else "FAIL ") + what)
    if not ok:
        failures.append(what)


def refused(body):
    try:
        yearly.save_bill(conn, body, "t")
    except yearly.YearlyError as e:
        return str(e)
    return None


conn = db.connect("production")
conn.execute("INSERT INTO items (item_id, institution_name) VALUES ('i', 'Bank')")
conn.execute("INSERT INTO accounts (account_id, item_id, name, type, subtype) VALUES ('chk', 'i', 'Checking', 'depository', 'checking')")


def add(n, day, primary, detailed, amount, name):
    db.upsert_transaction(conn, {"transaction_id": f"t{n}", "account_id": "chk", "date": day, "name": name,
                                 "amount": amount, "iso_currency_code": "USD", "pending": False,
                                 "personal_finance_category": {"primary": primary, "detailed": detailed}})


TODAY = date(2026, 11, 30)
add(1, "2025-03-15", "GENERAL_SERVICES", "GENERAL_SERVICES_INSURANCE", 600, "AUTO INSURANCE")
add(2, "2026-03-14", "GENERAL_SERVICES", "GENERAL_SERVICES_INSURANCE", 600, "AUTO INSURANCE")
add(3, "2026-05-20", "GOVERNMENT_AND_NON_PROFIT", "GOVERNMENT_AND_NON_PROFIT_GOVERNMENT_DEPARTMENTS_AND_AGENCIES", 118, "STATE DMV REGISTRATION")
add(4, "2026-05-21", "FOOD_AND_DRINK", "FOOD_AND_DRINK_GROCERIES", 80, "GROCER")
add(5, "2026-08-10", "HOME_IMPROVEMENT", "HOME_IMPROVEMENT_REPAIR_AND_MAINTENANCE", 900, "ROOF FIX CO")
add(6, "2026-11-05", "INCOME", "INCOME_WAGES", -6000, "PAYROLL")
txns = classify.classify(conn)

# ---- found on their own -----------------------------------------------------------------------------------
b = yearly.bills(conn, txns, TODAY)
ins = [x for x in b if x["name"].upper() == "AUTO INSURANCE"]
check(len(ins) == 1 and ins[0]["detected"] and ins[0]["next_due"] == "2027-03-14" and ins[0]["per_month"] == 50
      and ins[0]["months_away"] == 4, "a yearly charge is found, due a year after the last one, 600/12 = 50 a month")
check(set(ins[0]["paid_ids"]) == {"t1", "t2"}, "…with the charges that paid it")

# ---- added by the household ---------------------------------------------------------------------------------
check(refused({"name": "", "amount": 10, "every_months": 12, "next_due": "2027-01-01"}), "a bill needs a name")
check(refused({"name": "X", "amount": 0, "every_months": 12, "next_due": "2027-01-01"}), "…and an amount")
check(refused({"name": "X", "amount": 10, "every_months": 5, "next_due": "2027-01-01"}), "…and an allowed how-often")
check(refused({"name": "X", "amount": 10, "every_months": 12, "next_due": "soon"}), "…and a real date")
yearly.save_bill(conn, {"name": "Property tax", "amount": 1200, "every_months": 6, "next_due": "2026-12-10"}, "t")
yearly.save_bill(conn, {"name": "Registration", "amount": 120, "every_months": 12, "next_due": "2026-06-01", "match": "dmv registration"}, "t")
b = {x["name"]: x for x in yearly.bills(conn, txns, TODAY)}
check(b["Property tax"]["next_due"] == "2026-12-10" and b["Property tax"]["per_month"] == 200, "an added bill: 1200 every 6 months = 200 a month")
check(b["Registration"]["next_due"] == "2027-06-01" and b["Registration"]["paid_ids"] == ["t3"],
      "a matching charge (similar amount, near the due date) pays it and moves the next due date on a year")
check(yearly.set_aside(b.values()) == 260, "set-aside: 50 + 200 + 10 = 260 a month")
check(yearly.paid_ids(conn, txns, TODAY) == {"t1", "t2", "t3"}, "every paying charge is known")

# ---- the month plan ------------------------------------------------------------------------------------------
sg = kakeibo.suggest(conn, txns, TODAY)
check(sg["set_aside"] == 260, "the suggested plan includes the yearly bills")
may = kakeibo.status(conn, txns, "2026-05", TODAY)
check(may["spent"] == 80 and may["yearly"]["paid_total"] == 118 and may["yearly"]["paid"][0]["name"].upper() == "STATE DMV REGISTRATION",
      "the month a bill is paid, it comes out of the yearly line, not a bucket (80 groceries left)")
mar = kakeibo.status(conn, txns, "2026-03", TODAY)
check(mar["spent"] == 0 and mar["yearly"]["paid_total"] == 600, "…the found insurance too")
kakeibo.save_plan(conn, "2026-11", {"income": 6000, "savings_target": 600, "set_aside": 260})
nov = kakeibo.status(conn, txns, "2026-11", TODAY)
check(nov["spend_budget"] == 5140 and nov["set_aside"] == 260, "to spend = 6000 − 600 − 260 = 5140")
kakeibo.save_plan(conn, "2026-11", {"income": 6000, "savings_target": 700})
check(kakeibo.get_plan(conn, "2026-11")["set_aside"] == 260, "a save that doesn't mention the yearly line (an older app) keeps it")
kakeibo.save_plan(conn, "2026-11", {"income": 6000, "savings_target": 700, "set_aside": ""})
check(kakeibo.get_plan(conn, "2026-11")["set_aside"] is None, "…and an empty value clears it")
oo = nov["yearly"]["one_offs"]
check(oo["total"] == 900 and oo["per_month"] == 75 and oo["top"][0]["name"].upper() == "ROOF FIX CO",
      "one-off costs over the last 12 full months, seen as one set: 900, 75 a month")

# ---- hiding a found one ------------------------------------------------------------------------------------------
yearly.hide_found(conn, "AUTO INSURANCE", True, "t")
check(not any(x["detected"] for x in yearly.bills(conn, txns, TODAY)) and yearly.hidden(conn) == ["AUTO INSURANCE"],
      "a found charge can be left out")
check(kakeibo.status(conn, txns, "2026-03", TODAY)["spent"] == 600, "…and then counts in its bucket again")
yearly.hide_found(conn, "auto insurance", False, "t")
check(any(x["detected"] for x in yearly.bills(conn, txns, TODAY)) and yearly.hidden(conn) == [], "…and put back")

# ---- edit and remove --------------------------------------------------------------------------------------------
pid = b["Property tax"]["id"]
yearly.save_bill(conn, {"id": pid, "name": "Property tax", "amount": 1300, "every_months": 6, "next_due": "2026-12-10"}, "t")
check(next(x for x in yearly.bills(conn, txns, TODAY) if x["id"] == pid)["amount"] == 1300, "an added bill can be edited")
check(yearly.delete_bill(conn, pid) and not any(x["id"] == pid for x in yearly.bills(conn, txns, TODAY)), "…and removed")

# ---- the reminder names the bill, never the amount ------------------------------------------------------------
due_reg = date(2027, 6, 1)
r = reminders._yearly_reminders(conn, due_reg - timedelta(days=28), 4, txns)
check(len(r) == 1 and "Registration" in r[0].title and "120" not in r[0].message + r[0].title,
      "four weeks before, a reminder names the bill and leaves out the amount")
check(reminders._yearly_reminders(conn, due_reg - timedelta(days=27), 4, txns) == [], "…only on that day")
cfg = reminders.config(conn)
check(cfg["kinds"]["yearly_bill"]["enabled"] and cfg["kinds"]["yearly_bill"]["weeks_before"] == 4, "the reminder is on by default, 4 weeks ahead")
try:
    reminders.save_config(conn, {"kinds": {"yearly_bill": {"enabled": True, "time": "09:00", "weeks_before": 12}}})
    check(False, "weeks before is limited to 1 to 8")
except reminders.ReminderError:
    check(True, "weeks before is limited to 1 to 8")
got = reminders.due(conn, datetime(2027, 5, 4, 9, 30), txns, None)
check(any(x.key.startswith("rem:yearly:Registration") for x in got), "…and due() sends it at its time")

print()
print("FAILED: " + "; ".join(failures) if failures else "All checks passed.")
sys.exit(1 if failures else 0)
