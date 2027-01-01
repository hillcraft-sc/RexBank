"""Smoke test: security events and alerts (security audit F10).

  .venv/bin/python smoke/audit.py

Throwaway database; phone alerts are captured, not sent.
"""

import base64
import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

tmp = tempfile.mkdtemp()
os.environ.update(FIN_DATA_DIR=tmp, PUBLIC_URL="https://finances.example", SESSION_SECRET="test-secret",
                  OIDC_ISSUER="https://auth.example/", OIDC_CLIENT_ID="x", OIDC_CLIENT_SECRET="x",
                  ENABLE_SCHEDULER="0", FIN_SECRETS="env", PLAID_ENV="production")
for k in ("ANTHROPIC_API_KEY", "NTFY_URL", "NTFY_TOPIC"):
    os.environ.pop(k, None)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import itsdangerous  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

import audit  # noqa: E402
import notify  # noqa: E402
import server  # noqa: E402
import db  # noqa: E402
import websessions  # noqa: E402

sent = []
notify.send = lambda title, message, priority="default", tags="": sent.append((title, message, priority))
failures = []


def check(ok: bool, what: str) -> None:
    print(("PASS " if ok else "FAIL ") + what)
    if not ok:
        failures.append(what)


def alerts_after(fn):
    before = len(sent)
    fn()
    time.sleep(0.3)  # alerts go out on a background thread
    return sent[before:]


ENV = "production"
a1 = alerts_after(lambda: audit.sign_in(ENV, "a@example.com", "Alex", "Chrome on Mac", "203.0.113.5"))
check(len(a1) == 1 and a1[0][0] == "New sign-in to RexBank" and "Alex" in a1[0][1] and a1[0][2] == "high",
      "a first sign-in from a device alerts")
check(alerts_after(lambda: audit.sign_in(ENV, "a@example.com", "Alex", "Chrome on Mac", "203.0.113.5")) == [],
      "signing in again from the same device and address doesn't")
check(len(alerts_after(lambda: audit.sign_in(ENV, "a@example.com", "Alex", "Chrome on Mac", "198.51.100.7"))) == 1,
      "a new address alerts")
check(len(alerts_after(lambda: audit.sign_in(ENV, "b@example.com", "Blair", "Chrome on Mac", "203.0.113.5"))) == 1,
      "another person on the same device alerts")
check(len(alerts_after(lambda: audit.record(ENV, "bank_linked", "a@example.com", detail="Test Bank",
                                            alert=("Bank linked to RexBank", "x", "high", "bank")))) == 1,
      "bank changes alert")
check(alerts_after(lambda: audit.record(ENV, "sign_out", "a@example.com")) == [], "sign-outs are logged without an alert")
kinds = [e["kind"] for e in audit.recent(ENV)]
check(kinds[:2] == ["sign_out", "bank_linked"] and kinds.count("sign_in") == 4, "events are listed newest first")

anon = TestClient(server.app)
check(anon.get("/api/security-events").status_code == 401, "the security list needs a sign-in")
sid = websessions.create(ENV, {"sub": "a", "email": "a@example.com", "name": "Alex"})
_h = __import__("households")
_h.ensure_user(db.server(ENV), "a", "a@example.com", "Alex")
_h.add_member(db.server(ENV), "a", 1, "owner")  # a member of the only household (Blair isn't)
c = TestClient(server.app)
c.cookies.set("rexbank_session", itsdangerous.TimestampSigner("test-secret").sign(
    base64.b64encode(json.dumps({"sid": sid}).encode())).decode())
r = c.get("/api/security-events")
shown = r.json().get("events", []) if r.status_code == 200 else []
check(r.status_code == 200 and len(shown) == len(kinds) - 1, "signed in, the Banks page gets the list")
check(not any(e["email"] == "b@example.com" for e in shown), "…without the sign-ins of someone outside the household")
c.post("/auth/logout", data={"csrf": websessions.get(ENV, sid)["csrf"]})
check(audit.recent(ENV, 1)[0]["kind"] == "sign_out", "signing out is recorded")

shutil.rmtree(tmp, ignore_errors=True)
print("\n" + ("All checks passed." if not failures else f"{len(failures)} check(s) failed."))
sys.exit(1 if failures else 0)
