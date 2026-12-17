"""Households on one install: who belongs to which, the install's own settings, and the one-time move from the
single-household layout.

An install holds one or more households. Each has its own folder and database (db.py), and people belong to
households through memberships with a role (owner, member, viewer). One person can belong to several and switch
between them. An admin runs the install itself (the Admin page): households, sign-up, other people's accounts,
never anyone's money.

Sign-up mode (server setting "signup"), for someone who signs in without belonging to any household:
  invite  refused until an owner or admin invites them (the default)
  open    they get a new, empty household of their own
  join    they join the first household as an owner. This is how an identity-provider install worked before
          households existed (everyone the provider let in was an owner), so an upgraded one starts in it.

Environment: ADMIN_EMAILS (comma-separated) makes those people admins when they sign in. Without it, the first
person to sign in to a new install (the first-run link, or the first identity-provider sign-in) is the admin.
"""

import contextlib
import datetime
import os
import shutil
import sqlite3
import time

import db

ROLES = ("owner", "member", "viewer")
SIGNUP_MODES = ("invite", "open", "join")
NAME_MAX = 60
# Tables that lived in the household database before there were several households.
SERVER_TABLES = ("local_users", "local_invites", "web_sessions", "api_tokens", "pairing_codes", "security_events")
# Files beside the old database that belong to the household (production only for the review and profile files).
HOUSEHOLD_FILES = ("advisor-pack.json", "review.log", "household.toml", "loans.toml", "profile.toml", "advisor-feedback.md",
                   "household.toml.imported", "loans.toml.imported", "profile.toml.imported", "advisor-feedback.md.imported")


class HouseholdError(ValueError):
    """Bad input or a refused change. The message is safe to show."""


def admin_emails() -> set[str]:
    return {e.strip().lower() for e in os.environ.get("ADMIN_EMAILS", "").split(",") if e.strip()}


def auth_mode() -> str:
    return os.environ.get("AUTH_MODE") or ("oidc" if os.environ.get("OIDC_ISSUER") else "local")


def clean_name(name: str) -> str:
    name = " ".join(str(name or "").split())[:NAME_MAX]
    if not name:
        raise HouseholdError("Give the household a name.")
    return name


# --- layout: a new install, or the move from one database ---------------------------------------------------------

@contextlib.contextmanager
def _layout_lock():
    import fcntl
    db.check_data_dir()
    with open(db.DATA_DIR / ".layout.lock", "w") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def ensure_layout(env: str) -> None:
    """Make sure the server database exists: a new install gets one empty household, and an install from before
    households has its database moved into household 1, with a backup first. Safe to call from several processes."""
    if db.server_path(env).exists():
        return
    with _layout_lock():
        if db.server_path(env).exists():
            return
        old = db.DATA_DIR / f"finances-{env}.db"
        if db.is_plain_file(old) is None:
            _fresh(env)
        else:
            _upgrade(env, old)


def _new_server_file(env: str):
    tmp = db.server_path(env).with_name(db.server_path(env).name + ".new")
    tmp.unlink(missing_ok=True)
    conn = db.open_file(tmp, f"server:{env}")
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(db.SERVER_SCHEMA)
    return tmp, conn


def _fresh(env: str) -> None:
    tmp, sconn = _new_server_file(env)
    try:
        with sconn:
            sconn.execute("INSERT INTO households (id, name) VALUES (1, 'Household')")
            sconn.execute("INSERT INTO server_settings (key, value) VALUES ('signup', 'invite')")
    finally:
        sconn.close()
    folder = db.household_dir(env, 1)
    if folder.exists():   # left by an earlier try that didn't finish: nothing in it is anyone's yet
        shutil.rmtree(folder)
    folder.mkdir(parents=True)
    with db.use_household(1):
        db.connect(env).close()
    os.replace(tmp, db.server_path(env))   # from here on the install has its layout


