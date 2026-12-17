"""Smoke test: several households on one server stay apart.

  FIN_DATA_DIR=$(mktemp -d) .venv/bin/python smoke/households.py

Two households, each with a marker in its bank data, its security log and its people. Someone in one household
reads every GET endpoint under /api and never sees the other's marker; switching to a household you're not in is
refused; an app token follows X-Household only into households its person is in; scheduled jobs run per household
and one failing doesn't stop the others; sign-in settles newcomers by the sign-up mode; and an Enable Banking
return finds the household it was started in. Runs the app in-process with fake settings; no network.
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
for k in ("ANTHROPIC_API_KEY", "ADMIN_EMAILS", "AUTH_MODE"):
    os.environ.pop(k, None)
sys.path.insert(0, str(ROOT))
import itsdangerous  # noqa: E402
from starlette.routing import Route  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

import apitokens  # noqa: E402
import audit  # noqa: E402
import db  # noqa: E402
import fin  # noqa: E402
import households  # noqa: E402
import jobs  # noqa: E402
import server  # noqa: E402
import settings  # noqa: E402
import websessions  # noqa: E402

ENV = "production"
failures = []


def check(ok: bool, what: str) -> None:
    print(("PASS " if ok else "FAIL ") + what)
    if not ok:
        failures.append(what)


ALEX = {"sub": "alex", "email": "alex@example.com", "name": "Alex"}
BLAIR = {"sub": "blair", "email": "blair@example.com", "name": "Blair"}
CASEY = {"sub": "casey", "email": "casey@example.com", "name": "Casey"}   # in both: owner of 1, viewer of 2

sconn = db.server(ENV)   # a fresh install: household 1
H1 = households.ids(ENV)[0]
H2 = households.create(ENV, "Blair's household", owner_sub="blair")
for u in (ALEX, BLAIR, CASEY):
    households.ensure_user(sconn, u["sub"], u["email"], u["name"])
households.add_member(sconn, "alex", H1, "owner")
households.add_member(sconn, "casey", H1, "owner")
households.add_member(sconn, "casey", H2, "viewer")
check(households.ids(ENV) == [H1, H2] and db.household_dir(ENV, H1) != db.household_dir(ENV, H2), "two households, two folders")


def fill(hid: int, marker: str) -> None:
    with db.use_household(hid):
        conn = db.connect(ENV)
        with conn:
            settings.put(conn, setup_done=True)
            conn.execute("INSERT INTO items (item_id, institution_name) VALUES ('i1', ?)", (f"{marker} Bank",))
            conn.execute("INSERT INTO accounts (account_id, item_id, name, type, subtype, balance_current) "
                         "VALUES ('a1', 'i1', ?, 'depository', 'checking', 1234)", (f"{marker} Checking",))
            conn.execute("""INSERT INTO transactions (transaction_id, account_id, date, name, merchant_name, amount, pending,
                            category_primary, category_detailed, raw) VALUES ('t1', 'a1', '2026-12-01', ?, ?, 42, 0,
                            'GENERAL_MERCHANDISE', 'GENERAL_MERCHANDISE_OTHER_GENERAL_MERCHANDISE', '{}')""",
                         (f"{marker} STORE", f"{marker} Store"))
        conn.close()
        audit.record(ENV, "bank_linked", f"{marker.lower()}@example.com", detail=f"{marker} log entry")
        fin.build_dashboard(ENV)


fill(H1, "MARKERONE")
fill(H2, "MARKERTWO")
check("MARKERONE" not in (db.household_dir(ENV, H2) / f"dashboard-{ENV}.html").read_text(), "each household's dashboard is built from its own data")
raw2 = (db.household_dir(ENV, H2) / f"finances-{ENV}.db").read_bytes()
check(b"MARKERONE" not in raw2 and (b"MARKERTWO" in raw2 or bool(db.db_key())),   # (encrypted: neither shows)
      "the second household's database file holds only its own data")
srv_tables = {r[0] for r in sconn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
check(not srv_tables & {"items", "accounts", "transactions", "settings"}, "the server database has no bank tables")


def client_for(user: dict, hid: int | None) -> tuple[TestClient, str]:
    sid = websessions.create(ENV, user, "test", "127.0.0.1", household_id=hid)
    c = TestClient(server.app, base_url="https://finances.example")
    c.cookies.set("rexbank_session", itsdangerous.TimestampSigner("test-secret").sign(
        base64.b64encode(json.dumps({"sid": sid}).encode())).decode())
    return c, websessions.get(ENV, sid)["csrf"]


alex, alex_csrf = client_for(ALEX, H1)
blair, blair_csrf = client_for(BLAIR, H2)
casey, casey_csrf = client_for(CASEY, H1)
O = {"Origin": "https://finances.example"}

# --- every GET under /api, from each side ----------------------------------------------------------------------
gets = sorted({r.path for r in server.app.routes if isinstance(r, Route) and r.path.startswith("/api/")
               and "{" not in r.path and "GET" in (r.methods or ())})
check(len(gets) > 15, f"found the read endpoints ({len(gets)})")
leaks = []
for path in gets:
    for who, c, other in (("Alex", alex, "MARKERTWO"), ("Blair", blair, "MARKERONE")):
        r = c.get(path)
        if other in r.text or (who == "Alex" and "blair@example.com" in r.text) or (who == "Blair" and "alex@example.com" in r.text):
            leaks.append(f"{who} {path}")
check(not leaks, f"no read endpoint shows the other household's data or people ({leaks[:5]})")
check("MARKERONE" in alex.get("/api/dashboard").text and "MARKERTWO" in blair.get("/api/dashboard").text, "each sees their own")
check("MARKERONE" in alex.get("/").text and "MARKERTWO" not in alex.get("/").text, "the dashboard page too")
ev = alex.get("/api/security-events").text
check("MARKERONE log" in ev and "MARKERTWO log" not in ev, "the security log shows only this household's events")

# --- switching ----------------------------------------------------------------------------------------------------
H = lambda csrf: {**O, "X-CSRF": csrf, "Content-Type": "application/json"}
r = alex.post("/api/households/switch", json={"id": H2}, headers=H(alex_csrf))
check(r.status_code == 403 and "MARKERTWO" not in alex.get("/api/dashboard").text, "switching to a household you're not in is refused")
check(alex.post("/api/households/switch", json={"id": H1}, headers=O).status_code == 403, "switching needs the CSRF token")
hv = casey.get("/api/households").json()
check({h["id"] for h in hv["households"]} == {H1, H2} and hv["current"] == H1, "someone in two households sees both")
r = casey.post("/api/households/switch", json={"id": H2}, headers=H(casey_csrf))
check(r.status_code == 200 and "MARKERTWO" in casey.get("/api/dashboard").text and "MARKERONE" not in casey.get("/api/dashboard").text,
      "…and switching shows the other one")
r = casey.post("/api/budgets/save", json={"category": "Food", "amount": 100}, headers=H(casey_csrf))
check(r.status_code == 403, "the role is the one in the household you're looking at (a viewer there can't change things)")
casey.post("/api/households/switch", json={"id": H1}, headers=H(casey_csrf))
check(casey.post("/api/budgets/save", json={"category": "Food", "amount": 100}, headers=H(casey_csrf)).status_code != 403,
      "…while as an owner in their other household the same request gets past the role check")
check(households.user(sconn, "casey")["last_household"] == H1, "the last household looked at is remembered")

# --- a page's token is for the household it shows -----------------------------------------------------------------
import re  # noqa: E402
page_token = lambda c: re.search(r'"csrf":\s*"([^"]+)"', c.get("/").text).group(1)
blob = lambda c: json.loads(re.search(r"const SESSION = (\{.*?\});", c.get("/").text).group(1))
b = blob(casey)
check(b["household"]["id"] == H1 and [h["id"] for h in b["households"]] == [H1, H2] and len(blob(alex)["households"]) == 1,
      "the page knows its household and the others to switch to (someone in one household gets no list)")
check(page_token(casey) != casey_csrf, "the page's token isn't the session's own")
casey.post("/api/households/switch", json={"id": H2}, headers=H(page_token(casey)))
old = page_token(casey)                       # a tab showing household 2
casey.post("/api/households/switch", json={"id": H1}, headers=H(old))   # switched back to 1 in another tab
r = casey.post("/api/kakeibo/plan", json={"month": "2026-12", "income": 1}, headers=H(old))
check(r.status_code == 409 and r.json().get("reload"), "after a switch, a change from a tab still showing the old household is refused: reload")
new = page_token(casey)
r = casey.post("/api/kakeibo/plan", json={"month": "2026-12", "income": 1}, headers=H(new))
check(new != old and r.status_code not in (403, 409), f"the reloaded page's token works ({r.status_code})")
r = casey.post("/auth/logout", data={"csrf": old}, headers={**O, "Content-Type": "application/x-www-form-urlencoded"})
check(r.status_code in (200, 303) and casey.get("/api/me").status_code == 401, "signing out works from a page showing any of your households")
casey, casey_csrf = client_for(CASEY, H1)

# --- app tokens -----------------------------------------------------------------------------------------------------
def token(user: dict, hid: int, scope: str = "write") -> dict:
    return {"Authorization": "Bearer " + apitokens.redeem(sconn, apitokens.create_pairing(sconn, user, scope, household_id=hid)["code"], "phone")["token"]}


app = TestClient(server.app, base_url="https://finances.example")
ct = token(CASEY, H1)
check("MARKERONE" in app.get("/api/dashboard", headers=ct).text, "an app with no X-Household shows the household it was paired in")
two = app.get("/api/dashboard", headers={**ct, "X-Household": str(H2)})
check(two.status_code == 200 and "MARKERTWO" in two.text, "X-Household picks another of the person's households")
check(app.post("/api/budgets/save", json={"category": "Food", "amount": 1}, headers={**ct, "X-Household": str(H2)}).status_code == 403,
      "the app has the person's role there (viewer: look only)")
at = token(ALEX, H1)
r = app.get("/api/dashboard", headers={**at, "X-Household": str(H2)})
check(r.status_code == 403 and "MARKERTWO" not in r.text, "X-Household for a household the person isn't in is refused")
r = app.get("/api/dashboard", headers={**at, "X-Household": "nonsense"})
check(r.status_code == 403 and "MARKER" not in r.text, "a malformed X-Household is refused, not ignored")
me = app.get("/api/me", headers=ct).json()
check(me.get("household", {}).get("id") == H1 if isinstance(me.get("household"), dict) else me.get("household") == H1,
      "the app is told which household it is looking at")

# --- jobs -------------------------------------------------------------------------------------------------------------
seen = []


def flaky():
    hid = db.current_household()
    seen.append(hid)
    if hid == H1:
        raise RuntimeError("household one broke")


jobs.every_household(flaky)()
check(seen == [H1, H2], "a scheduled job runs once in each household, and one failing doesn't stop the next")
with db.use_household(H2):
    jobs.state()["log"].append("only two")
with db.use_household(H1):
    check("only two" not in jobs.state()["log"], "each household has its own job status")

# --- sign-in settles newcomers by the sign-up mode -------------------------------------------------------------
check(households.signup_mode(sconn) == "invite", "a new install is invite-only")
dana = {"sub": "dana", "email": "dana@example.com", "name": "Dana"}
check(server._settle(dana, provider=True, email_verified=True) is None and not households.memberships(sconn, "dana"),
      "invite-only: someone the provider lets in but nobody invited gets no household")
dc, _ = client_for(dana, None)
r = dc.get("/api/dashboard")
check(r.status_code == 403 and r.json().get("no_household"), "…their API calls say so")
w = dc.get("/", follow_redirects=False)
check(w.status_code in (302, 303) and w.headers["location"].endswith("/welcome") and dc.get("/welcome").status_code == 200,
      "…and the pages send them to the welcome page")
households.invite(ENV, sconn, "erin@example.com", "Erin", "join", H2, "member", "blair")
erin = {"sub": "erin", "email": "Erin@Example.com", "name": "Erin"}
check(server._settle({**erin, "sub": "erin-fake"}, provider=True, email_verified=False) is None,
      "an invitation isn't accepted for an email the provider hasn't verified")
check(server._settle(erin, provider=True, email_verified=True) == H2 and households.role_of(sconn, "erin", H2) == "member",
      "an invitation by email waits for that person's sign-in")
households.set_signup_mode(sconn, "open")
fay = {"sub": "fay", "email": "fay@example.com", "name": "Fay Example"}
hf = server._settle(fay, provider=True, email_verified=True)
check(hf not in (None, H1, H2) and households.role_of(sconn, "fay", hf) == "owner" and households.get(sconn, hf)["name"] == "Fay's household",
      "open: a newcomer gets a fresh household of their own")
with db.use_household(hf):
    c = db.connect(ENV)
    check(c.execute("SELECT COUNT(*) FROM transactions").fetchone()[0] == 0, "…with nothing in it")
    c.close()
households.set_signup_mode(sconn, "invite")
os.environ["ADMIN_EMAILS"] = "gale@example.com"
households.ensure_user(sconn, "local:77", "gale@example.com", "Gale")   # a local account: its email is only what was typed
check(not households.is_admin(sconn, "local:77"), "ADMIN_EMAILS doesn't make an admin of an email nobody vouches for")
server._settle({"sub": "gale", "email": "gale@example.com", "name": "Gale"}, provider=True, email_verified=True)
check(households.is_admin(sconn, "gale"), "…and does when the identity provider vouches for it")
os.environ.pop("ADMIN_EMAILS")

# --- Enable Banking returns find their household --------------------------------------------------------------
households.route_add(sconn, "eb", "state-two", H2)
with db.use_household(H2):
    c = db.connect(ENV)
    with c:
        c.execute("INSERT INTO eb_pending (state, bank, country, app) VALUES ('state-two', 'Alpha Bank', 'FI', 1)")
    c.close()
r = TestClient(server.app, base_url="https://finances.example").get("/bank/callback?code=c&state=state-two", follow_redirects=False)
check(r.status_code == 303 and r.headers["location"].startswith("rexbank://bank-done"),
      "the bank's return (no sign-in) finds the household the authorization was started in")
r = alex.get("/bank/callback?code=c&state=state-two", follow_redirects=False)
check(r.status_code == 303 and "rexbank://" in r.headers["location"], "(an app's authorization goes back to the app)")
with db.use_household(H2):
    c = db.connect(ENV)
    with c:
        c.execute("UPDATE eb_pending SET app = 0")
    c.close()
r = alex.get("/bank/callback?code=c&state=state-two", follow_redirects=False)
check(r.status_code == 303 and r.headers["location"].endswith("eb=error"), "someone outside that household can't finish it")

# --- the admin page: names, people, sizes and costs, never money ----------------------------------------------------
households.set_admin(sconn, "alex", True)
alex, alex_csrf = client_for(ALEX, H1)
AH = H(alex_csrf)
v = alex.get("/api/admin")
check(v.status_code == 200 and {h["name"] for h in v.json()["households"]} >= {"Household", "Blair's household"}
      and "MARKERONE" not in v.text and "MARKERTWO" not in v.text, "an admin sees every household and its people, but no money data")
check(alex.get("/admin").status_code == 200 and blair.get("/api/admin").status_code == 403 and blair.get("/admin").status_code == 403,
      "only admins open it")
check(app.get("/api/admin", headers=token(ALEX, H1)).status_code == 403, "…and not from an app")
check(alex.post("/api/admin/signup", json={"mode": "open"}, headers=O).status_code == 403, "admin changes need the CSRF token")
check(alex.post("/api/admin/signup", json={"mode": "bogus"}, headers=AH).status_code == 400
      and alex.post("/api/admin/signup", json={"mode": "open"}, headers=AH).json()["signup"] == "open", "the sign-up mode is set from it")
alex.post("/api/admin/signup", json={"mode": "invite"}, headers=AH)
r = alex.post("/api/admin/households/create", json={"email": "hana@example.com", "person": "Hana"}, headers=AH).json()
hh = next(h for h in r["households"] if h["id"] == r["created"])
check(hh["name"] == "Hana's household" and hh["people"] == [] and hh["pending"] == ["hana@example.com"] and r.get("link") is None,
      "an admin starts a household for an email (with a sign-in service, it waits for them)")
check(server._settle({"sub": "hana", "email": "hana@example.com", "name": "Hana"}, provider=True, email_verified=True) == hh["id"]
      and households.role_of(sconn, "hana", hh["id"]) == "owner", "…and they own it when they sign in")
r = alex.post("/api/admin/households/delete", json={"id": hh["id"], "confirm": "wrong"}, headers=AH)
check(r.status_code == 400 and households.get(sconn, hh["id"]), "deleting needs the household's name typed")
alex.post("/api/admin/households/rename", json={"id": hh["id"], "name": "Hana and Ivo"}, headers=AH)
r = alex.post("/api/admin/households/delete", json={"id": hh["id"], "confirm": "Hana and Ivo"}, headers=AH)
check(r.status_code == 200 and not households.get(sconn, hh["id"]), "renamed, then deleted with its name")
r = alex.post("/api/admin/person", json={"id": "alex", "action": "not_admin"}, headers=AH)
check(r.status_code == 400 and households.is_admin(sconn, "alex"), "an admin can't remove their own admin role by mistake")
r = alex.post("/api/admin/person", json={"id": "blair", "action": "remove"}, headers=AH)
check(r.status_code == 400 and "only owner" in r.json()["error"], "someone who is a household's only owner can't be removed")
r = alex.post("/api/admin/person", json={"id": "erin", "action": "remove"}, headers=AH)
check(r.status_code == 200 and households.user(sconn, "erin") is None and not households.memberships(sconn, "erin"), "anyone else can be")

ev = alex.get("/api/security-events").json()["events"]
check(not any(e["kind"] in ("household_created", "household_deleted", "person_removed") for e in ev)
      and "hana@example.com" not in json.dumps(ev),
      "what an admin does about other households isn't shown on the admin's own household's Banks page")
check({"household_created", "household_deleted", "person_removed"} <= {e["kind"] for e in alex.get("/api/admin").json()["events"]},
      "…it's on the admin page")

# --- paid services: the admin picks who may use the server's keys ---------------------------------------------------
os.environ.update(PLAID_CLIENT_ID="x", PLAID_SECRET_PRODUCTION="x")
alex.post("/api/admin/access", json={"service": "plaid", "value": [H1]}, headers=AH)
check(households.may_use(ENV, "plaid", H1) and not households.may_use(ENV, "plaid", H2), "a paid service can be limited to chosen households")
r = blair.post("/api/link_token", json={}, headers=H(blair_csrf))
check(r.status_code == 403 and "isn't offered" in r.json()["error"], "…and a household left out can't link a bank through it")
with db.use_household(H2):
    check(not server._plaid_ready(), "…nor is it offered on its pages")
alex.post("/api/admin/access", json={"service": "plaid", "value": "all"}, headers=AH)
check(households.may_use(ENV, "plaid", H2), "back to every household")

# --- AI spending: each household's own limit, and one for the whole server -------------------------------------
import chat  # noqa: E402
import chat_router  # noqa: E402
os.environ["AI_SERVER_MONTHLY_BUDGET"] = "1"
households.note_ai_spend(ENV, 0.75, H2)
with db.use_household(H1):
    c = chat.connect()
    c.execute("INSERT INTO ai_usage (purpose, model, usage, cost_usd) VALUES ('test', 'x', '{}', 0.5)")
    c.commit()
    st = chat_router.budget_status(c)
    c.close()
check(st["exhausted"] and st["limit"] == "server" and "whole server" in chat_router.budget_message(st),
      "the server's limit counts every household's spending")
check(households.ai_spend_by_household(sconn) == {H1: 0.5, H2: 0.75}, "the admin page sees each household's AI cost")
os.environ.pop("AI_SERVER_MONTHLY_BUDGET")

# --- alerts go only to the household's own topic --------------------------------------------------------------------
import notify  # noqa: E402
import socket  # noqa: E402
os.environ.update(NTFY_URL="https://ntfy.example.com", NTFY_TOPIC="server-topic",
                  TOKEN_ENCRYPTION_KEY=__import__("cryptography.fernet", fromlist=["Fernet"]).Fernet.generate_key().decode())
real_resolve = socket.getaddrinfo
socket.getaddrinfo = lambda host, *a, **k: [(2, 1, 6, "", ("10.0.0.5" if host.endswith(".internal") else "93.184.216.34", 443))]
sent = []
notify._post = lambda ch, title, *a, **k: sent.append((ch["topic"], title))
r = blair.post("/api/reminders/channel", json={"url": "https://ntfy.internal", "topic": "blair-alerts"}, headers=H(blair_csrf))
check(r.status_code == 400 and "private network" in r.json()["error"], "an owner can't point alerts at a private address")
check(blair.post("/api/reminders/channel", json={"url": "http://ntfy.example.com", "topic": "x"}, headers=H(blair_csrf)).status_code == 400,
      "…or at a plain http one")
r = blair.post("/api/reminders/channel", json={"url": "https://ntfy.example.org", "topic": "blair-alerts", "token": "tk_secret"}, headers=H(blair_csrf))
check(r.status_code == 200 and r.json()["channel"] == "household" and r.json()["own"]["token"] is True and "tk_secret" not in r.text,
      "an owner sets the household's own topic (the token is kept, never shown)")
with db.use_household(H2):
    notify.send("for two", "m")
with db.use_household(H1):
    notify.send("for one", "m")
notify.send("for the server", "m")
check([x for x in sent if x[1].startswith("for ")] == [("blair-alerts", "for two"), ("server-topic", "for the server")]
      and ("blair-alerts", "RexBank: Where alerts go changed") in sent,
      f"a household's alerts (and the note that they moved) go to its own topic; one without a topic gets none on a shared "
      f"server; the server's go to the server's ({sent})")
check(alex.get("/api/reminders").json()["channel"] == "none", "…and its Reminders page says so")
socket.getaddrinfo = real_resolve
for k in ("NTFY_URL", "NTFY_TOPIC"):
    os.environ.pop(k)

# --- each household keeps its own clock -------------------------------------------------------------------------------
with db.use_household(H2):
    c = db.connect(ENV)
    settings.put(c, timezone="Asia/Tokyo")
    c.close()
    tokyo = fin.local_time("2026-12-01 00:00:00")
with db.use_household(H1):
    here = fin.local_time("2026-12-01 00:00:00")
check(tokyo == "2026-12-01 09:00 JST" and "JST" not in here, f"times are shown on each household's clock ({tokyo} / {here})")

# --- leaving and deleting --------------------------------------------------------------------------------------------
households.remove_member(sconn, "casey", H2)
r = app.get("/api/dashboard", headers={**ct, "X-Household": str(H2)})
check(r.status_code == 403, "removed from a household, the person's apps can't reach it")
check(app.get("/api/dashboard", headers=ct).status_code == 200, "…and still reach the households they're in")
# An app whose person is left in no household: it learns so, and can take an invitation from there.
households.ensure_user(sconn, "gil", "gil@example.com", "Gil", verified=True)
gt = {"Authorization": "Bearer " + apitokens.issue(sconn, {"sub": "gil", "email": "gil@example.com", "name": "Gil"}, "phone", "write")["token"]}
me = app.get("/api/me", headers=gt)
check(me.status_code == 200 and me.json()["household"] is None and me.json()["households"] == [] and me.json()["role"] is None,
      "an app's person in no household still gets /api/me (household null)")
r = app.get("/api/dashboard", headers=gt)
check(r.status_code == 403 and r.json().get("no_household") is True, "…and household paths say no_household")
households.invite(ENV, sconn, "gil@example.com", "Gil", "join", H1, "viewer", "alex@example.com")
inv = app.get("/api/households", headers=gt).json()["invitations"]
check([(i["household_id"], i["role"]) for i in inv] == [(H1, "viewer")], "the app sees the invitation waiting")
r = app.post("/api/households/accept", json={"kind": "join", "household_id": H1}, headers=gt)
check(r.status_code == 200 and r.json()["current"] == H1 and app.get("/api/me", headers=gt).json()["household"]["id"] == H1
      and "MARKERONE" in app.get("/api/dashboard", headers={**gt, "X-Household": str(H1)}).text,
      "…accepts it, and reads that household")
r = app.get("/api/me", headers={**gt, "X-Household": str(H2)})
check(r.status_code == 200 and r.json()["household"] is None, "naming a household it isn't in gets none, never another")

folder = db.household_dir(ENV, hf)
households.delete(ENV, hf)
check(not folder.exists() and households.get(sconn, hf) is None and not households.memberships(sconn, "fay"),
      "deleting a household removes its folder and memberships")
try:
    for hid in households.ids(ENV)[1:]:
        households.delete(ENV, hid)
    households.delete(ENV, households.ids(ENV)[0])
    check(False, "the last household can't be deleted")
except households.HouseholdError:
    check(True, "the last household can't be deleted")

sconn.close()
shutil.rmtree(tmp, ignore_errors=True)
print("\n" + ("All checks passed." if not failures else f"{len(failures)} check(s) failed."))
sys.exit(1 if failures else 0)
