"""Smoke test: SimpleFIN Bridge source (claim, fetch, parse, link lifecycle, safety rules).

  .venv/bin/python smoke/simplefin.py

No network: the HTTP layer is replaced with canned responses. Throwaway database.
"""

import base64
import datetime
import json
import os
import sys
import tempfile
from pathlib import Path

tmp = tempfile.mkdtemp()
from cryptography.fernet import Fernet  # noqa: E402

os.environ.update(FIN_DATA_DIR=tmp, FIN_SECRETS="env", TOKEN_ENCRYPTION_KEY=Fernet.generate_key().decode())
os.environ.pop("SIMPLEFIN_ALLOWED_HOSTS", None)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import classify  # noqa: E402
import db  # noqa: E402
import secretstore  # noqa: E402
from sources import simplefin as sf  # noqa: E402
from sources.base import SourceError  # noqa: E402

failures = []


def check(ok, what):
    print(("PASS " if ok else "FAIL ") + what)
    if not ok:
        failures.append(what)


def raises(fn, *a, **k):
    try:
        fn(*a, **k)
    except SourceError as e:
        return e
    return None


calls = []
script = []   # queue of (status, body) responses


def fake_request(url, method="GET", auth=None):
    calls.append({"url": url, "method": method, "auth": auth})
    status, body = script.pop(0)
    return status, body if isinstance(body, bytes) else json.dumps(body).encode()


sf._request = fake_request
ACCESS = "https://user1:s3cretpass@bridge.simplefin.org/simplefin"
tok = lambda url: base64.b64encode(url.encode()).decode()  # noqa: E731

# ---- host rules ------------------------------------------------------------------------------------
for url, creds, ok, what in [
    ("https://bridge.simplefin.org/simplefin/claim/abc", False, True, "the Bridge claim URL"),
    ("https://beta-bridge.simplefin.org/simplefin/claim/abc", False, True, "a subdomain of simplefin.org"),
    ("http://bridge.simplefin.org/claim/abc", False, False, "plain http"),
    ("https://evil.example/claim/abc", False, False, "another host"),
    ("https://evilsimplefin.org/claim/abc", False, False, "a look-alike domain"),
    ("https://simplefin.org.evil.example/claim", False, False, "simplefin.org as a prefix of another host"),
    ("https://169.254.169.254/latest/meta-data", False, False, "a cloud metadata address"),
    ("https://localhost:8000/claim", False, False, "localhost"),
    ("https://u:p@bridge.simplefin.org/claim", False, False, "credentials inside a claim URL"),
    ("https://bridge.simplefin.org/simplefin", True, False, "an access URL with no credentials"),
    (ACCESS, True, True, "a proper access URL")]:
    res = raises(sf.check_url, url, creds)
    check((res is None) == ok, f"host rules: {what} {'accepted' if ok else 'refused'}")
os.environ["SIMPLEFIN_ALLOWED_HOSTS"] = "bank-feeds.example"
check(raises(sf.check_url, "https://feeds.bank-feeds.example/claim/x", False) is None, "operator can allow another domain")
os.environ.pop("SIMPLEFIN_ALLOWED_HOSTS")
check(raises(sf.check_url, "https://feeds.bank-feeds.example/claim/x", False) is not None, "...and not without that setting")

# ---- claiming -----------------------------------------------------------------------------------------
script.append((200, ACCESS.encode()))
got = sf.claim("  " + tok("https://bridge.simplefin.org/simplefin/claim/demo") + "\n")
check(got == ACCESS and calls[-1]["method"] == "POST" and calls[-1]["url"].endswith("/claim/demo"), "a token is claimed with a POST")
n = len(calls)
check(raises(sf.claim, tok("http://169.254.169.254/x")) is not None and len(calls) == n, "a token pointing elsewhere is refused before any request")
check(raises(sf.claim, "not base64 !!") is not None and len(calls) == n, "junk is refused")
check(raises(sf.claim, "") is not None, "an empty token is refused")
script.append((403, b""))
e = raises(sf.claim, tok("https://bridge.simplefin.org/simplefin/claim/used"))
check(e and "already used" in str(e) and "compromised" not in str(e).replace("someone else may have", ""), f"a used token is explained ({e})")
script.append((200, b"https://x:y@evil.example/simplefin"))
check(raises(sf.claim, tok("https://bridge.simplefin.org/simplefin/claim/t")) is not None, "an access URL on another host is refused")
script.append((500, b""))
check(raises(sf.claim, tok("https://bridge.simplefin.org/simplefin/claim/t")) is not None, "a server error is reported")

