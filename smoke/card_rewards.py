"""Smoke test: the card rewards insight comes from the household's sorting rules, not the code.

  .venv/bin/python smoke/card_rewards.py

Runs against a throwaway database; never touches real data.
"""

import json
import os
import sys
import tempfile
from datetime import date
from pathlib import Path

tmp = tempfile.mkdtemp()
os.environ["FIN_DATA_DIR"] = tmp
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import db  # noqa: E402
import fin  # noqa: E402
import profiles  # noqa: E402
import tomllib  # noqa: E402
import insights  # noqa: E402

failures = []


def check(ok: bool, what: str) -> None:
    print(("PASS " if ok else "FAIL ") + what)
    if not ok:
        failures.append(what)


TODAY = date(2026, 12, 10)
conn = db.connect("production")
conn.execute("INSERT INTO items (item_id, institution_name) VALUES ('i1', 'Test Bank')")
for acct, name, typ in (("cash", "Example Cash Card", "credit"), ("other", "Other Card", "credit"),
                        ("chk", "Checking", "depository")):
    conn.execute("INSERT INTO accounts (account_id, item_id, name, type, subtype) VALUES (?, 'i1', ?, ?, ?)",
                 (acct, name, typ, "checking" if typ == "depository" else "credit card"))
rows = [  # (account, date, primary, detailed, amount)
    ("cash", "2026-09-15", "FOOD_AND_DRINK", "FOOD_AND_DRINK_GROCERIES", 7000.0),   # 6000 earns 6%, 1000 earns 1%
    ("cash", "2026-10-15", "TRANSPORTATION", "TRANSPORTATION_GAS", 1000.0),         # 3%
    ("cash", "2026-11-15", "GENERAL_MERCHANDISE", "GENERAL_MERCHANDISE_OTHER", 500.0),  # base 1%
    ("other", "2026-11-16", "GENERAL_MERCHANDISE", "GENERAL_MERCHANDISE_OTHER", 900.0),  # another card: not counted
    ("chk", "2026-11-17", "RENT_AND_UTILITIES", "RENT_AND_UTILITIES_GAS_AND_ELECTRICITY", 1500.0),  # bill from checking
]
for n, (acct, day, primary, detailed, amount) in enumerate(rows):
    conn.execute("""INSERT INTO transactions (transaction_id, account_id, date, name, amount, pending,
                    category_primary, category_detailed, raw) VALUES (?, ?, ?, 'Store', ?, 0, ?, ?, '{}')""",
                 (f"t{n}", acct, day, amount, primary, detailed))
conn.commit()

class Rules:
    """The household's rewards cards, given as the old household.toml text (the shape the import reads)."""
    @staticmethod
    def write_text(text):
        profiles._put(conn, profiles.RULES, profiles.clean_rules(tomllib.loads(text), strict=False), "test")


cfg_file = Rules()


def ids():
    return {i["id"]: i for i in insights.build(conn, fin.display_name, TODAY)["insights"]}


check("card_rewards_0" not in ids() and "bills_on_card" not in ids(), "no rewards insight without any config")

cfg_file.write_text("""
[[card_rewards]]
name = "Example Cash Card"
account = "example cash"
annual_fee = 95
base_rate = 1
  [[card_rewards.category]]
  prefix = "FOOD_AND_DRINK_GROCERIES"
  rate = 6
  cap = 6000
  [[card_rewards.category]]
  prefix = "TRANSPORTATION_GAS"
  rate = 3
[[card_rewards]]
name = "Missing its account match"
""")
got = ids()
# 6000*6% + 1000*1% + 1000*3% + 500*1% = 360 + 10 + 30 + 5 = 405
check("card_rewards_0" in got and "$405" in got["card_rewards_0"]["title"],
      f"rewards add up with a cap and a base rate: {got.get('card_rewards_0', {}).get('title')}")
check("Example Cash Card" in got["card_rewards_0"]["title"] and "$95 annual fee" in got["card_rewards_0"]["detail"],
      "the card's name and annual fee come from the config")
check(got["card_rewards_0"]["severity"] == "good", "405 against a 95 fee is good news")
check("card_rewards_1" not in got, "an entry without an account match is ignored")
check("bills_on_card" in got and "Example Cash Card" in got["bills_on_card"]["detail"]
      and "1% back" in got["bills_on_card"]["detail"], "the bills tip names the configured card and its base rate")
check("Amex" not in json.dumps(got), "nothing mentions Amex")

cfg_file.write_text('[[card_rewards]]\nname = "No-fee card"\naccount = "example cash"\nbase_rate = 2\n')
got = ids()
check("$170" in got["card_rewards_0"]["title"] and "annual fee" not in got["card_rewards_0"]["detail"],
      f"a no-fee card with only a base rate: 8500 at 2% is 170: {got['card_rewards_0']['title']}")

print("\nAll checks passed." if not failures else f"\n{len(failures)} check(s) failed.")
sys.exit(1 if failures else 0)
