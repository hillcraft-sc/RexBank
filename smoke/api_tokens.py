"""Device tokens and the JSON API for the native apps: pairing, bearer sign-in, scopes, the path gate,
revocation, and that a token can't reach anything sensitive.   .venv/bin/python smoke/api_tokens.py"""
import json
import os
import re
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
os.environ.update(FIN_DATA_DIR=tempfile.mkdtemp(), PUBLIC_URL="https://finances.example", SESSION_SECRET="test-secret",
                  AUTH_MODE="local", APP_PAIRING="1", ENABLE_SCHEDULER="0", FIN_SECRETS="env", PLAID_ENV="production")
os.environ.pop("ANTHROPIC_API_KEY", None)
sys.path.insert(0, str(ROOT))

failed = 0


def check(ok, name):
    global failed
    print(("PASS " if ok else "FAIL ") + name)
    failed += 0 if ok else 1


import apitokens  # noqa: E402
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

# --- unit: the module ---
user = {"sub": "local:1", "email": "ann@example.com", "name": "Ann"}
a = apitokens.create_pairing(sconn, user, "read")
check(re.fullmatch(r"[A-Z2-9]{4}-[A-Z2-9]{4}-[A-Z2-9]{4}", a["code"]) is not None, "a pairing code is 12 easy-to-read characters")
check(sconn.execute("SELECT COUNT(*) FROM pairing_codes WHERE code_hash LIKE ?", (a["code"].replace("-", "") + "%",)).fetchone()[0] == 0,
      "the code itself is not stored")
r = apitokens.redeem(sconn, a["code"].lower(), "Ann's iPhone")
check(r and r["token"].startswith("rbk_") and r["scope"] == "read", "the code trades for a token (any case, dashes optional)")
check(sconn.execute("SELECT COUNT(*) FROM api_tokens WHERE token_hash = ?", (r["token"],)).fetchone()[0] == 0, "the token itself is not stored")
check(apitokens.redeem(sconn, a["code"], "again") is None, "a code works once")
check(apitokens.authenticate(sconn, r["token"])["email"] == "ann@example.com", "the token identifies its owner")
check(apitokens.authenticate(sconn, r["token"] + "x") is None and apitokens.authenticate(sconn, "rbk_nope") is None, "a wrong token is refused")
b = apitokens.create_pairing(sconn, user, "read")
sconn.execute("UPDATE pairing_codes SET expires_at = ?", (int(time.time()) - 1,)); conn.commit(); sconn.commit()
check(apitokens.redeem(sconn, b["code"], "late") is None, "an expired code is refused")
for _ in range(5):
    apitokens.create_pairing(sconn, user, "read")
check(sconn.execute("SELECT COUNT(*) FROM pairing_codes WHERE user_sub = 'local:1'").fetchone()[0] <= 3, "a person can't pile up open codes")
old = apitokens.redeem(sconn, apitokens.create_pairing(sconn, user, "read")["code"], "old phone")
sconn.execute("UPDATE api_tokens SET last_used = ? WHERE id = ?", (int(time.time()) - apitokens.IDLE_SECONDS - 5, old["id"])); conn.commit(); sconn.commit()
check(apitokens.authenticate(sconn, old["token"]) is None, "a token unused for too long ends")
try:
    apitokens.create_pairing(sconn, user, "admin"); ok = False
except ValueError:
    ok = True
check(ok, "only read and write scopes exist")
sconn.execute("DELETE FROM api_tokens"); sconn.execute("DELETE FROM pairing_codes"); conn.commit(); sconn.commit()

# --- the dashboard JSON ---
path = db.household_dir(ENV) / f"dashboard-{ENV}.json"
check(path.exists() and json.loads(path.read_text())["api_version"] == fin.API_VERSION, "a build also writes the dashboard as JSON, with a version")
payload = fin.build_payload(ENV)
check(set(payload) >= {"txns", "accounts", "score", "forecast", "budgets", "goals", "savings_plan", "insights"}, "the payload has what the apps need")

# --- over HTTP: make an owner and sign in with a browser session ---
conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('setup_done', 'true')"); conn.commit(); sconn.commit()
O = {"Origin": "https://finances.example"}
FORM = {"Content-Type": "application/x-www-form-urlencoded"}
H = {**O, "Content-Type": "application/json"}
clock = [time.time() + 120]
real_sign_in = localauth.sign_in


