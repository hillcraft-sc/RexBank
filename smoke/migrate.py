"""Smoke test: importing exports from Mint, Monarch and YNAB (several accounts in one file, no column mapping).

  FIN_DATA_DIR=$(mktemp -d) .venv/bin/python smoke/migrate.py
"""

import os
import sys
import tempfile
from pathlib import Path

os.environ["FIN_DATA_DIR"] = tempfile.mkdtemp()
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import classify  # noqa: E402
import db  # noqa: E402
from sources import base, csv_import, migrate  # noqa: E402

failures = []


def check(ok, what):
    print(("PASS " if ok else "FAIL ") + what)
    if not ok:
        failures.append(what)


MINT = '''"Date","Description","Original Description","Amount","Transaction Type","Category","Account Name","Labels","Notes"
"11/03/2026","Whole Foods","WHOLEFDS MKT #123","82.40","debit","Groceries","Everyday Checking","",""
"11/01/2026","Acme Payroll","ACME CORP PAYROLL","3000.00","credit","Paycheck","Everyday Checking","",""
"11/05/2026","Chase Sapphire","PAYMENT THANK YOU","500.00","credit","Credit Card Payment","Sapphire Card","",""
"11/05/2026","Chase Sapphire","CHASE CREDIT CRD AUTOPAY","500.00","debit","Credit Card Payment","Everyday Checking","",""
"11/06/2026","Shell","SHELL OIL 5712","41.10","debit","Gas & Fuel","Sapphire Card","",""
'''
MONARCH = '''"Date","Merchant","Category","Account","Original Statement","Notes","Amount","Tags","Owner"
"2026-11-03","Trader Joe's","Groceries","Joint Checking (...1234)","TRADER JOE S #55","","-64.20","","Alex"
"2026-11-01","Acme","Paycheck","Joint Checking (...1234)","ACME PAYROLL","","2800.00","","Blair"
"2026-11-04","Netflix","Entertainment & Recreation","Rewards Visa","NETFLIX.COM","","-15.49","",""
'''
YNAB = '''"Account","Flag","Date","Payee","Category Group/Category","Category Group","Category","Memo","Outflow","Inflow","Cleared"
"Checking","","11/03/2026","Kroger","Food: Groceries","Food","Groceries","","$72.10","$0.00","Cleared"
"Checking","","11/01/2026","Acme Payroll","Inflow: Ready to Assign","Inflow","Ready to Assign","","$0.00","$2,500.00","Cleared"
"Savings","","11/02/2026","Transfer : Checking","","","","","$0.00","$200.00","Cleared"
'''

check(migrate.detect(csv_import.read(MINT)[0]) == "mint" and migrate.detect(csv_import.read(MONARCH)[0]) == "monarch"
      and migrate.detect(csv_import.read(YNAB)[0]) == "ynab", "each app's file is recognised from its columns")
check(migrate.detect(csv_import.read("Date,Description,Amount\n2026-03-01,A,1\n")[0]) is None, "an ordinary bank CSV is not mistaken for one")

label, mint = migrate.parse(MINT)
by = {s.account.name: s for s in mint}
check(label == "Mint" and set(by) == {"Everyday Checking", "Sapphire Card"}, "a Mint file makes one account per Account Name")
check(by["Sapphire Card"].account.type == "credit" and by["Everyday Checking"].account.subtype == "checking", "…with a sensible kind of account")
groc = next(t for t in by["Everyday Checking"].txns if t["merchant_name"] == "Whole Foods")
pay = next(t for t in by["Everyday Checking"].txns if t["merchant_name"] == "Acme Payroll")
check(groc["amount"] == 82.40 and pay["amount"] == -3000.0, "debits are money out and credits money in")
check(groc["name"] == "WHOLEFDS MKT #123" and groc["date"] == "2026-11-03", "the bank's original text is the name and dates are read")

_, mon = migrate.parse(MONARCH)
mb = {s.account.name: s for s in mon}
check(set(mb) == {"Joint Checking (...1234)", "Rewards Visa"}, "a Monarch file makes one account per Account")
check(next(t for t in mb["Joint Checking (...1234)"].txns if "TRADER" in t["name"])["amount"] == 64.20, "Monarch's negative spending becomes money out")
check({t["account_owner"] for t in mb["Joint Checking (...1234)"].txns} == {"Alex", "Blair"}, "its Owner column becomes the card member")

