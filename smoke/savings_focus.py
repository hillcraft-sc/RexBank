"""Smoke test: one goal at a time in the savings plan, and the smallest-balance-first debt comparison.

  FIN_DATA_DIR=$(mktemp -d) .venv/bin/python smoke/savings_focus.py
"""

import os
import sys
import tempfile
from datetime import date
from pathlib import Path

os.environ["FIN_DATA_DIR"] = tempfile.mkdtemp()
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import db  # noqa: E402
import insights  # noqa: E402
import savings_plan  # noqa: E402
import settings  # noqa: E402

failures = []


def check(ok, what):
    print(("PASS " if ok else "FAIL ") + what)
    if not ok:
        failures.append(what)


TODAY = date(2026, 12, 10)


def goal(i, name, remaining, due=None):
    return {"id": i, "name": name, "kind": "save", "remaining": remaining, "target_date": due, "state": "behind"}


goals = [goal(1, "Holiday", 1200), goal(2, "Car", 3000, "2027-12-01"), goal(3, "Laptop", 600, "2027-03-01")]
shared = savings_plan.build(goals, 500, today=TODAY)
check(not shared["focus"] and sum(1 for i in shared["items"] if i["allocated"] > 0) == 3, "shared: every goal gets some")
f = savings_plan.build(goals, 500, today=TODAY, focus=True)
names = [i["name"] for i in f["items"]]
check(f["focus"] and names == ["Laptop", "Car", "Holiday"], "focus order: dated goals by date, then the rest")
check([i["allocated"] for i in f["items"]] == [500, 0, 0], "focus: the whole amount goes to the first goal")
check([i["months"] for i in f["items"]] == [1.2, 7.2, 9.6], "finish dates count the goals ahead (600, then 3000, then 1200 at 500/month)")
check([i["status"] for i in f["items"]] == ["on time", "queued", "queued"] and all(i.get("on_time") is not False for i in f["items"]),
      "queued goals wait their turn, and dated ones still arrive on time")
check("all $500 a month goes to Laptop" in f["notes"][0], "the plan says which goal comes first")
late = savings_plan.build(goals, 250, today=TODAY, focus=True)   # Laptop in 2.4 months, Car 12 months later
check([i["name"] for i in late["items"] if i["status"] == "short"] == ["Car"] and "Car would arrive after its target date" in " ".join(late["notes"]),
      "at a lower amount, a dated goal that would arrive late says so")
check(savings_plan.build(goals, 0, today=TODAY, focus=True)["items"][0]["status"] == "unfunded", "no amount: nothing funded")
conn = db.connect("production")
check(savings_plan.focus_on(conn) is False, "focus is off until chosen")
settings.put(conn, savings_focus=True)
check(savings_plan.focus_on(conn) is True, "…and stays on once chosen")

# Smallest balance first: a small, cheap loan and a large, dear one.
debts = [{"name": "Car loan", "balance": 2000, "apr": 4, "payment": 150},
         {"name": "Personal loan", "balance": 9000, "apr": 14, "payment": 250}]
a = insights.payoff_order(debts, ["Personal loan", "Car loan"], 200, TODAY)
b = insights.payoff_order(debts, ["Car loan", "Personal loan"], 200, TODAY)
check(b["closed"]["Car loan"] < a["closed"]["Car loan"], f"smallest first closes the car loan sooner ({b['closed']['Car loan']} vs {a['closed']['Car loan']} months)")
check(b["interest"] > a["interest"], f"…and costs more interest ({b['interest']:.0f} vs {a['interest']:.0f})")
total_paid = sum(d["balance"] for d in debts) + a["interest"]
check(abs(total_paid - (sum(d["payment"] for d in debts) + 200) * (a["months"] - 1)) < sum(d["payment"] for d in debts) + 200,
      "the same total goes out each month until the last")
check(insights.payoff_order([{"name": "x", "balance": 10000, "apr": 30, "payment": 50}], ["x"], 0, TODAY) is None,
      "a payment that never catches up: None")

# End to end: two loans on the Household page, paid from checking; the Advisor shows both orders.
import fin  # noqa: E402
import profiles  # noqa: E402
conn.execute("INSERT INTO items (item_id, institution_name) VALUES ('i', 'Bank')")
conn.execute("INSERT INTO accounts (account_id, item_id, name, type, subtype, balance_current) VALUES ('chk', 'i', 'Checking', 'depository', 'checking', 4000)")
profiles.save_loans(conn, [{"name": "Car loan", "type": "auto", "match": "CAR LENDER", "balance": 2000, "apr": 4},
                           {"name": "Personal loan", "type": "personal", "match": "LOAN CO", "balance": 9000, "apr": 14}], "t")
n = 0
for m in ("2026-08", "2026-09", "2026-10", "2026-11"):
    for name, amt, cat in (("PAYROLL", -5000, ("INCOME", "INCOME_WAGES")), ("CAR LENDER", 150, ("LOAN_PAYMENTS", "LOAN_PAYMENTS_CAR_PAYMENT")),
                           ("LOAN CO", 250, ("LOAN_PAYMENTS", "LOAN_PAYMENTS_PERSONAL_LOAN_PAYMENT"))):
        n += 1
        db.upsert_transaction(conn, {"transaction_id": f"t{n}", "account_id": "chk", "date": f"{m}-05", "name": name, "amount": amt,
                                     "iso_currency_code": "USD", "pending": False,
                                     "personal_finance_category": {"primary": cat[0], "detailed": cat[1]}})
ins = {i["id"]: i for i in insights.build(conn, fin.display_name, TODAY)["insights"]}
check("avalanche" in ins and "Personal loan" in ins["avalanche"]["title"], "highest rate first: the personal loan")
sb = ins.get("snowball")
check(sb is not None and "Car loan" in sb["title"] and f"in {b['closed']['Car loan']} months" in sb["title"]
      and "more in interest" in sb["detail"], "and the smallest-first option beside it, with its interest cost")

print()
print("FAILED: " + "; ".join(failures) if failures else "All checks passed.")
sys.exit(1 if failures else 0)
