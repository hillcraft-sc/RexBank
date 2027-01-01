"""Smoke test: server-side sign-in sessions (security audit F5).

  .venv/bin/python smoke/sessions.py

Runs the app in-process with fake settings and a throwaway database; no
network, no real data.
"""

import base64
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
tmp = tempfile.mkdtemp()
os.environ.update(FIN_DATA_DIR=tmp, PUBLIC_URL="https://finances.example", SESSION_SECRET="test-secret",
                  OIDC_ISSUER="https://auth.example/", OIDC_CLIENT_ID="x", OIDC_CLIENT_SECRET="x",
                  ENABLE_SCHEDULER="0", FIN_SECRETS="env", PLAID_ENV="production")
os.environ.pop("ANTHROPIC_API_KEY", None)
sys.path.insert(0, str(ROOT))
import itsdangerous  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

import db  # noqa: E402
import server  # noqa: E402
import websessions  # noqa: E402

failures = []


def check(ok: bool, what: str) -> None:
    print(("PASS " if ok else "FAIL ") + what)
    if not ok:
        failures.append(what)


def cookie_for(session: dict) -> str:
    return itsdangerous.TimestampSigner("test-secret").sign(base64.b64encode(json.dumps(session).encode())).decode()


def client_for(session: dict) -> TestClient:
    c = TestClient(server.app)
    c.cookies.set("rexbank_session", cookie_for(session))
    return c


A = {"sub": "a", "email": "a@example.com", "name": "Alex"}
B = {"sub": "b", "email": "b@example.com", "name": "Blair"}
ENV = "production"
for _sub in ("a", "b"):   # both in the one household
    __import__("households").add_member(db.server(ENV), _sub, 1, "owner")
sid1, sid2 = websessions.create(ENV, A, "Mozilla/5.0 (Macintosh) Chrome/141.0 Safari/537.36"), \
    websessions.create(ENV, A, "Mozilla/5.0 (iPhone) Version/26 Mobile Safari/604.1")
c1, c2 = client_for({"sid": sid1}), client_for({"sid": sid2})
csrf1 = websessions.get(ENV, sid1)["csrf"]

r = c1.get("/api/sessions")
devices = r.json().get("sessions", []) if r.status_code == 200 else []
check(r.status_code == 200 and len(devices) == 2, "a signed-in user sees their devices")
check(sum(d["current"] for d in devices) == 1 and {d["device"] for d in devices} == {"Chrome on Mac", "Safari on iPhone"},
      "devices are named and the current one is marked")

conn = db.connect(ENV)
sconn = db.server(ENV)  # accounts, sessions and app tokens live in the server database
raw = json.dumps([dict(r) for r in sconn.execute("SELECT * FROM web_sessions")])
check(sid1 not in raw and sid2 not in raw, "the database stores only hashes of session ids")
conn.close()

check(client_for({"user": A, "csrf": "c"}).get("/api/sessions").status_code == 401,
      "an old-style cookie (user in the cookie) is no longer accepted")
check(client_for({"sid": "forged"}).get("/api/sessions").status_code == 401, "an unknown session id is refused")
check(c1.post("/api/sessions/end", json={"id": "others"}, headers={"X-CSRF": "wrong"}).status_code == 403,
      "ending sessions needs this session's CSRF token")

sb = websessions.create(ENV, B)
cb = client_for({"sid": sb})
other_id = [d["id"] for d in devices if not d["current"]][0]
rb = cb.post("/api/sessions/end", json={"id": other_id}, headers={"X-CSRF": websessions.get(ENV, sb)["csrf"]})
check(rb.status_code == 200 and rb.json()["ended"] == 0 and c2.get("/api/sessions").status_code == 200,
      "another person can't sign out your devices")

r = c1.post("/api/sessions/end", json={"id": "others"}, headers={"X-CSRF": csrf1})
check(r.status_code == 200 and r.json()["ended"] == 1, "'Sign out all other devices' ends the others")
check(c2.get("/api/sessions").status_code == 401 and c1.get("/api/sessions").status_code == 200,
      "the ended device is signed out; this one stays signed in")

stolen = client_for({"sid": sid1})  # a copy of the cookie
r = c1.get("/auth/logout")
check(r.status_code == 200 and "Sign out?" in r.text and c1.get("/api/sessions").status_code == 200,
      "opening /auth/logout only asks; it doesn't sign out")
check(c1.post("/auth/logout", data={"csrf": "wrong"}).status_code == 403 and c1.get("/api/sessions").status_code == 200,
      "a sign-out without this session's CSRF token is refused")
check(c1.post("/auth/logout", data={"csrf": csrf1}, headers={"Origin": "https://evil.example"}).status_code == 403,
      "a sign-out from another site is refused")
r = c1.post("/auth/logout", data={"csrf": csrf1})
check(r.status_code == 200 and "signed out of RexBank" in r.text, "the Sign out button signs out")
check(stolen.get("/api/sessions").status_code == 401, "after signing out, a copied cookie no longer works")

conn = db.connect(ENV)
s_idle, s_old = websessions.create(ENV, A), websessions.create(ENV, A)
now = int(__import__("time").time())
sconn.execute("UPDATE web_sessions SET last_seen = ? WHERE id_hash = ?", (now - websessions.IDLE_SECONDS - 1, websessions._hash(s_idle)))
sconn.execute("UPDATE web_sessions SET created_at = ? WHERE id_hash = ?", (now - websessions.MAX_SECONDS - 1, websessions._hash(s_old)))
conn.commit(); sconn.commit()
check(websessions.get(ENV, s_idle) is None, "a session unused for longer than the idle limit has ended")
check(websessions.get(ENV, s_old) is None, "a session older than the maximum age has ended")
check(sconn.execute("SELECT COUNT(*) FROM web_sessions WHERE id_hash IN (?, ?)",
                   (websessions._hash(s_idle), websessions._hash(s_old))).fetchone()[0] == 0, "expired sessions are deleted")
conn.close()

check(client_for({"sid": sb}).get("/").status_code in (200, 303) and websessions.end_all(ENV) >= 1
      and client_for({"sid": sb}).get("/api/sessions").status_code == 401, "signout-all ends everyone's sessions")

r = TestClient(server.app).post("/auth/logout")
check(r.status_code == 200 and "confirm it's you" in r.text, "the signed-out page says what comes next")

shutil.rmtree(tmp, ignore_errors=True)
print("\n" + ("All checks passed." if not failures else f"{len(failures)} check(s) failed."))
sys.exit(1 if failures else 0)
