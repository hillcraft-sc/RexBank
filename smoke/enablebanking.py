"""Smoke test: Enable Banking source and its endpoints (key, JWT, authorization, sessions,
sync, renewal, safety rules).

  .venv/bin/python smoke/enablebanking.py

No network: the HTTP layer is replaced. Throwaway database.
"""

import base64
import json
import os
import sys
import tempfile
import time
from pathlib import Path

tmp = tempfile.mkdtemp()
from cryptography.fernet import Fernet  # noqa: E402

os.environ.update(FIN_DATA_DIR=tmp, PUBLIC_URL="https://app.example", SESSION_SECRET="test-secret",
                  OIDC_ISSUER="https://auth.example/", OIDC_CLIENT_ID="x", OIDC_CLIENT_SECRET="x",
                  ENABLE_SCHEDULER="0", FIN_SECRETS="env", PLAID_ENV="production",
                  TOKEN_ENCRYPTION_KEY=Fernet.generate_key().decode())
os.environ.pop("ANTHROPIC_API_KEY", None)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import itsdangerous  # noqa: E402
from cryptography import x509  # noqa: E402
from cryptography.hazmat.primitives import hashes  # noqa: E402
from cryptography.hazmat.primitives.asymmetric import padding  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

import classify  # noqa: E402
import db  # noqa: E402
import monitor  # noqa: E402
import secretstore  # noqa: E402
import server  # noqa: E402
import websessions  # noqa: E402
from sources import enablebanking as eb  # noqa: E402
from sources.base import SourceError  # noqa: E402

failures = []


def check(ok, what):
    print(("PASS " if ok else "FAIL ") + what)
    if not ok:
        failures.append(what)


def raises(fn, *a, **k):
    try:
        fn(*a, **k)
    except SourceError as e:
        return e
    return None


calls, replies = [], []


def fake(method, path, token, query=None, body=None, headers=None):
    calls.append({"method": method, "path": path, "token": token, "query": query or {}, "body": body, "headers": headers or {}})
    return replies.pop(0)


eb._request = fake
ENV = "production"
conn = db.connect(ENV)

# ---- key and certificate -------------------------------------------------------------------------------
cert_pem = eb.create_key(ENV, conn)
cert = x509.load_pem_x509_certificate(cert_pem.encode())
check(cert.public_key().key_size == 4096, "a 4096-bit key and a certificate are made")
raw = db.household_path("production", 1).read_bytes()
check(b"PRIVATE KEY" not in raw and b"BEGIN" not in raw.replace(b"BEGIN CERTIFICATE", b""), "the private key is not stored in the clear")
check("PRIVATE" not in cert_pem, "only the certificate is returned")
check(raises(eb.create_key, ENV, conn) is not None, "an existing key is never overwritten")
check(eb.status(ENV, conn)["certificate"] == cert_pem and eb.status(ENV, conn)["has_key"], "the certificate can be shown again later")

# ---- JWT -----------------------------------------------------------------------------------------------------
pem = secretstore.get_token(ENV, eb.KEY_ID)
jwt = eb.make_jwt(pem, "app-1234-abcd")
h, b, s = jwt.split(".")
dec = lambda x: json.loads(base64.urlsafe_b64decode(x + "=" * (-len(x) % 4)))  # noqa: E731
head, claims = dec(h), dec(b)
check(head == {"typ": "JWT", "alg": "RS256", "kid": "app-1234-abcd"}, f"JWT header ({head})")
check(claims["iss"] == "enablebanking.com" and claims["aud"] == "api.enablebanking.com" and 0 < claims["exp"] - claims["iat"] <= 86400
      and abs(claims["iat"] - time.time()) < 10, f"JWT claims ({claims})")
try:
    cert.public_key().verify(base64.urlsafe_b64decode(s + "=" * (-len(s) % 4)), f"{h}.{b}".encode(), padding.PKCS1v15(), hashes.SHA256())
    ok = True
except Exception:
    ok = False
check(ok, "the signature verifies against the uploaded certificate")

