"""Smoke test: credit card tips. Card interest gets its own tip (not lumped into bank fees), a card paid at
about the minimum is named, the highest-rate card being charged interest comes first, and a card that costs
more than the top loan takes the extra payments ahead of it.

  FIN_DATA_DIR=$(mktemp -d) .venv/bin/python smoke/card_debt.py
"""

import os
import sys
import tempfile
from datetime import date
from pathlib import Path

os.environ["FIN_DATA_DIR"] = tempfile.mkdtemp()
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import classify  # noqa: E402
import db  # noqa: E402
import fin  # noqa: E402
import insights  # noqa: E402

failures = []


def check(ok, what):
    print(("PASS " if ok else "FAIL ") + what)
    if not ok:
        failures.append(what)


TODAY = date(2026, 12, 10)
conn = db.connect("production")
conn.execute("INSERT INTO items (item_id, institution_name) VALUES ('i', 'Bank')")
for acc, name, typ, bal in [("chk", "Checking", "depository", 4000), ("hi", "High Card", "credit", 3000),
                            ("lo", "Low Card", "credit", 1500), ("paid", "Paid Card", "credit", 200)]:
    conn.execute("INSERT INTO accounts (account_id, item_id, name, type, subtype, balance_current) VALUES (?, 'i', ?, ?, ?, ?)",
                 (acc, name, typ, "checking" if typ == "depository" else "credit card", bal))
db.upsert_credit_liability(conn, {"account_id": "hi", "last_statement_balance": 2900, "minimum_payment_amount": 90,
                                  "last_payment_amount": 95, "aprs": [{"apr_type": "purchase_apr", "apr_percentage": 27.5},
                                                                      {"apr_type": "cash_apr", "apr_percentage": 29.9}]})
db.upsert_credit_liability(conn, {"account_id": "lo", "last_statement_balance": 1400, "minimum_payment_amount": 40,
                                  "last_payment_amount": 400, "aprs": [{"apr_type": "purchase_apr", "apr_percentage": 19.0}]})
db.upsert_credit_liability(conn, {"account_id": "paid", "last_statement_balance": 200, "minimum_payment_amount": 25,
                                  "last_payment_amount": 200, "aprs": [{"apr_type": "purchase_apr", "apr_percentage": 24.0}]})
n = 0


def add(acct, day, primary, detailed, amount, name):
    global n
    n += 1
    db.upsert_transaction(conn, {"transaction_id": f"t{n}", "account_id": acct, "date": day, "name": name, "amount": amount,
                                 "iso_currency_code": "USD", "pending": False,
                                 "personal_finance_category": {"primary": primary, "detailed": detailed}})


for m in ("2026-07", "2026-08", "2026-09", "2026-10", "2026-11"):
    add("chk", f"{m}-01", "INCOME", "INCOME_WAGES", -5000, "PAYROLL")
    add("hi", f"{m}-20", "BANK_FEES", "BANK_FEES_INTEREST_CHARGE", 60, "INTEREST CHARGE")
    add("lo", f"{m}-21", "BANK_FEES", "BANK_FEES_INTEREST_CHARGE", 20, "INTEREST CHARGE")
    add("chk", f"{m}-05", "FOOD_AND_DRINK", "FOOD_AND_DRINK_GROCERIES", 600, "GROCER")
add("paid", "2026-02-20", "BANK_FEES", "BANK_FEES_INTEREST_CHARGE", 5, "INTEREST CHARGE")   # long ago: not carrying now
add("chk", "2026-10-03", "BANK_FEES", "BANK_FEES_OVERDRAFT_FEES", 35, "OVERDRAFT FEE")

ins = {i["id"]: i for i in insights.build(conn, fin.display_name, TODAY)["insights"]}
ci = ins.get("card_interest")
check(ci is not None and ci["title"].startswith("$405") and ci["severity"] == "action",
      "card interest over 12 months: 5×60 + 5×20 + 5 = 405, an action while cards carry a balance")
check(ci and "High Card" in ci["detail"] and "about the minimum" in ci["detail"] and "Low Card" in ci["detail"]
      and ci["detail"].count("about the minimum") == 1, "the card paid at about its minimum is named; the other isn't")
check(ci and "statement" in ci["detail"] and "27.5%" in ci["detail"], "…with its statement balance and purchase rate")
fees = ins.get("bank_fees")
check(fees is None or "$405" not in fees["title"], "card interest isn't counted as bank fees")
co = ins.get("card_order")
check(co is not None and "High Card" in co["title"] and "27.5%" in co["title"] and "Low Card" in co["detail"]
      and "Paid Card" not in co["detail"], "extra goes to the highest-rate card being charged interest; a card paid in full isn't listed")
cards = {c["account_id"]: c for c in insights.card_debt(conn, [t for t in classify.classify(conn) if not t["pending"]],
                                                        {r["account_id"]: dict(r) for r in conn.execute("SELECT * FROM accounts")}, TODAY)}
check(cards["hi"]["carrying"] and cards["lo"]["carrying"] and not cards["paid"]["carrying"], "carrying a balance = recent interest and money owed")
check(insights.card_apr('[{"apr_type": "cash_apr", "apr_percentage": 29.9}]') == 29.9 and insights.card_apr("[]") is None,
      "with no purchase rate, the highest listed rate is used")

# ---- a card that costs more than the top loan takes the extra first ------------------------------------------
import profiles  # noqa: E402
profiles.save_loans(conn, [{"name": "Car loan", "type": "auto", "match": "CAR LENDER", "balance": 9000, "apr": 6.5}], "t")
for m in ("2026-09", "2026-10", "2026-11"):
    add("chk", f"{m}-12", "LOAN_PAYMENTS", "LOAN_PAYMENTS_CAR_PAYMENT", 300, "CAR LENDER")
ins = {i["id"]: i for i in insights.build(conn, fin.display_name, TODAY)["insights"]}
check("avalanche" not in ins, "no 'pay the loan first' tip while a card costs more")
conn.execute("DELETE FROM transactions WHERE account_id = 'lo'")   # Low Card no longer charged interest
conn.execute("UPDATE accounts SET balance_current = 0 WHERE account_id = 'lo'")
ins = {i["id"]: i for i in insights.build(conn, fin.display_name, TODAY)["insights"]}
check(ins.get("card_order") and "High Card" in ins["card_order"]["title"] and "Car loan" in ins["card_order"]["detail"],
      "with one card carrying, it's put ahead of the lower-rate loan")

print()
print("FAILED: " + "; ".join(failures) if failures else "All checks passed.")
sys.exit(1 if failures else 0)
