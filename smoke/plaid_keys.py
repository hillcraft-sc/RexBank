"""Plaid's keys can be added in the app: an admin pastes them (on This server or in setup), they're checked with
Plaid first, kept encrypted in the server database, and then Plaid is offered. Keys in the environment win.
Nobody else can set them, and the keys never come back to a browser."""
import base64
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
tmp = tempfile.mkdtemp()
os.environ.update(FIN_DATA_DIR=tmp, PUBLIC_URL="https://finances.example", SESSION_SECRET="test-secret",
                  OIDC_ISSUER="https://auth.example/", OIDC_CLIENT_ID="x", OIDC_CLIENT_SECRET="x",
                  ENABLE_SCHEDULER="0", FIN_SECRETS="env", PLAID_ENV="production")
for k in ("PLAID_CLIENT_ID", "PLAID_SECRET_PRODUCTION", "AUTH_MODE", "ADMIN_EMAILS", "TOKEN_ENCRYPTION_KEY"):
    os.environ.pop(k, None)
sys.path.insert(0, str(ROOT))
import autokeys  # noqa: E402
autokeys.ensure()
import itsdangerous  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

import db  # noqa: E402
import households  # noqa: E402
import secretstore  # noqa: E402
import server  # noqa: E402
import websessions  # noqa: E402
from sources import plaid as plaid_source  # noqa: E402

ENV = "production"
failures = []


def check(ok, what):
    print(("PASS " if ok else "FAIL ") + what)
    if not ok:
        failures.append(what)


sconn = db.server(ENV)
H1 = households.ids(ENV)[0]
ADMIN = {"sub": "alex", "email": "alex@example.com", "name": "Alex"}
OTHER = {"sub": "blair", "email": "blair@example.com", "name": "Blair"}
for u in (ADMIN, OTHER):
    households.ensure_user(sconn, u["sub"], u["email"], u["name"])
    households.add_member(sconn, u["sub"], H1, "owner")
households.set_admin(sconn, "alex", True)


def client_for(user):
    sid = websessions.create(ENV, user, "test", "127.0.0.1", household_id=H1)
    c = TestClient(server.app, base_url="https://finances.example")
    c.cookies.set("rexbank_session", itsdangerous.TimestampSigner("test-secret").sign(
        base64.b64encode(json.dumps({"sid": sid}).encode())).decode())
    return c, {"X-CSRF": websessions.get(ENV, sid)["csrf"], "Origin": "https://finances.example"}


alex, AH = client_for(ADMIN)
blair, BH = client_for(OTHER)

s = alex.get("/api/setup").json()
check(not s["plaid_ready"] and not s["plaid_set_up"] and s["admin"] and s["plaid_editable"],
      "a new install: Plaid isn't set up, and setup knows the admin can add it")
check(blair.get("/api/setup").json()["admin"] is False, "…and that someone else can't")

checked = []
plaid_source.check_keys = lambda env, cid, sec: (checked.append((cid, sec)),
                                                 None if sec == "goodsecret123" else "Plaid didn't accept these keys.")[1]
r = blair.post("/api/admin/plaid", json={"client_id": "abc123", "secret": "goodsecret123"}, headers=BH)
check(r.status_code == 403 and not checked, "someone who isn't an admin can't set the keys")
r = alex.post("/api/admin/plaid", json={"client_id": "abc123", "secret": "wrong"}, headers=AH)
check(r.status_code == 400 and "didn't accept" in r.json()["error"] and secretstore.api_keys_source(ENV) is None,
      "keys Plaid refuses are not saved")
r = alex.post("/api/admin/plaid", json={"client_id": "abc 123", "secret": "x\"; drop"}, headers=AH)
check(r.status_code == 400 and len(checked) == 1, "text that isn't a key is refused before asking Plaid")
r = alex.post("/api/admin/plaid", json={"client_id": "abc123", "secret": "goodsecret123"}, headers=AH)
check(r.status_code == 200 and r.json()["plaid_keys"] == "saved", "good keys are saved")
check("goodsecret123" not in r.text and "goodsecret123" not in alex.get("/api/admin").text, "…and never sent back to the browser")
raw = sconn.execute("SELECT value FROM server_settings WHERE key = 'plaid_keys:production'").fetchone()[0]
check("goodsecret123" not in raw and "abc123" not in raw, "…kept encrypted in the server database")
check(secretstore.api_keys(ENV) == ("abc123", "goodsecret123"), "the app uses them")
check(alex.get("/api/setup").json()["plaid_ready"] and blair.get("/api/setup").json()["plaid_ready"],
      "Plaid is offered to the household straight away")
check(any(e["kind"] == "plaid_keys_changed" for e in alex.get("/api/admin").json()["events"]), "the change is in the admin log")

os.environ.update(PLAID_CLIENT_ID="envid", PLAID_SECRET_PRODUCTION="envsecret")
check(secretstore.api_keys(ENV) == ("envid", "envsecret") and secretstore.api_keys_source(ENV) == "env",
      "keys in the environment win")
r = alex.post("/api/admin/plaid", json={"remove": True}, headers=AH)
check(r.status_code == 400 and ".env" in r.json()["error"], "…and the app doesn't offer to change them")
for k in ("PLAID_CLIENT_ID", "PLAID_SECRET_PRODUCTION"):
    os.environ.pop(k)

r = alex.post("/api/admin/plaid", json={"remove": True}, headers=AH)
check(r.status_code == 200 and r.json()["plaid_keys"] is None and not alex.get("/api/setup").json()["plaid_ready"],
      "an admin can remove saved keys")

print("\n" + ("All checks passed." if not failures else f"{len(failures)} check(s) failed."))
sys.exit(1 if failures else 0)