# ---- application id ---------------------------------------------------------------------------------------------
check(raises(eb.save_app_id, ENV, conn, "x") is not None and eb.app_id(conn) is None, "a malformed Application ID is refused")
replies.append((401, {"error": "UNAUTHORIZED", "message": "bad key"}))
e = raises(eb.save_app_id, ENV, conn, "aaaaaaaa-1111-2222-3333-bbbbbbbbbbbb")
check(isinstance(e, eb.AuthError) and eb.app_id(conn) is None, "an ID Enable Banking rejects is not kept")
replies.append((200, {"aspsps": []}))
eb.save_app_id(ENV, conn, "aaaaaaaa-1111-2222-3333-bbbbbbbbbbbb")
check(eb.app_id(conn) == "aaaaaaaa-1111-2222-3333-bbbbbbbbbbbb", "a working ID is saved")
check(calls[-1]["path"] == "/aspsps" and calls[-1]["token"].count(".") == 2, "it was checked with a signed request")

# ---- banks ---------------------------------------------------------------------------------------------------------
check(raises(eb.banks, ENV, conn, "US") is not None and raises(eb.banks, ENV, conn, "../x") is not None, "only listed countries are accepted")
replies.append((200, {"aspsps": [{"name": "Zeta Bank", "country": "FI", "maximum_consent_validity": 31536000},
                                 {"name": "Alpha Bank", "country": "FI", "maximum_consent_validity": 7776000}, {"country": "FI"}]}))
bl = eb.banks(ENV, conn, "FI")
check([b["name"] for b in bl] == ["Alpha Bank", "Zeta Bank"] and [b["max_days"] for b in bl] == [90, 180],
      f"banks sorted, consent capped at 180 days ({bl})")

# ---- starting ---------------------------------------------------------------------------------------------------------
REDIR = "https://app.example/bank/callback"
replies.append((200, {"aspsps": [{"name": "Alpha Bank", "maximum_consent_validity": 7776000}]}))
check(raises(eb.start, ENV, conn, "Nope Bank", "FI", REDIR) is not None, "an unlisted bank is refused")
replies += [(200, {"aspsps": [{"name": "Alpha Bank", "maximum_consent_validity": 7776000}]}), (200, {"url": "https://bank.example/auth?x=1"})]
url = eb.start(ENV, conn, "Alpha Bank", "FI", REDIR)
sent = calls[-1]["body"]
check(url == "https://bank.example/auth?x=1" and sent["aspsp"] == {"name": "Alpha Bank", "country": "FI"}
      and sent["redirect_url"] == REDIR and sent["psu_type"] == "personal" and sent["access"]["valid_until"].endswith("Z"),
      f"authorization request ({sent})")
state = sent["state"]
check(conn.execute("SELECT bank FROM eb_pending WHERE state = ?", (state,)).fetchone()[0] == "Alpha Bank" and len(state) >= 24,
      "an unguessable state is remembered")
for bad in ("javascript:alert(1)", "http://bank.example/x", ""):
    replies += [(200, {"aspsps": [{"name": "Alpha Bank"}]}), (200, {"url": bad})]
    check(raises(eb.start, ENV, conn, "Alpha Bank", "FI", REDIR) is not None, f"a returned address that isn't https is refused ({bad[:20]!r})")

# ---- coming back ------------------------------------------------------------------------------------------------------------
check(eb.parse_return(f"https://app.example/bank/callback?code=C1&state={state}") == ("C1", state), "the code and state are read from the address")
check("wasn't approved" in str(raises(eb.parse_return, "https://app.example/bank/callback?error=access_denied&error_description=No")), "a bank refusal is explained")
check(raises(eb.parse_return, "https://app.example/bank/callback") is not None and raises(eb.parse_return, "nonsense") is not None,
      "an address without a code is refused")
check(raises(eb.finish, ENV, conn, "C1", "wrong-state") is not None, "an unknown state is refused")
SESSION = {"session_id": "S1", "access": {"valid_until": "2027-06-01T00:00:00Z"}, "accounts": [
    {"uid": "u-chk", "identification_hash": "hash-chk", "name": "Everyday", "currency": "EUR", "cash_account_type": "CACC",
     "account_id": {"iban": "FI2112345600000785"}},
    {"uid": "u-card", "identification_hash": "hash-card", "name": "Visa Card", "currency": "EUR", "cash_account_type": "CARD"}]}
