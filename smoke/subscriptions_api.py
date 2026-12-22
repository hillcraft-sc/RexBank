"""Smoke test: the subscriptions endpoints (sign-in, CSRF, validation, round trip, viewers read only).

  FIN_DATA_DIR=$(mktemp -d) .venv/bin/python smoke/subscriptions_api.py
"""

import base64
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
os.environ.update(FIN_DATA_DIR=tempfile.mkdtemp(), PUBLIC_URL="https://app.example", SESSION_SECRET="test-secret",
                  OIDC_ISSUER="https://auth.example/", OIDC_CLIENT_ID="x", OIDC_CLIENT_SECRET="x",
                  ENABLE_SCHEDULER="0", FIN_SECRETS="env", PLAID_ENV="production")
os.environ.pop("ANTHROPIC_API_KEY", None)
sys.path.insert(0, str(ROOT))
import itsdangerous  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

import db  # noqa: E402
import server  # noqa: E402
import websessions  # noqa: E402
from sources import demo  # noqa: E402

failures = []


def check(ok, what):
    print(("PASS " if ok else "FAIL ") + what)
    if not ok:
        failures.append(what)


ENV = "production"
conn = db.connect(ENV)
demo.seed(conn)
conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('setup_done', 'true')")
conn.commit()


def client(sub, role):
    sid = websessions.create(ENV, {"sub": sub, "email": f"{sub}@example.com", "name": sub}, "Mozilla/5.0 Chrome/141.0")
    __import__("households").add_member(db.server(ENV), sub, 1, role)
    cookie = itsdangerous.TimestampSigner("test-secret").sign(base64.b64encode(json.dumps({"sid": sid}).encode())).decode()
    c = TestClient(server.app, follow_redirects=False)
    c.cookies.set("rexbank_session", cookie)
    return c, {"X-CSRF": websessions.get(ENV, sid)["csrf"]}


c, H = client("alex", "owner")
v, VH = client("vi", "viewer")
check(TestClient(server.app).get("/api/subscriptions").status_code == 401, "the list needs a sign-in")
r = c.get("/api/subscriptions")
check(r.status_code == 200 and r.json()["entries"] == [] and "totals" in r.json(), "an empty list to begin with")
check(c.post("/api/subscriptions/save", json={"name": "Lawn care"}).status_code == 403, "saving needs the CSRF token")
r = c.post("/api/subscriptions/save", json={"name": "", "cadence": "monthly"}, headers=H)
check(r.status_code == 400 and "name" in r.json()["error"].lower(), "a bad entry is a 400 with a plain message")
r = c.post("/api/subscriptions/save", json={"name": "Lawn care", "amount": 60, "cadence": "monthly", "purchased_from": "Direct"}, headers=H)
sid = r.json()["entries"][0]["id"] if r.status_code == 200 else None
check(r.status_code == 200 and r.json()["entries"][0]["name"] == "Lawn care", "an entry is saved and the list comes back")
r = c.post("/api/subscriptions/save", json={"id": sid, "name": "Lawn and garden", "amount": 65}, headers=H)
check(r.json()["entries"][0]["name"] == "Lawn and garden" and r.json()["totals"]["per_year"] == 780, "an entry can be changed; totals follow")
r = c.post("/api/subscriptions/reviewed", json={"id": sid}, headers=H)
check(r.json()["entries"][0]["last_reviewed_on"] is not None, "'still using it' is recorded")
check(v.get("/api/subscriptions").status_code == 200, "a viewer can read the list")
check(v.post("/api/subscriptions/save", json={"name": "Sneaky"}, headers=VH).status_code == 403, "…but cannot change it")
r = c.post("/api/subscriptions/status", json={"id": sid, "status": "cancelled"}, headers=H)
e = r.json()["entries"][0]
check(e["status"] == "cancelled" and e["ends_on"], "cancelling keeps the entry, with an end date")
check(c.post("/api/subscriptions/status", json={"id": 9999, "status": "paused"}, headers=H).status_code == 400, "an unknown entry is refused")
check(c.get("/subscriptions").status_code == 200 and "Subscriptions" in c.get("/subscriptions").text, "the page is served")

if failures:
    print(f"\n{len(failures)} failed")
    sys.exit(1)
print("\nAll checks passed.")
