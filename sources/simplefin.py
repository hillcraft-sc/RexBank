"""SimpleFIN Bridge: read-only bank feeds for people who can't (or won't) use Plaid.

The person creates a one-time Setup Token on their SimpleFIN Bridge account and pastes
it here. We claim it for an Access URL (a URL with Basic-auth credentials: a secret,
kept in the secret store), then fetch accounts and transactions each sync. Spec:
https://www.simplefin.org/protocol.html

Safety rules this module keeps:
- Only HTTPS, and only to hosts under simplefin.org (plus SIMPLEFIN_ALLOWED_HOSTS, a
  comma-separated list of extra domain suffixes the operator trusts, for self-run
  servers). The Setup Token is attacker-controllable text, so without this it would be
  a way to make the server call any address.
- Redirects are never followed (they could carry the credentials elsewhere).
- Responses are size-limited; server messages are stripped of control characters and
  shortened before they are shown or stored.
- The Access URL is never logged, printed or put in an error message.

The Bridge asks clients to stay modest (I recall about 24 requests a day and 90 days
per request; the spec doesn't say), so a sync makes one request per link and asks for
at most 90 days.
"""

import base64
import binascii
import datetime
import decimal
import json
import os
import re
import secrets
import urllib.error
import urllib.parse
import urllib.request

import db
import secretstore

from .base import Account, SourceError, Statement, store

MAX_BYTES = 10_000_000
TIMEOUT = 30
MAX_WINDOW_DAYS = 90
OVERLAP_DAYS = 7  # re-ask for the last week so late-posting rows and edits are picked up
DEFAULT_HOSTS = ("simplefin.org",)


def allowed_suffixes() -> tuple[str, ...]:
    extra = [h.strip().lower().lstrip(".") for h in os.environ.get("SIMPLEFIN_ALLOWED_HOSTS", "").split(",") if h.strip()]
    return DEFAULT_HOSTS + tuple(extra)


def check_url(url: str, credentials: bool) -> urllib.parse.SplitResult:
    """HTTPS to an allowed host. Credentials in the URL are required for an Access URL
    and forbidden in a Claim URL."""
    try:
        u = urllib.parse.urlsplit(url)
        host = (u.hostname or "").lower()
    except ValueError:
        raise SourceError("That doesn't look like a SimpleFIN token.") from None
    if u.scheme != "https" or not host:
        raise SourceError("SimpleFIN addresses must use https.")
    if not any(host == s or host.endswith("." + s) for s in allowed_suffixes()):
        raise SourceError("That token points to a server this app isn't set up to trust. "
                          "SimpleFIN Bridge tokens point to simplefin.org.")
    if credentials != bool(u.username and u.password):
        raise SourceError("That doesn't look like a SimpleFIN token.")
    return u


def clean_message(text, limit: int = 200) -> str:
    """Server-provided text made safe to show: no control characters, shortened."""
    s = re.sub(r"[\x00-\x1f\x7f]+", " ", str(text or "")).strip()
    return s[:limit]


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


_opener = urllib.request.build_opener(_NoRedirect)


def _request(url: str, method: str = "GET", auth: tuple[str, str] | None = None) -> tuple[int, bytes]:
    """(status, body). Network trouble raises SourceError without the URL in the message."""
    req = urllib.request.Request(url, method=method, data=b"" if method == "POST" else None,
                                 headers={"User-Agent": "rexbank-simplefin/1.0", "Accept": "application/json, text/plain"})
    if auth:
        token = base64.b64encode(f"{auth[0]}:{auth[1]}".encode()).decode()
        req.add_header("Authorization", "Basic " + token)
    try:
        with _opener.open(req, timeout=TIMEOUT) as r:
            return r.status, r.read(MAX_BYTES + 1)[:MAX_BYTES + 1]
    except urllib.error.HTTPError as e:
        return e.code, b""
    except (urllib.error.URLError, TimeoutError, OSError):
        raise SourceError("Couldn't reach SimpleFIN. Check the server's internet connection and try again.") from None


def claim(setup_token: str) -> str:
    """Trade a one-time Setup Token for an Access URL."""
    raw = re.sub(r"\s+", "", setup_token or "")
    if not raw or len(raw) > 2000:
        raise SourceError("Paste the Setup Token from SimpleFIN.")
    try:
        claim_url = base64.b64decode(raw + "=" * (-len(raw) % 4), altchars=b"-_" if re.search(r"[-_]", raw) else None,
                                     validate=True).decode("utf-8")
    except (binascii.Error, ValueError, UnicodeDecodeError):
        raise SourceError("That doesn't look like a SimpleFIN Setup Token.") from None
    check_url(claim_url, credentials=False)
    status, body = _request(claim_url, "POST")
    if status == 403:
        raise SourceError("SimpleFIN says this token doesn't exist or was already used. If you didn't use it yourself, "
                          "someone else may have: disable it in your SimpleFIN account and make a new one.")
    if status != 200 or len(body) > 4000:
        raise SourceError(f"SimpleFIN couldn't accept that token (error {status}). Make a new one and try again.")
    access = body.decode("utf-8", "replace").strip()
    check_url(access, credentials=True)
    return access