replies.append((200, SESSION))
link = eb.finish(ENV, conn, "C1", state)
row = conn.execute("SELECT * FROM eb_links").fetchone()
accs = json.loads(row["accounts"])
check(row["bank"] == "Alpha Bank" and row["session_id"] == "S1" and [a["hash"] for a in accs] == ["hash-chk", "hash-card"]
      and accs[0]["last4"] == "0785", "the session and accounts are saved")
check(calls[-1]["body"] == {"code": "C1"}, "the code was traded once")
check(raises(eb.finish, ENV, conn, "C1", state) is not None, "the same approval can't be used twice")
conn.execute("INSERT INTO eb_pending (state, bank, country, created_at) VALUES ('old', 'Alpha Bank', 'FI', datetime('now', '-2 hours'))")
check(raises(eb.finish, ENV, conn, "C1", "old") is not None, "a stale approval is refused")

# ---- syncing ------------------------------------------------------------------------------------------------------------------
def tx(ref, amount, ind, date, status="BOOK", creditor=None, debtor=None, remit=("",)):
    return {"entry_reference": ref, "transaction_amount": {"currency": "EUR", "amount": amount}, "credit_debit_indicator": ind,
            "status": status, "booking_date": date, "creditor": {"name": creditor} if creditor else None,
            "debtor": {"name": debtor} if debtor else None, "remittance_information": list(remit)}


page1 = {"transactions": [tx("r1", "45.10", "DBIT", "2026-12-08", creditor="GREEN MARKET"),
                          tx("r2", "2000.00", "CRDT", "2026-12-05", debtor="ACME OY", remit=("Salary",))], "continuation_key": "k2"}
page2 = {"transactions": [tx(None, "12.00", "DBIT", "2026-12-09", status="PDNG", creditor="COFFEE"),
                          tx("r4", "9.99", "DBIT", "2026-12-01", status="CNCL", creditor="CANCELLED")], "continuation_key": None}
card_tx = {"transactions": [tx("c1", "30.00", "DBIT", "2026-12-07", creditor="SHOP")], "continuation_key": None}
bal = {"balances": [{"balance_type": "ITAV", "balance_amount": {"amount": "999"}}, {"balance_type": "CLBD", "balance_amount": {"amount": "1200.50"}}]}
card_bal = {"balances": [{"balance_type": "CLBD", "balance_amount": {"amount": "-310.25"}}]}
replies += [(200, page1), (200, page2), (200, bal), (200, card_tx), (200, card_bal)]
n0 = len(calls)
r = eb.sync_link(ENV, conn, link, None, "EUR")
c = calls[n0:]
check(c[0]["query"].get("strategy") == "longest" and "date_from" not in c[0]["query"], "the first fetch asks for the longest history")
check(c[1]["query"].get("continuation_key") == "k2", "paging follows the continuation key")
check(r["rows"] == 4 and r["added"] == 4, f"all kept rows stored, the cancelled one skipped ({r})")
t = {x["name"]: x for x in classify.classify(conn)}
check(t["GREEN MARKET"]["amount"] == 45.10 and t["ACME OY"]["amount"] == -2000.0 and t["ACME OY"]["flow"] == "income",
      "DBIT is money out (positive), CRDT money in (negative)")
check("CANCELLED" not in t and t["COFFEE"]["pending"], "cancelled rows are dropped and pending ones flagged")
bals = {r_["name"]: r_["balance_current"] for r_ in conn.execute("SELECT name, balance_current FROM accounts WHERE item_id LIKE 'manual-enablebanking-%'")}
check(bals == {"Everyday": 1200.50, "Visa Card": 310.25}, f"closing balance preferred; a card's balance is what is owed ({bals})")
check(all(not c_["headers"] for c_ in c), "a scheduled sync sends no person headers")

