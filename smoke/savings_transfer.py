"""Smoke test: money moved to a savings account that isn't linked is saved, not spent.

  FIN_DATA_DIR=$(mktemp -d) .venv/bin/python smoke/savings_transfer.py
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
from sources import base  # noqa: E402

failures = []


def check(ok, what):
    print(("PASS " if ok else "FAIL ") + what)
    if not ok:
        failures.append(what)


conn = db.connect("production")
conn.execute("INSERT INTO items (item_id, institution_name) VALUES ('i', 'Bank')")
conn.execute("INSERT INTO accounts (account_id, item_id, name, type, subtype, balance_current) VALUES ('chk', 'i', 'Checking', 'depository', 'checking', 3000)")
conn.execute("INSERT INTO accounts (account_id, item_id, name, type, subtype, balance_current) VALUES ('card', 'i', 'Card', 'credit', 'credit card', 200)")
n = 0


def add(acct, day, name, amount, primary=None, detailed=None):
    global n
    n += 1
    if primary is None:   # as a file import would sort it
        primary, detailed = base.categorize(name, "", amount, "credit" if acct == "card" else "depository")
    db.upsert_transaction(conn, {"transaction_id": f"t{n}", "account_id": acct, "date": day, "name": name, "amount": amount,
                                 "iso_currency_code": "USD", "pending": False,
                                 "personal_finance_category": {"primary": primary, "detailed": detailed}})
    return f"t{n}"


ids = {
    "file": add("chk", "2026-11-20", "TRANSFER TO SAVINGS", 300),
    "abbrev": add("chk", "2026-11-21", "ONLINE XFER TO SAV 1234", 50),
    "plaid": add("chk", "2026-11-22", "Digit", 10, "TRANSFER_OUT", "TRANSFER_OUT_SAVINGS"),
    "person": add("chk", "2026-11-23", "TRANSFER TO BLAIR", 40),
    "shop": add("chk", "2026-11-24", "SAVINGS MART", 25, "FOOD_AND_DRINK", "FOOD_AND_DRINK_GROCERIES"),
    "card": add("card", "2026-11-25", "SAVINGS BANK TRANSFER", 60, "TRANSFER_OUT", "TRANSFER_OUT_SAVINGS"),
    "back": add("chk", "2026-11-26", "TRANSFER FROM SAVINGS", -100),
    "pay": add("chk", "2026-11-01", "PAYROLL", -4000, "INCOME", "INCOME_WAGES"),
}
rows = {t["transaction_id"]: t for t in classify.classify(conn)}
f = lambda k: (rows[ids[k]]["flow"], rows[ids[k]]["group"])
check(f("file") == ("invest", "Savings"), "a file import's 'TRANSFER TO SAVINGS' is saved, not spent")
check(f("abbrev") == ("invest", "Savings"), "…and 'XFER TO SAV'")
check(f("plaid") == ("invest", "Savings"), "Plaid's own savings-transfer category is saved")
check(f("person")[0] == "spend", "a transfer to a person is still money that leaves")
check(f("shop")[0] == "spend", "a shop with 'savings' in its name is still spending")
check(f("card")[0] == "spend", "only bank accounts: nothing from a credit card counts")
check(f("back")[0] == "inflow", "money coming back from savings is money in, not income")

monthly = {m["month"]: m for m in insights.build(conn, fin.display_name, date(2026, 12, 13))["monthly"]}
check(monthly["2026-11"]["everyday"] == 40 + 60 + 25, "November's spending leaves out the 350 saved (40 + 60 + 25 = 125)")

# Once the savings account is linked, the same transfer pairs up as a move between the household's own accounts.
conn.execute("INSERT INTO accounts (account_id, item_id, name, type, subtype, balance_current) VALUES ('sav', 'i', 'Savings', 'depository', 'savings', 900)")
add("sav", "2026-11-20", "TRANSFER FROM CHECKING", -300, "TRANSFER_IN", "TRANSFER_IN_ACCOUNT_TRANSFER")
rows = {t["transaction_id"]: t for t in classify.classify(conn)}
check(rows[ids["file"]]["flow"] == "internal", "with savings linked, the transfer is between your own accounts")

print()
print("FAILED: " + "; ".join(failures) if failures else "All checks passed.")
sys.exit(1 if failures else 0)
