"""Smoke test: the Apple Wallet (FinanceKit) sync endpoints.

  .venv/bin/python smoke/wallet_api.py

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


P = {"accounts": [{"id": "card1", "name": "Apple Card", "institution": "Apple", "kind": "credit", "currency": "USD", "balance": 123.45},
                  {"id": "cash1", "name": "Apple Cash", "institution": "Apple", "kind": "checking", "balance": 20}],
     "transactions": [
         {"id": "t1", "account": "card1", "date": "2026-03-02", "name": "Greenfield Market", "merchant": "Greenfield Market", "amount": 80.25, "direction": "out", "mcc": 5411},
         {"id": "t2", "account": "card1", "date": "2026-03-03", "name": "Payment", "amount": 200, "direction": "in"},
         {"id": "t3", "account": "cash1", "date": "2026-03-04", "name": "From Blair", "amount": 15, "direction": "in", "pending": True}]}
anon = TestClient(server.app)
check(anon.post("/api/wallet/sync", json=P).status_code == 401, "wallet sync needs a sign-in")
check(c.post("/api/wallet/sync", json=P).status_code == 403, "wallet sync needs the CSRF token")
r = c.post("/api/wallet/sync", json=P, headers=H)
check(r.status_code == 200 and r.json()["added"] == 3, f"wallet sync stores 3 rows ({r.text[:120]})")
conn = db.connect(ENV)
rows = {r["name"]: r for r in conn.execute("SELECT * FROM transactions")}
check(rows["Greenfield Market"]["amount"] == 80.25 and rows["Payment"]["amount"] == -200 and rows["From Blair"]["amount"] == -15,
      "spending is positive, money in is negative")
check(rows["Greenfield Market"]["category_primary"] == "FOOD_AND_DRINK" and rows["Greenfield Market"]["category_detailed"] == "FOOD_AND_DRINK_GROCERIES", "category comes from the merchant code")
check(rows["From Blair"]["pending"] == 1, "pending kept")
bal = {r["name"]: r["balance_current"] for r in conn.execute("SELECT name, balance_current FROM accounts")}
check(bal == {"Apple Card": 123.45, "Apple Cash": 20.0}, f"balances stored ({bal})")
conn.close()
r = c.post("/api/wallet/sync", json=P, headers=H)
check(r.json()["added"] == 0 and r.json()["updated"] == 3, "syncing again adds nothing")
n = db.connect(ENV).execute("SELECT COUNT(*) FROM transactions").fetchone()[0]
check(n == 3, "no duplicates after a second sync")
r = c.post("/api/wallet/sync", json={"accounts": P["accounts"], "transactions": [], "deleted": [{"account": "cash1", "id": "t3"}]}, headers=H)
check(r.status_code == 200 and r.json()["removed"] == 1, f"a transaction Apple removed is removed ({r.text[:100]})")
for bad, what in [({"accounts": []}, "no accounts"), ({"accounts": [{"id": "x", "kind": "gold"}]}, "bad kind"),
                  ({"accounts": P["accounts"], "transactions": [{"id": "z", "account": "nope", "date": "2026-01-01", "amount": 1, "direction": "out"}]}, "unknown account"),
                  ({"accounts": P["accounts"], "transactions": [{"id": "z", "account": "card1", "date": "2026-01-01", "amount": -1, "direction": "out"}]}, "negative amount"),
                  ({"accounts": P["accounts"], "transactions": [{"id": "z", "account": "card1", "date": "Jan 1", "amount": 1, "direction": "out"}]}, "bad date"),
                  ({"accounts": P["accounts"], "transactions": [{"id": "z", "account": "card1", "date": "2026-01-01", "amount": "NaN", "direction": "out"}]}, "NaN amount")]:
    check(c.post("/api/wallet/sync", json=bad, headers=H).status_code == 400, f"refuses {what}")
# who owns them: the account is named for the person and set as theirs
r = c.post("/api/wallet/sync", json={**P, "owner": "alex"}, headers=H)
conn = db.connect(ENV)
names = sorted(r[0] for r in conn.execute("SELECT name FROM accounts"))
check(names == ["Apple Card (Alex)", "Apple Cash (Alex)"], f"accounts are named for their owner ({names})")
used = {r[0] for r in conn.execute("SELECT used_by FROM account_users")}
check(used == {"Alex"}, f"accounts are set as that person's ({used})")
check({r[0] for r in conn.execute("SELECT json_extract(raw, '$.account_owner') FROM transactions")} == {"Alex"}, "rows carry the card member")
conn.close()
# a second phone (Blair's) sends her own accounts under the same bank name
Q = {"accounts": [{"id": "blair-card", "name": "Apple Card", "institution": "Apple", "kind": "credit", "balance": 5}], "owner": "Blair",
     "transactions": [{"id": "c1", "account": "blair-card", "date": "2026-03-05", "name": "Cafe", "amount": 4, "direction": "out"}]}
check(c.post("/api/wallet/sync", json=Q, headers=H).status_code == 200, "a second phone's accounts are stored")
check(c.post("/api/wallet/remove", json={}, headers=H).status_code == 400, "removal must name accounts")
r = c.post("/api/wallet/remove", json={"accounts": [{"id": "card1", "institution": "Apple"}, {"id": "cash1", "institution": "Apple"}]}, headers=H)
check(r.status_code == 200 and r.json()["removed"] == 2, f"removing one phone's accounts ({r.text[:80]})")
conn = db.connect(ENV)
check([r[0] for r in conn.execute("SELECT name FROM transactions")] == ["Cafe"], "the other phone's transactions stay")
check(conn.execute("SELECT COUNT(*) FROM accounts").fetchone()[0] == 1 and conn.execute("SELECT COUNT(*) FROM items").fetchone()[0] == 1, "the other phone's account and the Wallet bank stay")
conn.close()
r = c.post("/api/wallet/remove", json={"accounts": [{"id": "blair-card", "institution": "Apple"}]}, headers=H)
check(r.json()["removed"] == 1 and db.connect(ENV).execute("SELECT COUNT(*) FROM items").fetchone()[0] == 0, "the Wallet bank goes with its last account")

print("\n" + ("ALL PASSED" if not failures else f"{len(failures)} FAILED"))
sys.exit(1 if failures else 0)
