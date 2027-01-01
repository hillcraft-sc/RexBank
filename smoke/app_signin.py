"""Signing in from an app with email, password and authenticator code (POST /api/app/signin), and what the server
tells an app before anyone signs in (GET /api/app/config). Same lockout, per-address limit and log as the web form;
a viewer's app is look-only; pairing codes are off unless APP_PAIRING is set.   .venv/bin/python smoke/app_signin.py"""
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
os.environ.update(FIN_DATA_DIR=tempfile.mkdtemp(), PUBLIC_URL="https://finances.example", SESSION_SECRET="test-secret",
                  AUTH_MODE="local", ENABLE_SCHEDULER="0", FIN_SECRETS="env", PLAID_ENV="production")
os.environ.pop("ANTHROPIC_API_KEY", None)
os.environ.pop("APP_PAIRING", None)
sys.path.insert(0, str(ROOT))

failed = 0


def check(ok, name):
    global failed
    print(("PASS " if ok else "FAIL ") + name)
    failed += 0 if ok else 1


import db  # noqa: E402
import fin  # noqa: E402
import localauth  # noqa: E402
import server  # noqa: E402
from sources import demo  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

ENV = server.ENV
conn = db.connect(ENV)
sconn = db.server(ENV)  # accounts, sessions and app tokens live in the server database
demo.seed(conn)
fin.build_dashboard(ENV)

# Each sign-in gets its own 30-second step, so a code is never a replay unless the test reuses it on purpose.
clock = [time.time() + 120]
real_sign_in = localauth.sign_in
localauth.sign_in = lambda c, email, pw, code, now=None: real_sign_in(c, email, pw, code, now=clock[0])


