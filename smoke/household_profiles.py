"""Smoke test: the household profile, each person's profile, loans, the advice log and the sorting
rules live in the database, older installs' files are moved in once, and everything that reads
them (sorting, insights, net worth, the Ask tab, the review's summary) sees the same thing.

  FIN_DATA_DIR=$(mktemp -d) .venv/bin/python smoke/household_profiles.py

Runs over a throwaway database in a temp folder.
"""

import os
import sys
import tempfile
from datetime import date
from pathlib import Path

tmp = tempfile.mkdtemp()
os.environ["FIN_DATA_DIR"] = tmp
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import balances  # noqa: E402
import classify  # noqa: E402
import db  # noqa: E402
import fin  # noqa: E402
import household_config  # noqa: E402
import insights  # noqa: E402
import profiles  # noqa: E402
import settings  # noqa: E402

failures = []


def check(ok: bool, what: str) -> None:
    print(("PASS " if ok else "FAIL ") + what)
    if not ok:
        failures.append(what)


def refused(fn, *args) -> str:
    try:
        fn(*args)
    except profiles.ProfileError as e:
        return str(e)
    return ""


TODAY = date(2026, 12, 10)
conn = db.connect("production")
data = db.household_dir("production")   # the old files sit in the household's folder (the upgrade moved them there)
conn.execute("INSERT INTO items (item_id, institution_name) VALUES ('i1', 'Test Bank')")
for acct, name, typ, mask, bal in (("chk", "Checking", "depository", None, 5000), ("car", "Car loan", "loan", "1234", 9000)):
    conn.execute("INSERT INTO accounts (account_id, item_id, name, type, subtype, mask, balance_current) "
                 "VALUES (?, 'i1', ?, ?, ?, ?, ?)", (acct, name, typ, typ, mask, bal))
for n, month in enumerate(("2026-06", "2026-07", "2026-08", "2026-09", "2026-10", "2026-11")):
    conn.execute("""INSERT INTO transactions (transaction_id, account_id, date, name, amount, pending,
                    category_primary, category_detailed, raw) VALUES (?, 'chk', ?, 'EXAMPLE MORTGAGE CO PMT', 2000, 0,
                    'LOAN_PAYMENTS', 'LOAN_PAYMENTS_MORTGAGE_PAYMENT', '{}')""", (f"m{n}", f"{month}-05"))
conn.execute("""INSERT INTO transactions (transaction_id, account_id, date, name, amount, pending,
                category_primary, category_detailed, raw) VALUES ('w1', 'chk', '2026-11-20', 'EXAMPLE CORP EXPENSE REIMB', -300, 0,
                'INCOME', 'INCOME_OTHER_INCOME', '{}')""")
conn.commit()

# --- an older install's files ----------------------------------------------------------------
(data / "household.toml").write_text('''
people = ["alex", "Blair"]
loan_payees = ["acme credit union"]
employers = ["EXAMPLE CORP"]
work_card_issuers = ["AMEX"]
p2p_apps = ["VENMO"]
[merchant_groups]
"SOME TRAVEL SITE" = "Travel"
[[shared_bill_share]]
label = "Streaming plan share"
group = "Entertainment"
amounts = [8.00, 12.50]
[[card_rewards]]
name = "Example Cash Card"
account = "Example Cash"
annual_fee = 95
  [[card_rewards.category]]
  prefix = "FOOD_AND_DRINK_GROCERIES"
  rate = 6
  cap = 6000
[[card_rewards]]
name = "Half filled in"
''')
(data / "profile.toml").write_text(('''
profile_updated = 2026-11-01
goals = ["Build a six-month emergency fund", "Pay off the car loan"]
context = ["Friends pay us back through Venmo.", "{long}"]
open_items = ["Find out about an HSA"]
advisor_feedback = ["Declined: refinancing the mortgage"]
home_value = { value = 420000, as_of = 2026-10-15 }
gross_annual_income = { alex = "$95,000", blair = "about 60k" }
retirement_contribution_percent = 8
employer_match = "none"
retirement_accounts = ["401(k) at work"]
annual_fee_removed = { "4321" = 2026-03-01 }
pets = "one dog"
''').replace("{long}", "x" * 900))
(data / "loans.toml").write_text('''
[[loan]]
name = "Home mortgage"
type = "mortgage"
match = "EXAMPLE MORTGAGE CO"
balance = 250000
apr = 6.25
escrow = 600
[[loan]]
name = "Car loan"
type = "car"
match = "EXAMPLE AUTO FINANCE"
plaid_mask = "1234"
apr = 5.9
[[loan]]
name = "Store financing"
match = "EXAMPLE STORE CREDIT"
balance = 1800
apr = 24.99
promo_ends = 2027-06-30
''')
(data / "advisor-feedback.md").write_text("# Advisor feedback\n\n- 2026-12-01 · declined · Blair: Cancel the gym (note: we use it)\n"
                                           "- something written by hand\n")

