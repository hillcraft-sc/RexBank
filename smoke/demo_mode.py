"""Smoke test: DEMO_MODE, the public showcase instance (demomode.py).

  FIN_DATA_DIR=$(mktemp -d) .venv/bin/python smoke/demo_mode.py
"""

import os
import re
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
os.environ.update(FIN_DATA_DIR=tempfile.mkdtemp(), PUBLIC_URL="https://demo.example", SESSION_SECRET="test-secret",
                  AUTH_MODE="local", ENABLE_SCHEDULER="0", FIN_SECRETS="env", PLAID_ENV="production", DEMO_MODE="1")
for k in ("OIDC_ISSUER", "OIDC_CLIENT_ID", "OIDC_CLIENT_SECRET", "ANTHROPIC_API_KEY", "TRUSTED_PROXY_HEADER"):
    os.environ.pop(k, None)
sys.path.insert(0, str(ROOT))
from starlette.testclient import TestClient  # noqa: E402

import db  # noqa: E402
import demomode  # noqa: E402
import server  # noqa: E402

failures = []


def check(ok, what):
    print(("PASS " if ok else "FAIL ") + what)
    if not ok:
        failures.append(what)


O = {"Origin": "https://demo.example"}
FORM = {"Content-Type": "application/x-www-form-urlencoded"}

with TestClient(server.app, base_url="https://demo.example", follow_redirects=False) as c:   # runs the lifespan (setup)
    page = c.get("/auth/login")
    check(page.status_code == 200 and "demo<span>@</span>example.com" in page.text and demomode.EMAIL not in page.text and "type='hidden' value=''" in page.text,
          "the sign-in page tells visitors the demo account and asks for no code")
    for _ in range(8):   # a wrong password never locks the shared account
        c.post("/auth/login", data={"email": demomode.EMAIL, "password": "nope", "code": ""}, headers={**O, **FORM})
    r = c.post("/auth/login", data={"email": demomode.EMAIL, "password": demomode.PASSWORD, "code": ""}, headers={**O, **FORM})
    check(r.status_code == 303, "signing in with the demo password works with no code, even after wrong tries")
    r2 = c.post("/auth/login", data={"email": demomode.EMAIL, "password": demomode.PASSWORD, "code": ""}, headers={**O, **FORM})
    check(r2.status_code == 303, "and again (the same account, many visitors)")
    home = c.get("/")
    check(home.status_code == 200 and '"demo": true' in home.text.replace('"demo":true', '"demo": true'), "the dashboard opens and knows it is a demo")
    m = re.search(r'"csrf":\s*"([^"]+)"', home.text)
    csrf = m.group(1) if m else ""
    H = {**O, "X-CSRF": csrf}
    me = c.get("/api/me").json() if c.get("/api/me").status_code == 200 else {}
    check(not me.get("admin"), "the demo account is not the server's admin")
    check(c.get("/api/admin").status_code in (401, 403, 404), "the admin page is closed to it")

    for path in ("/api/sync", "/api/demo", "/api/link/hosted", "/api/import/commit", "/api/users/invite", "/api/users/role",
                 "/api/devices/pair", "/api/admin/ai", "/api/admin/households/create", "/api/households/delete",
                 "/api/reminders/channel", "/api/items/remove", "/api/simplefin/connect", "/api/wallet/sync",
                 "/api/households/leave", "/auth/invite", "/auth/signup"):
        r = c.post(path, json={}, headers=H)
        check(r.status_code == 403 and demomode.MESSAGE in r.text, f"POST {path} is refused in the demo")

    r = c.post("/api/budgets/save", json={"category": "Groceries", "amount": 500}, headers=H)
    check(r.status_code != 403 or demomode.MESSAGE not in r.text, "ordinary edits (a budget) are not blocked by the demo guard")
    conn = db.connect("production")
    n = conn.execute("SELECT COUNT(*) FROM transactions").fetchone()[0]
    conn.close()
    check(n > 100, f"the sample household has data ({n} transactions)")

    app = TestClient(server.app, base_url="https://demo.example", follow_redirects=False)
    r = app.post("/api/app/signin", json={"email": demomode.EMAIL, "password": demomode.PASSWORD, "code": "", "device": "Test"})
    check(r.status_code == 200 and r.json().get("token"), "an app can sign in to the demo with no code")

with TestClient(server.app, base_url="https://demo.example", follow_redirects=False) as c2:
    r = c2.post("/auth/login", data={"email": demomode.EMAIL, "password": "wrong", "code": ""}, headers={**O, **FORM})
    check(r.status_code == 200 and "didn" in r.text, "a wrong password is still refused")

if failures:
    print(f"\n{len(failures)} FAILED")
    sys.exit(1)
print("\nAll checks passed")
