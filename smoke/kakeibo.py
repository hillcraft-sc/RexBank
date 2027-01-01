"""Smoke test: Kakeibo buckets, weeks, plan, status and reflections, with hand-computed numbers.

  FIN_DATA_DIR=$(mktemp -d) .venv/bin/python smoke/kakeibo.py
"""

import os
import sys
import tempfile
from datetime import date, timedelta
from pathlib import Path

os.environ["FIN_DATA_DIR"] = tempfile.mkdtemp()
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import classify  # noqa: E402
import db  # noqa: E402
import kakeibo  # noqa: E402

failures = []


def check(ok, what):
    print(("PASS " if ok else "FAIL ") + what)
    if not ok:
        failures.append(what)


def raises(fn, *a, **k):
    try:
        fn(*a, **k)
    except kakeibo.KakeiboError as e:
        return str(e)
    return None


conn = db.connect("production")
conn.execute("INSERT INTO items (item_id, institution_name) VALUES ('i', 'Bank')")
conn.execute("INSERT INTO accounts (account_id, item_id, name, type, subtype) VALUES ('chk', 'i', 'Checking', 'depository', 'checking')")


conn.execute("INSERT INTO accounts (account_id, item_id, name, type, subtype) VALUES ('card', 'i', 'Card', 'credit', 'credit card')")


def add(n, day, primary, detailed, amount, name=None, pending=False, acct="chk"):
    db.upsert_transaction(conn, {"transaction_id": f"t{n}", "account_id": acct, "date": day, "name": name or f"X{n}",
                                 "amount": amount, "iso_currency_code": "USD", "pending": pending,
                                 "personal_finance_category": {"primary": primary, "detailed": detailed}})


# November 2026 starts on a Sunday. Hand totals: Needs 100+200+500 = 800, Wants 60-10 = 50,
# Culture 40, Extra 15, spending 905; the 300 card payment is not a purchase and is left out.
add(1, "2026-11-01", "LOAN_PAYMENTS", "LOAN_PAYMENTS_MORTGAGE_PAYMENT", 500)
add(2, "2026-11-03", "FOOD_AND_DRINK", "FOOD_AND_DRINK_GROCERIES", 100)
add(3, "2026-11-10", "RENT_AND_UTILITIES", "RENT_AND_UTILITIES_GAS_AND_ELECTRICITY", 200)
add(4, "2026-11-17", "ENTERTAINMENT", "ENTERTAINMENT_TV_AND_MOVIES", 40)
add(5, "2026-11-18", "GENERAL_MERCHANDISE", "GENERAL_MERCHANDISE_SUPERSTORES", 60)
add(6, "2026-11-24", "GENERAL_MERCHANDISE", "GENERAL_MERCHANDISE_SUPERSTORES", -10, acct="card")  # a card refund nets against spending
add(7, "2026-11-30", "BANK_FEES", "BANK_FEES_OTHER_BANK_FEES", 15)
add(8, "2026-11-12", "LOAN_PAYMENTS", "LOAN_PAYMENTS_CREDIT_CARD_PAYMENT", 300)
add(9, "2026-11-05", "INCOME", "INCOME_WAGES", -3000, "PAYROLL")
add(10, "2026-11-19", "INCOME", "INCOME_WAGES", -3000, "PAYROLL")
txns = classify.classify(conn)
TODAY = date(2026, 11, 30)

# ---- buckets ------------------------------------------------------------------------------------------------
bm = kakeibo.bucket_map(conn)
check(bm["Utilities"] == "Needs" and bm["Mortgage"] == "Needs" and bm["Entertainment"] == "Culture"
      and bm["Shopping"] == "Wants" and bm["Fees"] == "Extra" and bm["Unlinked card payments"] == kakeibo.SKIP, "default buckets")
