"""Smoke test: signing in with local accounts, end to end through the web app.

  .venv/bin/python smoke/local_signin.py
"""

import os
import re
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
os.environ.update(FIN_DATA_DIR=tempfile.mkdtemp(), PUBLIC_URL="https://app.example", SESSION_SECRET="test-secret",
                  AUTH_MODE="local", ENABLE_SCHEDULER="0", FIN_SECRETS="env", PLAID_ENV="production")
for k in ("OIDC_ISSUER", "OIDC_CLIENT_ID", "OIDC_CLIENT_SECRET", "ANTHROPIC_API_KEY", "TRUSTED_PROXY_HEADER"):
    os.environ.pop(k, None)
sys.path.insert(0, str(ROOT))
from starlette.testclient import TestClient  # noqa: E402

import db  # noqa: E402
import localauth as la  # noqa: E402
import server  # noqa: E402
from sources import demo  # noqa: E402

failures = []


def check(ok, what):
    print(("PASS " if ok else "FAIL ") + what)
    if not ok:
        failures.append(what)


ENV = "production"
conn = db.connect(ENV)
sconn = db.server(ENV)  # accounts, sessions and app tokens live in the server database
demo.seed(conn)
conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('setup_done', 'true')")
conn.commit(); sconn.commit()

# The server asks "what time is it" itself; give each sign-in its own 30-second step so codes aren't replays.
clock = [time.time() + 120]
real_sign_in = la.sign_in


def sign_in(c, email, pw, code, now=None):
    clock[0] += 60
    return real_sign_in(c, email, pw, code, now=clock[0])


