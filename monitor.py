"""Self-checks that catch problems before they become silent gaps.

Runs hourly and after each sync. Each problem sends one ntfy alert, then waits
out a cool-down before repeating. Checks:
  - stale sync: no successful Plaid sync in STALE_SYNC_HOURS (default 30)
  - bank approval expiring: Plaid's consent expiration within 14 days
  - credentials expiring: AI_API_KEY_EXPIRES (or the older name ANTHROPIC_API_KEY_EXPIRES), YYYY-MM-DD,
    within 30 days
  - low balance ahead: the checking forecast dips below LOW_BALANCE_THRESHOLD
  - spending alerts (smart_alerts.py): budgets, unusual charges, new
    subscriptions, price increases, card due dates
Messages carry no dollar amounts except the forecast threshold's own setting.
"""

import datetime
import os

import branding
import db
import notify

STALE_HOURS = float(os.environ.get("STALE_SYNC_HOURS", "30"))
CREDENTIALS = {
    "AI_API_KEY_EXPIRES": "The AI service's key",
    "ANTHROPIC_API_KEY_EXPIRES": "The AI service's key",
}


def _now():
    return datetime.datetime.now(datetime.timezone.utc)


def _parse(ts: str | None) -> datetime.datetime | None:
    if not ts:
        return None
    try:
        dt = datetime.datetime.fromisoformat(ts.replace("Z", "+00:00").replace(" ", "T"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=datetime.timezone.utc)


def last_plaid_sync(conn) -> datetime.datetime | None:
    row = conn.execute("SELECT MAX(last_synced_at) FROM items WHERE item_id NOT LIKE 'manual-%'").fetchone()
    return _parse(row[0])


def sync_status(conn) -> dict:
    last = last_plaid_sync(conn)
    hours = (_now() - last).total_seconds() / 3600 if last else None
    # With nothing linked through Plaid (imported files, demo data) there is nothing to be late.
    linked = conn.execute("SELECT 1 FROM items WHERE item_id NOT LIKE 'manual-%' LIMIT 1").fetchone() is not None
    return {"last_sync_utc": last.isoformat() if last else None, "hours_ago": round(hours, 1) if hours is not None else None,
            "stale": linked and (hours is None or hours > STALE_HOURS), "stale_after_hours": STALE_HOURS}


def maintenance(conn) -> list[dict]:
    """Upcoming expirations, for the Banks page and alerts."""
    today = datetime.date.today()
    out = []
    for r in conn.execute("SELECT item_id, institution_name, consent_expires_at FROM items WHERE consent_expires_at IS NOT NULL"):
        exp = _parse(r["consent_expires_at"])
        if exp:
            days = (exp.date() - today).days
            out.append({"key": f"consent-{r['item_id']}", "what": f"{r['institution_name']} connection approval",
                        "expires": exp.date().isoformat(), "days_left": days, "warn_days": 14,
                        "action": "Banks page → Repair on that bank to re-approve access."})
    for r in conn.execute("SELECT link_id, bank, valid_until FROM eb_links"):
        exp = _parse(r["valid_until"])
        if exp:
            out.append({"key": f"eb-{r['link_id']}", "what": f"{r['bank']} bank connection (Enable Banking)",
                        "expires": exp.date().isoformat(), "days_left": (exp.date() - today).days, "warn_days": 14,
                        "action": "Banks page → Reconnect on that bank to approve access again."})
    for env, what in CREDENTIALS.items():
        value = os.environ.get(env, "").strip()
        if not value or env == "ANTHROPIC_API_KEY_EXPIRES" and os.environ.get("AI_API_KEY_EXPIRES"):
            continue
        try:
            exp = datetime.date.fromisoformat(value)
        except ValueError:
            continue
        out.append({"key": f"cred-{env}", "what": what, "expires": exp.isoformat(), "days_left": (exp - today).days,
                    "warn_days": 30, "action": "Make a new one and put it where the old one is (Server admin page, or the server's .env "
                              "followed by docker compose up -d)."})
    return sorted(out, key=lambda m: m["days_left"])


def _due(conn, key: str, cooldown_hours: float) -> bool:
    row = conn.execute("SELECT sent_at FROM alerts_sent WHERE key = ?", (key,)).fetchone()
    last = _parse(row[0]) if row else None
    return last is None or (_now() - last).total_seconds() / 3600 >= cooldown_hours


def _mark(conn, key: str) -> None:
    with conn:
        conn.execute("INSERT INTO alerts_sent (key, sent_at) VALUES (?, ?) "
                     "ON CONFLICT(key) DO UPDATE SET sent_at = excluded.sent_at", (key, _now().isoformat()))


def run_checks(env: str, include_forecast: bool = True, include_spending: bool = True) -> list[str]:
    """Send any alerts that are due. Returns the alert titles sent."""
    conn = db.connect(env)
    sent = []

    def alert(key, cooldown, title, message, priority="high", tags="warning"):
        if _due(conn, key, cooldown):
            notify.send(title, message, priority=priority, tags=tags)
            _mark(conn, key)
            sent.append(title)

    try:
        st = sync_status(conn)
        if st["stale"] and conn.execute("SELECT 1 FROM items WHERE item_id NOT LIKE 'manual-%' LIMIT 1").fetchone():
            when = f"{st['hours_ago']:.0f} hours ago" if st["hours_ago"] is not None else "never"
            alert("stale-sync", 24, f"{branding.APP_NAME}: daily sync isn't running",
                  f"The last successful bank sync was {when}. Check the server (docker compose logs finances) "
                  "or press Sync now on the Banks page.")
        for m in maintenance(conn):
            if m["days_left"] <= m["warn_days"]:
                state = "has expired" if m["days_left"] < 0 else f"expires in {m['days_left']} days ({m['expires']})"
                alert(m["key"], 24 * 7, f"{branding.APP_NAME}: renewal needed soon", f"{m['what']} {state}. {m['action']}")
        if include_forecast:
            import forecast
            fc = forecast.build(conn)
            if fc and fc["below_threshold"]:
                low = fc["low"]
                alert(f"forecast-{low['date']}", 72, f"{branding.APP_NAME}: checking may run low",
                      f"Checking is projected to dip below your ${fc['threshold']:,.0f} buffer around {low['date']}. "
                      "See the Cash flow tab for what's coming up.")
        import reminders
        qs, qe = reminders.quiet(conn)  # the same quiet hours as reminders; the Reminders page changes them
        import settings
        local_hour = settings.local_now(conn).hour   # the household's clock
        if include_spending and not reminders.is_quiet(local_hour, qs, qe):  # no spending alerts overnight
            import classify
            import smart_alerts
            found, seen = smart_alerts.find(conn, classify.classify(conn))
            if not conn.execute("SELECT 1 FROM alerts_sent WHERE key = ?", (smart_alerts.SUBSCRIPTION_SEEN,)).fetchone():
                # First run: record today's subscriptions so only ones that appear later alert.
                for key in seen + [smart_alerts.SUBSCRIPTION_SEEN]:
                    _mark(conn, key)
            for a in found:
                alert(a.key, a.cooldown_hours, a.title, a.message, priority=a.priority, tags=a.tags)
    finally:
        conn.close()
    return sent
