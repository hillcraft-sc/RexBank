"""Local sign-in: email, password and an authenticator code, with no outside identity service.

Used when OIDC_ISSUER isn't set (or AUTH_MODE=local). Built only from the standard library
and `cryptography`, which the app already needs.

  Passwords      scrypt (N=2**15, r=8, p=1), 12+ characters, checked against a short list of
                 the worst. Never stored or logged in clear.
  Second step    an authenticator app (TOTP, RFC 6238: 6 digits, 30 seconds, one step of
                 tolerance). Required for everyone; a code can't be used twice. Eight one-time
                 recovery codes are shown once at enrolment.
  Lock-out       5 wrong tries lock the account for 15 minutes; each further wrong try after it
                 reopens doubles the lock (up to a day). A correct sign-in clears the count. While locked, even the right password gets the same
                 "didn't match" answer. Unknown addresses cost the same time as known ones.
  Accounts       made only from an invitation link (valid 48 hours, one use). The very first
                 owner uses a setup code printed in the server log at start-up, so a fresh
                 install can't be claimed by whoever finds it first. An invitation says what
                 its person gets (households.py): join a household, a household of their own,
                 or, for the setup code, the first household and the Admin page.
  Roles          per household, in households.py: owner (everything, including people),
                 member (everything else), viewer (look, don't change).

Everything here lives in the server database (db.server), not in any household's.

The authenticator secret is stored encrypted with a key made from LOCAL_AUTH_KEY (or
SESSION_SECRET), so a copy of the database alone can't generate codes. Changing that key
means everyone must be re-invited.
"""

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import struct
import time

from cryptography.fernet import Fernet, InvalidToken

ROLES = ("owner", "member", "viewer")
INVITE_HOURS = 48
MAX_FAILS = 5
LOCK_SECONDS = 15 * 60
MAX_LOCK = 24 * 3600
SCRYPT_LOG2_N = 15
EMAIL = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,255}\.[^@\s]{2,}$")
WORST = {"password1234", "123456789012", "qwertyuiop12", "iloveyou1234", "letmein123456", "administrator", "welcome12345",
         "changeme1234", "passwordpassword", "123412341234", "abcdefghijkl", "1q2w3e4r5t6y"}


class AuthError(ValueError):
    """Bad input. The message is safe to show."""


# --- passwords -----------------------------------------------------------------------------------------------

def hash_password(pw: str) -> str:
    salt = secrets.token_bytes(16)
    h = hashlib.scrypt(pw.encode(), salt=salt, n=2 ** SCRYPT_LOG2_N, r=8, p=1, maxmem=128 * 1024 * 1024, dklen=32)
    return f"scrypt${SCRYPT_LOG2_N}$8$1${base64.b64encode(salt).decode()}${base64.b64encode(h).decode()}"


def verify_password(pw: str, stored: str) -> bool:
    try:
        _, n, r, p, salt, want = stored.split("$")
        h = hashlib.scrypt(pw.encode(), salt=base64.b64decode(salt), n=2 ** int(n), r=int(r), p=int(p),
                           maxmem=128 * 1024 * 1024, dklen=32)
        return hmac.compare_digest(h, base64.b64decode(want))
    except (ValueError, TypeError):
        return False


_DUMMY = None


def _dummy_hash() -> str:
    global _DUMMY
    if _DUMMY is None:
        _DUMMY = hash_password(secrets.token_urlsafe(16))
    return _DUMMY


def check_password(pw: str, email: str = "") -> None:
    if not isinstance(pw, str) or len(pw) < 12:
        raise AuthError("Use at least 12 characters. A few random words make a good password.")
    if len(pw) > 200:
        raise AuthError("That password is too long (200 characters at most).")
    low = pw.lower().replace(" ", "")
    if len(set(pw)) < 5 or low in WORST:
        raise AuthError("That password is too easy to guess. Pick something else.")
    local = email.split("@")[0].lower()
    if email and (low == email.lower() or (len(local) >= 4 and local in low)):
        raise AuthError("Don't use your email address in your password.")


