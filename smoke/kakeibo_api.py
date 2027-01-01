"""Smoke test: the Kakeibo endpoints (sign-in, CSRF, validation, round trip) on demo data.

  .venv/bin/python smoke/kakeibo_api.py
"""

import base64
import json
import os
import sys
import tempfile
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
os.environ.update(FIN_DATA_DIR=tempfile.mkdtemp(), PUBLIC_URL="https://app.example", SESSION_SECRET="test-secret",
                  OIDC_ISSUER="https://auth.example/", OIDC_CLIENT_ID="x", OIDC_CLIENT_SECRET="x",
                  ENABLE_SCHEDULER="0", FIN_SECRETS="env", PLAID_ENV="production")
os.environ.pop("ANTHROPIC_API_KEY", None)
sys.path.insert(0, str(ROOT))
import itsdangerous  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

import db  # noqa: E402
import fin  # noqa: E402
import server  # noqa: E402
import websessions  # noqa: E402
from sources import demo  # noqa: E402

failures = []


def check(ok, what):
    print(("PASS " if ok else "FAIL ") + what)
    if not ok:
        failures.append(what)


ENV = "production"
conn = db.connect(ENV)
demo.seed(conn)
conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('setup_done', 'true')")
conn.commit()
sid = websessions.create(ENV, {"sub": "a", "email": "a@example.com", "name": "Alex"}, "Mozilla/5.0 Chrome/141.0")
__import__("households").add_member(db.server(ENV), "a", 1, "owner")  # a member of the only household
cookie = itsdangerous.TimestampSigner("test-secret").sign(base64.b64encode(json.dumps({"sid": sid}).encode())).decode()
c = TestClient(server.app, follow_redirects=False)
c.cookies.set("rexbank_session", cookie)
H = {"X-CSRF": websessions.get(ENV, sid)["csrf"]}
month = date.today().strftime("%Y-%m")

check(TestClient(server.app).get("/api/kakeibo").status_code == 401, "status needs a sign-in")
r = c.get("/api/kakeibo")
j = r.json()
check(r.status_code == 200 and j["month"] == month and [b["bucket"] for b in j["buckets"]] == ["Needs", "Wants", "Culture", "Extra"],
      "status for the current month")
check(j["suggestion"]["income"] and j["suggestion"]["savings_target"] is not None, f"the demo year gives a suggestion ({j['suggestion']['basis'][:40]})")
check(c.get("/api/kakeibo?month=nope").status_code == 400, "a bad month is a 400, not a crash")
check(c.post("/api/kakeibo/plan", json={"month": month, "income": 1}).status_code == 403, "saving a plan needs the CSRF token")
check(c.post("/api/kakeibo/plan", json={"month": month, "income": -1}, headers=H).status_code == 400, "a negative amount is refused")
sg = j["suggestion"]
r = c.post("/api/kakeibo/plan", json={"month": month, **{k: sg[k] for k in ("income", "savings_target", "needs", "wants", "culture", "extra")},
                                      "intention": "Eat in more"}, headers=H)
check(r.status_code == 200, "a plan can be saved")
j = c.get("/api/kakeibo").json()
check(j["plan"]["intention"] == "Eat in more" and j["spend_budget"] == sg["income"] - sg["savings_target"], "…and comes back with the arithmetic done")
check(c.post("/api/kakeibo/map", json={"group": "Fees", "bucket": "Needs"}, headers=H).status_code == 200
      and c.get("/api/kakeibo").json()["map"]["Fees"] == "Needs", "a category can be moved to another bucket")
check(c.post("/api/kakeibo/map", json={"group": "Fees", "bucket": ""}, headers=H).status_code == 200
      and c.get("/api/kakeibo").json()["map"]["Fees"] == "Extra", "…and put back")
check(c.post("/api/kakeibo/map", json={"group": "Fees", "bucket": "Luxury"}, headers=H).status_code == 400, "an unknown bucket is refused")
week = j["reflections"]["weeks"][0]["period"]
check(c.post("/api/kakeibo/reflect", json={"period": week, "improve": ""}, headers=H).status_code == 400, "an empty answer is refused")
check(c.post("/api/kakeibo/reflect", json={"period": week, "improve": "Walk more, spend less"}, headers=H).status_code == 200
      and c.get("/api/kakeibo").json()["reflections"]["weeks"][0]["saved"]["improve"] == "Walk more, spend less", "a reflection is saved")
