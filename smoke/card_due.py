"""Smoke test: the card-payment-due alert. With room in checking it says to pay the statement in full; when the
forecast says the full payment would take checking below the cushion, it says that instead (payment reminders
can trade late fees for overdrafts: Medina, RFS 2021). Cards that report no minimum but a statement balance are
covered, and no amounts appear in the alert.

  FIN_DATA_DIR=$(mktemp -d) .venv/bin/python smoke/card_due.py
"""

import os
import sys
import tempfile
from datetime import date, timedelta
from pathlib import Path

os.environ["FIN_DATA_DIR"] = tempfile.mkdtemp()
os.environ["LOW_BALANCE_THRESHOLD"] = "500"
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import classify  # noqa: E402
import db  # noqa: E402
import smart_alerts  # noqa: E402

failures = []


def check(ok, what):
    print(("PASS " if ok else "FAIL ") + what)
    if not ok:
        failures.append(what)


TODAY = date(2026, 12, 10)
DUE = (TODAY + timedelta(days=2)).isoformat()
conn = db.connect("production")
conn.execute("INSERT INTO items (item_id, institution_name) VALUES ('i', 'Bank')")
conn.execute("INSERT INTO accounts (account_id, item_id, name, mask, type, subtype, balance_current, balance_available) "
             "VALUES ('chk', 'i', 'Checking', '1111', 'depository', 'checking', 9000, 9000)")
conn.execute("INSERT INTO accounts (account_id, item_id, name, mask, type, subtype, balance_current) "
             "VALUES ('card', 'i', 'Rewards', '2222', 'credit', 'credit card', 3200)")
db.upsert_credit_liability(conn, {"account_id": "card", "last_statement_balance": 3000, "last_statement_issue_date": "2026-11-20",
                                  "minimum_payment_amount": 40, "next_payment_due_date": DUE, "last_payment_date": "2026-10-28"})
for i, d in enumerate(("2026-10-15", "2026-10-31", "2026-11-15", "2026-11-30")):
    db.upsert_transaction(conn, {"transaction_id": f"p{i}", "account_id": "chk", "date": d, "name": "PAYROLL", "amount": -2500,
                                 "iso_currency_code": "USD", "pending": False,
                                 "personal_finance_category": {"primary": "INCOME", "detailed": "INCOME_WAGES"}})


def alert():
    got = [a for a in smart_alerts.due_dates(conn, classify.classify(conn), TODAY) if a.key.startswith("due-card")]
    return got[0] if got else None


a = alert()
check(a is not None and "full statement balance" in a.message and "cushion" not in a.message,
      "with plenty in checking: pay the full statement balance")
check(a is not None and "3000" not in a.message and "3,000" not in a.message and "$" not in a.message, "…and no amounts in the alert")
conn.execute("UPDATE accounts SET balance_current = 2000, balance_available = 2000 WHERE account_id = 'chk'")
a = alert()
check(a is not None and "below your cushion" in a.message and "at least the minimum" in a.message,
      "when the full payment would take checking below the cushion, the alert says so")
conn.execute("UPDATE credit_liabilities SET minimum_payment_amount = 0")
check(alert() is not None, "a card that reports no minimum but has a statement balance still gets the alert")
conn.execute("UPDATE credit_liabilities SET last_statement_balance = 0")
check(alert() is None, "nothing due, no alert")

print()
print("FAILED: " + "; ".join(failures) if failures else "All checks passed.")
sys.exit(1 if failures else 0)
