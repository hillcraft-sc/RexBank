"""Smoke test: the file-import and demo-data endpoints (signed in, CSRF, limits, results).

  .venv/bin/python smoke/import_api.py

In-process app, fake settings, throwaway database.
"""

import base64
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
tmp = tempfile.mkdtemp()
os.environ.update(FIN_DATA_DIR=tmp, PUBLIC_URL="https://app.example", SESSION_SECRET="test-secret",
                  OIDC_ISSUER="https://auth.example/", OIDC_CLIENT_ID="x", OIDC_CLIENT_SECRET="x",
                  ENABLE_SCHEDULER="0", FIN_SECRETS="env", PLAID_ENV="production",
                  TOKEN_ENCRYPTION_KEY=__import__("cryptography.fernet", fromlist=["Fernet"]).Fernet.generate_key().decode())
os.environ.pop("ANTHROPIC_API_KEY", None)
sys.path.insert(0, str(ROOT))
import itsdangerous  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

import db  # noqa: E402
import server  # noqa: E402
import websessions  # noqa: E402

failures = []


def check(ok, what):
    print(("PASS " if ok else "FAIL ") + what)
    if not ok:
        failures.append(what)


ENV = "production"
sid = websessions.create(ENV, {"sub": "a", "email": "a@example.com", "name": "Alex"}, "Mozilla/5.0 Chrome/141.0")
__import__("households").add_member(db.server(ENV), "a", 1, "owner")  # a member of the only household
cookie = itsdangerous.TimestampSigner("test-secret").sign(base64.b64encode(json.dumps({"sid": sid}).encode())).decode()
csrf = websessions.get(ENV, sid)["csrf"]
c = TestClient(server.app)
c.cookies.set("rexbank_session", cookie)
H = {"X-CSRF": csrf}
CSV = "Date,Description,Amount\n2026-03-01,ACME PAYROLL,2000.00\n2026-03-02,GREENFIELD MARKET,-80.25\n"

anon = TestClient(server.app)
check(anon.post("/api/import/preview", json={"content": CSV}).status_code == 401, "preview needs a sign-in")
check(c.post("/api/import/preview", json={"content": CSV}).status_code == 403, "preview needs the CSRF token")
check(c.post("/api/demo", json={}, headers={**H, "Origin": "https://evil.example"}).status_code == 403, "wrong origin is refused")

r = c.post("/api/import/preview", json={"content": CSV}, headers=H)
j = r.json()
check(r.status_code == 200 and j["kind"] == "csv" and j["rows"] == 2 and j["mapping"]["amount"] == "Amount"
      and j["mapping"]["spend_sign"] == "negative", f"csv preview proposes a mapping ({j.get('mapping')})")
check(db.connect(ENV).execute("SELECT COUNT(*) FROM transactions").fetchone()[0] == 0, "preview saves nothing")

body = {"content": CSV, "institution": "Test Bank", "account": "Checking", "type": "depository", "subtype": "checking",
        "mapping": j["mapping"], "save_profile": "Test layout"}
r = c.post("/api/import/commit", json=body, headers=H)
check(r.status_code == 200 and r.json()["results"][0]["added"] == 2, f"commit saves ({r.text[:120]})")
check(c.post("/api/import/commit", json=body, headers=H).json()["results"][0]["added"] == 0, "committing twice adds nothing")
r = c.post("/api/import/preview", json={"content": CSV}, headers=H)
check(r.json()["profile"] == "Test layout", "the saved layout is used next time")
check(c.post("/api/import/commit", json={**body, "balance": "abc"}, headers=H).status_code == 400, "a non-numeric balance is refused")
r = c.post("/api/import/commit", json={**body, "balance": "1500.50"}, headers=H)
check(r.status_code == 200 and db.connect(ENV).execute(
    "SELECT balance_current FROM accounts WHERE account_id LIKE 'manual-csv-%'").fetchone()[0] == 1500.5, "a typed balance is saved")
