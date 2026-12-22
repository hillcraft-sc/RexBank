"""Smoke test: undo and redo for renames, recategorizing, bulk edits and splits.

  FIN_DATA_DIR=$(mktemp -d) .venv/bin/python smoke/edit_history.py
"""

import os
import sys
import tempfile
from pathlib import Path

os.environ["FIN_DATA_DIR"] = tempfile.mkdtemp()
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import budgets  # noqa: E402
import classify  # noqa: E402
import db  # noqa: E402

failures = []


def check(ok, what):
    print(("PASS " if ok else "FAIL ") + what)
    if not ok:
        failures.append(what)


conn = db.connect("production")
conn.execute("INSERT INTO items (item_id, institution_name) VALUES ('i', 'Bank')")
conn.execute("INSERT INTO accounts (account_id, item_id, name, type, subtype) VALUES ('chk', 'i', 'Checking', 'depository', 'checking')")
for i, (name, amt) in enumerate([("AMZN MKTP US*1", 40.0), ("AMZN MKTP US*1", 25.0), ("CORNER CAFE", 12.5)], 1):
    db.upsert_transaction(conn, {"transaction_id": f"t{i}", "account_id": "chk", "date": "2026-11-0%d" % i, "name": name, "amount": amt,
                                 "iso_currency_code": "USD", "pending": False,
                                 "personal_finance_category": {"primary": "GENERAL_MERCHANDISE", "detailed": "GENERAL_MERCHANDISE_OTHER_GENERAL_MERCHANDISE"}})


def name_of(tid):
    return next(t for t in classify.classify(conn, expand=False) if t["transaction_id"] == tid).get("custom_name")


h = classify.edit_history(conn)
check(h["undo"] is None and h["redo"] is None and h["entries"] == [], "a new household has nothing to undo")
check(classify.undo(conn) is None and classify.redo(conn) is None, "…and undo or redo does nothing")

classify.save_rule(conn, "merchant", "AMZN MKTP US*1", "Amazon", "", "a@example.com")
check(name_of("t1") == "Amazon", "a rename applies")
h = classify.edit_history(conn)
check(h["undo"] == "Renamed AMZN MKTP US*1 to Amazon" and h["entries"][0]["by"] == "a@example.com", "it is recorded in plain words, with who did it")
check(classify.undo(conn) == "Renamed AMZN MKTP US*1 to Amazon" and name_of("t1") != "Amazon", "undo takes the rename back")
check(classify.edit_history(conn)["redo"] is not None, "…and offers redo")
check(classify.redo(conn) is not None and name_of("t1") == "Amazon", "redo brings it back")

# changing an existing rule and undoing restores the old one, not nothing
classify.save_rule(conn, "merchant", "AMZN MKTP US*1", "Amazon Prime", "", "a@example.com")
classify.undo(conn)
check(name_of("t1") == "Amazon", "undoing a change to a rename restores the earlier name")

# bulk edit, then delete, then undo both
n = classify.save_transaction_rules(conn, ["t1", "t3"], "", "Dining out", "b@example.com")
rules = {r["match"]: r for r in classify.list_rules(conn) if r["match_type"] == "transaction"}
check(n == 2 and set(rules) == {"t1", "t3"}, "a bulk edit makes one rule per transaction")
classify.delete_rules(conn, [], ["t1", "t3"], "b@example.com")
check(not [r for r in classify.list_rules(conn) if r["match_type"] == "transaction"], "removing them clears the rules")
classify.undo(conn)
check({r["match"] for r in classify.list_rules(conn) if r["match_type"] == "transaction"} == {"t1", "t3"}, "undo puts the removed rules back")
classify.undo(conn)
check(not [r for r in classify.list_rules(conn) if r["match_type"] == "transaction"], "the next undo takes the bulk edit back too")
check(len([r for r in classify.list_rules(conn) if r["match_type"] == "merchant"]) == 1, "…and leaves the earlier rename alone")

# a new change clears what could be redone
check(classify.edit_history(conn)["redo"] is not None, "there is something to redo")
classify.save_rule(conn, "transaction", "t3", "Corner", "", "a@example.com")
check(classify.edit_history(conn)["redo"] is None and classify.redo(conn) is None, "a new change clears the redo list")

# splits
err = classify.save_split(conn, "t3", [{"amount": 10, "category": "Dining out"}, {"amount": 2.5, "category": "Groceries"}], "a@example.com")
check(err is None and conn.execute("SELECT COUNT(*) FROM txn_splits WHERE transaction_id = 't3'").fetchone()[0] == 2, "a split is saved")
check("into 2 parts" in classify.edit_history(conn)["undo"], "…and recorded")
classify.undo(conn)
check(conn.execute("SELECT COUNT(*) FROM txn_splits").fetchone()[0] == 0, "undo removes the split")
classify.redo(conn)
check(conn.execute("SELECT COUNT(*) FROM txn_splits WHERE transaction_id = 't3'").fetchone()[0] == 2, "redo brings it back")
classify.delete_split(conn, "t3", "a@example.com")
classify.undo(conn)
check(conn.execute("SELECT amount FROM txn_splits WHERE transaction_id = 't3' ORDER BY idx").fetchall()[0][0] == 10, "undoing 'put back together' restores the parts")

# limits: filling from past spending, and undoing it whole
from datetime import date  # noqa: E402

