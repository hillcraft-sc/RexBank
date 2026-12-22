"""Smoke test: CSV (with column mapping), OFX and demo-data sources.

  FIN_DATA_DIR=$(mktemp -d) .venv/bin/python smoke/sources.py

Throwaway database only.
"""

import datetime
import os
import sys
import tempfile
from pathlib import Path

tmp = tempfile.mkdtemp()
os.environ["FIN_DATA_DIR"] = tmp
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import classify  # noqa: E402
import db  # noqa: E402
from sources import base, csv_import, demo, ofx  # noqa: E402

failures = []


def check(ok, what):
    print(("PASS " if ok else "FAIL ") + what)
    if not ok:
        failures.append(what)


def raises(fn, *a, **k):
    try:
        fn(*a, **k)
    except base.SourceError as e:
        return str(e)
    return None


conn = db.connect("production")

# ---- amounts and dates -------------------------------------------------------------------
pa = csv_import.parse_amount
check(pa("$1,234.56") == 1234.56 and pa("(45.10)") == -45.10 and pa("-3.00") == -3.0 and pa("12.50-") == -12.5,
      "amounts: currency symbol, thousands comma, parentheses, trailing minus")
check(pa("1.234,56") == 1234.56 and pa("12,5") == 12.5, "amounts: European decimal comma")
check(csv_import.detect_date_format(["03/04/2026", "13/04/2026"]) == "%d/%m/%Y", "a day above 12 settles d/m/Y")
check(csv_import.detect_date_format(["03/04/2026", "12/05/2026"]) == "%m/%d/%Y", "ambiguous dates default to US order")

# ---- a typical checking export: negative = spending, title lines, BOM ------------------------
CHK = "﻿Account Activity for ****1234\n\nPosting Date,Description,Amount,Balance\n" \
      "2026-03-01,ACME PAYROLL,2000.00,3000\n2026-03-02,GREENFIELD MARKET,-80.25,2919.75\n" \
      "2026-03-02,GREENFIELD MARKET,-80.25,2839.50\n2026-03-05,\"Rent, March\",-1500.00,1339.50\n"
headers, rows = csv_import.read(CHK)
check(headers == ["Posting Date", "Description", "Amount", "Balance"] and len(rows) == 4,
      f"title lines above the header are skipped ({headers})")
m = csv_import.guess_mapping(headers, rows)
check(m and m.date == "Posting Date" and m.description == "Description" and m.amount == "Amount"
      and m.spend_sign == "negative" and m.date_format == "%Y-%m-%d", f"mapping guessed: {m}")
st = csv_import.parse(CHK, m, "Test Bank", "Everyday checking")
amounts = [t["amount"] for t in st.txns]
check(amounts == [-2000.0, 80.25, 80.25, 1500.0], f"Plaid sign: spending positive ({amounts})")
out = base.store(conn, st, "csv")
check(out["rows"] == 4 and out["added"] == 4, "first import adds every row")
out2 = base.store(conn, csv_import.parse(CHK, m, "Test Bank", "Everyday checking"), "csv")
check(out2["added"] == 0 and out2["updated"] == 4, "importing the same file again duplicates nothing")
n = conn.execute("SELECT COUNT(*) FROM transactions WHERE name = 'GREENFIELD MARKET'").fetchone()[0]
check(n == 2, "two identical purchases on one day stay two rows")
row = conn.execute("SELECT category_primary, category_detailed FROM transactions WHERE name='ACME PAYROLL'").fetchone()
check(tuple(row) == ("INCOME", "INCOME_WAGES"), "paycheck is categorized as wages")
row = conn.execute("SELECT category_detailed FROM transactions WHERE name='GREENFIELD MARKET' LIMIT 1").fetchone()
check(row[0] == "FOOD_AND_DRINK_GROCERIES", "grocery store is categorized by name")

# ---- card export: positive = spending, d/m/Y dates, debit/credit columns -----------------------
CARD = "Transaction Date;Description;Amount\n13/03/2026;COFFEE BAR;4.50\n14/03/2026;PAYMENT THANK YOU;-200.00\n"
h, r = csv_import.read(CARD)
mc = csv_import.guess_mapping(h, r)
check(mc and mc.date_format == "%d/%m/%Y" and mc.description == "Description",
      "semicolon delimiter and d/m/Y detected")
mc.spend_sign = "positive"
st = csv_import.parse(CARD, mc, "Card Co", "Rewards card", "credit", "credit card")
check([t["amount"] for t in st.txns] == [4.5, -200.0] and st.txns[0]["date"] == "2026-03-13",
      "card file: positive spending kept as is, date read day-first")
