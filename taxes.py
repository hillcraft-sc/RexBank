"""Year-end tax summary (Taxes tab): what the bank data shows for each calendar
year that's useful at tax time. It's a starting point for gathering documents,
not tax advice; the official forms (W-2, 1098, 1099s, receipts) are what count.

Each line lists its transaction ids so the page can show and export them.
Refunds in a category net against it.
"""

import datetime
from collections import defaultdict

import branding


def enabled() -> bool:
    """Whether a tax pack exists for TAX_REGION. Only "us" ships today. To add a country,
    write its SECTIONS list (same shape as below), pick it by region in summary(), and
    list it here. "none" hides the Taxes tab."""
    return branding.TAX_REGION == "us"


SECTIONS = [
    # (section, line, test(t) -> bool, note)
    ("Income", "Paychecks (take-home)",
     lambda t: t["flow"] == "income" and (t["category_detailed"] or "").startswith(("INCOME_SALARY", "INCOME_WAGES")),
     "Take-home pay after payroll taxes, 401(k) and benefits. Your W-2 has the gross figures."),
    ("Income", "Interest earned",
     lambda t: t["flow"] == "income" and t["category_detailed"] == "INCOME_INTEREST_EARNED",
     "Banks send a 1099-INT when interest is $10 or more."),
    ("Income", "Dividends",
     lambda t: t["flow"] == "income" and t["category_detailed"] == "INCOME_DIVIDENDS",
     "Linked accounts only; brokerages send a 1099-DIV."),
    ("Income", "Tax refunds received",
     lambda t: t["flow"] == "income" and t["category_detailed"] == "INCOME_TAX_REFUND",
     "A state refund can be taxable if you itemized the year before."),
    ("Income", "Other income",
     lambda t: t["flow"] == "income" and (t["category_detailed"] or "") not in (
         "INCOME_INTEREST_EARNED", "INCOME_DIVIDENDS", "INCOME_TAX_REFUND")
     and not (t["category_detailed"] or "").startswith(("INCOME_SALARY", "INCOME_WAGES")),
     "Anything else the bank labeled as income."),
    ("Possible deductions and credits", "Medical and dental",
     lambda t: t["flow"] == "spend" and t["group"] == "Medical",
     "Deductible only above 7.5% of AGI when itemizing. Pet care isn't included."),
    ("Possible deductions and credits", "Charitable donations",
     lambda t: t["flow"] == "spend" and t["category_detailed"] == "GOVERNMENT_AND_NON_PROFIT_DONATIONS",
     "Only gifts the bank recognized as donations; gifts by check, Venmo or PayPal may be missing. Keep receipts."),
    ("Possible deductions and credits", "Mortgage payments",
     lambda t: t["flow"] == "spend" and t["group"] == "Mortgage",
     "Total payments, including principal and escrow. Form 1098 from the lender shows the deductible interest "
     "and property tax paid from escrow."),
    ("Possible deductions and credits", "Taxes paid directly",
     lambda t: t["flow"] == "spend" and t["category_detailed"] == "GOVERNMENT_AND_NON_PROFIT_TAX_PAYMENT",
     "Estimated tax payments, property tax not in escrow, prior-year balances. Check what each one was for."),
    ("Possible deductions and credits", "Childcare",
     lambda t: t["flow"] == "spend" and t["category_detailed"] == "GENERAL_SERVICES_CHILDCARE",
     "May qualify for the child and dependent care credit (Form 2441)."),
    ("Possible deductions and credits", "Education",
     lambda t: t["flow"] == "spend" and t["category_detailed"] == "GENERAL_SERVICES_EDUCATION",
     "Tuition may qualify for education credits (Form 1098-T from the school)."),
    ("For your records", "Work expenses reimbursed",
     lambda t: t["flow"] == "work",
     "Paid personally and reimbursed by the employer; not deductible, shown so it's not mistaken for spending."),
    ("For your records", "Contributions to investment accounts",
     lambda t: t["flow"] == "invest",
     "Money moved to brokerage or retirement accounts from linked banks. IRA contributions may be deductible."),
]


def summary(txns, today: datetime.date | None = None) -> dict:
    """{years: [...newest first], by_year: {year: [{section, line, total, count, ids, note}]}}"""
    today = today or datetime.date.today()
    years = sorted({t["date"][:4] for t in txns if not t["pending"]}, reverse=True)[:4]
    by_year = {}
    for year in years:
        rows = [t for t in txns if t["date"][:4] == year and not t["pending"]]
        lines = []
        for section, line, test, note in SECTIONS:
            hits = sorted((t for t in rows if test(t)), key=lambda t: t["date"], reverse=True)
            if not hits:
                continue
            total = sum(t["amount"] for t in hits)
            lines.append({"section": section, "line": line, "note": note, "count": len(hits),
                          # Income shows as a positive amount (Plaid: negative = money in).
                          "total": round(-total if section == "Income" else total, 2),
                          "ids": [t["transaction_id"] for t in hits]})
        by_year[year] = lines
    coverage = defaultdict(lambda: [None, None])
    for t in txns:
        c = coverage[t.get("institution") or "?"]
        c[0] = min(c[0] or t["date"], t["date"])
        c[1] = max(c[1] or t["date"], t["date"])
    return {"years": years, "current_year": str(today.year), "by_year": by_year,
            "coverage": {k: {"first": v[0], "last": v[1]} for k, v in coverage.items()}}
