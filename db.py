"""Local SQLite store: one database per household, plus one for the server.

  data/server-<env>.db                     who can sign in (accounts, sessions, app tokens, invitations), which
                                           households exist and who belongs to each, the security log
  data/households/<id>/finances-<env>.db   one household's money: banks, transactions, rules, goals, settings
                                           (the folder is <env>-<id> outside production); its dashboard files
                                           and monthly reviews sit beside it

`connect(env)` opens the *current household's* database. A web request or app call sets it from the signed-in
person (server.py), each scheduled job sets it for every household in turn (jobs.py), and the command line takes
`--household`. With nothing set, an install with one household uses that one, so a single-household install and
its scripts work as they always did; with several, nothing is guessed and connect() refuses. Inside a request
that hasn't been tied to a household yet it always refuses, so a page can never fall back to someone else's data.

Encryption at rest (optional, security audit F4): set DB_KEY (64 hex characters; `fin.py db-key` makes one) or
DB_KEY_FILE (a file holding it). It is the master key: each database is opened with SQLCipher under its own key
derived from it (HKDF-SHA256), so one household's file can't be opened with another's key. Without a key the plain
sqlite3 module is used. See docs/encryption.md.
"""

import contextlib
import contextvars
import hashlib
import hmac
import json
import os
import re
import sqlite3
from pathlib import Path

DATA_DIR = Path(os.environ.get("FIN_DATA_DIR") or Path(__file__).parent / "data")
SQLITE_HEADER = b"SQLite format 3\x00"


class DatabaseKeyError(RuntimeError):
    """The key is missing, malformed or wrong, or encrypted and plain databases are mixed up."""


def db_key() -> str | None:
    """The database key from DB_KEY or DB_KEY_FILE (64 hex characters), or None when encryption is off."""
    raw = (os.environ.get("DB_KEY") or "").strip()
    path = os.environ.get("DB_KEY_FILE")
    if not raw and path:
        try:
            raw = Path(path).read_text().strip()
        except OSError as e:
            raise DatabaseKeyError(f"DB_KEY_FILE ({path}) can't be read: {e.strerror}") from None
    if not raw:
        return None
    if not re.fullmatch(r"[0-9a-fA-F]{64}", raw):
        raise DatabaseKeyError("DB_KEY must be 64 hex characters (32 random bytes). Make one with: fin.py db-key")
    return raw.lower()


def sqlcipher():
    try:
        from sqlcipher3 import dbapi2
    except ImportError:
        raise DatabaseKeyError("DB_KEY is set but the sqlcipher3 package isn't installed (see docs/encryption.md)") from None
    return dbapi2


def is_plain_file(path: Path) -> bool | None:
    """True for a plain SQLite file, False for anything else non-empty (encrypted), None when absent or empty."""
    try:
        with open(path, "rb") as f:
            head = f.read(16)
    except FileNotFoundError:
        return None
    return None if not head else head == SQLITE_HEADER


def derived_key(master: str, name: str) -> str:
    """The key for one database file: HKDF-SHA256 (RFC 5869) of the master key, 32 bytes as hex."""
    prk = hmac.new(b"rexbank-db-keys-v1", bytes.fromhex(master), hashlib.sha256).digest()
    return hmac.new(prk, name.encode() + b"\x01", hashlib.sha256).hexdigest()


def key_for(name: str) -> str | None:
    """The key for the database called `name` ("server:<env>" or "household:<folder>"), or None without DB_KEY."""
    master = db_key()
    return derived_key(master, name) if master else None


# --- which household ----------------------------------------------------------------------------------------------

class NoHousehold(RuntimeError):
    """No household is chosen (or it doesn't exist), so there is no database to open."""


IN_REQUEST = "in-request"   # a web request that hasn't been tied to a household (yet)
_household = contextvars.ContextVar("household", default=None)


@contextlib.contextmanager
def use_household(hid):
    """Everything inside works on household `hid` (an int), or, with IN_REQUEST, on none."""
    token = _household.set(hid)
    try:
        yield
    finally:
        _household.reset(token)


def current_household() -> int | None:
    """The household chosen for this request, job or command, if one is."""
    h = _household.get()
    return h if isinstance(h, int) else None


def household_id(env: str) -> int:
    h = _household.get()
    if h == IN_REQUEST:
        raise NoHousehold("This request isn't tied to a household.")
    if h is not None:
        return h
    import households
    return households.default_id(env)


def folder_name(env: str, hid: int) -> str:
    return str(int(hid)) if env == "production" else f"{env}-{int(hid)}"


