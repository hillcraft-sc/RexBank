"""Smoke test: the household's own cash buffer (insights.own_buffer), with hand-computed numbers.

  FIN_DATA_DIR=$(mktemp -d) .venv/bin/python smoke/own_buffer.py
"""

import os
import sys
import tempfile
from pathlib import Path

os.environ["FIN_DATA_DIR"] = tempfile.mkdtemp()
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import insights  # noqa: E402

failures = []


def check(ok, what):
    print(("PASS " if ok else "FAIL ") + what)
    if not ok:
        failures.append(what)


def month(m, income, everyday, debt=0):
    return {"month": m, "income": income, "everyday": everyday, "debt": debt}


# Two months with no income at the start (no paycheck account linked yet), a partial first paid month, then
# 12 ordinary months at 5000 in / 3000 + 1000 out, one with a 1200 income dip and a 2500 spending spike.
rows = [month("2025-08", 0, 300), month("2025-09", 0, 400), month("2025-10", 2000, 1500, 500)]
rows += [month(f"2025-{m:02d}", 5000, 3000, 1000) for m in (11, 12)]
rows += [month(f"2026-{m:02d}", 5000, 3000, 1000) for m in range(1, 11)]
rows[8] = month("2026-04", 3800, 5500, 1000)   # dip 1200, spike 2500 → gap 3700
b = insights.own_buffer(rows, "2025-08", 8000)
check(b is not None and b["months"] == 12, "months before the first paid month, and that month, are left out")
check(b["baseline_income"] == 5000 and b["baseline_spend"] == 4000, "baselines are the medians of the last 12 months")
check(b["worst_gap"] == 3700 and b["income_dip"] == 1200 and b["spend_spike"] == 2500 and b["worst_month"] == "2026-04",
      "the toughest month: 1200 under on income + 2500 over on spending = 3700")
check(b["six_weeks"] == round(5000 * 12 / 52 * 6, 2), "the six-weeks comparison is 5000 × 12 / 52 × 6")
check(insights.own_buffer(rows[:7], "2025-08", 0) is None, "fewer than 6 months to go on: nothing")
check(insights.own_buffer([month("2026-01", 0, 100)] * 8, "2026-01", 0) is None, "no income at all: nothing")

# Offered as an emergency-fund target in the goal form (goals.buffer_target): the amount, and in months of
# essentials rounded to the half month.
import goals
t = goals.buffer_target(b, 1500)
check(t == {"amount": 3700, "month_label": "April 2026", "months": 2.5, "six_weeks": round(5000 * 12 / 52 * 6)},
      "the goal form offers 3700 (about 2.5 months of 1500 essentials) and six weeks of pay for comparison")
check(goals.buffer_target(b, 0)["months"] is None, "with no essentials figure, only the amount")
check(goals.buffer_target(None, 1500) is None, "no history: nothing is offered")
check(goals.buffer_target(dict(b, worst_gap=0), 1500)["amount"] == 0, "a steady history: no gap, the six-weeks figure still offered")

print()
print("FAILED: " + "; ".join(failures) if failures else "All checks passed.")
sys.exit(1 if failures else 0)
