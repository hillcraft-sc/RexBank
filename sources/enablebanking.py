"""Enable Banking: read-only bank access for the EU and UK (PSD2 open banking).

Each household registers its own Enable Banking application (free "restricted" mode,
for individual use with your own accounts), so this project never holds anyone's
credentials and ships no shared key. API docs: https://enablebanking.com/docs/api/reference/

Setup, once: the app makes an RSA key pair and a certificate; the person registers the
certificate and a redirect address at Enable Banking and pastes back the Application ID.
Per bank: start an authorization, the person approves at their bank, the bank sends
them to our redirect address with a `code` (or, if that address can't be reached from
their browser, they paste the address back: `finish()` takes either), and the code is
traded for a session that lists the accounts. A session lasts at most about 180 days.

Safety rules: the API host is fixed (no user-supplied URLs), redirects are never
followed, the private key lives only in the secret store, the JWT never leaves the
server, response sizes are capped, and bank-provided text is cleaned before display.
"""

import base64
import datetime
import hashlib
import json
import re
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request

import db
import secretstore

from .base import Account, SourceError, Statement, slug, store
from .simplefin import clean_message

API = "https://api.enablebanking.com"
KEY_ID = "enablebanking-key"
MAX_BYTES = 10_000_000
TIMEOUT = 30
OVERLAP_DAYS = 7
PENDING_MINUTES = 30
MAX_CONSENT_DAYS = 180
COUNTRIES = ["AT", "BE", "BG", "HR", "CY", "CZ", "DK", "EE", "FI", "FR", "DE", "GR", "HU", "IS", "IE", "IT", "LV", "LI", "LT",
             "LU", "MT", "NL", "NO", "PL", "PT", "RO", "SK", "SI", "ES", "SE", "GB"]


class AuthError(SourceError):
    """The key, the application, or the bank consent no longer works."""


class RateLimited(SourceError):
    """The bank limits automatic fetches (often 4 a day). Not a failure: try again later."""


# --- key, certificate, JWT --------------------------------------------------------------

def create_key(env: str, conn) -> str:
    """Make a key pair, keep the private key in the secret store, return the certificate
    (PEM) to upload to Enable Banking. Refuses to overwrite an existing key."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID
    if secretstore.get_token(env, KEY_ID):
        raise SourceError("A key already exists. Remove the Enable Banking setup first to make a new one.")
    key = rsa.generate_private_key(public_exponent=65537, key_size=4096)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "household-finance-app")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now - datetime.timedelta(minutes=5))
            .not_valid_after(now + datetime.timedelta(days=3650)).sign(key, hashes.SHA256()))
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    secretstore.put_token(env, KEY_ID, pem.decode(), conn)
    cert_pem = cert.public_bytes(serialization.Encoding.PEM).decode()
    import settings
    settings.put(conn, eb_cert=cert_pem)  # public, and needed again if the person comes back to finish registering
    return cert_pem


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def make_jwt(private_pem: str, app_id: str, now: float | None = None) -> str:
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import padding
    now = int(now or time.time())
    head = _b64(json.dumps({"typ": "JWT", "alg": "RS256", "kid": app_id}, separators=(",", ":")).encode())
    body = _b64(json.dumps({"iss": "enablebanking.com", "aud": "api.enablebanking.com", "iat": now, "exp": now + 3600},
                           separators=(",", ":")).encode())
    key = serialization.load_pem_private_key(private_pem.encode(), password=None)
    sig = key.sign(f"{head}.{body}".encode(), padding.PKCS1v15(), hashes.SHA256())
    return f"{head}.{body}.{_b64(sig)}"


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


_opener = urllib.request.build_opener(_NoRedirect)


def _request(method: str, path: str, token: str, query: dict | None = None, body: dict | None = None,
             headers: dict | None = None) -> tuple[int, dict | None]:
    """(status, parsed JSON or None). The URL is always API + path."""
    url = API + path + (("?" + urllib.parse.urlencode(query)) if query else "")
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, method=method, data=data, headers={
        "Authorization": f"Bearer {token}", "Accept": "application/json", "User-Agent": "rexbank-enablebanking/1.0",
        **({"Content-Type": "application/json"} if data else {}), **(headers or {})})
    try:
        with _opener.open(req, timeout=TIMEOUT) as r:
            raw, status = r.read(MAX_BYTES + 1), r.status
    except urllib.error.HTTPError as e:
        raw, status = e.read(MAX_BYTES + 1), e.code
    except (urllib.error.URLError, TimeoutError, OSError):
        raise SourceError("Couldn't reach Enable Banking. Check the server's internet connection and try again.") from None
    if len(raw) > MAX_BYTES:
        raise SourceError("Enable Banking sent more data than expected.")
    try:
        return status, (json.loads(raw) if raw else None)
    except ValueError:
        return status, None


def app_id(conn) -> str | None:
    import settings
    return settings.get(conn, "eb_app_id")


def _call(env: str, conn, method: str, path: str, query=None, body=None, headers=None) -> dict:
    """An authenticated call; maps the API's errors to readable ones."""
    aid, pem = app_id(conn), secretstore.get_token(env, KEY_ID)
    if not aid or not pem:
        raise SourceError("Enable Banking isn't set up yet.")
    status, data = _request(method, path, make_jwt(pem, aid), query, body, headers)
    code = clean_message((data or {}).get("error") or (data or {}).get("code") or "", 60)
    msg = clean_message((data or {}).get("message") or "", 160)
    if status == 429 or code == "ASPSP_RATE_LIMIT_EXCEEDED":
        raise RateLimited("The bank limits automatic updates (often 4 a day). It will be tried again later.")
    if status == 401 and code == "EXPIRED_SESSION":
        raise AuthError("Your approval at the bank has expired. Reconnect the bank.")
    if status in (401, 403):
        raise AuthError("Enable Banking rejected the request" + (f" ({msg})" if msg else "") +
                        ". Check the Application ID and that the certificate you uploaded matches the key.")
    if status == 404 and "SESSION" in code.upper():
        raise AuthError("The bank connection no longer exists. Reconnect the bank.")
    if status >= 400 or data is None:
        raise SourceError(f"Enable Banking returned an error ({status}{', ' + code if code else ''}).")
    return data


