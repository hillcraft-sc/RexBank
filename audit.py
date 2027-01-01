"""Security events (security audit F10): a log in the database, a phone alert for
the ones worth knowing about right away, and the recent list on the Banks page.

Alerted (ntfy, any time of day):
  - a sign-in from a device or address that person hasn't used in 30 days
  - a refused sign-in (an account not in ALLOWED_GROUPS)
  - a bank linked, repaired, or removed
  - everyone signed out (fin.py signout-all)
Logged only: other sign-ins, sign-outs, devices signed out from the Banks page.
"""

import contextvars
import threading
import time

import branding
import db
import notify

NEW_DEVICE_DAYS = 30
SHOWN = 30


def _alert(title: str, message: str, priority: str, tags: str, background: bool = True) -> None:
    # In the web app: in the background, so a slow ntfy never holds up a sign-in or a
    # page. From the command line: right away, before the process exits.
    if background:
        ctx = contextvars.copy_context()   # the household's own alert settings go with it
        threading.Thread(target=ctx.run, args=(notify.send, title, message, priority, tags), daemon=True).start()
    else:
        notify.send(title, message, priority, tags)


def record(env: str, kind: str, email: str | None = None, detail: str = "", device: str = "", ip: str = "",
           alert: tuple[str, str, str, str] | None = None, background: bool = True) -> None:
    """Log one event; alert = (title, message, priority, tags) also sends it to the phone."""
    conn = db.server(env)
    try:
        with conn:
            conn.execute("""INSERT INTO security_events (at, kind, email, device, ip, detail, household_id)
                            VALUES (?, ?, ?, ?, ?, ?, ?)""",
                         (int(time.time()), kind, email, device[:80], ip[:64], detail[:300], db.current_household()))
    finally:
        conn.close()
    print(f"[security] {kind}" + (f" {device}" if device else "") + (f" {detail}" if detail else ""), flush=True)
    if alert:
        _alert(*alert, background=background)


def sign_in(env: str, email: str, name: str | None, device: str, ip: str) -> bool:
    """Log a sign-in; alert when this person hasn't signed in from this device and
    address in NEW_DEVICE_DAYS. Returns whether it was new."""
    conn = db.server(env)
    try:
        seen = conn.execute("""SELECT 1 FROM security_events WHERE kind = 'sign_in' AND email = ? AND device = ?
                               AND ip = ? AND at >= ? LIMIT 1""",
                            (email, device, ip, int(time.time()) - NEW_DEVICE_DAYS * 86400)).fetchone()
    finally:
        conn.close()
    who = name or email or "Someone"
    record(env, "sign_in", email, device=device, ip=ip,
           alert=None if seen else (f"New sign-in to {branding.APP_NAME}",
                                    f"{who} signed in on {device}" + (f" from {ip}" if ip else "") +
                                    ". If this wasn't you, sign that device out on the Banks page.", "high", "key"))
    return not seen


# What admins do on the Server admin page: about other households and people, so it's shown there and never on a
# household's own Banks page (the admin's own household shouldn't see who else the server hosts).
ADMIN_KINDS = ("signup_changed", "access_changed", "plaid_keys_changed", "ai_settings_changed", "household_created", "household_deleted", "admin_changed",
               "reset_link_made", "person_removed", "invitation_made", "sign_up_started")


def admin_recent(env: str, limit: int = SHOWN) -> list[dict]:
    conn = db.server(env)
    try:
        return [dict(r) for r in conn.execute(
            f"SELECT at, kind, email, ip, detail FROM security_events WHERE kind IN ({','.join('?' * len(ADMIN_KINDS))}) "
            "ORDER BY id DESC LIMIT ?", (*ADMIN_KINDS, limit))]
    finally:
        conn.close()


def recent(env: str, limit: int = SHOWN, household_id: int | None = None) -> list[dict]:
    """The latest events a household's people may see: what happened in that household, plus the sign-ins and other
    install-wide events of its own people (never another household's). With no household: everything (admins)."""
    conn = db.server(env)
    try:
        if household_id is None:
            rows = conn.execute("SELECT at, kind, email, device, ip, detail FROM security_events ORDER BY id DESC LIMIT ?", (limit,))
        else:
            rows = conn.execute(
                f"""SELECT at, kind, email, device, ip, detail FROM security_events
                   WHERE (household_id = ? OR (household_id IS NULL AND lower(email) IN
                         (SELECT lower(u.email) FROM memberships m JOIN users u ON u.sub = m.user_sub WHERE m.household_id = ?)))
                     AND kind NOT IN ({','.join('?' * len(ADMIN_KINDS))})
                   ORDER BY id DESC LIMIT ?""", (household_id, household_id, *ADMIN_KINDS, limit))
        return [dict(r) for r in rows]
    finally:
        conn.close()
