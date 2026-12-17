"""Data-changing requests leave a security event; failed and read-only ones don't (security audit F6).
.venv/bin/python smoke/change_log.py"""
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
os.environ.update(FIN_DATA_DIR=tempfile.mkdtemp(), PUBLIC_URL="https://finances.example", SESSION_SECRET="test-secret",
                  AUTH_MODE="local", ENABLE_SCHEDULER="0", FIN_SECRETS="env", PLAID_ENV="production")
os.environ.pop("ANTHROPIC_API_KEY", None)
sys.path.insert(0, str(ROOT))

failed = 0


def check(ok, name):
    global failed
    print(("PASS " if ok else "FAIL ") + name)
    failed += 0 if ok else 1


import audit  # noqa: E402
import db  # noqa: E402
import notify  # noqa: E402
import server  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

sent = []
notify.send = lambda *a, **k: sent.append(a)  # nothing leaves the machine
audit._alert = lambda title, message, priority, tags, background=True: sent.append((title, message))

ME = {"sub": "local:1", "email": "ann@example.com", "name": "Ann", "csrf": "tok", "session": "s", "role": "owner", "household": 1}
server.current_user = lambda request: ME
c = TestClient(server.app, base_url="https://finances.example")
H = {"X-CSRF": "tok", "Origin": server.PUBLIC_ORIGIN}


def events(kind="data_changed"):
    return [e for e in audit.recent(server.ENV, 200) if e["kind"] == kind]


before = len(events())
r = c.post("/api/categories/save", json={"name": "Boat fund"}, headers=H)
check(r.status_code == 200, f"category saved (got {r.status_code} {r.text[:80]})")
ev = events()
check(len(ev) == before + 1 and ev[0]["detail"] == "Category saved" and ev[0]["email"] == "ann@example.com", "a saved category is logged with who and what")
check("Boat" not in str(ev[0]), "the body is never logged")
check(not sent, "an ordinary edit does not alert the phone")

r = c.post("/api/categories/save", json={"name": ""}, headers=H)
n = len(events())
check(r.status_code == 400 and n == before + 1, "a refused edit (400) is not logged")

r = c.post("/api/categories/save", json={"name": "x"}, headers={"X-CSRF": "wrong", "Origin": server.PUBLIC_ORIGIN})
check(r.status_code == 403 and len(events()) == n, "a request refused by the CSRF check is not logged as a change")

r = c.post("/api/demo", json={"action": "seed"}, headers=H)
check(r.status_code == 200 and events()[0]["detail"] == "Demo data added or removed", "demo seeding is logged")
check(any("Demo" in str(s) for s in sent), "demo seeding alerts the phone")

sent.clear()
n = len(events())
c.post("/api/import/preview", json={"content": "a,b\n1,2\n"}, headers=H)
check(len(events()) == n, "an import preview (changes nothing) is not logged")
os.environ.pop("NTFY_URL", None); os.environ.pop("NTFY_TOPIC", None)
r = c.post("/api/reminders/test", json={}, headers=H)
check(r.status_code == 409 and "nowhere to send" in r.text, "a reminder test says so when notifications aren't set up (it used to claim success)")
os.environ.update(NTFY_URL="https://ntfy.example", NTFY_TOPIC="t")
r = c.post("/api/reminders/test", json={}, headers=H)
check(r.status_code == 200 and sent, "a reminder test is sent when a channel is set up")
check(len(events()) == n, "a reminder test is not logged")

# F7: demo data is refused once a real account exists, and clearing still works
import sources.demo as demo  # noqa: E402
conn = db.connect(server.ENV)
check(not demo.has_real_data(conn), "only demo data so far: has_real_data is False")
with conn:
    conn.execute("INSERT INTO items (item_id, institution_name) VALUES ('manual-real', 'My bank')")
conn.close()
r = c.post("/api/demo", json={"action": "seed"}, headers=H)
check(r.status_code == 409 and "before any real" in r.text, f"seeding with a real account is refused (got {r.status_code})")
r = c.post("/api/demo", json={"action": "clear"}, headers=H)
check(r.status_code == 200, "clearing the demo data still works")
conn = db.connect(server.ENV)
check(conn.execute("SELECT COUNT(*) FROM items WHERE item_id = 'manual-real'").fetchone()[0] == 1, "clearing leaves the real account alone")
conn.close()

# every logged path is a real POST route, and a label is plain text
paths = {r.path for r in server.app.routes}
check(all(p in paths for p in server.CHANGES), "every path in CHANGES is a real route: " + ", ".join(p for p in server.CHANGES if p not in paths))

print("All checks passed." if not failed else f"{failed} FAILED")
sys.exit(1 if failed else 0)
