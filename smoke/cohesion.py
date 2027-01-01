"""Smoke test: the pieces that tie the app together.

  FIN_DATA_DIR=$(mktemp -d) .venv/bin/python smoke/cohesion.py

- one kind of goal: a tracked goal belongs to the household or to one person, and the advisor's profile
  lists it with that owner next to the goals written on the Household page;
- one place for debts: each loan on the Household page says which pay-off goal covers it;
- the looking-back steps read each other: the household's words (intention, reflections) reach the monthly
  review's pack and the Ask tab, and the quarterly check-up gathers them with the reviews' recommendations.

No network, no AI, a throwaway data folder.
"""

import os
import sys
import tempfile
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
tmp = tempfile.mkdtemp()
os.environ.update(FIN_DATA_DIR=tmp, PLAID_ENV="production", FIN_SECRETS="env")
sys.path.insert(0, str(ROOT))

import audit_report  # noqa: E402
import classify  # noqa: E402
import db  # noqa: E402
import fin  # noqa: E402
import goals  # noqa: E402
import insights  # noqa: E402
import kakeibo  # noqa: E402
import profiles  # noqa: E402
import reminders  # noqa: E402
import settings  # noqa: E402

failures = []


def check(ok: bool, what: str) -> None:
    print(("PASS " if ok else "FAIL ") + what)
    if not ok:
        failures.append(what)


conn = db.connect("production")
settings.put(conn, people=["Alex", "Blair"], setup_done=True)
conn.execute("INSERT INTO items (item_id, institution_name) VALUES ('i1', 'Test Bank')")
conn.execute("INSERT INTO accounts (account_id, item_id, name, type, subtype, balance_current, mask) "
             "VALUES ('sav', 'i1', 'Savings', 'depository', 'savings', 1200, '1111')")
conn.commit()

# --- goals: whose they are ---------------------------------------------------------------------
profiles.save_loans(conn, [{"name": "Car loan", "type": "car", "balance": "6000", "apr": "5.9"},
                           {"name": "Student loan", "type": "student", "balance": "9000"}], "test")
check(goals.save(conn, {"kind": "save", "name": "Emergency fund", "target": 10000, "accounts": ["sav"]}, "test") is None,
      "a household goal is saved")
check(goals.save(conn, {"kind": "payoff", "name": "Car paid off", "accounts": ["loan:Car loan"], "person": "Blair"}, "test") is None,
      "a goal can be one person's own")
check(goals.save(conn, {"kind": "save", "name": "Nope", "target": 5, "accounts": ["sav"], "person": "Zed"}, "test") is not None,
      "a goal can't belong to someone outside the household")
st = {g["name"]: g for g in goals.status(conn, classify.classify(conn), 2000, [])["goals"]}
check(st["Car paid off"]["person"] == "Blair" and st["Emergency fund"]["person"] is None, "goal progress says whose goal it is")

profiles.save_household(conn, {"goals": "Help with university costs"}, "test")
view = profiles.advisor_view(conn)
check(view["household"]["tracked_goals"] == ["Emergency fund (save 10,000)"] and view["household"]["goals"] == ["Help with university costs"],
      "the advisor sees the household's tracked goals next to the ones without a number yet")
check(view["people"]["Blair"]["tracked_goals"] == ["Car paid off (pay off)"], "and each person's own tracked goals under that person")

page = profiles.page_view(conn, {"name": "Alex Example", "role": "owner"})
check(page["named"] == ["Alex", "Blair"], "the Household page lists who is in the household (moved from Settings)")
check({g["name"]: g["person"] for g in page["tracked_goals"]} == {"Emergency fund": None, "Car paid off": "Blair"},
      "the Household page shows the tracked goals with their owners")

# --- debts: each loan and the goal that pays it off ---------------------------------------------------
loans = {x["name"]: x for x in page["loans"]}
check(loans["Car loan"]["goal"] == "Car paid off" and loans["Student loan"]["goal"] is None,
      "each loan says which pay-off goal covers it, or that none does")
profiles.save_loans(conn, [{"name": "Car loan", "type": "car", "balance": "6000"}], "test")
check(set(loans["Car loan"]) >= {"name", "type", "balance"} and "goal" not in profiles.loans(conn)[0],
      "the goal link is worked out on read, never stored with the loan")

# --- the household's own words reach the review and the check-up ------------------------------------
today = date.today()
this = today.isoformat()[:7]
last = insights.full_months_back(1, today)[0]
kakeibo.save_plan(conn, this, {"income": 5000, "savings_target": 400, "intention": "Cook at home more"})
monday = kakeibo.weeks(last)[0]["monday"]
conn.execute("INSERT INTO kakeibo_reflections (period, answers) VALUES (?, ?)",
             (f"week:{monday}", '{"numbers": {}, "improve": "Fewer takeaways", "note": ""}'))
conn.execute("INSERT INTO kakeibo_reflections (period, answers) VALUES (?, ?)",
             (f"month:{last}", '{"numbers": {}, "improve": "Plan the groceries", "note": "A good month"}'))
conn.commit()
w = {x["month"]: x for x in kakeibo.written(conn, [last, this])}
check(w[this]["intention"] == "Cook at home more" and w[this]["save_first"] == 400, "the month's intention is kept with the plan")
check(w[last]["weeks"][0]["improve"] == "Fewer takeaways" and w[last]["month_end"] == {"improve": "Plan the groceries", "note": "A good month"},
      "weekly and month-end reflections are gathered in the household's own words")
check(kakeibo.written(conn, ["2001-01"]) == [], "a month with nothing written gives nothing")
# 2026-08-31 is a Monday: its week runs into September. Reflected on once, it is shown once.
conn.execute("INSERT INTO kakeibo_reflections (period, answers) VALUES ('week:2026-08-31', '{\"improve\": \"Across two months\"}')")
conn.commit()
both = [k for x in kakeibo.written(conn, ["2026-08", "2026-09"]) for k in x["weeks"]]
check([(k["start"], k["end"]) for k in both] == [("2026-08-31", "2026-09-06")], "a week across two months is shown once, with its whole dates")

pack = fin._month_plan_pack(conn)
check(pack["month"] == last and {x["month"] for x in pack["written"]} == {last, this},
      "the monthly review's pack has last month's plan and what was written about it")

reviews = db.household_dir("production") / "reviews"
reviews.mkdir(exist_ok=True)
review_day = insights.add_months(last, 1) + "-02"
(reviews / f"{review_day}.md").write_text(
    "# Financial review\n\n## Bottom line\nFine.\n\n## Top recommendations\n1. **Move $200 to savings** on payday\n"
    "   - because it adds up\n2. Cancel the unused gym\n\n## Spending\n- Not a recommendation\n")
quarter = audit_report.quarter_of(date.fromisoformat(last + "-15"))
rep = audit_report.build(conn, classify.classify(conn), quarter, today)
rv = [r for r in rep["reviews"] if r["month"] == last]
check(rv and rv[0]["points"] == ["Move $200 to savings on payday", "Cancel the unused gym"],
      "the check-up gathers the top recommendations of the quarter's reviews, and nothing else")
check(any(x["month"] == last for x in rep["written"]), "the check-up gathers the quarter's reflections")

# --- the names people see ----------------------------------------------------------------------------
labels = " ".join(k["label"] + " " + k["help"] for k in reminders.KINDS.values())
check("Kakeibo" not in labels, "reminders talk about the month plan, not the method's name")

conn.close()
print("\nAll checks passed." if not failures else f"\n{len(failures)} check(s) failed.")
sys.exit(1 if failures else 0)