for m, (cafe, shop) in enumerate([(100, 60), (110, 60), (90, 61), (120, 62), (100, 59), (100, 58)], 5):
    for k, (nm, amt) in enumerate([("BIG GROCER", cafe * 3), ("CORNER CAFE", shop)]):
        db.upsert_transaction(conn, {"transaction_id": f"h{m}{k}", "account_id": "chk", "date": f"2026-{m:02d}-1{k}", "name": nm, "amount": float(amt),
                                     "iso_currency_code": "USD", "pending": False,
                                     "personal_finance_category": {"primary": "FOOD_AND_DRINK" if k == 0 else "GENERAL_MERCHANDISE",
                                                                   "detailed": "FOOD_AND_DRINK_GROCERIES" if k == 0 else "GENERAL_MERCHANDISE_CLOTHING_AND_ACCESSORIES"}})
TODAY = date(2026, 11, 20)
txns = classify.classify(conn)
plan = budgets.fill_plan(conn, txns, 6, False, TODAY)
check(plan["months"] == 6 and plan["rows"] and all(r["proposed"] % 5 == 0 for r in plan["rows"]), "the plan covers six full months and rounds to $5")
check(all(r["current"] is None for r in plan["rows"]) and plan["will_set"] == len(plan["rows"]), "…and proposes a limit for every category with none")
try:
    budgets.fill_plan(conn, txns, 5, False, TODAY)
    check(False, "a month count other than 3, 6 or 12 is refused")
except ValueError:
    check(True, "a month count other than 3, 6 or 12 is refused")
top = plan["rows"][0]["category"]
budgets.save(conn, top, 7, "a@example.com")
plan2 = budgets.fill_plan(conn, txns, 6, False, TODAY)
check(next(r for r in plan2["rows"] if r["category"] == top)["change"] is False, "a category that already has a limit is left alone")
check(next(r for r in budgets.fill_plan(conn, txns, 6, True, TODAY)["rows"] if r["category"] == top)["change"] is True, "…unless the person chooses to replace")
n = budgets.fill(conn, txns, 6, False, "a@example.com", TODAY)
check(n == plan2["will_set"] and budgets.list_budgets(conn)[top] == 7, "filling sets only the missing limits")
check(classify.edit_history(conn)["undo"].startswith("Filled in"), "…as one change in the history")
classify.undo(conn)
check(budgets.list_budgets(conn) == {top: 7}, "undo takes back every limit it filled, and keeps the one set before")
classify.undo(conn)
check(budgets.list_budgets(conn) == {}, "the next undo takes back a single limit change")
classify.redo(conn)
check(budgets.list_budgets(conn) == {top: 7}, "and redo brings it back")

# categories, subscriptions and a tidy-up batch
import subscriptions  # noqa: E402
import tidy  # noqa: E402

classify.add_category(conn, "Kids' activities", "a@example.com")
check(classify.edit_history(conn)["undo"] == "Added the category Kids' activities", "adding a category is recorded")
classify.undo(conn)
check(not [c for c in classify.list_custom_categories(conn) if c["name"] == "Kids' activities"], "undo removes the new category")
classify.redo(conn)
budgets.save(conn, "Kids' activities", 40, "a@example.com")
classify.save_rule(conn, "merchant", "ZZZ", "", "Dining out", "a@example.com")
classify.delete_rules(conn, [r["id"] for r in classify.list_rules(conn) if r["match"] == "ZZZ"], [], "a@example.com")
check(classify.delete_category(conn, "Kids' activities", "a@example.com") is None and "Kids' activities" not in budgets.list_budgets(conn),
      "removing an unused category also drops its limit")
classify.undo(conn)
check(any(c["name"] == "Kids' activities" for c in classify.list_custom_categories(conn)) and budgets.list_budgets(conn).get("Kids' activities") == 40,
      "undo brings back the category and its limit")

sid = subscriptions.save(conn, {"name": "StreamCo", "amount": 15.99}, "a@example.com")
subscriptions.save(conn, {"id": sid, "name": "StreamCo", "amount": 17.99}, "a@example.com")
check(conn.execute("SELECT amount FROM subscriptions WHERE id = ?", (sid,)).fetchone()[0] == 17.99, "a subscription is edited")
classify.undo(conn)
check(conn.execute("SELECT amount FROM subscriptions WHERE id = ?", (sid,)).fetchone()[0] == 15.99, "undo restores its earlier details")
subscriptions.set_status(conn, sid, "cancelled", None, "a@example.com")
check(classify.edit_history(conn)["undo"] == "Cancelled the subscription StreamCo", "cancelling is recorded")
classify.undo(conn)
check(conn.execute("SELECT status, ends_on FROM subscriptions WHERE id = ?", (sid,)).fetchone()[:] == ("active", None), "undo un-cancels it, end date included")
classify.undo(conn)
check(conn.execute("SELECT COUNT(*) FROM subscriptions").fetchone()[0] == 0, "undoing the add removes the entry")
classify.redo(conn)
check(conn.execute("SELECT name FROM subscriptions WHERE id = ?", (sid,)).fetchone()[0] == "StreamCo", "…and redo brings it back")

before_n = conn.execute("SELECT MAX(id) FROM edit_history").fetchone()[0]
n = tidy.apply(conn, [{"merchant": "ALPHA STORE", "category": "Clothing"}, {"merchant": "BETA SHOP", "category": "Clothing"}], "a@example.com")
check(n == 2 and conn.execute("SELECT MAX(id) FROM edit_history").fetchone()[0] == before_n + 1, "a tidy-up batch is one change in the history")
classify.undo(conn)
check(not [r for r in classify.list_rules(conn) if r["match"] in ("ALPHA STORE", "BETA SHOP")], "undo takes the whole batch back")

# only the last 50 are kept
for i in range(60):
    classify.save_rule(conn, "merchant", f"M{i}", f"N{i}", "", "a@example.com")
check(conn.execute("SELECT COUNT(*) FROM edit_history").fetchone()[0] == classify.HISTORY_KEEP, "only the last 50 changes are kept")

if failures:
    print(f"\n{len(failures)} failed")
    sys.exit(1)
print("\nall passed")