_, ynab = migrate.parse(YNAB)
yb = {s.account.name: s for s in ynab}
check(yb["Checking"].txns[0]["amount"] == 72.10 and next(t for t in yb["Checking"].txns if t["name"] == "Acme Payroll")["amount"] == -2500.0,
      "YNAB's outflow and inflow columns become money out and in")
check(yb["Savings"].account.subtype == "savings", "a savings account is recognised by its name")

conn = db.connect("production")
for st in mint + mon + ynab:
    base.store(conn, st, label.lower())
n1 = conn.execute("SELECT COUNT(*) FROM transactions").fetchone()[0]
for st in mint:
    r = base.store(conn, st, "mint")
check(conn.execute("SELECT COUNT(*) FROM transactions").fetchone()[0] == n1, "importing the same file again adds nothing")

rows = classify.classify(conn)
def find(frag):
    return next(t for t in rows if frag in (t.get("name") or ""))
check(find("WHOLEFDS")["group"] == "Food & drink" and find("SHELL")["group"] == "Transportation", "the app's categories land in this app's categories")
check(find("ACME CORP PAYROLL")["flow"] == "income", "a paycheck is income")
check(sum(1 for t in rows if "PAYMENT THANK YOU" in t["name"] or "AUTOPAY" in t["name"] if t["flow"] == "internal") == 2,
      "a card payment in both accounts is paired so it isn't counted twice")

# ---- the same purchase twice: an import and a bank connection -------------------------------------------------
conn.execute("INSERT INTO items (item_id, institution_name) VALUES ('live', 'Live Bank')")
conn.execute("INSERT INTO accounts (account_id, item_id, name, type, subtype) VALUES ('livechk', 'live', 'Checking', 'depository', 'checking')")
for i, (d, nm, amt) in enumerate([("2026-11-03", "WHOLEFDS MKT #123", 82.40), ("2026-11-20", "RANDOM BOOKSTORE", 19.0)]):
    db.upsert_transaction(conn, {"transaction_id": f"live{i}", "account_id": "livechk", "date": d, "name": nm, "amount": amt,
                                 "iso_currency_code": "USD", "pending": False,
                                 "personal_finance_category": {"primary": "GENERAL_MERCHANDISE", "detailed": "GENERAL_MERCHANDISE_OTHER_GENERAL_MERCHANDISE"}})
rows = classify.classify(conn)
pairs = classify.find_duplicates(rows)
check(len(pairs) == 1 and pairs[0]["keep"]["account_id"] == "livechk" and pairs[0]["drop"]["account_id"].startswith("manual-mint"),
      "the same purchase in an import and a bank connection is found, keeping the bank's copy")
check(not any(p["keep"]["transaction_id"] == "live1" or p["drop"]["transaction_id"] == "live1" for p in pairs), "a purchase with no twin is left alone")
before = sum(t["amount"] for t in rows if t["flow"] == "spend")
k, d = pairs[0]["keep"]["transaction_id"], pairs[0]["drop"]["transaction_id"]
check(classify.merge_duplicates(conn, [(k, d)], "a@example.com") == 1, "merging records it")
after_rows = classify.classify(conn)
check(round(before - sum(t["amount"] for t in after_rows if t["flow"] == "spend"), 2) == 82.40, "the merged copy stops counting as spending")
check(next(t for t in after_rows if t["transaction_id"] == d)["group"] == "Merged duplicate" and not classify.find_duplicates(after_rows),
      "…is labelled, and is not offered again")
check(classify.undo(conn).startswith("Merged 1 duplicate") and len(classify.find_duplicates(classify.classify(conn))) == 1, "undo brings it back")

try:
    migrate.parse("Date,Description,Amount\n2026-03-01,A,1\n")
    check(False, "an unrelated file is refused")
except migrate.SourceError:
    check(True, "an unrelated file is refused")

if failures:
    print(f"\n{len(failures)} failed")
    sys.exit(1)
print("\nall passed")
