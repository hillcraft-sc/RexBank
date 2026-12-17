"""Smoke test: the quarterly check-up, with hand-computed numbers.

  FIN_DATA_DIR=$(mktemp -d) .venv/bin/python smoke/audit_report.py
"""

import os
import sys
import tempfile
from datetime import date
from pathlib import Path

os.environ["FIN_DATA_DIR"] = tempfile.mkdtemp()
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import audit_report as ar  # noqa: E402
import budgets  # noqa: E402
import classify  # noqa: E402
import db  # noqa: E402
import kakeibo  # noqa: E402

failures = []


def check(ok, what):
    print(("PASS " if ok else "FAIL ") + what)
    if not ok:
        failures.append(what)


def raises(fn, *a):
    try:
        fn(*a)
    except ar.AuditError as e:
        return str(e)
    return None


# ---- quarter arithmetic --------------------------------------------------------------------------------------
check(ar.months_of("2026-Q3") == ["2026-07", "2026-08", "2026-09"] and ar.months_of("2026-Q1")[0] == "2026-01", "months of a quarter")
check(ar.previous("2026-Q1") == "2025-Q4" and ar.previous("2026-Q3") == "2026-Q2", "previous quarter, across a year end")
check(ar.quarter_of(date(2026, 12, 11)) == "2026-Q4" and ar.last_finished(date(2026, 12, 11)) == "2026-Q3"
      and ar.last_finished(date(2027, 1, 3)) == "2026-Q4", "the last finished quarter")
check(all(raises(ar.valid, q) for q in ("2026-Q5", "2026Q3", "26-Q1", "", "2026-q3")), "bad quarters are refused")
check(ar.label("2026-Q3") == "July to September 2026", "label")

conn = db.connect("production")
conn.execute("INSERT INTO items (item_id, institution_name) VALUES ('i', 'Bank')")
conn.execute("INSERT INTO accounts (account_id, item_id, name, type, subtype) VALUES ('chk', 'i', 'Checking', 'depository', 'checking')")
n = [0]


def add(day, primary, detailed, amount, name=None):
    n[0] += 1
    db.upsert_transaction(conn, {"transaction_id": f"t{n[0]}", "account_id": "chk", "date": day, "name": name or f"X{n[0]}", "amount": amount,
                                 "iso_currency_code": "USD", "pending": False,
                                 "personal_finance_category": {"primary": primary, "detailed": detailed}})


SHOP = ("GENERAL_MERCHANDISE", "GENERAL_MERCHANDISE_SUPERSTORES")
FOOD = ("FOOD_AND_DRINK", "FOOD_AND_DRINK_GROCERIES")
# Q2 2026: pay 3000 a month, groceries 300 a month. Q3: pay 3000, groceries 400, shopping 200, 200, 100.
for m in ("2026-04", "2026-05", "2026-06"):
    add(f"{m}-05", "INCOME", "INCOME_WAGES", -3000, "PAYROLL")
    add(f"{m}-10", *FOOD, 300)
for m, shop in (("2026-07", 200), ("2026-08", 200), ("2026-09", 100)):
    add(f"{m}-05", "INCOME", "INCOME_WAGES", -3000, "PAYROLL")
    add(f"{m}-10", *FOOD, 400)
    add(f"{m}-15", *SHOP, shop)
txns = classify.classify(conn)
TODAY = date(2026, 12, 11)

classify.add_category(conn, "Hobbies", "t")
for m in ("2026-07", "2026-08", "2026-09"):
    kakeibo.save_plan(conn, m, {"income": 3000, "savings_target": 300, "needs": 500, "wants": 150, "culture": 0, "extra": 0})
budgets.save(conn, "Shopping", 150, "t")
conn.executemany("INSERT INTO balance_snapshots (date, key, label, kind, category, balance) VALUES (?, ?, ?, ?, ?, ?)",
                 [("2026-06-30", "a", "Savings", "asset", "Cash", 5000), ("2026-06-30", "l", "Card", "liability", "Credit cards", 1000),
                  ("2026-09-30", "a", "Savings", "asset", "Cash", 6500), ("2026-09-30", "l", "Card", "liability", "Credit cards", 500)])
conn.executemany("INSERT INTO score_history (month, score, parts) VALUES (?, ?, '{}')", [("2026-07", 80), ("2026-09", 70)])
conn.commit()
goal_status = {"goals": [{"id": 1, "kind": "save", "kind_label": "Save up", "name": "Roof", "state": "behind", "pct": 40, "projected": "2028-01-01",
                          "target_date": "2027-06-01", "needed_per_month": 900}]}
