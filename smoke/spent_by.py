"""Smoke test: who spent it (Alex / Blair / Shared) and the Used by setting.

  .venv/bin/python smoke/spent_by.py

Runs against a throwaway database; never touches real data.
"""

import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

tmp = tempfile.mkdtemp()
os.environ["FIN_DATA_DIR"] = tmp
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import classify  # noqa: E402
import db  # noqa: E402

failures = []


def check(ok: bool, what: str) -> None:
    print(("PASS " if ok else "FAIL ") + what)
    if not ok:
        failures.append(what)


conn = db.connect("production")
conn.execute("INSERT INTO items (item_id, institution_name) VALUES ('i1', 'Test')")
for acct, typ in (("amex", "credit"), ("apple", "credit"), ("jetblue", "credit"), ("chase", "credit"), ("checking", "depository")):
    conn.execute("INSERT INTO accounts (account_id, item_id, name, type, subtype) VALUES (?, 'i1', ?, ?, ?)",
                 (acct, acct, typ, "checking" if typ == "depository" else "credit card"))
for tid, acct, owner in (("t1", "amex", "ALEX D SMITH 4008"), ("t2", "amex", "BLAIR A SMITH 2010"),
                         ("t3", "apple", "Alex Smith"), ("t4", "jetblue", None), ("t5", "chase", None),
                         ("t6", "checking", None)):
    raw = {"account_owner": owner} if owner else {}
    conn.execute("""INSERT INTO transactions (transaction_id, account_id, date, name, amount, pending, category_primary, raw)
                    VALUES (?, ?, '2026-10-01', 'Store', 10, 0, 'GENERAL_MERCHANDISE', ?)""", (tid, acct, json.dumps(raw)))
conn.commit()

who = lambda: {t["transaction_id"]: t["spent_by"] for t in classify.classify(conn)}
w = who()
check(w["t1"] == "Alex" and w["t2"] == "Blair", "Amex charges go to the card member")
check(w["t3"] == "Alex", "Apple Card charges go to whose statement it is")
check(w["t4"] == w["t5"] == w["t6"] == "Shared", "accounts without card members default to Shared")
check(classify.household(conn) == ["Alex", "Blair"], "household comes from the card members")
import settings
settings.put(conn, people=["casey", "Alex  "])
check(classify.household(conn) == ["Alex", "Blair", "Casey"], "people named in Settings join the card members")
check(classify.set_account_user(conn, "chase", "casey", "test") is None, "a configured person can be picked without any card")
classify.set_account_user(conn, "chase", "Alex", "test")
settings.put(conn, people=[])
check(classify.household(conn) == ["Alex", "Blair"], "with nobody named only card members remain")
check(classify.accounts_with_card_members(conn) == {"amex", "apple"}, "Amex and Apple are per-card-member accounts")

check(classify.set_account_user(conn, "chase", "Alex", "test") is None, "Chase can be set to Alex")
check(classify.set_account_user(conn, "chase", "alex", "test") is None, "names are case-insensitive")
check(classify.set_account_user(conn, "nope", "Alex", "test") == "unknown account", "unknown accounts are refused")
check((classify.set_account_user(conn, "chase", "Mallory", "test") or "").startswith("Choose one of"),
      "only household names or Shared are accepted")
w = who()
check(w["t5"] == "Alex" and w["t4"] == "Shared", "the setting applies to that account's past transactions")
check(classify.set_account_user(conn, "chase", "Shared", "test") is None and who()["t5"] == "Shared", "and can be changed back")
classify.set_account_user(conn, "amex", "Blair", "test")
check(who()["t1"] == "Alex", "a card's own card-member data wins over the account setting")

conn.close()
shutil.rmtree(tmp, ignore_errors=True)
print("\n" + ("All checks passed." if not failures else f"{len(failures)} check(s) failed."))
sys.exit(1 if failures else 0)
