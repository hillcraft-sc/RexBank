"""Financial metrics and rule-based insights, computed locally.

build(conn) returns a dict used by the dashboard ("Insights" and "Debt"
sections) and by `fin.py advisor-pack` (the input to the written review).

Every insight is a plain dict:
  {"id", "severity": "action" | "watch" | "good" | "info", "title", "detail",
   "impact": dollars per year or None}
"""

import math
import statistics
from collections import defaultdict
from datetime import date, timedelta
from pathlib import Path

import classify
import db
import household_config
import profiles


ESSENTIAL_DETAILED_PREFIXES = (
    "FOOD_AND_DRINK_GROCERIES", "MEDICAL", "GENERAL_SERVICES_INSURANCE",
    "TRANSPORTATION_GAS", "RENT_AND_UTILITIES",
)
# Split children (classify.SPLITS) are listed too so the trend and "trim 10%"
# insights still work after a split.
DISCRETIONARY_GROUPS = ("Shopping", "Food & drink", "Dining out", "Clothing", "Electronics",
                        "TV, movies & music", "Entertainment", "Travel",
                        "Home improvement", "Personal care", "Services")
LOW_BALANCE = 500


def month_key(d) -> str:
    return str(d)[:7]


def add_months(key: str, n: int) -> str:
    y, m = int(key[:4]), int(key[5:7]) - 1 + n
    y += m // 12
    return f"{y}-{m % 12 + 1:02d}"


def full_months_back(n: int, today: date) -> list[str]:
    now = month_key(today)
    return [add_months(now, -k) for k in range(n, 0, -1)]


def money(x: float) -> str:
    return f"-${-x:,.0f}" if x < 0 else f"${x:,.0f}"


# --- loans -------------------------------------------------------------------

def amortize(balance: float, apr: float, payment: float, promo_ends: str | None,
             today: date, extra: float = 0.0) -> tuple[int | None, float]:
    """Months to pay off and total interest. None if the payment never catches up."""
    bal, months, interest = balance, 0, 0.0
    promo_month = month_key(promo_ends) if promo_ends else None
    cur = month_key(today)
    while bal > 0.005:
        months += 1
        if months > 600:
            return None, interest
        cur = add_months(cur, 1)
        rate = 0.0 if promo_month and cur <= promo_month else apr / 100 / 12
        i = bal * rate
        interest += i
        bal = bal + i - (payment + extra)
        if payment + extra <= i:
            return None, interest
    return months, interest


def payoff_order(debts: list[dict], order: list[str], extra: float, today: date) -> dict | None:
    """Pay several debts with the same total each month: every debt gets its payment, the extra goes to the first
    one in `order` still owed, and a paid-off debt's payment rolls on to the next. debts: name, balance, apr,
    payment (principal and interest), promo_ends. Returns months to be debt-free, total interest, and the month
    (count) each debt is paid off; None if the payments never catch up."""
    bal = {d["name"]: d["balance"] for d in debts}
    by = {d["name"]: d for d in debts}
    promo = {d["name"]: month_key(d["promo_ends"]) if d.get("promo_ends") else None for d in debts}
    budget = sum(d["payment"] for d in debts) + extra
    cur, months, interest, closed = month_key(today), 0, 0.0, {}
    while any(b > 0.005 for b in bal.values()):
        months += 1
        if months > 600:
            return None
        cur = add_months(cur, 1)
        for n in bal:
            if bal[n] > 0.005:
                rate = 0.0 if promo[n] and cur <= promo[n] else by[n]["apr"] / 100 / 12
                interest += bal[n] * rate
                bal[n] += bal[n] * rate
        left = budget
        for n in bal:                                   # every debt's own payment first
            pay = min(by[n]["payment"], bal[n], left)
            bal[n] -= pay
            left -= pay
        for n in order:                                 # then the rest, in order
            pay = min(bal[n], left)
            bal[n] -= pay
            left -= pay
        for n in bal:
            if bal[n] <= 0.005 and n not in closed:
                closed[n] = months
        if left >= budget - 0.005 and any(b > 0.005 for b in bal.values()):
            return None
    return {"months": months, "interest": round(interest, 2), "closed": closed}


