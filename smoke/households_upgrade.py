"""Smoke test: an install from before households is moved into household 1 at startup.

  FIN_DATA_DIR=$(mktemp -d) .venv/bin/python smoke/households_upgrade.py

Each case runs in its own process and folder. It makes an install the current way, folds it back into the old
layout (one data/finances-<env>.db holding the accounts, sessions and tokens too), then lets the app start on it
and checks that: a checked backup was written first; the bank data, people, roles, invitations, sessions, app
tokens, security log, reviews and settings files all arrived; nobody has to sign in again; a second start changes
nothing; an identity-provider install keeps letting in whoever the provider lets in; an encrypted database moves
to its household key; and a database that can't be read stops the upgrade with nothing changed.
"""

import base64
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ENV = "production"

# The tables that lived in the household database before households (as they were then).
OLD_TABLES = """
CREATE TABLE security_events (id INTEGER PRIMARY KEY AUTOINCREMENT, at INTEGER NOT NULL, kind TEXT NOT NULL, email TEXT,
    device TEXT, ip TEXT, detail TEXT);
CREATE TABLE web_sessions (id_hash TEXT PRIMARY KEY, user_sub TEXT NOT NULL, email TEXT, name TEXT, csrf TEXT NOT NULL,
    created_at INTEGER NOT NULL, last_seen INTEGER NOT NULL, user_agent TEXT, ip TEXT);
CREATE TABLE api_tokens (id INTEGER PRIMARY KEY AUTOINCREMENT, token_hash TEXT NOT NULL UNIQUE, user_sub TEXT NOT NULL,
    email TEXT, name TEXT, label TEXT NOT NULL, scope TEXT NOT NULL, created_at INTEGER NOT NULL, last_used INTEGER NOT NULL,
    user_agent TEXT, ip TEXT);
CREATE TABLE pairing_codes (code_hash TEXT PRIMARY KEY, user_sub TEXT NOT NULL, email TEXT, name TEXT, scope TEXT NOT NULL,
    created_at INTEGER NOT NULL, expires_at INTEGER NOT NULL);
CREATE TABLE local_users (id INTEGER PRIMARY KEY AUTOINCREMENT, email TEXT NOT NULL UNIQUE, name TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('owner', 'member', 'viewer')), pw_hash TEXT NOT NULL, totp_secret TEXT NOT NULL,
    totp_last_step INTEGER NOT NULL DEFAULT 0, recovery TEXT NOT NULL DEFAULT '[]', failed INTEGER NOT NULL DEFAULT 0,
    locked_until INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL DEFAULT (datetime('now')));
CREATE TABLE local_invites (code_hash TEXT PRIMARY KEY, email TEXT, name TEXT, role TEXT NOT NULL, expires_at INTEGER NOT NULL,
    created_by TEXT);
"""
MOVED = ("security_events", "web_sessions", "api_tokens", "pairing_codes", "local_users", "local_invites")