def _open_old(path):
    key = db.db_key()
    if key:
        if db.is_plain_file(path):
            raise db.DatabaseKeyError(f"DB_KEY is set but {path.name} isn't encrypted yet. Stop the app and run: fin.py encrypt-db")
        return db.open_encrypted(path, key)
    if db.is_plain_file(path) is False:
        raise db.DatabaseKeyError(f"{path.name} is encrypted but no DB_KEY (or DB_KEY_FILE) is set.")
    conn = sqlite3.connect(path, timeout=30)
    conn.row_factory = sqlite3.Row
    return conn


def _rows(conn, table: str) -> list[dict]:
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)).fetchone():
        return []
    return [dict(r) for r in conn.execute(f'SELECT * FROM "{table}"')]


def _insert(conn, table: str, row: dict) -> None:
    cols = [c for c in row if c in {r[1] for r in conn.execute(f'PRAGMA table_info("{table}")')}]
    conn.execute(f'INSERT OR IGNORE INTO "{table}" ({", ".join(cols)}) VALUES ({", ".join("?" for _ in cols)})',
                 [row[c] for c in cols])


def _upgrade(env: str, old) -> None:
    """Move a single-household install into the layout with households. The old database is backed up first and
    left untouched until everything is in place, so a failure part-way leaves the install as it was."""
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    print(f"[households] moving {old.name} into household 1 (one-time upgrade)", flush=True)
    src = _open_old(old)
    try:
        backup = db.DATA_DIR / f"pre-households-{env}-{stamp}.db"
        key = db.db_key()
        dst = db.open_encrypted(backup, key) if key else sqlite3.connect(backup)
        try:
            src.backup(dst)
            check = dst.execute("PRAGMA integrity_check").fetchone()[0]
        finally:
            dst.close()
        if check != "ok":
            raise RuntimeError(f"The backup before the upgrade failed its check ({check}); nothing was changed.")
        os.chmod(backup, 0o600)
        print(f"[households] backup written: {backup.name}", flush=True)
        moved = {t: _rows(src, t) for t in SERVER_TABLES}
        eb_states = [r["state"] for r in _rows(src, "eb_pending")]
    finally:
        src.close()

    tmp, sconn = _new_server_file(env)
    try:
        with sconn:
            sconn.execute("INSERT INTO households (id, name) VALUES (1, 'Household')")
            oidc = auth_mode() != "local"
            # Before households, everyone an identity provider let in was an owner: keep that until an admin changes it.
            sconn.execute("INSERT INTO server_settings (key, value) VALUES ('signup', ?)", ("join" if oidc else "invite",))
            admins = admin_emails()
            for u in moved["local_users"]:
                role = u.pop("role", None) or "owner"
                _insert(sconn, "local_users", u)
                sub = f"local:{u['id']}"
                is_admin = (u["email"].lower() in admins) if admins else role == "owner"
                sconn.execute("INSERT OR IGNORE INTO users (sub, email, name, admin, last_household) VALUES (?, ?, ?, ?, 1)",
                              (sub, u["email"], u["name"], int(is_admin)))
                sconn.execute("INSERT OR IGNORE INTO memberships (user_sub, household_id, role) VALUES (?, 1, ?)", (sub, role))
            for table in ("web_sessions", "api_tokens"):
                for r in moved[table]:
                    if not str(r["user_sub"]).startswith("local:"):   # an identity-provider person: an owner, as before
                        email = (r.get("email") or "").lower()
                        is_admin = (email in admins) if admins else True
                        sconn.execute("INSERT OR IGNORE INTO users (sub, email, name, admin, last_household) VALUES (?, ?, ?, ?, 1)",
                                      (r["user_sub"], r.get("email"), r.get("name"), int(is_admin)))
                        sconn.execute("INSERT OR IGNORE INTO memberships (user_sub, household_id, role) VALUES (?, 1, 'owner')",
                                      (r["user_sub"],))
                    _insert(sconn, table, {**r, "household_id": 1})
            for r in moved["pairing_codes"]:
                _insert(sconn, "pairing_codes", {**r, "household_id": 1})
            for r in moved["local_invites"]:
                setup = r.get("email") is None
                _insert(sconn, "local_invites", {**r, "kind": "setup" if setup else "join", "household_id": None if setup else 1})
            for r in moved["security_events"]:
                r.pop("id", None)
                _insert(sconn, "security_events", {**r, "household_id": 1})
            now = int(time.time())
            for state in eb_states:
                sconn.execute("INSERT OR IGNORE INTO routes (kind, key, household_id, created_at) VALUES ('eb', ?, 1, ?)", (state, now))
    finally:
        sconn.close()

    folder = db.household_dir(env, 1)
    if folder.exists():   # an earlier try that didn't finish (the server file never got its name): start again
        shutil.rmtree(folder)
    folder.mkdir(parents=True)
    os.chmod(folder, 0o700)
    new = db.household_path(env, 1)
    work = new.with_name(new.name + ".new")
    shutil.copy2(backup, work)   # the checked backup: a consistent copy (the live file may have changes in its -wal)
    conn = _open_old(work)
    try:
        for t in SERVER_TABLES:
            conn.execute(f'DROP TABLE IF EXISTS "{t}"')
        conn.commit()
        if db.db_key():   # from the master key to this household's own key
            conn.execute(f"PRAGMA rekey = \"x'{db.key_for('household:' + db.folder_name(env, 1))}'\"")
    finally:
        conn.close()
    os.replace(work, new)
    os.chmod(new, 0o600)
    names = [f"dashboard-{env}.html", f"dashboard-{env}.json"] + (list(HOUSEHOLD_FILES) if env == "production" else [])
    for name in names:
        if (db.DATA_DIR / name).is_file():
            shutil.copy2(db.DATA_DIR / name, folder / name)
    if env == "production" and (db.DATA_DIR / "reviews").is_dir():
        shutil.copytree(db.DATA_DIR / "reviews", folder / "reviews")
    with db.use_household(1):
        db.connect(env).close()   # the schema step, under the new key
    os.replace(tmp, db.server_path(env))   # the upgrade counts as done from here
    # The originals are now copies (and the backup is the safety net): remove them so nothing reads stale files.
    for name in [old.name, old.name + "-wal", old.name + "-shm", old.name + "-journal"] + names:
        (db.DATA_DIR / name).unlink(missing_ok=True)
    if env == "production" and (db.DATA_DIR / "reviews").is_dir():
        shutil.rmtree(db.DATA_DIR / "reviews", ignore_errors=True)
    print(f"[households] upgrade done: household 1 is in {folder.relative_to(db.DATA_DIR)}", flush=True)