def next_code(secret):
    clock[0] += 60
    return localauth.totp(secret, int(clock[0] // 30))


PW = "three random words here"


def make_user(email, name, role):
    code = localauth.create_invite(sconn, email, name, role, "test", kind="join", household_id=1)
    secret = localauth.invite_secret(code)
    made, _ = localauth.redeem(sconn, code, email, name, PW, localauth.totp(secret, int(time.time() // 30)))
    __import__("households").accept_invite("production", sconn, made["sub"], made["email"], made["name"], made["invite"])
    return secret


boot = localauth.bootstrap_code(sconn)
bsecret = localauth.invite_secret(boot)
ann, _ = localauth.redeem(sconn, boot, "ann@example.com", "Ann", PW, localauth.totp(bsecret, int(time.time() // 30)))
__import__("households").accept_invite("production", sconn, ann["sub"], ann["email"], ann["name"], ann["invite"])
vsecret = make_user("vic@example.com", "Vic", "viewer")

app = TestClient(server.app, base_url="https://finances.example", follow_redirects=False)  # no cookie: an app


def signin(email, password, code, device="Ann's iPhone"):
    return app.post("/api/app/signin", json={"email": email, "password": password, "code": code, "device": device})


# --- what an app learns first
cfg = app.get("/api/app/config")
check(cfg.status_code == 200 and cfg.json()["signin"] == "password" and cfg.json()["pairing"] is False
      and cfg.json()["api_version"] == fin.API_VERSION and cfg.json()["name"], "the config says: sign in with a password, pairing off")
check(not (set(cfg.json()) - {"name", "api_version", "signin", "pairing"}), "the config carries nothing else (it is public)")

# --- signing in
r = signin("ann@example.com", PW, next_code(bsecret))
check(r.status_code == 200 and r.json()["token"].startswith("rbk_") and r.json()["user"]["email"] == "ann@example.com", "the right email, password and code give a device token")
check(r.json()["scope"] == "write", "an owner's app can do everything apps are allowed to (nothing to choose)")
check("set-cookie" not in r.headers, "app sign-in starts no browser session")
tok = r.json()["token"]
me = app.get("/api/me", headers={"Authorization": "Bearer " + tok})
check(me.status_code == 200 and me.json()["device"] == "Ann's iPhone" and me.json()["scope"] == "write", "the token works and the device has its name")
check(app.get("/api/users", headers={"Authorization": "Bearer " + tok}).status_code == 200, "an owner's app can manage people, as on the web")
check(app.post("/api/devices/pair", json={}, headers={"Authorization": "Bearer " + tok}).status_code == 403, "but can't make pairing codes for more devices")

# --- wrong details
bad = signin("ann@example.com", "wrong password here", next_code(bsecret))
unknown = signin("nobody@example.com", PW, next_code(bsecret))
check(bad.status_code == 401 and unknown.status_code == 401 and bad.json() == unknown.json(), "a wrong password and an unknown email look the same")
check(signin("ann@example.com", PW, "000000").status_code == 401, "a wrong authenticator code is refused")
code = next_code(bsecret)
check(signin("ann@example.com", PW, code).status_code == 200, "a fresh code works")
check(signin("ann@example.com", PW, code).status_code == 401, "the same code can't be used twice")
check(signin("ann@example.com", PW, "").status_code == 401 and app.post("/api/app/signin", json={}).status_code == 401, "missing details are refused")
check(app.post("/api/app/signin", content=b"not json").status_code == 400, "garbage is a plain bad request")

# --- the same lockout as the web form
server._ip_fails.clear()
for _ in range(localauth.MAX_FAILS):
    signin("vic@example.com", "wrong wrong wrong", "000000")
locked = signin("vic@example.com", PW, next_code(vsecret))
check(locked.status_code == 401, "after too many wrong tries even the right details are refused (account locked)")
c = db.server(ENV)
kinds = [x[0] for x in c.execute("SELECT kind FROM security_events")]
c.close()
check("account_locked" in kinds and "sign_in_failed" in kinds and "app_paired" in kinds, "the security log has the failures, the lock and the new app")
check(any("signed in" in (x[0] or "") for x in db.server(ENV).execute("SELECT detail FROM security_events WHERE kind = 'app_paired'")), "the log says the app signed in")

# --- per-address limit
server._ip_fails.clear()
codes = [signin("nobody@example.com", PW, "000000").status_code for _ in range(25)]
check(429 in codes, "many wrong tries from one address are blocked for a while")
server._ip_fails.clear()

# --- a viewer's app can only look
c = db.server(ENV)
c.execute("UPDATE local_users SET failed = 0, locked_until = 0")
c.commit()
c.close()
v = signin("vic@example.com", PW, next_code(vsecret), "Vic's iPad")
check(v.status_code == 200 and v.json()["scope"] == "read", "a viewer's app is look-only")
vt = {"Authorization": "Bearer " + v.json()["token"]}
check(app.get("/api/dashboard", headers=vt).status_code == 200, "a viewer's app can read the dashboard")
check(app.post("/api/kakeibo/plan", json={"month": "2026-12", "income": 1}, headers=vt).status_code == 403, "but can't change the plan")

# --- someone removed loses their apps, and can't sign in
c = db.server(ENV)
uid = c.execute("SELECT id FROM local_users WHERE email = 'vic@example.com'").fetchone()[0]
localauth.delete_user(c, uid)
c.close()
check(app.get("/api/me", headers=vt).status_code == 401, "an app stops working when its person is removed")
check(signin("vic@example.com", PW, next_code(vsecret)).status_code == 401, "and they can't sign in again")

# --- pairing codes are off by default
h = {"Origin": "https://finances.example", "Host": "finances.example"}
web = TestClient(server.app, base_url="https://finances.example", follow_redirects=False)
web.post("/auth/login", data={"email": "ann@example.com", "password": PW, "code": next_code(bsecret)}, headers={**h, "Content-Type": "application/x-www-form-urlencoded"})
import re  # noqa: E402
csrf = re.search(r'"csrf":\s*"([^"]+)"', web.get("/").text).group(1)
off = web.post("/api/devices/pair", json={}, headers={**h, "X-CSRF": csrf})
check(off.status_code == 404 and "turned off" in off.json()["error"], "making a pairing code is refused while pairing is off")
tk = web.get("/api/tokens").json()
check(tk["pairing"] is False and tk["signin"] == "password" and tk["server"] == "https://finances.example", "the Banks page is told what to show")

# --- size limit is the small public one
big = app.post("/api/app/signin", content=b'{"email":"' + b"a" * 40000 + b'"}', headers={"Content-Type": "application/json"})
check(big.status_code == 413, "an oversized sign-in body is refused before it is read")

print("All checks passed." if not failed else f"{failed} FAILED")
sys.exit(1 if failed else 0)