base.store(conn, st, "csv")
row = conn.execute("SELECT category_detailed FROM transactions WHERE name='PAYMENT THANK YOU'").fetchone()
check(row[0] == "LOAN_PAYMENTS_CREDIT_CARD_PAYMENT", "card payment credit is recognized")

DC = "Date,Payee,Debit,Credit\n2026-04-01,SHOP,25.00,\n2026-04-02,REFUND,,10.00\n"
h, r = csv_import.read(DC)
md = csv_import.guess_mapping(h, r)
st = csv_import.parse(DC, md, "Bank D", "Checking D")
check(md.debit == "Debit" and md.credit == "Credit" and [t["amount"] for t in st.txns] == [25.0, -10.0],
      "separate debit and credit columns")

# ---- errors are readable and safe ------------------------------------------------------------
check(raises(csv_import.read, "only one line") is not None, "an empty file is refused")
bad = csv_import.Mapping(date="Nope", description="Description", amount="Amount")
msg = raises(csv_import.parse, CHK, bad, "X", "Y")
check(msg and "Nope" in msg, f"a wrong column name is explained ({msg})")
msg = raises(csv_import.parse, "Date,Description,Amount\nnot-a-date,x,1\n", csv_import.Mapping("Date", "Description", "Amount"), "X", "Y")
check(msg and "date" in msg.lower(), f"a bad date names the row ({msg})")
check(raises(base.store, conn, base.Statement("X", base.Account("a", "a"), []), "csv") is not None, "no transactions is refused")

# ---- saved profiles --------------------------------------------------------------------------
csv_import.save_profile(conn, "Test Bank checking", headers, m)
found = csv_import.find_profile(conn, headers)
check(found and found[0] == "Test Bank checking" and found[1].amount == "Amount", "a saved profile is found by its headers")
check(csv_import.find_profile(conn, ["a", "b"]) is None, "no profile for other headers")
pv = csv_import.preview(CHK, conn)
check(pv["profile"] == "Test Bank checking" and pv["rows"] == 4 and len(pv["sample"]) == 4, "preview uses the profile")

# ---- OFX ----------------------------------------------------------------------------------------
SGML = """OFXHEADER:100
DATA:OFXSGML
VERSION:102

<OFX><SIGNONMSGSRSV1><SONRS><FI><ORG>Example Credit Union<FID>1234</FI></SONRS></SIGNONMSGSRSV1>
<BANKMSGSRSV1><STMTTRNRS><STMTRS><CURDEF>USD
<BANKACCTFROM><BANKID>011000015<ACCTID>00998877<ACCTTYPE>SAVINGS</BANKACCTFROM>
<BANKTRANLIST><DTSTART>20260301<DTEND>20260331
<STMTTRN><TRNTYPE>CREDIT<DTPOSTED>20260315120000<TRNAMT>12.34<FITID>A1<NAME>Interest paid
<STMTTRN><TRNTYPE>DEBIT<DTPOSTED>20260316<TRNAMT>-50.00<FITID>A2<NAME>Cash &amp; Carry<MEMO>x
</BANKTRANLIST><LEDGERBAL><BALAMT>1,234.56<DTASOF>20260331</LEDGERBAL>
</STMTRS></STMTTRNRS></BANKMSGSRSV1></OFX>
"""
(stm,) = ofx.parse(SGML)
check(stm.institution == "Example Credit Union" and stm.account.subtype == "savings" and stm.account.mask == "8877",
      "OFX SGML: institution, account type and mask")
check([t["amount"] for t in stm.txns] == [-12.34, 50.0] and stm.txns[0]["date"] == "2026-03-15",
      "OFX: deposits become negative (Plaid sign), dates read")
check(stm.txns[1]["name"] == "Cash & Carry" and stm.account.balance == 1234.56, "OFX: entities unescaped, balance read")
o1 = base.store(conn, stm, "ofx")
# An overlapping later download with the same FITIDs plus one new row.
more = SGML.replace("</BANKTRANLIST>", "<STMTTRN><TRNTYPE>DEBIT<DTPOSTED>20260320<TRNAMT>-9.99<FITID>A3<NAME>New one\n</BANKTRANLIST>")
o2 = base.store(conn, ofx.parse(more)[0], "ofx")
check(o1["added"] == 2 and o2["added"] == 1 and o2["updated"] == 2, f"OFX FITIDs make overlapping downloads safe ({o2})")

