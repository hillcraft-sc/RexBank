"""Smoke test: the first-run setup wizard (redirect, saved settings, validation).

  .venv/bin/python smoke/setup.py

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
                  ENABLE_SCHEDULER="0", FIN_SECRETS="env", PLAID_ENV="production", TZ="UTC")
for k in ("ANTHROPIC_API_KEY", "PLAID_CLIENT_ID", "PLAID_SECRET_PRODUCTION"):
    os.environ.pop(k, None)
sys.path.insert(0, str(ROOT))
import itsdangerous  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

import classify  # noqa: E402
import db  # noqa: E402
import server  # noqa: E402
import websessions  # noqa: E402

failures = []


def check(ok, what):
    print(("PASS " if ok else "FAIL ") + what)
    if not ok:
        failures.append(what)


ENV = "production"
sid = websessions.create(ENV, {"sub": "a", "email": "a@example.com", "name": "Alex Doe"}, "Mozilla/5.0 Chrome/141.0")
__import__("households").add_member(db.server(ENV), "a", 1, "owner")  # a member of the only household
cookie = itsdangerous.TimestampSigner("test-secret").sign(base64.b64encode(json.dumps({"sid": sid}).encode())).decode()
csrf = websessions.get(ENV, sid)["csrf"]
c = TestClient(server.app, follow_redirects=False)
c.cookies.set("rexbank_session", cookie)
H = {"X-CSRF": csrf}

# ---- a brand-new install starts in the wizard ---------------------------------------------------------
r = c.get("/")
check(r.status_code == 302 and r.headers["location"] == "/setup", "a fresh install is sent to /setup")
r = c.get("/setup")
check(r.status_code == 200 and "Welcome to RexBank" in r.text and "{{" not in r.text, "the wizard page renders with the app name")
check("nonce-" in r.headers.get("content-security-policy", ""), "the wizard page is served under the strict CSP")
check(TestClient(server.app, follow_redirects=False).get("/setup").status_code in (302, 303, 401), "the wizard needs a sign-in")

j = c.get("/api/setup").json()
check(j["people"] == [] and j["done"] is False and j["has_accounts"] is False and j["plaid_ready"] is False
      and j["user"] == "Alex Doe" and j["currency"] == "USD", f"initial state ({j})")

# ---- validation ------------------------------------------------------------------------------------------
check(c.post("/api/setup", json={"people": ["Alex"]}).status_code == 403, "saving needs the CSRF token")
bad = [({"people": ["<b>x</b>"]}, "a name with markup"), ({"people": ["x" * 31]}, "a very long name"),
       ({"people": [str(i) for i in range(9)]}, "nine people"), ({"people": "Alex"}, "people that isn't a list"),
       ({"currency": "dollars"}, "a bad currency"), ({"locale": 'en-US"; x'}, "a bad locale"),
       ({"low_balance": "lots"}, "a low-balance amount that isn't a number"), ({"low_balance": -5}, "a negative low-balance amount"),
       ({"timezone": "Mars/Base"}, "an unknown time zone"), ({"timezone": "../../etc/passwd"}, "a path as a time zone")]
for body, what in bad:
    check(c.post("/api/setup", json=body, headers=H).status_code == 400, f"refused: {what}")
check(db.connect(ENV).execute("SELECT COUNT(*) FROM settings").fetchone()[0] == 0, "refused input saved nothing")

# ---- saving ------------------------------------------------------------------------------------------------
r = c.post("/api/setup", json={"people": ["Alex", " blair ", "ALEX", ""]}, headers=H)
check(r.status_code == 200, f"people saved ({r.text})")
conn = db.connect(ENV)
import settings  # noqa: E402
check(settings.people(conn) == ["Alex", "blair"], f"blank and duplicate names dropped ({settings.people(conn)})")
check(set(classify.household(conn)) == {"Alex", "Blair"}, "saved people are in the household")
check(set(c.get("/api/items").json()["people"]) == {"Alex", "Blair"}, "the Banks page gets them too")

check(c.get("/api/setup").json()["low_balance"] == 500 and c.get("/api/setup").json()["low_balance_default"] == 500, "the low-balance warning starts at the standard 500")
r = c.post("/api/setup", json={"low_balance": "1,250.50"}, headers=H)
check(r.status_code == 200 and c.get("/api/setup").json()["low_balance"] == 1250.5, "the low-balance warning is saved (commas allowed)")
import forecast  # noqa: E402
check(settings.low_balance(db.connect(ENV), forecast.THRESHOLD) == 1250.5, "the forecast reads the saved amount")
r = c.get("/settings")
check(r.status_code == 200 and "Use AI" in r.text and "frame-ancestors 'self'" in r.headers.get("content-security-policy", ""), "the Settings page is served (frameable by this site only)")
r = c.get("/settings")
check(r.status_code == 200 and "Low balance warning" in r.text, "the low-balance warning is in Settings, under Reminders and alerts")
r = c.get("/setup")
check(r.status_code == 200 and "Your first month plan" in r.text, "setup offers a first month plan before adding accounts")
check('/ui.css?v=' in r.text and '/page.js?v=' in r.text, "shared files carry a version, so a deploy is never met by an old copy")
r = c.post("/api/setup", json={"currency": "eur", "locale": "de-DE", "timezone": "Europe/Berlin"}, headers=H)
check(r.status_code == 200 and settings.display(db.connect(ENV)) == ("EUR", "de-DE"), "currency and locale saved")
check(os.environ.get("TZ") == "Europe/Berlin" and settings.timezone(db.connect(ENV)) == "Europe/Berlin",
      "the time zone is applied to the running process")
check(c.get("/").status_code == 302, "still in the wizard until it is finished")

# ---- finishing ----------------------------------------------------------------------------------------------
check(c.post("/api/setup", json={"done": True}, headers=H).status_code == 200, "the wizard can be finished")
r = c.get("/")
check(r.status_code == 200 and "No data yet" in r.text, "after setup, / shows the normal page (no data yet)")

# ---- the saved currency reaches the dashboard -----------------------------------------------------------------
r = c.post("/api/demo", json={"action": "seed"}, headers=H)
page = c.get("/").text
check('currency: "EUR"' in page and 'Intl.NumberFormat("de-DE"' in page and "{{" not in page,
      "the dashboard formats money in the saved currency and locale")
check(c.get("/api/setup").json()["has_accounts"] is True, "has_accounts turns true once data exists")

# ---- an existing install with accounts skips the wizard ------------------------------------------------------
conn2 = db.connect(ENV)
conn2.execute("DELETE FROM settings WHERE key = 'setup_done'")
conn2.commit()
check(c.get("/").status_code == 200, "accounts already present: no redirect even if the wizard was never finished")

if failures:
    print(f"\n{len(failures)} check(s) failed.")
    sys.exit(1)
print("\nAll checks passed.")
