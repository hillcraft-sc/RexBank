"""Smoke test: the savings plan allocation, with hand-computed numbers.

  FIN_DATA_DIR=$(mktemp -d) .venv/bin/python smoke/savings_plan.py
"""

import os
import sys
import tempfile
from datetime import date
from pathlib import Path

os.environ["FIN_DATA_DIR"] = tempfile.mkdtemp()
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import db  # noqa: E402
import savings_plan as sp  # noqa: E402

failures = []


def check(ok, what):
    print(("PASS " if ok else "FAIL ") + what)
    if not ok:
        failures.append(what)


TODAY = date(2026, 12, 1)


def g(i, name, remaining, due=None, kind="save", state="on_track"):
    return {"id": i, "name": name, "kind": kind, "remaining": remaining, "target_date": due, "state": state}


# 12 months to 2027-12-01 (365 days / 30.44 = 11.99 months, so about 1000 a month for 12000)
goals = [g(1, "Trip", 6000, "2027-06-01"), g(2, "Roof", 12000, "2027-12-01"), g(3, "Fund", 9000), g(4, "Car", 3000),
         g(5, "Done", 0, None, state="done"), g(6, "Pay", 500, None, kind="payment")]
r = sp.build(goals, 3000, "test", TODAY)
by = {i["name"]: i for i in r["items"]}
check([i["name"] for i in r["items"]] == ["Trip", "Roof", "Fund", "Car"], "only goals that still need money, not done or monthly-payment goals")
trip_need = 6000 / (182 / 30.44)
check(abs(by["Trip"]["needed"] - round(trip_need, 2)) < 0.01 and by["Trip"]["on_time"], f"dated goal gets what it needs ({by['Trip']['needed']})")
check(by["Trip"]["allocated"] == by["Trip"]["needed"] and by["Roof"]["on_time"], "both dated goals are funded in date order")
left = 3000 - by["Trip"]["allocated"] - by["Roof"]["allocated"]
check(abs(by["Fund"]["allocated"] + by["Car"]["allocated"] - left) < 0.02, "the rest goes to goals with no date")
check(abs(by["Fund"]["allocated"] / by["Car"]["allocated"] - 3) < 0.05, "…in proportion to what each still needs")
check(r["left"] == 0 and r["required"] == round(by["Trip"]["needed"] + by["Roof"]["needed"], 2), "nothing left over, required is the sum")

short = sp.build(goals, 1100, "test", TODAY)
sb = {i["name"]: i for i in short["items"]}
check(sb["Trip"]["on_time"] and not sb["Roof"]["on_time"] and sb["Roof"]["status"] in ("short", "unfunded"), "when short, the earlier date wins")
check(sb["Fund"]["allocated"] == 0 and sb["Fund"]["status"] == "unfunded" and sb["Fund"]["finish"] is None, "undated goals get nothing until the dated ones are covered")
check(any("short by" in n for n in short["notes"]), "the shortfall is said plainly")
check(sb["Roof"]["finish"] is None or sb["Roof"]["finish"] > "2027-12-01", "a goal that's short finishes after its date")

rich = sp.build([g(1, "Small", 1000)], 5000, "test", TODAY)
check(rich["items"][0]["allocated"] == 1000 and rich["left"] == 4000 and any("left over" in n for n in rich["notes"]),
      "a goal never gets more than it needs; the rest is reported")
check(rich["items"][0]["months"] == 1.0, "months to finish")
none = sp.build(goals, None, "", TODAY)
check(all(i["allocated"] == 0 for i in none["items"]) and none["notes"], "no amount, nothing allocated, and it says what to do")
check(sp.build([], 500, "", TODAY)["notes"] == ["No goals need money right now. Add a save-up or pay-off goal in Goals."], "no goals")
past = sp.build([g(1, "Late", 600, "2026-12-10")], 1000, "", TODAY)
check(past["items"][0]["needed"] == 600 and past["items"][0]["on_time"], "a date under two weeks away needs the whole amount now")
warn = sp.build(goals, 3000, "", TODAY, {"below_threshold": True})
check(any("dip below" in n for n in warn["notes"]), "a low-balance forecast adds a warning")

conn = db.connect("production")
adv = {"summary": {"net": {"last3": 874.0}}}
check(sp.default_capacity(conn, adv, TODAY) == (870.0, "what was left over on average in the last 3 full months"), "default: recent leftover, rounded to ten")
check(sp.default_capacity(conn, {"summary": {"net": {"last3": -5}}}, TODAY)[0] is None, "no leftover, no default")
conn.execute("INSERT INTO kakeibo_months (month, savings_target) VALUES ('2026-12', 600)")
conn.commit()
check(sp.default_capacity(conn, adv, TODAY)[0] == 600.0, "this month's Kakeibo saving amount wins")

if failures:
    print(f"\n{len(failures)} check(s) failed.")
    sys.exit(1)
print("\nAll checks passed.")
