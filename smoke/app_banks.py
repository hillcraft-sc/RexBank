"""Smoke test: linking and repairing banks from the iPhone and Mac apps.

  FIN_DATA_DIR=$(mktemp -d) .venv/bin/python smoke/app_banks.py

Plaid: the app gets a Hosted Link address and a random session id (never the link_token), opens it in the
system's secure sign-in sheet, and when it closes asks the server to finish: the server asks Plaid once how
the session ended, refuses a bank that is already linked, and exchanges the token. Enable Banking: a sign-in
started in an app comes back to the app (rexbank://bank-done), never to the web's sign-in page.
Plaid and the banks are stubbed: no network.
"""

import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
os.environ.update(FIN_DATA_DIR=tempfile.mkdtemp(), PUBLIC_URL="https://finances.example", SESSION_SECRET="test-secret",
                  OIDC_ISSUER="https://auth.example/", OIDC_CLIENT_ID="x", OIDC_CLIENT_SECRET="x",
                  ENABLE_SCHEDULER="0", FIN_SECRETS="env", PLAID_ENV="production")
sys.path.insert(0, str(ROOT))

import apitokens  # noqa: E402
import db  # noqa: E402
import jobs  # noqa: E402
import server  # noqa: E402
from sources import enablebanking  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

failures = []


def check(ok: bool, what: str) -> None:
    print(("PASS " if ok else "FAIL ") + what)
    if not ok:
        failures.append(what)


conn = db.connect(server.ENV)
sconn = db.server(server.ENV)  # accounts, sessions and app tokens live in the server database
def token(sub, scope="write"):
    user = {"sub": sub, "email": sub + "@example.com", "name": sub.title()}
    __import__("households").add_member(sconn, sub, 1, "owner")   # everyone here shares the one household
    return apitokens.redeem(sconn, apitokens.create_pairing(sconn, user, scope)["code"], "Test phone")["token"]
W = {"Authorization": "Bearer " + token("alex")}
OTHER = {"Authorization": "Bearer " + token("blair")}
R = {"Authorization": "Bearer " + token("casey", "read")}
app = TestClient(server.app)

# --- Plaid, stubbed --------------------------------------------------------------------------------
calls = []
P = server.plaid_source
P.make_client = lambda env: object()
P.create_hosted_link = lambda client, user, update=None: (calls.append(("create", user, update)) or ("link-production-secret", "https://hosted.plaid.example/abc"))
outcome = {"state": "open", "added": [], "session": "ls-1"}
P.hosted_outcome = lambda client, link_token: (calls.append(("get", link_token)) or dict(outcome))
P.register_item = lambda client, c, env, public_token: (calls.append(("exchange", public_token)) or
                                                        (db.upsert_item(c, "item-new", "ins_9", "Example Bank"), c.commit(), ("Example Bank", 2, "item-new"))[2])
jobs.run_sync = lambda **k: None
server.secretstore.get_token = lambda env, item_id: "access-secret" if item_id == "item-old" else None

r = app.post("/api/link/hosted", json={}, headers=W)
body = r.json()
check(r.status_code == 200 and body["url"].startswith("https://") and body["complete"] == "rexbank://bank-done", "an app gets a Hosted Link address and the address it returns to")
check("link-production-secret" not in r.text, "the link_token never leaves the server")
sid = body["session"]
check(app.post("/api/link/hosted", json={}, headers=R).status_code == 403, "a read-only device can't link a bank")

check(app.post("/api/link/hosted/finish", json={"session": sid}, headers=OTHER).status_code == 404, "someone else can't finish your bank sign-in")
r = app.post("/api/link/hosted/finish", json={"session": sid}, headers=W)
check(r.status_code == 200 and r.json() == {"state": "open"}, "a sign-in still open says so, and nothing is exchanged")
outcome.update(state="exited")
check(app.post("/api/link/hosted/finish", json={"session": sid}, headers=W).json() == {"state": "exited"}, "a sign-in given up says so")
check(not any(c[0] == "exchange" for c in calls), "nothing is exchanged until a bank was added")

outcome.update(state="done", added=[("public-sandbox-1", "ins_9")])
r = app.post("/api/link/hosted/finish", json={"session": sid}, headers=W)
check(r.status_code == 200 and r.json() == {"institution": "Example Bank", "accounts": 2}, "a finished sign-in links the bank")
check(("exchange", "public-sandbox-1") in calls, "the public token is exchanged on the server")
check(app.post("/api/link/hosted/finish", json={"session": sid}, headers=W).status_code == 409, "a session is finished once only")

sid2 = app.post("/api/link/hosted", json={}, headers=W).json()["session"]
outcome.update(state="done", added=[("public-sandbox-2", "ins_9")])
r = app.post("/api/link/hosted/finish", json={"session": sid2}, headers=W)
check(r.status_code == 409 and "already linked" in r.json()["error"] and ("exchange", "public-sandbox-2") not in calls,
      "the same bank twice is refused before exchanging (no second, separately billed connection)")

check(app.post("/api/link/hosted", json={"item_id": "item-nope"}, headers=W).status_code == 404, "repairing an unknown bank is refused")
db.upsert_item(conn, "item-old", "ins_1", "Old Bank"); conn.execute("UPDATE items SET last_error = 'ITEM_LOGIN_REQUIRED' WHERE item_id = 'item-old'"); conn.commit(); sconn.commit()
sid3 = app.post("/api/link/hosted", json={"item_id": "item-old"}, headers=W).json()["session"]
check(any(c[0] == "create" and c[2] == "access-secret" for c in calls), "a repair opens Plaid in update mode with the bank's existing access")
outcome.update(state="done", added=[])
n = sum(1 for c in calls if c[0] == "exchange")
r = app.post("/api/link/hosted/finish", json={"session": sid3}, headers=W)
check(r.json() == {"repaired": True} and sum(1 for c in calls if c[0] == "exchange") == n, "a finished repair exchanges nothing")
check(conn.execute("SELECT last_error FROM items WHERE item_id = 'item-old'").fetchone()[0] is None, "and clears the bank's problem")

# --- Enable Banking: the bank's return goes back to the app ----------------------------------------
conn.execute("INSERT INTO eb_pending (state, bank, country, app) VALUES ('st-app', 'Alpha Bank', 'FI', 1)")
conn.execute("INSERT INTO eb_pending (state, bank, country, app) VALUES ('st-web', 'Alpha Bank', 'FI', 0)")
conn.commit(); sconn.commit()
web = TestClient(server.app, follow_redirects=False)
r = web.get("/bank/callback?code=abc&state=st-app")
check(r.status_code == 303 and r.headers["location"] == "rexbank://bank-done?code=abc&state=st-app", "a bank sign-in started in an app goes back to the app")
r = web.get("/bank/callback?error=access_denied&state=st-app")
check(r.status_code == 303 and r.headers["location"].startswith("rexbank://bank-done?") and "access_denied" in r.headers["location"], "so does one the person cancelled")
r = web.get("/bank/callback?code=abc&state=st-web")
check(r.status_code in (302, 303, 307) and not r.headers["location"].startswith("rexbank://"), "a web sign-in still needs the web sign-in")
r = web.get("/bank/callback?code=abc&state=unknown")
check(not r.headers.get("location", "").startswith("rexbank://"), "an unknown state is never sent to an app")
check(enablebanking.started_in_app(conn, "st-app") and not enablebanking.started_in_app(conn, "st-web"), "the app mark is kept per sign-in")

conn.close()
print("\nAll checks passed." if not failures else f"\n{len(failures)} check(s) failed.")
sys.exit(1 if failures else 0)
