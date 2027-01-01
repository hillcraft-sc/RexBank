"""Smoke test: the retirement projection. A fresh install with nothing in it gets a clear next step, the
employer match is read from plain words, and the arithmetic matches the compound-growth formula.

  FIN_DATA_DIR=$(mktemp -d) .venv/bin/python smoke/retirement.py
"""

import os
import sys
import tempfile
from datetime import date
from pathlib import Path

os.environ["FIN_DATA_DIR"] = tempfile.mkdtemp()
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import db  # noqa: E402
import fin  # noqa: E402
import profiles  # noqa: E402
import retirement  # noqa: E402
import settings  # noqa: E402

failures = []


def check(ok, what):
    print(("PASS " if ok else "FAIL ") + what)
    if not ok:
        failures.append(what)


TODAY = date(2026, 12, 13)
conn = db.connect("production")

# A brand-new install: no people, no accounts, no history.
r = retirement.build(conn, [], None, TODAY)
check(r["milestones"] == [] and "birth year" in r["notes"][0], "fresh install: says what to add, no numbers")
check(fin.build_payload("production") is None, "an empty install builds no dashboard data yet, without errors")

# The match, as people write it.
for text, pct, want in [("50% of the first 6%", 6, 3.0), ("100% up to 4%", 6, 4.0), ("100% up to 4%", 2, 2.0),
                        ("Dollar for dollar up to 5%", 8, 5.0), ("3%", 0, 3.0), ("none", 6, 0.0), ("", 6, 0.0), ("No match", 6, 0.0), ("0", 6, 0.0), ("4", 6, 4.0)]:
    got, _ = retirement.parse_match(text, pct)
    check(got == want, f"match “{text}” with {pct}% contributed reads as {want}% of pay (got {got})")
check(retirement.parse_match("a generous one", 6)[0] is None, "a match it can't read is reported, not guessed")

# One person, 40 this year, retiring at 65; 100,000 in a 401(k); 6% of 100,000 pay plus a 3% match.
settings.put(conn, people=["Alex", "Blair"])
profiles.save_person(conn, "Alex", {"birth_year": 1986, "retirement_age": 65, "gross_annual_income": 100000,
                                    "retirement_contribution_percent": 6, "employer_match": "50% of the first 6%"}, "t")
profiles.save_person(conn, "Blair", {"employer_match": "something odd"}, "t")
accts = [{"name": "Work 401k", "type": "investment", "subtype": "401k", "balance_current": 100000},
         {"name": "Brokerage", "type": "investment", "subtype": "brokerage", "balance_current": 5000},
         {"name": "Checking", "type": "depository", "subtype": "checking", "balance_current": 3000}]
r = retirement.build(conn, accts, 60000, TODAY)
a = r["people"][0]
check(r["start"] == 100000 and r["other_investments"] == 5000, "starts from retirement accounts; a brokerage account is listed apart")
check(a["years"] == 25 and a["per_year"] == 9000 and a["match_read"] == "50% of the first 6% of pay", "25 years of 9,000 a year (6% + 3% match)")
check(r["missing"] == ["Blair"] and any("Blair's employer match" in n for n in r["notes"]),
      "a person without a birth year is named, and an unreadable match is said plainly")
g = 1.04
want = 100000 * g ** 25 + 9000 * g ** 0.5 * (g ** 25 - 1) / (g - 1)
m = r["milestones"][0]
check(abs(m["balance"]["4"] - want) < 25, f"at 4% a year: {m['balance']['4']:,} ≈ {want:,.0f}")
check(m["balance"]["2"] < m["balance"]["4"] < m["balance"]["6"], "three cases, cautious to hopeful")
check(m["income"]["4"] == round(m["balance"]["4"] * 0.04), "income is 4% of the pot")
more = retirement.build(conn, accts, 60000, TODAY, extra_per_month=200)
check(more["milestones"][0]["balance"]["4"] - m["balance"]["4"] > 2400 * 25, "saving 200 more a month adds more than it puts in")

# Blair adds details too, with savings that aren't linked; contributions stop at each person's own retirement.
profiles.save_person(conn, "Blair", {"birth_year": 1990, "retirement_age": 67, "retirement_savings_other": 20000,
                                     "employer_match": "none"}, "t")
r = retirement.build(conn, accts, 60000, TODAY)
check(r["start"] == 120000 and [x["name"] for x in r["milestones"]] == ["Alex", "Blair"] and r["milestones"][1]["years"] == 31,
      "two people: unlinked savings count, a milestone at each retirement")
try:
    profiles.save_person(conn, "Alex", {"retirement_age": 120}, "t")
    check(False, "a retirement age of 120 is refused")
except profiles.ProfileError as e:
    check("between 30 and 90" in str(e), "a retirement age of 120 is refused, in plain words")

print()
print("FAILED: " + "; ".join(failures) if failures else "All checks passed.")
sys.exit(1 if failures else 0)