fin.build_dashboard(ENV)
import goals as goals_mod  # noqa: E402
check(c.get("/api/savings-plan?amount=abc").status_code == 400 and c.get("/api/savings-plan?amount=-5").status_code == 400, "the savings-plan what-if refuses bad amounts")
check(TestClient(server.app).get("/api/savings-plan?amount=100").status_code == 401, "…and needs a sign-in")
c2 = db.connect(ENV)
sav = next(p["key"] for p in __import__("balances").current_positions(c2) if p["kind"] == "asset")
err = goals_mod.save(c2, {"kind": "save", "name": "Trip", "target": 50000, "target_date": "2099-01-01", "accounts": [sav]}, "t")
c2.close()
r = c.get("/api/savings-plan?amount=500")
check(err is None and r.status_code == 200 and r.json()["capacity"] == 500 and r.json()["items"] and r.json()["items"][0]["allocated"] > 0,
      f"the what-if allocates to a real goal ({err})")
check(TestClient(server.app).get("/api/audits").status_code == 401, "check-ups need a sign-in")
check(c.get("/api/audits").json()["reports"] == [], "no check-ups at first")
check(c.get("/api/audits/2026-Q9").status_code == 400 and c.get("/api/audits/2026-Q1").status_code == 404, "bad quarter 400, missing quarter 404")
check(c.post("/api/audits/run", json={}).status_code == 403, "building one needs the CSRF token")
check(c.post("/api/audits/run", json={"quarter": "2999-Q1"}, headers=H).status_code == 400, "a future quarter is refused")
r = c.post("/api/audits/run", json={}, headers=H)
check(r.status_code == 200 and r.json()["suggestions"] and r.json()["flow"]["income"] > 0, "the last finished quarter builds on the demo year")
q = r.json()["quarter"]
check(c.get("/api/audits/" + q).json()["generated"] == r.json()["generated"] and [x["quarter"] for x in c.get("/api/audits").json()["reports"]] == [q], "…and is stored")
check(TestClient(server.app).get("/api/reminders").status_code == 401, "reminders need a sign-in")
v = c.get("/api/reminders").json()
check([k["kind"] for k in v["kinds"]][0] == "kakeibo_week" and v["quiet"] == {"start": 21, "end": 7} and v["channel"] == "none", "reminder settings with defaults")
check(c.post("/api/reminders", json={"kinds": {}, "quiet": {"start": 22, "end": 6}}).status_code == 403, "saving needs the CSRF token")
check(c.post("/api/reminders", json={"kinds": {"bills": {"enabled": True, "time": "nope"}}}, headers=H).status_code == 400, "a bad time is a 400")
r = c.post("/api/reminders", json={"kinds": {"bills": {"enabled": True, "time": "08:30", "days_before": 3}}, "quiet": {"start": 22, "end": 6}}, headers=H)
check(r.status_code == 200 and r.json()["quiet"] == {"start": 22, "end": 6} and next(k for k in r.json()["kinds"] if k["kind"] == "bills")["days_before"] == 3, "…and a good one is saved")
check(c.post("/api/reminders/bill", json={"name": "Water", "url": "http://x.example"}, headers=H).status_code == 400, "an http pay link is refused")
check(c.post("/api/reminders/bill", json={"name": "Water", "url": "https://pay.example/w"}, headers=H).json()["bills"] == [{"name": "Water", "url": "https://pay.example/w"}], "a bill is added")
check(c.post("/api/reminders/bill/remove", json={"name": "Water"}, headers=H).json()["bills"] == [], "…and removed")
check("Quiet hours" in c.get("/settings").text, "the Reminders section is on the Settings page")
r = c.get("/reminders", follow_redirects=False)
check(r.status_code == 302 and r.headers["location"] == "/#settings/alerts", "the old Reminders address lands in Settings")
r = c.get("/users", follow_redirects=False)
check(r.status_code == 302 and r.headers["location"] == "/#household/members", "the old People address lands in Household")
page = c.get("/")
check(page.status_code == 200 and 'id="tab-kakeibo"' in page.text and "{{" not in page.text, "the dashboard has the Kakeibo tab")

if failures:
    print(f"\n{len(failures)} check(s) failed.")
    sys.exit(1)
print("\nAll checks passed.")
