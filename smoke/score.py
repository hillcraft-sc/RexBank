"""Smoke test: the money score, with hand-computed parts.

  FIN_DATA_DIR=$(mktemp -d) .venv/bin/python smoke/score.py
"""

import os
import sys
import tempfile
from datetime import date
from pathlib import Path

os.environ["FIN_DATA_DIR"] = tempfile.mkdtemp()
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import db  # noqa: E402
import score  # noqa: E402

failures = []


def check(ok, what):
    print(("PASS " if ok else "FAIL ") + what)
    if not ok:
        failures.append(what)


def advice(income=5000, everyday=3000, debt=1000, savings=9000, ess=2000):
    return {"summary": {"income": {"last3": income}, "everyday": {"last3": everyday}, "debt": {"last3": debt}},
            "savings": savings, "essentials_per_month": ess}


conn = db.connect("production")
TODAY = date(2026, 12, 11)
bud = {"budgets": [{"state": "ok"}, {"state": "near"}, {"state": "over"}, {"state": "ok"}]}
fc = {"low": {"balance": 750, "date": "2026-12-20"}, "threshold": 500, "horizon_days": 35}

r = score.compute(conn, advice(), fc, bud, TODAY)
p = {x["key"]: x for x in r["parts"]}
# saving: (5000-4000)/5000 = 20% -> 100. safety: 9000/2000 = 4.5 -> 75. debt: 1000/5000 = 20% -> (0.2-0.4)/(0.1-0.4) = 66.7 -> 67.
# budgets: (1 + .7 + 0 + 1)/4 = 67.5 -> 68 (round half even gives 68). buffer: 750 vs 500: 60 + 0.5*40 = 80.
check(p["saving"]["points"] == 100 and p["safety"]["points"] == 75 and p["debt"]["points"] == 67, f"saving, safety, debt ({[x['points'] for x in r['parts']]})")
check(p["budgets"]["points"] in (67, 68) and p["buffer"]["points"] == 80, "budgets and buffer")
w = score.WEIGHTS
expect = round((100 * w["saving"] + 75 * w["safety"] + 67 * w["debt"] + p["budgets"]["points"] * w["budgets"] + 80 * w["buffer"]) / sum(w.values()))
check(r["score"] == expect and r["verdict"] in ("Solid", "Strong"), f"weighted average ({r['score']} = {expect})")
check(sum(x["share"] for x in r["parts"]) in (99, 100, 101), "shares add up to about 100")
check(all(x["fact"] and x["tip"] for x in r["parts"]), "every part explains itself")

low = score.compute(conn, advice(income=3000, everyday=3200, debt=1300, savings=0, ess=2000), {"low": {"balance": -50}, "threshold": 500, "horizon_days": 35}, None, TODAY, record=False)
q = {x["key"]: x["points"] for x in low["parts"]}
check(q["saving"] == 0 and q["safety"] == 0 and q["debt"] == 0 and q["buffer"] == 0 and low["score"] == 0 and low["verdict"] == "Needs attention", f"the worst case is 0 ({low['score']})")
check("budgets" not in q, "no budgets means that part is left out, not guessed")
check(sum(x["share"] for x in low["parts"]) in (99, 100, 101), "…and the weights are re-shared")
check(score.compute(conn, advice(income=0), None, None, TODAY, record=False)["score"] is None, "no income and nothing else: no score, no invention")
nodebt = score.compute(conn, advice(debt=0), None, None, TODAY, record=False)
check({x["key"]: x["points"] for x in nodebt["parts"]}["debt"] == 100, "no debt scores full marks")

check(score.compute(conn, advice(), fc, bud, TODAY)["history"][-1] == {"month": "2026-12", "score": expect}, "this month is recorded")
score.compute(conn, advice(everyday=4800), fc, bud, TODAY)
h = score.compute(conn, advice(), fc, bud, TODAY)["history"]
check(len(h) == 1 and h[0]["score"] == expect, "recomputing the same month replaces it, one row per month")
conn.execute("INSERT INTO score_history (month, score, parts) VALUES ('2026-11', 50, '{}')")
conn.commit()
r2 = score.compute(conn, advice(), fc, bud, TODAY)
check(r2["change"] == expect - 50 and [x["month"] for x in r2["history"]] == ["2026-11", "2026-12"], "change since last month, history oldest first")
check(score.verdict(80) == "Strong" and score.verdict(65) == "Solid" and score.verdict(45) == "Getting there" and score.verdict(44) == "Needs attention", "verdict bands")

if failures:
    print(f"\n{len(failures)} check(s) failed.")
    sys.exit(1)
print("\nAll checks passed.")
