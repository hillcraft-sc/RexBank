"""Per-device API tokens for the native apps (and anything else that can't use a browser cookie).

How a device gets one (no password is typed into the app, and no identity-provider web view is needed):
  1. A person who is signed in on the web asks for a pairing code (Banks page > Apps). The code is
     12 characters, good for 10 minutes, and works once.
  2. The app sends the code to POST /api/pair together with a device name. It gets back a token.
  3. The app sends `Authorization: Bearer <token>` on later requests.

The token is shown once; the database keeps only its SHA-256 hash, so a copy of the database can't be used
to act as a device. A token ends when someone revokes it (Banks page, or the app signing itself out),
after API_TOKEN_IDLE_DAYS without use, or API_TOKEN_MAX_DAYS after pairing. It carries a scope:
  read   look at the dashboard and ask questions (the same as the viewer role)
  write  also the small set of changes the apps need (Kakeibo plan and reflections)
The person's role still applies: a viewer's token is never more than read. Tokens never reach
sign-in, people, bank-linking or import pages, and no token can move money (see server.BEARER_*).

Tokens live in the server database (db.server). Each remembers the household it was paired in; an app may ask for
another of its person's households with the X-Household header (server.current_user checks the membership).

Environment: API_TOKEN_IDLE_DAYS (default 60), API_TOKEN_MAX_DAYS (default 365).
"""

import hashlib
import os
import secrets
import time

PREFIX = "rbk_"
PAIR_SECONDS = 10 * 60
IDLE_SECONDS = int(float(os.environ.get("API_TOKEN_IDLE_DAYS", "60")) * 86400)
MAX_SECONDS = int(float(os.environ.get("API_TOKEN_MAX_DAYS", "365")) * 86400)
TOUCH_EVERY = 3600
SCOPES = ("read", "write")
ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"  # no 0/O, 1/I/L, so a code can be read aloud or typed


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _clean_code(code: str) -> str:
    return "".join(c for c in str(code or "").upper() if c in ALPHABET)[:12]


def _purge(conn, now: int) -> None:
    conn.execute("DELETE FROM pairing_codes WHERE expires_at < ?", (now,))
    conn.execute("DELETE FROM api_tokens WHERE last_used < ? OR created_at < ?",
                 (now - IDLE_SECONDS, now - MAX_SECONDS))


def scope_for(role: str | None) -> str:
    """What a person's apps may do in a household: look at everything an app can reach, and keep the Kakeibo plan,
    unless the person is a viewer there (who can only look). There is no choice to make. Tokens are made "write"
    and each request lowers it for a viewer (server._bearer_user), since one token reaches all the person's
    households and their role can differ, or change, in each."""
    return "read" if role == "viewer" else "write"


def issue(conn, user: dict, device: str, scope: str, ip: str = "", user_agent: str = "", household_id: int | None = None) -> dict:
    """A device token for `user` ({sub, email, name}), after they have signed in some other way. Returned once.
    `household_id` is the household it shows when the app doesn't ask for one (X-Household)."""
    if scope not in SCOPES:
        raise ValueError("scope must be read or write")
    now = int(time.time())
    token = PREFIX + secrets.token_urlsafe(32)
    label = (device or "").strip()[:60] or "App"
    with conn:
        _purge(conn, now)
        cur = conn.execute("""INSERT INTO api_tokens (token_hash, user_sub, email, name, label, scope, created_at, last_used,
                                                      user_agent, ip, household_id)
                              VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                           (_hash(token), user["sub"], user.get("email"), user.get("name"), label, scope, now, now,
                            (user_agent or "")[:300], (ip or "")[:64], household_id))
    return {"token": token, "id": cur.lastrowid, "label": label, "scope": scope, "sub": user["sub"],
            "email": user.get("email"), "name": user.get("name"), "expires_at": now + MAX_SECONDS, "household_id": household_id}


def create_pairing(conn, user: dict, scope: str = "read", ttl: int | None = None, household_id: int | None = None) -> dict:
    """A one-time code for the signed-in `user` ({sub, email, name}). Returns {code, expires_in}."""
    if scope not in SCOPES:
        raise ValueError("scope must be read or write")
    ttl = ttl or PAIR_SECONDS
    now = int(time.time())
    code = "".join(secrets.choice(ALPHABET) for _ in range(12))
    with conn:
        _purge(conn, now)
        # Only a few open codes per person, so a forgotten tab doesn't pile up valid codes.
        conn.execute("""DELETE FROM pairing_codes WHERE user_sub = ? AND code_hash NOT IN
                        (SELECT code_hash FROM pairing_codes WHERE user_sub = ? ORDER BY created_at DESC LIMIT 2)""",
                     (user["sub"], user["sub"]))
        conn.execute("""INSERT INTO pairing_codes (code_hash, user_sub, email, name, scope, created_at, expires_at, household_id)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                     (_hash(code), user["sub"], user.get("email"), user.get("name"), scope, now, now + ttl, household_id))
    return {"code": f"{code[:4]}-{code[4:8]}-{code[8:]}", "expires_in": ttl, "scope": scope}


