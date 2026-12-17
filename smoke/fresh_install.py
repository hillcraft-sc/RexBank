"""Smoke test: what a brand-new household sees, from the clean-room install test (2026-12-13).

- A bank file with a running-balance column gives the current balance (files run newest-first or oldest-first).
- An account imported without a balance is unknown, not zero: no false "checking dropped below" warning, the safety
  net asks for savings instead of saying "0.0 months", and the money score leaves that part out.
- Transfers aren't listed as subscriptions.
- A data folder the app can't write to is reported in plain words with the fix.

  FIN_DATA_DIR=$(mktemp -d) .venv/bin/python smoke/fresh_install.py
"""

import os
import stat
import sys
import tempfile
from datetime import date, timedelta
from pathlib import Path

os.environ["FIN_DATA_DIR"] = tempfile.mkdtemp()
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import db  # noqa: E402
import fin  # noqa: E402
import insights  # noqa: E402
import score  # noqa: E402
from sources import csv_import  # noqa: E402

failures = []


def check(ok, what):
    print(("PASS " if ok else "FAIL ") + what)
    if not ok:
        failures.append(what)


# --- the balance from the file's own balance column -------------------------------------------------
newest_first = 'Date,Description,Amount,Balance\n"12/12/2026","GROCER","-50.00","1,950.00"\n"12/10/2026","PAYROLL","1000.00","2000.00"\n'
oldest_first = "Posted Date,Payee,Amount,Running Balance\n2026-12-10,PAYROLL,1000.00,2000.00\n2026-12-12,GROCER,-50.00,1950.00\n"
no_balance = "Date,Description,Amount\n2026-12-10,PAYROLL,1000.00\n"
check(csv_import.preview(newest_first)["balance"] == 1950.0, "newest-first file: the balance after the newest row")
check(csv_import.preview(oldest_first)["balance"] == 1950.0, "oldest-first file with a 'Running Balance' column: the same")
check(csv_import.preview(no_balance)["balance"] is None, "no balance column: left for the person to type")

# --- an imported checking account with no balance -------------------------------------------------
TODAY = date(2026, 12, 13)
conn = db.connect("production")
conn.execute("INSERT INTO items (item_id, institution_name) VALUES ('manual-x', 'First Credit Union')")
conn.execute("INSERT INTO accounts (account_id, item_id, name, type, subtype, balance_current) "
             "VALUES ('chk', 'manual-x', 'Everyday checking', 'depository', 'checking', NULL)")
n = 0
d = TODAY - timedelta(days=150)
while d < TODAY:
    for name, amt, cat in (("PAYROLL", -2400, ("INCOME", "INCOME_WAGES")) if d.day in (1, 15) else (None, 0, None),
                           ("TRANSFER TO SAVINGS", 300, ("TRANSFER_OUT", "TRANSFER_OUT_SAVINGS")) if d.day == 20 else (None, 0, None),
                           ("STREAMFLIX", 15.49, ("ENTERTAINMENT", "ENTERTAINMENT_TV_AND_MOVIES")) if d.day == 9 else (None, 0, None),
                           ("GROCER", 80, ("FOOD_AND_DRINK", "FOOD_AND_DRINK_GROCERIES")) if d.weekday() == 5 else (None, 0, None)):
        if name:
            n += 1
            db.upsert_transaction(conn, {"transaction_id": f"t{n}", "account_id": "chk", "date": d.isoformat(), "name": name, "amount": amt,
                                         "iso_currency_code": "USD", "pending": False,
                                         "personal_finance_category": {"primary": cat[0], "detailed": cat[1]}})
    d += timedelta(days=1)
advice = insights.build(conn, fin.display_name, TODAY)
ids = {i["id"]: i for i in advice["insights"]}
check("low_balance" not in ids, "an unknown balance isn't read as $0: no 'checking dropped below' warning")
check(ids.get("emergency_fund", {}).get("title") == "Add your savings to see your safety net" and ids["emergency_fund"]["severity"] == "info",
      "no savings account yet: the safety net asks for one instead of saying 0.0 months")
check(advice["own_buffer"] is None, "no known balance in checking or savings: no cash-buffer comparison")
parts = [p["key"] for p in score.compute(conn, advice, None, None)["parts"]]
check("safety" not in parts, "the money score leaves out the safety net it can't know")
subs = ids.get("subscriptions", {}).get("detail", "")
check("TRANSFER TO SAVINGS" not in subs and "STREAMFLIX" in subs, "a regular transfer isn't called a subscription")

conn.execute("UPDATE accounts SET balance_current = 4000 WHERE account_id = 'chk'")
conn.execute("INSERT INTO accounts (account_id, item_id, name, type, subtype, balance_current) "
             "VALUES ('sav', 'manual-x', 'Savings', 'depository', 'savings', 6000)")
advice = insights.build(conn, fin.display_name, TODAY)
ids = {i["id"]: i for i in advice["insights"]}
check(ids["emergency_fund"]["title"].startswith("Savings would cover"), "with a savings balance, the usual safety-net tip")
check("safety" in [p["key"] for p in score.compute(conn, advice, None, None)["parts"]], "…and the score counts it")
conn.close()

# --- a data folder the app can't write to ------------------------------------------------------------
if os.getuid() != 0:   # root can write anywhere, so the check can't be seen as root
    ro = Path(tempfile.mkdtemp())
    ro.chmod(stat.S_IRUSR | stat.S_IXUSR)
    db.DATA_DIR, saved = ro, db.DATA_DIR
    try:
        db.connect("production")
        check(False, "an unwritable data folder is refused")
    except PermissionError as e:
        check("can't write to its data folder" in str(e) and "id -u" in str(e), "an unwritable data folder says why and how to fix it")
    finally:
        db.DATA_DIR = saved
        ro.chmod(stat.S_IRWXU)

print()
print("FAILED: " + "; ".join(failures) if failures else "All checks passed.")
sys.exit(1 if failures else 0)