classify.add_category(conn, "Hobbies", "t")
check(kakeibo.bucket_map(conn)["Hobbies"] == "Wants", "a new custom category starts as Wants")
kakeibo.set_bucket(conn, "hobbies", "Culture")
check(kakeibo.bucket_map(conn)["Hobbies"] == "Culture", "a group can be moved to another bucket")
kakeibo.set_bucket(conn, "Hobbies", None)
check(kakeibo.bucket_map(conn)["Hobbies"] == "Wants", "…and put back to its default")
check(raises(kakeibo.set_bucket, conn, "Nope", "Needs") and raises(kakeibo.set_bucket, conn, "Fees", "Luxury"),
      "unknown groups and buckets are refused")

# ---- weeks ---------------------------------------------------------------------------------------------------------
ws = kakeibo.weeks("2026-11")
check([(w["start"], w["end"]) for w in ws] == [("2026-11-01", "2026-11-01"), ("2026-11-02", "2026-11-08"), ("2026-11-09", "2026-11-15"),
                                               ("2026-11-16", "2026-11-22"), ("2026-11-23", "2026-11-29"), ("2026-11-30", "2026-11-30")],
      "weeks are Monday to Sunday, clipped to the month")
check(sum(w["days"] for w in ws) == 30 and ws[0]["monday"] == "2026-10-26", "the weeks add up to the month")

# ---- plan validation -------------------------------------------------------------------------------------------------
check(raises(kakeibo.save_plan, conn, "2026-11", {"income": -5}) and raises(kakeibo.save_plan, conn, "2026-11", {"wants": "lots"})
      and raises(kakeibo.save_plan, conn, "2026-11", {"needs": 1e12}) and raises(kakeibo.save_plan, conn, "nov", {})
      and raises(kakeibo.save_plan, conn, "2026-13", {}) and raises(kakeibo.save_plan, conn, "2099-01", {}), "bad plans are refused")
check(kakeibo.get_plan(conn, "2026-11") is None, "…and nothing was saved")
kakeibo.save_plan(conn, "2026-11", {"income": 6000, "savings_target": 600, "needs": 900, "wants": 40, "culture": 44, "extra": 20,
                                    "intention": "  Cook   at home more.  "})
p = kakeibo.get_plan(conn, "2026-11")
check(p["income"] == 6000 and p["intention"] == "Cook at home more.", "a plan is saved with a tidy intention")

# ---- status ------------------------------------------------------------------------------------------------------------
s = kakeibo.status(conn, txns, "2026-11", TODAY)
b = {x["bucket"]: x for x in s["buckets"]}
check([b[k]["spent"] for k in kakeibo.BUCKETS] == [800.0, 50.0, 40.0, 15.0], f"bucket totals ({[b[k]['spent'] for k in kakeibo.BUCKETS]})")
check(s["spent"] == 905.0, "the card payment we can't see into is not counted as spending")
check(b["Needs"]["weekly"] == [500.0, 100.0, 200.0, 0.0, 0.0, 0.0] and b["Wants"]["weekly"] == [0, 0, 0, 60.0, -10.0, 0]
      and b["Extra"]["weekly"] == [0, 0, 0, 0, 0, 15.0], "weekly spending per bucket")
check(all(round(sum(x["weekly"]), 2) == x["spent"] for x in s["buckets"]), "the weeks add up to each bucket")
check(b["Wants"]["state"] == "over" and b["Culture"]["state"] == "near" and b["Needs"]["state"] == "ok" and b["Extra"]["state"] == "ok",
      f"states: over / near / ok ({[b[k]['state'] for k in kakeibo.BUCKETS]})")
check(b["Wants"]["left"] == -10.0 and b["Needs"]["pct"] == 88.9, "left and percent of target")
check(s["income_actual"] == 6000.0 and s["spend_budget"] == 5400.0 and s["left"] == 4495.0 and s["per_day"] == 4495.0,
      f"income, spending budget, left, per day ({s['income_actual']}, {s['spend_budget']}, {s['left']}, {s['per_day']})")
