"""Smoke test: the custom report endpoints (JSON, CSV download, saved reports).

  .venv/bin/python smoke/report_api.py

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
conn = db.connect(ENV)
conn.execute("INSERT INTO items (item_id, institution_name) VALUES ('i', 'Bank')")
conn.execute("INSERT INTO accounts (account_id, item_id, name, type, subtype) VALUES ('chk', 'i', 'Checking', 'depository', 'checking')")
db.upsert_transaction(conn, {"transaction_id": "t1", "account_id": "chk", "date": __import__("datetime").date.today().isoformat(), "name": "=CMD|calc",
                             "amount": 25.0, "iso_currency_code": "USD", "pending": False,
                             "personal_finance_category": {"primary": "FOOD_AND_DRINK", "detailed": "FOOD_AND_DRINK_RESTAURANT"}})
conn.commit()

anon = TestClient(server.app)
check(anon.get("/api/report").status_code == 401 and anon.get("/api/report.csv").status_code == 401 and anon.get("/api/reports").status_code == 401,
      "the report, its download and the saved list need a sign-in")
r = c.get("/api/report?group_by=merchant&period=last3")
check(r.status_code == 200 and r.json()["total"] == 25.0 and r.json()["rows"][0]["count"] == 1, "the report answers")
check(c.get("/api/report?group_by=mood").status_code == 400 and "error" in c.get("/api/report?group_by=mood").json(), "bad input is a plain 400")

r = c.get("/api/report.csv?group_by=merchant&period=last3")
check(r.status_code == 200 and r.headers["content-type"].startswith("text/csv") and "attachment" in r.headers["content-disposition"]
      and r.headers["cache-control"] == "no-store", "the download is a CSV attachment that isn't cached")
check("'=CMD|calc" in r.text and "Total,25.00" in r.text, "…with formula-looking names defused and a total row")
check(c.get("/api/report.csv?start=nope").status_code == 400, "…and bad input is refused there too")

body = {"name": "Eating out", "params": {"group_by": "month", "period": "last6", "categories": "Dining out"}}
check(c.post("/api/reports/save", json=body).status_code == 403, "saving needs the CSRF token")
r = c.post("/api/reports/save", json=body, headers=H)
check(r.status_code == 200 and r.json()["saved"], "a report is saved")
lst = c.get("/api/reports").json()
check(len(lst["reports"]) == 1 and lst["reports"][0]["name"] == "Eating out" and "last6" in lst["periods"], "…and listed with the period names")
check(c.post("/api/reports/save", json={"name": "x", "params": {"group_by": "mood"}}, headers=H).status_code == 400, "a report the page would refuse can't be saved")
check(c.post("/api/reports/save", json={"name": "A name", "params": "nope"}, headers=H).status_code == 400, "…nor a malformed one")
rid = lst["reports"][0]["id"]
check(c.post("/api/reports/delete", json={"id": 999}, headers=H).status_code == 404, "deleting an unknown report is a 404")
check(c.post("/api/reports/delete", json={"id": rid}, headers=H).status_code == 200 and not c.get("/api/reports").json()["reports"], "a saved report is deleted")

print("All checks passed." if not failures else f"{len(failures)} FAILED")
sys.exit(1 if failures else 0)