# --- authenticator codes ---------------------------------------------------------------------------------------

def new_secret() -> str:
    return base64.b32encode(secrets.token_bytes(20)).decode()


def invite_secret(code: str, key: bytes | None = None) -> str:
    """The authenticator secret shown for an invitation: derived from the code, so the page can be
    reloaded and the secret stays the same until the code is used."""
    mac = hmac.new(key or _key_bytes(), b"invite-totp:" + code.encode(), hashlib.sha256).digest()
    return base64.b32encode(mac[:20]).decode()


def totp(secret: str, step: int) -> str:
    key = base64.b32decode(secret)
    h = hmac.new(key, struct.pack(">Q", step), hashlib.sha1).digest()
    o = h[-1] & 0x0F
    return f"{(struct.unpack('>I', h[o:o + 4])[0] & 0x7FFFFFFF) % 10 ** 6:06d}"


def check_totp(secret: str, code: str, after_step: int = 0, now: float | None = None) -> int | None:
    """The step the code belongs to (so it can be remembered and not reused), or None."""
    code = re.sub(r"\s", "", code or "")
    if not re.fullmatch(r"\d{6}", code):
        return None
    cur = int((now if now is not None else time.time()) // 30)
    for step in (cur, cur - 1, cur + 1):
        if step > after_step and hmac.compare_digest(totp(secret, step), code):
            return step
    return None


def otpauth_uri(secret: str, email: str, issuer: str) -> str:
    from urllib.parse import quote
    return f"otpauth://totp/{quote(issuer)}:{quote(email)}?secret={secret}&issuer={quote(issuer)}&algorithm=SHA1&digits=6&period=30"


def _key_bytes() -> bytes:
    raw = os.environ.get("LOCAL_AUTH_KEY") or os.environ.get("SESSION_SECRET") or ""
    if not raw:
        raise SystemExit("SESSION_SECRET (or LOCAL_AUTH_KEY) must be set for local sign-in.")
    return hashlib.sha256(b"rexbank-local-auth:" + raw.encode()).digest()


def _fernet() -> Fernet:
    return Fernet(base64.urlsafe_b64encode(_key_bytes()))


def _seal(secret: str) -> str:
    return _fernet().encrypt(secret.encode()).decode()


def _open(sealed: str) -> str | None:
    try:
        return _fernet().decrypt(sealed.encode()).decode()
    except (InvalidToken, ValueError):
        return None


# --- recovery codes --------------------------------------------------------------------------------------------

def new_recovery_codes() -> list[str]:
    alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    return ["".join(secrets.choice(alphabet) for _ in range(4)) + "-" + "".join(secrets.choice(alphabet) for _ in range(4))
            for _ in range(8)]


def _rhash(code: str) -> str:
    return hashlib.sha256(re.sub(r"[\s-]", "", code).upper().encode()).hexdigest()


# --- invitations -----------------------------------------------------------------------------------------------------

def _chash(code: str) -> str:
    return hashlib.sha256(code.encode()).hexdigest()


def clean_email(email: str) -> str:
    email = (email or "").strip().lower()
    if not EMAIL.match(email):
        raise AuthError("That doesn't look like an email address.")
    return email


KINDS = ("setup", "join", "new", "reset")


def create_invite(conn, email: str | None, name: str | None, role: str, created_by: str | None = None, hours: float = INVITE_HOURS,
                  kind: str = "join", household_id: int | None = None) -> str:
    """A one-time code. kind "join" (needs the household) and "new" (a household of their own, made when accepted) are
    for someone without an account, or for someone with one to accept while signed in as that email (server.py); only
    "reset" gives an existing account a new password and authenticator, so an invitation can't be used to take over
    someone's account. "setup" is the first-run link."""
    if role not in ROLES:
        raise AuthError("Pick owner, member or viewer.")
    if kind not in KINDS or (kind == "join") != (household_id is not None):
        raise AuthError("That invitation doesn't say what it's for.")
    email = clean_email(email) if email else None
    name = " ".join((name or "").split())[:40] or None
    code = secrets.token_urlsafe(24)
    with conn:
        conn.execute("DELETE FROM local_invites WHERE expires_at < ?", (int(time.time()),))
        if email:   # one open invitation per person and household (a new one replaces it)
            conn.execute("DELETE FROM local_invites WHERE email = ? AND kind = ? AND household_id IS ?", (email, kind, household_id))
        conn.execute("""INSERT INTO local_invites (code_hash, email, name, role, expires_at, created_by, kind, household_id)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                     (_chash(code), email, name, role, int(time.time() + hours * 3600), created_by, kind, household_id))
    return code


def get_invite(conn, code: str) -> dict | None:
    r = conn.execute("SELECT email, name, role, expires_at, kind, household_id FROM local_invites WHERE code_hash = ?",
                     (_chash(code or ""),)).fetchone()
    return dict(r) if r and r["expires_at"] >= time.time() else None


def use_invite(conn, code: str) -> None:
    """Remove an invitation once it has been used."""
    with conn:
        conn.execute("DELETE FROM local_invites WHERE code_hash = ?", (_chash(code or ""),))


def user_count(conn) -> int:
    return conn.execute("SELECT COUNT(*) FROM local_users").fetchone()[0]


def bootstrap_code(conn) -> str | None:
    """While there are no accounts, make (and return) a fresh first-owner setup code. None once someone exists."""
    if user_count(conn):
        return None
    with conn:
        conn.execute("DELETE FROM local_invites WHERE kind = 'setup'")
    return create_invite(conn, None, None, "owner", "setup", hours=24, kind="setup")


def redeem(conn, code: str, email: str | None, name: str | None, password: str, totp_code: str) -> tuple[dict, list[str]]:
    """Create the account (or reset an existing one) from an invitation. Returns (user, recovery codes to show once);
    user["invite"] is the invitation, for the caller to give its household (households.accept_invite)."""
    inv = get_invite(conn, code)
    if not inv:
        raise AuthError("This link has expired or was already used. Ask for a new one.")
    email = inv["email"] or clean_email(email or "")
    name = " ".join(((inv["name"] or name) or "").split())[:40] or email.split("@")[0]
    exists = conn.execute("SELECT 1 FROM local_users WHERE email = ?", (email,)).fetchone()
    if inv["kind"] == "reset" and not exists:
        raise AuthError("This link was for resetting an account that no longer exists. Ask for a new one.")
    if inv["kind"] != "reset" and exists:
        raise AuthError("There's already an account for this email. Sign in with it instead; the invitation waits for you there.")
    check_password(password, email)
    secret = invite_secret(code)
    step = check_totp(secret, totp_code)
    if step is None:
        raise AuthError("That code didn't match. Check the code your authenticator app shows now.")
    recovery = new_recovery_codes()
    row = (email, name, hash_password(password), _seal(secret), step, json.dumps([_rhash(c) for c in recovery]))
    with conn:
        old = conn.execute("SELECT id FROM local_users WHERE email = ?", (email,)).fetchone()
        if old:
            conn.execute("""UPDATE local_users SET name = ?, pw_hash = ?, totp_secret = ?, totp_last_step = ?, recovery = ?,
                            failed = 0, locked_until = 0 WHERE id = ?""", (row[1], row[2], row[3], row[4], row[5], old["id"]))
            uid = old["id"]
        else:
            uid = conn.execute("""INSERT INTO local_users (email, name, pw_hash, totp_secret, totp_last_step, recovery)
                                  VALUES (?, ?, ?, ?, ?, ?)""", row).lastrowid
        conn.execute("DELETE FROM local_invites WHERE code_hash = ?", (_chash(code),))
    return {"id": uid, "sub": f"local:{uid}", "email": email, "name": name, "role": inv["role"], "reset": bool(old),
            "invite": inv}, recovery


# --- sign in -------------------------------------------------------------------------------------------------------------

FAILED = "Email, password or code didn't match."


def sign_in(conn, email: str, password: str, code: str, now: float | None = None) -> tuple[dict | None, str | None]:
    """(user, None) on success, else (None, a message safe to show). Wrong tries are counted and locked."""
    now = int(now if now is not None else time.time())
    try:
        email = clean_email(email)
    except AuthError:
        verify_password(password or "", _dummy_hash())
        return None, FAILED
    u = conn.execute("SELECT * FROM local_users WHERE email = ?", (email,)).fetchone()
    if u is None:
        verify_password(password or "", _dummy_hash())  # same cost as a real check
        return None, FAILED
    import demomode
    demo_user = demomode.is_demo_user(u["email"])   # a public demo's shared account: no code, and never locked out
    locked = u["locked_until"] > now and not demo_user
    ok = verify_password(password or "", u["pw_hash"])
    secret = _open(u["totp_secret"])
    step = check_totp(secret, code, u["totp_last_step"], now) if secret and ok else None
    if demo_user and ok:
        step = u["totp_last_step"] + 1
    used_recovery = False
    hashes = json.loads(u["recovery"] or "[]")
    if ok and step is None and not locked and code and re.fullmatch(r"[A-Za-z0-9]{4}-?[A-Za-z0-9]{4}", code.strip()):
        h = _rhash(code)
        if h in hashes:
            hashes.remove(h)
            with conn:
                conn.execute("UPDATE local_users SET recovery = ? WHERE id = ?", (json.dumps(hashes), u["id"]))
            used_recovery = True
    if locked or not ok or (step is None and not used_recovery):
        if not locked and not demo_user:
            fails = u["failed"] + 1
            lock = 0
            if fails >= MAX_FAILS:
                lock = now + min(MAX_LOCK, LOCK_SECONDS * 2 ** (fails - MAX_FAILS))
            with conn:
                conn.execute("UPDATE local_users SET failed = ?, locked_until = ? WHERE id = ?", (fails, lock, u["id"]))
        return None, FAILED
    with conn:
        conn.execute("UPDATE local_users SET failed = 0, locked_until = 0, totp_last_step = MAX(totp_last_step, ?) WHERE id = ?",
                     (step or 0, u["id"]))
    return {"id": u["id"], "sub": f"local:{u['id']}", "email": u["email"], "name": u["name"],
            "recovery_left": len(hashes)}, None


# --- accounts ----------------------------------------------------------------------------------------------------------
# Who belongs where, and as what, is households.py's; these are the sign-in details only.

def list_users(conn) -> list[dict]:
    return [dict(r) for r in conn.execute(
        "SELECT id, email, name, created_at, locked_until > ? AS locked FROM local_users ORDER BY id", (int(time.time()),))]


def find(conn, email: str) -> dict | None:
    r = conn.execute("SELECT id, email, name FROM local_users WHERE email = ?", ((email or "").strip().lower(),)).fetchone()
    return dict(r) if r else None


def invites_pending(conn, household_id: int | None = None) -> list[dict]:
    """Open invitations with an email: to one household, or (None) every one, for the Admin page."""
    where, args = "email IS NOT NULL AND expires_at >= ?", [int(time.time())]
    if household_id is not None:
        where += " AND household_id = ?"
        args.append(household_id)
    return [dict(r) for r in conn.execute(f"SELECT email, name, role, expires_at, kind, household_id, created_by FROM local_invites WHERE {where}", args)]


def cancel_invite(conn, email: str, household_id: int | None, kind: str = "join") -> int:
    with conn:
        return conn.execute("DELETE FROM local_invites WHERE email = ? AND kind = ? AND household_id IS ?",
                            ((email or "").strip().lower(), kind, household_id)).rowcount


def delete_user(conn, user_id: int) -> str | None:
    """Remove a sign-in account; returns its email so its sessions can be ended."""
    u = conn.execute("SELECT email FROM local_users WHERE id = ?", (user_id,)).fetchone()
    if not u:
        return None
    with conn:
        conn.execute("DELETE FROM local_users WHERE id = ?", (user_id,))
    return u["email"]
