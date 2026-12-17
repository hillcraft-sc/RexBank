"""Single sign-on for the apps (servers using an OpenID Connect provider): the app opens /auth/app in the system's
sign-in sheet, the provider signs the person in, and the sheet is sent to rexbank:// with a short one-time code that
the app trades for its device token. The provider is faked here; everything else is real.
   .venv/bin/python smoke/app_sso.py"""
import os
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parent.parent
os.environ.update(FIN_DATA_DIR=tempfile.mkdtemp(), PUBLIC_URL="https://finances.example", SESSION_SECRET="test-secret",
                  AUTH_MODE="oidc", OIDC_ISSUER="https://idp.example/app/", OIDC_CLIENT_ID="id", OIDC_CLIENT_SECRET="secret",
                  ALLOWED_GROUPS="family", ENABLE_SCHEDULER="0", FIN_SECRETS="env", PLAID_ENV="production")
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
import server  # noqa: E402
from sources import demo  # noqa: E402
from starlette.responses import RedirectResponse  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

conn = db.connect(server.ENV)
sconn = db.server(server.ENV)  # accounts, sessions and app tokens live in the server database
demo.seed(conn)
fin.build_dashboard(server.ENV)

# The provider is faked: it sends people to its own page and answers the callback with whoever the test says.
who = {"userinfo": {"sub": "u-1", "email": "ann@example.com", "given_name": "Ann", "groups": ["family"]}}


async def fake_redirect(request, redirect_uri):
    return RedirectResponse("https://idp.example/authorize?redirect_uri=" + redirect_uri, status_code=302)


async def fake_token(request):
    return who


server.oauth.oidc.authorize_redirect = fake_redirect
server.oauth.oidc.authorize_access_token = fake_token

new = lambda: TestClient(server.app, base_url="https://finances.example", follow_redirects=False)  # noqa: E731

cfg = new().get("/api/app/config").json()
check(cfg["signin"] == "sso" and cfg["pairing"] is False, "the config tells the app to use single sign-on")
check(new().post("/api/app/signin", json={"email": "a@b.c", "password": "x", "code": "1", "device": "d"}).status_code == 404,
      "password sign-in is not offered on a single-sign-on server")

# --- the app's flow
sheet = new()
start = sheet.get("/auth/app")
check(start.status_code == 302 and start.headers["location"].startswith("https://idp.example/authorize"), "the sheet is sent to the sign-in service")
back = sheet.get("/auth/callback?code=x&state=y")
loc = back.headers.get("location", "")
check(back.status_code == 303 and loc.startswith("rexbank://signed-in?code="), "afterwards the sheet is sent back to the app with a code")
code = parse_qs(urlparse(loc).query)["code"][0]
c = db.server(server.ENV)
row = c.execute("SELECT MAX(expires_at - created_at) FROM pairing_codes").fetchone()[0]
c.close()
check(row is not None and row <= 120, "the code lasts two minutes, not ten")
check(sheet.get("/", follow_redirects=False).status_code in (302, 303) and "/auth/login" in sheet.get("/").headers.get("location", ""),
      "no web session was started by the app's sign-in")

app = new()
r = app.post("/api/pair", json={"code": code, "device": "Ann's iPhone"})
check(r.status_code == 200 and r.json()["token"].startswith("rbk_") and r.json()["user"]["email"] == "ann@example.com", "the app trades the code for a device token")
check(r.json()["scope"] == "write", "the token lets the app do everything apps may")
tok = {"Authorization": "Bearer " + r.json()["token"]}
check(app.get("/api/me", headers=tok).status_code == 200 and app.get("/api/dashboard", headers=tok).status_code == 200, "the token works")
check(app.post("/api/pair", json={"code": code, "device": "again"}).status_code == 400, "the code works once")
kinds = [x[0] for x in db.server(server.ENV).execute("SELECT kind FROM security_events")]
check("app_sso_signin" in kinds and "app_paired" in kinds, "the security log has the sign-in and the new app")

# --- a plain web sign-in is not diverted to the app, even in the same browser
plain = new()
plain.get("/auth/app")                    # the sheet flag is now in this browser's cookie
plain.get("/auth/login")                  # then a normal web sign-in starts: the flag must be cleared
ok = plain.get("/auth/callback?code=x&state=y")
check(ok.status_code == 303 and ok.headers["location"] == "/", "a normal web sign-in still goes to the web page")
check(plain.get("/api/me").status_code == 200, "and signs the browser in")

# --- who may sign in still applies
who["userinfo"] = {"sub": "u-2", "email": "eve@example.com", "given_name": "Eve", "groups": ["strangers"]}
sheet2 = new()
sheet2.get("/auth/app")
denied = sheet2.get("/auth/callback?code=x&state=y")
check(denied.status_code == 403 and "rexbank://" not in denied.headers.get("location", ""), "someone outside the allowed groups gets no code")
c = db.server(server.ENV)
n = c.execute("SELECT COUNT(*) FROM pairing_codes").fetchone()[0]
c.close()
check(n == 0, "and none was made")

# --- the callback without a sheet is the ordinary one; the start route needs no login
who["userinfo"] = {"sub": "u-1", "email": "ann@example.com", "given_name": "Ann", "groups": ["family"]}
check(new().get("/auth/callback?code=x&state=y").status_code == 303, "the ordinary callback is unchanged")

print("All checks passed." if not failed else f"{failed} FAILED")
sys.exit(1 if failed else 0)