# --- households ---------------------------------------------------------------------------------------------------

def ids(env: str) -> list[int]:
    conn = db.server(env)
    try:
        return [r[0] for r in conn.execute("SELECT id FROM households ORDER BY id")]
    finally:
        conn.close()


def default_id(env: str) -> int:
    """The household to use when none was chosen: the only one, or an error when there are several."""
    found = ids(env)
    if len(found) == 1:
        return found[0]
    if not found:
        raise db.NoHousehold("There are no households on this install.")
    raise db.NoHousehold("This install has several households, so say which one: --household <id> on the command line "
                         "(`fin.py households` lists them).")


def get(sconn, hid: int) -> dict | None:
    r = sconn.execute("SELECT * FROM households WHERE id = ?", (hid,)).fetchone()
    return dict(r) if r else None


def all_households(sconn) -> list[dict]:
    return [dict(r) for r in sconn.execute("SELECT * FROM households ORDER BY id")]


def create(env: str, name: str, owner_sub: str | None = None) -> int:
    """A new, empty household (its own folder and database), with `owner_sub` as its owner."""
    name = clean_name(name)
    sconn = db.server(env)
    try:
        with sconn:
            hid = sconn.execute("INSERT INTO households (name) VALUES (?)", (name,)).lastrowid
        try:
            folder = db.household_dir(env, hid)
            if folder.exists():   # a leftover from a household deleted by hand: never reuse its files
                shutil.rmtree(folder)
            folder.mkdir(parents=True)
            os.chmod(folder, 0o700)
            with db.use_household(hid):
                db.connect(env).close()
        except Exception:
            with sconn:
                sconn.execute("DELETE FROM households WHERE id = ?", (hid,))
            raise
        if owner_sub:
            with sconn:
                sconn.execute("INSERT OR REPLACE INTO memberships (user_sub, household_id, role) VALUES (?, ?, 'owner')",
                              (owner_sub, hid))
        return hid
    finally:
        sconn.close()


