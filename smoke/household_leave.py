"""Leaving and deleting your own household (Settings > Your account), and removing a bank from the Banks page.

A Plaid bank is disconnected at Plaid before its data goes (so it stops counting toward the server's Plaid bill);
if Plaid can't be told, nothing is removed. Deleting a household disconnects all its Plaid banks first, whoever
deletes it. Plaid itself is stubbed here."""
import base64
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
os.environ.update(FIN_DATA_DIR=tempfile.mkdtemp(), PUBLIC_URL="https://finances.example", SESSION_SECRET="test-secret",
                  OIDC_ISSUER="https://auth.example/", OIDC_CLIENT_ID="x", OIDC_CLIENT_SECRET="x", ENABLE_SCHEDULER="0",
                  FIN_SECRETS="env", PLAID_ENV="production", PLAID_CLIENT_ID="id", PLAID_SECRET_PRODUCTION="secret")
for k in ("AUTH_MODE", "ADMIN_EMAILS", "TOKEN_ENCRYPTION_KEY"):
    os.environ.pop(k, None)
sys.path.insert(0, str(ROOT))
import autokeys  # noqa: E402
autokeys.ensure()
import itsdangerous  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

import db  # noqa: E402
import fin  # noqa: E402
import households  # noqa: E402
import secretstore  # noqa: E402
import server  # noqa: E402
import websessions  # noqa: E402

ENV = "production"
failures = []


def check(ok, what):
    print(("PASS " if ok else "FAIL ") + what)
    if not ok:
        failures.append(what)


# Plaid, stubbed: remembers which tokens were removed; PLAID_DOWN makes it unreachable.
removed, plaid = [], {"down": False}


def fake_remove(client, token):
    if plaid["down"]:
        raise ConnectionError("unreachable")
    removed.append(token)


fin.remove_item = fake_remove
fin.make_client = lambda env: object()

sconn = db.server(ENV)
H1 = households.ids(ENV)[0]
H2 = households.create(ENV, "Beach house")
PEOPLE = {s: {"sub": s, "email": f"{s}@example.com", "name": s.title()} for s in ("alex", "blair", "casey", "drew")}
for p in PEOPLE.values():
    households.ensure_user(sconn, p["sub"], p["email"], p["name"])
households.add_member(sconn, "alex", H1, "owner")
households.add_member(sconn, "blair", H1, "member")
households.add_member(sconn, "casey", H1, "viewer")
households.add_member(sconn, "alex", H2, "owner")
households.add_member(sconn, "blair", H2, "owner")
households.add_member(sconn, "drew", H2, "member")


def add_bank(hid, item_id, name):
    with db.use_household(hid):
        conn = db.connect(ENV)
        with conn:
            conn.execute("INSERT INTO items (item_id, institution_name, cursor, linked_at) VALUES (?, ?, '', datetime('now'))",
                         (item_id, name))
            conn.execute("INSERT INTO accounts (account_id, item_id, name, updated_at) VALUES (?, ?, 'Checking', datetime('now'))",
                         (item_id + "-acc", item_id))
            conn.execute("INSERT INTO transactions (transaction_id, account_id, date, amount, name, pending, raw) "
                         "VALUES (?, ?, '2026-12-01', 12.5, 'Coffee', 0, '{}')", (item_id + "-t", item_id + "-acc"))
        conn.close()
        if not item_id.startswith("manual-"):
            secretstore.put_token(ENV, item_id, "token-" + item_id)


def count(hid, table):
    with db.use_household(hid):
        conn = db.connect(ENV)
        try:
            return conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        finally:
            conn.close()


def client_for(who, hid):
    sid = websessions.create(ENV, PEOPLE[who], "t", "127.0.0.1", household_id=hid)
    c = TestClient(server.app, base_url="https://finances.example")
    c.cookies.set("rexbank_session", itsdangerous.TimestampSigner("test-secret").sign(
        base64.b64encode(json.dumps({"sid": sid}).encode())).decode())
    return c, {"X-CSRF": websessions.get(ENV, sid)["csrf"], "Origin": "https://finances.example"}


