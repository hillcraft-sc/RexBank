"""Smoke test: one switch for the app's AI parts, the household's savings rule, and category limits inside the
Kakeibo plan.

  FIN_DATA_DIR=$(mktemp -d) .venv/bin/python smoke/ai_switch.py

Runs the app in-process (Starlette TestClient) with fake settings, a throwaway data folder and a forged
signed-in session; no network, no AI calls, no real data.
"""

import base64
import json
import os
import re
import sys
import tempfile
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
tmp = tempfile.mkdtemp()
os.environ.update(FIN_DATA_DIR=tmp, PUBLIC_URL="https://finances.example", SESSION_SECRET="test-secret",
                  OIDC_ISSUER="https://auth.example/", OIDC_CLIENT_ID="x", OIDC_CLIENT_SECRET="x",
                  ENABLE_SCHEDULER="0", FIN_SECRETS="env", PLAID_ENV="production", ANTHROPIC_API_KEY="sk-test-not-real")
for k in ("AI_SERVICE", "AI_API_KEY", "AI_MODEL"):
    os.environ.pop(k, None)
sys.path.insert(0, str(ROOT))
import itsdangerous  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

import ai  # noqa: E402
import budgets  # noqa: E402
import classify  # noqa: E402
import db  # noqa: E402
import jobs  # noqa: E402
import kakeibo  # noqa: E402
import profiles  # noqa: E402
import server  # noqa: E402
import settings  # noqa: E402
import websessions  # noqa: E402

failures = []


def check(ok: bool, what: str) -> None:
    print(("PASS " if ok else "FAIL ") + what)
    if not ok:
        failures.append(what)


conn = db.connect("production")
settings.put(conn, setup_done=True)
sid = websessions.create("production", {"sub": "u1", "email": "a@example.com", "name": "Alex"})
__import__("households").add_member(db.server("production"), "u1", 1, "owner")  # a member of the only household
client = TestClient(server.app)
client.cookies.set("rexbank_session", itsdangerous.TimestampSigner("test-secret").sign(
    base64.b64encode(json.dumps({"sid": sid}).encode())).decode())
csrf = re.search(r'"csrf":\s*"([^"]+)"', client.get("/settings").text).group(1)
post = lambda path, body: client.post(path, json=body, headers={"X-CSRF": csrf})

# --- the switch ----------------------------------------------------------------------------------
state = client.get("/api/setup").json()
check(state["ai"]["enabled"] and state["ai"]["ask"]["ready"] and state["can_switch_ai"],
      "with a Claude key in the environment (an install from before), AI is on and the Ask tab is ready")
check(state["ai"]["review"]["ready"] and state["ai"]["name"] == "Claude", "the review uses the same key, and the page names Claude")
session = lambda: json.loads(re.search(r"const SESSION = (\{.*?\});", client.get("/settings").text).group(1))
check(session()["chat"] is True, "pages are told the Ask tab is on")

r = post("/api/setup", {"ai_enabled": False})
check(r.status_code == 200 and not ai.enabled(conn), "an owner can switch AI off")
state = client.get("/api/setup").json()
check(not state["ai"]["ask"]["ready"] and "switched off" in state["ai"]["ask"]["why"], "with AI off the Ask tab is off, and says why")
check("category limits" in state["ai"]["without"] and "month plan" in state["ai"]["without"], "the page lists what still works without AI")
check(post("/api/chat", {"message": "hi"}).status_code == 503, "the Ask tab refuses questions")
check(post("/api/tidy/ai", {"merchants": ["X"]}).status_code == 503, "category suggestions are refused")
check(session()["chat"] is False and session()["review"] is False, "pages are told the Ask tab and the review are off")

called = []
import review  # noqa: E402
review.write = lambda *a, **k: called.append("review") or (_ for _ in ()).throw(AssertionError("ran"))
jobs.notify.send = lambda *a, **k: called.append("notify")
check(post("/api/review/run", {}).status_code == 409, "a review can't be started by hand with AI off")
check(jobs.run_review() is False and called == [], "the monthly review is skipped quietly: no AI call, no 'it failed' alert")

post("/api/setup", {"ai_enabled": True})
check(ai.enabled(conn) and ai.ask_ready(conn), "switching it back on brings the Ask tab back")

real_user = server.current_user
server.current_user = lambda request: {**real_user(request), "role": "member"} if real_user(request) else None
r = post("/api/setup", {"ai_enabled": False})
check(r.status_code == 403 and ai.enabled(conn), "a member can't switch AI off")
server.current_user = real_user

# --- the household's savings rule ---------------------------------------------------------------
check("isn't a shortfall by itself" in profiles.savings_note(conn), "by default, using savings is mentioned, not counted as a shortfall")
profiles.save_household(conn, {"savings_rule": True}, "test")
check("did not pay for itself" in profiles.savings_note(conn) and profiles.advisor_view(conn)["household"]["savings_rule"],
      "with the household's rule ticked, the review and the Ask tab hold every month to it")
profiles.save_household(conn, {}, "test")
check(not profiles.savings_rule(conn), "unticking it turns it off")

# --- category limits inside the Kakeibo plan ----------------------------------------------------
conn.execute("INSERT INTO items (item_id, institution_name) VALUES ('i1', 'Test Bank')")
conn.execute("INSERT INTO accounts (account_id, item_id, name, type, subtype) VALUES ('chk', 'i1', 'Checking', 'depository', 'checking')")
for n, (name, primary, detailed, amount) in enumerate((("Bistro", "FOOD_AND_DRINK", "FOOD_AND_DRINK_RESTAURANT", 180.0),
                                                       ("Cinema", "ENTERTAINMENT", "ENTERTAINMENT_TV_AND_MOVIES", 40.0))):
    conn.execute("""INSERT INTO transactions (transaction_id, account_id, date, name, amount, pending, category_primary,
                    category_detailed, raw) VALUES (?, 'chk', '2026-12-05', ?, ?, 0, ?, ?, '{}')""", (f"t{n}", name, amount, primary, detailed))
conn.commit()
txns = classify.classify(conn)
group = next(t["group"] for t in txns if t["transaction_id"] == "t0")
bucket = kakeibo.bucket_map(conn).get(group, kakeibo.FALLBACK)
check(budgets.save(conn, group, 150, "test") is None, f"a category limit is set on {group}")
kakeibo.save_plan(conn, "2026-12", {"income": 5000, "savings_target": 500, bucket.lower(): 100})
st = kakeibo.status(conn, txns, "2026-12", date(2026, 12, 10))
b = next(x for x in st["buckets"] if x["bucket"] == bucket)
check(b["limits"] == [{"category": group, "limit": 150, "spent": 180.0}] and b["limits_total"] == 150,
      f"the {bucket} bucket lists its category limit with what was spent")
check(all(not x["limits"] for x in st["buckets"] if x["bucket"] != bucket), "other buckets show no limits")
check(b["limits_total"] > b["target"], "so the page can say the limits add up to more than the bucket's plan")

conn.close()
print("\nAll checks passed." if not failures else f"\n{len(failures)} check(s) failed.")
sys.exit(1 if failures else 0)