def rename(sconn, hid: int, name: str) -> None:
    with sconn:
        sconn.execute("UPDATE households SET name = ? WHERE id = ?", (clean_name(name), hid))


def delete(env: str, hid: int) -> list[str]:
    """Delete a household and everything in it. Returns the emails of its people (to tell them / end sessions).
    The last household on an install can't be deleted."""
    sconn = db.server(env)
    try:
        if not get(sconn, hid):
            raise HouseholdError("That household no longer exists.")
        if sconn.execute("SELECT COUNT(*) FROM households").fetchone()[0] <= 1:
            raise HouseholdError("This is the only household on the install, so it can't be deleted.")
        emails = [r[0] for r in sconn.execute(
            "SELECT u.email FROM memberships m JOIN users u ON u.sub = m.user_sub WHERE m.household_id = ?", (hid,)) if r[0]]
        with sconn:
            sconn.execute("DELETE FROM api_tokens WHERE household_id = ?", (hid,))
            sconn.execute("DELETE FROM pairing_codes WHERE household_id = ?", (hid,))
            sconn.execute("UPDATE web_sessions SET household_id = NULL WHERE household_id = ?", (hid,))
            sconn.execute("UPDATE users SET last_household = NULL WHERE last_household = ?", (hid,))
            sconn.execute("DELETE FROM ai_spend WHERE household_id = ?", (hid,))
            sconn.execute("DELETE FROM households WHERE id = ?", (hid,))   # memberships, routes, invites go with it
        shutil.rmtree(db.household_dir(env, hid), ignore_errors=True)
        return emails
    finally:
        sconn.close()


def remove_user(sconn, sub: str) -> str | None:
    """Take someone off the server: their memberships, sign-ins, apps and (local) account. Refused while they are a
    household's only owner (make someone else owner, or delete it, first) or the last admin. Returns their email."""
    u = user(sconn, sub)
    if not u:
        raise HouseholdError("That person is no longer on this server.")
    for m in memberships(sconn, sub):
        if m["role"] == "owner" and owners(sconn, m["id"]) <= 1:
            raise HouseholdError(f"They're the only owner of {m['name']}: make someone else its owner, or delete it, first.")
    if u["admin"] and sconn.execute("SELECT COUNT(*) FROM users WHERE admin = 1").fetchone()[0] <= 1:
        raise HouseholdError("They're the only admin. Make someone else an admin first.")
    with sconn:
        for t in ("memberships", "web_sessions", "api_tokens", "pairing_codes"):
            sconn.execute(f"DELETE FROM {t} WHERE user_sub = ?", (sub,))
        if sub.startswith("local:"):
            sconn.execute("DELETE FROM local_users WHERE id = ?", (int(sub.split(":", 1)[1]),))
        sconn.execute("DELETE FROM users WHERE sub = ?", (sub,))
    return u["email"]


def note_sync(env: str, hid: int) -> None:
    """Keep the household's last sync time and file size on the server side, for the Admin page."""
    try:
        size = sum(p.stat().st_size for p in db.household_dir(env, hid).rglob("*") if p.is_file())
    except OSError:
        size = None
    sconn = db.server(env)
    try:
        with sconn:
            sconn.execute("UPDATE households SET last_sync = datetime('now'), size_bytes = ? WHERE id = ?", (size, hid))
    finally:
        sconn.close()


# --- people and memberships ---------------------------------------------------------------------------------------