add_bank(H1, "plaid-1", "First Bank")
add_bank(H1, "manual-file-1", "Old statements")
add_bank(H2, "plaid-2a", "Beach Bank")
add_bank(H2, "plaid-2b", "Beach Card")

# --- removing a bank ---------------------------------------------------------------------------------------------
alex, AH = client_for("alex", H1)
blair, BH = client_for("blair", H1)
r = blair.post("/api/items/remove", json={"item_id": "plaid-1"}, headers=BH)
check(r.status_code == 403 and count(H1, "items") == 2, "a member can't remove a bank")
plaid["down"] = True
r = alex.post("/api/items/remove", json={"item_id": "plaid-1"}, headers=AH)
check(r.status_code == 409 and "reach Plaid" in r.json()["error"] and count(H1, "items") == 2,
      "when Plaid can't be told, nothing is removed")
plaid["down"] = False
r = alex.post("/api/items/remove", json={"item_id": "plaid-1"}, headers=AH)
check(r.status_code == 200 and removed == ["token-plaid-1"], "an owner disconnects a Plaid bank: Plaid is told")
check(count(H1, "items") == 1 and count(H1, "accounts") == 1 and count(H1, "transactions") == 1,
      "…and its accounts and transactions go; the other bank stays")
with db.use_household(H1):
    check(secretstore.get_token(ENV, "plaid-1") is None, "…and its access token is deleted")
r = alex.post("/api/items/remove", json={"item_id": "manual-file-1"}, headers=AH)
check(r.status_code == 200 and removed == ["token-plaid-1"] and count(H1, "items") == 0, "a file import is removed without Plaid")
r = alex.post("/api/items/remove", json={"item_id": "plaid-2a"}, headers=AH)
check(r.status_code == 409 and count(H2, "items") == 2, "a bank of another household can't be removed from this one")
check(any(e["kind"] == "bank_removed" for e in alex.get("/api/security-events").json().get("events", [])),
      "the removal shows on the Banks page's security log")

# --- leaving ---------------------------------------------------------------------------------------------------
casey, CH = client_for("casey", H1)
r = casey.post("/api/households/leave", json={}, headers=CH)
check(r.status_code == 200 and households.role_of(sconn, "casey", H1) is None, "a viewer can leave")
check(casey.get("/", follow_redirects=False).headers.get("location") == "/welcome", "…and, in no household now, is sent to Your households")
r = alex.post("/api/households/leave", json={}, headers=AH)
check(r.status_code == 400 and "owner" in r.json()["error"] and households.role_of(sconn, "alex", H1) == "owner",
      "the last owner can't leave")

# --- deleting ----------------------------------------------------------------------------------------------------
drew, DH = client_for("drew", H2)
r = drew.post("/api/households/delete", json={"confirm": "Beach house"}, headers=DH)
check(r.status_code == 403 and households.get(sconn, H2), "a member can't delete the household")
blair2, B2H = client_for("blair", H2)
r = blair2.post("/api/households/delete", json={"confirm": "beach"}, headers=B2H)
check(r.status_code == 400 and households.get(sconn, H2), "the wrong name is refused")
folder = db.household_dir(ENV, H2)
r = blair2.post("/api/households/delete", json={"confirm": "Beach house"}, headers=B2H)
check(r.status_code == 200 and households.get(sconn, H2) is None and not folder.exists(), "an owner deletes it, with its data")
check(sorted(removed) == ["token-plaid-1", "token-plaid-2a", "token-plaid-2b"], "…after Plaid is told about each of its banks")
check(blair2.get("/api/me").json()["household"]["id"] == H1, "…and the owner is moved to their other household")
r = alex.post("/api/households/delete", json={"confirm": households.get(sconn, H1)["name"]}, headers=AH)
check(r.status_code == 400 and "only household" in r.json()["error"] and households.get(sconn, H1),
      "the only household on the server can't be deleted")

print("\n" + ("All checks passed." if not failures else f"{len(failures)} check(s) failed."))
sys.exit(1 if failures else 0)