check(c.post("/api/import/commit", json={**body, "institution": ""}, headers=H).status_code == 400, "a missing bank name is refused")
check(c.post("/api/import/commit", json={**body, "mapping": {**j["mapping"], "date": "Nope"}}, headers=H).status_code == 400,
      "a wrong column is refused")
check(c.post("/api/import/commit", json={**body, "type": "<script>"}, headers=H).status_code == 200,
      "an unknown account type falls back to checking")
check(c.post("/api/import/preview", json={"content": "x" * 5_000_001}, headers=H).status_code == 400, "an oversized file is refused")
check(c.post("/api/import/preview", json={"content": ""}, headers=H).status_code == 400, "an empty file is refused")
check(c.post("/api/import/preview", json={"content": "just one line"}, headers=H).status_code == 400, "a one-line file is refused")

OFX = "OFXHEADER:100\n<OFX><SIGNONMSGSRSV1><SONRS><FI><ORG>Test CU</ORG></FI></SONRS></SIGNONMSGSRSV1><BANKMSGSRSV1><STMTTRNRS><STMTRS>" \
      "<BANKACCTFROM><ACCTID>5555<ACCTTYPE>CHECKING</BANKACCTFROM><BANKTRANLIST><STMTTRN><DTPOSTED>20260301<TRNAMT>-5.00<FITID>F1<NAME>Coffee" \
      "</BANKTRANLIST></STMTRS></STMTTRNRS></BANKMSGSRSV1></OFX>"
r = c.post("/api/import/preview", json={"content": OFX}, headers=H)
check(r.status_code == 200 and r.json()["kind"] == "ofx" and r.json()["accounts"][0]["rows"] == 1, "ofx preview lists accounts")
r = c.post("/api/import/commit", json={"content": OFX}, headers=H)
check(r.status_code == 200 and r.json()["results"][0]["account"].startswith("Test CU"), "ofx commit saves")

MINT = '"Date","Description","Original Description","Amount","Transaction Type","Category","Account Name"\n' \
       '"11/03/2026","Whole Foods","WHOLEFDS MKT","82.40","debit","Groceries","Everyday Checking"\n' \
       '"11/06/2026","Shell","SHELL OIL","41.10","debit","Gas & Fuel","Sapphire Card"\n'
r = c.post("/api/import/preview", json={"content": MINT}, headers=H)
check(r.status_code == 200 and r.json()["kind"] == "migrate" and r.json()["from_app"] == "Mint" and len(r.json()["accounts"]) == 2,
      "a Mint export is recognised and lists its accounts")
r = c.post("/api/import/commit", json={"content": MINT}, headers=H)
check(r.status_code == 200 and sorted(x["account"] for x in r.json()["results"]) == ["Everyday Checking", "Sapphire Card"], "…and saves them all")
check(c.post("/api/import/commit", json={"content": MINT}, headers=H).json()["results"][0]["added"] == 0, "…without doubling on a second import")

items = c.get("/api/items").json()["items"]
mint_item = next(i for i in items if i["item_id"] == "manual-mint-mint")
acct = next(a for a in mint_item["file_accounts"] if a["name"] == "Sapphire Card")
check(acct["balance"] is None and acct["type"] == "credit", "imported accounts are listed for balance entry, with no balance yet")
check(c.post("/api/accounts/balance", json={"account_id": acct["account_id"], "balance": "$1,234.50"}).status_code == 403, "a balance needs the CSRF token")
check(c.post("/api/accounts/balance", json={"account_id": acct["account_id"], "balance": "abc"}, headers=H).status_code == 400, "a non-numeric balance is refused")
check(c.post("/api/accounts/balance", json={"account_id": "nope", "balance": "5"}, headers=H).status_code == 400, "an unknown account is refused")
r = c.post("/api/accounts/balance", json={"account_id": acct["account_id"], "balance": "$1,234.50"}, headers=H)
check(r.status_code == 200 and db.connect(ENV).execute("SELECT balance_current FROM accounts WHERE account_id = ?", (acct["account_id"],)).fetchone()[0] == 1234.5,
      "a typed balance is saved")