def household_dir(env: str, hid: int | None = None) -> Path:
    """The current (or given) household's folder: its database, dashboard files and reviews."""
    hid = household_id(env) if hid is None else hid
    return DATA_DIR / "households" / folder_name(env, hid)


def check_data_dir() -> None:
    try:
        DATA_DIR.mkdir(exist_ok=True)
    except PermissionError:
        pass   # reported just below, in plain words
    if not os.access(DATA_DIR, os.W_OK):
        # The usual cause in Docker: ./data on the host belongs to another user than the container's (1000 by default).
        raise PermissionError(
            f"The app can't write to its data folder ({DATA_DIR}) as user id {os.getuid()}. In Docker, either set UID and GID "
            f"in .env to the owner of ./data (run `id -u` and `id -g` on the host) and rebuild with `docker compose up -d --build`, "
            f"or give the folder to user {os.getuid()}: `sudo chown -R {os.getuid()}:{os.getgid()} data`.")


def open_file(path: Path, keyname: str):
    """Open one database file, encrypted under its own derived key when DB_KEY is set. Never mixes the two up."""
    key = key_for(keyname)
    plain = is_plain_file(path)
    shown = path.relative_to(DATA_DIR) if path.is_relative_to(DATA_DIR) else path.name
    if key:
        if plain:
            raise DatabaseKeyError(f"DB_KEY is set but {shown} isn't encrypted yet. Stop the app and run: fin.py encrypt-db")
        return open_encrypted(path, key)
    if plain is False:
        raise DatabaseKeyError(f"{shown} is encrypted but no DB_KEY (or DB_KEY_FILE) is set.")
    conn = sqlite3.connect(path, timeout=30)
    conn.row_factory = sqlite3.Row
    return conn


def server_path(env: str) -> Path:
    return DATA_DIR / f"server-{env}.db"


def server(env: str):
    """The server database (accounts, sessions, tokens, households, memberships, the security log)."""
    check_data_dir()
    import households
    households.ensure_layout(env)
    return open_server(env)


def open_server(env: str):
    conn = open_file(server_path(env), f"server:{env}")
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(SERVER_SCHEMA)
    return conn


def open_encrypted(path: Path, key: str):
    """A SQLCipher connection to `path` with `key` applied and checked."""
    driver = sqlcipher()
    conn = driver.connect(str(path), timeout=30)
    conn.row_factory = driver.Row
    conn.execute(f"PRAGMA key = \"x'{key}'\"")
    try:
        conn.execute("SELECT count(*) FROM sqlite_master").fetchone()
    except driver.DatabaseError:
        conn.close()
        raise DatabaseKeyError("The database key is wrong, or this file isn't encrypted with it.") from None
    return conn

