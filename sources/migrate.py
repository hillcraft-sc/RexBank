"""Exports from other budgeting apps: Mint, Monarch Money and YNAB.

Each of them exports every account in one CSV, with an account column, so one file makes several accounts.
`detect()` recognises the file from its column names, and `parse()` returns one Statement per account, ready
for `base.store`, with nothing to map by hand. A balance is not in any of these files, so accounts come in
without one (they can be typed later); history, names and the app's own categories do.

  Mint     Date, Description, Original Description, Amount, Transaction Type (debit/credit), Category, Account Name
  Monarch  Date, Merchant, Category, Account, Original Statement, Notes, Amount (negative = spending), Tags, Owner
  YNAB     Account, Date, Payee, Category, Memo, Outflow, Inflow  (both YNAB 4 and the newer register export)
"""

import datetime
import re

from . import csv_import
from .base import Account, SourceError, Statement

APPS = {
    "mint": ("Mint", {"date", "description", "original description", "amount", "transaction type", "category", "account name"}),
    "monarch": ("Monarch", {"date", "merchant", "category", "account", "original statement", "amount"}),
    "ynab": ("YNAB", {"account", "date", "payee", "outflow", "inflow"}),
}

# The app's own category names (lowercase, whole name) to the classifier's (primary, detailed).
CATEGORIES = {
    "groceries": ("FOOD_AND_DRINK", "FOOD_AND_DRINK_GROCERIES"), "supermarkets": ("FOOD_AND_DRINK", "FOOD_AND_DRINK_GROCERIES"),
    "restaurants": ("FOOD_AND_DRINK", "FOOD_AND_DRINK_RESTAURANT"), "restaurants & bars": ("FOOD_AND_DRINK", "FOOD_AND_DRINK_RESTAURANT"),
    "dining out": ("FOOD_AND_DRINK", "FOOD_AND_DRINK_RESTAURANT"), "dining": ("FOOD_AND_DRINK", "FOOD_AND_DRINK_RESTAURANT"),
    "fast food": ("FOOD_AND_DRINK", "FOOD_AND_DRINK_FAST_FOOD"), "coffee shops": ("FOOD_AND_DRINK", "FOOD_AND_DRINK_COFFEE"),
    "coffee": ("FOOD_AND_DRINK", "FOOD_AND_DRINK_COFFEE"), "alcohol & bars": ("FOOD_AND_DRINK", "FOOD_AND_DRINK_BEER_WINE_AND_LIQUOR"),
    "gas & fuel": ("TRANSPORTATION", "TRANSPORTATION_GAS"), "gas": ("TRANSPORTATION", "TRANSPORTATION_GAS"),
    "auto & transport": ("TRANSPORTATION", "TRANSPORTATION_OTHER_TRANSPORTATION"), "public transportation": ("TRANSPORTATION", "TRANSPORTATION_PUBLIC_TRANSIT"),
    "parking": ("TRANSPORTATION", "TRANSPORTATION_PARKING"), "taxi & ride shares": ("TRANSPORTATION", "TRANSPORTATION_TAXIS_AND_RIDE_SHARES"),
    "auto payment": ("LOAN_PAYMENTS", "LOAN_PAYMENTS_CAR_PAYMENT"), "auto insurance": ("GENERAL_SERVICES", "GENERAL_SERVICES_INSURANCE"),
    "insurance": ("GENERAL_SERVICES", "GENERAL_SERVICES_INSURANCE"), "home insurance": ("GENERAL_SERVICES", "GENERAL_SERVICES_INSURANCE"),
    "mortgage & rent": ("RENT_AND_UTILITIES", "RENT_AND_UTILITIES_RENT"), "rent": ("RENT_AND_UTILITIES", "RENT_AND_UTILITIES_RENT"),
    "mortgage": ("LOAN_PAYMENTS", "LOAN_PAYMENTS_MORTGAGE_PAYMENT"),
    "utilities": ("RENT_AND_UTILITIES", "RENT_AND_UTILITIES_GAS_AND_ELECTRICITY"), "gas & electric": ("RENT_AND_UTILITIES", "RENT_AND_UTILITIES_GAS_AND_ELECTRICITY"),
    "water": ("RENT_AND_UTILITIES", "RENT_AND_UTILITIES_WATER"), "internet & cable": ("RENT_AND_UTILITIES", "RENT_AND_UTILITIES_INTERNET_AND_CABLE"),
    "internet": ("RENT_AND_UTILITIES", "RENT_AND_UTILITIES_INTERNET_AND_CABLE"), "phone": ("RENT_AND_UTILITIES", "RENT_AND_UTILITIES_TELEPHONE"),
    "mobile phone": ("RENT_AND_UTILITIES", "RENT_AND_UTILITIES_TELEPHONE"),
    "shopping": ("GENERAL_MERCHANDISE", "GENERAL_MERCHANDISE_OTHER_GENERAL_MERCHANDISE"), "clothing": ("GENERAL_MERCHANDISE", "GENERAL_MERCHANDISE_CLOTHING_AND_ACCESSORIES"),
    "electronics & software": ("GENERAL_MERCHANDISE", "GENERAL_MERCHANDISE_ELECTRONICS"), "electronics": ("GENERAL_MERCHANDISE", "GENERAL_MERCHANDISE_ELECTRONICS"),
    "entertainment": ("ENTERTAINMENT", "ENTERTAINMENT_OTHER_ENTERTAINMENT"), "movies & dvds": ("ENTERTAINMENT", "ENTERTAINMENT_TV_AND_MOVIES"),
    "music": ("ENTERTAINMENT", "ENTERTAINMENT_MUSIC_AND_AUDIO"), "streaming services": ("ENTERTAINMENT", "ENTERTAINMENT_TV_AND_MOVIES"),
    "health & fitness": ("PERSONAL_CARE", "PERSONAL_CARE_GYMS_AND_FITNESS_CENTERS"), "gym": ("PERSONAL_CARE", "PERSONAL_CARE_GYMS_AND_FITNESS_CENTERS"),
    "doctor": ("MEDICAL", "MEDICAL_PRIMARY_CARE"), "medical": ("MEDICAL", "MEDICAL_OTHER_MEDICAL"), "pharmacy": ("MEDICAL", "MEDICAL_PHARMACIES_AND_SUPPLEMENTS"),
    "dentist": ("MEDICAL", "MEDICAL_DENTAL_CARE"), "personal care": ("PERSONAL_CARE", "PERSONAL_CARE_OTHER_PERSONAL_CARE"),
    "hair": ("PERSONAL_CARE", "PERSONAL_CARE_HAIR_AND_BEAUTY"), "travel": ("TRAVEL", "TRAVEL_OTHER_TRAVEL"), "air travel": ("TRAVEL", "TRAVEL_FLIGHTS"),
    "hotel": ("TRAVEL", "TRAVEL_LODGING"), "vacation": ("TRAVEL", "TRAVEL_OTHER_TRAVEL"),
    "education": ("GENERAL_SERVICES", "GENERAL_SERVICES_EDUCATION"), "tuition": ("GENERAL_SERVICES", "GENERAL_SERVICES_EDUCATION"),
    "childcare": ("GENERAL_SERVICES", "GENERAL_SERVICES_CHILDCARE"), "kids": ("GENERAL_SERVICES", "GENERAL_SERVICES_CHILDCARE"),
    "pets": ("GENERAL_MERCHANDISE", "GENERAL_MERCHANDISE_PET_SUPPLIES"), "gifts & donations": ("GOVERNMENT_AND_NON_PROFIT", "GOVERNMENT_AND_NON_PROFIT_DONATIONS"),
    "charity": ("GOVERNMENT_AND_NON_PROFIT", "GOVERNMENT_AND_NON_PROFIT_DONATIONS"), "gift": ("GENERAL_MERCHANDISE", "GENERAL_MERCHANDISE_GIFTS_AND_NOVELTIES"),
    "home improvement": ("HOME_IMPROVEMENT", "HOME_IMPROVEMENT_REPAIR_AND_MAINTENANCE"), "home": ("HOME_IMPROVEMENT", "HOME_IMPROVEMENT_OTHER_HOME_IMPROVEMENT"),
    "taxes": ("GOVERNMENT_AND_NON_PROFIT", "GOVERNMENT_AND_NON_PROFIT_TAX_PAYMENT"), "fees & charges": ("BANK_FEES", "BANK_FEES_OTHER_BANK_FEES"),
    "bank fee": ("BANK_FEES", "BANK_FEES_OTHER_BANK_FEES"), "financial fees": ("BANK_FEES", "BANK_FEES_OTHER_BANK_FEES"),
    "paycheck": ("INCOME", "INCOME_WAGES"), "income": ("INCOME", "INCOME_OTHER_INCOME"), "salary": ("INCOME", "INCOME_WAGES"),
    "interest income": ("INCOME", "INCOME_INTEREST_EARNED"), "interest": ("INCOME", "INCOME_INTEREST_EARNED"),
    "dividends & capital gains": ("INCOME", "INCOME_DIVIDENDS"), "bonus": ("INCOME", "INCOME_WAGES"),
    "credit card payment": ("LOAN_PAYMENTS", "LOAN_PAYMENTS_CREDIT_CARD_PAYMENT"), "student loan": ("LOAN_PAYMENTS", "LOAN_PAYMENTS_STUDENT_LOAN_PAYMENT"),
    "loan repayment": ("LOAN_PAYMENTS", "LOAN_PAYMENTS_OTHER_PAYMENT"), "transfer": (None, None),
}