check(s["saved_so_far"] == 5095.0, "left over so far = income minus spending")
check([g["group"] for g in b["Needs"]["groups"]] == ["Mortgage", "Utilities", "Food & drink"], "groups within a bucket, biggest first")
check(b["Needs"]["projected"] == round(800 / 30 * 30, 2), "a projection once a week has passed")
early = kakeibo.status(conn, txns, "2026-11", date(2026, 11, 5))
check(all(x["projected"] is None for x in early["buckets"]), "no projection in the first week")
past = kakeibo.status(conn, txns, "2026-11", date(2026, 12, 20))
check(past["current"] is False and past["per_day"] is None, "a finished month has no per-day allowance")
nop = kakeibo.status(conn, txns, "2026-10", TODAY)
check(nop["plan"] is None and nop["left"] is None and nop["spent"] == 0 and all(x["state"] is None for x in nop["buckets"]), "a month with no plan still works")

# ---- suggestion ------------------------------------------------------------------------------------------------------------
sg = kakeibo.suggest(conn, txns, date(2026, 12, 10))
check(sg["income"] == 6000 and sg["savings_target"] == 600 and sg["needs"] == 800, f"suggestion basics ({sg})")
check(abs(sg["wants"] + sg["culture"] + sg["extra"] - (6000 - 600 - 800)) <= 30, "the rest is shared out so the plan adds up")
check(kakeibo.suggest(conn, [], date(2026, 12, 10))["income"] is None, "no history, no invented numbers")

# ---- reflections -------------------------------------------------------------------------------------------------------------------
r = s["reflections"]
check([q["key"] for q in r["questions"]] == ["came_in", "want_to_save", "spent", "improve"], "the four questions")
wk3 = r["weeks"][2]
check(wk3["numbers"] == {"came_in": 0.0, "want_to_save": 140.0, "spent": 200.0}, f"week numbers ({wk3['numbers']})")
check(r["weeks"][3]["numbers"] == {"came_in": 3000.0, "want_to_save": 140.0, "spent": 100.0}, "a week's pay and pro-rata saving goal")
check(r["month"]["numbers"] == {"came_in": 6000.0, "want_to_save": 600.0, "spent": 905.0}, "month numbers")
check(r["weeks"][1]["due"] is True and kakeibo.status(conn, txns, "2026-11", date(2026, 11, 3))["reflections"]["weeks"][4]["due"] is False,
      "a week is due once it has ended")
check(raises(kakeibo.save_reflection, conn, txns, "week:2026-11-10", "x", today=TODAY)
      and raises(kakeibo.save_reflection, conn, txns, "day:2026-11-10", "x", today=TODAY)
      and raises(kakeibo.save_reflection, conn, txns, "month:nope", "x", today=TODAY)
      and raises(kakeibo.save_reflection, conn, txns, "week:2026-11-09", "", today=TODAY), "bad periods and empty answers are refused")
kakeibo.save_reflection(conn, txns, "week:2026-11-09", "  Plan   meals ahead ", "A long week", today=TODAY)
s2 = kakeibo.status(conn, txns, "2026-11", TODAY)
saved = s2["reflections"]["weeks"][2]["saved"]
check(saved["improve"] == "Plan meals ahead" and saved["note"] == "A long week" and saved["numbers"]["spent"] == 200.0,
      "a saved reflection keeps the words and the numbers it was written with")
kakeibo.save_reflection(conn, txns, "week:2026-11-09", "Second thought", today=TODAY)
check(kakeibo.status(conn, txns, "2026-11", TODAY)["reflections"]["weeks"][2]["saved"]["improve"] == "Second thought", "it can be rewritten")
kakeibo.save_reflection(conn, txns, "week:2026-10-26", "First (partial) week", today=TODAY)
check(kakeibo.status(conn, txns, "2026-11", TODAY)["reflections"]["weeks"][0]["saved"]["improve"] == "First (partial) week",
      "the partial first week is addressed by its Monday in the previous month")
kakeibo.save_reflection(conn, txns, "month:2026-11", "Spend less on shopping.", today=TODAY)
check(kakeibo.status(conn, txns, "2026-11", TODAY)["reflections"]["month"]["saved"]["improve"] == "Spend less on shopping.", "a month reflection")

if failures:
    print(f"\n{len(failures)} check(s) failed.")
    sys.exit(1)
print("\nAll checks passed.")