SCHEMA = """
-- A bank link started from an app (Plaid Hosted Link): which person started it, the link_token Plaid knows it by,
-- and the bank being repaired, if any. The app only ever holds the random id.
CREATE TABLE IF NOT EXISTS plaid_hosted (
    id          TEXT PRIMARY KEY,
    user_sub    TEXT NOT NULL,
    link_token  TEXT NOT NULL,
    item_id     TEXT,
    created_at  TEXT NOT NULL DEFAULT (datetime('now')),
    done        INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS items (
    item_id          TEXT PRIMARY KEY,
    institution_id   TEXT,
    institution_name TEXT,
    cursor           TEXT NOT NULL DEFAULT '',
    linked_at        TEXT NOT NULL DEFAULT (datetime('now')),
    last_synced_at   TEXT
);

CREATE TABLE IF NOT EXISTS accounts (
    account_id        TEXT PRIMARY KEY,
    item_id           TEXT NOT NULL REFERENCES items(item_id),
    name              TEXT,
    official_name     TEXT,
    mask              TEXT,
    type              TEXT,
    subtype           TEXT,
    balance_current   REAL,
    balance_available REAL,
    balance_limit     REAL,
    currency          TEXT,
    updated_at        TEXT NOT NULL DEFAULT (datetime('now'))
);

-- Plaid sign convention: positive amount = money out, negative = money in.
CREATE TABLE IF NOT EXISTS transactions (
    transaction_id    TEXT PRIMARY KEY,
    account_id        TEXT NOT NULL REFERENCES accounts(account_id),
    date              TEXT NOT NULL,
    authorized_date   TEXT,
    name              TEXT,
    merchant_name     TEXT,
    amount            REAL NOT NULL,
    currency          TEXT,
    category_primary  TEXT,
    category_detailed TEXT,
    payment_channel   TEXT,
    pending           INTEGER NOT NULL,
    raw               TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_txn_date ON transactions(date);
CREATE INDEX IF NOT EXISTS idx_txn_account ON transactions(account_id);

-- Access tokens, Fernet-encrypted (server/"env" secrets backend only; the Mac
-- uses the Keychain and leaves this empty).
CREATE TABLE IF NOT EXISTS item_tokens (
    item_id    TEXT PRIMARY KEY,
    token_enc  TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

-- Household's own names and/or categories for merchants (the Rename button).
-- custom_name '' means "keep the original name" (category-only rule). The
-- original Plaid data is never changed; rules are applied at classification.
--   match_type 'merchant'    = every transaction whose original name equals match
--   match_type 'transaction' = one transaction (match = transaction_id)
CREATE TABLE IF NOT EXISTS merchant_rules (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    match_type  TEXT NOT NULL CHECK (match_type IN ('merchant', 'transaction')),
    match       TEXT NOT NULL,
    custom_name TEXT NOT NULL,
    category    TEXT,
    created_by  TEXT,
    created_at  TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (match_type, match)
);

-- What each rename, recategorize and split changed, so the last few can be undone and redone
-- (classify.undo / classify.redo). before/after hold the affected rules and splits as JSON.
CREATE TABLE IF NOT EXISTS edit_history (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    summary    TEXT NOT NULL,
    before     TEXT NOT NULL,
    after      TEXT,
    undone     INTEGER NOT NULL DEFAULT 0,
    created_by TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

-- Transactions the household merged into another because they are the same purchase seen twice (an import
-- and a bank connection, say). The merged one counts as money moving, not spending; the bank data is unchanged.
CREATE TABLE IF NOT EXISTS merged_txns (
    transaction_id TEXT PRIMARY KEY,
    keep_id        TEXT NOT NULL,
    created_by     TEXT,
    created_at     TEXT NOT NULL DEFAULT (datetime('now'))
);

-- Custom reports the household saved by name (report.py). params holds the choices (measure, grouping, period, filters).
CREATE TABLE IF NOT EXISTS saved_reports (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    name       TEXT NOT NULL UNIQUE COLLATE NOCASE,
    params     TEXT NOT NULL,
    created_by TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

-- Categories the household added (shown alongside the built-in ones).
CREATE TABLE IF NOT EXISTS custom_categories (
    name        TEXT PRIMARY KEY COLLATE NOCASE,
    created_by  TEXT,
    created_at  TEXT NOT NULL DEFAULT (datetime('now'))
);

-- One balance per account (or manual loan) per day, for net worth over time.
-- kind: 'asset' or 'liability'; balances are positive numbers.
CREATE TABLE IF NOT EXISTS balance_snapshots (
    date     TEXT NOT NULL,
    key      TEXT NOT NULL,
    label    TEXT,
    kind     TEXT NOT NULL CHECK (kind IN ('asset', 'liability')),
    category TEXT,
    balance  REAL NOT NULL,
    PRIMARY KEY (date, key)
);

-- Last time each monitoring alert was sent, so alerts aren't repeated hourly.
CREATE TABLE IF NOT EXISTS alerts_sent (
    key     TEXT PRIMARY KEY,
    sent_at TEXT NOT NULL
);

-- Who uses an account, for the "spent by" filter: a first name or 'Shared'.
-- Cards that report the card member on each charge (Amex, Apple Card) don't
-- need this; accounts without a row count as Shared.
CREATE TABLE IF NOT EXISTS account_users (
    account_id  TEXT PRIMARY KEY,
    used_by     TEXT NOT NULL,
    updated_by  TEXT,
    updated_at  TEXT NOT NULL DEFAULT (datetime('now'))
);

-- Monthly spending targets per category, set on the Spending tab.
CREATE TABLE IF NOT EXISTS budgets (
    category    TEXT PRIMARY KEY COLLATE NOCASE,
    monthly     REAL NOT NULL CHECK (monthly > 0),
    updated_by  TEXT,
    updated_at  TEXT NOT NULL DEFAULT (datetime('now'))
);

-- One transaction divided across categories (Split, Transactions tab). The parts
-- replace the transaction at classification time; the bank data is unchanged.
-- If the bank's amount later changes so the parts no longer add up, the split is
-- ignored (and flagged) until it's edited.
CREATE TABLE IF NOT EXISTS txn_splits (
    transaction_id TEXT NOT NULL,
    idx            INTEGER NOT NULL,
    amount         REAL NOT NULL,
    category       TEXT NOT NULL,
    note           TEXT,
    created_by     TEXT,
    created_at     TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (transaction_id, idx)
);

-- Household goals (Goals tab, goals.py). accounts: JSON list of position keys
-- (account ids, or "loan:<name>" for manual loans). target is NULL when a savings
-- goal is set in months of essential costs (target_months).
CREATE TABLE IF NOT EXISTS goals (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    kind          TEXT NOT NULL CHECK (kind IN ('save', 'payoff', 'payment')),
    name          TEXT NOT NULL,
    target        REAL,
    target_months REAL,
    target_date   TEXT,
    accounts      TEXT,
    payee         TEXT,
    start_value   REAL,
    start_date    TEXT NOT NULL,
    sort          INTEGER NOT NULL DEFAULT 0,
    created_by    TEXT,
    updated_by    TEXT,
    created_at    TEXT NOT NULL DEFAULT (datetime('now'))
);

-- Broad categories split into finer ones (classify.SPLITS), by parent name.
CREATE TABLE IF NOT EXISTS category_splits (
    parent      TEXT PRIMARY KEY,
    enabled_by  TEXT,
    enabled_at  TEXT NOT NULL DEFAULT (datetime('now'))
);

-- Claude API calls made outside the Ask tab (category suggestions), so the
-- Ask tab's monthly budget counts everything billed to the same key.
CREATE TABLE IF NOT EXISTS ai_usage (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    purpose     TEXT NOT NULL,
    model       TEXT,
    usage       TEXT,
    cost_usd    REAL NOT NULL,
    created_at  TEXT NOT NULL DEFAULT (datetime('now'))
);

-- Kakeibo (kakeibo.py): which of the four buckets each spending group belongs to
-- (overrides of the built-in defaults), each month's plan, and the reflections.
CREATE TABLE IF NOT EXISTS kakeibo_map (
    grp     TEXT PRIMARY KEY,
    bucket  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS kakeibo_months (
    month           TEXT PRIMARY KEY,       -- YYYY-MM
    income          REAL,
    savings_target  REAL,
    needs           REAL,
    wants           REAL,
    culture         REAL,
    extra           REAL,
    intention       TEXT,
    updated_at      TEXT NOT NULL DEFAULT (datetime('now'))
);
-- Non-monthly bills (yearly.py): the household's own (detected = 0: name, amount, how often, next due,
-- optional text to match its charges) and found yearly charges it hid (detected = 1: name only).
CREATE TABLE IF NOT EXISTS yearly_bills (
    id            INTEGER PRIMARY KEY,
    name          TEXT NOT NULL,
    amount        REAL,
    every_months  INTEGER NOT NULL DEFAULT 12,
    next_due      TEXT,                     -- YYYY-MM-DD
    match         TEXT,
    detected      INTEGER NOT NULL DEFAULT 0,
    created_by    TEXT,
    created_at    TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS kakeibo_reflections (
    period      TEXT PRIMARY KEY,           -- 'month:YYYY-MM' or 'week:YYYY-MM-DD' (the Monday)
    answers     TEXT NOT NULL,              -- JSON: the numbers shown when it was written, and the person's words
    updated_at  TEXT NOT NULL DEFAULT (datetime('now'))
);

-- Subscriptions and other services the household pays for, kept by hand (subscriptions.py): digital, a phone plan,
-- lawn care. Matched to bank charges on read; nothing about the match is stored. Ended ones stay as history.
CREATE TABLE IF NOT EXISTS subscriptions (
    id               INTEGER PRIMARY KEY,
    name             TEXT NOT NULL,
    description      TEXT,
    category         TEXT,
    amount           REAL,
    cadence          TEXT NOT NULL DEFAULT 'monthly',   -- weekly, monthly, quarterly, yearly
    email_used       TEXT,
    purchased_from   TEXT,                              -- Apple, Google, a carrier, or the vendor itself
    url              TEXT,
    started_on       TEXT,                              -- YYYY-MM-DD
    ends_on          TEXT,
    renews_on        TEXT,
    auto_renews      INTEGER NOT NULL DEFAULT 1,
    status           TEXT NOT NULL DEFAULT 'active',    -- active, paused, cancelled
    notes            TEXT,
    match            TEXT,                              -- text to look for in a charge's name (defaults to the name)
    review_months    INTEGER NOT NULL DEFAULT 6,
    last_reviewed_on TEXT,
    created_by       TEXT,
    created_at       TEXT NOT NULL DEFAULT (datetime('now'))
);

-- Bills the household wants a reminder for, with an optional https link to the payee's own pay page (reminders.py).
CREATE TABLE IF NOT EXISTS pay_links (
    name        TEXT PRIMARY KEY,           -- the payee as shown in Repeating charges
    url         TEXT,
    created_at  TEXT NOT NULL DEFAULT (datetime('now'))
);

-- Quarterly financial check-ups (audit_report.py): the finished report as JSON, one per quarter.
CREATE TABLE IF NOT EXISTS quarterly_audits (
    quarter     TEXT PRIMARY KEY,           -- YYYY-Qn
    report      TEXT NOT NULL,
    created_at  TEXT NOT NULL DEFAULT (datetime('now'))
);

-- The household's 0-100 money score, one row per month (score.py); the latest row is refreshed on each build.
CREATE TABLE IF NOT EXISTS score_history (
    month       TEXT PRIMARY KEY,           -- YYYY-MM
    score       INTEGER,
    parts       TEXT NOT NULL,              -- JSON: each component's value
    updated_at  TEXT NOT NULL DEFAULT (datetime('now'))
);

-- SimpleFIN Bridge connections (sources/simplefin.py). The access URL itself is a
-- secret and lives in the secret store under "simplefin-<link_id>", not here.
CREATE TABLE IF NOT EXISTS simplefin_links (
    link_id         TEXT PRIMARY KEY,
    label           TEXT NOT NULL,
    created_at      TEXT NOT NULL DEFAULT (datetime('now')),
    last_synced_at  TEXT,
    last_error      TEXT
);

-- Enable Banking (EU/UK open banking) connections, one per bank consent
-- (sources/enablebanking.py). `accounts` is JSON: [{uid, hash, name, currency, kind}].
-- eb_pending holds authorizations that were started but not finished.
CREATE TABLE IF NOT EXISTS eb_links (
    link_id         TEXT PRIMARY KEY,
    bank            TEXT NOT NULL,
    country         TEXT NOT NULL,
    session_id      TEXT NOT NULL,
    valid_until     TEXT NOT NULL,
    accounts        TEXT NOT NULL,
    created_at      TEXT NOT NULL DEFAULT (datetime('now')),
    last_synced_at  TEXT,
    last_error      TEXT
);
CREATE TABLE IF NOT EXISTS eb_pending (
    state       TEXT PRIMARY KEY,
    bank        TEXT NOT NULL,
    country     TEXT NOT NULL,
    link_id     TEXT,
    created_at  TEXT NOT NULL DEFAULT (datetime('now'))
);

-- Household settings saved by the setup wizard (settings.py): JSON values by key.
CREATE TABLE IF NOT EXISTS settings (
    key         TEXT PRIMARY KEY,
    value       TEXT NOT NULL,
    updated_at  TEXT NOT NULL DEFAULT (datetime('now'))
);

-- What the advisor knows that bank data can't say (profiles.py, the Household page). scope is
-- 'household', 'rules' (the household's sorting rules) or 'person:<first name>'; data is JSON.
CREATE TABLE IF NOT EXISTS profiles (
    scope       TEXT PRIMARY KEY,
    data        TEXT NOT NULL DEFAULT '{}',
    updated_at  TEXT NOT NULL DEFAULT (datetime('now')),
    updated_by  TEXT
);

-- Loans the banks don't fully describe. A balance typed here is used unless account_mask names a
-- linked loan account, whose balance wins. apr NULL means not known yet (0 is a real rate).
CREATE TABLE IF NOT EXISTS loans (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    name         TEXT NOT NULL UNIQUE COLLATE NOCASE,
    type         TEXT NOT NULL DEFAULT 'other',
    match        TEXT NOT NULL DEFAULT '',
    account_mask TEXT,
    balance      REAL,
    apr          REAL,
    escrow       REAL,
    promo_ends   TEXT,
    updated_at   TEXT NOT NULL DEFAULT (datetime('now')),
    updated_by   TEXT
);

-- Decisions on past advice, so the advisor doesn't repeat what the household turned down. Written
-- from the Ask tab's "Log it" button and on the Household page.
CREATE TABLE IF NOT EXISTS advice_log (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    logged_on      TEXT NOT NULL,
    decision       TEXT NOT NULL,
    recommendation TEXT NOT NULL,
    note           TEXT,
    who            TEXT,
    created_at     TEXT NOT NULL DEFAULT (datetime('now'))
);

-- Saved CSV column mappings (sources/csv_import.py), picked automatically when a new
-- file has the same column headers.
CREATE TABLE IF NOT EXISTS import_profiles (
    name        TEXT PRIMARY KEY,
    headers     TEXT NOT NULL,
    mapping     TEXT NOT NULL,
    updated_at  TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS credit_liabilities (
    account_id               TEXT PRIMARY KEY REFERENCES accounts(account_id),
    last_statement_balance   REAL,
    last_statement_date      TEXT,
    minimum_payment_amount   REAL,
    next_payment_due_date    TEXT,
    last_payment_amount      REAL,
    last_payment_date        TEXT,
    is_overdue               INTEGER,
    aprs                     TEXT,
    updated_at               TEXT NOT NULL DEFAULT (datetime('now'))
);
"""


