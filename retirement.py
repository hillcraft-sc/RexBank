"""Retirement: where today's savings and contributions could be by each person's retirement age.

A projection in today's money (after inflation), shown as a range, never one number:

  - Starting point: the balances of linked retirement accounts (401(k), IRA, pension and the like, by the
    bank's account type), plus whatever each person typed on the Household page as retirement savings
    that aren't linked. Accounts aren't split between people, so the pot is the household's.
  - Each year until a person retires, their contribution goes in: pay before tax × their contribution
    percent, plus the employer match read from what they wrote ("50% of the first 6%", "100% up to 4%",
    "none"). Pay is assumed to keep pace with inflation, so contributions stay the same in today's money.
  - It grows at three rates after inflation, 2%, 4% and 6% a year: a cautious, a middle and a hopeful
    case. These are assumptions, not forecasts; the page says so and lets the person try others.
  - Each case is turned into a yearly income with the 4% rule of thumb (Bengen, Journal of Financial
    Planning 1994: a first-year withdrawal of 4%, then rising with inflation, lasted at least 30 years in
    every historical US period he tested). It is a rule of thumb, not a guarantee.

Government pensions (like Social Security), other pensions paid as income, home equity and taxable
investment accounts are left out, and the page says so. Why at all: people who plan for retirement reach
it with much more wealth (Lusardi & Mitchell, Journal of Monetary Economics 2007).

Nothing is stored here: birth year, retirement age and unlinked savings are person-profile fields
(profiles.PERSON_NUMBERS), so they're edited on the Household page like the rest.
"""

import datetime
import re

import profiles

RATES = (2.0, 4.0, 6.0)
WITHDRAWAL = 0.04
# Account subtypes the banks use for retirement accounts (Plaid's names, lower-cased; others use similar words).
RETIREMENT_SUBTYPES = {"401a", "401k", "403b", "457b", "ira", "roth", "roth 401k", "sep ira", "simple ira", "sarsep", "keogh",
                       "pension", "profit sharing plan", "retirement", "thrift savings plan", "tsp", "rrsp", "rrif", "lira",
                       "lrif", "rlif", "prif", "sipp"}


class RetirementError(ValueError):
    """Bad input. The message is safe to show."""


def parse_match(text: str | None, contribution: float) -> tuple[float | None, str]:
    """(match as a percent of pay, how it was read). None when it couldn't be read.

    Reads "50% of the first 6%", "100% up to 4%", "dollar for dollar up to 5%", "4%" or "4" (a flat percent
    of pay), "none" or "0". The match is limited by what the person contributes."""
    t = (text or "").lower().replace(",", ".")
    if not t.strip():
        return 0.0, "no match entered"
    if re.search(r"\b(none|no match|no|n/a)\b", t) and not re.search(r"\d", t):
        return 0.0, "no match"
    bare = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*", t)   # a number alone: that percent of pay ("0" means none)
    if bare and float(bare.group(1)) <= 100:
        n = float(bare.group(1))
        return n, "no match" if n == 0 else f"{n:g}% of pay"
    nums = [float(x) for x in re.findall(r"(\d+(?:\.\d+)?)\s*%", t)]
    if "dollar for dollar" in t and len(nums) == 1:
        nums = [100.0, nums[0]]
    if len(nums) >= 2 and re.search(r"(first|up to|upto|to)", t):
        rate, cap = nums[0], nums[1]
        got = rate / 100 * min(contribution, cap)
        return got, f"{rate:g}% of the first {cap:g}% of pay"
    if len(nums) == 1 and not re.search(r"(first|up to)", t):
        return nums[0], f"{nums[0]:g}% of pay"
    return None, "couldn't read it"


def _years(n: float) -> int:
    return max(0, int(round(n)))


def build(conn, accounts: list[dict], spend_per_year: float | None, today: datetime.date | None = None,
          extra_per_month: float = 0.0, rates: tuple = RATES) -> dict:
    """The projection, or what's missing to make one."""
    today = today or datetime.date.today()
    view = profiles.advisor_view(conn)["people"]
    names = profiles.people(conn)
    linked = [a for a in accounts if (a.get("subtype") or "").lower() in RETIREMENT_SUBTYPES and (a.get("balance_current") or 0) > 0]
    other_invest = sum(a.get("balance_current") or 0 for a in accounts
                       if a.get("type") == "investment" and a not in linked and (a.get("balance_current") or 0) > 0)
    people, missing, notes = [], [], []
    for name in names:
        p = view.get(name, {})
        born, age_out = p.get("birth_year"), p.get("retirement_age")
        pay, pct = p.get("gross_annual_income") or 0, p.get("retirement_contribution_percent") or 0
        match_pct, match_read = parse_match(p.get("employer_match"), pct)
        if match_pct is None:
            notes.append(f"Couldn't read {name}'s employer match (“{p.get('employer_match')}”), so it's left out. "
                         "Write it like “50% of the first 6%” or “none” on the Household page.")
            match_pct = 0.0
        if not born or not age_out:
            missing.append(name)
            continue
        age = today.year - born
        people.append({"name": name, "age": age, "retire_age": age_out, "retire_year": born + age_out,
                       "years": _years(born + age_out - today.year), "pay": pay, "contribution_percent": pct,
                       "match_percent": round(match_pct, 2), "match_read": match_read,
                       "per_year": round(pay * (pct + match_pct) / 100, 2), "other_savings": p.get("retirement_savings_other") or 0})
    start = round(sum(a.get("balance_current") or 0 for a in linked) + sum(p["other_savings"] for p in people)
                  + sum((view.get(n, {}).get("retirement_savings_other") or 0) for n in missing), 2)
    out = {"start": start, "linked": [{"name": a.get("name"), "balance": round(a.get("balance_current") or 0, 2)} for a in linked],
           "other_investments": round(other_invest, 2), "people": people, "missing": missing, "rates": list(rates),
           "withdrawal_percent": WITHDRAWAL * 100, "extra_per_month": extra_per_month,
           "spend_per_year": round(spend_per_year, 2) if spend_per_year else None, "notes": notes, "milestones": []}
    if not people:
        out["notes"].insert(0, "Add a birth year and the age you'd like to retire to each person on the Household page to see a projection.")
        return out
    if start <= 0 and not any(p["per_year"] for p in people) and extra_per_month <= 0:
        out["notes"].insert(0, "No retirement savings or contributions yet. Link a retirement account, enter savings that aren't "
                               "linked, or add pay and a contribution percent on the Household page.")
    horizon = max(p["years"] for p in people)
    extra = max(0.0, extra_per_month) * 12
    for rate in rates:
        bal, series = start, []
        for y in range(horizon + 1):
            series.append(round(bal))
            if y == horizon:
                break
            paid = sum(p["per_year"] for p in people if y < p["years"]) + (extra if any(y < p["years"] for p in people) else 0)
            bal = bal * (1 + rate / 100) + paid * (1 + rate / 100) ** 0.5   # contributions arrive through the year
        out.setdefault("series", {})[f"{rate:g}"] = series
    for p in sorted(people, key=lambda p: p["years"]):
        at = {f"{r:g}": out["series"][f"{r:g}"][p["years"]] for r in rates}
        out["milestones"].append({"name": p["name"], "year": p["retire_year"], "age": p["retire_age"], "years": p["years"],
                                  "balance": at, "income": {k: round(v * WITHDRAWAL) for k, v in at.items()}})
    out["first_year"] = today.year
    return out
