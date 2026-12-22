"""Smoke test: the custom report (measure, grouping, dates, filters).

  FIN_DATA_DIR=$(mktemp -d) .venv/bin/python smoke/report.py
"""

import os
import sys
import tempfile
from datetime import date
from pathlib import Path

os.environ["FIN_DATA_DIR"] = tempfile.mkdtemp()
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import db  # noqa: E402
import report  # noqa: E402

failures = []


def check(ok, what):
    print(("PASS " if ok else "FAIL ") + what)
    if not ok:
        failures.append(what)


conn = db.connect("production")
conn.execute("INSERT INTO items (item_id, institution_name) VALUES ('i', 'Bank')")
conn.execute("INSERT INTO accounts (account_id, item_id, name, type, subtype) VALUES ('chk', 'i', 'Checking', 'depository', 'checking')")
conn.execute("INSERT INTO accounts (account_id, item_id, name, type, subtype) VALUES ('card', 'i', 'Visa', 'credit', 'credit card')")
n = 0


def add(day, amount, name, primary, detailed, account="chk"):
    global n
    n += 1
    db.upsert_transaction(conn, {"transaction_id": f"t{n}", "account_id": account, "date": day, "name": name, "amount": amount,
                                 "iso_currency_code": "USD", "pending": False,
                                 "personal_finance_category": {"primary": primary, "detailed": detailed}})


G = ("FOOD_AND_DRINK", "FOOD_AND_DRINK_GROCERIES")
D = ("FOOD_AND_DRINK", "FOOD_AND_DRINK_RESTAURANT")
for d, a, nm in (("2026-09-10", 100, "BIG GROCER"), ("2026-10-10", 120, "BIG GROCER"), ("2026-11-10", 80, "BIG GROCER")):
    add(d, a, nm, *G)
add("2026-10-12", 40, "CORNER CAFE", *D, account="card")
add("2026-11-02", -30, "BIG GROCER", *G, account="card")   # a refund on the card
add("2026-10-20", 60, "GAS N GO", "TRANSPORTATION", "TRANSPORTATION_GAS", account="card")
add("2026-01-05", 999, "OLD STUFF", *G)
add("2026-11-01", -3000, "ACME PAYROLL", "INCOME", "INCOME_WAGES")
add("2026-10-01", -3000, "ACME PAYROLL", "INCOME", "INCOME_WAGES")
TODAY = date(2026, 11, 20)

r = report.build(conn, {"start": "2026-09-01", "end": "2026-11-30"}, TODAY)
by = {x["label"]: x for x in r["rows"]}
check(r["measure"] == "spending" and r["group_by"] == "category", "the default is spending by category")
check(by["Food & drink"]["total"] == 310.0 and by["Food & drink"]["count"] == 5, "a refund is netted off and old rows outside the dates are left out (100+120+80+40-30)")
check(r["total"] == 370.0 and r["rows"][0]["label"] == "Food & drink" and round(by["Food & drink"]["share"], 1) == 83.8, "total, order and share")

r = report.build(conn, {"start": "2026-09-01", "end": "2026-11-30", "group_by": "month"}, TODAY)
check([x["label"] for x in r["rows"]] == ["2026-09", "2026-10", "2026-11"] and [x["total"] for x in r["rows"]] == [100.0, 220.0, 50.0], "by month, in time order")
r = report.build(conn, {"start": "2026-08-01", "end": "2026-11-30", "group_by": "month"}, TODAY)
check(r["rows"][0]["label"] == "2026-08" and r["rows"][0]["total"] == 0, "an empty month shows as zero, not as a missing row")
check(r["average"] == round(370 / 4, 2), "…and the average counts it")

r = report.build(conn, {"start": "2026-09-01", "end": "2026-11-30", "group_by": "merchant"}, TODAY)
check(r["rows"][0]["label"] == "BIG GROCER" and r["rows"][0]["total"] == 270.0, "by merchant (the refund nets against its merchant)")
r = report.build(conn, {"start": "2026-09-01", "end": "2026-11-30", "group_by": "account"}, TODAY)
check({x["label"] for x in r["rows"]} == {"Bank · Checking", "Bank · Visa"}, "by account, named as on the Banks page")
r = report.build(conn, {"start": "2026-09-01", "end": "2026-11-30", "categories": "food & drink"}, TODAY)
check(r["total"] == 310.0 and len(r["rows"]) == 1, "narrowed to a category, whatever the capitals")
r = report.build(conn, {"start": "2026-09-01", "end": "2026-11-30", "account": "card"}, TODAY)
check(r["total"] == 70.0, "narrowed to one account (40 + 60 - 30)")
r = report.build(conn, {"start": "2026-09-01", "end": "2026-11-30", "person": "Nobody"}, TODAY)
check(r["total"] == 0 and r["rows"] == [], "narrowed to a person with nothing")
r = report.build(conn, {"measure": "income", "start": "2026-09-01", "end": "2026-11-30"}, TODAY)
check(r["total"] == 6000.0 and r["rows"][0]["count"] == 2, "income counts paychecks as positive")