XML = """<?xml version="1.0"?><OFX><SIGNONMSGSRSV1><SONRS><FI><ORG>Card Bank</ORG></FI></SONRS></SIGNONMSGSRSV1>
<CREDITCARDMSGSRSV1><CCSTMTTRNRS><CCSTMTRS><CURDEF>USD</CURDEF><CCACCTFROM><ACCTID>4111000011112222</ACCTID></CCACCTFROM>
<BANKTRANLIST><STMTTRN><TRNTYPE>DEBIT</TRNTYPE><DTPOSTED>20260401</DTPOSTED><TRNAMT>-20.00</TRNAMT><FITID>C1</FITID><NAME>Lunch</NAME></STMTTRN>
<STMTTRN><TRNTYPE>PAYMENT</TRNTYPE><DTPOSTED>20260402</DTPOSTED><TRNAMT>100.00</TRNAMT><FITID>C2</FITID><NAME>Thank you</NAME></STMTTRN></BANKTRANLIST>
<LEDGERBAL><BALAMT>-300.00</BALAMT></LEDGERBAL></CCSTMTRS></CCSTMTTRNRS></CREDITCARDMSGSRSV1></OFX>"""
(card,) = ofx.parse(XML)
check(card.account.type == "credit" and card.account.balance == 300.0 and [t["amount"] for t in card.txns] == [20.0, -100.0],
      "OFX XML credit card: purchases positive, owed balance positive")
check(raises(ofx.parse, "hello") is not None, "a non-OFX file is refused")

# ---- balances survive a transaction-only re-import ---------------------------------------------------
bal = conn.execute("SELECT balance_current FROM accounts WHERE name LIKE '%savings%'").fetchone()[0]
check(bal == 1234.56, "re-import without a balance keeps the known balance")

# ---- demo household ----------------------------------------------------------------------------------
TODAY = datetime.date(2026, 12, 10)
s1 = demo.seed(conn, TODAY)
check(s1["accounts"] == 3 and s1["last_date"] <= TODAY.isoformat(), f"demo seeded ({s1})")
s2 = demo.seed(conn, TODAY)
check(s2["rows"] == s1["rows"], "re-seeding replaces instead of piling up")
n_demo = conn.execute("SELECT COUNT(*) FROM transactions WHERE account_id LIKE 'manual-demo-%'").fetchone()[0]
check(n_demo == s1["rows"], "no duplicate demo rows")
rows = [t for t in classify.classify(conn) if t["account_id"].startswith("manual-demo-")]
by_flow = {}
for t in rows:
    by_flow.setdefault(t["flow"], []).append(t)
paychecks = [t for t in by_flow.get("income", []) if t["name"] == "ACME CORP PAYROLL"]
check(len(paychecks) >= 22 and all(t["amount"] == -demo.PAY for t in paychecks), f"paychecks are income ({len(paychecks)})")
check(all(t["flow"] == "internal" for t in rows if t["name"] in ("CREDIT CARD PAYMENT", "PAYMENT THANK YOU")),
      "card payments are internal, not spending")
check(all(t["flow"] == "internal" for t in rows if t["name"].startswith("Transfer ")), "savings transfers are internal")
rent = [t for t in rows if "RENT" in t["name"]]
check(rent and all(t["flow"] == "spend" and t["amount"] == demo.RENT for t in rent), "rent is spending")
check(set(classify.household(conn)) >= {"Alex", "Blair"}, "demo card members appear in the household")
check(demo.clear(conn) == 3 and not conn.execute("SELECT 1 FROM transactions WHERE account_id LIKE 'manual-demo-%'").fetchone(),
      "clear removes the demo household")
check(conn.execute("SELECT COUNT(*) FROM transactions WHERE name = 'ACME PAYROLL'").fetchone()[0] == 1, "clear leaves real imports alone")

# ---- no Plaid keys needed when nothing is linked through Plaid -----------------------------------------
import fin  # noqa: E402
import monitor  # noqa: E402
for k in ("PLAID_CLIENT_ID", "PLAID_SECRET_PRODUCTION", "PLAID_SECRET_SANDBOX"):
    os.environ.pop(k, None)
check(fin.sync_all("production") == [], "sync with only imported accounts needs no Plaid keys")
check(monitor.sync_status(conn)["stale"] is False, "imported-only installs are never reported as a late sync")
conn.execute("INSERT INTO items (item_id, institution_name) VALUES ('plaid-1', 'Linked Bank')")
check(monitor.sync_status(conn)["stale"] is True, "a Plaid item that never synced is reported late")

if failures:
    print(f"\n{len(failures)} check(s) failed.")
    sys.exit(1)
print("\nAll checks passed.")