def ensure_user(sconn, sub: str, email: str | None, name: str | None, verified: bool | None = None) -> dict:
    """Record (or refresh) someone who just signed in. `verified`: whether an identity provider vouches for the email
    (None keeps what was recorded). Only a vouched-for email counts for ADMIN_EMAILS and for invitations waiting by
    email: a local account's email is whatever its owner typed."""
    email = (email or "").strip().lower() or None
    with sconn:
        sconn.execute("""INSERT INTO users (sub, email, name, verified, last_seen) VALUES (?, ?, ?, COALESCE(?, 0), ?)
                         ON CONFLICT(sub) DO UPDATE SET email = COALESCE(excluded.email, email),
                           name = COALESCE(excluded.name, name), verified = COALESCE(?, verified),
                           last_seen = excluded.last_seen""",
                      (sub, email, name, None if verified is None else int(verified), int(time.time()),
                       None if verified is None else int(verified)))
        row = sconn.execute("SELECT * FROM users WHERE sub = ?", (sub,)).fetchone()
        if row["email"] and row["verified"] and row["email"] in admin_emails():
            sconn.execute("UPDATE users SET admin = 1 WHERE sub = ?", (sub,))
    return dict(sconn.execute("SELECT * FROM users WHERE sub = ?", (sub,)).fetchone())


def user(sconn, sub: str) -> dict | None:
    r = sconn.execute("SELECT * FROM users WHERE sub = ?", (sub,)).fetchone()
    return dict(r) if r else None


def is_admin(sconn, sub: str) -> bool:
    r = sconn.execute("SELECT admin FROM users WHERE sub = ?", (sub,)).fetchone()
    return bool(r and r[0])


def any_admin(sconn) -> bool:
    return bool(sconn.execute("SELECT 1 FROM users WHERE admin = 1 LIMIT 1").fetchone())


def set_admin(sconn, sub: str, on: bool) -> None:
    if not on and is_admin(sconn, sub) and sconn.execute("SELECT COUNT(*) FROM users WHERE admin = 1").fetchone()[0] <= 1:
        raise HouseholdError("There must be at least one admin.")
    with sconn:
        sconn.execute("UPDATE users SET admin = ? WHERE sub = ?", (int(bool(on)), sub))


def memberships(sconn, sub: str) -> list[dict]:
    """The households `sub` belongs to: [{id, name, role}], oldest first."""
    return [dict(r) for r in sconn.execute(
        """SELECT h.id, h.name, m.role FROM memberships m JOIN households h ON h.id = m.household_id
           WHERE m.user_sub = ? ORDER BY h.id""", (sub,))]


def role_of(sconn, sub: str, hid: int | None) -> str | None:
    if hid is None:
        return None
    r = sconn.execute("SELECT role FROM memberships WHERE user_sub = ? AND household_id = ?", (sub, hid)).fetchone()
    return r[0] if r else None


def members(sconn, hid: int) -> list[dict]:
    """A household's people: [{sub, email, name, role, admin, local_id, locked, created_at}]."""
    now = int(time.time())
    out = []
    for r in sconn.execute("""SELECT u.sub, u.email, u.name, u.admin, m.role, m.added_at AS created_at
                              FROM memberships m JOIN users u ON u.sub = m.user_sub
                              WHERE m.household_id = ? ORDER BY m.added_at, u.sub""", (hid,)):
        row = dict(r)
        row["local_id"] = int(row["sub"][6:]) if row["sub"].startswith("local:") else None
        lu = sconn.execute("SELECT locked_until FROM local_users WHERE id = ?", (row["local_id"],)).fetchone() \
            if row["local_id"] is not None else None
        row["locked"] = bool(lu and lu[0] > now)
        out.append(row)
    return out


def owners(sconn, hid: int) -> int:
    return sconn.execute("SELECT COUNT(*) FROM memberships WHERE household_id = ? AND role = 'owner'", (hid,)).fetchone()[0]


def add_member(sconn, sub: str, hid: int, role: str) -> None:
    if role not in ROLES:
        raise HouseholdError("Pick owner, member or viewer.")
    with sconn:
        sconn.execute("""INSERT INTO memberships (user_sub, household_id, role) VALUES (?, ?, ?)
                         ON CONFLICT(user_sub, household_id) DO UPDATE SET role = excluded.role""", (sub, hid, role))