# The server database (data/server-<env>.db). Nothing in it is about money.
SERVER_SCHEMA = """
-- The households on this install. Each has its own folder and database (data/households/<id>/).
-- last_sync and size_bytes are kept here so the admin page never opens a household's database.
CREATE TABLE IF NOT EXISTS households (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT NOT NULL,
    created_at  TEXT NOT NULL DEFAULT (datetime('now')),
    last_sync   TEXT,
    size_bytes  INTEGER
);

-- Everyone who has signed in (or been invited and accepted): local accounts as "local:<id>", identity-provider
-- people by the provider's subject. admin = may run the Admin page (households, sign-up, other people's accounts).
CREATE TABLE IF NOT EXISTS users (
    sub             TEXT PRIMARY KEY,
    email           TEXT,
    name            TEXT,
    admin           INTEGER NOT NULL DEFAULT 0,
    verified        INTEGER NOT NULL DEFAULT 0,   -- 1: the identity provider vouches for the email (local accounts: 0)
    last_household  INTEGER,
    created_at      TEXT NOT NULL DEFAULT (datetime('now')),
    last_seen       INTEGER
);
CREATE INDEX IF NOT EXISTS idx_users_email ON users(email);

-- Who belongs to which household, and as what: owner (everything, including people), member (everything else),
-- viewer (look, don't change).
CREATE TABLE IF NOT EXISTS memberships (
    user_sub      TEXT NOT NULL,
    household_id  INTEGER NOT NULL REFERENCES households(id) ON DELETE CASCADE,
    role          TEXT NOT NULL CHECK (role IN ('owner', 'member', 'viewer')),
    added_at      TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (user_sub, household_id)
);

-- Install-wide choices made on the Admin page (sign-up mode, ...).
CREATE TABLE IF NOT EXISTS server_settings (
    key    TEXT PRIMARY KEY,
    value  TEXT NOT NULL
);

-- Things that come back without a sign-in and must find their household: an open-banking authorization's state.
CREATE TABLE IF NOT EXISTS routes (
    kind          TEXT NOT NULL,
    key           TEXT NOT NULL,
    household_id  INTEGER NOT NULL REFERENCES households(id) ON DELETE CASCADE,
    created_at    INTEGER NOT NULL,
    PRIMARY KEY (kind, key)
);

-- Each household's AI cost per month, for the install-wide limit and the Admin page (no questions or answers).
CREATE TABLE IF NOT EXISTS ai_spend (
    household_id  INTEGER NOT NULL,
    month         TEXT NOT NULL,
    cost          REAL NOT NULL DEFAULT 0,
    PRIMARY KEY (household_id, month)
);

-- Local sign-in (localauth.py): used when no OIDC provider is configured. Passwords are scrypt hashes;
-- the authenticator secret is encrypted when a Fernet key is available; recovery codes are stored hashed.
-- Roles are per household, in memberships.
CREATE TABLE IF NOT EXISTS local_users (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    email           TEXT NOT NULL UNIQUE,
    name            TEXT NOT NULL,
    pw_hash         TEXT NOT NULL,
    totp_secret     TEXT NOT NULL,
    totp_last_step  INTEGER NOT NULL DEFAULT 0,
    recovery        TEXT NOT NULL DEFAULT '[]',
    failed          INTEGER NOT NULL DEFAULT 0,
    locked_until    INTEGER NOT NULL DEFAULT 0,
    created_at      TEXT NOT NULL DEFAULT (datetime('now'))
);
-- Invitations. Only the hash of the code is kept. kind:
--   setup  the first-run link (email NULL): its person becomes an admin and owner of the first household
--   join   join household_id as role (a new account, or an existing person who then has it in their list)
--   new    a household of their own, made when they accept (from the Admin page)
-- With an identity provider there is no link: the invitation waits for that email's next sign-in.
CREATE TABLE IF NOT EXISTS local_invites (
    code_hash     TEXT PRIMARY KEY,
    email         TEXT,
    name          TEXT,
    role          TEXT NOT NULL,
    expires_at    INTEGER NOT NULL,
    created_by    TEXT,
    kind          TEXT NOT NULL DEFAULT 'join',
    household_id  INTEGER REFERENCES households(id) ON DELETE CASCADE
);
-- Security events (audit.py): sign-ins, refused sign-ins, banks linked or
-- removed, sign-outs. Times are Unix seconds.
CREATE TABLE IF NOT EXISTS security_events (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    at            INTEGER NOT NULL,
    kind          TEXT NOT NULL,
    email         TEXT,
    device        TEXT,
    ip            TEXT,
    detail        TEXT,
    household_id  INTEGER      -- the household it happened in; NULL for sign-ins and other install-wide events
);
CREATE INDEX IF NOT EXISTS idx_security_events ON security_events(kind, email, at);

-- Signed-in browser sessions (websessions.py). The cookie holds a random id;
-- only its SHA-256 hash is stored here. Times are Unix seconds.
CREATE TABLE IF NOT EXISTS web_sessions (
    id_hash     TEXT PRIMARY KEY,
    user_sub    TEXT NOT NULL,
    email       TEXT,
    name        TEXT,
    csrf        TEXT NOT NULL,
    created_at  INTEGER NOT NULL,
    last_seen   INTEGER NOT NULL,
    user_agent  TEXT,
    ip          TEXT,
    household_id INTEGER      -- the household this browser is looking at
);

-- Per-device tokens for the native apps (apitokens.py). Only hashes are stored.
CREATE TABLE IF NOT EXISTS api_tokens (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    token_hash  TEXT NOT NULL UNIQUE,
    user_sub    TEXT NOT NULL,
    email       TEXT,
    name        TEXT,
    label       TEXT NOT NULL,
    scope       TEXT NOT NULL,
    created_at  INTEGER NOT NULL,
    last_used   INTEGER NOT NULL,
    user_agent  TEXT,
    ip          TEXT,
    household_id INTEGER      -- the household it was paired in, used when the app doesn't say which
);

-- One-time codes that trade for a token; they expire after ten minutes.
CREATE TABLE IF NOT EXISTS pairing_codes (
    code_hash   TEXT PRIMARY KEY,
    user_sub    TEXT NOT NULL,
    email       TEXT,
    name        TEXT,
    scope       TEXT NOT NULL,
    created_at  INTEGER NOT NULL,
    expires_at  INTEGER NOT NULL,
    household_id INTEGER
);

-- A browser sign-in a Mac app is waiting on (server.py, /auth/app?via=browser&challenge=...): the one-time code made at
-- the end, held under the hash of a secret only that app knows, until the app collects it (two minutes at most).
CREATE TABLE IF NOT EXISTS app_sso_waiting (
    challenge   TEXT PRIMARY KEY,
    code        TEXT NOT NULL,
    expires_at  INTEGER NOT NULL
);
"""