check(c.post("/api/import/commit", json={"content": MINT}, headers=H).status_code == 200 and db.connect(ENV).execute(
    "SELECT balance_current FROM accounts WHERE account_id = ?", (acct["account_id"],)).fetchone()[0] == 1234.5, "importing again keeps a typed balance")

r = c.post("/api/demo", json={"action": "seed"}, headers=H)
check(r.status_code == 409, "demo data is refused once real accounts exist (audit F7)")
from sources import demo as _demo  # noqa: E402
conn = db.connect(ENV)
_demo.seed(conn)  # directly: the removal below must still leave real imports alone
check(conn.execute("SELECT COUNT(*) FROM transactions WHERE account_id LIKE 'manual-demo-%'").fetchone()[0] > 100, "demo rows exist")
r = c.post("/api/demo", json={"action": "clear"}, headers=H)
check(r.status_code == 200 and r.json()["removed"] == 3, "demo data can be removed")
check(conn.execute("SELECT COUNT(*) FROM transactions WHERE account_id LIKE 'manual-csv-%'").fetchone()[0] == 2, "real imports survive removal")

# ---- SimpleFIN endpoints (the HTTP layer is faked) ------------------------------------------------------------
from sources import simplefin as sf  # noqa: E402
queue = []
sf._request = lambda url, method="GET", auth=None: queue.pop(0)
tok = base64.b64encode(b"https://bridge.simplefin.org/simplefin/claim/t1").decode()
check(c.post("/api/simplefin/connect", json={"token": tok}).status_code == 403, "connecting needs the CSRF token")
r = c.post("/api/simplefin/connect", json={"token": "http://evil.example"}, headers=H)
check(r.status_code == 400 and "token" in r.json()["error"].lower(), f"a bad token is refused clearly ({r.text[:80]})")
queue += [(200, b"https://u:pw-secret@bridge.simplefin.org/simplefin"),
          (200, json.dumps({"connections": [{"conn_id": "c", "name": "Test CU", "org_id": "o", "sfin_url": "x"}], "accounts": [
              {"id": "a1", "conn_id": "c", "name": "Checking", "currency": "USD", "balance": "10.00", "balance-date": 1760000000,
               "transactions": [{"id": "1", "posted": 1760000000, "amount": "-3.50", "description": "COFFEE"}]}]}).encode())]
r = c.post("/api/simplefin/connect", json={"token": tok, "label": "Home"}, headers=H)
check(r.status_code == 200 and r.json()["linked"] and r.json()["accounts"] == 1 and r.json()["added"] == 1, f"connect pulls the first batch ({r.text[:100]})")
items = c.get("/api/items").json()
check(items["simplefin"] and items["simplefin"][0]["label"] == "Home" and "pw-secret" not in json.dumps(items), "the Banks page data lists the link without secrets")
queue += [(200, b"https://u:pw-secret@bridge.simplefin.org/simplefin"), (403, b"")]
r = c.post("/api/simplefin/connect", json={"token": tok, "label": "Second"}, headers=H)
check(r.status_code == 200 and r.json().get("warning"), "if the first pull fails the link is kept and the page says why")
events = [e[0] for e in db.server(ENV).execute("SELECT kind FROM security_events")]
check(events.count("bank_linked") >= 2, "connecting is recorded in the security log")
lid = items["simplefin"][0]["link_id"]
check(c.post("/api/simplefin/remove", json={"link_id": "nope"}, headers=H).status_code == 404, "removing an unknown link is a 404")
r = c.post("/api/simplefin/remove", json={"link_id": lid}, headers=H)
check(r.status_code == 200 and len(c.get("/api/items").json()["simplefin"]) == 1, "a link can be disconnected")
check("bank_removed" in [e[0] for e in db.server(ENV).execute("SELECT kind FROM security_events")], "disconnecting is recorded too")

page = c.get("/banks")
check(page.status_code == 200 and "imp-file" in page.text and "Import a file from any bank" in page.text, "the Banks page has the import form")

if failures:
    print(f"\n{len(failures)} check(s) failed.")
    sys.exit(1)
print("\nAll checks passed.")
