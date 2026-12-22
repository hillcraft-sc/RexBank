"""Smoke test: "save more when pay rises". A raise is two higher paychecks in a row (a single bonus isn't),
the rule's share is added to Save first on request, it's then done, and a reminder only comes with a rule.

  FIN_DATA_DIR=$(mktemp -d) .venv/bin/python smoke/raises.py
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
import fin  # noqa: E402
import insights  # noqa: E402
import kakeibo  # noqa: E402
import raises  # noqa: E402
import reminders  # noqa: E402

failures = []


def check(ok, what):
    print(("PASS " if ok else "FAIL ") + what)
    if not ok:
        failures.append(what)


TODAY = date(2026, 12, 10)
conn = db.connect("production")
conn.execute("INSERT INTO items (item_id, institution_name) VALUES ('i', 'Bank')")
conn.execute("INSERT INTO accounts (account_id, item_id, name, type, subtype, balance_current) VALUES ('chk', 'i', 'Checking', 'depository', 'checking', 5000)")


def pay(n, day, amount, name="ACME PAYROLL"):
    db.upsert_transaction(conn, {"transaction_id": f"p{n}", "account_id": "chk", "date": day.isoformat(), "name": name, "amount": -amount,
                                 "iso_currency_code": "USD", "pending": False,
                                 "personal_finance_category": {"primary": "INCOME", "detailed": "INCOME_WAGES"}})


# Every 14 days: ten checks of 2000, then two of 2100.
first = TODAY - timedelta(days=14 * 11 + 3)
for i in range(12):
    pay(i, first + timedelta(days=14 * i), 2000 if i < 10 else 2100)
# Another payer with one big bonus check at the end: not a raise.
for i in range(8):
    pay(100 + i, first + timedelta(days=28 * i + 5), 1500 if i < 7 else 2500, "SIDE GIG LLC")
txns = classify.classify(conn)

found = raises.detect(txns, TODAY)
check([r["name"] for r in found] == ["ACME PAYROLL"], "two higher paychecks in a row are a raise; one bigger check isn't")
r = found[0]
check(r["old"] == 2000 and r["new"] == 2100 and r["per_month"] == round(100 * (365 / 12) / 14, 2), "rise: 100 a check every 14 days ≈ 217.26 a month")

st = raises.status(conn, txns, TODAY)
check(st["share"] == 0 and st["pending"][0]["save"] is None, "without a rule nothing is set aside")
check(not any(x.key.startswith("rem:raise") for x in reminders.due(conn, datetime(2026, 12, 10, 10, 30), txns, None)),
      "…and no reminder: it keeps a choice the household made")
tip = [i for i in insights.build(conn, fin.display_name, TODAY)["insights"] if i["id"].startswith("raise_")]
check(len(tip) == 1 and "Choose a share" in tip[0]["detail"], "the Advisor mentions the raise and where to choose a share")

try:
    raises.set_rule(conn, 40)
    check(False, "only the offered shares are allowed")
except raises.RaiseError:
    check(True, "only the offered shares are allowed")
raises.set_rule(conn, 50)
st = raises.status(conn, txns, TODAY)
check(st["share"] == 50 and st["pending"][0]["save"] == round(r["per_month"] / 2), "a 50% rule sets aside half: 109 a month")
check(any(x.key == f"rem:raise:{r['id']}" for x in reminders.due(conn, datetime(2026, 12, 10, 10, 30), txns, None)),
      "with a rule, a reminder says pay went up (no amounts)")
try:
    raises.act(conn, txns, r["id"], "2026-12", True, TODAY)
    check(False, "adding needs a plan for the month")
except raises.RaiseError:
    check(True, "adding needs a plan for the month")
kakeibo.save_plan(conn, "2026-12", {"income": 4300, "savings_target": 400, "set_aside": 30, "needs": 2000})
added = raises.act(conn, txns, r["id"], "2026-12", True, TODAY)
p = kakeibo.get_plan(conn, "2026-12")
check(added == 109 and p["savings_target"] == 509 and p["set_aside"] == 30 and p["needs"] == 2000,
      "added to Save first (400 + 109 = 509); the rest of the plan is kept")
check(raises.status(conn, txns, TODAY)["pending"] == [], "…and the raise is done")
try:
    raises.act(conn, txns, r["id"], "2026-12", True, TODAY)
    check(False, "it can't be added twice")
except raises.RaiseError:
    check(True, "it can't be added twice")

print()
print("FAILED: " + "; ".join(failures) if failures else "All checks passed.")
sys.exit(1 if failures else 0)