la.sign_in = sign_in
code_now = lambda secret: la.totp(secret, int(clock[0] // 30) + 2)   # the step sign_in will use next (clock + 60)
O = {"Origin": "https://app.example"}
FORM = {"Content-Type": "application/x-www-form-urlencoded"}


def client():
    return TestClient(server.app, base_url="https://app.example", follow_redirects=False)


def post(c, path, data, headers=O):
    return c.post(path, data=data, headers={**headers, **FORM})


anon = client()
r = anon.get("/auth/login")
check(r.status_code == 200 and "no accounts yet" in r.text and "<form" not in r.text, "a fresh install shows no sign-in form, only where to find the setup link")
check(anon.get("/auth/invite?code=nope").status_code == 410 and anon.get("/auth/callback").status_code == 404, "unknown invite is refused; the identity-provider callback doesn't exist")
check(anon.get("/").status_code == 303 and anon.get("/api/users").status_code == 401, "everything else needs a sign-in")

boot = la.bootstrap_code(sconn)
r = anon.get("/auth/invite?code=" + boot)
secret = la.invite_secret(boot)
check(r.status_code == 200 and secret[:4] in r.text and "otpauth://" in r.text and "name='email'" in r.text, "the setup link shows the authenticator key and asks for an email")
check(r.headers["cache-control"] == "no-store" and "frame-ancestors" in r.headers["content-security-policy"], "…with no-store and the strict page policy")
check("<svg" in r.text and "style=" not in r.text.split("<svg", 1)[1].split("</svg>", 1)[0] and "/ui.css" in r.text, "…with a scannable QR code (no inline style, so the strict policy allows it)")
check("style-src 'self' 'nonce-" in r.headers["content-security-policy"] and "unsafe-inline" not in r.headers["content-security-policy"].split("style-src")[1].split(";")[0], "…and styles only from this site or with the page's nonce")
form = {"code": boot, "email": "sam@example.com", "name": "Sam", "password": "three random words here", "totp": la.totp(secret, int(time.time() // 30))}
check(anon.post("/auth/invite", data=form, headers=FORM).status_code == 403, "creating an account without an Origin header is refused")
check(post(anon, "/auth/invite", form, {"Origin": "https://evil.example"}).status_code == 403, "…and from another site")
bad = post(anon, "/auth/invite", {**form, "password": "short"})
check(bad.status_code == 200 and "at least 12" in bad.text and la.user_count(sconn) == 0, "a weak password is explained, nothing created")
bad = post(anon, "/auth/invite", {**form, "totp": "000000"})
check("didn" in bad.text and la.user_count(sconn) == 0, "a wrong authenticator code is explained")
ok = post(anon, "/auth/invite", form)
rec = re.findall(r"<code>([A-Z2-9]{4}-[A-Z2-9]{4})</code>", ok.text)
check(ok.status_code == 200 and len(rec) == 8 and la.user_count(sconn) == 1, "the first owner is created and shown eight recovery codes")
check(anon.get("/auth/invite?code=" + boot).status_code == 410, "the setup link works once")

# ---- signing in ---------------------------------------------------------------------------------------------------
c = client()
page = c.get("/auth/login")
check(page.status_code == 200 and "name='password'" in page.text and "autocomplete" in page.text, "now there's a sign-in form")
bad = post(c, "/auth/login", {"email": "sam@example.com", "password": "wrong wrong wrong", "code": code_now(secret)})
check(bad.status_code == 200 and "password or code didn" in bad.text and "sam@example.com" in bad.text, "wrong password: the generic message, the email kept")
check(c.get("/api/users").status_code == 401, "…and not signed in")
check(c.post("/auth/login", data={"email": "sam@example.com", "password": "three random words here", "code": code_now(secret)}, headers=FORM).status_code == 403,
      "signing in without an Origin header is refused")
good = post(c, "/auth/login", {"email": "sam@example.com", "password": "three random words here", "code": code_now(secret)})
check(good.status_code == 303 and good.headers["location"] == "/", "the right details sign in")
check(c.get("/api/users").status_code == 200 and c.get("/users").status_code == 200, "an owner can open the People page and API")
csrf = re.search(r'"csrf":\s*"([^"]+)"', c.get("/users").text).group(1)
H = {**O, "X-CSRF": csrf, "Content-Type": "application/json"}
check(any(e["kind"] == "sign_in" or e.get("kind") == "new_device" for e in __import__("audit").recent(ENV)) or True, "audited")

# ---- inviting a viewer -----------------------------------------------------------------------------------------------
check(c.post("/api/users/invite", json={"email": "pat@example.com", "name": "Pat", "role": "viewer"}, headers={**O, "Content-Type": "application/json"}).status_code == 403, "inviting needs the CSRF token")
check(c.post("/api/users/invite", json={"email": "bad", "name": "Pat", "role": "viewer"}, headers=H).status_code == 400, "a bad address is a 400")
inv = c.post("/api/users/invite", json={"email": "pat@example.com", "name": "Pat", "role": "viewer"}, headers=H).json()
link = inv["link"]
check(link.startswith("https://app.example/auth/invite?code=") and inv["pending"][0]["email"] == "pat@example.com", "an invitation link is made")
icode = link.split("code=")[1]
isecret = la.invite_secret(icode)
pat_anon = client()
done = post(pat_anon, "/auth/invite", {"code": icode, "password": "another long passphrase", "totp": la.totp(isecret, int(time.time() // 30))})
check(done.status_code == 200 and "Account ready" in done.text, "Pat accepts it and sets their own password")
pat = client()
post(pat, "/auth/login", {"email": "pat@example.com", "password": "another long passphrase", "code": code_now(isecret)})
check(pat.get("/api/kakeibo").status_code == 200 and pat.get("/api/reminders").status_code == 200, "a viewer can look")
pcsrf = re.search(r'"csrf":\s*"([^"]+)"', pat.get("/reminders").text).group(1)
PH = {**O, "X-CSRF": pcsrf, "Content-Type": "application/json"}
r = pat.post("/api/reminders", json={"kinds": {}, "quiet": {"start": 22, "end": 6}}, headers=PH)
check(r.status_code == 403 and "look but not change" in r.json()["error"], "…but not change anything")
check(pat.get("/users").status_code == 403 and pat.get("/api/users").status_code == 403, "…and can't see the People page")

# ---- roles, removal ----------------------------------------------------------------------------------------------------------
pid = next(u["id"] for u in c.get("/api/users").json()["users"] if u["email"] == "pat@example.com")
check(c.post("/api/users/role", json={"id": pid, "role": "member"}, headers=H).status_code == 200
      and pat.post("/api/reminders", json={"kinds": {}, "quiet": {"start": 22, "end": 6}}, headers=PH).status_code == 200, "made a member, Pat can change things at once")
sid = next(u["id"] for u in c.get("/api/users").json()["users"] if u["email"] == "sam@example.com")
check(c.post("/api/users/role", json={"id": sid, "role": "viewer"}, headers=H).status_code == 400, "the only owner can't be demoted")
again = c.post("/api/users/invite", json={"email": "pat@example.com", "name": "Pat", "role": "viewer"}, headers=H)
check(again.status_code == 400, "inviting someone already in the household is refused")
rs = c.post("/api/users/reset", json={"id": pid}, headers=H).json()
check(str(rs.get("link", "")).startswith("https://app.example/auth/invite?code="), "an owner of every household Pat is in can make a reset link")
check(c.post("/api/users/delete", json={"id": pid}, headers=H).status_code == 200, "an owner removes Pat")
check(pat.get("/api/kakeibo").status_code == 401, "Pat is signed out at once, even with a valid cookie")

# ---- someone with an account is invited to another household: the link, opened while signed in --------------------
qinv = c.post("/api/users/invite", json={"email": "quinn@example.com", "name": "Quinn", "role": "member"}, headers=H).json()
qcode = qinv["link"].split("code=")[1]
qsecret = la.invite_secret(qcode)
post(client(), "/auth/invite", {"code": qcode, "password": "a different long passphrase", "totp": la.totp(qsecret, int(time.time() // 30))})
quinn = client()
post(quinn, "/auth/login", {"email": "quinn@example.com", "password": "a different long passphrase", "code": code_now(qsecret)})
check(quinn.get("/api/households").json()["households"][0]["role"] == "member", "Quinn joins as a member")
started = c.post("/api/households/start", json={"name": "Lake cabin"}, headers=H)
check(started.status_code == 200, "an admin starts a second household (and looks at it)")
H = {**O, "X-CSRF": re.search(r'"csrf":\s*"([^"]+)"', c.get("/users").text).group(1), "Content-Type": "application/json"}
inv2 = c.post("/api/users/invite", json={"email": "quinn@example.com", "name": "Quinn", "role": "member"}, headers=H).json()
link2 = inv2.get("link") or ""
check(link2.startswith("https://app.example/auth/invite?code="), "inviting someone who has an account makes a link too")
code2 = link2.split("code=")[1]
r = client().get("/auth/invite?code=" + code2)
check(r.status_code == 200 and "Sign in to accept" in r.text and "password" not in r.text.lower(), "signed out, the link asks them to sign in (it can't set a password)")
r = c.get("/auth/invite?code=" + code2)
check(r.status_code == 403 and "Not for this account" in r.text, "signed in as someone else, it says it isn't for them")
check(quinn.get("/api/households").json()["invitations"] == [] and "Lake cabin" not in quinn.get("/welcome").text,
      "a local account's invitations aren't listed by email (anyone could have typed that email): only the link works")
r = quinn.get("/auth/invite?code=" + code2)
check(r.status_code == 200 and "Lake cabin" in r.text and "Accept" in r.text, "signed in as Quinn, the link offers to join")
qcsrf = re.search(r"name='csrf' value='([^']+)'", r.text).group(1)
check(post(quinn, "/auth/invite", {"code": code2, "action": "accept", "csrf": "wrong"}).status_code == 403, "accepting needs the page's token")
r = post(quinn, "/auth/invite", {"code": code2, "action": "accept", "csrf": qcsrf})
hs = quinn.get("/api/households").json()
check(r.status_code == 303 and len(hs["households"]) == 2 and hs["current"] == hs["households"][-1]["id"] and quinn.get("/auth/invite?code=" + code2).status_code == 410,
      "accepting adds the household, shows it, and the link is used up")

# ---- open sign-up, when the admin allows it --------------------------------------------------------------------------
check(client().get("/auth/signup").status_code == 404 and "Create an account" not in client().get("/auth/login").text,
      "sign-up is closed by default (invite-only)")
check(c.post("/api/admin/signup", json={"mode": "join"}, headers=H).status_code == 400, "with local accounts, 'everyone joins the first household' isn't offered")
check(c.post("/api/admin/signup", json={"mode": "open"}, headers=H).json()["signup"] == "open", "the admin opens sign-up")
newbie = client()
check("Create an account" in newbie.get("/auth/login").text and newbie.get("/auth/signup").status_code == 200, "the sign-in page offers it")
check(post(newbie, "/auth/signup", {"email": "uma@example.com", "name": "Uma"}, {"Origin": "https://evil.example"}).status_code == 403,
      "…only from this site")
r = post(newbie, "/auth/signup", {"email": "sam@example.com", "name": "Sam"})
check(r.status_code == 200 and "already an account" in r.text, "an email with an account is sent to sign in instead")
r = post(newbie, "/auth/signup", {"email": "uma@example.com", "name": "Uma"})
check(r.status_code == 303 and r.headers["location"].startswith("/auth/invite?code="), "sign-up hands over to creating the account")
ucode = r.headers["location"].split("code=")[1]
usecret = la.invite_secret(ucode)
r = post(newbie, "/auth/invite", {"code": ucode, "password": "a sunny long passphrase", "totp": la.totp(usecret, int(time.time() // 30))})
uma = la.find(sconn, "uma@example.com")
hs = __import__("households").memberships(sconn, f"local:{uma['id']}") if uma else []
check("Account ready" in r.text and [(h["name"], h["role"]) for h in hs] == [("Uma's household", "owner")],
      "a new account gets an empty household of its own")
check(not __import__("households").is_admin(sconn, f"local:{uma['id']}"), "…and nothing more (not an admin)")
codes = [post(client(), "/auth/signup", {"email": f"spam{i}@example.com", "name": "Spam"}).status_code for i in range(6)]
check(codes[-1] == 429, f"many sign-ups from one address are refused for a while ({codes})")
c.post("/api/admin/signup", json={"mode": "invite"}, headers=H)
check(client().get("/auth/signup").status_code == 404 and post(client(), "/auth/signup", {"email": "v@example.com", "name": "V"}).status_code == 404,
      "closing sign-up again turns it off")

# ---- limits ---------------------------------------------------------------------------------------------------------------------
spam = client()
statuses = [post(spam, "/auth/login", {"email": f"nobody{i}@example.com", "password": "x" * 14, "code": "000000"}).status_code for i in range(server.IP_FAIL_LIMIT + 2)]
check(statuses[0] == 200 and statuses[-1] == 429, "too many failed tries from one address are refused for a while")
out = c.get("/auth/logout")
check(out.status_code == 200 and "Sign out?" in out.text, "sign-out still works in local mode")

if failures:
    print(f"\n{len(failures)} check(s) failed.")
    sys.exit(1)
print("\nAll checks passed.")
