"""Smoke test: the hand-kept subscriptions list, its check against bank charges, the review and renewal
reminders, and the Ask tool. Hand-computed dates and amounts.

  FIN_DATA_DIR=$(mktemp -d) .venv/bin/python smoke/subscriptions.py
"""

import os
import sys
import tempfile
from datetime import date, datetime
from pathlib import Path

os.environ["FIN_DATA_DIR"] = tempfile.mkdtemp()
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import chat  # noqa: E402
import classify  # noqa: E402
import db  # noqa: E402
import reminders  # noqa: E402
import subscriptions  # noqa: E402

failures = []


def check(ok, what):
    print(("PASS " if ok else "FAIL ") + what)
    if not ok:
        failures.append(what)


def refused(body):
    try:
        subscriptions.save(conn, body, "t")
    except subscriptions.SubscriptionError as e:
        return str(e)
    return None


conn = db.connect("production")
conn.execute("INSERT INTO items (item_id, institution_name) VALUES ('i', 'Bank')")
conn.execute("INSERT INTO accounts (account_id, item_id, name, type, subtype) VALUES ('chk', 'i', 'Checking', 'depository', 'checking')")
n = 0


def add(day, amount, name, primary="ENTERTAINMENT", detailed="ENTERTAINMENT_TV_AND_MOVIES"):
    global n
    n += 1
    db.upsert_transaction(conn, {"transaction_id": f"t{n}", "account_id": "chk", "date": day, "name": name,
                                 "amount": amount, "iso_currency_code": "USD", "pending": False,
                                 "personal_finance_category": {"primary": primary, "detailed": detailed}})


TODAY = date(2026, 12, 5)
for d, a in (("2026-09-05", 15.99), ("2026-10-05", 15.99), ("2026-11-05", 17.99)):
    add(d, a, "STREAMCO")
for d in ("2026-09-20", "2026-10-20", "2026-11-20"):
    add(d, 9.99, "MUSICCO")
for d in ("2026-09-12", "2026-10-12", "2026-11-12"):
    add(d, 30, "OLD GYM", "PERSONAL_CARE", "PERSONAL_CARE_GYMS_AND_FITNESS_CENTERS")
for d in ("2026-06-05", "2026-07-05", "2026-08-05"):
    add(d, 12, "PAPERCO", "ENTERTAINMENT", "ENTERTAINMENT_OTHER_ENTERTAINMENT")
add("2026-11-05", -6000, "PAYROLL", "INCOME", "INCOME_WAGES")
txns = classify.classify(conn)

# ---- input -------------------------------------------------------------------------------------------------
check(refused({"name": ""}), "an entry needs a name")
check(refused({"name": "X Plan", "amount": "lots"}), "…a numeric amount")
check(refused({"name": "X Plan", "cadence": "daily"}), "…a known cadence")
check(refused({"name": "X Plan", "started_on": "2026-05-01", "ends_on": "2026-04-01"}), "…an end date after the start")
check(refused({"name": "X Plan", "url": "http://example.com"}), "…an https link")
check(refused({"name": "X Plan", "renews_on": "soon"}), "…a real date")

a = subscriptions.save(conn, {"name": "StreamCo", "amount": 15.99, "cadence": "monthly", "purchased_from": "Apple",
                              "email_used": "alex@example.com", "started_on": "2026-01-10"}, "t")
b = subscriptions.save(conn, {"name": "Lawn care", "amount": 60, "cadence": "monthly", "renews_on": "2026-12-08",
                              "started_on": "2026-06-01", "purchased_from": "Direct from the vendor"}, "t")
c = subscriptions.save(conn, {"name": "Old Gym", "amount": 30, "cadence": "monthly", "status": "cancelled",
                              "ends_on": "2026-08-31", "started_on": "2025-01-01"}, "t")
d = subscriptions.save(conn, {"name": "PaperCo", "amount": 12, "cadence": "monthly", "started_on": "2026-01-01"}, "t")
e = {x["name"]: x for x in subscriptions.listing(conn, txns, TODAY)["entries"]}
v = subscriptions.listing(conn, txns, TODAY)

# ---- checked against the bank ------------------------------------------------------------------------------
check(e["StreamCo"]["state"] == "seen" and e["StreamCo"]["last_charge"] == "2026-11-05" and e["StreamCo"]["last_amount"] == 17.99,
      "a charge by that name is seen, with its last date and amount")
check(e["StreamCo"]["price_change"] == 2.0, "17.99 against the saved 15.99 reads as up 2.00")
check(e["Lawn care"]["state"] == "unknown", "an entry with no matching charge reads as not in the bank data")
check(e["Old Gym"]["state"] == "still_charging" and e["Old Gym"]["last_charge"] == "2026-11-12",
      "a cancelled entry that kept charging after its end date is flagged")
check(e["PaperCo"]["state"] == "not_seen", "an active entry whose charges stopped in August reads as not seen lately")
names = {m["name"].upper() for m in v["missing"]}
check("MUSICCO" in names and "STREAMCO" not in names and "PAPERCO" not in names,
      "a recurring charge with no entry is offered; ones already listed are not")
check(v["totals"] == {"active": 3, "per_month": round((15.99 * 12 + 60 * 12 + 12 * 12) / 12, 2), "per_year": round(15.99 * 12 + 60 * 12 + 144, 2)},
      "totals count active entries only: 15.99 + 60 + 12 a month")