# ---- fetching --------------------------------------------------------------------------------------------
script.append((200, {"accounts": []}))
sf.fetch(ACCESS, 100, 200)
c = calls[-1]
check("@" not in c["url"] and "s3cretpass" not in c["url"] and c["auth"] == ("user1", "s3cretpass"), "credentials go in the auth header, not the URL")
check(c["url"].startswith("https://bridge.simplefin.org/simplefin/accounts?") and "pending=1" in c["url"]
      and "start-date=100" in c["url"] and "end-date=200" in c["url"], f"request URL ({c['url']})")
script.append((403, b""))
check(isinstance(raises(sf.fetch, ACCESS, 1, 2), sf.AuthError), "403 means connect again")
script.append((402, b""))
check("payment" in str(raises(sf.fetch, ACCESS, 1, 2)).lower(), "402 mentions the subscription")
script.append((200, b"<html>"))
check(raises(sf.fetch, ACCESS, 1, 2) is not None, "an unreadable response is refused")
script.append((200, [1, 2]))
check(raises(sf.fetch, ACCESS, 1, 2) is not None, "a response of the wrong shape is refused")

# ---- windows ------------------------------------------------------------------------------------------------
now = datetime.datetime(2026, 12, 10, 12, 0, tzinfo=datetime.timezone.utc)
s0, e0 = sf._window(None, now)
check((now.timestamp() - s0) / 86400 == 90 and e0 > now.timestamp(), "first sync asks for 90 days")
s1, _ = sf._window("2026-12-07 08:00:00", now)
check(datetime.datetime.fromtimestamp(s1, datetime.timezone.utc).date() == datetime.date(2026, 11, 30), "later syncs start a week before the last one")
s2, _ = sf._window("2025-01-01 00:00:00", now)
check(s2 == s0, "never asks for more than 90 days")

# ---- parsing --------------------------------------------------------------------------------------------------
T = lambda d: int(datetime.datetime(2026, 12, d, 15, 0, tzinfo=datetime.timezone.utc).timestamp())  # noqa: E731
V2 = {"errlist": [{"code": "act.missingdata", "msg": "Try later\x00\x1b[31m red", "account_id": "A2"}],
      "connections": [{"conn_id": "c1", "name": "First CU", "org_id": "o", "sfin_url": "https://x"}],
      "accounts": [
          {"id": "A1", "conn_id": "c1", "name": "Everyday Checking", "currency": "USD", "balance": "1200.50", "balance-date": T(9),
           "transactions": [
               {"id": "t1", "posted": T(8), "amount": "-45.10", "description": "GREENFIELD MARKET"},
               {"id": "t2", "posted": T(5), "amount": "2000.00", "description": "ACME PAYROLL"},
               {"id": "t3", "posted": 0, "transacted_at": T(9), "amount": "-12.00", "description": "COFFEE", "pending": True},
               {"id": "", "posted": T(1), "amount": "1", "description": "no id: skipped"}]},
          {"id": "A2", "conn_id": "c1", "name": "Rewards Visa Card", "currency": "https://evil.example/currency", "balance": "-310.25",
           "balance-date": T(9), "transactions": []}]}
stmts, warns = sf.statements(V2)
a1, a2 = stmts
check(a1.institution == "First CU" and a1.account.type == "depository" and a1.account.subtype == "checking", "v2: institution from connections, type guessed")
check([t["amount"] for t in a1.txns] == [45.10, -2000.0, 12.0], f"signs flipped to the app's convention ({[t['amount'] for t in a1.txns]})")
check(a1.txns[0]["date"] == "2026-12-08" and a1.txns[2]["date"] == "2026-12-09" and a1.txns[2]["pending"] is True, "dates from posted; pending uses transacted_at")
check(a2.account.type == "credit" and a2.account.balance == 310.25, "a card's balance is stored as the amount owed")
check(a2.account.currency == "USD", "a custom-currency URL is never fetched or used")
check(len(warns) == 1 and "\x00" not in warns[0] and "\x1b" not in warns[0], f"server messages are cleaned ({warns})")
V1 = {"errors": ["Connection to Old Bank failed"], "accounts": [
    {"id": "X", "org": {"name": "Old Bank", "domain": "oldbank.example"}, "name": "Savings", "currency": "USD", "balance": "50",
     "transactions": [{"id": "1", "posted": T(2), "amount": "5.00", "description": "Interest"}]}]}
s1_, w1 = sf.statements(V1)
check(s1_[0].institution == "Old Bank" and s1_[0].account.subtype == "savings" and w1 == ["Connection to Old Bank failed"], "v1: org name and errors list")
check(raises(sf.statements, {"accounts": [{"id": "Z", "name": "x", "balance": "NaN"}]}) is not None, "a NaN balance is refused")
check(raises(sf.statements, {"accounts": [{"id": "Z", "name": "x", "balance": "1", "transactions": [{"id": "1", "amount": "abc", "posted": 1, "description": "d"}]}]}) is not None, "a bad amount is refused")