def connect(env: str):
    """The current household's database (see the module docstring for which household that is)."""
    check_data_dir()
    hid = household_id(env)
    folder = household_dir(env, hid)
    if not folder.is_dir():
        raise NoHousehold(f"Household {hid} doesn't exist on this install.")
    conn = open_household(env, hid)
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(SCHEMA)
    # Columns added after the first release.
    cols = {r[1] for r in conn.execute("PRAGMA table_info(items)")}
    if "last_error" not in cols:
        conn.execute("ALTER TABLE items ADD COLUMN last_error TEXT")
    if "consent_expires_at" not in cols:  # from Plaid /item/get (OAuth banks)
        conn.execute("ALTER TABLE items ADD COLUMN consent_expires_at TEXT")
    if "app" not in {r[1] for r in conn.execute("PRAGMA table_info(eb_pending)")}:  # started from an app
        conn.execute("ALTER TABLE eb_pending ADD COLUMN app INTEGER NOT NULL DEFAULT 0")
    if "person" not in {r[1] for r in conn.execute("PRAGMA table_info(goals)")}:  # whose goal; empty = the household's
        conn.execute("ALTER TABLE goals ADD COLUMN person TEXT")
    if "set_aside" not in {r[1] for r in conn.execute("PRAGMA table_info(kakeibo_months)")}:  # yearly bills' monthly share
        conn.execute("ALTER TABLE kakeibo_months ADD COLUMN set_aside REAL")
    return conn