def _sign_in(c, email, pw, code, now=None):  # each sign-in gets its own 30-second step, so codes aren't replays
    clock[0] += 60
    return real_sign_in(c, email, pw, code, now=clock[0])


localauth.sign_in = _sign_in
boot = localauth.bootstrap_code(sconn)
secret = localauth.invite_secret(boot)
c = TestClient(server.app, base_url="https://finances.example", follow_redirects=False)
ok = c.post("/auth/invite", data={"code": boot, "email": "ann@example.com", "name": "Ann", "password": "three random words here",
                                  "totp": localauth.totp(secret, int(time.time() // 30))}, headers={**O, **FORM})
check(ok.status_code == 200 and localauth.user_count(sconn) == 1, "an owner account exists")
good = c.post("/auth/login", data={"email": "ann@example.com", "password": "three random words here",
                                   "code": localauth.totp(secret, int(clock[0] // 30) + 2)}, headers={**O, **FORM})
check(good.status_code == 303, "signed in through the browser")
conn.close()
sess = c.get("/api/me")
check(sess.status_code == 200 and sess.json()["server"]["api_version"] == fin.API_VERSION, "/api/me works for a browser session")
CSRF = re.search(r'"csrf":\s*"([^"]+)"', c.get("/").text).group(1)
HB = {**H, "X-CSRF": CSRF}

# pairing is browser-only and CSRF-guarded
check(c.post("/api/devices/pair", json={}, headers=H).status_code == 403, "making a pairing code needs the CSRF token")
pair = c.post("/api/devices/pair", json={}, headers=HB)
check(pair.status_code == 200 and pair.json()["link"].startswith("rexbank://pair?"), "a signed-in person makes a pairing code")
check(pair.json()["scope"] == "write", "an owner's code needs no choice: the app can do everything an app is allowed to")
qr = pair.json()["qr"]
check(len(qr) >= 21 and all(len(r) == len(qr) and set(r) <= {"0", "1"} for r in qr), "the code comes with a square QR code to draw")
check(qr[0][:7] == "1111111" and qr[0][-7:] == "1111111" and qr[-1][:7] == "1111111", "the QR code has its three corner markers")
pw = pair.json()
rc = db.server(ENV)
rcode = apitokens.create_pairing(rc, user, "read")["code"]  # a look-only code (what a viewer's code is), made directly
rc.close()

anon = TestClient(server.app, base_url="https://finances.example", follow_redirects=False)  # no cookie: what an app is
check(anon.post("/api/pair", json={"code": "AAAA-BBBB-CCCC", "device": "x"}).status_code == 400, "a wrong code is refused")
red = anon.post("/api/pair", json={"code": rcode, "device": "Ann's iPhone"})
check(red.status_code == 200 and red.json()["token"].startswith("rbk_") and red.json()["scope"] == "read", "the app trades the code for a token")
tok = red.json()["token"]
red2 = anon.post("/api/pair", json={"code": pw["code"], "device": "Ann's Mac"})
wtok = red2.json()["token"]
check(red2.json()["scope"] == "write", "the owner's code gives an app that can also keep the Kakeibo plan")
check(anon.post("/api/pair", json={"code": rcode, "device": "x"}).status_code == 400, "the code can't be used twice")

A = {"Authorization": "Bearer " + tok}
W = {"Authorization": "Bearer " + wtok}
dash = anon.get("/api/dashboard", headers=A)
check(dash.status_code == 200 and dash.json()["api_version"] == fin.API_VERSION and len(dash.json()["txns"]) > 100, "a token reads the dashboard JSON")
check(dash.headers.get("etag") and "no-store" not in dash.headers.get("cache-control", ""), "the dashboard has an ETag and allows revalidation")
check(anon.get("/api/dashboard", headers={**A, "If-None-Match": dash.headers["etag"]}).status_code == 304, "an unchanged dashboard answers 304")
me = anon.get("/api/me", headers=A).json()
check(me["email"] == "ann@example.com" and me["scope"] == "read" and me["device"] == "Ann's iPhone", "/api/me says who and which device")
check(len(me["server"]["currency"]) == 3 and "-" in me["server"]["locale"], "/api/me tells an app the currency and locale to format money with")
help_ = anon.get("/api/help", headers=A).json()["sections"]
check(len(help_) > 10 and all(x["title"] and x["markdown"] for x in help_), "a token reads the Help page as sections")
check(not any("<" in x["markdown"] or "{{" in x["markdown"] or "Back to top" in x["markdown"] for x in help_),
      "the app's Help has no markup, no unfilled placeholders and no page-only links")
check(anon.get("/api/dashboard").status_code == 401, "no token and no cookie is refused")
check(anon.get("/api/dashboard", headers={"Authorization": "Bearer rbk_wrong"}).status_code == 401, "a wrong token is refused")
check(anon.get("/api/dashboard", headers={"Authorization": "Basic abc"}).status_code == 401, "other authorization schemes are not accepted")

# the gate: an app can do what the web pages do through /api, but never pages, /auth, or making pairing codes
for method, path in (("GET", "/"), ("GET", "/banks"), ("GET", "/users"), ("POST", "/api/devices/pair"), ("POST", "/auth/logout"),
                     ("POST", "/api/pair"), ("DELETE", "/api/dashboard"), ("PUT", "/api/goals/save")):
    r = anon.request(method, path, headers=W, json={} if method != "GET" else None)
    check(r.status_code == 403, f"a write token can't {method} {path}")
for method, path in (("GET", "/api/items"), ("GET", "/api/household"), ("GET", "/api/tidy"), ("GET", "/api/merchant-rules"),
                     ("GET", "/api/enablebanking"), ("GET", "/api/setup"), ("POST", "/api/goals/save"), ("POST", "/api/budgets/save"),
                     ("POST", "/api/household/profile"), ("POST", "/api/reminders"), ("POST", "/api/merchant-rules/save")):
    r = anon.request(method, path, headers=W, json={} if method != "GET" else None)
    check(r.status_code != 403 and r.status_code != 401, f"a write token can {method} {path} (full parity with the web)")
for method, path in (("POST", "/api/goals/save"), ("POST", "/api/household/profile"), ("POST", "/api/sync")):
    r = anon.request(method, path, headers=A, json={})
    check(r.status_code == 403 and "read-only" in r.json().get("error", ""), f"a read token can't {method} {path}")
check(anon.get("/api/household", headers=A).status_code == 200, "a read token can look at everything the web shows")

# F1: several Authorization headers can't be used to slip past the path list
for first, second in ((tok_pair := ("Bearer " + wtok, "Basic x")), ("Basic x", "Bearer " + wtok), ("Bearer " + wtok, "Bearer " + wtok)):
    hdrs = [("authorization", first), ("authorization", second)]
    for method, path in (("GET", "/api/users"), ("GET", "/api/sessions"), ("GET", "/users"), ("POST", "/api/sync"),
                         ("POST", "/api/users/invite"), ("GET", "/api/dashboard")):
        r = anon.request(method, path, headers=hdrs, json={} if method == "POST" else None)
        check(r.status_code == 400, f"two Authorization headers ({first[:6]}…, {second[:6]}…) on {method} {path} are refused")
check(anon.get("/api/dashboard", headers=[("authorization", "Bearer " + wtok)]).status_code == 200, "one header still works")
check(anon.get("/api/dashboard", headers={"Authorization": "bearer " + wtok}).status_code == 200, "the scheme name is case-insensitive")

# F1, second line of defence: even if the gate were skipped, current_user itself ignores a token outside its paths
from starlette.requests import Request  # noqa: E402
def fake_request(method, path, headers):
    return Request({"type": "http", "method": method, "path": path, "query_string": b"", "client": ("203.0.113.9", 1234),
                    "headers": [(k.encode(), v.encode()) for k, v in headers], "state": {}})
check(server.current_user(fake_request("GET", "/api/dashboard", [("authorization", "Bearer " + wtok)])) is not None, "current_user accepts a token on an allowed path")
for method, path in (("POST", "/api/devices/pair"), ("POST", "/auth/logout"), ("GET", "/users")):
    check(server.current_user(fake_request(method, path, [("authorization", "Bearer " + wtok)])) is None, f"current_user ignores a token on {method} {path}")
check(server.current_user(fake_request("GET", "/api/dashboard", [("authorization", "Bearer " + wtok), ("authorization", "Bearer " + wtok)])) is None,
      "current_user believes none of several headers")
try:
    server.bearer_token([(b"authorization", b"Bearer a"), (b"Authorization", b"Bearer b")]); ok = False
except server.AmbiguousAuth:
    ok = True
check(ok, "the header parser rejects several, whatever their capitalisation")

# scopes
body = {"month": "2026-12", "income": 4000, "save": 500}
check(anon.post("/api/kakeibo/plan", json=body, headers=A).status_code == 403, "a read token can't change the Kakeibo plan")
check(anon.post("/api/kakeibo/plan", json=body, headers=W).status_code != 403, "a write token may keep the Kakeibo plan (no CSRF needed)")
check(anon.get("/api/kakeibo", headers=A).status_code == 200, "a read token can look at Kakeibo")
check(anon.get("/api/savings-plan?amount=500", headers=A).status_code == 200, "a read token can use the savings what-if")

# the browser is unaffected: cookie + CSRF still required, and a cookie can't ride a bearer-only path
check(c.post("/api/kakeibo/plan", json=body, headers=H).status_code == 403, "browser writes still need the CSRF token")
check(c.get("/api/dashboard").status_code == 200, "the browser can read the dashboard JSON too")

# listing and revoking
lst = c.get("/api/tokens").json()["tokens"]
check({t["label"] for t in lst} == {"Ann's iPhone", "Ann's Mac"}, "the Banks page lists paired apps")
check(anon.get("/api/tokens", headers=A).status_code == 200, "an app can see its own entry")
tid = [t["id"] for t in lst if t["label"] == "Ann's Mac"][0]
check(c.post("/api/tokens/revoke", json={"id": tid}, headers=HB).json()["removed"] == 1, "removing an app works")
check(anon.get("/api/dashboard", headers=W).status_code == 401, "a removed app is signed out at once")
check(anon.post("/api/tokens/revoke-self", json={}, headers=A).json()["removed"] == 1, "an app can sign itself out")
check(anon.get("/api/dashboard", headers=A).status_code == 401, "…and its token stops working")
check(c.post("/api/tokens/revoke-self", json={}, headers=HB).status_code == 400, "a browser can't use the app sign-out")

# a viewer's token is never more than read, and removing a person ends their apps
conn = db.connect(ENV)
vcode = localauth.create_invite(sconn, "vi@example.com", "Vi", "viewer", "local:1", kind="join", household_id=1)
vu, _rec = localauth.redeem(sconn, vcode, None, None, "another long passphrase", localauth.totp(localauth.invite_secret(vcode), int(time.time() // 30)))
__import__("households").accept_invite("production", sconn, vu["sub"], vu["email"], vu["name"], vu["invite"])
vsub = f"local:{vu['id']}"
vp = apitokens.create_pairing(sconn, {"sub": vsub, "email": "vi@example.com", "name": "Vi"}, "write")  # a write code for a viewer
vt = apitokens.redeem(sconn, vp["code"], "Vi's phone")["token"]
conn.close()
V = {"Authorization": "Bearer " + vt}
check(anon.get("/api/me", headers=V).json()["scope"] == "read", "a viewer's token is read-only even if paired as write")
check(anon.post("/api/kakeibo/plan", json=body, headers=V).status_code == 403, "…so it can't change the plan")
check(anon.get("/api/dashboard", headers=V).status_code == 200, "…but can read the dashboard")
conn = db.connect(ENV)
localauth.delete_user(sconn, vu["id"])
conn.close()
check(anon.get("/api/dashboard", headers=V).status_code == 401, "removing a person signs their apps out at once")
conn = db.connect(ENV)
check(sconn.execute("SELECT COUNT(*) FROM api_tokens WHERE user_sub = ?", (vsub,)).fetchone()[0] == 0, "…and their token is deleted")
conn.close()

# too many wrong codes from one address are slowed down
server._ip_fails.clear()
bad = [anon.post("/api/pair", json={"code": "ZZZZ-ZZZZ-ZZZZ", "device": "x"}).status_code for _ in range(25)]
check(429 in bad, "many wrong codes from one address are blocked for a while")

# the sign-out-everyone command also ends apps
server._ip_fails.clear()
pc = c.post("/api/devices/pair", json={}, headers=HB).json()["code"]
t3 = anon.post("/api/pair", json={"code": pc, "device": "Third"}).json()["token"]
check(anon.get("/api/me", headers={"Authorization": "Bearer " + t3}).status_code == 200, "a third app is paired")
conn = db.connect(ENV)
apitokens.revoke_all(sconn, email="ann@example.com")
conn.close()
check(anon.get("/api/me", headers={"Authorization": "Bearer " + t3}).status_code == 401, "ending everyone's access ends apps too")

print("All checks passed." if not failed else f"{failed} check(s) failed.")
sys.exit(1 if failed else 0)