# the second sync only asks for recent days, and the pending coffee posts
page2b = {"transactions": [tx("r3", "12.00", "DBIT", "2026-12-10", creditor="COFFEE")], "continuation_key": None}
replies += [(200, page2b), (200, bal), (200, card_tx), (200, card_bal)]
n0 = len(calls)
r = eb.sync_link(ENV, conn, link, {"Psu-Ip-Address": "203.0.113.9", "Psu-User-Agent": "Test"}, "EUR")
c = calls[n0:]
check("date_from" in c[0]["query"] and "strategy" not in c[0]["query"], "later fetches ask only for recent days")
check(c[0]["headers"].get("Psu-Ip-Address") == "203.0.113.9", "Sync now passes the person's own headers")
cof = conn.execute("SELECT pending FROM transactions WHERE name = 'COFFEE'").fetchall()
check(len(cof) == 1 and cof[0][0] == 0, "the pending row is replaced when it posts")
check(conn.execute("SELECT COUNT(*) FROM accounts WHERE item_id LIKE 'manual-enablebanking-%'").fetchone()[0] == 2, "accounts are not duplicated")

# ---- errors -------------------------------------------------------------------------------------------------------------------------
def fail_with(status, body):
    replies.clear()
    replies.append((status, body))
    return eb.sync_all(ENV, log=lambda *_: None)


check(fail_with(429, {"error": "ASPSP_RATE_LIMIT_EXCEEDED"}) == [], "a bank's rate limit is not reported as a failure")
check("limits automatic updates" in conn.execute("SELECT last_error FROM eb_links").fetchone()[0], "...but the Banks page says why")
check(fail_with(401, {"error": "EXPIRED_SESSION"}) == [("Alpha Bank", "EB_AUTH")], "an expired approval needs reconnecting")
check(fail_with(500, {"error": "ASPSP_ERROR"}) == [("Alpha Bank", "EB_ERROR")], "other errors are failures")
check(fail_with(403, {"message": "invalid signature"}) == [("Alpha Bank", "EB_AUTH")], "a rejected key needs attention")

# ---- renewing ------------------------------------------------------------------------------------------------------------------------
replies.clear()
replies += [(200, {"aspsps": [{"name": "Alpha Bank"}]}), (200, {"url": "https://bank.example/auth?renew=1"})]
eb.start(ENV, conn, "Alpha Bank", "FI", REDIR, link_id=link)
st2 = calls[-1]["body"]["state"]
replies.append((200, {**SESSION, "session_id": "S2", "accounts": [{**SESSION["accounts"][0], "uid": "new-uid-1"}, {**SESSION["accounts"][1], "uid": "new-uid-2"}]}))
same = eb.finish(ENV, conn, "C2", st2)
row = conn.execute("SELECT session_id, last_error FROM eb_links").fetchone()
check(same == link and conn.execute("SELECT COUNT(*) FROM eb_links").fetchone()[0] == 1 and row[0] == "S2" and row[1] is None,
      "reconnecting renews the same connection and clears its error")
replies += [(200, {"transactions": [], "continuation_key": None}), (200, bal), (200, {"transactions": [], "continuation_key": None}), (200, card_bal)]
eb.sync_link(ENV, conn, link, None, "EUR")
check(sum("new-uid" in c_["path"] for c_ in calls[-4:]) == 4 and not any("u-chk" in c_["path"] for c_ in calls[-4:]), "the new account ids are used")
check(conn.execute("SELECT COUNT(*) FROM accounts WHERE item_id LIKE 'manual-enablebanking-%'").fetchone()[0] == 2,
      "...and match the old accounts by their stable hash, so history stays together")

# ---- expiry alerts ----------------------------------------------------------------------------------------------------------------------
m = [x for x in monitor.maintenance(conn) if x["key"].startswith("eb-")]
check(m and m[0]["expires"] == "2027-06-01" and m[0]["warn_days"] == 14, "the approval's end date feeds the renewal reminder")