def household_path(env: str, hid: int) -> Path:
    return household_dir(env, hid) / f"finances-{env}.db"


def open_household(env: str, hid: int):
    """Household `hid`'s database file, without the schema step (connect() is the normal way in)."""
    return open_file(household_path(env, hid), f"household:{folder_name(env, hid)}")


def _s(value):
    """Stringify dates; pass everything else through."""
    return None if value is None else str(value)


def upsert_item(conn, item_id, institution_id, institution_name):
    conn.execute(
        """INSERT INTO items (item_id, institution_id, institution_name)
           VALUES (?, ?, ?)
           ON CONFLICT(item_id) DO UPDATE SET
             institution_id = excluded.institution_id,
             institution_name = excluded.institution_name""",
        (item_id, institution_id, institution_name),
    )


def upsert_account(conn, item_id, a):
    bal = a.get("balances") or {}
    conn.execute(
        """INSERT INTO accounts (account_id, item_id, name, official_name, mask, type,
                                 subtype, balance_current, balance_available,
                                 balance_limit, currency)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
           ON CONFLICT(account_id) DO UPDATE SET
             name = excluded.name, official_name = excluded.official_name,
             mask = excluded.mask, type = excluded.type, subtype = excluded.subtype,
             balance_current = excluded.balance_current,
             balance_available = excluded.balance_available,
             balance_limit = excluded.balance_limit, currency = excluded.currency,
             updated_at = datetime('now')""",
        (
            a["account_id"], item_id, a.get("name"), a.get("official_name"),
            a.get("mask"), _s(a.get("type")), _s(a.get("subtype")),
            bal.get("current"), bal.get("available"), bal.get("limit"),
            bal.get("iso_currency_code"),
        ),
    )