def load_loans(conn, txns, today: date) -> list[dict]:
    """Each loan entered on the Household page, with its typical payment and payoff projection."""
    cfg = profiles.loans(conn)
    plaid = {r["mask"]: r for r in conn.execute(
        "SELECT mask, balance_current FROM accounts WHERE type = 'loan'")}
    recent = full_months_back(6, today) + [month_key(today)]
    loans = []
    for c in cfg:
        match = c.get("match", "").upper()
        per_month = defaultdict(float)
        for t in txns:
            text = f"{t['name'] or ''} {t['merchant_name'] or ''}".upper()
            if (t["flow"] == "spend" and t["amount"] > 0 and not t["pending"]
                    and match and match in text and month_key(t["date"]) in recent):
                per_month[month_key(t["date"])] += t["amount"]
        # Typical monthly payment: median of the months that had one.
        payment = statistics.median(per_month.values()) if per_month else 0.0
        if c.get("account_mask") and c["account_mask"] in plaid:
            known, source = plaid[c["account_mask"]]["balance_current"], "linked account"
        else:
            known, source = c.get("balance"), "entered"
        balance = float(known or 0)
        # A balance of 0 means paid off; only one that was never filled in counts as missing.
        paid_off = known is not None and balance <= 0.005
        apr = float(c.get("apr") or 0)
        escrow = float(c.get("escrow") or 0)   # taxes/insurance inside a mortgage payment
        loan = {
            "name": c["name"], "type": c.get("type", ""), "balance": balance,
            "balance_source": source, "apr": apr, "promo_ends": c.get("promo_ends"),
            "payment": 0.0 if paid_off else round(payment, 2), "escrow": escrow, "paid_off": paid_off,
            # A 0% rate is valid; only a rate that was never filled in counts as missing.
            "missing": [] if paid_off else [f for f, ok in (("balance", known is not None), ("apr", c.get("apr") is not None)) if not ok],
        }
        if not loan["missing"] and not paid_off and payment - escrow > 0:
            n, interest = amortize(balance, apr, payment - escrow, loan["promo_ends"], today)
            loan["months_left"] = n
            loan["payoff"] = add_months(month_key(today), n) if n else None
            loan["interest_left"] = round(interest, 2)
            loan["interest_per_month"] = round(balance * apr / 100 / 12, 2)
            if loan["type"] != "mortgage" and n:
                loan["extra_payment_scenarios"] = []
                for extra in (100, 200, 300, 500):
                    n1, i1 = amortize(balance, apr, payment - escrow, loan["promo_ends"], today, extra)
                    loan["extra_payment_scenarios"].append({
                        "extra_per_month": extra, "months_left": n1,
                        "payoff": add_months(month_key(today), n1) if n1 else None,
                        "months_sooner": n - n1 if n1 else None, "interest_saved": round(interest - i1, 2)})
        loans.append(loan)
    return loans


# --- the household's own cash buffer ---------------------------------------------------

def own_buffer(monthly: list[dict], first_month: str, liquid: float) -> dict | None:
    """The cushion this household's own history called for, in its toughest month.

    Baseline is the median of the last 12 full months (income as it arrives, after tax; spending including debt
    payments). For each of the last 24 full months, the gap is how far income fell below its baseline plus how
    far spending rose above its baseline; the largest is the cushion that month needed. The JPMorgan Chase
    Institute ("Weathering Volatility 2.0", 2019; six million checking accounts) found families need about six
    weeks of take-home pay for a simultaneous income dip and spending spike; that is shown for comparison only,
    this method is the app's own. Months before the first one with income are left out (no paycheck account
    linked yet, so they'd look like income stopping), and so is that first month (usually partial). None with
    fewer than 6 months to go on."""
    paid = [r["month"] for r in monthly if r["month"] >= first_month and r["income"] > 0]
    if not paid:
        return None
    rows = [r for r in monthly if r["month"] > paid[0]]
    if len(rows) < 6:
        return None
    last12 = rows[-12:]
    base_in = statistics.median(r["income"] for r in last12)
    base_out = statistics.median(r["everyday"] + r["debt"] for r in last12)
    if base_in <= 0:
        return None
    gaps = []
    for r in rows:
        dip = max(0.0, base_in - r["income"])
        spike = max(0.0, r["everyday"] + r["debt"] - base_out)
        gaps.append((dip + spike, dip, spike, r["month"]))
    worst = max(gaps)
    y, m = map(int, worst[3].split("-"))
    return {"baseline_income": round(base_in, 2), "baseline_spend": round(base_out, 2),
            "worst_gap": round(worst[0], 2), "income_dip": round(worst[1], 2), "spend_spike": round(worst[2], 2),
            "worst_month": worst[3], "worst_month_label": date(y, m, 1).strftime("%B %Y"),
            "gap_months": sum(1 for g in gaps if g[0] > 0), "months": len(gaps),
            "six_weeks": round(base_in * 12 / 52 * 6, 2), "liquid": round(liquid, 2)}


# --- credit cards ----------------------------------------------------------------------

INTEREST = "BANK_FEES_INTEREST_CHARGE"


def card_apr(aprs_json) -> float | None:
    """The purchase APR, or the highest one listed (Plaid's credit liabilities `aprs`)."""
    import json
    try:
        aprs = json.loads(aprs_json or "[]")
    except ValueError:
        return None
    rates = [(a.get("apr_type"), a.get("apr_percentage")) for a in aprs if isinstance(a, dict) and a.get("apr_percentage")]
    purchase = [r for t, r in rates if t == "purchase_apr"]
    return float(purchase[0]) if purchase else (float(max(r for _, r in rates)) if rates else None)