# ---- endpoints ----------------------------------------------------------------------------------------------------------------------------
sid = websessions.create(ENV, {"sub": "a", "email": "a@example.com", "name": "Alex"}, "Mozilla/5.0 Chrome/141.0")
__import__("households").add_member(db.server(ENV), "a", 1, "owner")  # a member of the only household
cookie = itsdangerous.TimestampSigner("test-secret").sign(base64.b64encode(json.dumps({"sid": sid}).encode())).decode()
H = {"X-CSRF": websessions.get(ENV, sid)["csrf"]}
c = TestClient(server.app, follow_redirects=False)
c.cookies.set("rexbank_session", cookie)
db.connect(ENV).execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('setup_done', 'true')").connection.commit()
j = c.get("/api/enablebanking").json()
check(j["has_key"] and j["app_id"] and j["redirect_url"] == REDIR and "PRIVATE" not in json.dumps(j), "status endpoint exposes no secrets")
check(c.post("/api/enablebanking/start", json={"bank": "Alpha Bank", "country": "FI"}).status_code == 403, "starting needs the CSRF token")
check(TestClient(server.app).get("/api/enablebanking").status_code == 401, "status needs a sign-in")
replies.clear()
replies += [(200, {"aspsps": [{"name": "Alpha Bank"}]}), (200, {"aspsps": [{"name": "Alpha Bank"}]}), (200, {"url": "https://bank.example/a"})]
r = c.get("/api/enablebanking/banks?country=FI")
check(r.status_code == 200 and r.json()["banks"][0]["name"] == "Alpha Bank", "bank list endpoint")
r = c.post("/api/enablebanking/start", json={"bank": "Alpha Bank", "country": "FI"}, headers=H)
check(r.status_code == 200 and r.json()["url"] == "https://bank.example/a", "start endpoint returns the bank's address")
st3 = calls[-1]["body"]["state"]
replies += [(200, {**SESSION, "session_id": "S3", "accounts": [{**SESSION["accounts"][0], "uid": "x1"}]}),
            (200, {"transactions": [tx("z1", "1.00", "DBIT", "2026-12-09", creditor="TEST")], "continuation_key": None}), (200, bal)]
r = c.get(f"/bank/callback?code=CC&state={st3}")
check(r.status_code == 303 and r.headers["location"] == "/banks?eb=ok", f"the redirect landing completes the connection ({r.headers.get('location')})")
r = c.get("/bank/callback?error=access_denied&state=zzz")
check(r.headers["location"] == "/banks?eb=denied", "a refusal lands on a friendly message")
r = c.get("/bank/callback?code=CC&state=zzz")
check(r.headers["location"] == "/banks?eb=error", "an unknown approval lands on an error message")
check(TestClient(server.app, follow_redirects=False).get("/bank/callback?code=a&state=b").status_code == 303
      and "login" in TestClient(server.app, follow_redirects=False).get("/bank/callback?code=a&state=b").headers["location"], "the landing page needs a sign-in")
replies += [(200, {"aspsps": [{"name": "Alpha Bank"}]}), (200, {"url": "https://bank.example/b"})]
c.post("/api/enablebanking/start", json={"bank": "Alpha Bank", "country": "FI"}, headers=H)
st4 = calls[-1]["body"]["state"]
replies += [(200, {**SESSION, "session_id": "S4", "accounts": [{**SESSION["accounts"][0], "uid": "y1", "identification_hash": "hash-4"}]}),
            (200, {"transactions": [], "continuation_key": None}), (200, bal)]
r = c.post("/api/enablebanking/finish", json={"url": f"https://app.example/bank/callback?code=PB&state={st4}"}, headers=H)
check(r.status_code == 200 and r.json()["bank"] == "Alpha Bank", f"pasting the address back works ({r.text[:90]})")
check(c.post("/api/enablebanking/finish", json={"url": "nonsense"}, headers=H).status_code == 400, "a bad pasted address is a 400")
lid = c.get("/api/enablebanking").json()["links"][-1]["link_id"]
replies.append((200, {}))
check(c.post("/api/enablebanking/remove", json={"link_id": "nope"}, headers=H).status_code == 404, "removing an unknown connection is a 404")
r = c.post("/api/enablebanking/remove", json={"link_id": lid}, headers=H)
check(r.status_code == 200 and calls[-1]["method"] == "DELETE" and calls[-1]["path"].startswith("/sessions/"), "disconnecting closes the consent at Enable Banking")
check(conn.execute("SELECT COUNT(*) FROM transactions WHERE account_id LIKE 'manual-enablebanking-%'").fetchone()[0] > 0, "...and keeps imported history")
check("bank_linked" in [e[0] for e in db.server(ENV).execute("SELECT kind FROM security_events")], "connections are recorded in the security log")

if failures:
    print(f"\n{len(failures)} check(s) failed.")
    sys.exit(1)
print("\nAll checks passed.")