def _norm(headers: list[str]) -> set[str]:
    return {h.strip().lower() for h in headers}


def detect(headers: list[str]) -> str | None:
    """'mint', 'monarch' or 'ynab' when the column names are that app's export, else None."""
    have = _norm(headers)
    return next((k for k, (_, need) in APPS.items() if need <= have), None)


def _account(name: str) -> Account:
    n = name.lower()
    if re.search(r"credit|card|visa|mastercard|amex|discover|sapphire|freedom|platinum", n):
        kind, sub = "credit", "credit card"
    elif re.search(r"mortgage|loan|auto|student|heloc", n):
        kind, sub = "loan", "loan"
    elif re.search(r"401|403|ira\b|roth|brokerage|invest|retirement", n):
        kind, sub = "investment", "brokerage"
    elif re.search(r"saving|money market|reserve|emergency", n):
        kind, sub = "depository", "savings"
    else:
        kind, sub = "depository", "checking"
    return Account(key=name, name=name, type=kind, subtype=sub)


def _category(text: str):
    text = (text or "").strip().lower()
    return CATEGORIES.get(text, (None, None)) if text and text not in ("uncategorized", "uncategorised") else (None, None)


def parse(text: str, currency: str = "USD") -> tuple[str, list[Statement]]:
    """(the app's name, one Statement per account) from a Mint, Monarch or YNAB export."""
    headers, rows = csv_import.read(text)
    app = detect(headers)
    if not app:
        raise SourceError("That isn't a Mint, Monarch or YNAB export.")
    label = APPS[app][0]
    low = {h.strip().lower(): h for h in headers}
    col = lambda name: low.get(name)  # noqa: E731
    date_col = col("date")
    fmt = csv_import.detect_date_format([r.get(date_col, "") for r in rows])
    by_account: dict[str, list[dict]] = {}
    for line, r in enumerate(rows, start=2):
        try:
            when = datetime.datetime.strptime(r[date_col].strip(), fmt).date().isoformat()
            if app == "mint":
                v = abs(csv_import.parse_amount(r[col("amount")]))
                amount = v if r[col("transaction type")].strip().lower() == "debit" else -v
                account, name, merchant, cat = r[col("account name")], r.get(col("original description")) or r[col("description")], r[col("description")], r[col("category")]
                owner = None
            elif app == "monarch":
                amount = -csv_import.parse_amount(r[col("amount")])       # Monarch writes spending as negative
                account, name, merchant, cat = r[col("account")], r.get(col("original statement")) or r[col("merchant")], r[col("merchant")], r[col("category")]
                owner = (r.get(col("owner")) or "").strip() or None if col("owner") else None
            else:
                out = csv_import.parse_amount(r[col("outflow")]) if r.get(col("outflow"), "").strip() else 0.0
                inn = csv_import.parse_amount(r[col("inflow")]) if r.get(col("inflow"), "").strip() else 0.0
                amount = abs(out) - abs(inn)
                account, name, merchant = r[col("account")], r[col("payee")], r[col("payee")]
                cat = r.get(col("category")) or r.get(col("sub category")) or ""
                owner = None
        except (ValueError, KeyError) as e:
            raise SourceError(f"Row {line}: {e}.") from None
        account = " ".join(account.split())[:60] or "Imported account"
        name = " ".join((name or merchant or "Unnamed").split())
        primary, detailed = _category(cat)
        if primary == "INCOME" and amount > 0:   # money going out is never income, whatever the app called it
            primary = detailed = None
        by_account.setdefault(account, []).append({
            "date": when, "name": name, "amount": amount, "merchant_name": (merchant or "").strip() or None, "category": cat,
            "category_primary": primary, "category_detailed": detailed, "account_owner": owner})
    out = []
    for name, txns in by_account.items():
        acct = _account(name)
        acct.currency = currency
        out.append(Statement(institution=label, account=acct, txns=txns))
    if not out:
        raise SourceError("The file has no transactions.")
    return label, out
