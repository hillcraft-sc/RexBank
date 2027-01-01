"""Household settings the first-run wizard (and later a Settings page) saves in the
database: who is in the household, currency and number format, and the time zone.

They are a layer over the environment: a value saved here wins, otherwise the
environment (`branding.py`, `TZ`) decides. The people saved here are the household's
profiles on the Household page (profiles.py), with any card members found in the data.
"""

import json
import os
import re
import time
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import branding

MAX_PEOPLE = 8


class SettingsError(ValueError):
    """Bad input. The message is safe to show to the person."""


def get(conn, key: str, default=None):
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return json.loads(row[0]) if row else default


def put(conn, **values) -> None:
    if "timezone" in values:
        _zones.clear()
    with conn:
        for k, v in values.items():
            conn.execute("""INSERT INTO settings (key, value) VALUES (?, ?)
                            ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = datetime('now')""",
                         (k, json.dumps(v)))


def people(conn) -> list[str]:
    return [p for p in get(conn, "people", []) if isinstance(p, str) and p]


def display(conn) -> tuple[str, str]:
    """(currency, locale) to format money with."""
    return get(conn, "currency") or branding.CURRENCY, get(conn, "locale") or branding.LOCALE


def timezone(conn) -> str:
    return get(conn, "timezone") or os.environ.get("TZ") or "UTC"


_zones: dict = {}


def zone(conn=None) -> ZoneInfo:
    """The time zone of the household being worked on (its Settings), else the server's. With several households
    on one server each keeps its own clock for times shown, quiet hours and reminders; the process's own clock (TZ)
    is the server's."""
    import db
    hid = db.current_household()
    if conn is None and hid in _zones:
        return _zones[hid]
    name = None
    try:
        c = conn or db.connect(os.environ.get("PLAID_ENV", "production"))
        try:
            name = get(c, "timezone")
        finally:
            if conn is None:
                c.close()
    except Exception:   # noqa: BLE001  (no household chosen, or the database isn't there yet: the server's clock)
        name = None
    try:
        z = ZoneInfo(name or os.environ.get("TZ") or "UTC")
    except (ZoneInfoNotFoundError, ValueError):
        z = ZoneInfo("UTC")
    _zones[hid] = z
    return z


def local_now(conn=None):
    """Now, on the household's clock (a naive datetime, like datetime.now())."""
    import datetime
    return datetime.datetime.now(zone(conn)).replace(tzinfo=None)


def is_set_up(conn) -> bool:
    return bool(get(conn, "setup_done", False))


def clean_people(raw) -> list[str]:
    if not isinstance(raw, list):
        raise SettingsError("Enter the first names of the people in your household.")
    out, seen = [], set()
    for item in raw:
        name = " ".join(str(item or "").split())
        if not name:
            continue
        if len(name) > 30 or not re.fullmatch(r"[\w .'-]+", name):
            raise SettingsError("Names can use letters, spaces and . - ' only, up to 30 characters.")
        if name.lower() not in seen:
            seen.add(name.lower())
            out.append(name)
    if len(out) > MAX_PEOPLE:
        raise SettingsError(f"Up to {MAX_PEOPLE} people.")
    return out


def clean_currency(raw) -> str:
    code = str(raw or "").strip().upper()
    if not re.fullmatch(r"[A-Z]{3}", code):
        raise SettingsError("Choose a currency.")
    return code


def clean_locale(raw) -> str:
    loc = str(raw or "").strip()
    if not re.fullmatch(r"[A-Za-z]{2,3}(-[A-Za-z0-9]{2,8})*", loc):
        raise SettingsError("Choose how numbers are written.")
    return loc


def clean_timezone(raw) -> str:
    name = str(raw or "").strip()
    try:
        ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        raise SettingsError("That time zone isn't known on this server.") from None
    return name


def clean_low_balance(raw) -> float:
    try:
        v = float(str(raw).replace(",", "").replace("$", "").strip())
    except ValueError:
        raise SettingsError("Enter an amount, for example 500.") from None
    if not (0 <= v <= 10_000_000):
        raise SettingsError("Enter an amount between 0 and 10,000,000.")
    return round(v, 2)


def low_balance(conn, default: float) -> float:
    v = get(conn, "low_balance_threshold")
    return float(v) if isinstance(v, (int, float)) else default


def apply_timezone(conn) -> str:
    """Make this process use the saved time zone (local times and the schedule)."""
    name = get(conn, "timezone")
    if name:
        os.environ["TZ"] = name
        time.tzset()
    return timezone(conn)