advice = {"essentials_per_month": 2000, "savings": 3000}

r = ar.build(conn, txns, "2026-Q3", TODAY, goal_status, advice)
f = r["flow"]
check(f["income"] == 9000 and f["everyday"] == 1700 and f["debt"] == 0 and f["kept"] == 7300, f"flow ({f['income']}, {f['everyday']}, {f['kept']})")
check(f["rate"] == round(7300 / 9000, 4) and f["months"]["2026-08"]["everyday"] == 600, "saving rate and per-month figures")
check(r["previous"]["everyday"] == 900 and r["previous"]["kept"] == 8100, "the quarter before")
check(r["partial"] is False and ar.build(conn, txns, "2026-Q4", TODAY)["partial"] is True, "the current quarter is marked partial")
kb = {b["bucket"]: b for b in r["kakeibo"]["buckets"]}
check(kb["Needs"]["spent"] == 1200 and kb["Wants"]["spent"] == 500 and kb["Wants"]["planned"] == 450, "Kakeibo spent and planned by bucket")
check(kb["Wants"]["months_over"] == 2 and kb["Wants"]["over"] == ["2026-07", "2026-08"] and kb["Needs"]["months_over"] == 0, "months over plan")
bu = r["budgets"][0]
check(bu["category"] == "Shopping" and bu["months_over"] == 2 and bu["average"] == round(500 / 3, 2), "budget months over")
check(r["net_worth"] == {"from": "2026-06-30", "to": "2026-09-30", "start": 4000.0, "end": 6000.0, "change": 2000.0}, f"net worth change ({r['net_worth']})")
check([s["score"] for s in r["scores"]] == [80, 70], "score by month")
titles = [s["title"] for s in r["suggestions"]]
check(any("Wants went over plan in 2 of 3" in t for t in titles), "suggests changing a bucket that kept going over")
check(any("Shopping budget was passed in 2 of 3" in t for t in titles), "suggests changing a budget that kept being passed")
check(any("Everyday spending rose" in t for t in titles), "spending rose 89% over the quarter before")
rise = next(s for s in r["suggestions"] if "Everyday spending rose" in s["title"])
check("Shopping (up $500)" in rise["detail"] and "Food & drink (up $300)" in rise["detail"], f"the biggest increases are named ({rise['detail'][:150]})")
check(any("Roof" in t and "behind pace" in t for t in titles) and any("less than 3 months" in t for t in titles), "goal behind and thin savings")
check(any("score fell" in t for t in titles) and not any("Net worth went down" in t for t in titles), "score fall noted; net worth rise is not a problem")
check([s["severity"] for s in r["suggestions"]] == sorted((s["severity"] for s in r["suggestions"]), key=["action", "watch", "info", "good"].index), "most urgent first")
check(len(r["checklist"]) >= 5, "checklist")

calm = ar.build(conn, txns, "2026-Q2", TODAY, None, None)
check([s["severity"] for s in calm["suggestions"]] == ["info"] and "No Kakeibo plan" in calm["suggestions"][0]["title"],
      "a quiet quarter without plans only suggests making one")
empty = ar.build(conn, txns, "2025-Q1", TODAY)
check(empty["flow"]["income"] == 0 and empty["flow"]["rate"] is None and empty["previous"] is None and empty["net_worth"] is None, "an empty quarter doesn't crash")
loss = ar.build(conn, txns, "2026-Q1", TODAY)
check(loss["flow"]["rate"] is None, "no income, no rate")

# ---- storage ------------------------------------------------------------------------------------------------------
ar.save(conn, r)
check(ar.get(conn, "2026-Q3")["flow"]["kept"] == 7300 and ar.get(conn, "2026-Q2") is None, "a report is stored and read back")
check([x["quarter"] for x in ar.list_reports(conn)] == ["2026-Q3"], "listed")
r2, created = ar.generate(conn, "2026-Q3", TODAY)
check(created is False and r2["generated"] == r["generated"], "an existing finished-quarter report is kept, not rebuilt")
add("2026-09-20", *SHOP, 999)
r3, created = ar.generate(conn, "2026-Q3", TODAY, force=True)
check(created is True and r3["flow"]["everyday"] == 2699, "force rebuilds it")
check(raises(ar.generate, conn, "2027-Q1", TODAY), "a quarter that hasn't started is refused")
cur, created = ar.generate(conn, None, TODAY)
check(cur["quarter"] == "2026-Q3" and created is False, "no quarter given means the last finished one (already stored)")

if failures:
    print(f"\n{len(failures)} check(s) failed.")
    sys.exit(1)
print("\nAll checks passed.")