# --- setup and banks ---------------------------------------------------------------------

def save_app_id(env: str, conn, value: str) -> None:
    """Keep the Application ID, after checking the key and ID work together."""
    import settings
    value = (value or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9-]{8,64}", value):
        raise SourceError("The Application ID looks like letters, numbers and dashes, e.g. 1a2b3c4d-....")
    old = settings.get(conn, "eb_app_id")
    settings.put(conn, eb_app_id=value)
    try:
        _call(env, conn, "GET", "/aspsps", {"country": "FI"})
    except SourceError:
        if old:
            settings.put(conn, eb_app_id=old)
        else:
            with conn:
                conn.execute("DELETE FROM settings WHERE key = 'eb_app_id'")
        raise


def banks(env: str, conn, country: str) -> list[dict]:
    if country not in COUNTRIES:
        raise SourceError("Choose a country.")
    data = _call(env, conn, "GET", "/aspsps", {"country": country})
    out = []
    for a in data.get("aspsps") or []:
        if isinstance(a, dict) and a.get("name"):
            out.append({"name": clean_message(a["name"], 80), "country": country,
                        "max_days": min(MAX_CONSENT_DAYS, int(a.get("maximum_consent_validity") or 0) // 86400 or MAX_CONSENT_DAYS)})
    return sorted(out, key=lambda b: b["name"].lower())


def _redirect_ok(url) -> str:
    u = urllib.parse.urlsplit(str(url or ""))
    if u.scheme != "https" or not u.hostname:
        raise SourceError("Enable Banking sent an address this app won't open.")
    return url


def new_state() -> str:
    """The random value that ties the bank's return to this authorization (the server notes its household first)."""
    return secrets.token_urlsafe(24)


def start(env: str, conn, bank: str, country: str, redirect_url: str, link_id: str | None = None, app: bool = False,
          state: str | None = None) -> str:
    """Begin an authorization. Returns the bank's address for the person to open."""
    known = {b["name"]: b for b in banks(env, conn, country)}
    if bank not in known:
        raise SourceError("Choose one of the listed banks.")
    days = known[bank]["max_days"]
    valid = (datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
    state = state or new_state()
    with conn:
        conn.execute("DELETE FROM eb_pending WHERE created_at < datetime('now', ?)", (f"-{PENDING_MINUTES} minutes",))
        conn.execute("INSERT INTO eb_pending (state, bank, country, link_id, app) VALUES (?, ?, ?, ?, ?)",
                     (state, bank, country, link_id, 1 if app else 0))
    data = _call(env, conn, "POST", "/auth", body={
        "access": {"valid_until": valid}, "aspsp": {"name": bank, "country": country},
        "state": state, "redirect_url": redirect_url, "psu_type": "personal"})
    return _redirect_ok(data.get("url"))


def started_in_app(conn, state: str) -> bool:
    """Whether this authorization was started from an app, so the bank's return goes back to the app."""
    row = conn.execute("SELECT app FROM eb_pending WHERE state = ?", (state,)).fetchone()
    return bool(row and row[0])


def parse_return(text: str) -> tuple[str, str]:
    """(code, state) from the address the bank sent the person back to, pasted whole."""
    try:
        q = urllib.parse.parse_qs(urllib.parse.urlsplit((text or "").strip()).query)
    except ValueError:
        raise SourceError("That doesn't look like the address the bank sent you to.") from None
    if q.get("error"):
        raise SourceError("The bank reported that access wasn't approved: "
                          + clean_message((q.get("error_description") or q["error"])[0], 120))
    code, state = (q.get("code") or [""])[0], (q.get("state") or [""])[0]
    if not code or not state:
        raise SourceError("That address doesn't have a code in it. Paste the whole address from the page you landed on.")
    return code, state


def finish(env: str, conn, code: str, state: str) -> str:
    """Trade the code for a session and save the connection. Returns the link id."""
    row = conn.execute("SELECT * FROM eb_pending WHERE state = ? AND created_at >= datetime('now', ?)",
                       (state, f"-{PENDING_MINUTES} minutes")).fetchone()
    if not row:
        raise SourceError("This approval is too old or was already used. Start the connection again.")
    with conn:
        conn.execute("DELETE FROM eb_pending WHERE state = ?", (state,))  # one use
    data = _call(env, conn, "POST", "/sessions", body={"code": code})
    accounts = []
    for a in data.get("accounts") or []:
        if not isinstance(a, dict) or not a.get("uid"):
            continue
        ident = a.get("identification_hash") or hashlib.sha256(
            json.dumps(a.get("account_id") or a["uid"], sort_keys=True, default=str).encode()).hexdigest()
        accounts.append({"uid": str(a["uid"]), "hash": str(ident), "name": clean_message(a.get("name") or a.get("product") or "Account", 80),
                         "currency": a.get("currency") or "", "kind": clean_message(a.get("cash_account_type") or "", 10),
                         "last4": re.sub(r"\W", "", str((a.get("account_id") or {}).get("iban") or ""))[-4:]})
    session_id = str(data.get("session_id") or "")
    valid = str((data.get("access") or {}).get("valid_until") or "")
    if not session_id or not accounts or not valid:
        raise SourceError("The bank approved access but returned no accounts.")
    link_id = row["link_id"] or secrets.token_hex(6)
    with conn:
        if row["link_id"] and conn.execute("SELECT 1 FROM eb_links WHERE link_id = ?", (link_id,)).fetchone():
            conn.execute("UPDATE eb_links SET session_id = ?, valid_until = ?, accounts = ?, last_error = NULL WHERE link_id = ?",
                         (session_id, valid, json.dumps(accounts), link_id))
        else:
            conn.execute("INSERT INTO eb_links (link_id, bank, country, session_id, valid_until, accounts) VALUES (?, ?, ?, ?, ?, ?)",
                         (link_id, row["bank"], row["country"], session_id, valid, json.dumps(accounts)))
    return link_id


# --- sync --------------------------------------------------------------------------------

def _kind(raw: str, name: str) -> tuple[str, str]:
    r, n = raw.upper(), name.lower()
    if r == "CARD" or re.search(r"credit|card|visa|mastercard", n):
        return "credit", "credit card"
    if r == "SVGS" or re.search(r"saving", n):
        return "depository", "savings"
    if r == "LOAN" or re.search(r"loan|mortgage", n):
        return "loan", "loan"
    return "depository", "checking"


def _transactions(env, conn, uid: str, date_from: str | None, psu: dict | None) -> list[dict]:
    out, key = [], None
    for _ in range(200):  # paging guard
        q = {"strategy": "longest"} if not date_from else {"date_from": date_from}
        if key:
            q["continuation_key"] = key
        data = _call(env, conn, "GET", f"/accounts/{urllib.parse.quote(uid, safe='')}/transactions", q, headers=psu)
        out += [t for t in data.get("transactions") or [] if isinstance(t, dict)]
        key = data.get("continuation_key")
        if not key:
            return out
    raise SourceError("The bank returned more pages than expected.")


def _txn(t: dict) -> dict | None:
    status = str(t.get("status") or "BOOK").upper()
    if status in ("CNCL", "RJCT"):
        return None
    amt = t.get("transaction_amount") or {}
    try:
        value = abs(float(str(amt.get("amount"))))
    except ValueError:
        raise SourceError("The bank sent an amount this app couldn't read.") from None
    debit = str(t.get("credit_debit_indicator") or "").upper() == "DBIT"
    when = str(t.get("booking_date") or t.get("value_date") or t.get("transaction_date") or "")[:10]
    try:
        datetime.date.fromisoformat(when)
    except ValueError:
        when = datetime.date.today().isoformat()
    party = ((t.get("creditor") if debit else t.get("debtor")) or {}).get("name")
    remit = " ".join(str(x) for x in (t.get("remittance_information") or []) if x)
    name = clean_message(party or remit or "Unnamed", 120)
    ref = t.get("entry_reference")
    return {"date": when, "name": name, "amount": value if debit else -value,   # the app: positive = money out
            "fitid": str(ref) if ref and status == "BOOK" else None,
            "pending": status in ("PDNG", "HOLD", "OTHR", "SCHD"), "category": clean_message(remit, 60)}


def _balance(env, conn, uid: str, kind: str) -> float | None:
    data = _call(env, conn, "GET", f"/accounts/{urllib.parse.quote(uid, safe='')}/balances")
    bals = [b for b in data.get("balances") or [] if isinstance(b, dict)]
    order = {"CLBD": 0, "ITAV": 1, "XPCD": 2, "CLAV": 3}
    bals.sort(key=lambda b: order.get(str(b.get("balance_type")), 9))
    for b in bals:
        try:
            v = float(str((b.get("balance_amount") or {}).get("amount")))
        except ValueError:
            continue
        return abs(v) if kind in ("credit", "loan") else v
    return None


def sync_link(env: str, conn, link_id: str, psu: dict | None = None, default_currency: str = "USD") -> dict:
    """Fetch every account of one connection. `psu` are the person's own request headers
    (Psu-Ip-Address, Psu-User-Agent), sent only when they pressed Sync now."""
    row = conn.execute("SELECT * FROM eb_links WHERE link_id = ?", (link_id,)).fetchone()
    if not row:
        raise SourceError("Unknown bank connection.")
    try:
        first = row["last_synced_at"] is None
        date_from = None if first else (datetime.date.fromisoformat(row["last_synced_at"][:10])
                                         - datetime.timedelta(days=OVERLAP_DAYS)).isoformat()
        rows = added = 0
        for a in json.loads(row["accounts"]):
            kind, sub = _kind(a.get("kind", ""), a["name"])
            cur = a["currency"] if re.fullmatch(r"[A-Z]{3}", a.get("currency") or "") else default_currency
            txns = [x for x in (_txn(t) for t in _transactions(env, conn, a["uid"], date_from, psu)) if x]
            acct = Account(key=a["hash"], name=a["name"], type=kind, subtype=sub, mask=a.get("last4") or None, currency=cur,
                           balance=_balance(env, conn, a["uid"], kind))
            r = store(conn, Statement(row["bank"], acct, txns), "enablebanking", allow_empty=True, replace_pending=True)
            rows += r["rows"]
            added += r["added"]
        with conn:
            conn.execute("UPDATE eb_links SET last_synced_at = datetime('now'), last_error = NULL WHERE link_id = ?", (link_id,))
        return {"bank": row["bank"], "rows": rows, "added": added}
    except SourceError as e:
        with conn:
            conn.execute("UPDATE eb_links SET last_error = ? WHERE link_id = ?", (clean_message(e), link_id))
        raise


def sync_all(env: str, log=print, psu: dict | None = None) -> list[tuple[str, str]]:
    """Sync every connection (psu = the person's headers when they pressed Sync now; the
    scheduled sync sends none). [(bank, code)] for failures;
    a bank's own rate limit is logged, not reported as a failure."""
    import settings
    conn = db.connect(env)
    failed = []
    try:
        cur = settings.display(conn)[0]
        for ln in list_links(conn):
            try:
                r = sync_link(env, conn, ln["link_id"], psu, cur)
                log(f"Enable Banking {ln['bank']}: {r['rows']} rows ({r['added']} new)")
            except RateLimited as e:
                log(f"Enable Banking {ln['bank']}: {e}")
            except AuthError as e:
                log(f"Enable Banking {ln['bank']}: {e}")
                failed.append((ln["bank"], "EB_AUTH"))
            except SourceError as e:
                log(f"Enable Banking {ln['bank']}: {e}")
                failed.append((ln["bank"], "EB_ERROR"))
    finally:
        conn.close()
    return failed


def list_links(conn) -> list[dict]:
    out = []
    for r in conn.execute("SELECT link_id, bank, country, valid_until, accounts, last_synced_at, last_error FROM eb_links ORDER BY created_at"):
        d = dict(r)
        d["accounts"] = len(json.loads(d["accounts"]))
        out.append(d)
    return out


def remove(env: str, conn, link_id: str) -> bool:
    """Close the consent (best effort) and forget the connection. Imported history stays."""
    row = conn.execute("SELECT session_id FROM eb_links WHERE link_id = ?", (link_id,)).fetchone()
    if not row:
        return False
    try:
        _call(env, conn, "DELETE", f"/sessions/{urllib.parse.quote(row['session_id'], safe='')}")
    except SourceError:
        pass  # already gone or the bank is unreachable; the local forget still happens
    with conn:
        conn.execute("DELETE FROM eb_links WHERE link_id = ?", (link_id,))
    return True


def status(env: str, conn) -> dict:
    import settings
    return {"has_key": bool(secretstore.get_token(env, KEY_ID)), "app_id": app_id(conn), "countries": COUNTRIES,
            "certificate": settings.get(conn, "eb_cert"),
            "links": list_links(conn)}