def run_case(case: str):
    """One case, in this process: FIN_DATA_DIR is a fresh folder made by the parent."""
    import time

    import itsdangerous
    from starlette.testclient import TestClient

    import apitokens
    import audit
    import db
    import fin
    import households
    import localauth
    import settings
    import websessions

    failures = []

    def check(ok: bool, what: str) -> None:
        print(("PASS " if ok else "FAIL ") + f"[{case}] {what}")
        if not ok:
            failures.append(what)

    data = db.DATA_DIR
    oidc = case == "oidc"

    # 1. An install made the current way, with people, sessions, tokens, a log entry, a review and an old settings file.
    sconn = db.server(ENV)
    with db.use_household(1):
        conn = db.connect(ENV)
        with conn:
            settings.put(conn, setup_done=True)
            conn.execute("INSERT INTO items (item_id, institution_name) VALUES ('i1', 'UPGRADEMARK Bank')")
            conn.execute("INSERT INTO accounts (account_id, item_id, name, type, subtype, balance_current) "
                         "VALUES ('a1', 'i1', 'UPGRADEMARK Checking', 'depository', 'checking', 100)")
            conn.execute("""INSERT INTO transactions (transaction_id, account_id, date, name, amount, pending, category_primary,
                            category_detailed, raw) VALUES ('t1', 'a1', '2026-12-01', 'STORE', 12, 0, 'GENERAL_MERCHANDISE',
                            'GENERAL_MERCHANDISE_OTHER_GENERAL_MERCHANDISE', '{}')""")
            conn.execute("INSERT INTO eb_pending (state, bank, country, app) VALUES ('st-old', 'Alpha Bank', 'FI', 1)")
        conn.close()
        fin.build_dashboard(ENV)
        house = db.household_dir(ENV)
        assert (house / f"dashboard-{ENV}.html").exists()
        (house / "reviews").mkdir(exist_ok=True)
        (house / "reviews" / "2026-11-01.md").write_text("review")
        (house / "household.toml").write_text('people = ["Alex"]\n')
        audit.record(ENV, "bank_linked", "alex@example.com", detail="UPGRADEMARK log")
    if oidc:
        alex = {"sub": "oidc-alex", "email": "alex@example.com", "name": "Alex"}
        blair = {"sub": "oidc-blair", "email": "blair@example.com", "name": "Blair"}
        roles = {}
    else:
        boot = localauth.bootstrap_code(sconn)
        u, _ = localauth.redeem(sconn, boot, "alex@example.com", "Alex", "three random words here",
                                localauth.totp(localauth.invite_secret(boot), int(time.time() // 30)))
        households.accept_invite(ENV, sconn, u["sub"], u["email"], u["name"], u["invite"])
        code = localauth.create_invite(sconn, "blair@example.com", "Blair", "viewer", "alex@example.com", kind="join", household_id=1)
        b, _ = localauth.redeem(sconn, code, None, None, "another long passphrase",
                                localauth.totp(localauth.invite_secret(code), int(time.time() // 30)))
        households.accept_invite(ENV, sconn, b["sub"], b["email"], b["name"], b["invite"])
        localauth.create_invite(sconn, "casey@example.com", "Casey", "member", "alex@example.com", kind="join", household_id=1)
        alex = {"sub": u["sub"], "email": u["email"], "name": u["name"]}
        blair = {"sub": b["sub"], "email": b["email"], "name": b["name"]}
        roles = {u["sub"]: "owner", b["sub"]: "viewer"}
    sid = websessions.create(ENV, alex, "test", "127.0.0.1", household_id=1)
    tok = apitokens.redeem(sconn, apitokens.create_pairing(sconn, blair, "read", household_id=1)["code"], "phone")["token"]
    sconn.close()

    # 2. Fold it back into the old layout.
    sconn = db.server(ENV)
    hconn = db.open_file(db.household_path(ENV, 1), f"household:{db.folder_name(ENV, 1)}")
    hconn.executescript(OLD_TABLES)
    for t in MOVED:
        old_cols = [r[1] for r in hconn.execute(f"PRAGMA table_info({t})")]
        for r in sconn.execute(f"SELECT * FROM {t}"):
            row = dict(r)
            if t == "local_invites" and row.get("kind") not in ("join", "setup"):
                continue
            if t == "local_users":
                row["role"] = roles[f"local:{row['id']}"]
            cols = [c for c in old_cols if c in row]
            hconn.execute(f"INSERT INTO {t} ({', '.join(cols)}) VALUES ({', '.join('?' for _ in cols)})", [row[c] for c in cols])
    hconn.commit()
    if db.db_key():
        hconn.execute(f"PRAGMA rekey = \"x'{db.db_key()}'\"")   # before households every file used the key itself
    hconn.close()
    sconn.close()
    folder = db.household_dir(ENV, 1)
    for f in folder.iterdir():
        shutil.move(str(f), data / f.name)
    shutil.rmtree(data / "households")
    db.server_path(ENV).unlink()
    old = data / f"finances-{ENV}.db"
    check(old.exists() and not db.server_path(ENV).exists(), "an install in the old layout")

    if case == "broken":
        old.write_bytes(b"this is not a database" * 200)
        try:
            households.ensure_layout(ENV)
            check(False, "an unreadable database stops the upgrade")
        except Exception as e:   # noqa: BLE001
            check(True, f"an unreadable database stops the upgrade ({type(e).__name__})")
        check(not db.server_path(ENV).exists() and old.read_bytes().startswith(b"this is not") and not (data / "households").exists(),
              "…and nothing was changed")
        return failures

    # 3. The app starts.
    import server
    households.ensure_layout(ENV)
    backups = list(data.glob(f"pre-households-{ENV}-*.db"))
    check(len(backups) == 1 and (backups[0].stat().st_mode & 0o077) == 0, "a private backup of the old database was written first")
    bconn = db.open_encrypted(backups[0], db.db_key()) if db.db_key() else sqlite3.connect(backups[0])
    check(bconn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
          and bconn.execute("SELECT institution_name FROM items").fetchone()[0] == "UPGRADEMARK Bank", "…and it is sound and complete")
    bconn.close()
    check(not old.exists() and not (data / f"dashboard-{ENV}.html").exists() and not (data / "reviews").exists(),
          "the old files are gone from the top of the data folder")
    new = db.household_path(ENV, 1)
    check(new.exists() and (new.stat().st_mode & 0o077) == 0 and (folder.stat().st_mode & 0o077) == 0, "the household's folder and database are private")
    with db.use_household(1):
        c = db.connect(ENV)
        tables = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        check(c.execute("SELECT institution_name FROM items").fetchone()[0] == "UPGRADEMARK Bank", "the bank data is in household 1")
        check(not tables & set(MOVED), "the household database no longer holds accounts, sessions or tokens")
        c.close()
    check((folder / "reviews" / "2026-11-01.md").exists() and (folder / "household.toml").exists()
          and (folder / f"dashboard-{ENV}.html").exists(), "reviews, the old settings file and the dashboard moved with it")
    sconn = db.server(ENV)
    if oidc:
        check(households.signup_mode(sconn) == "join", "with an identity provider, everyone it lets in still gets in (sign-up: join)")
        check(households.role_of(sconn, "oidc-alex", 1) == "owner" and households.role_of(sconn, "oidc-blair", 1) == "owner"
              and households.is_admin(sconn, "oidc-alex"), "the people seen before are owners (as they were) and admins")
    else:
        check(households.signup_mode(sconn) == "invite", "local sign-in: invite-only")
        check(households.role_of(sconn, alex["sub"], 1) == "owner" and households.is_admin(sconn, alex["sub"])
              and households.role_of(sconn, blair["sub"], 1) == "viewer" and not households.is_admin(sconn, blair["sub"]),
              "owners become admins, everyone keeps their role")
        pend = localauth.invites_pending(sconn, 1)
        check([p["email"] for p in pend] == ["casey@example.com"], "the open invitation still works, for household 1")
        check(localauth.sign_in(sconn, "alex@example.com", "three random words here", "000000")[1] == localauth.FAILED
              and localauth.user_count(sconn) == 2, "the accounts and their passwords came along")
    check(households.route_find(sconn, "eb", "st-old") == 1, "a bank authorization in progress still finds its way back")
    check(any("UPGRADEMARK log" in (e.get("detail") or "") for e in audit.recent(ENV, 50, 1)), "the security log came along")
    sconn.close()

    cl = TestClient(server.app, base_url="https://finances.example")
    cl.cookies.set("rexbank_session", itsdangerous.TimestampSigner("test-secret").sign(
        base64.b64encode(json.dumps({"sid": sid}).encode())).decode())
    r = cl.get("/api/dashboard")
    check(r.status_code == 200 and "UPGRADEMARK" in r.text, "a browser signed in before keeps working")
    r = TestClient(server.app).get("/api/dashboard", headers={"Authorization": "Bearer " + tok})
    check(r.status_code == 200 and "UPGRADEMARK" in r.text, "an app paired before keeps working")

    if db.db_key():
        try:
            c = db.open_encrypted(new, db.db_key())
            c.execute("SELECT COUNT(*) FROM sqlite_master").fetchone()
            same = True
        except Exception:   # noqa: BLE001
            same = False
        check(not same, "the household database moved from the master key to its own key")

    snapshot = sorted(str(p.relative_to(data)) for p in data.rglob("*") if p.name != ".layout.lock")
    sdigest = hashlib.sha256(db.server_path(ENV).read_bytes()).hexdigest()
    households.ensure_layout(ENV)
    check(sorted(str(p.relative_to(data)) for p in data.rglob("*") if p.name != ".layout.lock") == snapshot
          and hashlib.sha256(db.server_path(ENV).read_bytes()).hexdigest() == sdigest, "starting again changes nothing")
    return failures


if __name__ == "__main__":
    if len(sys.argv) > 2 and sys.argv[1] == "--case":
        sys.path.insert(0, str(ROOT))
        sys.exit(1 if run_case(sys.argv[2]) else 0)
    try:
        import sqlcipher3  # noqa: F401
        cases = ["local", "oidc", "broken", "encrypted"]
    except ImportError:
        cases = ["local", "oidc", "broken"]
        if os.environ.get("CI"):
            print("FAIL sqlcipher3 is installed on CI")
            sys.exit(1)
        print("SKIP encrypted upgrade (sqlcipher3 not installed)")
    failed = []
    for case in cases:
        tmp = tempfile.mkdtemp()
        env = {k: v for k, v in os.environ.items() if k not in ("DB_KEY", "DB_KEY_FILE", "ADMIN_EMAILS", "AUTH_MODE", "OIDC_ISSUER")}
        env.update(FIN_DATA_DIR=tmp, PUBLIC_URL="https://finances.example", SESSION_SECRET="test-secret",
                   ENABLE_SCHEDULER="0", FIN_SECRETS="env", PLAID_ENV="production")
        if case == "oidc":
            env.update(OIDC_ISSUER="https://auth.example/", OIDC_CLIENT_ID="x", OIDC_CLIENT_SECRET="x")
        else:
            env["AUTH_MODE"] = "local"
        if case == "encrypted":
            env["DB_KEY"] = "ab" * 32
        r = subprocess.run([sys.executable, __file__, "--case", case], env=env, capture_output=True, text=True, timeout=600)
        print("\n".join(ln for ln in r.stdout.splitlines() if ln.startswith(("PASS", "FAIL"))))
        if r.returncode != 0:
            failed.append(case)
            if "Traceback" in r.stderr:
                print(r.stderr[-1500:])
        shutil.rmtree(tmp, ignore_errors=True)
    print("\n" + ("All checks passed." if not failed else f"failed: {', '.join(failed)}"))
    sys.exit(1 if failed else 0)