# ---- cancel, pause, review: history stays ------------------------------------------------------------------
subscriptions.set_status(conn, d, "cancelled", TODAY)
row = conn.execute("SELECT status, ends_on FROM subscriptions WHERE id = ?", (d,)).fetchone()
check(row[0] == "cancelled" and row[1] == "2026-12-05", "cancelling records today as the end date")
check(conn.execute("SELECT COUNT(*) FROM subscriptions").fetchone()[0] == 4, "…and the entry stays as history")
subscriptions.set_status(conn, d, "paused", TODAY)
check(subscriptions.listing(conn, txns, TODAY)["totals"]["active"] == 2, "a paused entry leaves the totals")
subscriptions.set_status(conn, d, "active", TODAY)

# ---- reviews -----------------------------------------------------------------------------------------------
due = [r["name"] for r in subscriptions.due_for_review(conn, TODAY)]
check(due[0] == "PaperCo" and "StreamCo" in due and "Old Gym" not in due,
      "review is due for active entries past their interval, oldest first (PaperCo 2026-01-01 + 6 months)")
check("Lawn care" in due, "…including one started 2026-06-01, whose six months ended 2026-12-01")
subscriptions.mark_reviewed(conn, d, TODAY)
check("PaperCo" not in [r["name"] for r in subscriptions.due_for_review(conn, TODAY)], "'Still using it' starts the clock over")

# ---- reminders ---------------------------------------------------------------------------------------------
now = datetime(2026, 12, 5, 9, 30)
got = reminders.due(conn, now, txns, lambda t: t["name"])
rev = [r for r in got if r.key.startswith("rem:subscription_review")]
check(len(rev) == 1 and "StreamCo" in rev[0].message and "$" not in rev[0].message and "17" not in rev[0].message,
      "the monthly review reminder names the subscriptions and never an amount")
ren = [r for r in got if r.key.startswith("rem:subrenew")]
check(len(ren) == 1 and "Lawn care" in ren[0].title and "$" not in ren[0].message and "60" not in ren[0].message,
      "a renewal reminder comes three days before the renewal date, with no amount")
none = reminders.due(conn, datetime(2026, 12, 6, 9, 30), txns, lambda t: t["name"])
check(not [r for r in none if r.key.startswith("rem:subrenew")], "…and not on other days")
reminders.save_config(conn, {"kinds": {"subscription_review": {"enabled": False, "time": "09:00", "day": 5}}})
check(not [r for r in reminders.due(conn, now, txns, lambda t: t["name"]) if r.key.startswith("rem:subscription_review")],
      "the review reminder can be switched off")

# ---- Ask tool ----------------------------------------------------------------------------------------------
check("get_subscriptions" in chat.TOOL_FUNCS and "get_subscriptions" in chat.TOOL_LABELS, "the Ask tab has a subscriptions tool")
dat = chat.Data()
try:
    out = chat.get_subscriptions(dat, {})
finally:
    dat.close()
check({s["name"] for s in out["subscriptions"]} >= {"StreamCo", "Lawn care"} and "email_used" not in out["subscriptions"][0],
      "…that lists the entries and leaves the email out")

# ---- the cash forecast uses the list ------------------------------------------------------------------------
import forecast  # noqa: E402

conn.execute("UPDATE accounts SET balance_current = 5000, balance_available = 5000 WHERE account_id = 'chk'")
subscriptions.save(conn, {"name": "MusicCo", "amount": 9.99, "cadence": "monthly", "renews_on": "2026-12-22"}, "t")
subscriptions.save(conn, {"name": "Ended Co", "amount": 9.99, "cadence": "weekly", "ends_on": "2026-12-01"}, "t")
fc = forecast.build(conn, TODAY)
mine = [x for x in fc["events"] if x["kind"] == "subscription"]
by_name = {}
for x in fc["events"]:
    by_name.setdefault(x["name"].upper(), []).append(x)
check(any(x["name"] == "MusicCo" and x["date"] == "2026-12-22" and x["amount"] == -9.99 for x in mine),
      "an entry's renewal date sets the forecast charge, at the last amount charged")
check(any(x["name"] == "StreamCo" and x["date"] == "2027-01-05" and x["amount"] == -17.99 for x in mine),
      "…and without one, a cycle after the last charge, at the new price")
check(not any(x["name"] in ("Lawn care", "PaperCo", "Ended Co") for x in mine), "entries with no bank charges, stopped or already ended are not forecast")
check(any(x["name"].upper() == "OLD GYM" for x in fc["events"]), "a cancelled entry the bank still charges stays in the forecast")
conn.execute("UPDATE subscriptions SET ends_on = '2026-11-30' WHERE name = 'Old Gym'")
fc2 = forecast.build(conn, TODAY)
check(not any(x["name"].upper() == "OLD GYM" for x in fc2["events"]), "…and once it has really ended it is dropped from the guessed bills")
check(sum(1 for x in fc["events"] if x["name"].upper() in ("STREAMCO", "MUSICCO")) == 2, "nothing counts twice: one event each, not the guessed bill as well")

if failures:
    print(f"\n{len(failures)} failed")
    sys.exit(1)
print("\nall passed")