fin.import_old_files(conn)
check(not any((data / f).exists() for f in ("household.toml", "profile.toml", "loans.toml", "advisor-feedback.md")),
      "each old file is moved in and no longer read")
check(all((data / f"{f}.imported").exists() for f in ("household.toml", "profile.toml", "loans.toml", "advisor-feedback.md")),
      "the old files are kept, renamed *.imported")
check(profiles.import_files(conn) == ([], []), "a second start imports nothing")

check([classify.first_name(n) for n in settings.people(conn)] == ["Alex", "Blair"], "the people listed in the file join Settings")
rules = household_config.load(conn)
check(rules["loan_payees"] == ("ACME CREDIT UNION",) and rules["merchant_groups"] == {"SOME TRAVEL SITE": "Travel"}
      and rules["p2p_apps"] == ("VENMO",), "sorting rules come from the database")
check([c["name"] for c in rules["card_rewards"]] == ["Example Cash Card"], "a half-filled card in an old file is dropped, not fatal")
check(rules["employers"] == ("EXAMPLE CORP",) and rules["work_card_issuers"] == ("AMEX",),
      "a person's employers and work cards count for the whole household")
check({t["transaction_id"]: t["flow"] for t in classify.classify(conn)}["w1"] == "work",
      "so the employer's repayment is still sorted as work, as it was with the file")

alex, blair = profiles.get(conn, "person:Alex"), profiles.get(conn, "person:Blair")
check(alex.get("gross_annual_income") == 95000 and alex.get("retirement_contribution_percent") == 8
      and alex.get("employer_match") == "none" and alex.get("employers") == ["EXAMPLE CORP"],
      "the single-person details go to the owner's profile (the first person named)")
check(blair.get("notes") == ["gross annual income: about 60k"] and "gross_annual_income" not in blair,
      "a value given per person goes to that person; one that isn't a number is kept as a note")
house = profiles.get(conn, "household")
check(house["goals"] == ["Build a six-month emergency fund", "Pay off the car loan"], "goals keep their order")
check("pets: one dog" in house["context"], "a key of the household's own becomes a context line, so nothing is lost")
check("x" * 900 in house["context"], "a long line is kept whole")
check(house["home_value"] == {"value": 420000, "as_of": "2026-10-15"} and house["annual_fee_removed"] == {"4321": "2026-03-01"},
      "the home value and fee dates are kept")
log = profiles.advice_log(conn)
check(len(log) == 3, f"decisions from the profile and the advice file are in the log ({len(log)})")
check(any(e["decision"] == "declined" and e["who"] == "Blair" and e["note"] == "we use it" for e in log)
      and any(e["decision"] == "noted" and e["recommendation"] == "something written by hand" for e in log),
      "logged lines keep who, what and the note; a line written by hand is kept as noted")

# --- loans --------------------------------------------------------------------------------------
loans = {l["name"]: l for l in insights.load_loans(conn, classify.classify(conn), TODAY)}
mort, car, store = loans["Home mortgage"], loans["Car loan"], loans["Store financing"]
check(mort["payment"] == 2000 and mort["escrow"] == 600, "the monthly payment comes from matching transactions")
check(mort["balance"] == 250000 and mort["balance_source"] == "entered" and not mort["missing"], "an entered balance is used")
check(mort["months_left"] and "extra_payment_scenarios" not in mort, "a mortgage gets a payoff date but no extra-payment table")
check(car["balance"] == 9000 and car["balance_source"] == "linked account", "a linked account's balance wins")
check(store["promo_ends"] == "2027-06-30" and not store["missing"], "an offer's end date is kept")
check({m["label"] for m in balances._manual_loans(conn)} == {"Home mortgage", "Store financing"},
      "net worth counts entered balances, not loans taken from linked accounts")
check(balances._home_value(conn) == 420000, "the home value counts in net worth")
profiles.save_loans(conn, [{"name": "No rate yet", "match": "X", "balance": "100"}, {"name": "", "match": "", "balance": ""}], "test")
check(insights.load_loans(conn, [], TODAY)[0]["missing"] == ["apr"] and len(profiles.loans(conn)) == 1,
      "a loan with no rate is reported as missing it (0 would be a real rate); a blank row is dropped")
profiles.save_loans(conn, [{"name": "Finished loan", "match": "X", "balance": "0", "apr": "9"}, {"name": "No balance yet", "balance": "", "apr": "5"}], "test")
done, blank = insights.load_loans(conn, [], TODAY)
check(done["paid_off"] and not done["missing"] and done["payment"] == 0 and not blank["paid_off"] and blank["missing"] == ["balance"],
      "a balance of 0 means paid off; a blank balance is missing")
tip = next(i for i in insights.build(conn, fin.display_name, TODAY)["insights"] if i["id"] == "loan_data")
check("No balance yet" in tip["detail"] and "Finished loan" not in tip["detail"], "the Advisor doesn't ask about a paid-off loan")
check("same name" in refused(profiles.save_loans, conn, [{"name": "A"}, {"name": "a"}], "t"), "two loans can't share a name")