# ---- link lifecycle -----------------------------------------------------------------------------------------------
conn = db.connect("production")
script.append((200, ACCESS.encode()))
lid = sf.connect("production", conn, tok("https://bridge.simplefin.org/simplefin/claim/real"), "  Our   banks ")
links = sf.list_links(conn)
check(len(links) == 1 and links[0]["label"] == "Our banks", "link saved with a tidy label")
raw = db.household_path("production", 1).read_bytes()
check(b"s3cretpass" not in raw and b"user1" not in raw, "the Access URL is not stored in the clear")
check(secretstore.get_token("production", f"simplefin-{lid}") == ACCESS, "...but can be read back from the secret store")

script.append((200, V2))
r = sf.sync_link("production", conn, lid)
check(r["accounts"] == 2 and r["rows"] == 3 and r["added"] == 3, f"first sync stores everything ({r})")
n_acct = conn.execute("SELECT COUNT(*) FROM accounts WHERE item_id LIKE 'manual-simplefin-%'").fetchone()[0]
check(n_acct == 2, "an account with no transactions still appears")
bal = conn.execute("SELECT balance_current FROM accounts WHERE name = 'Rewards Visa Card'").fetchone()[0]
check(bal == 310.25, "its balance is kept")
check(calls[-1]["auth"] == ("user1", "s3cretpass"), "the sync authenticated with the stored credentials")
row = conn.execute("SELECT last_synced_at, last_error FROM simplefin_links").fetchone()
check(row[0] and row[1] and "Try later" in row[1], "sync time and the server's warning are recorded")

script.append((200, V2))
r = sf.sync_link("production", conn, lid)
check(r["added"] == 0, "syncing the same data again adds nothing")

# The pending coffee posts under a new id, and the pending row disappears.
V2b = json.loads(json.dumps(V2))
V2b["accounts"][0]["transactions"][2] = {"id": "t9", "posted": T(10), "amount": "-12.00", "description": "COFFEE"}
script.append((200, V2b))
sf.sync_link("production", conn, lid)
coffee = conn.execute("SELECT pending FROM transactions WHERE name = 'COFFEE'").fetchall()
check(len(coffee) == 1 and coffee[0][0] == 0, "a pending row is replaced by its posted version, not duplicated")

rows = [t for t in classify.classify(conn) if t["account_id"].startswith("manual-simplefin-")]
check(len(rows) == 3 and any(t["flow"] == "income" and t["name"] == "ACME PAYROLL" for t in rows), "the feed classifies like any other source")

script.append((403, b""))
check(isinstance(raises(sf.sync_link, "production", conn, lid), sf.AuthError), "revoked access raises AuthError")
check("connect again" in conn.execute("SELECT last_error FROM simplefin_links").fetchone()[0].lower(), "...and the link says so")
script.append((403, b""))
check(sf.sync_all("production", log=lambda *_: None) == [("Our banks", "SIMPLEFIN_AUTH")], "sync_all reports it with its own code")
script.append((500, b""))
check(sf.sync_all("production", log=lambda *_: None) == [("Our banks", "SIMPLEFIN_ERROR")], "a temporary error is reported differently")
script.append((200, V2b))
check(sf.sync_all("production", log=lambda *_: None) == [], "and clears once it works again")

import jobs  # noqa: E402
script.append((200, V2b))
check(jobs.run_sync(notify_on_failure=False) is True and any("SimpleFIN Our banks" in ln for ln in jobs.state()["log"]), "the daily sync job includes SimpleFIN links")
script.append((403, b""))
check(jobs.run_sync(notify_on_failure=False) is False, "...and reports a revoked link as a failed sync")
script.append((200, V2b))
check(jobs.run_sync(item_ids=["some-plaid-item"], notify_on_failure=False) is True and len(script) == 1,
      "a sync of chosen Plaid items leaves SimpleFIN alone (its response is still unused)")
jobs.run_sync(notify_on_failure=False)  # leave the link healthy

check(sf.remove("production", conn, lid) is True and sf.list_links(conn) == [], "disconnect removes the link")
check(secretstore.get_token("production", f"simplefin-{lid}") is None, "...and its credentials")
check(conn.execute("SELECT COUNT(*) FROM transactions WHERE account_id LIKE 'manual-simplefin-%'").fetchone()[0] == 3, "...but keeps imported history")
check(sf.remove("production", conn, "nope") is False, "removing an unknown link does nothing")

if failures:
    print(f"\n{len(failures)} check(s) failed.")
    sys.exit(1)
print("\nAll checks passed.")