def _window(last_synced: str | None, now: datetime.datetime) -> tuple[int, int]:
    """(start, end) epoch seconds: since shortly before the last sync, never more than 90 days."""
    floor = now - datetime.timedelta(days=MAX_WINDOW_DAYS)
    start = floor
    if last_synced:
        try:
            prev = datetime.datetime.strptime(last_synced[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=datetime.timezone.utc)
            start = max(floor, prev - datetime.timedelta(days=OVERLAP_DAYS))
        except ValueError:
            pass
    return int(start.timestamp()), int((now + datetime.timedelta(days=1)).timestamp())


def fetch(access_url: str, start: int, end: int) -> dict:
    u = check_url(access_url, credentials=True)
    base = f"https://{u.hostname}{':' + str(u.port) if u.port else ''}{u.path.rstrip('/')}/accounts"
    qs = urllib.parse.urlencode({"start-date": start, "end-date": end, "pending": 1})
    status, body = _request(f"{base}?{qs}", auth=(urllib.parse.unquote(u.username), urllib.parse.unquote(u.password)))
    if status in (401, 403):
        raise AuthError("SimpleFIN no longer accepts this connection (access was revoked). Connect again with a new token.")
    if status == 402:
        raise SourceError("SimpleFIN says payment is required. Check your SimpleFIN Bridge subscription.")
    if status != 200:
        raise SourceError(f"SimpleFIN returned an error ({status}). It will be tried again at the next sync.")
    if len(body) > MAX_BYTES:
        raise SourceError("SimpleFIN sent more data than expected.")
    try:
        data = json.loads(body)
    except ValueError:
        raise SourceError("SimpleFIN sent something this app couldn't read.") from None
    if not isinstance(data, dict) or not isinstance(data.get("accounts"), list):
        raise SourceError("SimpleFIN sent something this app couldn't read.")
    return data


class AuthError(SourceError):
    """The credentials stopped working: the person has to connect again."""


# --- turning the response into statements ------------------------------------------

def _num(value, what: str) -> float:
    try:
        d = decimal.Decimal(str(value))
        if not d.is_finite():
            raise decimal.InvalidOperation
        return float(d)
    except (decimal.InvalidOperation, ValueError):
        raise SourceError(f"SimpleFIN sent a {what} this app couldn't read.") from None


def _kind(name: str) -> tuple[str, str]:
    n = name.lower()
    if re.search(r"credit|card|visa|mastercard|amex|discover", n):
        return "credit", "credit card"
    if re.search(r"mortgage|loan|line of credit|heloc", n):
        return "loan", "loan"
    if re.search(r"saving|money market|\bmma\b", n):
        return "depository", "savings"
    if re.search(r"invest|brokerage|ira\b|401|retire", n):
        return "investment", "brokerage"
    return "depository", "checking"


def _day(ts, fallback: datetime.date) -> str:
    try:
        t = int(ts)
        if t > 0:
            return datetime.datetime.fromtimestamp(t, datetime.timezone.utc).date().isoformat()
    except (TypeError, ValueError, OverflowError, OSError):
        pass
    return fallback.isoformat()


def statements(data: dict, default_currency: str = "USD") -> tuple[list[Statement], list[str]]:
    """(statements, warnings). Understands both protocol versions: `connections` (v2) or
    `org` (v1) for the institution name, `errlist` (v2) or `errors` (v1) for problems."""
    conns = {c.get("conn_id"): c for c in data.get("connections") or [] if isinstance(c, dict)}
    warnings = []
    for e in data.get("errlist") or []:
        if isinstance(e, dict):
            warnings.append(clean_message(e.get("msg") or e.get("code")))
    for e in data.get("errors") or []:
        warnings.append(clean_message(e))
    today = datetime.datetime.now(datetime.timezone.utc).date()
    out = []
    for a in data["accounts"]:
        if not isinstance(a, dict) or not a.get("id"):
            continue
        org = a.get("org") if isinstance(a.get("org"), dict) else {}
        conn = conns.get(a.get("conn_id")) or {}
        inst = clean_message(conn.get("org_name") or conn.get("name") or org.get("name") or org.get("domain") or "SimpleFIN", 60)
        name = clean_message(a.get("name") or "Account", 80)
        kind, sub = _kind(name)
        cur = str(a.get("currency") or "").upper()
        cur = cur if re.fullmatch(r"[A-Z]{3}", cur) else default_currency  # a custom-currency URL is never fetched
        balance = _num(a.get("balance"), "balance") if a.get("balance") not in (None, "") else None
        if balance is not None and kind in ("credit", "loan"):
            balance = abs(balance)  # the app stores what is owed as a positive number
        acct = Account(key=str(a["id"]), name=name, type=kind, subtype=sub, currency=cur, balance=balance)
        txns = []
        for t in a.get("transactions") or []:
            if not isinstance(t, dict) or t.get("id") in (None, ""):
                continue
            pending = bool(t.get("pending"))
            fallback = _day(t.get("transacted_at"), today)
            when = _day(t.get("posted"), datetime.date.fromisoformat(fallback)) if not pending else fallback
            extra = t.get("extra") if isinstance(t.get("extra"), dict) else {}
            txns.append({"date": when, "name": clean_message(t.get("description"), 120) or "Unnamed",
                         "amount": -_num(t.get("amount"), "amount"),   # SimpleFIN: positive = money in; the app: positive = out
                         "fitid": str(t["id"]), "pending": pending,
                         "category": clean_message(extra.get("category"), 40)})
        out.append(Statement(institution=inst, account=acct, txns=txns))
    return out, warnings


# --- links: connect, sync, remove ----------------------------------------------------

def _secret_id(link_id: str) -> str:
    return f"simplefin-{link_id}"


def list_links(conn) -> list[dict]:
    return [dict(r) for r in conn.execute(
        "SELECT link_id, label, created_at, last_synced_at, last_error FROM simplefin_links ORDER BY created_at")]


def connect(env: str, conn, setup_token: str, label: str) -> str:
    """Claim the token, keep the Access URL in the secret store, and return the link id.
    Nothing is saved if the claim fails."""
    label = " ".join((label or "").split())[:40] or "SimpleFIN"
    access = claim(setup_token)
    link_id = secrets.token_hex(6)
    secretstore.put_token(env, _secret_id(link_id), access, conn)
    with conn:
        conn.execute("INSERT INTO simplefin_links (link_id, label) VALUES (?, ?)", (link_id, label))
    return link_id


def remove(env: str, conn, link_id: str) -> bool:
    """Forget the connection and its credentials. Accounts and history already imported stay."""
    if not conn.execute("SELECT 1 FROM simplefin_links WHERE link_id = ?", (link_id,)).fetchone():
        return False
    secretstore.delete_token(env, _secret_id(link_id))
    with conn:
        conn.execute("DELETE FROM simplefin_links WHERE link_id = ?", (link_id,))
    return True


def sync_link(env: str, conn, link_id: str, default_currency: str = "USD") -> dict:
    """One request; stores every account it returns. Raises SourceError (AuthError when
    the connection must be redone). Records the outcome on the link either way."""
    row = conn.execute("SELECT * FROM simplefin_links WHERE link_id = ?", (link_id,)).fetchone()
    if not row:
        raise SourceError("Unknown SimpleFIN connection.")
    try:
        access = secretstore.get_token(env, _secret_id(link_id))
        if not access:
            raise AuthError("This SimpleFIN connection's credentials are missing. Connect again with a new token.")
        start, end = _window(row["last_synced_at"], datetime.datetime.now(datetime.timezone.utc))
        stmts, warnings = statements(fetch(access, start, end), default_currency)
        rows = added = 0
        for s in stmts:
            r = store(conn, s, "simplefin", allow_empty=True, replace_pending=True)
            rows += r["rows"]
            added += r["added"]
        note = ("; ".join(w for w in warnings if w))[:200] or None
        with conn:
            conn.execute("UPDATE simplefin_links SET last_synced_at = datetime('now'), last_error = ? WHERE link_id = ?",
                         (note, link_id))
        return {"label": row["label"], "accounts": len(stmts), "rows": rows, "added": added, "warnings": warnings}
    except SourceError as e:
        with conn:
            conn.execute("UPDATE simplefin_links SET last_error = ? WHERE link_id = ?", (clean_message(e), link_id))
        raise


def sync_all(env: str, log=print) -> list[tuple[str, str]]:
    """Sync every link. Returns [(label, code)] for failures, like fin.sync_all."""
    conn = db.connect(env)
    failed = []
    try:
        import settings
        currency = settings.display(conn)[0]
        for link in list_links(conn):
            try:
                r = sync_link(env, conn, link["link_id"], currency)
                log(f"SimpleFIN {link['label']}: {r['accounts']} accounts, {r['rows']} rows ({r['added']} new)")
            except AuthError as e:
                log(f"SimpleFIN {link['label']}: {e}")
                failed.append((link["label"], "SIMPLEFIN_AUTH"))
            except SourceError as e:
                log(f"SimpleFIN {link['label']}: {e}")
                failed.append((link["label"], "SIMPLEFIN_ERROR"))
    finally:
        conn.close()
    return failed