def redeem(conn, code: str, device: str, ip: str = "", user_agent: str = "") -> dict | None:
    """Trade a pairing code for a token. None for a wrong, used or expired code. The token is returned once."""
    code = _clean_code(code)
    if len(code) != 12:
        return None
    now = int(time.time())
    with conn:
        _purge(conn, now)
        row = conn.execute("SELECT * FROM pairing_codes WHERE code_hash = ?", (_hash(code),)).fetchone()
        if not row:
            return None
        conn.execute("DELETE FROM pairing_codes WHERE code_hash = ?", (row["code_hash"],))  # one use, even if what follows fails
        token = PREFIX + secrets.token_urlsafe(32)
        label = (device or "").strip()[:60] or "App"
        cur = conn.execute("""INSERT INTO api_tokens (token_hash, user_sub, email, name, label, scope, created_at, last_used,
                                                      user_agent, ip, household_id)
                              VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                           (_hash(token), row["user_sub"], row["email"], row["name"], label, row["scope"], now, now,
                            (user_agent or "")[:300], (ip or "")[:64], row["household_id"]))
    return {"token": token, "id": cur.lastrowid, "label": label, "scope": row["scope"], "sub": row["user_sub"],
            "email": row["email"], "name": row["name"], "expires_at": now + MAX_SECONDS, "household_id": row["household_id"]}


def authenticate(conn, token: str) -> dict | None:
    """The user ({sub, email, name, scope, token_id, token_hash}) a token belongs to, or None."""
    if not isinstance(token, str) or not token.startswith(PREFIX) or len(token) > 200:
        return None
    now, h = int(time.time()), _hash(token)
    row = conn.execute("SELECT * FROM api_tokens WHERE token_hash = ?", (h,)).fetchone()
    if not row:
        return None
    if row["last_used"] < now - IDLE_SECONDS or row["created_at"] < now - MAX_SECONDS:
        with conn:
            conn.execute("DELETE FROM api_tokens WHERE token_hash = ?", (h,))
        return None
    if now - row["last_used"] >= TOUCH_EVERY:
        with conn:
            conn.execute("UPDATE api_tokens SET last_used = ? WHERE token_hash = ?", (now, h))
    return {"sub": row["user_sub"], "email": row["email"], "name": row["name"], "scope": row["scope"],
            "token_id": row["id"], "token_hash": h, "label": row["label"], "household": row["household_id"]}


def list_for(conn, user_sub: str, current_hash: str | None = None) -> list[dict]:
    now = int(time.time())
    rows = conn.execute("""SELECT id, token_hash, label, scope, created_at, last_used, ip FROM api_tokens
                           WHERE user_sub = ? AND last_used >= ? AND created_at >= ? ORDER BY last_used DESC""",
                        (user_sub, now - IDLE_SECONDS, now - MAX_SECONDS)).fetchall()
    return [{"id": r["id"], "label": r["label"], "scope": r["scope"], "paired": r["created_at"],
             "last_used": r["last_used"], "ip": r["ip"],
             "expires": min(r["last_used"] + IDLE_SECONDS, r["created_at"] + MAX_SECONDS),
             "current": r["token_hash"] == current_hash} for r in rows]


def revoke(conn, user_sub: str, token_id: int) -> int:
    """End one of this person's tokens."""
    with conn:
        return conn.execute("DELETE FROM api_tokens WHERE user_sub = ? AND id = ?", (user_sub, int(token_id))).rowcount


def revoke_hash(conn, token_hash: str) -> int:
    with conn:
        return conn.execute("DELETE FROM api_tokens WHERE token_hash = ?", (token_hash,)).rowcount


def revoke_all(conn, user_sub: str | None = None, email: str | None = None) -> int:
    """End every token, or all of one person's (by sign-in id or email). Also drops their open pairing codes."""
    with conn:
        where, args = "", ()
        if user_sub:
            where, args = " WHERE user_sub = ?", (user_sub,)
        elif email:
            where, args = " WHERE lower(email) = lower(?)", (email,)
        conn.execute("DELETE FROM pairing_codes" + where, args)
        return conn.execute("DELETE FROM api_tokens" + where, args).rowcount
