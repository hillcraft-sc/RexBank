"""Demo mode (DEMO_MODE=1): a public showcase instance with made-up data that anyone can sign in to.

Meant for a throwaway server (docs/demo.md): one shared account, the sample household, and a daily restart that
puts everything back. Because strangers share it, it is locked down:

- Everyone signs in as one account (DEMO_EMAIL / DEMO_PASSWORD) with no authenticator code, and a wrong try never
  locks that account out for everyone else.
- It owns the sample household but is not the server's admin, and every change that could reach beyond the app's
  own data is refused: bank links, imports, AI and alert settings, people, devices, passwords, other households.
  Only ordinary edits (rules, budgets, goals, the monthly plan, subscriptions, ...) are allowed.
- It quits every night (DEMO_RESET_HOUR, 04:00 in the server's time zone) and its data folder is a temporary
  filesystem (install/compose.demo.yml), so the restart brings back the sample household exactly as it was."""

import datetime
import os

ON = os.environ.get("DEMO_MODE") == "1"
EMAIL = "demo@example.com"
PASSWORD = "demo"
NAME = "Demo"
MESSAGE = "That isn't available in the demo."

# The only changes (POST) the demo accepts: editing the sample household's own data.
ALLOWED = {
    "/auth/login", "/auth/logout", "/csp-report", "/api/app/signin", "/api/tokens/revoke-self",
    "/api/accounts/balance", "/api/accounts/used-by", "/api/duplicates/merge", "/api/savings-plan/focus",
    "/api/reminders", "/api/reminders/bill", "/api/reminders/bill/remove", "/api/advice-feedback", "/api/chat",
}
ALLOWED_PREFIXES = (
    "/api/merchant-rules/", "/api/categories/", "/api/budgets/", "/api/goals/", "/api/splits/", "/api/tidy/",
    "/api/kakeibo/", "/api/subscriptions/", "/api/yearly/", "/api/edit-history/", "/api/reports/", "/api/household/",
)


def allowed(path: str) -> bool:
    return path in ALLOWED or path.startswith(ALLOWED_PREFIXES)


def is_demo_user(email: str | None) -> bool:
    return ON and (email or "").strip().lower() == EMAIL


def setup(env: str) -> None:
    """Make the shared account and fill the sample household, once per start (the data lives in memory)."""
    import db
    import households
    import localauth
    from sources import demo

    sconn = db.server(env)
    try:
        if localauth.find(sconn, EMAIL):
            return
        with sconn:
            uid = sconn.execute(
                "INSERT INTO local_users (email, name, pw_hash, totp_secret, totp_last_step, recovery) VALUES (?, ?, ?, ?, 0, '[]')",
                (EMAIL, NAME, localauth.hash_password(PASSWORD), localauth._seal(localauth.new_secret()))).lastrowid
        sub = f"local:{uid}"
        households.ensure_user(sconn, sub, EMAIL, NAME)
        hid = households.default_id(env)
        households.add_member(sconn, sub, hid, "owner")
        households.rename(sconn, hid, "Demo household")
    finally:
        sconn.close()
    with db.use_household(hid):
        conn = db.connect(env)
        try:
            demo.seed(conn)
            conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('setup_done', 'true')")
            conn.commit()
            _showcase(conn)
        finally:
            conn.close()
    print(f"[demo] sample household ready; sign in as {EMAIL} / {PASSWORD}", flush=True)


def _showcase(conn) -> None:
    """A few goals and budgets on top of the sample data, so the demo (and the store pictures) show those pages in use."""
    import goals
    for body in (
        {"kind": "save", "name": "Emergency fund", "target": 20000, "accounts": ["manual-demo-demo-bank-sav"]},
        {"kind": "save", "name": "House deposit", "target": 40000, "target_date": f"{datetime.date.today().year + 2}-06-30",
         "accounts": ["manual-demo-demo-bank-chk", "manual-demo-demo-bank-sav"]},
        {"kind": "payoff", "name": "Pay off the rewards card", "accounts": ["manual-demo-demo-bank-card"]},
    ):
        goals.save(conn, body, "demo")
    for category, amount in (("Food & drink", 900), ("Utilities", 250), ("Entertainment", 120), ("Personal care", 80)):
        conn.execute("INSERT OR REPLACE INTO budgets (category, monthly, updated_by) VALUES (?, ?, 'demo')", (category, amount))
    conn.commit()


def schedule_restart(scheduler, tz: str) -> None:
    """Quit at the reset hour: the container's restart policy starts it again with fresh data."""
    from apscheduler.triggers.cron import CronTrigger

    def quit_now():
        print("[demo] nightly reset: restarting", flush=True)
        os._exit(0)

    scheduler.add_job(quit_now, CronTrigger(hour=int(os.environ.get("DEMO_RESET_HOUR", "4")), minute=0, timezone=tz),
                      id="demo-reset", replace_existing=True)