r = report.build(conn, {}, TODAY)
check(r["start"] == "2026-06-01" and r["end"] == "2026-11-20", "without dates it is the last six months up to today")

for bad, why in (({"measure": "joy"}, "an unknown measure"), ({"group_by": "mood"}, "an unknown grouping"), ({"start": "soon"}, "a bad date"),
                 ({"start": "2026-05-01", "end": "2026-04-01"}, "an end before the start")):
    try:
        report.build(conn, bad, TODAY)
        check(False, why + " is refused")
    except report.ReportError:
        check(True, why + " is refused")

# many groups collapse into one last row
for i in range(130):
    add("2026-11-05", 1, f"SHOP{i:03d}", "GENERAL_MERCHANDISE", "GENERAL_MERCHANDISE_OTHER_GENERAL_MERCHANDISE")
r = report.build(conn, {"start": "2026-11-01", "end": "2026-11-30", "group_by": "merchant"}, TODAY)
check(len(r["rows"]) == report.MAX_ROWS and r["rows"][-1]["label"].endswith("others") and round(sum(x["total"] for x in r["rows"]), 2) == r["total"],
      "past 100 rows the rest are one 'others' row, and the total still adds up")

# ---- named periods, download, saved reports
r = report.build(conn, {"period": "last3", "start": "1999-01-01"}, TODAY)
check(r["start"] == "2026-09-01" and r["end"] == "2026-11-20", "a named period decides the dates (last 3 months starts on 1 Sep)")
check(report.build(conn, {"period": "ytd"}, TODAY)["start"] == "2026-01-01", "this year starts on 1 January")
check(report.build(conn, {"period": "custom", "start": "2026-10-01", "end": "2026-10-31"}, TODAY)["total"] == 220.0, "custom dates are used as typed")
try:
    report.build(conn, {"period": "forever"}, TODAY)
    check(False, "an unknown period is refused")
except report.ReportError:
    check(True, "an unknown period is refused")

add("2026-11-08", 5, "=HYPERLINK(\"http://evil.example\")", "GENERAL_MERCHANDISE", "GENERAL_MERCHANDISE_OTHER_GENERAL_MERCHANDISE")
rep = report.build(conn, {"start": "2026-11-08", "end": "2026-11-08", "group_by": "merchant"}, TODAY)
name, text = report.to_csv(rep)
check(text.splitlines()[0] == "Merchant,Spending,Share (%),Transactions" and text.splitlines()[-1].startswith("Total,"), "the CSV has a header and a total row")
check("'=HYPERLINK" in text and "\n=HYPERLINK" not in text.replace("\r", ""), "a merchant name that looks like a formula is defused")
check(name == "report-spending-by-merchant-2026-11-08-to-2026-11-08.csv", "the file name says what it holds and has only safe characters")

rid = report.save_saved(conn, "Dining by month", {"measure": "spending", "group_by": "month", "period": "last6", "categories": "Food & drink", "junk": "x"}, "a@example.com")
saved = report.list_saved(conn)
check(len(saved) == 1 and saved[0]["params"] == {"measure": "spending", "group_by": "month", "period": "last6", "categories": "Food & drink"},
      "a saved report keeps only its known choices")
check(report.build(conn, saved[0]["params"], date(2027, 3, 15))["start"] == "2026-10-01", "…and runs on fresh dates later (last 6 months from March)")
report.save_saved(conn, "dining BY month", {"group_by": "merchant"}, "b@example.com")
check(len(report.list_saved(conn)) == 1 and report.list_saved(conn)[0]["params"] == {"group_by": "merchant"}, "saving under the same name replaces it, whatever the capitals")
for args, why in ((("", {"group_by": "category"}), "a name is needed"), (("Bad", {"measure": "joy"}), "choices the report would refuse can't be saved")):
    try:
        report.save_saved(conn, *args, "a@example.com")
        check(False, why)
    except report.ReportError:
        check(True, why)
check(report.delete_saved(conn, rid) is True and not report.list_saved(conn) and report.delete_saved(conn, rid) is False, "a saved report can be deleted (once)")
for i in range(report.MAX_SAVED):
    report.save_saved(conn, f"Report {i}", {"group_by": "category"}, "a@example.com")
try:
    report.save_saved(conn, "One too many", {"group_by": "category"}, "a@example.com")
    check(False, "the list is capped")
except report.ReportError:
    check(True, "the list is capped")

if failures:
    print(f"\n{len(failures)} failed")
    sys.exit(1)
print("\nall passed")
