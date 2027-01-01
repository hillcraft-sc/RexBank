"""Demo data on a fresh household: adding it builds the dashboard, and removing it leaves the household as it was
before (no dashboard left behind showing the made-up money, on the web or in the apps)."""
import base64
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
os.environ.update(FIN_DATA_DIR=tempfile.mkdtemp(), PUBLIC_URL="https://finances.example", SESSION_SECRET="test-secret",
                  OIDC_ISSUER="https://auth.example/", OIDC_CLIENT_ID="x", OIDC_CLIENT_SECRET="x", ENABLE_SCHEDULER="0",
                  FIN_SECRETS="env", PLAID_ENV="production")
os.environ.pop("AUTH_MODE", None)
sys.path.insert(0, str(ROOT))
import autokeys  # noqa: E402
autokeys.ensure()
import itsdangerous  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

import db  # noqa: E402
import households  # noqa: E402
import server  # noqa: E402
import websessions  # noqa: E402

ENV = "production"
failures = []


def check(ok, what):
    print(("PASS " if ok else "FAIL ") + what)
    if not ok:
        failures.append(what)


s = db.server(ENV)
H = households.ids(ENV)[0]
households.ensure_user(s, "alex", "alex@example.com", "Alex")
households.add_member(s, "alex", H, "owner")
sid = websessions.create(ENV, {"sub": "alex", "email": "alex@example.com", "name": "Alex"}, "t", "127.0.0.1", household_id=H)
c = TestClient(server.app, base_url="https://finances.example")
c.cookies.set("rexbank_session", itsdangerous.TimestampSigner("test-secret").sign(
    base64.b64encode(json.dumps({"sid": sid}).encode())).decode())
h = {"X-CSRF": websessions.get(ENV, sid)["csrf"], "Origin": "https://finances.example"}
dash = db.household_dir(ENV, H) / f"dashboard-{ENV}.html"

r = c.post("/api/demo", json={"action": "seed"}, headers=h)
check(r.status_code == 200 and len(c.get("/api/dashboard").json()["txns"]) > 100 and dash.exists(), "adding demo data builds the dashboard")
with db.use_household(H):
    conn = db.connect(ENV)
    conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('setup_done', 'true')")  # finished setup
    conn.commit()
    conn.close()
r = c.post("/api/demo", json={"action": "clear"}, headers=h)
check(r.status_code == 200 and r.json()["removed"] == 3, "removing it answers")
check(c.get("/api/dashboard").status_code == 404, "the apps then see no data, not the made-up money")
page = c.get("/")
check(not dash.exists() and "No data yet" in page.text and "Demo Bank" not in page.text,
      "the web dashboard says there's no data yet")

print("\n" + ("All checks passed." if not failures else f"{len(failures)} check(s) failed."))
sys.exit(1 if failures else 0)