def set_role(sconn, sub: str, hid: int, role: str) -> None:
    if role not in ROLES:
        raise HouseholdError("Pick owner, member or viewer.")
    old = role_of(sconn, sub, hid)
    if old is None:
        raise HouseholdError("That person is no longer in this household.")
    if old == "owner" and role != "owner" and owners(sconn, hid) <= 1:
        raise HouseholdError("There must be at least one owner.")
    with sconn:
        sconn.execute("UPDATE memberships SET role = ? WHERE user_sub = ? AND household_id = ?", (role, sub, hid))


def remove_member(sconn, sub: str, hid: int) -> None:
    """Take someone out of a household (their devices paired in it stop working). The last owner can't leave."""
    old = role_of(sconn, sub, hid)
    if old is None:
        raise HouseholdError("That person is no longer in this household.")
    if old == "owner" and owners(sconn, hid) <= 1:
        raise HouseholdError("There must be at least one owner. Make someone else an owner first, or delete the household.")
    with sconn:
        sconn.execute("DELETE FROM memberships WHERE user_sub = ? AND household_id = ?", (sub, hid))
        sconn.execute("DELETE FROM api_tokens WHERE user_sub = ? AND household_id = ?", (sub, hid))
        sconn.execute("UPDATE web_sessions SET household_id = NULL WHERE user_sub = ? AND household_id = ?", (sub, hid))


def pick(sconn, sub: str, wanted: int | None) -> tuple[int | None, str | None]:
    """The household to show `sub`: `wanted` if they belong to it, else the one they used last, else their first.
    Returns (household id, role), or (None, None) for someone in no household."""
    for hid in (wanted, (user(sconn, sub) or {}).get("last_household")):
        role = role_of(sconn, sub, hid)
        if role:
            return hid, role
    found = memberships(sconn, sub)
    return (found[0]["id"], found[0]["role"]) if found else (None, None)


def remember(sconn, sub: str, hid: int) -> None:
    with sconn:
        sconn.execute("UPDATE users SET last_household = ? WHERE sub = ?", (hid, sub))


# --- invitations -------------------------------------------------------------------------------------------------
# By email. Someone without an account gets a link (local sign-in) or simply signs in (identity provider); someone
# who has one sees the invitation after signing in and accepts it there. Someone who belongs to no household yet
# accepts what's waiting for them automatically when they sign in.

def invite(env: str, sconn, email: str, name: str | None, kind: str, household_id: int | None, role: str,
           created_by: str | None) -> str | None:
    """Invite someone to join `household_id` (kind "join") or to a household of their own ("new").
    With local accounts it returns the link code: the link creates the account, or, for someone who has one, lets
    them accept once signed in as that email (the link is the proof: a local account's email isn't checked by
    anyone). With an identity provider it returns None: the invitation waits for that (vouched-for) email."""
    import localauth
    email = localauth.clean_email(email)
    if kind == "join":
        if not get(sconn, household_id):
            raise HouseholdError("That household no longer exists.")
        u = sconn.execute("SELECT sub FROM users WHERE email = ?", (email,)).fetchone()
        if u and role_of(sconn, u[0], household_id):
            raise HouseholdError("They're already in this household.")
    elif kind != "new":
        raise HouseholdError("That invitation doesn't say what it's for.")
    else:
        household_id = None
    local = auth_mode() == "local"
    hours = localauth.INVITE_HOURS if local else 14 * 24   # waiting for a sign-in can take longer than a link
    code = localauth.create_invite(sconn, email, name, role, created_by, hours=hours, kind=kind, household_id=household_id)
    return code if local else None


def waiting_for(sconn, sub: str) -> list[dict]:
    """The invitations waiting for this person's email, if an identity provider vouches for it (else none: they use
    the link they were sent)."""
    u = user(sconn, sub)
    return invitations_for(sconn, u["email"]) if u and u["verified"] else []


def invitations_for(sconn, email: str | None) -> list[dict]:
    """What's waiting for this email: [{kind, household_id, household, role, name}]. Only for a vouched-for email
    (waiting_for)."""
    if not email:
        return []
    return [dict(r) for r in sconn.execute(
        """SELECT i.kind, i.household_id, h.name AS household, i.role, i.name FROM local_invites i
           LEFT JOIN households h ON h.id = i.household_id
           WHERE i.email = ? AND i.kind IN ('join', 'new') AND i.expires_at >= ?""",
        ((email or "").strip().lower(), int(time.time())))]