def card_debt(conn, posted, acct, today: date) -> list[dict]:
    """Each credit card: interest charged in the last 12 months, whether it is carrying a balance now (interest in
    the last ~3 months and a balance owed), its APR, statement balance, and whether the last payment was about
    the minimum."""
    year_ago, recent = (today - timedelta(days=365)).isoformat(), (today - timedelta(days=95)).isoformat()
    liab = {r["account_id"]: dict(r) for r in conn.execute("SELECT * FROM credit_liabilities")}
    out = []
    for a in acct.values():
        if a["type"] != "credit":
            continue
        charges = [t for t in posted if t["account_id"] == a["account_id"] and t["flow"] == "spend"
                   and t["category_detailed"] == INTEREST and t["amount"] > 0 and t["date"] >= year_ago]
        c = liab.get(a["account_id"], {})
        minimum, last = c.get("minimum_payment_amount") or 0, c.get("last_payment_amount") or 0
        out.append({
            "account_id": a["account_id"], "name": a["name"], "apr": card_apr(c.get("aprs")),
            "interest_12m": round(sum(t["amount"] for t in charges), 2),
            "carrying": any(t["date"] >= recent for t in charges) and (a.get("balance_current") or 0) > 0,
            "statement": c.get("last_statement_balance"), "minimum": minimum or None, "last_payment": last or None,
            "near_minimum": bool(minimum > 0 and 0 < last <= minimum * 1.1 + 1
                                 and (c.get("last_statement_balance") or 0) > last + 1),
        })
    return out


# --- recurring charges ---------------------------------------------------------

def detect_recurring(txns, today: date, display_name, with_ids: bool = False) -> list[dict]:
    """Monthly and yearly charges. with_ids adds "ids", the charges themselves (whole transactions)."""
    by = defaultdict(list)
    for t in classify.collapse_splits(txns):  # a split charge is still one charge
        if t["flow"] == "spend" and t["amount"] > 0 and not t["pending"]:
            # Per account: different cards can share a description ("PRIMARY ANNUAL FEE").
            by[(display_name(t), t["account_id"])].append(t)
    recent_start = add_months(month_key(today), -5)
    rows = []
    for (name, _account), all_ in by.items():
        all_.sort(key=lambda t: t["date"])
        last = all_[-1]
        freq = series = None
        recent = [t for t in all_ if month_key(t["date"]) >= recent_start]
        months = {month_key(t["date"]) for t in recent}
        if len(months) >= 3 and len(recent) <= len(months) * 1.5:
            med = statistics.median(t["amount"] for t in recent)
            mad = statistics.median(abs(t["amount"] - med) for t in recent)
            if med >= 1 and mad / med <= 0.15:
                freq = "Monthly"
                series = [t for t in all_ if med * 0.6 <= t["amount"] <= med * 1.4]
        if not freq and 2 <= len(all_) <= 6:
            prev = all_[-2]
            gap = (date.fromisoformat(last["date"]) - date.fromisoformat(prev["date"])).days
            age = (today - date.fromisoformat(last["date"])).days
            if (330 <= gap <= 400 and abs(last["amount"] - prev["amount"]) <= max(2, prev["amount"] * 0.25)
                    and age <= 400 and last["amount"] >= 5):
                freq, series = "Yearly", all_
        if not freq:
            continue
        typical = statistics.median(t["amount"] for t in recent) if freq == "Monthly" else last["amount"]
        first = series[0]
        age = (today - date.fromisoformat(last["date"])).days
        status = ("stopped?" if freq == "Monthly" and age > 45 else
                  "next ~" + add_months(month_key(last["date"]), 12) if freq == "Yearly" else "")
        original = __import__("classify").original_name(last)
        rows.append({
            "name": name, "original_name": original if original != name else None,
            "freq": freq, "typical": round(typical, 2),
            "per_year": round(typical * 12 if freq == "Monthly" else typical, 2),
            "group": last["group"], "account_id": last["account_id"], "owner": last.get("account_owner"),
            "last_date": last["date"], "last_amount": last["amount"],
            "first_date": first["date"], "first_amount": first["amount"],
            "change": round(last["amount"] - first["amount"], 2), "status": status,
            # The charge before the latest one, for spotting a fresh price change.
            "prev_amount": series[-2]["amount"] if len(series) >= 2 and series[-1] is last else None,
            **({"ids": [t["transaction_id"] for t in series]} if with_ids else {}),
        })
    rows.sort(key=lambda r: -r["per_year"])
    return rows


# --- main ----------------------------------------------------------------------

def primary_checking(conn) -> dict | None:
    """The household's main checking account: the busiest 'checking' account that
    isn't a P2P wallet (Venmo/PayPal also report themselves as checking)."""
    rows = [dict(r) for r in conn.execute(
        """SELECT a.*, i.institution_name, (SELECT COUNT(*) FROM transactions t WHERE t.account_id = a.account_id) AS n
           FROM accounts a JOIN items i USING (item_id) WHERE a.subtype = 'checking'""")]
    rows = [r for r in rows if not any(app in (r["institution_name"] or "").upper() for app in household_config.load(conn)["p2p_apps"])]
    return max(rows, key=lambda r: r["n"]) if rows else None


