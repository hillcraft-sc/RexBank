"""A simple 0-100 money score with the arithmetic in plain sight.

Five parts, each scored 0-100 from numbers the app already has, each with a plain
sentence saying what was measured and what would raise it. The score is the weighted
average of the parts that can be measured (a part without data is left out and the
weights are re-shared, never guessed). Nothing is hidden: tapping the score shows every
number, and the scale for each part is written down here.

  Saving       income left after spending, last 3 full months.  0% -> 0 points, 20% or more -> 100.
  Safety net   savings accounts vs a month of essential costs.   0 months -> 0, 6 or more -> 100.
  Debt load    debt payments as a share of income.               40% or more -> 0, 10% or less -> 100.
  Budgets      this month's budgets: on track = full marks, near/on pace = 70, over = 0.
  Cash buffer  the lowest balance in the checking forecast vs the buffer you set.
               At or below 0 -> 0, at the buffer -> 60, at twice the buffer or more -> 100.

It is a conversation starter, not a verdict: it ignores investments, home value and
anything the app can't see.
"""

import json
from datetime import date

import insights

WEIGHTS = {"saving": 25, "safety": 25, "debt": 20, "budgets": 15, "buffer": 15}


def _lin(x: float, lo: float, hi: float) -> float:
    """0 at lo, 100 at hi, straight line between, clamped. Works for lo > hi too."""
    return max(0.0, min(100.0, (x - lo) / (hi - lo) * 100))


def _parts(advice: dict, fc: dict | None, bud: dict | None) -> list[dict]:
    s = advice["summary"]
    income = s["income"]["last3"]
    spending = s["everyday"]["last3"] + s["debt"]["last3"]
    out = []

    if income > 0:
        rate = (income - spending) / income
        out.append({"key": "saving", "label": "Saving", "points": _lin(rate, 0, 0.20),
                    "fact": f"You kept {rate * 100:.0f}% of income over the last 3 full months.",
                    "tip": "Aim for 20% or more of income left after spending." if rate < 0.20 else "At or above the 20% goal."})
    ess = advice.get("essentials_per_month") or 0
    if ess > 0 and advice.get("savings_known", True):   # no savings account with a balance yet: left out, not zero
        months = advice["savings"] / ess
        out.append({"key": "safety", "label": "Safety net", "points": _lin(months, 0, 6),
                    "fact": f"Savings cover {months:.1f} months of essential costs."
                            + (f" Your toughest recent month needed ${advice['own_buffer']['worst_gap']:,.0f}; checking and savings hold "
                               f"${advice['own_buffer']['liquid']:,.0f}." if advice.get("own_buffer") else ""),
                    "tip": "Six months of essentials is the usual goal." if months < 6 else "At or above six months."})
    if income > 0:
        share = s["debt"]["last3"] / income
        out.append({"key": "debt", "label": "Debt load", "points": _lin(share, 0.40, 0.10),
                    "fact": f"Debt payments take {share * 100:.0f}% of income.",
                    "tip": "Under 10% of income scores full marks; 40% or more scores zero." if share > 0.10 else "At or under 10%."})
    if bud and bud["budgets"]:
        credit = {"ok": 1.0, "near": 0.7, "pace": 0.7, "over": 0.0}
        n = len(bud["budgets"])
        pts = sum(credit[b["state"]] for b in bud["budgets"]) / n * 100
        over = sum(b["state"] == "over" for b in bud["budgets"])
        out.append({"key": "budgets", "label": "Budgets", "points": pts,
                    "fact": f"{n - over} of {n} budgets are within limit this month.",
                    "tip": "Over budget counts zero; near the limit or on pace to pass it counts 70%."})
    if fc and fc.get("low"):
        low, buf = fc["low"]["balance"], fc["threshold"]
        pts = _lin(low, 0, buf) * 0.6 if low < buf else 60 + _lin(low, buf, 2 * buf) * 0.4
        out.append({"key": "buffer", "label": "Cash buffer", "points": pts,
                    "fact": f"Checking is expected to dip to ${low:,.0f} in the next {fc['horizon_days']} days (your buffer is ${buf:,.0f}).",
                    "tip": "Staying above twice your buffer scores full marks."})
    for p in out:
        p["points"] = round(p["points"])
        p["weight"] = WEIGHTS[p["key"]]
    return out


def verdict(score: int) -> str:
    return ("Strong" if score >= 80 else "Solid" if score >= 65 else "Getting there" if score >= 45 else "Needs attention")


def compute(conn, advice: dict, fc: dict | None, bud: dict | None, today: date | None = None, record: bool = True) -> dict:
    """The score now, its parts, and the monthly history. Records this month's value when record is True."""
    today = today or date.today()
    parts = _parts(advice, fc, bud)
    total_w = sum(p["weight"] for p in parts)
    score = round(sum(p["points"] * p["weight"] for p in parts) / total_w) if total_w and len(parts) >= 2 else None
    for p in parts:
        p["share"] = round(p["weight"] / total_w * 100) if total_w else 0
    month = insights.month_key(today)
    if record and score is not None:
        with conn:
            conn.execute("""INSERT INTO score_history (month, score, parts) VALUES (?, ?, ?)
                            ON CONFLICT(month) DO UPDATE SET score = excluded.score, parts = excluded.parts, updated_at = datetime('now')""",
                         (month, score, json.dumps({p["key"]: p["points"] for p in parts})))
    history = [{"month": r["month"], "score": r["score"]} for r in conn.execute(
        "SELECT month, score FROM score_history ORDER BY month DESC LIMIT 12")][::-1]
    prev = next((h["score"] for h in reversed(history) if h["month"] < month), None)
    return {"score": score, "verdict": verdict(score) if score is not None else None, "parts": parts, "history": history,
            "change": score - prev if score is not None and prev is not None else None,
            "note": None if score is not None else "Not enough information yet: the score needs income and at least one more measure."}