def upsert_transaction(conn, t):
    pfc = t.get("personal_finance_category") or {}
    conn.execute(
        """INSERT OR REPLACE INTO transactions
             (transaction_id, account_id, date, authorized_date, name, merchant_name,
              amount, currency, category_primary, category_detailed, payment_channel,
              pending, raw)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            t["transaction_id"], t["account_id"], _s(t.get("date")),
            _s(t.get("authorized_date")), t.get("name"), t.get("merchant_name"),
            t["amount"], t.get("iso_currency_code"), pfc.get("primary"),
            pfc.get("detailed"), _s(t.get("payment_channel")),
            int(bool(t.get("pending"))), json.dumps(t, default=str),
        ),
    )


def delete_transaction(conn, transaction_id):
    conn.execute("DELETE FROM transactions WHERE transaction_id = ?", (transaction_id,))


def upsert_credit_liability(conn, c):
    conn.execute(
        """INSERT OR REPLACE INTO credit_liabilities
             (account_id, last_statement_balance, last_statement_date,
              minimum_payment_amount, next_payment_due_date, last_payment_amount,
              last_payment_date, is_overdue, aprs)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            c["account_id"], c.get("last_statement_balance"),
            _s(c.get("last_statement_issue_date")), c.get("minimum_payment_amount"),
            _s(c.get("next_payment_due_date")), c.get("last_payment_amount"),
            _s(c.get("last_payment_date")),
            None if c.get("is_overdue") is None else int(c["is_overdue"]),
            json.dumps(c.get("aprs") or [], default=str),
        ),
    )


def backup_to(env: str, out: Path, which: str | int | None = None) -> str:
    """Write a consistent copy of a database to `out` and return its integrity check result ('ok' when sound). Safe
    while the app is running. `which` is "server", a household id, or None for the current household. The copy is
    encrypted with the same key as the original, so restoring it is copying it back."""
    out = Path(out)
    if out.exists():
        raise FileExistsError(f"{out} already exists")
    if which == "server":
        src, keyname = server(env), f"server:{env}"
    else:
        hid = household_id(env) if which is None else int(which)
        with use_household(hid):
            src = connect(env)
        keyname = f"household:{folder_name(env, hid)}"
    key = key_for(keyname)
    try:
        if key:
            dst = open_encrypted(out, key)
        else:
            dst = sqlite3.connect(out)
        try:
            src.backup(dst)
            return dst.execute("PRAGMA integrity_check").fetchone()[0]
        finally:
            dst.close()
    finally:
        src.close()