def build(conn, display_name, today: date | None = None) -> dict:
    today = today or date.today()
    txns = classify.classify(conn)
    posted = [t for t in txns if not t["pending"]]
    accounts = [dict(r) for r in conn.execute(
        """SELECT a.*, i.institution_name FROM accounts a JOIN items i USING (item_id)""")]
    acct = {a["account_id"]: a for a in accounts}
    profile = profiles.advisor_view(conn)

    # Monthly cash flow (last 24 full months).
    months = full_months_back(24, today)
    m = {k: defaultdict(float) for k in months}
    for t in posted:
        b = m.get(month_key(t["date"]))
        if b is None:
            continue
        if t.get("from_savings"):
            b["from_savings"] -= t["amount"]
        if t["flow"] == "income":
            b["income"] -= t["amount"]
        elif t["flow"] == "spend":
            b["debt" if t["group"] in classify.DEBT_GROUPS else "everyday"] += t["amount"]
            b["g:" + t["group"]] += t["amount"]
    monthly = [{"month": k, "income": round(v["income"], 2), "everyday": round(v["everyday"], 2),
                "debt": round(v["debt"], 2), "net": round(v["income"] - v["everyday"] - v["debt"], 2),
                "from_savings": round(v["from_savings"], 2),
                "by_group": {g[2:]: round(x, 2) for g, x in v.items() if g.startswith("g:")}}
               for k, v in m.items()]
    first_month = month_key(min(t["date"] for t in posted)) if posted else months[0]

    def avg(keys, field):
        rows = [r for r in monthly if r["month"] in keys and r["month"] >= first_month]
        return sum(r[field] for r in rows) / len(rows) if rows else 0.0

    last3, prev3, last12 = full_months_back(3, today), full_months_back(6, today)[:3], full_months_back(12, today)
    summary = {f: {"last3": round(avg(last3, f), 2), "last12": round(avg(last12, f), 2)}
               for f in ("income", "everyday", "debt", "net")}

    def group_avg(keys, group):
        rows = [r for r in monthly if r["month"] in keys and r["month"] >= first_month]
        return sum(r["by_group"].get(group, 0) for r in rows) / len(rows) if rows else 0.0

    def detailed_total(prefixes, keys, account_type=None):
        return sum(t["amount"] for t in posted
                   if t["flow"] == "spend" and month_key(t["date"]) in keys
                   and (t["category_detailed"] or "").startswith(prefixes)
                   and (account_type is None or t["account_type"] == account_type))

    insights = []
    add = lambda **kw: insights.append({"impact": None, **kw})

    # 1. Cash flow
    n3, n12 = summary["net"]["last3"], summary["net"]["last12"]
    if n3 < 0:
        add(id="cashflow", severity="action", title=f"Spending is {money(-n3)}/month above income",
            detail=f"Over the last 3 full months, income averaged {money(summary['income']['last3'])} and spending "
                   f"{money(summary['everyday']['last3'] + summary['debt']['last3'])} "
                   f"(12-month average gap: {money(-n12)}). Closing this gap comes before saving or investing more.",
            impact=-n3 * 12)
    else:
        add(id="cashflow", severity="good", title=f"Income is covering spending, with {money(n3)}/month left over",
            detail=f"Last 3 full months. The 12-month average was {money(n12)}/month.")

    # 2. Emergency fund and low balances
    # An account imported from a file has no balance unless the person typed one: unknown, not zero.
    savings_known = any(a["subtype"] == "savings" and a["balance_current"] is not None for a in accounts)
    savings = sum(a["balance_current"] or 0 for a in accounts if a["subtype"] == "savings")
    essentials = summary["debt"]["last12"] + detailed_total(ESSENTIAL_DETAILED_PREFIXES, last12) / 12
    cover = savings / essentials if essentials else 0
    checking = primary_checking(conn)
    low_days = []
    if checking and checking["balance_current"] is not None:
        by_day = defaultdict(float)
        for t in posted:
            if t["account_id"] == checking["account_id"]:
                by_day[t["date"]] += t["amount"]
        bal, d = checking["balance_current"] or 0, today
        start = today - timedelta(days=365)
        while d >= start:
            if bal < LOW_BALANCE:
                low_days.append((str(d), bal))
            bal += by_day.get(str(d), 0)
            d -= timedelta(days=1)
    sev = "action" if cover < 3 else "watch" if cover < 6 else "good"
    if savings_known:
        add(id="emergency_fund", severity=sev,
            title=f"Savings would cover {cover:.1f} months of essential costs",
            detail=f"{money(savings)} in savings vs about {money(essentials)}/month of essentials (debt payments, utilities, "
                   f"groceries, medical, insurance, gas). A common target is 3–6 months.")
    else:
        add(id="emergency_fund", severity="info", title="Add your savings to see your safety net",
            detail="No savings account with a balance has been added yet. Connect one on the Banks page, or import its file "
                   f"with the current balance, to see how many months of essential costs (about {money(essentials)}/month) it covers.")
    # This household's own worst month: how far income fell below normal plus how far spending rose above it.
    liquid = savings + sum(a["balance_current"] or 0 for a in accounts if a["subtype"] == "checking")
    liquid_known = any(a["subtype"] in ("checking", "savings") and a["balance_current"] is not None for a in accounts)
    buffer = own_buffer(monthly, first_month, liquid) if liquid_known else None
    if buffer:
        b = buffer
        parts = ([f"income came in {money(b['income_dip'])} under its usual {money(b['baseline_income'])}"] if b["income_dip"] else []) + \
                ([f"spending ran {money(b['spend_spike'])} over its usual {money(b['baseline_spend'])}"] if b["spend_spike"] else [])
        enough = liquid >= b["worst_gap"]
        add(id="cash_buffer", severity="good" if enough and liquid >= b["six_weeks"] else "watch" if enough else "action",
            title=(f"Checking and savings ({money(liquid)}) would cover your toughest recent month" if enough
                   else f"Your toughest recent month needed {money(b['worst_gap'])}; checking and savings hold {money(liquid)}"),
            detail=f"In {b['worst_month_label']}, the toughest of the last {b['months']} months, " + " and ".join(parts)
                   + f": a gap of {money(b['worst_gap'])}. A cushion at least that size covers a month like it. "
                   f"For comparison, a study of six million bank customers found families need about six weeks of take-home pay "
                   f"(for you, about {money(b['six_weeks'])}) to get through a month when income dips and spending spikes at once.",
            impact=None if enough else b["worst_gap"] - liquid)
    # Pay went up (raises.py): deciding in advance to save part of raises (Thaler & Benartzi, JPE 2004).
    import raises as raises_mod
    rs = raises_mod.status(conn, txns, today)
    for r in rs["pending"]:
        add(id=f"raise_{r['since']}", severity="watch",
            title=f"Pay from {r['name']} went up about {money(r['per_month'])} a month",
            detail=(f"Paychecks went from about {money(r['old'])} to {money(r['new'])} on {r['since']}. "
                    + (f"You decided to save {rs['share']}% of raises: add {money(r['save'])} a month to the Month plan's Save first."
                       if rs["share"] else
                       "Deciding now to save part of it, before it becomes everyday spending, is the easiest time to save more. "
                       "Choose a share on the Month plan, under “When pay goes up”.")),
            impact=r["per_month"] * 12)
    if low_days:
        lowest = min(low_days, key=lambda x: x[1])
        add(id="low_balance", severity="action",
            title=f"Checking dropped below {money(LOW_BALANCE)} on {len(low_days)} days in the last year",
            detail=f"Lowest: {money(lowest[1])} on {lowest[0]}. A standing buffer of one month's bills in checking "
                   f"(or an automatic transfer from savings) avoids overdrafts.")

    # 3. Debt
    loans = load_loans(conn, txns, today)
    debt_pct = summary["debt"]["last3"] / summary["income"]["last3"] * 100 if summary["income"]["last3"] else 0
    known = [l for l in loans if not l["missing"]]
    total_debt = sum(l["balance"] for l in loans)
    interest_month = sum(l.get("interest_per_month", 0) for l in known)
    add(id="debt_load", severity="action" if debt_pct >= 36 else "watch" if debt_pct >= 28 else "good",
        title=f"Debt payments take {debt_pct:.0f}% of take-home pay",
        detail=f"{money(summary['debt']['last3'])}/month on the mortgage and loans (last 3 months)."
               + (f" Known balances total {money(total_debt)}" if total_debt else "")
               + (f", costing about {money(interest_month)}/month in interest." if interest_month else "." if total_debt else ""))
    missing = [l["name"] for l in loans if l["missing"]]
    if missing:
        add(id="loan_data", severity="info", title="Add loan balances and rates for payoff advice",
            detail="No balance or rate yet for: " + ", ".join(missing)
                   + ". Add them on the Household page, under Loans.")
    non_mortgage = sorted([l for l in known if l["type"] != "mortgage" and l["payment"] > 0],
                          key=lambda l: -l["apr"])
    cards = card_debt(conn, posted, acct, today)
    carrying = sorted((c for c in cards if c["carrying"]), key=lambda c: -(c["apr"] or 0))
    # A card being charged a higher rate than the top loan comes first; the card tip below says so.
    if non_mortgage and not (carrying and (carrying[0]["apr"] or 0) > non_mortgage[0]["apr"]):
        top = non_mortgage[0]
        extra = 200
        pi = top["payment"] - top["escrow"]
        n0, i0 = amortize(top["balance"], top["apr"], pi, top["promo_ends"], today)
        n1, i1 = amortize(top["balance"], top["apr"], pi, top["promo_ends"], today, extra)
        if n0 and n1:
            add(id="avalanche", severity="watch",
                title=f"Extra payments should go to {top['name']} first ({top['apr']:g}%)",
                detail=f"It has the highest rate. Adding {money(extra)}/month pays it off {n0 - n1} months sooner "
                       f"and saves about {money(i0 - i1)} in interest. Once it's gone, roll its payment into the next-highest rate.",
                impact=(i0 - i1) / max(1, n0 / 12))
        # Smallest balance first, side by side. Closing whole debts predicted paying everything off better than
        # dollars repaid (Gal & McShane, JMR 2012; observational), and the authors suggest showing both orders,
        # so the household can choose knowing what the quick wins cost in interest.
        if len(non_mortgage) >= 2:
            debts = [{"name": l["name"], "balance": l["balance"], "apr": l["apr"], "payment": l["payment"] - l["escrow"],
                      "promo_ends": l["promo_ends"]} for l in non_mortgage]
            by_rate = [d["name"] for d in sorted(debts, key=lambda d: -d["apr"])]
            by_size = [d["name"] for d in sorted(debts, key=lambda d: d["balance"])]
            if by_rate[0] != by_size[0]:
                a = payoff_order(debts, by_rate, extra, today)
                b = payoff_order(debts, by_size, extra, today)
                if a and b:
                    small = by_size[0]
                    cost = b["interest"] - a["interest"]
                    add(id="snowball", severity="info",
                        title=f"Or pay off the smallest debt first: {small} gone in {b['closed'][small]} months",
                        detail=f"With {money(extra)}/month extra, paying {small} first (smallest balance) closes it in "
                               f"{b['closed'][small]} months instead of {a['closed'][small]}, and each paid-off debt's payment "
                               f"then moves to the next smallest. "
                               + (f"It costs about {money(cost)} more in interest than highest rate first" if cost >= 1 else
                                  "It costs about the same in interest as highest rate first")
                               + ", and " + ("both loans" if len(debts) == 2 else f"all {len(debts)} loans")
                               + (f" would be paid off in {b['months']} months instead of {a['months']}. " if b["months"] != a["months"]
                                  else f" would be paid off at the same time, in {a['months']} months. ")
                               + "People who pay off whole debts one by one tend to stick with it, so if quick wins keep you going, "
                               "the extra cost can be worth it.")

    # 3b. Credit cards. Minimum payments act as an anchor that lowers what people pay (Stewart, Psychological
    # Science 2009; Keys & Wang, JFE 2019), and people spread extra across cards by balance instead of paying
    # the highest rate first (Gathergood, Mahoney, Stewart & Weber, AER 2019). So: say what interest cost,
    # point at the statement balance, and name the card to pay first.
    paid_interest = [c for c in cards if c["interest_12m"] > 0]
    if paid_interest and (carrying or sum(c["interest_12m"] for c in paid_interest) > 20):   # same floor as bank fees
        total = sum(c["interest_12m"] for c in paid_interest)
        lines = []
        for c in sorted(paid_interest, key=lambda c: -c["interest_12m"]):
            line = f"{c['name']}: {money(c['interest_12m'])}"
            if c["carrying"] and c["statement"]:
                line += f" (charged recently; last statement {money(c['statement'])}" + (f" at {c['apr']:g}%" if c["apr"] else "") + ")"
            if c["near_minimum"]:
                line += f"; the last payment, {money(c['last_payment'])}, was about the minimum"
            lines.append(line)
        add(id="card_interest", severity="action" if carrying else "watch",
            title=f"{money(total)} in credit card interest in the last 12 months",
            detail="; ".join(lines) + ". Interest is charged when a statement isn't paid in full. Paying the whole "
                   "statement balance by the due date stops it; the minimum payment is the least the bank accepts, not a target.",
            impact=total)
    if len(carrying) >= 2 and carrying[0]["apr"]:
        top, rest = carrying[0], carrying[1:]
        add(id="card_order", severity="watch",
            title=f"Put extra card payments toward {top['name']} first ({top['apr']:g}%)",
            detail=f"{len(carrying)} cards are being charged interest. {top['name']} has the highest rate. Pay the minimum on "
                   + ", ".join(f"{c['name']}" + (f" ({c['apr']:g}%)" if c["apr"] else "") for c in rest)
                   + f" and anything extra on {top['name']} until it's paid off, then move on to the next-highest rate. "
                   "Spreading extra across the cards in proportion to their balances, which is what most people do, costs more.",
            impact=None)
    elif carrying and non_mortgage and (carrying[0]["apr"] or 0) > non_mortgage[0]["apr"]:
        top = carrying[0]
        add(id="card_order", severity="watch",
            title=f"Extra payments should go to {top['name']} first ({top['apr']:g}%)",
            detail=f"It is being charged interest at a higher rate than {non_mortgage[0]['name']} ({non_mortgage[0]['apr']:g}%), "
                   "your highest-rate loan. Pay it down before putting extra toward the loan.",
            impact=None)

    # 4. Savings yield vs loan rates
    interest_income = -sum(t["amount"] for t in posted if t["category_detailed"] == "INCOME_INTEREST_EARNED"
                           and month_key(t["date"]) in last12)
    yield_pct = interest_income / savings * 100 if savings else 0
    surplus = savings - 3 * essentials
    if non_mortgage and surplus > 1000 and non_mortgage[0]["apr"] > yield_pct + 2:
        top = non_mortgage[0]
        use = min(surplus, top["balance"])
        add(id="savings_vs_debt", severity="watch",
            title=f"Savings earn ~{yield_pct:.1f}% while {top['name']} costs {top['apr']:g}%",
            detail=f"Savings beyond a 3-month cushion are about {money(surplus)}. Putting {money(use)} toward "
                   f"{top['name']} would save roughly {money(use * (top['apr'] - yield_pct) / 100)}/year, "
                   f"at the cost of a smaller safety net.",
            impact=use * (top["apr"] - yield_pct) / 100)

    # 5. Card rewards and annual fees
    # Rewards cards from the household's sorting rules (the Household page); none by default.
    reward_cards = household_config.load(conn)["card_rewards"]
    reward_ids = set()
    for n, card in enumerate(reward_cards):
        ids = {a["account_id"] for a in accounts if card["account"] in (a["name"] or "").lower()}
        reward_ids |= ids
        card_12 = [t for t in posted if t["flow"] == "spend" and month_key(t["date"]) in last12
                   and t["account_id"] in ids]
        if not card_12:
            continue
        rewards = 0.0
        bonus_spend = 0.0
        for prefix, rate, cap in card["categories"]:
            spend = sum(t["amount"] for t in card_12 if (t["category_detailed"] or "").startswith(prefix))
            counted = min(spend, cap) if cap else spend
            rewards += counted * rate + (spend - counted) * card["base_rate"]
            bonus_spend += spend
        rewards += (sum(t["amount"] for t in card_12) - bonus_spend) * card["base_rate"]
        fee = card["annual_fee"]
        add(id=f"card_rewards_{n}", severity="good" if rewards > fee * 2 else "watch",
            title=f"{card['name']} earned an estimated {money(rewards)} last year",
            detail=(f"Against its {money(fee)} annual fee " if fee else "")
                   + "(estimate from categories; check the card's own rewards summary).")
    bills = sum(t["amount"] for t in posted if t["flow"] == "spend" and month_key(t["date"]) in last12
                and t["account_type"] != "credit" and t["group"] == "Utilities")
    if bills > 1000 and reward_cards:
        best = reward_cards[0]
        add(id="bills_on_card", severity="info",
            title=f"{money(bills)}/year of utility bills are paid from checking",
            detail=f"Paying the ones that accept cards without a fee (phone and internet usually do) with "
                   f"{best['name']} would earn about {best['base_rate'] * 100:g}% back and keep them in one "
                   f"statement.", impact=bills * best["base_rate"])
    fees = [t for t in posted if month_key(t["date"]) in full_months_back(13, today) + [month_key(today)]
            and t["category_primary"] == "BANK_FEES" and t["amount"] > 0 and t["flow"] == "spend"]
    first_use = defaultdict(lambda: str(today))
    for t in posted:
        first_use[t["account_id"]] = min(first_use[t["account_id"]], t["date"])
    for a in accounts:
        if a["type"] != "credit" or a["account_id"] in reward_ids:
            continue
        if (today - date.fromisoformat(first_use[a["account_id"]])).days < 120:
            continue  # too new to judge
        # The household profile's annual_fee_removed {"<last 4>": "YYYY-MM-DD"}: the card was
        # switched to a no-fee version then, so only a fee charged after that counts.
        removed = str((profile["household"].get("annual_fee_removed") or {}).get(a["mask"] or "", ""))
        annual = sum(t["amount"] for t in fees if t["account_id"] == a["account_id"]
                     and "FEE" in (t["name"] or "").upper() and t["date"] > removed)
        use = sum(t["amount"] for t in posted if t["account_id"] == a["account_id"] and t["flow"] == "spend"
                  and month_key(t["date"]) in last12 and t["category_primary"] != "BANK_FEES")
        use = max(0.0, use)
        if annual > 0 and use < annual * 20:
            add(id=f"fee_{a['mask']}", severity="action" if use < annual * 2 else "watch",
                title=f"{a['name']} charged a {money(annual)} annual fee with {money(use)} of spending",
                detail="Unless its perks (free bags, companion fares, points) are worth more than the fee, ask the issuer "
                       "to switch it to a no-fee version. That keeps the credit line and account age.",
                impact=annual)
    other_fees = sum(t["amount"] for t in fees if "ANNUAL" not in (t["name"] or "").upper()
                     and t["category_detailed"] != "BANK_FEES_INTEREST_CHARGE"   # card interest has its own tip
                     and "MEMBERSHIP" not in (t["name"] or "").upper() and month_key(t["date"]) in last12)
    if other_fees > 20:
        add(id="bank_fees", severity="watch", title=f"{money(other_fees)} in bank fees last year",
            detail="Overdraft and service fees. Most can be avoided with a checking buffer or by asking the bank to waive them.",
            impact=other_fees)

    # 6. Subscriptions
    recurring = detect_recurring(txns, today, display_name)
    # Transfers (to a savings account that isn't linked, to family...) aren't a subscription to cancel.
    subs = [r for r in recurring if r["group"] not in classify.DEBT_GROUPS | {"Utilities", "Unlinked card payments", "Transfers & P2P"}
            and r["status"] != "stopped?"]
    ups = [r for r in recurring if r["change"] >= max(1, r["first_amount"] * 0.03) and r["status"] != "stopped?"]
    if subs:
        add(id="subscriptions", severity="info",
            title=f"{len(subs)} subscriptions and regular services cost {money(sum(r['per_year'] for r in subs))}/year",
            detail="Largest: " + ", ".join(f"{r['name']} ({money(r['per_year'])}/yr)" for r in subs[:5])
                   + ". Worth a yearly pass to cancel anything unused.")
    if ups:
        add(id="price_increases", severity="watch",
            title=("A recurring charge went up in price" if len(ups) == 1 else f"{len(ups)} recurring charges went up in price"),
            detail="; ".join(f"{r['name']}: {money(r['first_amount'])} → {money(r['last_amount'])}" for r in ups[:6])
                   + ". Providers often have cheaper plans or retention offers if you call.",
            impact=sum(r["change"] * (12 if r["freq"] == "Monthly" else 1) for r in ups))

    # 7. Spending trends and discretionary categories
    for g in DISCRETIONARY_GROUPS + ("Medical", "Transfers & P2P", "Unlinked card payments"):
        a3, p3 = group_avg(last3, g), group_avg(prev3, g)
        if a3 > 150 and p3 > 0 and a3 > p3 * 1.25:
            add(id=f"trend_{g}", severity="watch", title=f"{g} is up {round((a3 / p3 - 1) * 100)}% recently",
                detail=f"{money(a3)}/month over the last 3 months vs {money(p3)}/month the 3 before.",
                impact=(a3 - p3) * 12)
    disc = sorted(((g, group_avg(last12, g)) for g in DISCRETIONARY_GROUPS), key=lambda x: -x[1])[:3]
    disc_total = sum(v for _, v in disc)
    if disc_total > 300:
        add(id="discretionary", severity="info",
            title=f"Trimming the top 3 flexible categories by 10% frees {money(disc_total * 0.1)}/month",
            detail="12-month averages: " + ", ".join(f"{g} {money(v)}/mo" for g, v in disc) + ".",
            impact=disc_total * 0.1 * 12)

    # 8. Medical costs and tax-advantaged accounts
    medical = group_avg(last12, "Medical") * 12
    if medical > 3000 and not profiles.anyone_has(profile, "hsa_or_fsa"):
        add(id="hsa_fsa", severity="watch", title=f"Medical spending (excluding pets) is about {money(medical)}/year",
            detail="If an HSA or FSA is available through work, paying these costs pre-tax typically saves 20–30%. "
                   "Once you know, add it to your profile on the Household page.", impact=medical * 0.25)

    # 9a. Purchases charged to a savings account (e.g. PayPal funded from savings)
    from_savings = [t for t in posted if t["flow"] == "spend" and t["amount"] > 0
                    and acct[t["account_id"]]["subtype"] == "savings" and month_key(t["date"]) in last3]
    if len(from_savings) >= 3:
        total = sum(t["amount"] for t in from_savings)
        add(id="purchases_from_savings", severity="watch",
            title=f"{len(from_savings)} purchases in 3 months were paid straight from savings",
            detail=f"{money(total)} total, mostly PayPal purchases drawn from "
                   f"{acct[from_savings[0]['account_id']]['name']}. If your card is already PayPal's default, these are "
                   f"usually automatic payments (subscriptions) that keep their own funding source: check PayPal > "
                   f"Settings > Payments > Automatic payments, or a second PayPal account linked to savings.",
            impact=total * 4 * 0.01)

    # 9. P2P outflows
    p2p = group_avg(last12, "Transfers & P2P")
    if p2p > 300:
        add(id="p2p", severity="info", title=f"About {money(p2p)}/month goes out through Venmo/PayPal",
            detail="That spending is invisible to category tracking. If it's recurring (rent splits, sitters, "
                   "lessons), paying those by card or noting them helps the budget picture.")

    # 10. Retirement information
    if not profiles.anyone_has(profile, "retirement_contribution_percent"):
        add(id="retirement_info", severity="info", title="Add retirement contribution details",
            detail="Add your yearly income and retirement accounts to your profile on the Household page, so savings "
                   "advice can include 401(k) contributions, which come out of pay before the bank sees them.")

    order = {"action": 0, "watch": 1, "good": 3, "info": 2}
    insights.sort(key=lambda i: (order[i["severity"]], -(i["impact"] or 0)))
    for i in insights:
        if i["impact"] is not None:
            i["impact"] = round(i["impact"], 2)

    return {
        "as_of": str(today), "summary": summary, "monthly": monthly, "loans": loans,
        "savings": round(savings, 2), "savings_known": savings_known, "savings_yield_pct": round(yield_pct, 2),
        "investments": round(sum(a["balance_current"] or 0 for a in accounts if a["type"] == "investment"), 2),
        "essentials_per_month": round(essentials, 2), "recurring": recurring, "own_buffer": buffer,
        "insights": insights, "profile": profile,
    }