def default_name(name: str | None, email: str | None) -> str:
    """A new household's name until someone changes it: "Alex's household"."""
    first = (str(name or "").split() or [(email or "").split("@")[0]] or [""])[0]
    return f"{first}'s household" if first else "My household"


def accept_invite(env: str, sconn, sub: str, email: str | None, name: str | None, inv: dict) -> int | None:
    """Give someone what an invitation says: the first household and admin ("setup"), a household to join ("join"),
    or a new household of their own ("new"). Returns the household id ("reset" has none)."""
    ensure_user(sconn, sub, email, name)
    kind = inv.get("kind")
    if kind == "setup":
        first = sconn.execute("SELECT MIN(id) FROM households").fetchone()[0]
        unnamed = not members(sconn, first) and get(sconn, first)["name"] == "Household"
        add_member(sconn, sub, first, "owner")
        with sconn:
            sconn.execute("UPDATE users SET admin = 1 WHERE sub = ?", (sub,))
            if unnamed:   # a new install's first household takes its first owner's name
                sconn.execute("UPDATE households SET name = ? WHERE id = ?", (default_name(name, email), first))
        return first
    if kind == "join":
        if not get(sconn, inv["household_id"]):
            raise HouseholdError("The household you were invited to no longer exists.")
        if not role_of(sconn, sub, inv["household_id"]):
            add_member(sconn, sub, inv["household_id"], inv["role"])
        return inv["household_id"]
    if kind == "new":
        return create(env, default_name(name, email), owner_sub=sub)
    return None


def accept_waiting(env: str, sconn, sub: str, email: str | None, name: str | None, kind: str, household_id: int | None) -> int | None:
    """Accept one invitation waiting for this person's email, which an identity provider vouches for."""
    u = user(sconn, sub)
    if not (u and u["verified"] and u["email"] == (email or "").strip().lower()):
        raise HouseholdError("Open the invitation link you were sent.")
    email = (email or "").strip().lower()
    r = sconn.execute("""SELECT code_hash, kind, household_id, role FROM local_invites WHERE email = ? AND kind = ?
                         AND household_id IS ? AND expires_at >= ?""", (email, kind, household_id, int(time.time()))).fetchone()
    if not r:
        raise HouseholdError("That invitation has expired or was withdrawn.")
    hid = accept_invite(env, sconn, sub, email, name, dict(r))
    with sconn:
        sconn.execute("DELETE FROM local_invites WHERE code_hash = ?", (r["code_hash"],))
    return hid


def decline_waiting(sconn, email: str | None, kind: str, household_id: int | None) -> None:
    with sconn:
        sconn.execute("DELETE FROM local_invites WHERE email = ? AND kind = ? AND household_id IS ?",
                      ((email or "").strip().lower(), kind, household_id))


def can_reset(sconn, by_sub: str, target_sub: str) -> bool:
    """May `by_sub` give `target_sub` a new password and authenticator? An admin always; an owner only for someone
    whose every household they own, so nobody can take over an account that's also in someone else's household."""
    if is_admin(sconn, by_sub):
        return True
    if is_admin(sconn, target_sub):
        return False
    theirs = memberships(sconn, target_sub)
    return bool(theirs) and all(role_of(sconn, by_sub, h["id"]) == "owner" for h in theirs)


# --- install settings ---------------------------------------------------------------------------------------------

def setting(sconn, key: str, default: str | None = None) -> str | None:
    r = sconn.execute("SELECT value FROM server_settings WHERE key = ?", (key,)).fetchone()
    return r[0] if r else default