# --- what everyone reads ------------------------------------------------------------------------
view = profiles.advisor_view(conn)
check(set(view["people"]) == {"Alex", "Blair"} and view["household"]["updated"], "the advisor sees the household and each person with a profile")
ids = {i["id"] for i in insights.build(conn, fin.display_name, TODAY)["insights"]}
check("retirement_info" not in ids, "someone's retirement contribution silences the reminder")
profiles.save_person(conn, "Alex", {**alex, "retirement_contribution_percent": ""}, "test")
ids = {i["id"] for i in insights.build(conn, fin.display_name, TODAY)["insights"]}
check("retirement_info" in ids, "with nobody's contribution filled in, the reminder is shown")
profiles.save_person(conn, "Blair", {"retirement_contribution_percent": "6", "goals": "Learn to invest\n\n"}, "test")
ids = {i["id"] for i in insights.build(conn, fin.display_name, TODAY)["insights"]}
check("retirement_info" not in ids and profiles.get(conn, "person:Blair")["goals"] == ["Learn to invest"],
      "anyone's profile counts, and blank lines are dropped")

# --- what people type ----------------------------------------------------------------------------
check("number" in refused(profiles.save_household, conn, {"home_value": {"value": "a lot"}}, "t"), "a home value must be a number")
check("between" in refused(profiles.save_person, conn, "Alex", {"retirement_contribution_percent": "150"}, "t"),
      "a contribution over 100% is refused")
check("decided" in refused(profiles.log_advice, conn, "maybe", "x", None, "Alex"), "a decision must be one of the choices")
check("account" in refused(profiles.save_rules, conn, {"card_rewards": [{"name": "Card"}]}, "t"),
      "the page refuses a rewards card without its account")
r = profiles.clean_rules({"card_rewards": [{"name": "C", "account": "c", "category": "food_and_drink 6% up to 6,000; GAS 3"}],
                          "merchant_groups": [{"merchant": "priceline", "group": "Travel"}, {"merchant": "", "group": ""}],
                          "shared_bill_share": [{"label": "Phone", "group": "Utilities", "amounts": "$70, 180"}]})
check(r["card_rewards"][0]["category"] == [{"prefix": "FOOD_AND_DRINK", "rate": 6, "cap": 6000}, {"prefix": "GAS", "rate": 3}],
      "bonus categories typed as text are read")
check(r["merchant_groups"] == {"PRICELINE": "Travel"} and r["shared_bill_share"][0]["amounts"] == [70.0, 180.0],
      "merchant fixes and shared-bill amounts from the page are read; empty rows are dropped")

# --- who may change what -------------------------------------------------------------------------
owner, member, viewer = ({"name": "Alex Smith", "role": "owner"}, {"name": "Blair Jones", "role": "member"},
                         {"name": "Casey", "role": "viewer"})
check(profiles.can_edit_person(owner, "Blair") and profiles.can_edit_person(member, "Blair"), "an owner or the person may change a profile")
check(not profiles.can_edit_person(member, "Alex") and not profiles.can_edit_person(viewer, "Casey"),
      "a member can't change someone else's, and a viewer can't change any")
page = profiles.page_view(conn, member)
check([p["name"] for p in page["people"]][0] == "Blair" and page["people"][0]["you"] and page["people"][0]["can_edit"]
      and not next(p for p in page["people"] if p["name"] == "Alex")["can_edit"], "the page puts you first and says what you may change")
check(page["people"][1]["data"].get("gross_annual_income") == 95000, "everyone can read every profile")
check(not profiles.page_view(conn, viewer)["can_edit"], "a viewer's page is read-only")

# --- the advice file moved in first, the profile on a later start (how a refused file is retried) --
later = Path(tempfile.mkdtemp())
(later / "advisor-feedback.md").write_text("- 2026-12-01 · declined · Blair: Cancel the gym\n")
conn3 = db.connect("sandbox")
profiles.import_files(conn3, later)
(later / "profile.toml").write_text('advisor_feedback = ["Declined: refinancing"]\ngoals = ["One"]\n')
done, _ = profiles.import_files(conn3, later)
check(done == ["profile.toml"] and len(profiles.advice_log(conn3)) == 2,
      "the profile's own decisions still go in when the advice file came first")
conn3.close()

# --- an unreadable file is reported and left in place --------------------------------------------
other = Path(tempfile.mkdtemp())
(other / "loans.toml").write_text("[[loan]\nname = broken")
conn2 = db.connect("sandbox")
done, problems = profiles.import_files(conn2, other)
check(done == [] and problems and (other / "loans.toml").exists(), "a broken file is reported and left for the next try")
conn2.close()

conn.close()
print("\nAll checks passed." if not failures else f"\n{len(failures)} check(s) failed.")
sys.exit(1 if failures else 0)
