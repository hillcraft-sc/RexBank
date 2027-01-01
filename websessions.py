"""Server-side sign-in sessions (security audit F5).

The browser's signed cookie holds only a random session id; the database holds
its SHA-256 hash, who it belongs to, its CSRF token and when it was last used.
A session ends when someone signs out (the row is deleted, so a copied cookie
stops working), after SESSION_IDLE_HOURS without use, or SESSION_MAX_DAYS after
sign-in, whichever comes first. People can end their other sessions from the
Banks page; `fin.py signout-all` ends everyone's.

Environment:
  SESSION_IDLE_HOURS  default 12
  SESSION_MAX_DAYS    default 7
"""

import hashlib
import os
import re
import secrets
import time

import db

IDLE_SECONDS = int(float(os.environ.get("SESSION_IDLE_HOURS", "12")) * 3600)
MAX_SECONDS = int(float(os.environ.get("SESSION_MAX_DAYS", "7")) * 86400)
TOUCH_EVERY = 300  # write last_seen at most every 5 minutes per session


def _hash(sid: str) -> str:
    return hashlib.sha256(sid.encode()).hexdigest()


def _purge(conn, now: int) -> None:
    conn.execute("DELETE FROM web_sessions WHERE last_seen < ? OR created_at < ?",
                 (now - IDLE_SECONDS, now - MAX_SECONDS))


def create(env: str, user: dict, user_agent: str = "", ip: str = "", household_id: int | None = None) -> str:
    """Start a session for a freshly signed-in user, looking at `household_id`. Returns the raw id for the cookie."""
    sid, now = secrets.token_urlsafe(32), int(time.time())
    conn = db.server(env)
    try:
        with conn:
            _purge(conn, now)
            conn.execute("""INSERT INTO web_sessions (id_hash, user_sub, email, name, csrf, created_at, last_seen,
                                                      user_agent, ip, household_id)
                            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                         (_hash(sid), user["sub"], user.get("email"), user.get("name"), secrets.token_urlsafe(32),
                          now, now, (user_agent or "")[:300], (ip or "")[:64], household_id))
    finally:
        conn.close()
    return sid


def get(env: str, sid: str | None) -> dict | None:
    """The signed-in user for a cookie's session id, or None if it ended or expired."""
    if not sid or not isinstance(sid, str):
        return None
    now, h = int(time.time()), _hash(sid)
    conn = db.server(env)
    try:
        row = conn.execute("SELECT * FROM web_sessions WHERE id_hash = ?", (h,)).fetchone()
        if not row:
            return None
        if row["last_seen"] < now - IDLE_SECONDS or row["created_at"] < now - MAX_SECONDS:
            with conn:
                conn.execute("DELETE FROM web_sessions WHERE id_hash = ?", (h,))
            return None
        if now - row["last_seen"] >= TOUCH_EVERY:
            with conn:
                conn.execute("UPDATE web_sessions SET last_seen = ? WHERE id_hash = ?", (now, h))
        return {"sub": row["user_sub"], "email": row["email"], "name": row["name"], "csrf": row["csrf"],
                "session": h, "household": row["household_id"]}
    finally:
        conn.close()


def end(env: str, sid_hash: str) -> None:
    conn = db.server(env)
    try:
        with conn:
            conn.execute("DELETE FROM web_sessions WHERE id_hash = ?", (sid_hash,))
    finally:
        conn.close()


def set_household(env: str, sid_hash: str, household_id: int | None) -> None:
    """Point a session at another household (the household switcher)."""
    conn = db.server(env)
    try:
        with conn:
            conn.execute("UPDATE web_sessions SET household_id = ? WHERE id_hash = ?", (household_id, sid_hash))
    finally:
        conn.close()


def device(user_agent: str) -> str:
    """'Chrome on Mac', 'Safari on iPhone'... for the signed-in devices list (display only)."""
    ua = user_agent or ""
    os_name = next((n for p, n in (("iPhone", "iPhone"), ("iPad", "iPad"), ("Android", "Android"), ("Macintosh", "Mac"),
                                   ("Windows", "Windows"), ("CrOS", "ChromeOS"), ("Linux", "Linux")) if p in ua), "")
    browser = next((n for p, n in ((r"Edg/", "Edge"), (r"Firefox/|FxiOS/", "Firefox"), (r"CriOS/|Chrome/", "Chrome"),
                                   (r"Safari/", "Safari")) if re.search(p, ua)), "Browser")
    return f"{browser} on {os_name}" if os_name else browser


def list_for(env: str, user_sub: str, current_hash: str) -> list[dict]:
    now = int(time.time())
    conn = db.server(env)
    try:
        rows = conn.execute("""SELECT id_hash, created_at, last_seen, user_agent, ip FROM web_sessions
                               WHERE user_sub = ? AND last_seen >= ? AND created_at >= ? ORDER BY last_seen DESC""",
                            (user_sub, now - IDLE_SECONDS, now - MAX_SECONDS)).fetchall()
    finally:
        conn.close()
    return [{"id": r["id_hash"][:16], "device": device(r["user_agent"]), "ip": r["ip"],
             "signed_in": r["created_at"], "last_active": r["last_seen"],
             "expires": min(r["last_seen"] + IDLE_SECONDS, r["created_at"] + MAX_SECONDS),
             "current": r["id_hash"] == current_hash} for r in rows]


def end_for(env: str, user_sub: str, current_hash: str, which: str) -> int:
    """End one of this user's sessions (by its listed id) or all their others ('others')."""
    conn = db.server(env)
    try:
        with conn:
            if which == "others":
                cur = conn.execute("DELETE FROM web_sessions WHERE user_sub = ? AND id_hash != ?", (user_sub, current_hash))
            else:
                cur = conn.execute("DELETE FROM web_sessions WHERE user_sub = ? AND substr(id_hash, 1, 16) = ? "
                                   "AND id_hash != ?", (user_sub, str(which)[:16], current_hash))
            return cur.rowcount
    finally:
        conn.close()


def end_all(env: str, email: str | None = None) -> int:
    """End every session, or every session of one person (fin.py signout-all)."""
    conn = db.server(env)
    try:
        with conn:
            cur = conn.execute("DELETE FROM web_sessions" + (" WHERE lower(email) = lower(?)" if email else ""),
                               (email,) if email else ())
            return cur.rowcount
    finally:
        conn.close()