def set_setting(sconn, key: str, value: str) -> None:
    with sconn:
        sconn.execute("INSERT INTO server_settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                      (key, str(value)))


def signup_mode(sconn) -> str:
    mode = setting(sconn, "signup", "invite")
    return mode if mode in SIGNUP_MODES else "invite"


def set_signup_mode(sconn, mode: str) -> None:
    if mode not in SIGNUP_MODES:
        raise HouseholdError("Pick invite-only, open, or join the first household.")
    set_setting(sconn, "signup", mode)


# --- routes: callbacks that arrive without a sign-in ---------------------------------------------------------------

def route_add(sconn, kind: str, key: str, hid: int) -> None:
    with sconn:
        sconn.execute("DELETE FROM routes WHERE created_at < ?", (int(time.time()) - 7 * 86400,))
        sconn.execute("INSERT OR REPLACE INTO routes (kind, key, household_id, created_at) VALUES (?, ?, ?, ?)",
                      (kind, key, hid, int(time.time())))


def route_find(sconn, kind: str, key: str) -> int | None:
    r = sconn.execute("SELECT household_id FROM routes WHERE kind = ? AND key = ?", (kind, key)).fetchone()
    return r[0] if r else None


# --- paid services: who may use the server's keys -------------------------------------------------------------------
# Plaid, the Ask tab and the monthly review run on keys the person running the server pays for. By default every
# household may use them; the admin can limit each to the households they pick. Bank links a household brings
# itself (files, SimpleFIN, Enable Banking with its own registration) are never limited.
SERVICES = {"plaid": "Plaid bank links", "ask": "Ask and category suggestions (AI)", "review": "Monthly written review (AI)"}


def service_access(sconn, service: str) -> str | list[int]:
    """"all", or the ids of the households that may use `service`."""
    import json
    raw = setting(sconn, f"access:{service}", "all")
    if raw == "all":
        return "all"
    try:
        return sorted({int(x) for x in json.loads(raw)})
    except (ValueError, TypeError):
        return "all"


def set_service_access(sconn, service: str, value) -> None:
    import json
    if service not in SERVICES:
        raise HouseholdError("Unknown service.")
    if value == "all":
        set_setting(sconn, f"access:{service}", "all")
        return
    try:
        ids_ = sorted({int(x) for x in value})
    except (TypeError, ValueError):
        raise HouseholdError("Pick households by their number.") from None
    set_setting(sconn, f"access:{service}", json.dumps(ids_))


def may_use(env: str, service: str, hid: int | None = None) -> bool:
    """Whether the current household (or `hid`) may use one of the server's paid services."""
    sconn = db.server(env)
    try:
        allowed = service_access(sconn, service)
        if allowed == "all":
            return True
        hid = hid if hid is not None else db.current_household()
        if hid is None:
            hid = default_id(env)
        return hid in allowed
    finally:
        sconn.close()


# --- AI spending across households ------------------------------------------------------------------------------------
# Each household's AI spending lives in its own database; the server keeps one running figure per household and
# month (updated whenever that household's budget is checked) so a server-wide limit needs no other household's data.

def server_ai_budget() -> float:
    try:
        return max(0.0, float(os.environ.get("AI_SERVER_MONTHLY_BUDGET") or 0))
    except ValueError:
        return 0.0


def note_ai_spend(env: str, spent: float, hid: int | None = None) -> float:
    """Record this household's spending so far this month; return the whole server's this month."""
    month = datetime.date.today().strftime("%Y-%m")
    hid = hid if hid is not None else db.current_household()
    sconn = db.server(env)
    try:
        if hid is not None:
            with sconn:
                sconn.execute("""INSERT INTO ai_spend (household_id, month, cost) VALUES (?, ?, ?)
                                 ON CONFLICT(household_id, month) DO UPDATE SET cost = excluded.cost""", (hid, month, float(spent)))
        return float(sconn.execute("SELECT COALESCE(SUM(cost), 0) FROM ai_spend WHERE month = ?", (month,)).fetchone()[0])
    finally:
        sconn.close()


def ai_spend_by_household(sconn) -> dict[int, float]:
    month = datetime.date.today().strftime("%Y-%m")
    return {r[0]: round(r[1], 2) for r in sconn.execute("SELECT household_id, cost FROM ai_spend WHERE month = ?", (month,))}
