"""Web server for the container: dashboard, bank linking, "Sync now", and the
daily/monthly schedule. Everything except /healthz requires an OpenID Connect
login.

Required environment:
  PUBLIC_URL          e.g. https://finance.example.com (used for redirect URIs)
  SESSION_SECRET      random string for signing session cookies
  OIDC_ISSUER         any OpenID Connect provider, e.g. https://auth.example.com/application/o/app/
  OIDC_CLIENT_ID, OIDC_CLIENT_SECRET
  PLAID_CLIENT_ID, PLAID_SECRET_PRODUCTION, TOKEN_ENCRYPTION_KEY  (see secretstore.py)
Optional:
  ALLOWED_GROUPS      comma-separated provider groups allowed in (default: anyone
                      the sign-in provider lets through)
  PLAID_ENV           production (default) or sandbox
  PLAID_REDIRECT_URI  enables OAuth banks on phones; must be registered in Plaid
  NTFY_URL, NTFY_TOPIC, NTFY_TOKEN, DASHBOARD_URL  (see notify.py)
  SYNC_TIME (07:00), REVIEW_DAY (2), REVIEW_TIME (08:00), TZ, ENABLE_SCHEDULER (1)
"""

from collections import defaultdict
import contextlib
import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import time
from pathlib import Path
from urllib.parse import urlencode, urlparse

import uvicorn
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from authlib.integrations.starlette_client import OAuth, OAuthError
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.sessions import SessionMiddleware
from starlette.requests import Request
from starlette.responses import (FileResponse, HTMLResponse, JSONResponse, PlainTextResponse,
                                 RedirectResponse, Response, StreamingResponse)
from starlette.routing import Route

import ai_provider
import apitokens
import audit
import demomode
import localauth
import branding
import budgets
import report
import chat
import chat_router
import classify
import db
import importer
import monitor
import settings
import fin
from sources import plaid as plaid_source
import goals
import households
import autokeys
import jobs
import secretstore
import tidy
import websessions

ROOT = Path(__file__).parent
ENV = jobs.ENV


def _require(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise SystemExit(f"{name} must be set (see server.py).")
    return value


autokeys.ensure()   # a new install makes its own SESSION_SECRET and TOKEN_ENCRYPTION_KEY (data/keys.json)
PUBLIC_URL = _require("PUBLIC_URL").rstrip("/")
SESSION_SECRET = _require("SESSION_SECRET")
# How people sign in: "oidc" (an identity provider you run, such as Authentik, Authelia or Keycloak)
# or "local" (email, password and an authenticator code kept by this app; see localauth.py).
# Unset: oidc when OIDC_ISSUER is set, otherwise local.
AUTH_MODE = os.environ.get("AUTH_MODE") or ("oidc" if os.environ.get("OIDC_ISSUER") else "local")
if AUTH_MODE not in ("oidc", "local"):
    raise SystemExit("AUTH_MODE must be oidc or local.")
LOCAL = AUTH_MODE == "local"
# Pairing codes (Settings > Devices and security) are a second way to connect an app. Off by default: people sign in to the app itself.
APP_PAIRING = os.environ.get("APP_PAIRING", "").strip().lower() in ("1", "true", "yes", "on")
OIDC_ISSUER = (_require("OIDC_ISSUER").rstrip("/") + "/") if not LOCAL else ""
ALLOWED_GROUPS = {g.strip() for g in os.environ.get("ALLOWED_GROUPS", "").split(",") if g.strip()}
PLAID_REDIRECT_URI = os.environ.get("PLAID_REDIRECT_URI") or None
PUBLIC_ORIGIN = "{0.scheme}://{0.netloc}".format(urlparse(PUBLIC_URL))
# What the app calls itself on the help page, the install manifest and the offline page.
# Letters, digits, spaces and . - ' only, so it is safe in HTML, JSON and JavaScript.
APP_NAME = branding.APP_NAME


def ai_status() -> dict:
    """Which AI parts are ready (ai.py): the household's switch plus each part's key on the server."""
    import ai
    conn = db.connect(ENV)
    try:
        return {"ask": ai.ask_ready(conn), "review": ai.review_ready(conn)}
    finally:
        conn.close()


def _single_household() -> bool:
    """Whether the install has one household: then its time zone runs the schedule, as before there were several."""
    return len(households.ids(ENV)) == 1


def chat_on() -> bool:
    return ai_status()["ask"]
# Re-authentication on every sign-in (after signing out, or a device being
# signed out remotely) is the identity provider's job (shown here for Authentik): the app's authorization
# flow has an MFA (Authenticator Validation) stage, which Authentik runs on every
# sign-in to this app even when its own session is still active. This app can't
# check that here: Authentik ignores prompt=login, and auth_time is the Authentik
# login time, which that MFA step doesn't update.

oauth = OAuth()
if not LOCAL:
    oauth.register(
        name="oidc",
        client_id=_require("OIDC_CLIENT_ID"),
        client_secret=_require("OIDC_CLIENT_SECRET"),
        server_metadata_url=OIDC_ISSUER + ".well-known/openid-configuration",
        client_kwargs={"scope": "openid email profile"},
    )


def client_ip(request: Request) -> str:
    """The visitor's address, for the devices list, alerts and sign-in limits. Behind a proxy set
    TRUSTED_PROXY_HEADER to the header only your proxy sets (cf-connecting-ip for Cloudflare,
    x-forwarded-for for Caddy or nginx: the last entry is used). Unset, only the direct peer is believed."""
    name = os.environ.get("TRUSTED_PROXY_HEADER", "").strip().lower()
    if name:
        value = request.headers.get(name, "")
        if value:
            return value.split(",")[-1].strip()[:64]
    return request.client.host if request.client else ""


# --- helpers -----------------------------------------------------------------

class AmbiguousAuth(ValueError):
    """More than one Authorization header: which one is meant is a guess, so none is believed."""


def bearer_token(raw_headers) -> str | None:
    """The device token in a request's raw ASGI headers, or None if it carries no Bearer credential.
    The ONLY place the Authorization header is read: BearerGate and current_user both call it, so they can
    never disagree about which header counts. Raises AmbiguousAuth when there are several (security audit F1)."""
    values = [v for k, v in raw_headers if k.lower() == b"authorization"]
    if len(values) > 1:
        raise AmbiguousAuth()
    if values and values[0][:7].lower() == b"bearer ":
        return values[0][7:].decode("latin-1").strip()
    return None


def _account_gone(sconn, sub: str) -> bool:
    """A local account that was deleted (its sessions and devices end with it)."""
    return str(sub).startswith("local:") and not sconn.execute(
        "SELECT 1 FROM local_users WHERE id = ?", (str(sub)[6:],)).fetchone()


def _requested_household(request: Request) -> int | None:
    """The household an app asks for with X-Household (one of its person's), if it sends one."""
    raw = request.headers.get("x-household")
    if raw is None:
        return None
    try:
        return int(raw)
    except ValueError:
        return -1   # never a household: the request gets "not in that household"


def _bearer_user(request: Request, token: str) -> dict | None:
    """The user a device token belongs to ({sub, email, name, role, household, scope, bearer: True}), or None."""
    if bearer_need(request.method, request.url.path) is None:
        return None  # a second line of defence behind BearerGate: a token never counts outside its paths
    ip = client_ip(request)
    if _ip_blocked(ip):
        return None
    sconn = db.server(ENV)
    try:
        user = apitokens.authenticate(sconn, token)
        if user and _account_gone(sconn, user["sub"]):  # the person was removed: their devices go with them
            apitokens.revoke_all(sconn, user_sub=user["sub"])
            user = None
        if user:
            asked = _requested_household(request)
            if asked is None:
                user["household"], user["role"] = households.pick(sconn, user["sub"], user["household"])
            else:   # an app that names a household gets that one or nothing, never a different one
                user["household"], user["role"] = asked, households.role_of(sconn, user["sub"], asked)
                if user["role"] is None:
                    user["household"] = None
            user["admin"] = households.is_admin(sconn, user["sub"])
    finally:
        sconn.close()
    if user is None:
        _ip_fails.setdefault(ip, []).append(time.time())
        return None
    user.update(csrf=None, session=None, bearer=True)
    if user["role"] == "viewer":
        user["scope"] = "read"
    return user


def current_user(request: Request) -> dict | None:
    """The signed-in user for this request ({sub, email, name, csrf, session, household, role, admin}), or None.
    household and role are those of the household this browser (or app) is looking at: None for someone who is
    signed in but belongs to no household yet. Looked up once per request."""
    if not hasattr(request.state, "user"):
        try:
            token = bearer_token(request.scope["headers"])
            if token is not None:
                request.state.user = _bearer_user(request, token)  # never falls back to a cookie: a bad token is just not signed in
        except AmbiguousAuth:
            request.state.user = None
    if not hasattr(request.state, "user"):
        user = websessions.get(ENV, request.session.get("sid"))
        if user is not None:
            sconn = db.server(ENV)
            try:
                if _account_gone(sconn, user["sub"]):  # the person was removed
                    websessions.end(ENV, user["session"])
                    user = None
                else:
                    hid, role = households.pick(sconn, user["sub"], user["household"])
                    if hid != user["household"]:
                        websessions.set_household(ENV, user["session"], hid)
                    # A page's token is for the household it shows: after a switch in another tab, a change sent
                    # from a page still showing the old household is refused instead of landing in the new one.
                    user.update(household=hid, role=role, admin=households.is_admin(sconn, user["sub"]),
                                session_csrf=user["csrf"], csrf=house_csrf(user["csrf"], hid),
                                csrf_others=[house_csrf(user["csrf"], m["id"]) for m in households.memberships(sconn, user["sub"])
                                             if m["id"] != hid])
            finally:
                sconn.close()
        request.state.user = user
        if user is None:
            request.session.pop("sid", None)  # ended or expired: forget it
    return request.state.user


def house_csrf(session_csrf: str, hid: int | None) -> str:
    """This session's CSRF token for pages showing household `hid` (None: no household)."""
    return hmac.new(session_csrf.encode(), f"household:{hid}".encode(), hashlib.sha256).hexdigest()


def _no_household(request: Request):
    """For someone signed in who belongs to no household (or an app asking for one it isn't in)."""
    user = current_user(request)
    if request.url.path.startswith("/api/"):
        msg = ("You're not in that household." if user.get("bearer") and request.headers.get("x-household") is not None
               else "You're not in a household on this server yet.")
        return JSONResponse({"error": msg, "no_household": True}, status_code=403)
    return RedirectResponse("/welcome", status_code=303)


def _in_household(response, hid: int):
    """A streamed answer runs after the handler has returned: keep it in the household it was asked in."""
    if isinstance(response, StreamingResponse):
        inner = response.body_iterator

        async def body():
            with db.use_household(hid):
                async for chunk in inner:
                    yield chunk
        response.body_iterator = body()
    return response


def signed_in(handler):
    """Signed in, in a household or not (the welcome page, invitations, starting a household, signing out)."""
    async def wrapper(request: Request):
        if not current_user(request):
            if request.url.path.startswith("/api/"):
                return JSONResponse({"error": "not signed in"}, status_code=401)
            request.session["next"] = request.url.path
            return RedirectResponse("/auth/login", status_code=303)
        return await handler(request)
    return wrapper


def login_required(handler):
    """Signed in and in a household: the handler runs in that household (db.connect opens its database)."""
    async def wrapper(request: Request):
        user = current_user(request)
        if not user:
            if request.url.path.startswith("/api/"):
                return JSONResponse({"error": "not signed in"}, status_code=401)
            request.session["next"] = request.url.path
            return RedirectResponse("/auth/login", status_code=303)
        if user.get("household") is None:
            return _no_household(request)
        with db.use_household(user["household"]):
            return _in_household(await handler(request), user["household"])
    return wrapper


# Edits that leave a "data_changed" security event (security audit F6): path -> (plain label, alert the phone?).
# Only the path and who did it are logged, never the body. Left out on purpose: chat, previews and tests (change
# nothing), and routes that already log their own event (banks, people, pairing, sessions).
CHANGES = {
    "/api/import/commit": ("File imported", True), "/api/import/apple-card": ("Apple Card file imported", True),
    "/api/wallet/sync": ("Apple Wallet accounts synced", False), "/api/wallet/remove": ("Apple Wallet accounts removed", True),
    "/api/demo": ("Demo data added or removed", True), "/api/sync": ("Sync started by hand", False), "/api/review/run": ("Review started by hand", False),
    "/api/merchant-rules/save": ("Rule saved", False), "/api/merchant-rules/delete": ("Rule deleted", False),
    "/api/merchant-rules/bulk": ("Rules saved in bulk", False), "/api/merchant-rules/bulk-delete": ("Rules deleted in bulk", False),
    "/api/categories/save": ("Category saved", False), "/api/categories/delete": ("Category deleted", False),
    "/api/budgets/save": ("Budget changed", False), "/api/budgets/fill": ("Category limits filled in from past spending", False), "/api/goals/save": ("Goal saved", False), "/api/goals/delete": ("Goal deleted", False),
    "/api/splits/save": ("Split saved", False), "/api/splits/delete": ("Split deleted", False),
    "/api/accounts/used-by": ("Account owner changed", False), "/api/accounts/balance": ("Account balance typed in", False), "/api/setup": ("Setup changed", False),
    "/api/kakeibo/plan": ("Kakeibo plan changed", False), "/api/kakeibo/map": ("Kakeibo groups changed", False),
    "/api/kakeibo/reflect": ("Reflection saved", False), "/api/reminders": ("Reminders changed", False),
    "/api/yearly/save": ("Yearly bill saved", False), "/api/yearly/delete": ("Yearly bill removed", False),
    "/api/yearly/hide": ("Found yearly bill hidden or shown", False),
    "/api/subscriptions/save": ("Subscription saved", False), "/api/subscriptions/status": ("Subscription status changed", False),
    "/api/subscriptions/reviewed": ("Subscription reviewed", False),
    "/api/kakeibo/raise-rule": ("Raise rule changed", False), "/api/savings-plan/focus": ("Savings plan: one goal at a time on or off", False), "/api/kakeibo/raise": ("Raise added to the plan or set aside", False),
    "/api/reminders/channel": ("Where alerts go changed", True), "/api/reminders/bill": ("Bill reminder saved", False), "/api/reminders/bill/remove": ("Bill reminder removed", False),
    "/api/duplicates/merge": ("Duplicate transactions merged", False), "/api/reports/save": ("Report saved", False), "/api/reports/delete": ("Saved report deleted", False), "/api/edit-history/undo": ("Last rename or split undone", False), "/api/edit-history/redo": ("Rename or split redone", False),
    "/api/tidy/apply": ("Tidy-up applied", False), "/api/tidy/split": ("Tidy-up split applied", False),
    "/api/enablebanking/key": ("Open-banking key saved", True), "/api/enablebanking/app": ("Open-banking app saved", False),
}


def log_change(request: Request, user: dict, response) -> None:
    entry = CHANGES.get(request.url.path)
    if entry is None or getattr(response, "status_code", 500) >= 400:
        return
    label, alert = entry
    who = user.get("email") or user.get("name") or ""
    audit.record(ENV, "data_changed", who, detail=label, ip=client_ip(request),
                 device=("app: " + str(user.get("label") or "")) if user.get("bearer") else websessions.device(request.headers.get("user-agent", "")),
                 alert=(f"{branding.APP_NAME}: {label}", f"{who or 'Someone'}: {label.lower()}. If this wasn't you, sign other devices out on the Banks page.",
                        "default", "pencil2") if alert else None)


def post_guard(handler):
    """Signed in + CSRF token + same-origin, for every state-changing request."""
    async def wrapper(request: Request):
        user = current_user(request)
        if not user:
            return JSONResponse({"error": "not signed in"}, status_code=401)
        if user.get("household") is None:
            return _no_household(request)
        if user.get("role") == "viewer" and request.url.path != "/api/chat":
            return JSONResponse({"error": "Your account can look but not change things."}, status_code=403)
        with db.use_household(user["household"]):
            return _in_household(await _guarded(request, user, handler), user["household"])
    return wrapper


def _same_origin_post(request: Request, user: dict) -> JSONResponse | None:
    """The checks for a change, before the handler runs (None when they pass). A device token isn't sent by the
    browser on its own, so there is no CSRF to guard against: what it may do is its scope plus BearerGate's paths.
    A browser's change needs this session's CSRF token and, when the browser says where it came from, this site."""
    if user.get("bearer"):
        if bearer_need(request.method, request.url.path) == "write" and user.get("scope") != "write":
            return JSONResponse({"error": "This device is paired read-only."}, status_code=403)
        return None
    sent = request.headers.get("X-CSRF", "")
    # (the session's own token, which no page is given, is accepted too: tests and tools that read the database)
    if not (hmac.compare_digest(sent, user["csrf"] or "") or hmac.compare_digest(sent, user.get("session_csrf") or "")):
        if any(hmac.compare_digest(sent, t) for t in user.get("csrf_others") or ()):
            return JSONResponse({"error": "This page shows another household than the one you switched to. Reload the page.",
                                 "reload": True}, status_code=409)
        return JSONResponse({"error": "bad CSRF token"}, status_code=403)
    origin = request.headers.get("Origin")
    if origin and origin != PUBLIC_ORIGIN:
        return JSONResponse({"error": "bad origin"}, status_code=403)
    return None


async def _guarded(request: Request, user: dict, handler):
    refused = _same_origin_post(request, user)
    if refused is not None:
        return refused
    response = await handler(request)
    log_change(request, user, response)
    return response


def signed_in_post(handler):
    """A change by someone signed in, in a household or not (accepting an invitation, starting a household)."""
    async def wrapper(request: Request):
        user = current_user(request)
        if not user:
            return JSONResponse({"error": "not signed in"}, status_code=401)
        refused = _same_origin_post(request, user)
        return refused if refused is not None else await handler(request)
    return wrapper


def session_blob(request: Request) -> str:
    user = current_user(request)
    if user.get("household") is None:
        on = {"ask": False, "review": False}
    else:
        with db.use_household(user["household"]):
            on = ai_status()
    blob = {"user": user["name"], "email": user.get("email"), "csrf": user["csrf"], "server": True,
            "oauthRedirect": bool(PLAID_REDIRECT_URI), "chat": on["ask"], "review": on["review"], "ai_name": ai_provider.label(),
            "role": user.get("role"), "people": user.get("role") == "owner", "admin": bool(user.get("admin")),
            "demo": demomode.ON, **_household_blob(user)}
    return fin.script_json(blob)


def _household_blob(user: dict) -> dict:
    """The household being looked at and the others this person can switch to (names only)."""
    sconn = db.server(ENV)
    try:
        mine = households.memberships(sconn, user["sub"])
        waiting = households.waiting_for(sconn, user["sub"])
    finally:
        sconn.close()
    here = next((h for h in mine if h["id"] == user.get("household")), None)
    return {"household": {"id": here["id"], "name": here["name"]} if here else None,
            "households": [{"id": h["id"], "name": h["name"], "role": h["role"]} for h in mine],
            "invitations": len(waiting)}


def inject_session(html: str, request: Request) -> str:
    marker = "const SESSION = /*__SESSION__*/null"
    return html.replace(marker, "const SESSION = " + session_blob(request), 1)


# --- Content-Security-Policy -------------------------------------------------
# Every page gets a fresh nonce on each request, stamped on its own <script> and
# <style> elements; nothing else may run or style the page (no inline handlers,
# no style attributes, no eval). Data can only be sent back to this app (and,
# on the Banks page, to Plaid). Pages without Plaid also require Trusted Types,
# so HTML strings can only enter the DOM through the "rexbank-html" policy.
#
# CSP_MODE=enforce (default) has browsers block violations and report them to
# /csp-report, which logs them. CSP_MODE=report sends the policy as Report-Only
# instead (for trying out a policy change); CSP_ALWAYS is enforced in both modes.
CSP_MODE = os.environ.get("CSP_MODE", "enforce")
CSP_ALWAYS = "frame-ancestors 'none'; object-src 'none'; base-uri 'none'; form-action 'self'"
PLAID_ORIGIN = "https://cdn.plaid.com"  # Link's script and frame; it can't be self-hosted
PLAID_API = "https://sandbox.plaid.com" if ENV == "sandbox" else "https://production.plaid.com"
NONCE_TAG = re.compile(r"<(script|style)(?=[\s>])")


def csp(nonce: str, plaid: bool = False, frames: bool = False, framed: bool = False) -> str:
    """frames: the page shows our own pages in its main panel; framed: it is one of those pages."""
    rules = {
        "default-src": "'none'",
        "script-src": f"'nonce-{nonce}' 'strict-dynamic'" + (f" {PLAID_ORIGIN}" if plaid else ""),
        # Plaid's Link script adds its own <style> element, so the Banks page allows
        # inline styles; CSS can't run code, and img/font/connect rules leave it nowhere
        # to send data. Scripts stay nonce-only everywhere.
        "style-src": "'self' 'unsafe-inline'" if plaid else f"'self' 'nonce-{nonce}'",  # 'self': the shared /ui.css
        "img-src": "'self' data:",
        "connect-src": "'self'" + (f" {PLAID_API}" if plaid else ""),
        "frame-src": PLAID_ORIGIN if plaid else "'self'" if frames else "'none'",
        "manifest-src": "'self'",
        "worker-src": "'self'",
        "frame-ancestors": "'self'" if framed else "'none'", "object-src": "'none'", "base-uri": "'none'", "form-action": "'self'",
    }
    if not plaid:  # Plaid's Link script isn't written for Trusted Types
        rules["require-trusted-types-for"] = "'script'"
        rules["trusted-types"] = "rexbank-html rexbank-sw"
    if CSP_MODE == "enforce":
        rules["upgrade-insecure-requests"] = ""
    rules["report-uri"] = "/csp-report"
    return "; ".join(f"{k} {v}".strip() for k, v in rules.items())


def branded(text: str, escape: bool = False) -> str:
    """Fill in {{APP_NAME}}, {{PUBLIC_URL}}, {{CURRENCY}} and {{LOCALE}} in a page or static file."""
    from html import escape as esc
    name, url = (esc(APP_NAME), esc(PUBLIC_URL)) if escape else (APP_NAME, PUBLIC_URL)
    text = text.replace("{{APP_NAME}}", name).replace("{{PUBLIC_URL}}", url)
    if "{{CURRENCY}}" in text or "{{LOCALE}}" in text:  # saved settings win over the environment
        conn = db.connect(ENV)
        try:
            currency, locale = settings.display(conn)
        finally:
            conn.close()
        text = text.replace("{{CURRENCY}}", currency).replace("{{LOCALE}}", locale)
    return text


def _asset_version(name: str) -> str:
    import hashlib
    try:
        return hashlib.sha1((ROOT / "static" / name).read_bytes()).hexdigest()[:10]
    except OSError:
        return "0"


ASSET_VERSIONS = {f"/{n}": _asset_version(n) for n in ("ui.css", "page.js")}


def page(html: str, status_code: int = 200, plaid: bool = False, frames: bool = False, framed: bool = False) -> HTMLResponse:
    nonce = secrets.token_urlsafe(18)
    # The shared style and script are cached by browsers and by Cloudflare for hours; a version in the address
    # makes every deploy take effect at once (otherwise a page can meet an old style sheet).
    for path, v in ASSET_VERSIONS.items():
        html = html.replace(f'"{path}"', f'"{path}?v={v}"')
    # Safe to stamp textually: data embedded in pages has every "<" escaped (fin.script_json).
    html = NONCE_TAG.sub(lambda m: f'<{m.group(1)} nonce="{nonce}"', html)
    headers = {"Cache-Control": "no-store",
               # Plaid opens bank sign-in (OAuth) in a pop-up from the Banks page.
               "Cross-Origin-Opener-Policy": "same-origin-allow-popups" if plaid else "same-origin"}
    if framed:  # shown inside the dashboard's main panel, and nowhere else
        headers["X-Frame-Options"] = "SAMEORIGIN"
    if CSP_MODE == "enforce":
        headers["Content-Security-Policy"] = csp(nonce, plaid, frames, framed)
    else:
        headers["Content-Security-Policy"] = CSP_ALWAYS.replace("frame-ancestors 'none'", "frame-ancestors 'self'" if framed else "frame-ancestors 'none'")
        headers["Content-Security-Policy-Report-Only"] = csp(nonce, plaid, frames, framed)
    return HTMLResponse(html, status_code=status_code, headers=headers)


def message_page(title: str, body: str, status_code: int = 200, extra: str = "") -> HTMLResponse:
    """A small standalone page. body is one paragraph; extra is more HTML after it."""
    import html as h
    return page(f"""<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{h.escape(title)}</title><link rel="icon" href="/favicon.ico"><link rel="stylesheet" href="/ui.css">
<meta name="theme-color" content="#f4f5fa" media="(prefers-color-scheme: light)"><meta name="theme-color" content="#0d0f17" media="(prefers-color-scheme: dark)">
<body><div class="auth"><main class="box"><a class="brand" href="/"><img src="/logo.png" alt="" width="40" height="40">{h.escape(APP_NAME)}</a>
<div class="card"><h1>{h.escape(title)}</h1><p class="sub">{body}</p>{extra}</div></main></div>""", status_code)


# --- auth --------------------------------------------------------------------

_ip_fails: dict[str, list[float]] = {}
IP_FAIL_LIMIT = 20
IP_WINDOW = 15 * 60


def _ip_blocked(ip: str) -> bool:
    now = time.time()
    recent = [t for t in _ip_fails.get(ip, []) if now - t < IP_WINDOW]
    _ip_fails[ip] = recent
    if len(_ip_fails) > 5000:  # never let a flood of addresses grow this without bound
        _ip_fails.clear()
    return len(recent) >= IP_FAIL_LIMIT


async def _form(request: Request) -> dict[str, str] | None:
    """A small urlencoded form from this site, or None if it didn't come from here."""
    from urllib.parse import parse_qs
    origin = request.headers.get("Origin") or request.headers.get("Referer", "")
    if not origin or urlparse(origin)._replace(path="", query="", fragment="").geturl() != PUBLIC_ORIGIN:
        return None
    raw = parse_qs((await request.body())[:8192].decode("utf-8", "replace"))
    return {k: v[0] for k, v in raw.items()}


def _settle(user: dict, provider: bool = False, email_verified=None) -> int | None:
    """After a sign-in: record the person, give someone in no household what's waiting for them, and return the
    household to show (None: they're signed in but belong to none yet; /welcome explains).
    With an identity provider, a newcomer is handled by the sign-up mode (households.py), and the first person to
    sign in to a new install becomes its admin and the first household's owner (or, with ADMIN_EMAILS, only those)."""
    sub, email, name = user["sub"], (user.get("email") or "").strip().lower() or None, user.get("name")
    sconn = db.server(ENV)
    try:
        # The provider vouches for the email unless it says otherwise; a local account's email is only what was typed.
        verified = bool(provider and email and email_verified is not False)
        households.ensure_user(sconn, sub, email, name, verified=verified)
        if not households.memberships(sconn, sub):
            for inv in households.waiting_for(sconn, sub):
                try:
                    households.accept_waiting(ENV, sconn, sub, email, name, inv["kind"], inv["household_id"])
                except households.HouseholdError:
                    pass
        if provider and not households.memberships(sconn, sub):
            allowed = households.admin_emails()
            first = sconn.execute("SELECT MIN(id) FROM households").fetchone()[0]
            unclaimed = first is not None and not households.members(sconn, first)
            if not households.any_admin(sconn) and unclaimed and (not allowed or (verified and email in allowed)):
                households.add_member(sconn, sub, first, "owner")
                households.set_admin(sconn, sub, True)
                print(f"[auth] {email or sub} is the first to sign in: admin and owner of the first household", flush=True)
            elif households.signup_mode(sconn) == "join" and first is not None:
                households.add_member(sconn, sub, first, "owner")
            elif households.signup_mode(sconn) == "open":
                households.create(ENV, households.default_name(name, email), owner_sub=sub)
        hid, _ = households.pick(sconn, sub, None)
        if hid is not None:
            households.remember(sconn, sub, hid)
        return hid
    finally:
        sconn.close()


def _signup_open() -> bool:
    sconn = db.server(ENV)
    try:
        return LOCAL and households.signup_mode(sconn) == "open"
    finally:
        sconn.close()


SIGNUP_BY = "sign-up"   # created_by of the invitations open sign-up makes
SIGNUPS_PER_ADDRESS, SIGNUPS_PER_HOUR = 5, 30
_signups: list[tuple[float, str]] = []


def _signup_form(error: str = "", email: str = "", name: str = "") -> HTMLResponse:
    import html as h
    err = f"<p class='err' role='alert'>{h.escape(error)}</p>" if error else ""
    return message_page(f"Create a {APP_NAME} account", "You get an empty household of your own. Next you choose a password and "
                        "set up an authenticator app.", extra=(
        err + "<form method='post' action='/auth/signup'>"
        f"<label for='email'>Email</label><input id='email' name='email' type='email' autocomplete='email' required value='{h.escape(email, quote=True)}'>"
        f"<label for='name'>First name</label><input id='name' name='name' maxlength='40' required value='{h.escape(name, quote=True)}'>"
        "<button class='btn primary' type='submit'>Continue</button> <a class='btn secondary' href='/auth/login'>I have an account</a></form>"))


async def auth_signup(request: Request):
    """Open sign-up with this server's own accounts (when the admin allows it): a short-lived invitation to start a
    household, handed straight to the page that creates the account. Limited per address and per hour."""
    if not _signup_open():
        return message_page("Sign-up is closed", "Accounts on this server are by invitation. Ask the person who runs it.", 404)
    if request.method == "GET":
        return _signup_form()
    form = await _form(request)
    if form is None:
        return message_page("Not created", "That request didn't come from this site.", 403)
    ip, now = client_ip(request), time.time()
    _signups[:] = [(t, a) for t, a in _signups if t > now - 3600]
    if _ip_blocked(ip) or sum(a == ip for _, a in _signups) >= SIGNUPS_PER_ADDRESS or len(_signups) >= SIGNUPS_PER_HOUR:
        return message_page("Too many sign-ups", "Wait a while, then try again.", 429)
    sconn = db.server(ENV)
    try:
        try:
            email = localauth.clean_email(form.get("email", ""))
        except localauth.AuthError as e:
            return _signup_form(str(e), form.get("email", ""), form.get("name", ""))
        if not " ".join((form.get("name") or "").split()):
            return _signup_form("Enter your first name.", email, "")
        if localauth.find(sconn, email):
            return _signup_form("There's already an account for this email. Sign in with it instead.", email, form.get("name", ""))
        code = localauth.create_invite(sconn, email, form.get("name"), "owner", SIGNUP_BY, hours=1, kind="new")
    finally:
        sconn.close()
    _signups.append((now, ip))
    audit.record(ENV, "sign_up_started", email, device=websessions.device(request.headers.get("user-agent", "")), ip=ip)
    return RedirectResponse(f"/auth/invite?code={code}", status_code=303)


def _login_form(error: str = "", email: str = "") -> HTMLResponse:
    import html as h
    err = f"<p class='err' role='alert'>{h.escape(error)}</p>" if error else ""
    if _signup_open():
        err += "<p class='muted'>New here? <a href='/auth/signup'>Create an account</a>.</p>"
    if demomode.ON:
        return message_page(f"Sign in to {APP_NAME}", f"This is a demo with made-up data. Sign in as <b>{demomode.EMAIL.replace('@', '<span>@</span>')}</b> with the password "
                            f"<b>{demomode.PASSWORD}</b>; leave the code empty.", extra=(
            err + "<form method='post' action='/auth/login' autocomplete='on'>"
            f"<label for='email'>Email</label><input id='email' name='email' type='email' autocomplete='username' required value='{h.escape(email or demomode.EMAIL, quote=True).replace('@', '&#64;')}'>"
            "<label for='password'>Password</label><input id='password' name='password' type='password' autocomplete='current-password' required>"
            "<input id='code' name='code' type='hidden' value=''>"
            "<button class='btn primary' type='submit'>Sign in</button></form>"))
    return message_page(f"Sign in to {APP_NAME}", "Enter your email, password and the 6-digit code from your authenticator app.", extra=(
        err + "<form method='post' action='/auth/login' autocomplete='on'>"
        f"<label for='email'>Email</label><input id='email' name='email' type='email' autocomplete='username' required value='{h.escape(email, quote=True)}'>"
        "<label for='password'>Password</label><input id='password' name='password' type='password' autocomplete='current-password' required>"
        "<label for='code'>Authenticator code (or a recovery code)</label><input id='code' name='code' inputmode='numeric' autocomplete='one-time-code' required>"
        "<button class='btn primary' type='submit'>Sign in</button></form>"))


async def auth_login(request: Request):
    if not LOCAL:
        request.session.pop("app_sso", None)  # a plain web sign-in is never turned into an app sign-in
        return await oauth.oidc.authorize_redirect(request, PUBLIC_URL + "/auth/callback")
    conn = db.server(ENV)
    try:
        empty = localauth.user_count(conn) == 0
    finally:
        conn.close()
    if empty:
        return message_page("Set up " + APP_NAME, "There are no accounts yet. The person who runs this server can find the setup link "
                            "in its log (look for “first-run setup”). Open that link to create the first account.", 200)
    if request.method == "GET":
        return _login_form()
    ip, ua = client_ip(request), request.headers.get("user-agent", "")
    form = await _form(request)
    if form is None:
        return message_page("Sign-in failed", "That request didn't come from this site. <a href='/auth/login'>Try again</a>.", 403)
    if _ip_blocked(ip):
        audit.record(ENV, "sign_in_refused", form.get("email"), detail="too many tries from this address", device=websessions.device(ua), ip=ip)
        return message_page("Too many tries", "Wait a few minutes, then <a href='/auth/login'>try again</a>.", 429)
    email = form.get("email", "")
    user, err = await _local_attempt(email, form.get("password", ""), form.get("code", ""), ip, ua)
    if user is None:
        return _login_form(err or localauth.FAILED, email)
    nxt = request.session.pop("next", "/")
    request.session.clear()  # fresh session after login
    hid = _settle(user)
    request.session["sid"] = websessions.create(ENV, {"sub": user["sub"], "email": user["email"], "name": user["name"]}, ua, ip, hid)
    print(f"[auth] signed in: {user['email']} ({websessions.device(ua)})", flush=True)
    audit.sign_in(ENV, user["email"], user["name"], websessions.device(ua), ip)
    return RedirectResponse(nxt if nxt.startswith("/") and not nxt.startswith("//") else "/", status_code=303)


APP_SSO_CODE_SECONDS = 120


async def auth_app(request: Request):
    """Start a single sign-on for an app (opened in the system's secure sign-in sheet). With the server's own
    accounts there is no sign-in service, so the app uses its email and password form instead."""
    if LOCAL:
        return message_page("Not available", "This server has its own accounts. Use the email and password boxes in the app.", 404)
    # "page": the Mac opens this in the person's own browser, which won't follow a redirect into another app unless
    # they click something first, so that sign-in ends on a page with an Open button instead of a redirect.
    challenge = (request.query_params.get("challenge") or "").lower()
    if request.query_params.get("via") == "browser" and re.fullmatch(r"[0-9a-f]{64}", challenge):
        # The Mac app waits for its code by asking the server (/api/app/sso-poll), so nothing has to be opened in the app.
        request.session["app_sso"], request.session["app_challenge"] = "poll", challenge
    else:
        request.session["app_sso"] = "page" if request.query_params.get("via") == "browser" else True
    return await oauth.oidc.authorize_redirect(request, PUBLIC_URL + "/auth/callback")


async def _local_attempt(email: str, password: str, code: str, ip: str, ua: str) -> tuple[dict | None, str | None]:
    """One password + authenticator sign-in try, for the web form and the apps alike: the same lockout, the same
    per-address limit and the same security log. Returns (user, None) or (None, the message to show)."""
    from starlette.concurrency import run_in_threadpool
    email_key = (email or "").strip().lower()

    def attempt():
        c = db.server(ENV)
        try:
            before = any(u["locked"] for u in localauth.list_users(c) if u["email"] == email_key)
            user, err = localauth.sign_in(c, email, password, code)
            locked = any(u["locked"] for u in localauth.list_users(c) if u["email"] == email_key)
            return user, err, locked and not before
        finally:
            c.close()
    user, err, newly_locked = await run_in_threadpool(attempt)
    if user is None:
        _ip_fails.setdefault(ip, []).append(time.time())
        if newly_locked:
            audit.record(ENV, "account_locked", email_key, detail="too many wrong tries", device=websessions.device(ua), ip=ip,
                         alert=(f"{APP_NAME}: account locked", f"Too many wrong sign-in tries for {email_key} "
                                f"({websessions.device(ua)}" + (f", {ip}" if ip else "") + "). It is locked for 15 minutes.", "high", "lock"))
        else:
            audit.record(ENV, "sign_in_failed", email_key[:80], detail="wrong details", device=websessions.device(ua), ip=ip)
    return user, err


def _qr_svg(text: str) -> str:
    """A QR code as an inline SVG (no script, no style attribute), for pages built on the server."""
    import segno
    return segno.make(text, error="m").svg_inline(scale=5, border=2, dark="#000", light="#fff", omitsize=True)


def _invite_form(code: str, inv: dict, error: str = "", email: str = "", name: str = "") -> HTMLResponse:
    import html as h
    secret = localauth.invite_secret(code)
    uri = localauth.otpauth_uri(secret, inv["email"] or email or "account", APP_NAME)
    err = f"<p class='err' role='alert'>{h.escape(error)}</p>" if error else ""
    who = (f"<p>Creating the account for <b>{h.escape(inv['email'])}</b>.</p>"
           f"<input name='username' value='{h.escape(inv['email'], quote=True)}' autocomplete='username' hidden readonly>"  # lets a password manager file the new password under this email
           if inv["email"] else
           f"<label for='email'>Your email</label><input id='email' name='email' type='email' autocomplete='username' required value='{h.escape(email, quote=True)}'>"
           f"<label for='name'>Your first name</label><input id='name' name='name' maxlength='40' required value='{h.escape(name, quote=True)}'>")
    return message_page(f"Create your {APP_NAME} sign-in", "Choose a password, then add this account to an authenticator app.", extra=(
        err + "<form method='post' action='/auth/invite'>"
        f"<input type='hidden' name='code' value='{h.escape(code, quote=True)}'>{who}"
        "<label for='password'>Password (12 or more characters; a few random words work well)</label>"
        "<input id='password' name='password' type='password' autocomplete='new-password' required minlength='12'>"
        "<h2>Authenticator app</h2><p class='muted'>Open an authenticator app (any one, including those built into password managers) on your phone "
        f"and scan this code:</p><div class='qrimg' role='img' aria-label='QR code for your authenticator app'>{_qr_svg(uri)}</div>"
        f"<details><summary class='muted'>Can't scan it? Type the key instead</summary><p><code>{h.escape(' '.join(secret[i:i + 4] for i in range(0, len(secret), 4)))}</code></p>"
        f"<p class='muted'>Or open this address on the phone that has the app: <code>{h.escape(uri)}</code></p></details>"
        "<label for='totp'>The 6-digit code it shows now</label><input id='totp' name='totp' inputmode='numeric' autocomplete='one-time-code' required>"
        "<button class='btn primary' type='submit'>Create account</button></form>"))


ROLE_WORDS = {"owner": "an owner", "member": "a member", "viewer": "someone who can look but not change things"}


def _for_an_account(conn, inv: dict) -> bool:
    """An invitation to join (or start) a household, for an email that already has an account."""
    return inv["kind"] in ("join", "new") and bool(inv["email"]) and localauth.find(conn, inv["email"]) is not None


def _invite_for_account(request: Request, conn, code: str, inv: dict) -> HTMLResponse:
    """Someone who has an account accepts an invitation by opening its link while signed in as that email. The link
    is the proof that it reached them: a local account's email isn't checked by anyone."""
    import html as h
    from urllib.parse import quote
    user = current_user(request)
    if not user or user.get("bearer"):
        request.session["next"] = "/auth/invite?code=" + quote(code)
        return message_page("Sign in to accept", f"There's already an account for <b>{h.escape(inv['email'])}</b>. "
                            "Sign in with it and this invitation opens again.",
                            extra="<a class='btn primary' href='/auth/login'>Sign in</a>")
    if (user.get("email") or "").lower() != inv["email"]:
        return message_page("Not for this account", f"This invitation is for <b>{h.escape(inv['email'])}</b>, and you're signed in as "
                            f"<b>{h.escape(user.get('email') or user['name'])}</b>. Sign out, then sign in as "
                            f"{h.escape(inv['email'])} and open the link again.", 403)
    if inv["kind"] == "join":
        house = households.get(conn, inv["household_id"])
        if not house:
            return message_page("Link expired", "The household you were invited to no longer exists.", 410)
        what = f"Join <b>{h.escape(house['name'])}</b> as {ROLE_WORDS.get(inv['role'], 'a member')}?"
    else:
        what = "Start a household of your own on this server? It starts empty."
    return message_page("Accept the invitation", what, extra=(
        "<form method='post' action='/auth/invite'>"
        f"<input type='hidden' name='code' value='{h.escape(code, quote=True)}'>"
        f"<input type='hidden' name='csrf' value='{h.escape(user['csrf'], quote=True)}'>"
        "<input type='hidden' name='action' value='accept'>"
        "<button class='btn primary' type='submit'>Accept</button> <a class='btn secondary' href='/'>Not now</a></form>"))


async def _accept_for_account(request: Request, conn, code: str, inv: dict, form: dict):
    user = current_user(request)
    sent = form.get("csrf", "")
    if (not user or user.get("bearer") or (user.get("email") or "").lower() != inv["email"]
            or not any(hmac.compare_digest(sent, t or "") for t in [user["csrf"], user.get("session_csrf"), *(user.get("csrf_others") or ())])):
        return message_page("Not accepted", "Open the invitation link again while signed in as the invited email.", 403)
    try:
        hid = households.accept_invite(ENV, conn, user["sub"], user["email"], user["name"], inv)
    except households.HouseholdError as e:
        return message_page("Not accepted", str(e), 410)
    localauth.use_invite(conn, code)
    audit.record(ENV, "invitation_accepted", user["email"], detail=f"household {hid}", ip=client_ip(request))
    _look_at(request, hid)
    return RedirectResponse("/" if inv["kind"] == "join" else "/setup", status_code=303)


async def auth_invite(request: Request):
    if not LOCAL:
        return message_page("Not available", "This install signs in through an identity provider.", 404)
    conn = db.server(ENV)
    try:
        if request.method == "GET":
            code = request.query_params.get("code", "")
            inv = localauth.get_invite(conn, code)
            if not inv:
                return message_page("Link expired", "This link has expired or was already used. Ask for a new one.", 410)
            if _for_an_account(conn, inv):
                return _invite_for_account(request, conn, code, inv)
            return _invite_form(code, inv)
        from starlette.concurrency import run_in_threadpool
        form = await _form(request)
        if form is None:
            return message_page("Not created", "That request didn't come from this site.", 403)
        code = form.get("code", "")
        inv = localauth.get_invite(conn, code)
        if not inv:
            return message_page("Link expired", "This link has expired or was already used. Ask for a new one.", 410)
        if _for_an_account(conn, inv):
            return await _accept_for_account(request, conn, code, inv, form)
        if _ip_blocked(client_ip(request)):
            return message_page("Too many tries", "Wait a few minutes, then try again.", 429)
        def redeem():
            c = db.server(ENV)  # its own connection: SQLite connections can't cross threads
            try:
                made, codes = localauth.redeem(c, code, form.get("email"), form.get("name"), form.get("password", ""), form.get("totp", ""))
                try:
                    households.accept_invite(ENV, c, made["sub"], made["email"], made["name"], made["invite"])
                except households.HouseholdError as e:   # the household went away meanwhile: the account stays
                    print(f"[auth] invitation for {made['email']} not applied: {e}", flush=True)
                return made, codes
            finally:
                c.close()
        try:
            user, recovery = await run_in_threadpool(redeem)
        except localauth.AuthError as e:
            _ip_fails.setdefault(client_ip(request), []).append(time.time())
            return _invite_form(code, inv, str(e), form.get("email", ""), form.get("name", ""))
        if user["reset"]:
            websessions.end_all(ENV, user["email"])
            _c = db.server(ENV)
            try:
                apitokens.revoke_all(_c, email=user["email"])  # a reset ends paired apps too
            finally:
                _c.close()
        audit.record(ENV, "account_created" if not user["reset"] else "account_reset", user["email"], detail=user["role"],
                     device=websessions.device(request.headers.get("user-agent", "")), ip=client_ip(request))
    finally:
        conn.close()
    import html as h
    return message_page("Account ready", "Save these recovery codes somewhere safe. Each works once if you lose your authenticator app. "
                        "They are not shown again.", extra=(
        "<p>" + "<br>".join(f"<code>{h.escape(c)}</code>" for c in recovery) + "</p><a class='btn primary' href='/auth/login'>Sign in</a>"))


async def auth_callback(request: Request):
    if LOCAL:
        return message_page("Not available", "This install signs in with its own accounts.", 404)
    try:
        token = await oauth.oidc.authorize_access_token(request)  # verifies the ID token
    except OAuthError as e:
        return message_page("Sign-in failed", f"The sign-in service returned an error ({e.error}). "
                                              f"<a href='/auth/login'>Try again</a>.", 400)
    except Exception as e:  # e.g. provider unreachable, invalid ID token signature
        print(f"[auth] sign-in failed: {type(e).__name__}: {e}", flush=True)
        return message_page("Sign-in failed", "Couldn't complete sign-in with the sign-in service. "
                                              "<a href='/auth/login'>Try again</a>.", 400)
    info = token.get("userinfo") or {}
    groups = set(info.get("groups") or [])
    ua = request.headers.get("user-agent", "")
    # Cloudflare's visitor address, shown in the devices list and alerts (display only).
    ip = client_ip(request)
    if ALLOWED_GROUPS and not (groups & ALLOWED_GROUPS):
        who = info.get("email") or info.get("preferred_username") or "unknown"
        audit.record(ENV, "sign_in_refused", info.get("email"), detail="not in an allowed group",
                     device=websessions.device(ua), ip=ip,
                     alert=(f"Refused sign-in to {APP_NAME}", f"{who} passed the sign-in service but isn't in an allowed group "
                            f"({websessions.device(ua)}" + (f", {ip}" if ip else "") + ").", "high", "no_entry"))
        return message_page("No access", "Your account isn't in a group allowed to use this app.", 403)
    nxt = request.session.pop("next", "/")
    from_app = request.session.pop("app_sso", False)
    challenge = request.session.pop("app_challenge", None)
    request.session.clear()  # fresh session after login
    user = {"sub": info.get("sub"), "email": info.get("email"),
            "name": info.get("given_name") or info.get("name") or info.get("preferred_username") or info.get("email")}
    hid = _settle(user, provider=True, email_verified=info.get("email_verified"))
    if from_app == "poll" and challenge:
        # A Mac app waiting on this in the person's own browser. Anyone can build a link that names a challenge of their
        # own, so nothing is handed over until the person confirms, on this page, that the code shown matches the one
        # in their app (the app shows the first 8 characters of the challenge). The code is made only on that click.
        token = secrets.token_urlsafe(24)
        request.session["app_confirm"] = {"user": user, "hid": hid, "challenge": challenge, "token": token,
                                          "exp": int(time.time()) + 300}
        import html as h
        shown = f"{challenge[:4].upper()}-{challenge[4:8].upper()}"
        return message_page(
            "Sign in to " + APP_NAME + "?",
            f"{h.escape(user['email'] or user['name'] or '')} is signing in on a Mac. Only go on if {h.escape(APP_NAME)} on your Mac "
            f"is showing this same code:",
            extra=f"<p><b style='font-size:1.6em;letter-spacing:.08em'>{shown}</b></p>"
                  f"<form method='post' action='/auth/app/confirm'><input type='hidden' name='t' value='{token}'>"
                  f"<button class='primary' type='submit'>Yes, it matches: sign in</button></form>"
                  f"<p class='sub'>If you didn't just click sign in in the app, close this page.</p>")
    if from_app:
        # The app opened this sign-in in the system's secure browser sheet. No web session is made: the sheet is told
        # to go to rexbank://, carrying a one-time code (2 minutes) that the app trades for its own device token.
        conn = db.server(ENV)
        try:
            role = households.role_of(conn, user["sub"], hid)
            made = apitokens.create_pairing(conn, user, "write", ttl=APP_SSO_CODE_SECONDS, household_id=hid)
        finally:
            conn.close()
        audit.record(ENV, "app_sso_signin", user["email"], detail="signed in for an app", device=websessions.device(ua), ip=ip)
        back = "rexbank://signed-in?" + urlencode({"code": made["code"]})
        if from_app == "page":
            import html as h
            return message_page("Open " + APP_NAME, "You're signed in. Open the app to finish; this link works once and for two minutes.",
                                extra=f"<p><a class='btn primary' href='{h.escape(back)}'>Open {h.escape(APP_NAME)}</a></p>")
        return RedirectResponse(back, status_code=303)
    request.session["sid"] = websessions.create(ENV, user, ua, ip, hid)
    print(f"[auth] signed in: {user['email']} ({websessions.device(ua)})", flush=True)
    audit.sign_in(ENV, user["email"], user["name"], websessions.device(ua), ip)
    return RedirectResponse(nxt if nxt.startswith("/") and not nxt.startswith("//") else "/", status_code=303)


async def auth_logout(request: Request):
    """GET: a "Sign out?" button (so a link or another site can't sign you out).
    POST with this session's CSRF token: end the session."""
    import html as h
    from urllib.parse import parse_qs
    user = current_user(request)
    if user and request.method == "GET":
        return message_page("Sign out?", f"This signs you out of {APP_NAME} on this device.", extra=(
            "<form method='post' action='/auth/logout'>"
            f"<input type='hidden' name='csrf' value='{h.escape(user['csrf'], quote=True)}'>"
            "<button class='btn primary' type='submit'>Sign out</button> <a class='btn secondary' href='/'>Cancel</a></form>"))
    if user:
        form = parse_qs((await request.body())[:4096].decode("utf-8", "replace"))
        origin = request.headers.get("Origin")
        sent = (form.get("csrf") or [""])[0]   # from a page showing any of this person's households
        if (not any(hmac.compare_digest(sent, t or "") for t in [user["csrf"], user.get("session_csrf"), *(user.get("csrf_others") or ())])
                or (origin and origin != PUBLIC_ORIGIN)):
            return message_page("Not signed out", "That sign-out request didn't come from this app. "
                                                  "<a href='/auth/logout'>Sign out here</a>.", 403)
        websessions.end(ENV, user["session"])  # a copy of the cookie stops working too
        audit.record(ENV, "sign_out", user["email"], device=websessions.device(request.headers.get("user-agent", "")))
    request.session.clear()
    if LOCAL:
        return message_page("Signed out", f"You're signed out of {APP_NAME} on this device.", extra="<a class='btn primary' href='/'>Sign in again</a>")
    try:  # loaded at sign-in; after a restart it may not be yet
        metadata = oauth.oidc.server_metadata or await oauth.oidc.load_server_metadata()
    except Exception:
        metadata = {}
    end_session = metadata.get("end_session_endpoint")
    import html as h
    body = (f"You're signed out of {APP_NAME} on this device. Signing in again asks you to confirm it's you "
            "with your identity provider (usually an authenticator code or passkey).")
    extra = "<a class='btn primary' href='/'>Sign in again</a>"
    if end_session:
        extra += (f"<section><h2>Your identity provider sign-in</h2><p class='muted'>The login page you used for "
                  f"{h.escape(APP_NAME)} may also serve your other apps. You're still signed in there, which keeps those "
                  "apps working without logging in again. On a shared or borrowed computer, sign out there too.</p>"
                  f"<p><a class='btn secondary' href='{h.escape(end_session, quote=True)}'>Sign out of the identity provider</a></p>"
                  "</section>")
    return message_page("Signed out", body, extra=extra)


# --- pages -------------------------------------------------------------------

@login_required
async def dashboard(request: Request):
    conn = db.connect(ENV)
    try:  # a brand-new install starts in the setup wizard
        fresh = not settings.is_set_up(conn) and not conn.execute("SELECT 1 FROM accounts LIMIT 1").fetchone()
    finally:
        conn.close()
    if fresh:
        return RedirectResponse("/setup", status_code=302)
    path = db.household_dir(ENV) / f"dashboard-{ENV}.html"
    if not path.exists():
        return message_page("No data yet", "Add your accounts on the <a href='/banks#add-accounts'>Banks page</a>: import a file from "
                            "your bank, connect a bank, or try the demo data.")
    return page(branded(inject_session(path.read_text(), request), escape=True), frames=True)


@login_required
async def banks(request: Request):
    html = (ROOT / "banks.html").read_text()
    return page(branded(inject_session(html.replace("{{ENV}}", ENV), request), escape=True), plaid=True, framed=True)


@login_required
async def help_page(request: Request):
    return page(branded((ROOT / "help.html").read_text(), escape=True), framed=True)


# --- API ---------------------------------------------------------------------

@login_required
async def api_help(request: Request):
    """The Help page for the apps: help.html's sections as Markdown (help.html stays the one source)."""
    import helpdoc
    return JSONResponse({"sections": helpdoc.sections(branded((ROOT / "help.html").read_text(), escape=True))})


@login_required
async def setup_page(request: Request):
    return page(branded(inject_session((ROOT / "setup.html").read_text(), request), escape=True))


def _plaid_ready() -> bool:
    """Plaid is set up on this server and offered to the household being looked at."""
    try:
        secretstore.api_keys(ENV)
    except (Exception, SystemExit):
        return False
    return households.may_use(ENV, "plaid")


def PLAID_NOT_OFFERED() -> JSONResponse:
    return JSONResponse({"error": "Plaid isn't offered to this household on this server. "
                                  "Files, SimpleFIN and Enable Banking still work."}, status_code=403)


@login_required
async def api_setup_get(request: Request):
    import ai
    import forecast
    conn = db.connect(ENV)
    try:
        currency, locale = settings.display(conn)
        return JSONResponse({
            "people": settings.people(conn), "currency": currency, "locale": locale,
            "timezone": settings.timezone(conn), "done": settings.is_set_up(conn),
            "low_balance": settings.low_balance(conn, forecast.THRESHOLD), "low_balance_default": forecast.THRESHOLD,
            "has_accounts": bool(conn.execute("SELECT 1 FROM accounts LIMIT 1").fetchone()),
            "plaid_ready": _plaid_ready(), "plaid_set_up": secretstore.api_keys_source(ENV) is not None,
            "plaid_editable": secretstore.BACKEND == "env", "plaid_env": ENV,
            "admin": bool(current_user(request).get("admin")) and not current_user(request).get("bearer"),
            "chat": ai.ask_ready(conn), "user": current_user(request)["name"], "ai_configured": ai.configured(),
            "ai": ai.status(conn), "can_switch_ai": current_user(request).get("role") == "owner"})
    finally:
        conn.close()


@post_guard
async def api_setup_save(request: Request):
    """Save the wizard's answers. Only the fields sent are changed; done=true ends the wizard."""
    body = await request.json()
    conn = db.connect(ENV)
    try:
        try:
            values = {}
            if "people" in body:
                values["people"] = settings.clean_people(body["people"])
            if "currency" in body:
                values["currency"] = settings.clean_currency(body["currency"])
            if "locale" in body:
                values["locale"] = settings.clean_locale(body["locale"])
            if "timezone" in body:
                values["timezone"] = settings.clean_timezone(body["timezone"])
            if "low_balance" in body:
                values["low_balance_threshold"] = settings.clean_low_balance(body["low_balance"])
            if "ai_enabled" in body:
                if current_user(request).get("role") != "owner":
                    return JSONResponse({"error": "Only an owner can switch AI on or off."}, status_code=403)
                values["ai_enabled"] = body["ai_enabled"] is True
        except settings.SettingsError as e:
            return JSONResponse({"error": str(e)}, status_code=400)
        if body.get("done") is True:
            values["setup_done"] = True
        if values:
            settings.put(conn, **values)
        if "timezone" in values and _single_household():
            settings.apply_timezone(conn)
            reschedule(settings.timezone(conn))
    finally:
        conn.close()
    print(f"[setup] saved {sorted(values)} by {current_user(request)['email']}", flush=True)
    if values.keys() & {"people", "currency", "locale", "low_balance_threshold", "ai_enabled"}:
        fin.build_dashboard(ENV)
    return JSONResponse({"saved": sorted(values)})


@login_required
async def api_items(request: Request):
    conn = db.connect(ENV)
    rows = conn.execute(
        """SELECT i.item_id, i.institution_name, i.linked_at, i.last_synced_at, i.last_error, i.consent_expires_at,
                  COUNT(a.account_id) AS accounts
           FROM items i LEFT JOIN accounts a USING (item_id)
           GROUP BY i.item_id ORDER BY i.institution_name""").fetchall()
    conn.close()
    conn = db.connect(ENV)
    maint = monitor.maintenance(conn)
    conn.close()
    items = [dict(r) for r in rows]
    conn = db.connect(ENV)
    people = classify.household(conn)
    from sources import simplefin
    links = simplefin.list_links(conn)
    conn.close()
    for ln in links:
        ln["last_synced_local"] = fin.local_time(ln["last_synced_at"]) if ln["last_synced_at"] else None
    conn = db.connect(ENV)
    files = defaultdict(list)   # accounts from imported files, whose balance the household types
    for r in conn.execute("""SELECT item_id, account_id, name, type, balance_current FROM accounts
                             WHERE item_id LIKE 'manual-%' AND item_id NOT LIKE 'manual-simplefin-%'
                               AND item_id NOT LIKE 'manual-enablebanking-%'
                               AND item_id NOT LIKE 'manual-wallet-%' ORDER BY name"""):
        files[r["item_id"]].append({"account_id": r["account_id"], "name": r["name"], "type": r["type"], "balance": r["balance_current"]})
    conn.close()
    for it in items:
        it["last_synced_local"] = fin.local_time(it["last_synced_at"]) if it["last_synced_at"] else None
        if it["item_id"] in files:
            it["file_accounts"] = files[it["item_id"]]
    return JSONResponse({"items": items, "status": jobs.state(), "maintenance": maint, "people": people,
                         "plaid_ready": _plaid_ready(), "simplefin": links})


@post_guard
async def api_account_balance(request: Request):
    """Type the balance of an account that came from a file (files rarely carry one). For a card or loan it is
    the amount owed. Accounts from a bank connection or feed refresh their own balance and are refused."""
    body = await request.json()
    account_id = body.get("account_id")
    raw = str(body.get("balance") if body.get("balance") is not None else "").replace("$", "").replace(",", "").strip()
    try:
        balance = round(float(raw), 2) if raw else None
    except ValueError:
        return JSONResponse({"error": "The balance must be a number."}, status_code=400)
    if balance is not None and abs(balance) > 1e11:
        return JSONResponse({"error": "That balance is too large."}, status_code=400)
    conn = db.connect(ENV)
    try:
        row = conn.execute("SELECT item_id FROM accounts WHERE account_id = ?", (account_id if isinstance(account_id, str) else "",)).fetchone()
        if not row or not row[0].startswith("manual-") or row[0].startswith(("manual-simplefin-", "manual-enablebanking-")):
            return JSONResponse({"error": "Only an account added from a file can have its balance typed."}, status_code=400)
        with conn:
            conn.execute("UPDATE accounts SET balance_current = ?, balance_available = NULL, updated_at = datetime('now') WHERE account_id = ?",
                         (balance, account_id))
    finally:
        conn.close()
    fin.build_dashboard(ENV)
    return JSONResponse({"saved": True})


@login_required
async def api_sessions(request: Request):
    """This person's signed-in devices."""
    user = current_user(request)
    return JSONResponse({"sessions": websessions.list_for(ENV, user["sub"], user["session"]),
                         "idle_hours": websessions.IDLE_SECONDS / 3600, "max_days": websessions.MAX_SECONDS / 86400})


@post_guard
async def api_sessions_end(request: Request):
    """Sign out one of this person's other devices ({"id": ...}) or all of them ({"id": "others"})."""
    body = await request.json()
    which = body.get("id")
    if not isinstance(which, str) or not which:
        return JSONResponse({"error": "bad id"}, status_code=400)
    user = current_user(request)
    n = websessions.end_for(ENV, user["sub"], user["session"], which)
    print(f"[auth] {user['email']} signed out {n} other session(s)", flush=True)
    if n:
        audit.record(ENV, "devices_signed_out", user["email"], detail=f"{n} other device(s) signed out from the Banks page")
    return JSONResponse({"ended": n})


@login_required
async def api_security_events(request: Request):
    """Recent security events for the household (Banks page)."""
    return JSONResponse({"events": audit.recent(ENV, household_id=current_user(request)["household"])})


@login_required
async def api_status(request: Request):
    return JSONResponse(jobs.state())


@post_guard
async def api_link_token(request: Request):
    if not households.may_use(ENV, "plaid"):
        return PLAID_NOT_OFFERED()
    body = await request.json()
    update_token = None
    if body.get("item_id"):
        update_token = secretstore.get_token(ENV, body["item_id"])
        if not update_token:
            return JSONResponse({"error": "unknown item"}, status_code=404)
    try:
        client = plaid_source.make_client(ENV)
    except SystemExit:  # secretstore.api_keys exits when the keys are missing: answer plainly instead
        return JSONResponse({"error": "Automatic bank connections aren't set up on this server."}, status_code=409)
    try:
        token = plaid_source.create_link_token(client, current_user(request)["sub"],
                                      update_token, PLAID_REDIRECT_URI)
    except plaid_source.ApiException as e:
        err = plaid_source.plaid_error(e)
        print(f"[plaid] link_token_create failed: {err.get('error_code')} request_id={err.get('request_id')}", flush=True)
        return JSONResponse({"error": err.get("display_message") or err.get("error_message")}, status_code=502)
    return JSONResponse({"link_token": token})


def _bank_repaired(request: Request, item_id: str) -> JSONResponse:
    """Update mode finished: the existing access token keeps working, so there is nothing to exchange."""
    conn = db.connect(ENV)
    with conn:
        conn.execute("UPDATE items SET last_error = NULL WHERE item_id = ?", (item_id,))
    row = conn.execute("SELECT institution_name FROM items WHERE item_id = ?", (item_id,)).fetchone()
    conn.close()
    bank = row["institution_name"] if row else "a bank"
    audit.record(ENV, "bank_repaired", current_user(request)["email"], detail=bank,
                 alert=("Bank connection repaired", f"{current_user(request)['name']} repaired {bank} in {APP_NAME}.",
                        "default", "bank"))
    jobs.start(jobs.run_sync, item_ids=[item_id], notify_on_failure=False)
    return JSONResponse({"repaired": True})


def _bank_linked(request: Request, public_token: str, institution_id: str | None) -> JSONResponse:
    """Exchange a new link's public token, after checking the bank isn't linked already (a second login at the same
    bank would be a second, separately billed connection)."""
    conn = db.connect(ENV)
    try:
        dup = fin.linked_institution(conn, institution_id)
        if dup:
            return JSONResponse({"error": f"{dup['institution_name']} is already linked. Use Repair on "
                                          f"that bank instead of linking it again."}, status_code=409)
        client = plaid_source.make_client(ENV)
        name, n, item_id = plaid_source.register_item(client, conn, ENV, public_token)
    except plaid_source.ApiException as e:
        err = plaid_source.plaid_error(e)
        print(f"[plaid] exchange failed: {err.get('error_code')} request_id={err.get('request_id')}", flush=True)
        return JSONResponse({"error": err.get("display_message") or err.get("error_message")}, status_code=502)
    finally:
        conn.close()
    audit.record(ENV, "bank_linked", current_user(request)["email"], detail=f"{name}, {n} account(s)",
                 alert=(f"Bank linked to {APP_NAME}", f"{current_user(request)['name']} linked {name} ({n} account(s)). "
                        "If this wasn't you, remove it and sign that device out.", "high", "bank"))
    jobs.start(jobs.run_sync, item_ids=[item_id], notify_on_failure=False)
    return JSONResponse({"institution": name, "accounts": n})


@post_guard
async def api_exchange(request: Request):
    if not households.may_use(ENV, "plaid"):
        return PLAID_NOT_OFFERED()
    body = await request.json()
    print(f"[plaid] link success by {current_user(request)['email']}, link_session_id={body.get('link_session_id')}", flush=True)
    if body.get("item_id"):
        return _bank_repaired(request, body["item_id"])
    return _bank_linked(request, body["public_token"], (body.get("institution") or {}).get("institution_id"))


@post_guard
async def api_link_hosted(request: Request):
    """Start a bank link (or a repair, with item_id) from an app: Plaid's Hosted Link, opened in the system's
    secure sign-in sheet. The app gets the page's address and a random id; the link_token stays here."""
    if not households.may_use(ENV, "plaid"):
        return PLAID_NOT_OFFERED()
    body = await request.json()
    item_id = body.get("item_id") or None
    update_token = None
    if item_id:
        update_token = secretstore.get_token(ENV, item_id)
        if not update_token:
            return JSONResponse({"error": "unknown item"}, status_code=404)
    try:
        client = plaid_source.make_client(ENV)
    except SystemExit:
        return JSONResponse({"error": "Automatic bank connections aren't set up on this server."}, status_code=409)
    user = current_user(request)
    try:
        link_token, url = plaid_source.create_hosted_link(client, user["sub"], update_token)
    except plaid_source.ApiException as e:
        err = plaid_source.plaid_error(e)
        print(f"[plaid] hosted link_token_create failed: {err.get('error_code')} request_id={err.get('request_id')}", flush=True)
        return JSONResponse({"error": err.get("display_message") or err.get("error_message")}, status_code=502)
    sid = secrets.token_urlsafe(24)
    conn = db.connect(ENV)
    with conn:
        conn.execute("DELETE FROM plaid_hosted WHERE created_at < datetime('now', '-1 day')")
        conn.execute("INSERT INTO plaid_hosted (id, user_sub, link_token, item_id) VALUES (?, ?, ?, ?)",
                     (sid, user["sub"], link_token, item_id))
    conn.close()
    return JSONResponse({"session": sid, "url": url, "complete": plaid_source.APP_COMPLETION_URI})


@post_guard
async def api_link_hosted_finish(request: Request):
    """The app's sheet closed: ask Plaid once how the session ended (no polling: the app asks again only if the
    person presses the button again). Only the person who started a session can finish it."""
    body = await request.json()
    user = current_user(request)
    conn = db.connect(ENV)
    row = conn.execute("SELECT * FROM plaid_hosted WHERE id = ? AND user_sub = ? AND created_at >= datetime('now', '-1 hour')",
                       (str(body.get("session") or ""), user["sub"])).fetchone()
    conn.close()
    if not row:
        return JSONResponse({"error": "That bank sign-in has ended. Start again."}, status_code=404)
    if row["done"]:
        return JSONResponse({"error": "That bank sign-in was already finished."}, status_code=409)
    try:
        out = plaid_source.hosted_outcome(plaid_source.make_client(ENV), row["link_token"])
    except plaid_source.ApiException as e:
        err = plaid_source.plaid_error(e)
        print(f"[plaid] link_token_get failed: {err.get('error_code')} request_id={err.get('request_id')}", flush=True)
        return JSONResponse({"error": err.get("display_message") or err.get("error_message")}, status_code=502)
    print(f"[plaid] hosted link {out['state']} by {user['email']}, link_session_id={out['session']}", flush=True)
    if out["state"] != "done":
        return JSONResponse({"state": out["state"]})
    conn = db.connect(ENV)
    with conn:
        conn.execute("UPDATE plaid_hosted SET done = 1 WHERE id = ?", (row["id"],))
    conn.close()
    if row["item_id"]:
        return _bank_repaired(request, row["item_id"])
    if not out["added"]:
        return JSONResponse({"state": "exited"})
    public_token, institution_id = out["added"][0]
    return _bank_linked(request, public_token, institution_id)


@post_guard
async def api_sync(request: Request):
    if jobs.busy():
        return JSONResponse({"started": False, "running": jobs.state()["running"] or "another household's sync"})
    jobs.start(jobs.run_sync, psu=_psu(request))
    return JSONResponse({"started": True})


@post_guard
async def api_review_run(request: Request):
    """Write the review now instead of waiting for the monthly one. The page follows it on /api/status."""
    import ai
    conn = db.connect(ENV)
    try:
        ready = ai.status(conn)["review"]
    finally:
        conn.close()
    if not ready["ready"]:
        return JSONResponse({"error": ready["why"]}, status_code=409)
    if jobs.busy():
        return JSONResponse({"started": False, "running": jobs.state()["running"] or "another household's job"})
    jobs.state()["review_result"] = None
    jobs.start(jobs.run_review, by_hand=True)
    return JSONResponse({"started": True})


@login_required
async def api_chat_conversations(request: Request):
    return JSONResponse({"conversations": chat.list_conversations(current_user(request)["sub"]),
                         "spend": chat.spend_status()})


@login_required
async def api_ai_spend(request: Request):
    conn = chat.connect()
    try:
        return JSONResponse(chat_router.spend_report(conn))
    finally:
        conn.close()


@login_required
async def api_chat_transcript(request: Request):
    msgs = chat.transcript(current_user(request)["sub"], request.path_params["cid"])
    if msgs is None:
        return JSONResponse({"error": "not found"}, status_code=404)
    return JSONResponse({"messages": msgs,
                         "proposals": chat.proposals_for(current_user(request)["sub"], request.path_params["cid"])})


@post_guard
async def api_advice_feedback(request: Request):
    """Log or dismiss an advice-log line the Ask tab proposed (the model can only propose)."""
    body = await request.json()
    try:
        pid = int(body.get("id"))
    except (TypeError, ValueError):
        return JSONResponse({"error": "bad id"}, status_code=400)
    out = chat.resolve_proposal(current_user(request), pid, body.get("accept") is True)
    if "error" in out:
        return JSONResponse(out, status_code=404 if out["error"] == "not found" else 409)
    print(f"[chat] advice log proposal {pid} {out['status']} by {current_user(request)['email']}", flush=True)
    return JSONResponse(out)


@post_guard
async def api_chat(request: Request):
    if not chat_on():
        return JSONResponse({"error": "The Ask tab is off: AI is switched off or not set up (Settings, AI)."}, status_code=503)
    body = await request.json()
    question = (body.get("message") or "").strip()
    if not question or len(question) > 4000:
        return JSONResponse({"error": "Ask a question (up to 4,000 characters)."}, status_code=400)

    async def events():
        async for ev in chat.answer(current_user(request), body.get("conversation_id"), question,
                                    deep=body.get("deep") is True):
            yield f"data: {json.dumps(ev)}\n\n"

    return StreamingResponse(events(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})


@login_required
async def api_merchant_rules(request: Request):
    conn = db.connect(ENV)
    rules = classify.list_rules(conn)
    conn.close()
    conn = db.connect(ENV)
    categories, custom = tidy.active_categories(conn), classify.list_custom_categories(conn)
    conn.close()
    return JSONResponse({"rules": rules, "categories": categories, "custom_categories": custom})


def _dup_view(t) -> dict:
    return {"id": t["transaction_id"], "date": t["date"], "name": t.get("custom_name") or t["name"], "amount": t["amount"]}


@login_required
async def api_report(request: Request):
    from starlette.concurrency import run_in_threadpool

    def run():
        conn = db.connect(ENV)
        try:
            return report.build(conn, dict(request.query_params))
        finally:
            conn.close()
    try:
        return JSONResponse(await run_in_threadpool(run))
    except report.ReportError as e:
        return JSONResponse({"error": str(e)}, status_code=400)


@login_required
async def api_report_csv(request: Request):
    from starlette.concurrency import run_in_threadpool
    from starlette.responses import Response

    def run():
        conn = db.connect(ENV)
        try:
            return report.to_csv(report.build(conn, dict(request.query_params)))
        finally:
            conn.close()
    try:
        name, text = await run_in_threadpool(run)
    except report.ReportError as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    return Response("\ufeff" + text, media_type="text/csv; charset=utf-8",   # the mark lets a spreadsheet read accents
                    headers={"Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "no-store"})


@login_required
async def api_reports(request: Request):
    conn = db.connect(ENV)
    try:
        return JSONResponse({"reports": report.list_saved(conn), "periods": report.PERIODS})
    finally:
        conn.close()


@post_guard
async def api_reports_save(request: Request):
    body = await request.json()
    if not isinstance(body, dict) or not isinstance(body.get("params"), dict):
        return JSONResponse({"error": "Nothing to save."}, status_code=400)
    conn = db.connect(ENV)
    try:
        rid = report.save_saved(conn, str(body.get("name") or ""), body["params"], current_user(request)["email"])
    except report.ReportError as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    finally:
        conn.close()
    return JSONResponse({"saved": True, "id": rid})


@post_guard
async def api_reports_delete(request: Request):
    body = await request.json()
    conn = db.connect(ENV)
    try:
        ok = report.delete_saved(conn, body.get("id") if isinstance(body, dict) else None)
    finally:
        conn.close()
    return JSONResponse({"deleted": True}) if ok else JSONResponse({"error": "not found"}, status_code=404)


@login_required
async def api_duplicates(request: Request):
    conn = db.connect(ENV)
    try:
        names = {r["account_id"]: r["name"] for r in conn.execute("SELECT account_id, name FROM accounts")}
        pairs = classify.find_duplicates(classify.classify(conn))
    finally:
        conn.close()
    out = [{side: {**_dup_view(p[side]), "account": f"{p[side]['institution']} · {names.get(p[side]['account_id'], '')}"} for side in ("keep", "drop")}
           for p in pairs[:200]]
    return JSONResponse({"pairs": out, "count": len(pairs)})


@post_guard
async def api_duplicates_merge(request: Request):
    body = await request.json()
    asked = body.get("pairs") if isinstance(body, dict) else None
    if not isinstance(asked, list) or not asked or len(asked) > 500:
        return JSONResponse({"error": "Pick at least one pair to merge."}, status_code=400)
    conn = db.connect(ENV)
    try:
        # Only pairs the finder proposes right now can be merged: this never hides an arbitrary transaction.
        found = {(p["keep"]["transaction_id"], p["drop"]["transaction_id"]) for p in classify.find_duplicates(classify.classify(conn))}
        pairs = [(str(a.get("keep")), str(a.get("drop"))) for a in asked if isinstance(a, dict)]
        if not pairs or any(p not in found for p in pairs):
            return JSONResponse({"error": "Those transactions changed. Reload and try again."}, status_code=400)
        n = classify.merge_duplicates(conn, pairs, current_user(request)["email"])
    finally:
        conn.close()
    fin.build_dashboard(ENV)
    return JSONResponse({"merged": n})


@login_required
async def api_edit_history(request: Request):
    conn = db.connect(ENV)
    try:
        return JSONResponse(classify.edit_history(conn))
    finally:
        conn.close()


async def _undo_redo(request: Request, action):
    conn = db.connect(ENV)
    try:
        done = action(conn)
        if done is None:
            return JSONResponse({"error": "There is nothing to " + ("undo" if action is classify.undo else "redo") + "."}, status_code=400)
    finally:
        conn.close()
    fin.build_dashboard(ENV)
    return JSONResponse({"done": done})


@post_guard
async def api_edit_undo(request: Request):
    return await _undo_redo(request, classify.undo)


@post_guard
async def api_edit_redo(request: Request):
    return await _undo_redo(request, classify.redo)


@post_guard
async def api_merchant_rule_save(request: Request):
    body = await request.json()
    match_type = body.get("match_type")
    match = (body.get("match") or "").strip()
    custom = " ".join((body.get("custom_name") or "").split())
    category = (body.get("category") or "").strip()
    if match_type not in ("merchant", "transaction"):
        return JSONResponse({"error": "match_type must be merchant or transaction"}, status_code=400)
    if not match or len(match) > 200:
        return JSONResponse({"error": "missing or too-long match"}, status_code=400)
    if len(custom) > 80:
        return JSONResponse({"error": "Names can be up to 80 characters."}, status_code=400)
    conn = db.connect(ENV)
    known = {c.lower(): c for c in classify.all_categories(conn)}
    conn.close()
    if category and category.lower() not in known:
        return JSONResponse({"error": "unknown category"}, status_code=400)
    category = known.get(category.lower(), category) if category else category
    if not custom and not category:
        return JSONResponse({"error": "Enter a name, pick a category, or both."}, status_code=400)
    conn = db.connect(ENV)
    try:
        classify.save_rule(conn, match_type, match, custom, category, current_user(request)["email"])
    finally:
        conn.close()
    fin.build_dashboard(ENV)
    return JSONResponse({"saved": True})


@post_guard
async def api_merchant_rule_delete(request: Request):
    body = await request.json()
    try:
        rule_id = int(body.get("id"))
    except (TypeError, ValueError):
        return JSONResponse({"error": "bad id"}, status_code=400)
    conn = db.connect(ENV)
    try:
        deleted = classify.delete_rule(conn, rule_id, current_user(request)["email"])
    finally:
        conn.close()
    if not deleted:
        return JSONResponse({"error": "not found"}, status_code=404)
    fin.build_dashboard(ENV)
    return JSONResponse({"deleted": True})


MAX_BULK = 5000


def _ids(value, kind=str) -> list | None:
    if not isinstance(value, list) or len(value) > MAX_BULK:
        return None
    try:
        out = [kind(v) for v in value]
    except (TypeError, ValueError):
        return None
    return out if all(len(str(v)) <= 100 for v in out) else None


@post_guard
async def api_merchant_rules_bulk(request: Request):
    body = await request.json()
    txn_ids = _ids(body.get("transaction_ids"))
    if not txn_ids:
        return JSONResponse({"error": "Select at least one transaction (up to 5,000)."}, status_code=400)
    custom = " ".join((body.get("custom_name") or "").split())
    category = (body.get("category") or "").strip()
    if len(custom) > 80:
        return JSONResponse({"error": "Names can be up to 80 characters."}, status_code=400)
    if not custom and not category:
        return JSONResponse({"error": "Pick a category, enter a name, or both."}, status_code=400)
    conn = db.connect(ENV)
    try:
        known = {c.lower(): c for c in classify.all_categories(conn)}
        if category and category.lower() not in known:
            return JSONResponse({"error": "unknown category"}, status_code=400)
        category = known.get(category.lower()) if category else None
        found = {r[0] for r in conn.execute(
            f"SELECT transaction_id FROM transactions WHERE transaction_id IN ({','.join('?' * len(txn_ids))})", txn_ids)}
        if found != set(txn_ids):
            return JSONResponse({"error": "Some selected transactions no longer exist; reload and try again."},
                                status_code=400)
        n = classify.save_transaction_rules(conn, txn_ids, custom, category, current_user(request)["email"])
    finally:
        conn.close()
    fin.build_dashboard(ENV)
    return JSONResponse({"updated": n})


@post_guard
async def api_merchant_rules_bulk_delete(request: Request):
    body = await request.json()
    rule_ids = _ids(body.get("rule_ids") or [], int)
    txn_ids = _ids(body.get("transaction_ids") or [])
    if rule_ids is None or txn_ids is None or not (rule_ids or txn_ids):
        return JSONResponse({"error": "nothing to remove"}, status_code=400)
    conn = db.connect(ENV)
    try:
        n = classify.delete_rules(conn, rule_ids, txn_ids, current_user(request)["email"])
    finally:
        conn.close()
    fin.build_dashboard(ENV)
    return JSONResponse({"removed": n})


MAX_IMPORT_BYTES = 2_000_000


@post_guard
async def api_import_apple_card(request: Request):
    body = await request.json()
    content = body.get("content")
    if not isinstance(content, str) or not content.strip():
        return JSONResponse({"error": "Choose an Apple Card CSV file."}, status_code=400)
    if len(content.encode()) > MAX_IMPORT_BYTES:
        return JSONResponse({"error": "That file is too large for a monthly statement."}, status_code=400)
    owner = (body.get("owner") or "").strip()
    conn = db.connect(ENV)
    try:
        summary = importer.import_apple_card(conn, content, owner)
    except importer.ImportError_ as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    finally:
        conn.close()
    print(f"[import] {summary['card']} statement by {current_user(request)['email']}: {summary['rows']} rows "
          f"({summary['added']} new) {summary['first_date']}..{summary['last_date']}", flush=True)
    fin.build_dashboard(ENV)
    return JSONResponse(summary)


MAX_FILE_BYTES = 5_000_000
ACCOUNT_TYPES = {"depository": ["checking", "savings"], "credit": ["credit card"], "loan": ["loan"],
                 "investment": ["brokerage"]}


async def _file_body(request: Request):
    """The posted JSON and its file text, or an error response."""
    body = await request.json()
    content = body.get("content")
    if not isinstance(content, str) or not content.strip():
        return body, None, JSONResponse({"error": "Choose a file."}, status_code=400)
    if len(content.encode()) > MAX_FILE_BYTES:
        return body, None, JSONResponse({"error": "That file is too large (5 MB limit). Split it by year."}, status_code=400)
    return body, content, None


@post_guard
async def api_import_preview(request: Request):
    """Look at a CSV or OFX file without saving anything: what it holds, and for a CSV the
    proposed column mapping."""
    from sources import csv_import, migrate, ofx
    from sources.base import SourceError
    body, content, err = await _file_body(request)
    if err:
        return err
    conn = db.connect(ENV)
    try:
        if not ofx.looks_like_ofx(content) and migrate.detect(csv_import.read(content)[0]):
            label, stmts = migrate.parse(content)
            return JSONResponse({"kind": "migrate", "from_app": label, "accounts": [
                {"institution": st.institution, "name": st.account.name, "rows": len(st.txns),
                 "first_date": min(t["date"] for t in st.txns), "last_date": max(t["date"] for t in st.txns)} for st in stmts]})
        if ofx.looks_like_ofx(content):
            stmts = ofx.parse(content)
            return JSONResponse({"kind": "ofx", "accounts": [
                {"institution": st.institution, "name": st.account.name, "rows": len(st.txns),
                 "first_date": min((t["date"] for t in st.txns), default=None),
                 "last_date": max((t["date"] for t in st.txns), default=None)} for st in stmts]})
        return JSONResponse({"kind": "csv", **csv_import.preview(content, conn)})
    except SourceError as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    finally:
        conn.close()


@post_guard
async def api_import_commit(request: Request):
    """Save a CSV (with the confirmed mapping and account details) or an OFX file."""
    from sources import base, csv_import, migrate, ofx
    body, content, err = await _file_body(request)
    if err:
        return err
    conn = db.connect(ENV)
    who = current_user(request)["email"]
    try:
        if ofx.looks_like_ofx(content):
            results = [base.store(conn, st, "ofx") for st in ofx.parse(content)]
        elif migrate.detect(csv_import.read(content)[0]):
            label, stmts = migrate.parse(content, settings.display(conn)[0])
            results = [base.store(conn, st, label.lower()) for st in stmts]
        else:
            institution = " ".join(str(body.get("institution") or "").split())[:60]
            account = " ".join(str(body.get("account") or "").split())[:60]
            if not institution or not account:
                return JSONResponse({"error": "Give the bank and the account a name."}, status_code=400)
            kind = body.get("type") if body.get("type") in ACCOUNT_TYPES else "depository"
            sub = body.get("subtype") if body.get("subtype") in ACCOUNT_TYPES[kind] else ACCOUNT_TYPES[kind][0]
            raw = body.get("mapping")
            if not isinstance(raw, dict):
                return JSONResponse({"error": "Choose which column is which."}, status_code=400)
            mapping = csv_import.Mapping.from_dict({k: v for k, v in raw.items() if isinstance(v, str) or v is None})
            stmt = csv_import.parse(content, mapping, institution, account, kind, sub, settings.display(conn)[0])
            try:
                stmt.account.balance = float(body["balance"]) if str(body.get("balance") or "").strip() else None
            except (TypeError, ValueError):
                return JSONResponse({"error": "The balance must be a number."}, status_code=400)
            results = [base.store(conn, stmt, "csv")]
            profile = " ".join(str(body.get("save_profile") or "").split())
            if profile:
                headers, _ = csv_import.read(content)
                csv_import.save_profile(conn, profile, headers, mapping)
    except base.SourceError as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    finally:
        conn.close()
    for r in results:
        print(f"[import] {r['account']} by {who}: {r['rows']} rows ({r['added']} new) "
              f"{r['first_date']}..{r['last_date']}", flush=True)
    fin.build_dashboard(ENV)
    return JSONResponse({"results": results})


@post_guard
async def api_wallet_sync(request: Request):
    """Accounts and transactions the iPhone app read from Apple Wallet (FinanceKit). See sources/wallet.py."""
    from sources import wallet
    try:
        body = await request.json()
    except ValueError:
        return JSONResponse({"error": "Nothing to save."}, status_code=400)
    conn = db.connect(ENV)
    try:
        result = wallet.sync(conn, body, owner=str(body.get("owner") or "") if isinstance(body, dict) else None)
    except wallet.WalletError as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    finally:
        conn.close()
    fin.build_dashboard(ENV)
    return JSONResponse(result)


@post_guard
async def api_wallet_remove(request: Request):
    """Forget the Wallet accounts one phone sent (it names them), for someone who switches the feature off there.
    Another phone's Wallet accounts, imported statements and other banks are untouched."""
    from sources import wallet
    try:
        body = await request.json()
    except ValueError:
        return JSONResponse({"error": "Say which accounts to remove."}, status_code=400)
    conn = db.connect(ENV)
    try:
        removed = wallet.remove(conn, body)
    except wallet.WalletError as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    finally:
        conn.close()
    fin.build_dashboard(ENV)
    return JSONResponse({"removed": removed})


@post_guard
async def api_simplefin_connect(request: Request):
    """Claim a SimpleFIN Setup Token, then pull the first batch of transactions."""
    from sources import simplefin
    from sources.base import SourceError
    body = await request.json()
    who = current_user(request)["email"]
    conn = db.connect(ENV)
    try:
        link_id = simplefin.connect(ENV, conn, str(body.get("token") or ""), str(body.get("label") or ""))
        label = conn.execute("SELECT label FROM simplefin_links WHERE link_id = ?", (link_id,)).fetchone()[0]
        audit.record(ENV, "bank_linked", who, detail=f"SimpleFIN {label}",
                     alert=(f"Bank linked to {APP_NAME}", f"{current_user(request)['name']} connected SimpleFIN ({label}). "
                            "If this wasn't you, remove it and sign that device out.", "high", "bank"))
        try:
            result = simplefin.sync_link(ENV, conn, link_id, settings.display(conn)[0])
        except SourceError as e:  # connected, but the first pull failed: it retries at the next sync
            return JSONResponse({"linked": True, "label": label, "warning": str(e)})
    except SourceError as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    finally:
        conn.close()
    fin.build_dashboard(ENV)
    return JSONResponse({"linked": True, "label": label, **{k: result[k] for k in ("accounts", "rows", "added")}})


@post_guard
async def api_simplefin_remove(request: Request):
    from sources import simplefin
    body = await request.json()
    conn = db.connect(ENV)
    try:
        label = conn.execute("SELECT label FROM simplefin_links WHERE link_id = ?", (str(body.get("link_id") or ""),)).fetchone()
        if not label or not simplefin.remove(ENV, conn, str(body["link_id"])):
            return JSONResponse({"error": "Unknown connection."}, status_code=404)
    finally:
        conn.close()
    audit.record(ENV, "bank_removed", current_user(request)["email"], detail=f"SimpleFIN {label[0]}",
                 alert=(f"Bank removed from {APP_NAME}", f"SimpleFIN ({label[0]}) was disconnected. Imported history stays.",
                        "high", "bank"))
    return JSONResponse({"removed": True})


EB_REDIRECT = PUBLIC_URL + "/bank/callback"


def _eb_state(conn) -> dict:
    from sources import enablebanking
    for ln in (links := enablebanking.list_links(conn)):
        ln["valid_until"] = ln["valid_until"][:10]
        ln["last_synced_local"] = fin.local_time(ln["last_synced_at"]) if ln["last_synced_at"] else None
    return {**enablebanking.status(ENV, conn), "links": links, "redirect_url": EB_REDIRECT}


@login_required
async def api_eb_get(request: Request):
    conn = db.connect(ENV)
    try:
        return JSONResponse(_eb_state(conn))
    finally:
        conn.close()


async def _eb_run(fn):
    """Run a blocking Enable Banking step in a worker thread with its own database
    connection (SQLite connections can't cross threads). fn(conn) -> result. Returns
    (result, None), or (None, a JSON error response) when the step raises SourceError."""
    from starlette.concurrency import run_in_threadpool
    from sources.base import SourceError

    def work():
        conn = db.connect(ENV)
        try:
            return fn(conn)
        finally:
            conn.close()
    try:
        return await run_in_threadpool(work), None
    except SourceError as e:
        return None, JSONResponse({"error": str(e)}, status_code=400)


@post_guard
async def api_eb_key(request: Request):
    from sources import enablebanking
    cert, err = await _eb_run(lambda conn: enablebanking.create_key(ENV, conn))
    return err or JSONResponse({"certificate": cert, "redirect_url": EB_REDIRECT})


@post_guard
async def api_eb_app(request: Request):
    from sources import enablebanking
    body = await request.json()
    _, err = await _eb_run(lambda conn: enablebanking.save_app_id(ENV, conn, str(body.get("app_id") or "")))
    return err or JSONResponse({"saved": True})


@login_required
async def api_eb_banks(request: Request):
    from sources import enablebanking
    country = request.query_params.get("country", "")
    out, err = await _eb_run(lambda conn: enablebanking.banks(ENV, conn, country))
    return err or JSONResponse({"banks": out})


@post_guard
async def api_eb_start(request: Request):
    from sources import enablebanking
    body = await request.json()
    link_id = str(body["link_id"]) if body.get("link_id") else None
    app = bool(current_user(request).get("bearer"))   # from an app: the bank's return goes back to the app
    # The bank's return carries only this state: note which household it belongs to, for the return to find it.
    state = enablebanking.new_state()
    sconn = db.server(ENV)
    try:
        households.route_add(sconn, "eb", state, db.household_id(ENV))
    finally:
        sconn.close()
    url, err = await _eb_run(lambda conn: enablebanking.start(
        ENV, conn, str(body.get("bank") or ""), str(body.get("country") or ""), EB_REDIRECT, link_id, app, state))
    return err or JSONResponse({"url": url})


def _eb_household(state: str) -> int | None:
    """The household an Enable Banking authorization was started in (None when unknown: older, or made up)."""
    sconn = db.server(ENV)
    try:
        return households.route_find(sconn, "eb", state) if state else None
    finally:
        sconn.close()


def _psu(request: Request) -> dict:
    """The person's own address and browser, for fetches they asked for (lifts the bank's
    limit on unattended fetches)."""
    ip = client_ip(request)
    ua = request.headers.get("user-agent", "")[:200]
    return {"Psu-Ip-Address": ip, "Psu-User-Agent": ua} if ip and ua else {}


async def _eb_finish(request: Request, code: str, state: str):
    """Shared by the redirect landing page and the paste-back box. Returns (summary, error response)."""
    from sources import enablebanking
    from sources.base import SourceError
    psu = _psu(request)
    who = current_user(request)
    hid = _eb_household(state) or db.household_id(ENV)
    if hid != db.household_id(ENV):   # started in another of this person's households (they switched meanwhile)
        sconn = db.server(ENV)
        try:
            role = households.role_of(sconn, who["sub"], hid)
        finally:
            sconn.close()
        if role not in ("owner", "member"):
            return None, JSONResponse({"error": "This approval belongs to a household you can't change."}, status_code=403)
    with db.use_household(hid):
        return await _eb_finish_in(request, code, state, psu, who)


async def _eb_finish_in(request: Request, code: str, state: str, psu: dict, who: dict):
    from sources import enablebanking
    from sources.base import SourceError

    def work(conn):
        link_id = enablebanking.finish(ENV, conn, code, state)
        bank = conn.execute("SELECT bank FROM eb_links WHERE link_id = ?", (link_id,)).fetchone()[0]
        try:
            r = enablebanking.sync_link(ENV, conn, link_id, psu, settings.display(conn)[0])
            return {"bank": bank, "warning": None, "rows": r["rows"], "added": r["added"]}
        except SourceError as e:  # connected, but the first pull failed: it retries at the next sync
            return {"bank": bank, "warning": str(e)}
    summary, err = await _eb_run(work)
    if err:
        return None, err
    audit.record(ENV, "bank_linked", who["email"], detail=f"Enable Banking {summary['bank']}",
                 alert=(f"Bank linked to {APP_NAME}", f"{who['name']} connected {summary['bank']}. "
                        "If this wasn't you, remove it and sign that device out.", "high", "bank"))
    fin.build_dashboard(ENV)
    return summary, None


async def eb_return(request: Request):
    """Where the bank sends the person back to. An authorization started in an app goes straight back to the
    app (its secure sign-in sheet has no web sign-in), which finishes it with its own token through
    /api/enablebanking/finish; the code is single-use and useless without this server's key. Everything else
    is the web's, and needs the web sign-in."""
    from urllib.parse import urlencode
    from sources import enablebanking
    from sources.base import SourceError
    try:
        _, state = enablebanking.parse_return(str(request.url))
    except SourceError:
        state = request.query_params.get("state") or ""
    to_app = False
    hid = _eb_household(state)
    if hid is None:   # not routed (started before households, or made up): only an install with one household knows
        try:
            hid = db.household_id(ENV)
        except db.NoHousehold:
            hid = None
    if state and hid is not None:
        with db.use_household(hid):
            conn = db.connect(ENV)
            try:
                to_app = enablebanking.started_in_app(conn, state)
            finally:
                conn.close()
    if to_app:
        q = {k: v for k, v in request.query_params.items() if k in ("code", "state", "error", "error_description")}
        return RedirectResponse("rexbank://bank-done?" + urlencode(q), status_code=303)
    return await eb_callback(request)


@login_required
async def eb_callback(request: Request):
    """Where the bank sends the person back to, from the web. Always ends on the Banks page."""
    from sources import enablebanking
    from sources.base import SourceError
    try:
        code, state = enablebanking.parse_return(str(request.url))
    except SourceError:
        return RedirectResponse("/banks?eb=denied", status_code=303)
    summary, err = await _eb_finish(request, code, state)
    if err:
        return RedirectResponse("/banks?eb=error", status_code=303)
    return RedirectResponse("/banks?eb=ok" if not summary.get("warning") else "/banks?eb=partial", status_code=303)


@post_guard
async def api_eb_finish(request: Request):
    from sources import enablebanking
    from sources.base import SourceError
    body = await request.json()
    try:
        code, state = enablebanking.parse_return(str(body.get("url") or ""))
    except SourceError as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    summary, err = await _eb_finish(request, code, state)
    if err:
        return err
    return JSONResponse(summary)


@post_guard
async def api_eb_remove(request: Request):
    from sources import enablebanking
    body = await request.json()
    link_id = str(body.get("link_id") or "")

    def work(conn):
        row = conn.execute("SELECT bank FROM eb_links WHERE link_id = ?", (link_id,)).fetchone()
        return (row[0], enablebanking.remove(ENV, conn, link_id)) if row else None
    res, _ = await _eb_run(work)
    if not res:
        return JSONResponse({"error": "Unknown connection."}, status_code=404)
    audit.record(ENV, "bank_removed", current_user(request)["email"], detail=f"Enable Banking {res[0]}",
                 alert=(f"Bank removed from {APP_NAME}", f"{res[0]} was disconnected. Imported history stays.", "high", "bank"))
    return JSONResponse({"removed": True})


def _kakeibo_call(fn):
    """Run fn(conn, classified transactions) and map Kakeibo input errors to a 400."""
    import kakeibo
    conn = db.connect(ENV)
    try:
        return fn(conn, classify.classify(conn)), None
    except kakeibo.KakeiboError as e:
        return None, JSONResponse({"error": str(e)}, status_code=400)
    finally:
        conn.close()


@login_required
async def api_kakeibo(request: Request):
    import kakeibo
    month = request.query_params.get("month") or None
    out, err = _kakeibo_call(lambda c, t: kakeibo.status(c, t, month))
    return err or JSONResponse(out)


@post_guard
async def api_kakeibo_plan(request: Request):
    import kakeibo
    body = await request.json()
    _, err = _kakeibo_call(lambda c, t: kakeibo.save_plan(c, str(body.get("month") or ""), body))
    return err or JSONResponse({"saved": True})


@post_guard
async def api_kakeibo_map(request: Request):
    import kakeibo
    body = await request.json()
    bucket = body.get("bucket")
    _, err = _kakeibo_call(lambda c, t: kakeibo.set_bucket(c, str(body.get("group") or ""), None if bucket in (None, "") else str(bucket)))
    return err or JSONResponse({"saved": True})


@post_guard
async def api_kakeibo_reflect(request: Request):
    import kakeibo
    body = await request.json()
    _, err = _kakeibo_call(lambda c, t: kakeibo.save_reflection(c, t, str(body.get("period") or ""),
                                                                 str(body.get("improve") or ""), str(body.get("note") or "")))
    return err or JSONResponse({"saved": True})


def _yearly_call(fn):
    """Run fn(conn) and map yearly-bill input errors to a 400."""
    import yearly
    conn = db.connect(ENV)
    try:
        return fn(conn), None
    except yearly.YearlyError as e:
        return None, JSONResponse({"error": str(e)}, status_code=400)
    finally:
        conn.close()


@post_guard
async def api_raise_rule(request: Request):
    import raises
    body = await request.json()
    conn = db.connect(ENV)
    try:
        raises.set_rule(conn, body.get("share"))
    except raises.RaiseError as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    finally:
        conn.close()
    return JSONResponse({"saved": True})


@post_guard
async def api_raise_act(request: Request):
    import kakeibo
    import raises
    body = await request.json()
    conn = db.connect(ENV)
    try:
        month = kakeibo._valid_month(str(body.get("month") or ""))
        added = raises.act(conn, classify.classify(conn), str(body.get("id") or ""), month, body.get("add") is True)
    except (raises.RaiseError, kakeibo.KakeiboError) as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    finally:
        conn.close()
    return JSONResponse({"added": added})


@post_guard
async def api_yearly_save(request: Request):
    import yearly
    body = await request.json()
    _, err = _yearly_call(lambda c: yearly.save_bill(c, body, current_user(request)["email"]))
    return err or JSONResponse({"saved": True})


@post_guard
async def api_yearly_delete(request: Request):
    import yearly
    body = await request.json()
    out, err = _yearly_call(lambda c: yearly.delete_bill(c, body.get("id")))
    return err or (JSONResponse({"deleted": True}) if out else JSONResponse({"error": "That bill no longer exists."}, status_code=404))


@post_guard
async def api_yearly_hide(request: Request):
    import yearly
    body = await request.json()
    _, err = _yearly_call(lambda c: yearly.hide_found(c, str(body.get("name") or ""), body.get("hide") is True,
                                                     current_user(request)["email"]))
    return err or JSONResponse({"saved": True})


def _subs_call(fn):
    """Run fn(conn, classified transactions) and map subscription input errors to a 400."""
    import subscriptions
    conn = db.connect(ENV)
    try:
        return fn(conn), None
    except subscriptions.SubscriptionError as e:
        return None, JSONResponse({"error": str(e)}, status_code=400)
    finally:
        conn.close()


def _subs_view(conn):
    import subscriptions
    return subscriptions.listing(conn, classify.classify(conn), display_name=fin.display_name)


@login_required
async def api_subscriptions(request: Request):
    from starlette.concurrency import run_in_threadpool
    out, err = await run_in_threadpool(_subs_call, _subs_view)
    return err or JSONResponse(out)


@post_guard
async def api_subscriptions_save(request: Request):
    import subscriptions
    from starlette.concurrency import run_in_threadpool
    body = await request.json()
    out, err = await run_in_threadpool(_subs_call, lambda c: (subscriptions.save(c, body, current_user(request)["email"]), _subs_view(c))[1])
    return err or JSONResponse(out)


@post_guard
async def api_subscriptions_status(request: Request):
    import subscriptions
    from starlette.concurrency import run_in_threadpool
    body = await request.json()
    out, err = await run_in_threadpool(_subs_call, lambda c: (subscriptions.set_status(c, body.get("id"), str(body.get("status") or ""), who=current_user(request)["email"]), _subs_view(c))[1])
    return err or JSONResponse(out)


@post_guard
async def api_subscriptions_reviewed(request: Request):
    import subscriptions
    from starlette.concurrency import run_in_threadpool
    body = await request.json()
    out, err = await run_in_threadpool(_subs_call, lambda c: (subscriptions.mark_reviewed(c, body.get("id")), _subs_view(c))[1])
    return err or JSONResponse(out)


def owner_only(handler):
    async def wrapper(request: Request):
        user = current_user(request)
        if not user or user.get("role") != "owner":
            return JSONResponse({"error": "Only an owner of this household can do this."}, status_code=403) \
                if request.url.path.startswith("/api/") else message_page("Owners only", "Only an owner of this household can do this.", 403)
        return await handler(request)
    return wrapper


@post_guard
@owner_only
async def api_items_remove(request: Request):
    """Remove a bank from this household: a Plaid bank is disconnected at Plaid first; a file import just goes.
    Its accounts and transactions are deleted. (SimpleFIN and Enable Banking have their own Disconnect.)"""
    from starlette.concurrency import run_in_threadpool
    item_id = str((await request.json()).get("item_id") or "")
    if item_id.startswith(("manual-simplefin-", "manual-enablebanking-")):
        return JSONResponse({"error": "Disconnect it under SimpleFIN or Enable Banking on this page."}, status_code=400)
    user = current_user(request)
    try:
        name = await run_in_threadpool(fin.unlink_item, ENV, item_id, user["email"], client_ip(request))
    except fin.UnlinkError as e:
        return JSONResponse({"error": str(e)}, status_code=409)
    await run_in_threadpool(fin.build_dashboard, ENV)
    return JSONResponse({"removed": name})


def _people_view(conn, user: dict) -> dict:
    """The People page: this household's people, open invitations to it, and what this owner may do."""
    hid = user["household"]
    people = []
    for m in households.members(conn, hid):
        people.append({"id": m["sub"], "name": m["name"] or m["email"] or "?", "email": m["email"] or "", "role": m["role"],
                       "locked": m["locked"], "me": m["sub"] == user["sub"],
                       "can_reset": LOCAL and m["local_id"] is not None and m["sub"] != user["sub"]
                                    and households.can_reset(conn, user["sub"], m["sub"])})
    pending = [{"email": p["email"], "name": p["name"], "role": p["role"]} for p in localauth.invites_pending(conn, hid)]
    house = households.get(conn, hid) or {}
    return {"users": people, "pending": pending, "me": user["email"], "local": LOCAL, "household": house.get("name")}


def _people_call(request: Request, fn):
    user = current_user(request)
    conn = db.server(ENV)
    try:
        extra = fn(conn, user)
        return JSONResponse({**_people_view(conn, user), **(extra or {})})
    except (localauth.AuthError, households.HouseholdError) as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    finally:
        conn.close()


@login_required
async def users_page(request: Request):
    """People moved into Household > Members; an old link or bookmark lands there."""
    return RedirectResponse("/#household/members", status_code=302)


@login_required
@owner_only
async def api_users(request: Request):
    return _people_call(request, lambda c, u: None)


@post_guard
@owner_only
async def api_users_invite(request: Request):
    """Invite someone to this household. Someone without an account gets a one-time link (local sign-in); anyone
    else is let in the next time they sign in (or sees the invitation when they already have an account)."""
    body = await request.json()
    role = str(body.get("role") or "member")

    def go(c, me):
        code = households.invite(ENV, c, str(body.get("email") or ""), body.get("name"), "join", me["household"], role, me["email"])
        audit.record(ENV, "invite_created", me["email"], detail=f"{role} invite", ip=client_ip(request))
        return {"link": f"{PUBLIC_URL}/auth/invite?code={code}" if code else None}
    return _people_call(request, go)


@post_guard
@owner_only
async def api_users_cancel(request: Request):
    body = await request.json()
    return _people_call(request, lambda c, me: localauth.cancel_invite(c, str(body.get("email") or ""), me["household"]) and None)


@post_guard
@owner_only
async def api_users_role(request: Request):
    body = await request.json()
    return _people_call(request, lambda c, me: households.set_role(c, str(body.get("id") or ""), me["household"], str(body.get("role") or "")))


@post_guard
@owner_only
async def api_users_delete(request: Request):
    """Take someone out of this household. A local account that then belongs nowhere is closed (as removing a
    person always did), unless it's an admin's."""
    body = await request.json()

    def go(c, me):
        sub = str(body.get("id") or "")
        if sub == me["sub"]:
            raise households.HouseholdError("To leave the household yourself, use Settings, under Your account.")
        who = (households.user(c, sub) or {}).get("email") or sub
        households.remove_member(c, sub, me["household"])
        if sub.startswith("local:") and not households.memberships(c, sub) and not households.is_admin(c, sub):
            localauth.delete_user(c, int(sub[6:]))
            websessions.end_all(ENV, who)
            apitokens.revoke_all(c, user_sub=sub)
        audit.record(ENV, "account_removed", me["email"], detail=who, ip=client_ip(request))
    return _people_call(request, go)


@post_guard
@owner_only
async def api_users_reset(request: Request):
    """A one-time link that gives someone a new password and authenticator (local sign-in only). Allowed for an
    admin, or for an owner of every household the person is in (households.can_reset)."""
    if not LOCAL:
        return JSONResponse({"error": "People sign in through the identity provider; reset them there."}, status_code=400)
    body = await request.json()

    def go(c, me):
        sub = str(body.get("id") or "")
        target = households.user(c, sub)
        if not target or not sub.startswith("local:") or not households.role_of(c, sub, me["household"]):
            raise households.HouseholdError("That person is no longer in this household.")
        if not households.can_reset(c, me["sub"], sub):
            raise households.HouseholdError("They're also in a household you don't own, so only an admin can reset their sign-in.")
        code = localauth.create_invite(c, target["email"], target["name"], "member", me["email"], kind="reset")
        audit.record(ENV, "reset_link_made", me["email"], detail=target["email"], ip=client_ip(request))
        return {"link": f"{PUBLIC_URL}/auth/invite?code={code}"}
    return _people_call(request, go)


# --- server admin: households, people, sign-up and paid services (no money data) ---------------------------------

def admin_only(handler):
    """An admin, signed in on the web (apps don't manage the server). The handler runs outside any household."""
    async def wrapper(request: Request):
        user = current_user(request)
        if not user:
            if request.url.path.startswith("/api/"):
                return JSONResponse({"error": "not signed in"}, status_code=401)
            request.session["next"] = request.url.path
            return RedirectResponse("/auth/login", status_code=303)
        if user.get("bearer") or not user.get("admin"):
            return JSONResponse({"error": "Only the server's admins can do this."}, status_code=403) \
                if request.url.path.startswith("/api/") else message_page("Admins only", "Only the people who run this server can open this page.", 403)
        if request.method == "POST":
            refused = _same_origin_post(request, user)
            if refused is not None:
                return refused
        return await handler(request)
    return wrapper


def _folder_size(hid: int) -> int:
    try:
        return sum(p.stat().st_size for p in db.household_dir(ENV, hid).rglob("*") if p.is_file())
    except OSError:
        return 0


def _admin_view(sconn, me: dict) -> dict:
    """Names, people, sizes and costs; never a household's money data (its database is only measured)."""
    spend = households.ai_spend_by_household(sconn)
    pending = {}
    for i in localauth.invites_pending(sconn):
        if i.get("household_id"):
            pending.setdefault(i["household_id"], []).append(i["email"])
    hs = [{"id": h["id"], "name": h["name"], "created": (h["created_at"] or "")[:10],
           "last_sync": fin.local_time(h["last_sync"]) if h["last_sync"] else None, "size": _folder_size(h["id"]),
           "ai_month": spend.get(h["id"], 0.0), "pending": pending.get(h["id"], []),
           "people": [{"name": m["name"] or m["email"] or "?", "email": m["email"] or "", "role": m["role"]}
                      for m in households.members(sconn, h["id"])]} for h in households.all_households(sconn)]
    people = []
    for u in sconn.execute("SELECT * FROM users ORDER BY lower(COALESCE(name, email))"):
        people.append({"id": u["sub"], "name": u["name"] or u["email"] or "?", "email": u["email"] or "", "admin": bool(u["admin"]),
                       "local": u["sub"].startswith("local:"), "me": u["sub"] == me["sub"],
                       "last_seen": time.strftime("%Y-%m-%d", time.gmtime(u["last_seen"])) if u["last_seen"] else None,
                       "households": [{"id": m["id"], "name": m["name"], "role": m["role"]} for m in households.memberships(sconn, u["sub"])]})
    new_invites = [{"email": i["email"], "name": i["name"]} for i in localauth.invites_pending(sconn)
                   if i.get("kind") == "new" and i.get("created_by") != SIGNUP_BY]
    plaid_keys = secretstore.api_keys_source(ENV)
    plaid = plaid_keys is not None
    return {"signup": households.signup_mode(sconn), "auth": "local" if LOCAL else "oidc", "encrypted": bool(db.db_key()),
            "plaid_keys": plaid_keys, "plaid_editable": secretstore.BACKEND == "env", "plaid_env": ENV,
            "households": hs, "people": people, "new_invites": new_invites,
            "ai": _ai_view(),
            "services": [{"id": k, "label": v, "configured": plaid if k == "plaid" else ai_provider.config() is not None,
                          "access": households.service_access(sconn, k)} for k, v in households.SERVICES.items()],
            "ai_server_budget": households.server_ai_budget(), "ai_household_budget": chat_router.MONTHLY_BUDGET,
            "events": [{**e, "at": time.strftime("%Y-%m-%d %H:%M", time.localtime(e["at"]))} for e in audit.admin_recent(ENV, 30)]}


def _admin_call(request: Request, fn, event: str | None = None):
    """Run fn(sconn, me) -> extra dict | None; answer with the refreshed admin view (plus extra)."""
    me = current_user(request)
    sconn = db.server(ENV)
    try:
        try:
            extra = fn(sconn, me) or {}
        except (households.HouseholdError, localauth.AuthError) as e:
            return JSONResponse({"error": str(e)}, status_code=400)
        if event:
            audit.record(ENV, event, me["email"], detail=extra.pop("_detail", None), ip=client_ip(request))
        return JSONResponse({**_admin_view(sconn, me), **extra})
    finally:
        sconn.close()


@admin_only
async def admin_page(request: Request):
    return page(branded(inject_session((ROOT / "admin.html").read_text(), request), escape=True), framed=True)


@admin_only
async def api_admin(request: Request):
    return _admin_call(request, lambda s, me: None)


@admin_only
async def api_admin_signup(request: Request):
    mode = str((await request.json()).get("mode") or "")

    def go(s, me):
        if mode == "join" and LOCAL:
            raise households.HouseholdError("With this server's own accounts, sign-up is invite-only or open.")
        households.set_signup_mode(s, mode)
        return {"_detail": mode}
    return _admin_call(request, go, "signup_changed")


@admin_only
async def api_admin_plaid(request: Request):
    """Save this server's Plaid keys (checked with Plaid first, kept encrypted), or remove them. Keys set in the
    environment win and are changed there."""
    body = await request.json()
    if secretstore.BACKEND != "env":
        return JSONResponse({"error": "This server keeps its Plaid keys in the Keychain."}, status_code=400)
    if secretstore.api_keys_source(ENV) == "env":
        return JSONResponse({"error": "This server's Plaid keys are set in its .env file: change them there."}, status_code=400)
    if body.get("remove"):
        return _admin_call(request, lambda s, me: (secretstore.forget_api_keys(ENV, s), {"_detail": "removed"})[1],
                           "plaid_keys_changed")
    client_id, secret = str(body.get("client_id") or "").strip(), str(body.get("secret") or "").strip()
    if not client_id or not secret:
        return JSONResponse({"error": "Enter both the client ID and the secret."}, status_code=400)
    if len(client_id) > 100 or len(secret) > 100 or not (client_id + secret).isalnum():
        return JSONResponse({"error": "That doesn't look like Plaid's keys: each is a string of letters and numbers."},
                            status_code=400)
    from starlette.concurrency import run_in_threadpool
    problem = await run_in_threadpool(plaid_source.check_keys, ENV, client_id, secret)
    if problem:
        return JSONResponse({"error": problem}, status_code=400)
    return _admin_call(request, lambda s, me: (secretstore.save_api_keys(ENV, client_id, secret, s), {"_detail": "saved"})[1],
                       "plaid_keys_changed")


def _ai_view() -> dict:
    """The AI box on the Server admin page: the services to pick from and what is set up (never the key)."""
    cfg = ai_provider.config()
    return {"services": [{"id": k, "label": v["label"], "base_url": v["base_url"], "model": v["model"],
                          "quick_model": v["quick_model"], "key": v["key"], "where": v["where"], "local": v["local"]}
                         for k, v in ai_provider.SERVICES.items()],
            "current": cfg.public() if cfg else None, "editable": secretstore.BACKEND == "env"}


def _ai_from(body: dict) -> ai_provider.Config:
    """A configuration from the admin's form. A blank key keeps the saved one (the page never sees it)."""
    service = str(body.get("service") or "")
    if service not in ai_provider.SERVICES:
        raise ValueError("Pick a service.")
    text = lambda k, n=300: str(body.get(k) or "").strip()[:n]  # noqa: E731
    key = text("api_key", 500)
    saved = ai_provider.saved_config()
    if not key and saved and saved.service == service:
        key = saved.api_key
    if any(c.isspace() for c in key):
        raise ValueError("The key can't contain spaces.")
    price = lambda k: ai_provider._float(body.get(k))  # noqa: E731
    pin, pout = price("price_input"), price("price_output")
    if any(p is not None and not 0 <= p <= 1000 for p in (pin, pout)):
        raise ValueError("Prices are dollars per million tokens, between 0 and 1000.")
    return ai_provider.Config(service=service, api_key=key,
                              base_url=text("base_url") or ai_provider.SERVICES[service]["base_url"],
                              model=text("model", 200), quick_model=text("quick_model", 200),
                              price_input=pin, price_output=pout, name=text("name", 40) if service == "other" else "")


@admin_only
async def api_admin_ai(request: Request):
    """Turn AI on with a service (tried first with a one-word question to each model, kept encrypted), or off.
    Settings in the environment win and are changed there."""
    body = await request.json()
    if secretstore.BACKEND != "env":
        return JSONResponse({"error": "This server keeps its secrets in the Keychain: set AI_SERVICE and the other "
                                      "AI settings in its environment."}, status_code=400)
    if ai_provider.env_config():
        return JSONResponse({"error": "This server's AI is set in its .env file: change it there."}, status_code=400)
    if body.get("remove"):
        return _admin_call(request, lambda s, me: (ai_provider.forget(s), {"_detail": "turned off"})[1],
                           "ai_settings_changed")
    try:
        cfg = _ai_from(body)
    except ValueError as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    problem = await ai_provider.check(cfg)
    if problem:
        return JSONResponse({"error": problem}, status_code=400)
    detail = f"{cfg.service}: {cfg.model}" + (f" and {cfg.quick_model}" if cfg.quick_model else "")
    return _admin_call(request, lambda s, me: (ai_provider.save(cfg, s), {"_detail": detail})[1], "ai_settings_changed")


@admin_only
async def api_admin_ai_models(request: Request):
    """The models a service offers to this key, so the admin can pick from a list."""
    body = await request.json()
    try:
        cfg = _ai_from({**body, "model": "list"})
    except ValueError as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    problem = ai_provider.incomplete(cfg)
    if problem:
        return JSONResponse({"error": f"Enter {problem} first." if not problem.endswith(".") else problem}, status_code=400)
    try:
        models = await ai_provider.adapter(cfg).list_models()
    except ai_provider.AIError as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    return JSONResponse({"models": models[:500]})


@admin_only
async def api_admin_access(request: Request):
    body = await request.json()

    def go(s, me):
        households.set_service_access(s, str(body.get("service") or ""), body.get("value"))
        return {"_detail": f"{body.get('service')}: {body.get('value')}"}
    return _admin_call(request, go, "access_changed")


@admin_only
async def api_admin_household_create(request: Request):
    """A new, empty household for someone: for a person already on the server (by id, added at once), or for an
    email (invited: a link with this server's own accounts, else it waits for their sign-in)."""
    body = await request.json()

    def go(s, me):
        sub, email = str(body.get("id") or ""), str(body.get("email") or "").strip()
        if sub:
            who = households.user(s, sub)
            if not who:
                raise households.HouseholdError("That person is no longer on this server.")
            name = str(body.get("name") or "").strip() or households.default_name(who["name"], who["email"])
            hid = households.create(ENV, name, owner_sub=sub)
            return {"_detail": f"{name} for {who['email']}", "created": hid}
        if not email:
            raise households.HouseholdError("Enter the email of the person it's for.")
        name = str(body.get("name") or "").strip() or households.default_name(body.get("person"), email)
        hid = households.create(ENV, name)
        try:
            code = households.invite(ENV, s, email, body.get("person") or None, "join", hid, "owner", me["email"])
        except (households.HouseholdError, localauth.AuthError):
            households.delete(ENV, hid)
            raise
        return {"_detail": f"{name} for {email}", "created": hid, "link": f"{PUBLIC_URL}/auth/invite?code={code}" if code else None}
    return _admin_call(request, go, "household_created")


@admin_only
async def api_admin_invite(request: Request):
    """Invite someone to start a household of their own (they create it when they accept)."""
    body = await request.json()

    def go(s, me):
        code = households.invite(ENV, s, str(body.get("email") or ""), body.get("name") or None, "new", None, "owner", me["email"])
        return {"_detail": str(body.get("email") or ""), "link": f"{PUBLIC_URL}/auth/invite?code={code}" if code else None}
    return _admin_call(request, go, "invitation_made")


@admin_only
async def api_admin_invite_cancel(request: Request):
    body = await request.json()
    return _admin_call(request, lambda s, me: localauth.cancel_invite(s, str(body.get("email") or ""), None, "new") and None)


@admin_only
async def api_admin_household_rename(request: Request):
    body = await request.json()

    def go(s, me):
        households.rename(s, int(body.get("id") or 0), str(body.get("name") or ""))
    return _admin_call(request, go)


@admin_only
async def api_admin_household_delete(request: Request):
    """Delete a household and all its data, after its name is typed to confirm."""
    body = await request.json()

    def go(s, me):
        h = households.get(s, int(body.get("id") or 0))
        if not h:
            raise households.HouseholdError("That household no longer exists.")
        if str(body.get("confirm") or "").strip() != h["name"]:
            raise households.HouseholdError(f"Type the household's name ({h['name']}) to delete it.")
        why = _only_household_left(h["id"])
        if why:
            raise households.HouseholdError("This is the only household on this server, so it can't be deleted.")
        _delete_household(h["id"])
        return {"_detail": h["name"]}
    return _admin_call(request, go, "household_deleted")


@admin_only
async def api_admin_person(request: Request):
    """Make someone an admin (or not), reset their sign-in (this server's own accounts), or take them off the server."""
    body = await request.json()
    action, sub = str(body.get("action") or ""), str(body.get("id") or "")

    def go(s, me):
        who = households.user(s, sub)
        if not who:
            raise households.HouseholdError("That person is no longer on this server.")
        if action in ("admin", "not_admin"):
            if sub == me["sub"] and action == "not_admin":
                raise households.HouseholdError("Ask another admin to do that (so nobody locks themselves out by mistake).")
            households.set_admin(s, sub, action == "admin")
            return {"_detail": f"{who['email']}: {action}"}
        if action == "reset":
            if not LOCAL or not sub.startswith("local:"):
                raise households.HouseholdError("They sign in through the identity provider; reset them there.")
            code = localauth.create_invite(s, who["email"], who["name"], "member", me["email"], kind="reset")
            return {"_detail": who["email"], "link": f"{PUBLIC_URL}/auth/invite?code={code}"}
        if action == "remove":
            if sub == me["sub"]:
                raise households.HouseholdError("You can't take yourself off the server here.")
            email = households.remove_user(s, sub)
            if email:
                websessions.end_all(ENV, email)
            return {"_detail": email}
        raise households.HouseholdError("Unknown action.")
    return _admin_call(request, go, {"admin": "admin_changed", "not_admin": "admin_changed", "reset": "reset_link_made",
                                     "remove": "person_removed"}.get(action))


# --- households: switching, invitations, starting one ------------------------------------------------------------

def _can_start(sconn, user: dict) -> bool:
    """Whether this person may start a household of their own: an admin, or anyone when sign-up is open."""
    return bool(user.get("admin")) or households.signup_mode(sconn) == "open"


def _households_view(sconn, user: dict) -> dict:
    return {"current": user.get("household"),
            "households": [{"id": h["id"], "name": h["name"], "role": h["role"]} for h in households.memberships(sconn, user["sub"])],
            "invitations": [{"kind": i["kind"], "household_id": i["household_id"], "household": i["household"], "role": i["role"]}
                            for i in households.waiting_for(sconn, user["sub"])],
            "can_start": _can_start(sconn, user), "admin": bool(user.get("admin"))}


@signed_in
async def welcome_page(request: Request):
    return page(branded(inject_session((ROOT / "welcome.html").read_text(), request), escape=True))


@signed_in
async def api_households(request: Request):
    """The households this person belongs to, the one they're looking at, and invitations waiting for them."""
    sconn = db.server(ENV)
    try:
        return JSONResponse(_households_view(sconn, current_user(request)))
    finally:
        sconn.close()


def _look_at(request: Request, hid: int) -> None:
    user = current_user(request)
    sconn = db.server(ENV)
    try:
        households.remember(sconn, user["sub"], hid)
    finally:
        sconn.close()
    if user.get("session"):
        websessions.set_household(ENV, user["session"], hid)


@signed_in_post
async def api_households_switch(request: Request):
    """Look at another of your households (the browser remembers it; an app sends X-Household instead)."""
    body = await request.json()
    user = current_user(request)
    try:
        hid = int(body.get("id"))
    except (TypeError, ValueError):
        return JSONResponse({"error": "bad id"}, status_code=400)
    sconn = db.server(ENV)
    try:
        if not households.role_of(sconn, user["sub"], hid):
            return JSONResponse({"error": "You're not in that household."}, status_code=403)
    finally:
        sconn.close()
    _look_at(request, hid)
    return JSONResponse({"current": hid})


def _invitation_args(body: dict) -> tuple[str, int | None]:
    kind = str(body.get("kind") or "join")
    hid = body.get("household_id")
    return kind, (int(hid) if hid is not None else None)


@signed_in_post
async def api_households_accept(request: Request):
    """Accept an invitation that waits for your email: join that household (or start your own), and look at it."""
    body = await request.json()
    user = current_user(request)
    try:
        kind, hid = _invitation_args(body)
    except (TypeError, ValueError):
        return JSONResponse({"error": "bad invitation"}, status_code=400)
    sconn = db.server(ENV)
    try:
        hid = households.accept_waiting(ENV, sconn, user["sub"], user.get("email"), user.get("name"), kind, hid)
        audit.record(ENV, "invitation_accepted", user.get("email"), detail=f"household {hid}", ip=client_ip(request))
    except households.HouseholdError as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    finally:
        sconn.close()
    _look_at(request, hid)
    return JSONResponse({"current": hid})


@signed_in_post
async def api_households_decline(request: Request):
    body = await request.json()
    user = current_user(request)
    try:
        kind, hid = _invitation_args(body)
    except (TypeError, ValueError):
        return JSONResponse({"error": "bad invitation"}, status_code=400)
    sconn = db.server(ENV)
    try:
        households.decline_waiting(sconn, user.get("email"), kind, hid)
        return JSONResponse(_households_view(sconn, user))
    finally:
        sconn.close()


@signed_in_post
async def api_households_start(request: Request):
    """Start a new, empty household of your own (an admin, or anyone when sign-up is open), and look at it."""
    body = await request.json()
    user = current_user(request)
    sconn = db.server(ENV)
    try:
        if not _can_start(sconn, user):
            return JSONResponse({"error": "Only the person who runs this server can start new households here."}, status_code=403)
    finally:
        sconn.close()
    try:
        hid = households.create(ENV, str(body.get("name") or "").strip() or households.default_name(user.get("name"), user.get("email")),
                                owner_sub=user["sub"])
    except households.HouseholdError as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    audit.record(ENV, "household_started", user.get("email"), detail=f"household {hid}", ip=client_ip(request))
    _look_at(request, hid)
    return JSONResponse({"current": hid})


def _only_household_left(hid: int) -> str | None:
    """Why this household can't be deleted, or None."""
    sconn = db.server(ENV)
    try:
        if sconn.execute("SELECT COUNT(*) FROM households").fetchone()[0] <= 1:
            return ("This is the only household on this server, so it can't be deleted. To clear it out, remove its banks "
                    "on the Banks page; to remove the app itself, see the install guide.")
    finally:
        sconn.close()
    return None


def _disconnect_banks(hid: int) -> None:
    """Before a household is deleted: tell Plaid to stop reaching each of its banks, so they stop counting toward
    the server's Plaid bill. Best effort: one that fails is logged, and the rest still go."""
    with db.use_household(hid):
        conn = db.connect(ENV)
        try:
            ids = [r[0] for r in conn.execute("SELECT item_id FROM items WHERE item_id NOT LIKE 'manual-%'")]
        finally:
            conn.close()
        for item_id in ids:
            try:
                fin.unlink_item(ENV, item_id, force=True)
            except Exception as e:   # noqa: BLE001 - the household is going either way
                print(f"[households] disconnecting {item_id} of household {hid}: {e}", flush=True)


def _delete_household(hid: int) -> None:
    _disconnect_banks(hid)
    households.delete(ENV, hid)


@signed_in_post
async def api_households_leave(request: Request):
    """Leave the household you're looking at. The last owner can't: they make someone else owner, or delete it."""
    user = current_user(request)
    hid = user.get("household")
    if hid is None:
        return JSONResponse({"error": "You're not in a household."}, status_code=400)
    sconn = db.server(ENV)
    try:
        name = (households.get(sconn, hid) or {}).get("name") or "the household"
        try:
            households.remove_member(sconn, user["sub"], hid)
        except households.HouseholdError as e:
            return JSONResponse({"error": str(e)}, status_code=400)
    finally:
        sconn.close()
    with db.use_household(hid):
        audit.record(ENV, "left_household", user.get("email"), detail=name, ip=client_ip(request))
    return JSONResponse({"left": name})


@signed_in_post
async def api_households_delete(request: Request):
    """An owner deletes the household they're looking at, with everything in it, after typing its name."""
    from starlette.concurrency import run_in_threadpool
    user = current_user(request)
    hid = user.get("household")
    if hid is None or user.get("role") != "owner":
        return JSONResponse({"error": "Only an owner of this household can delete it."}, status_code=403)
    sconn = db.server(ENV)
    try:
        name = (households.get(sconn, hid) or {}).get("name") or ""
    finally:
        sconn.close()
    if str((await request.json()).get("confirm") or "").strip() != name:
        return JSONResponse({"error": f"Type the household's name ({name}) to delete it."}, status_code=400)
    why = _only_household_left(hid)
    if why:
        return JSONResponse({"error": why}, status_code=400)
    try:
        await run_in_threadpool(_delete_household, hid)
    except households.HouseholdError as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    audit.record(ENV, "household_deleted", user.get("email"), detail=f"{name} (by an owner)", ip=client_ip(request))
    return JSONResponse({"deleted": name})


@login_required
async def settings_page(request: Request):
    return page(branded(inject_session((ROOT / "settings.html").read_text(), request), escape=True), framed=True)


@login_required
async def subscriptions_page(request: Request):
    return page(branded(inject_session((ROOT / "subscriptions.html").read_text(), request), escape=True), framed=True)


@login_required
async def reminders_page(request: Request):
    """Reminders moved into Settings > Reminders and alerts; an old link or bookmark lands there."""
    return RedirectResponse("/#settings/alerts", status_code=302)


@login_required
async def household_page(request: Request):
    return page(branded(inject_session((ROOT / "household.html").read_text(), request), escape=True), framed=True)


def _household_call(request: Request, fn, rebuild: bool = True):
    """Run one change on the Household page's data, then return everything the page shows. Every
    change feeds the insights, so the dashboard is rebuilt."""
    import profiles
    user = current_user(request)
    conn = db.connect(ENV)
    try:
        fn(conn, user)
        view = profiles.page_view(conn, user)
    except profiles.ProfileError as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    except PermissionError as e:
        return JSONResponse({"error": str(e)}, status_code=403)
    finally:
        conn.close()
    if rebuild:
        fin.build_dashboard(ENV)
    return JSONResponse(view)


@login_required
async def api_household(request: Request):
    return _household_call(request, lambda c, u: None, rebuild=False)


@post_guard
async def api_household_profile(request: Request):
    import profiles
    body = await request.json()
    return _household_call(request, lambda c, u: profiles.save_household(c, body.get("household") or {}, u["email"]))


@post_guard
async def api_household_person(request: Request):
    import profiles
    body = await request.json()
    name = profiles.first_name(body.get("name"))

    def go(c, u):
        if name not in profiles.people(c):
            raise profiles.ProfileError("That person isn't in the household. Add them in Settings first.")
        if not profiles.can_edit_person(u, name):
            raise PermissionError(f"Only {name} or an owner can change {name}'s profile.")
        profiles.save_person(c, name, body.get("profile") or {}, u["email"])
    return _household_call(request, go)


@post_guard
async def api_household_loans(request: Request):
    import profiles
    body = await request.json()
    return _household_call(request, lambda c, u: profiles.save_loans(c, body.get("loans") or [], u["email"]))


@post_guard
async def api_household_rules(request: Request):
    import profiles
    body = await request.json()
    return _household_call(request, lambda c, u: profiles.save_rules(c, body.get("rules") or {}, u["email"]))


@post_guard
async def api_household_advice(request: Request):
    import profiles
    body = await request.json()
    return _household_call(request, lambda c, u: profiles.log_advice(
        c, body.get("decision"), body.get("recommendation"), body.get("note"), u.get("name")))


@post_guard
async def api_household_advice_delete(request: Request):
    import profiles
    body = await request.json()

    def go(c, u):
        try:
            entry = int(body.get("id"))
        except (TypeError, ValueError):
            raise profiles.ProfileError("bad id") from None
        if not profiles.delete_advice(c, entry):
            raise profiles.ProfileError("That entry is already gone.")
    return _household_call(request, go)


def _reminders_view(conn) -> dict:
    import notify
    import reminders
    cfg = reminders.config(conn)
    _, where = notify.target()
    own = notify.household_channel(conn)
    return {"quiet": cfg["quiet"], "bills": reminders.list_bills(conn), "weekdays": reminders.WEEKDAYS,
            "channel": where, "shared": len(households.ids(ENV)) > 1, "server_ntfy": notify._server_channel() is not None,
            "own": {"url": own["url"], "topic": own["topic"], "token": bool(own["token"])} if own else None,
            "kinds": [{"kind": k, "label": s["label"], "help": s["help"], "shape": s["shape"], **cfg["kinds"][k]}
                      for k, s in reminders.KINDS.items()]}


def _reminders_call(fn):
    import reminders
    conn = db.connect(ENV)
    try:
        fn(conn)
        return JSONResponse(_reminders_view(conn))
    except reminders.ReminderError as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    finally:
        conn.close()


@login_required
async def api_reminders(request: Request):
    return _reminders_call(lambda c: None)


@post_guard
async def api_reminders_save(request: Request):
    import reminders
    body = await request.json()
    return _reminders_call(lambda c: reminders.save_config(c, body))


@post_guard
async def api_reminders_bill(request: Request):
    import reminders
    body = await request.json()
    return _reminders_call(lambda c: reminders.save_bill(c, body.get("name"), body.get("url")))


@post_guard
async def api_reminders_bill_remove(request: Request):
    import reminders
    body = await request.json()
    return _reminders_call(lambda c: reminders.remove_bill(c, str(body.get("name") or "")))


@post_guard
async def api_reminders_channel(request: Request):
    """An owner sets (or, with clear, removes) the household's own ntfy topic."""
    import notify
    from starlette.concurrency import run_in_threadpool
    user = current_user(request)
    if user.get("role") != "owner":
        return JSONResponse({"error": "Only an owner can change where alerts go."}, status_code=403)
    body = await request.json()

    def go(c):
        if body.get("clear"):
            notify.clear_channel(c)
        else:
            token = body.get("token")
            notify.save_channel(c, str(body.get("url") or ""), str(body.get("topic") or ""),
                                None if token is None else str(token), private_ok=bool(user.get("admin")))
    try:
        await run_in_threadpool(lambda: _reminders_call(go))   # (checks the name in a worker: it may look it up)
    except notify.ChannelError as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    return _reminders_call(lambda c: None)


@post_guard
async def api_reminders_test(request: Request):
    import notify
    import reminders
    from starlette.concurrency import run_in_threadpool
    if notify.target()[0] is None:
        return JSONResponse({"error": "Notifications aren't set up for this household yet, so there is nowhere to send a test."}, status_code=409)
    title, message = reminders.test_message()
    await run_in_threadpool(notify.send, title, message)
    return JSONResponse({"sent": True})


@login_required
async def api_audits(request: Request):
    import datetime
    import audit_report
    conn = db.connect(ENV)
    try:
        today = datetime.date.today()
        return JSONResponse({"reports": audit_report.list_reports(conn), "next": audit_report.last_finished(today),
                             "current": audit_report.quarter_of(today)})
    finally:
        conn.close()


@login_required
async def api_audit(request: Request):
    import audit_report
    conn = db.connect(ENV)
    try:
        rep = audit_report.get(conn, request.path_params["quarter"])
    except audit_report.AuditError as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    finally:
        conn.close()
    return JSONResponse(rep) if rep else JSONResponse({"error": "No quarterly review for that quarter yet."}, status_code=404)


@post_guard
async def api_audit_run(request: Request):
    """Build (or rebuild) a quarter's quarterly review. A finished quarter that already has one is rebuilt only on purpose."""
    from starlette.concurrency import run_in_threadpool
    import audit_report
    body = await request.json()

    def run():
        conn = db.connect(ENV)
        try:
            return audit_report.generate(conn, body.get("quarter") or None, force=bool(body.get("rebuild")))[0]
        finally:
            conn.close()
    try:
        return JSONResponse(await run_in_threadpool(run))
    except audit_report.AuditError as e:
        return JSONResponse({"error": str(e)}, status_code=400)


@login_required
async def api_savings_plan(request: Request):
    """What-if: the savings plan for a monthly amount the person types in."""
    from starlette.concurrency import run_in_threadpool
    import fin
    import forecast
    import goals as goals_mod
    import insights
    import savings_plan
    try:
        capacity = float(request.query_params.get("amount", ""))
        if not 0 <= capacity <= 10_000_000:
            raise ValueError
    except ValueError:
        return JSONResponse({"error": "Enter an amount between 0 and 10,000,000."}, status_code=400)

    def run():
        conn = db.connect(ENV)
        try:
            advice = insights.build(conn, fin.display_name)
            status = goals_mod.status(conn, classify.classify(conn), advice["essentials_per_month"], advice["loans"])
            return savings_plan.build(status["goals"], round(capacity, 2), "the amount you entered", forecast=forecast.build(conn),
                                      focus=savings_plan.focus_on(conn))
        finally:
            conn.close()
    return JSONResponse(await run_in_threadpool(run))


@login_required
async def api_retirement(request: Request):
    """What-if: the retirement projection with this much more saved each month."""
    from starlette.concurrency import run_in_threadpool
    import fin
    import insights
    import retirement
    try:
        extra = float(request.query_params.get("extra", "0") or 0)
        if not 0 <= extra <= 1_000_000:
            raise ValueError
    except ValueError:
        return JSONResponse({"error": "Enter an amount between 0 and 1,000,000."}, status_code=400)

    def run():
        conn = db.connect(ENV)
        try:
            advice = insights.build(conn, fin.display_name)
            accounts = [dict(r) for r in conn.execute("SELECT * FROM accounts")]
            return retirement.build(conn, accounts, fin.spend_per_year(advice), extra_per_month=round(extra, 2))
        finally:
            conn.close()
    return JSONResponse(await run_in_threadpool(run))


@post_guard
async def api_savings_focus(request: Request):
    """One goal at a time, or share the amount between goals."""
    from starlette.concurrency import run_in_threadpool
    import fin
    import settings
    body = await request.json()
    if not isinstance(body.get("on"), bool):
        return JSONResponse({"error": "Say on or off."}, status_code=400)
    conn = db.connect(ENV)
    try:
        settings.put(conn, savings_focus=body["on"])
    finally:
        conn.close()
    await run_in_threadpool(fin.build_dashboard, ENV)
    return JSONResponse({"saved": True})


@post_guard
async def api_demo(request: Request):
    """Add or remove the made-up demo household."""
    from sources import demo
    body = await request.json()
    conn = db.connect(ENV)
    try:
        if body.get("action") == "clear":
            out = {"removed": demo.clear(conn)}
        elif demo.has_real_data(conn):
            # Made-up accounts would change every total, forecast and piece of advice for real money.
            return JSONResponse({"error": "Demo data can only be added before any real bank or file is added. "
                                          "Remove the real accounts first if you want to try it."}, status_code=409)
        else:
            out = demo.seed(conn)
    finally:
        conn.close()
    fin.build_dashboard(ENV)
    return JSONResponse(out)


@post_guard
async def api_category_save(request: Request):
    body = await request.json()
    conn = db.connect(ENV)
    try:
        err = classify.add_category(conn, body.get("name") or "", current_user(request)["email"])
    finally:
        conn.close()
    return JSONResponse({"error": err}, status_code=400) if err else JSONResponse({"saved": True})


@post_guard
async def api_category_delete(request: Request):
    body = await request.json()
    conn = db.connect(ENV)
    try:
        err = classify.delete_category(conn, body.get("name") or "", current_user(request)["email"])
    finally:
        conn.close()
    return JSONResponse({"error": err}, status_code=400) if err else JSONResponse({"deleted": True})


@post_guard
async def api_budget_save(request: Request):
    body = await request.json()
    conn = db.connect(ENV)
    try:
        err = budgets.save(conn, body.get("category") or "", body.get("amount"), current_user(request)["email"])
    finally:
        conn.close()
    if err:
        return JSONResponse({"error": err}, status_code=400)
    fin.build_dashboard(ENV)
    return JSONResponse({"saved": True})


def _fill_args(source):
    try:
        months = int(source.get("months") or 6)
    except (TypeError, ValueError):
        months = 0
    replace = str(source.get("replace")).lower() in ("1", "true")
    return months, replace


@login_required
async def api_budget_fill_preview(request: Request):
    months, replace = _fill_args(request.query_params)
    conn = db.connect(ENV)
    try:
        return JSONResponse(budgets.fill_plan(conn, classify.classify(conn), months, replace))
    except ValueError as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    finally:
        conn.close()


@post_guard
async def api_budget_fill(request: Request):
    body = await request.json()
    months, replace = _fill_args(body if isinstance(body, dict) else {})
    conn = db.connect(ENV)
    try:
        n = budgets.fill(conn, classify.classify(conn), months, replace, current_user(request)["email"])
    except ValueError as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    finally:
        conn.close()
    fin.build_dashboard(ENV)
    return JSONResponse({"set": n})


@post_guard
async def api_account_user(request: Request):
    """Set who uses an account (a household member or Shared) for the spent-by filter."""
    body = await request.json()
    account_id = body.get("account_id")
    if not isinstance(account_id, str) or not account_id or len(account_id) > 100:
        return JSONResponse({"error": "bad account"}, status_code=400)
    conn = db.connect(ENV)
    try:
        err = classify.set_account_user(conn, account_id, str(body.get("used_by") or ""), current_user(request)["email"])
    finally:
        conn.close()
    if err:
        return JSONResponse({"error": err}, status_code=400)
    fin.build_dashboard(ENV)
    return JSONResponse({"saved": True})


@login_required
async def api_tidy(request: Request):
    conn = db.connect(ENV)
    try:
        out = tidy.suggestions(conn)
    finally:
        conn.close()
    out["ai"] = chat_on()
    return JSONResponse(out)


@post_guard
async def api_tidy_ai(request: Request):
    if not chat_on():
        return JSONResponse({"error": "AI suggestions are off: AI is switched off or not set up (Settings, AI)."}, status_code=503)
    body = await request.json()
    names = body.get("merchants")
    if not isinstance(names, list) or not names or len(names) > 1000:
        return JSONResponse({"error": "No merchants to look up."}, status_code=400)
    names = [n for n in names if isinstance(n, str) and len(n) <= 200]  # same cap as merchant rules
    conn = chat.connect()  # makes sure the chat tables exist for the budget check
    try:
        spend = chat_router.budget_status(conn)
        if spend["exhausted"]:
            return JSONResponse({"error": chat_router.budget_message(spend)}, status_code=429)
        try:
            found, cost = await tidy.ai_suggestions(conn, names)
        except Exception as e:
            print(f"[tidy] AI suggestions failed: {type(e).__name__}: {e}", flush=True)
            why = str(e) if isinstance(e, ai_provider.AIError) else f"{ai_provider.label()} couldn't make suggestions right now. Try again later."
            return JSONResponse({"error": why}, status_code=502)
        print(f"[tidy] {current_user(request)['email']}: AI suggested {len(found)} of {len(names)} "
              f"merchants, ${cost:.4f}", flush=True)
        return JSONResponse({"suggestions": found, "cost": cost, "spend": chat_router.budget_status(conn)})
    finally:
        conn.close()


@post_guard
async def api_tidy_apply(request: Request):
    body = await request.json()
    items = body.get("items")
    if not isinstance(items, list) or not items or len(items) > MAX_BULK or not all(isinstance(i, dict) for i in items):
        return JSONResponse({"error": "Pick at least one suggestion."}, status_code=400)
    conn = db.connect(ENV)
    try:
        n = tidy.apply(conn, items, current_user(request)["email"])
    finally:
        conn.close()
    fin.build_dashboard(ENV)
    return JSONResponse({"applied": n})


@post_guard
async def api_tidy_split(request: Request):
    body = await request.json()
    conn = db.connect(ENV)
    try:
        err = tidy.set_split(conn, body.get("parent") or "", body.get("enabled") is True, current_user(request)["email"])
    finally:
        conn.close()
    if err:
        return JSONResponse({"error": err}, status_code=400)
    fin.build_dashboard(ENV)
    return JSONResponse({"saved": True})


@post_guard
async def api_split_save(request: Request):
    body = await request.json()
    txn_id = body.get("transaction_id")
    if not isinstance(txn_id, str) or not txn_id or len(txn_id) > 100:
        return JSONResponse({"error": "bad transaction"}, status_code=400)
    conn = db.connect(ENV)
    try:
        err = classify.save_split(conn, txn_id, body.get("parts"), current_user(request)["email"])
    finally:
        conn.close()
    if err:
        return JSONResponse({"error": err}, status_code=400)
    fin.build_dashboard(ENV)
    return JSONResponse({"saved": True})


@post_guard
async def api_split_delete(request: Request):
    body = await request.json()
    txn_id = body.get("transaction_id")
    if not isinstance(txn_id, str) or not txn_id:
        return JSONResponse({"error": "bad transaction"}, status_code=400)
    conn = db.connect(ENV)
    try:
        ok = classify.delete_split(conn, txn_id, current_user(request)["email"])
    finally:
        conn.close()
    if not ok:
        return JSONResponse({"error": "not found"}, status_code=404)
    fin.build_dashboard(ENV)
    return JSONResponse({"deleted": True})


@post_guard
async def api_goal_save(request: Request):
    body = await request.json()
    if not isinstance(body, dict):
        return JSONResponse({"error": "bad request"}, status_code=400)
    conn = db.connect(ENV)
    try:
        err = goals.save(conn, body, current_user(request)["email"])
    finally:
        conn.close()
    if err:
        return JSONResponse({"error": err}, status_code=400)
    fin.build_dashboard(ENV)
    return JSONResponse({"saved": True})


@post_guard
async def api_goal_delete(request: Request):
    body = await request.json()
    try:
        goal_id = int(body.get("id"))
    except (TypeError, ValueError):
        return JSONResponse({"error": "bad id"}, status_code=400)
    conn = db.connect(ENV)
    try:
        ok = goals.delete(conn, goal_id)
    finally:
        conn.close()
    if not ok:
        return JSONResponse({"error": "not found"}, status_code=404)
    fin.build_dashboard(ENV)
    return JSONResponse({"deleted": True})


async def service_worker(request: Request):
    # Not cached, so an updated worker is picked up on the next visit.
    return Response(branded((ROOT / "static" / "sw.js").read_text()), media_type="text/javascript",
                    headers={"Cache-Control": "no-cache"})


def branded_file(name: str, media_type: str):
    """Like static_file, for a text file that carries the app name."""
    async def handler(request: Request):
        return Response(branded((ROOT / "static" / name).read_text()), media_type=media_type,
                        headers={"Cache-Control": "public, max-age=3600"})
    return handler


def static_file(name: str, media_type: str, max_age: int = 86400):
    """Public icon and style files (no login), cached for a day unless told otherwise."""
    async def handler(request: Request):
        return FileResponse(ROOT / "static" / name, media_type=media_type,
                            headers={"Cache-Control": f"public, max-age={max_age}"})
    return handler


CSP_REPORT_MAX_BYTES = 16_384
CSP_REPORTS_PER_MINUTE = 60
_csp_window = {"start": 0.0, "count": 0}


async def csp_report(request: Request):
    """Browsers POST policy violations here (no cookies, so no login). Logs one
    short line per report, size- and rate-limited; stores nothing."""
    if int(request.headers.get("content-length") or 0) > CSP_REPORT_MAX_BYTES:
        return PlainTextResponse("too large", status_code=413)
    body = b""
    async for chunk in request.stream():
        body += chunk
        if len(body) > CSP_REPORT_MAX_BYTES:
            return PlainTextResponse("too large", status_code=413)
    now = time.monotonic()
    if now - _csp_window["start"] > 60:
        _csp_window.update(start=now, count=0)
    _csp_window["count"] += 1
    if _csp_window["count"] > CSP_REPORTS_PER_MINUTE:
        return PlainTextResponse("", status_code=204)
    try:
        data = json.loads(body)
    except ValueError:
        return PlainTextResponse("", status_code=204)
    reports = [r.get("body", {}) for r in data] if isinstance(data, list) else [data.get("csp-report", {})]
    for r in reports[:10]:
        if not isinstance(r, dict):
            continue
        g = lambda *keys: next((str(r[k]) for k in keys if r.get(k) not in (None, "")), "")
        # Cloudflare's bot-detection script (JavaScript detections, part of Bot Fight
        # Mode) runs in a hidden about:blank frame and loads /cdn-cgi/...; the policy
        # blocks it on purpose. The app makes no such frames, so skip those reports.
        if g("documentURL", "document-uri").startswith("about") or "/cdn-cgi/" in g("blockedURL", "blocked-uri"):
            continue
        clip = lambda u: u.split("?")[0].split("#")[0][:150]  # no query strings in the log
        print(f"[csp] {g('disposition') or 'report'} {g('effectiveDirective', 'effective-directive', 'violated-directive')[:60]}"
              f" blocked={clip(g('blockedURL', 'blocked-uri'))} page={clip(g('documentURL', 'document-uri'))}"
              f" at={clip(g('sourceFile', 'source-file'))}:{g('lineNumber', 'line-number')[:8]}", flush=True)
    return PlainTextResponse("", status_code=204)


async def healthz(request: Request):
    return PlainTextResponse("ok")


async def healthz_sync(request: Request):
    """For an outside monitor: 503 when a household's daily sync has gone stale. No financial data, no names: with
    several households it says how many are stale."""
    from starlette.concurrency import run_in_threadpool

    def check():
        found = []
        for hid in households.ids(ENV):
            with db.use_household(hid):
                conn = db.connect(ENV)
                try:
                    found.append(monitor.sync_status(conn))
                finally:
                    conn.close()
        return found
    found = await run_in_threadpool(check)
    if len(found) == 1:
        st = found[0]
        text = f"{'stale' if st['stale'] else 'ok'}: last sync {st['hours_ago']} hours ago" if st["hours_ago"] is not None \
            else "stale: never synced"
        return PlainTextResponse(text, status_code=503 if st["stale"] else 200)
    stale = sum(1 for st in found if st["stale"])
    text = f"stale: {stale} of {len(found)} households" if stale else f"ok: {len(found)} households synced"
    return PlainTextResponse(text, status_code=503 if stale else 200)


# --- app ---------------------------------------------------------------------

SCHEDULER = None


def reschedule(tz: str) -> None:
    """(Re)create the daily jobs in time zone tz. Safe to call again when the zone changes."""
    if SCHEDULER is None:
        return
    sh, sm = os.environ.get("SYNC_TIME", "07:00").split(":")
    rh, rm = os.environ.get("REVIEW_TIME", "08:00").split(":")
    SCHEDULER.add_job(jobs.every_household(jobs.run_sync), CronTrigger(hour=sh, minute=sm, timezone=tz),
                      id="sync", coalesce=True, misfire_grace_time=6 * 3600, replace_existing=True)
    SCHEDULER.add_job(jobs.every_household(jobs.run_review), CronTrigger(day=os.environ.get("REVIEW_DAY", "2"), hour=rh,
                                                   minute=rm, timezone=tz),
                      id="review", coalesce=True, misfire_grace_time=12 * 3600, replace_existing=True)
    SCHEDULER.add_job(jobs.every_household(jobs.run_quarterly_audit), CronTrigger(month="1,4,7,10", day=3, hour=8, minute=30, timezone=tz),
                      id="quarterly-audit", coalesce=True, misfire_grace_time=3 * 86400, replace_existing=True)
    SCHEDULER.add_job(jobs.every_household(jobs.run_reminders), CronTrigger(minute=5, timezone=tz), id="reminders", coalesce=True,
                      misfire_grace_time=3600, replace_existing=True)
    SCHEDULER.add_job(jobs.every_household(jobs.run_checks), CronTrigger(minute=17, timezone=tz), id="checks", coalesce=True,
                      misfire_grace_time=3600, replace_existing=True)
    print(f"[server] scheduler: sync daily {sh}:{sm}, review day {os.environ.get('REVIEW_DAY', '2')} "
          f"{rh}:{rm} ({tz})", flush=True)


@contextlib.asynccontextmanager
async def lifespan(app):
    global SCHEDULER
    households.ensure_layout(ENV)   # a new install's first household, or the one-time move of an older install
    if demomode.ON:
        demomode.setup(ENV)
    tz = os.environ.get("TZ") or "UTC"
    if _single_household():   # a time zone chosen in the wizard wins over TZ (with several, the server's TZ runs the clock)
        conn = db.connect(ENV)
        try:
            tz = settings.apply_timezone(conn)
        finally:
            conn.close()
    scheduler = None
    if os.environ.get("ENABLE_SCHEDULER", "1") == "1":
        scheduler = SCHEDULER = BackgroundScheduler(timezone=tz)
        scheduler.start()
        reschedule(tz)
        if demomode.ON:
            demomode.schedule_restart(scheduler, tz)
    if LOCAL:
        conn = db.server(ENV)
        try:
            code = localauth.bootstrap_code(conn)
        finally:
            conn.close()
        if code:  # only while there are no accounts; valid 24 hours
            print(f"[auth] first-run setup: open {PUBLIC_URL}/auth/invite?code={code} to create the first account", flush=True)
    # Rebuild on every start so a deploy's template changes show up immediately.
    # A failure here is logged, not fatal: sign-in, Banks and sync must keep working.
    for hid in households.ids(ENV):
        try:
            with db.use_household(hid):
                fin.build_dashboard(ENV)
        except Exception as e:
            print(f"[server] dashboard build failed at startup (household {hid}): {type(e).__name__}: {e}", flush=True)
    yield
    if scheduler:
        scheduler.shutdown(wait=False)
        SCHEDULER = None


# --- device tokens (the native apps) ------------------------------------------
# A request with "Authorization: Bearer ..." may only reach these paths. Everything else (sign-in, people,
# bank linking, imports, rules, goals, the pairing endpoints) needs a browser session, so a stolen token can
# look and ask questions and, if paired for it, keep the Kakeibo plan, but nothing more. Nothing here
# moves money.
# The apps can do everything the web pages do through /api (the household chose full parity): any GET with a
# read token, any change with a write token, and owner-only actions only when the token's person is an owner
# (each handler checks the role, as for the web). Never through a token: making pairing codes, because a stolen
# token could then mint new tokens that outlive revoking it; and the sign-in endpoints, which take no token.
# Pages, /auth (passwords, authenticator codes, sign-out) and everything outside /api stay browser-only.
BEARER_NEVER = {"/api/devices/pair", "/api/pair", "/api/app/config", "/api/app/signin", "/api/app/sso-poll"}
BEARER_POST_READ = {"/api/chat", "/api/tokens/revoke-self"}


def bearer_need(method: str, path: str) -> str | None:
    """What a device token needs to call this: "read", "write", or None (not available to devices)."""
    if not path.startswith("/api/") or path in BEARER_NEVER:
        return None
    if method in ("GET", "HEAD"):
        return "read"
    if method == "POST":
        return "read" if path in BEARER_POST_READ else "write"
    return None


class BearerGate:
    """Refuses a device-token request for anything outside the lists above, before any handler runs."""
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            try:
                token = bearer_token(scope["headers"])
            except AmbiguousAuth:
                response = JSONResponse({"error": "Send one Authorization header."}, status_code=400)
                return await response(scope, receive, send)
            if token is not None and bearer_need(scope["method"], scope["path"]) is None:
                response = JSONResponse({"error": "Not available to apps."}, status_code=403)
                return await response(scope, receive, send)
        await self.app(scope, receive, send)


@signed_in
async def api_me(request: Request):
    """Who this is, and the household being looked at. Also for someone in no household yet (household null), so an
    app can offer their invitations instead of an error."""
    user = current_user(request)
    hid = user.get("household")
    here = {"chat": False, "review": False, "plaid": False}
    currency, locale = branding.CURRENCY, branding.LOCALE
    if hid is not None:
        with db.use_household(hid):
            conn = db.connect(ENV)
            try:
                currency, locale = settings.display(conn)  # so an app formats money the way the web pages do
            finally:
                conn.close()
            ai_now = ai_status()
            here = {"chat": ai_now["ask"], "review": ai_now["review"], "plaid": _plaid_ready()}
    return JSONResponse({"name": user["name"], "email": user["email"], "role": user.get("role"),
                         "scope": user.get("scope"), "device": user.get("label"),
                         "server": {"name": APP_NAME, "api_version": fin.API_VERSION, "env": ENV,
                                    "chat": here["chat"], "review": here["review"], "ai_name": ai_provider.label(),
                                    "currency": currency, "locale": locale,
                                    # the same switches the web page gets: People page (local sign-in, owners), Plaid
                                    "people": user.get("role") == "owner", "plaid": here["plaid"]},
                         "admin": bool(user.get("admin")), **_household_blob(user)})


@login_required
async def api_dashboard(request: Request):
    """The whole dashboard as JSON (the same data the web page embeds), rebuilt after every sync and edit.
    Supports If-None-Match, so an app can ask "anything new?" cheaply."""
    path = db.household_dir(ENV) / f"dashboard-{ENV}.json"
    try:
        data, st = path.read_bytes(), path.stat()
    except OSError:
        return JSONResponse({"error": "No data yet."}, status_code=404)
    etag = f'W/"{st.st_mtime_ns:x}-{st.st_size:x}"'
    headers = {"ETag": etag, "Cache-Control": "private, no-cache"}
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers=headers)
    return Response(data, media_type="application/json", headers=headers)


@post_guard
async def api_devices_pair(request: Request):
    """A pairing code for a new app (browser session only), when the server has pairing turned on."""
    if not APP_PAIRING:
        return JSONResponse({"error": "Pairing codes are turned off on this server. Open the app and sign in with your email and "
                                      "password instead (the person who runs the server can turn codes on with APP_PAIRING=1)."},
                            status_code=404)
    user = current_user(request)
    conn = db.server(ENV)
    try:
        made = apitokens.create_pairing(conn, user, "write", household_id=user["household"])
    finally:
        conn.close()
    audit.record(ENV, "pairing_code_made", user["email"], detail="pairing code", ip=client_ip(request))
    made["link"] = "rexbank://pair?" + urlencode({"server": PUBLIC_URL, "code": made["code"]})
    made["server"] = PUBLIC_URL
    made["qr"] = _qr_rows(made["link"])
    return JSONResponse(made)


def _qr_rows(text: str) -> list[str]:
    """A QR code as rows of "0"/"1" (1 is dark), for the page to draw. Made here so no script has to be loaded."""
    import segno
    return ["".join("1" if cell else "0" for cell in row) for row in segno.make(text, error="m", micro=False).matrix]


async def api_app_config(request: Request):
    """What an app needs to know before anyone signs in: how this server wants people to sign in. Public, no secrets."""
    return JSONResponse({"name": APP_NAME, "api_version": fin.API_VERSION,
                         "signin": "password" if LOCAL else "sso", "pairing": APP_PAIRING})


def _app_token_response(made: dict) -> JSONResponse:
    """The new token, with what it may do in the household it shows first (a viewer's is look-only there)."""
    sconn = db.server(ENV)
    try:
        role = households.role_of(sconn, made["sub"], made.get("household_id")) if made.get("sub") else None
    finally:
        sconn.close()
    scope = "read" if made["scope"] == "read" or role == "viewer" else "write"
    return JSONResponse({"token": made["token"], "scope": scope, "expires_at": made["expires_at"],
                         "user": {"name": made["name"], "email": made["email"]},
                         "server": {"name": APP_NAME, "api_version": fin.API_VERSION}})


async def auth_app_confirm(request: Request):
    """The person's click on the confirmation page: only now is the code made and held for the app that is waiting."""
    import html as h
    pending = request.session.pop("app_confirm", None)
    from urllib.parse import parse_qs
    sent = (parse_qs((await request.body()).decode("utf-8", "replace")).get("t") or [""])[0]
    if (not pending or pending.get("exp", 0) < time.time()
            or not hmac.compare_digest(sent, str(pending.get("token") or ""))):
        return message_page("That sign-in ended", "Go back to the app and start again.", 400)
    user, hid, challenge = pending["user"], pending["hid"], pending["challenge"]
    ua, ip = request.headers.get("user-agent", ""), client_ip(request)
    conn = db.server(ENV)
    try:
        made = apitokens.create_pairing(conn, user, "write", ttl=APP_SSO_CODE_SECONDS, household_id=hid)
        with conn:
            conn.execute("DELETE FROM app_sso_waiting WHERE expires_at < ?", (int(time.time()),))
            conn.execute("INSERT OR REPLACE INTO app_sso_waiting (challenge, code, expires_at) VALUES (?, ?, ?)",
                         (challenge, made["code"], int(time.time()) + APP_SSO_CODE_SECONDS))
    finally:
        conn.close()
    audit.record(ENV, "app_sso_signin", user["email"], detail="signed in for an app", device=websessions.device(ua), ip=ip)
    return message_page("You're signed in", f"Go back to {h.escape(APP_NAME)}: it finishes signing in by itself. You can close this tab.")


_poll_hits: dict[str, list[float]] = {}
POLL_LIMIT, POLL_WINDOW = 120, 60   # the app asks every 1.5 s (40 a minute); anything near three times that is not the app


async def api_app_sso_poll(request: Request):
    """The Mac app, waiting on a sign-in it started in the browser, asks for its one-time code. It proves it started it by
    sending the secret whose hash it gave at the start. The code is handed over once."""
    import hashlib
    now, ip = time.time(), client_ip(request)
    hits = [t for t in _poll_hits.get(ip, []) if now - t < POLL_WINDOW]
    if len(hits) >= POLL_LIMIT:
        _poll_hits[ip] = hits
        return JSONResponse({"error": "Too many tries. Wait a minute."}, status_code=429, headers={"Retry-After": str(POLL_WINDOW)})
    _poll_hits[ip] = hits + [now]
    if len(_poll_hits) > 5000:   # never let a flood of addresses grow this without bound
        _poll_hits.clear()
    try:
        secret = str((await request.json()).get("secret") or "")
    except Exception:
        return JSONResponse({"error": "bad request"}, status_code=400)
    if not 20 <= len(secret) <= 200:
        return JSONResponse({"error": "bad request"}, status_code=400)
    key = hashlib.sha256(secret.encode()).hexdigest()
    c = db.server(ENV)
    try:
        with c:
            c.execute("DELETE FROM app_sso_waiting WHERE expires_at < ?", (int(time.time()),))
            row = c.execute("SELECT code FROM app_sso_waiting WHERE challenge = ?", (key,)).fetchone()
            if row:
                c.execute("DELETE FROM app_sso_waiting WHERE challenge = ?", (key,))
    finally:
        c.close()
    return JSONResponse({"code": row[0]} if row else {"pending": True})


async def api_app_signin(request: Request):
    """Sign in from an app with email, password and authenticator code: the same checks and limits as the web
    form, and the answer is a device token. Only on servers with their own accounts (otherwise: single sign-on)."""
    if not LOCAL:
        return JSONResponse({"error": "This server uses a sign-in service. Use the single sign-on button in the app."}, status_code=404)
    ip, ua = client_ip(request), request.headers.get("user-agent", "")
    try:
        body = await request.json()
        email, password, code, device = (str(body.get(k) or "") for k in ("email", "password", "code", "device"))
    except Exception:
        return JSONResponse({"error": "bad request"}, status_code=400)
    if _ip_blocked(ip):
        audit.record(ENV, "sign_in_refused", email.strip().lower()[:80], detail="too many tries from this address", device=websessions.device(ua), ip=ip)
        return JSONResponse({"error": "Too many tries. Wait a few minutes."}, status_code=429)
    user, err = await _local_attempt(email, password, code, ip, ua)
    if user is None:
        return JSONResponse({"error": err or localauth.FAILED}, status_code=401)
    hid = _settle(user)
    conn = db.server(ENV)
    try:
        made = apitokens.issue(conn, user, device, "write", ip=ip, user_agent=ua, household_id=hid)
    finally:
        conn.close()
    audit.record(ENV, "app_paired", made["email"], detail=f"{made['label']} (signed in)", device=made["label"], ip=ip,
                 alert=(f"{APP_NAME} app signed in", f"{made['name']} signed in to the app on \"{made['label']}\". "
                        "If that wasn't you, remove it on the Banks page and change your password.", "default", "iphone"))
    return _app_token_response(made)


async def api_pair(request: Request):
    """Trade a pairing code for a device token. Public (the code is the credential), same-address limited."""
    ip = client_ip(request)
    if _ip_blocked(ip):
        return JSONResponse({"error": "Too many tries. Wait a few minutes."}, status_code=429)
    try:
        body = await request.json()
        code, device = str(body.get("code") or ""), str(body.get("device") or "")
    except Exception:
        return JSONResponse({"error": "bad request"}, status_code=400)
    conn = db.server(ENV)
    try:
        made = apitokens.redeem(conn, code, device, ip=ip, user_agent=request.headers.get("user-agent", ""))
        if made and _account_gone(conn, made["sub"]):
            apitokens.revoke_all(conn, user_sub=made["sub"])  # removed since the code was made
            made = None
    finally:
        conn.close()
    if not made:
        _ip_fails.setdefault(ip, []).append(time.time())
        audit.record(ENV, "pairing_failed", detail="wrong, used or expired code", ip=ip)
        return JSONResponse({"error": "That code didn't work. Codes last 10 minutes and work once."}, status_code=400)
    audit.record(ENV, "app_paired", made["email"], detail=f"{made['label']} ({made['scope']})", device=made["label"], ip=ip,
                 alert=(f"New app paired with {APP_NAME}", f"{made['name']} paired \"{made['label']}\" ({made['scope']}). "
                        "If that wasn't you, remove it on the Banks page.", "default", "iphone"))
    return _app_token_response(made)


@login_required
async def api_tokens(request: Request):
    """This person's paired apps (and, from the browser, whether any is this one)."""
    user = current_user(request)
    conn = db.server(ENV)
    try:
        rows = apitokens.list_for(conn, user["sub"], user.get("token_hash"))
    finally:
        conn.close()
    return JSONResponse({"tokens": rows, "idle_days": apitokens.IDLE_SECONDS // 86400, "max_days": apitokens.MAX_SECONDS // 86400,
                         "pairing": APP_PAIRING, "server": PUBLIC_URL, "signin": "password" if LOCAL else "sso"})


@post_guard
async def api_tokens_revoke(request: Request):
    """Remove one of this person's paired apps ({"id": ...}), from the browser."""
    body = await request.json()
    try:
        tid = int(body.get("id"))
    except (TypeError, ValueError):
        return JSONResponse({"error": "bad id"}, status_code=400)
    user = current_user(request)
    conn = db.server(ENV)
    try:
        n = apitokens.revoke(conn, user["sub"], tid)
    finally:
        conn.close()
    if n:
        audit.record(ENV, "app_removed", user["email"], detail=f"device {tid}", ip=client_ip(request))
    return JSONResponse({"removed": n})


@post_guard
async def api_tokens_revoke_self(request: Request):
    """An app signing itself out: its own token stops working now."""
    user = current_user(request)
    if not user.get("bearer"):
        return JSONResponse({"error": "Only an app can do this."}, status_code=400)
    conn = db.server(ENV)
    try:
        n = apitokens.revoke_hash(conn, user["token_hash"])
    finally:
        conn.close()
    audit.record(ENV, "app_signed_out", user["email"], detail=user.get("label") or "", ip=client_ip(request))
    return JSONResponse({"removed": n})


# --- request size limits (security audit F5) -----------------------------------
# Every request body is capped before a handler reads it, so a big POST can't eat the container's memory.
# Limits are by path: tight where no one is signed in, generous only for file imports.
BODY_LIMIT_PUBLIC = 16 * 1024            # /api/pair, /auth/*: a code or a sign-in form
BODY_LIMIT_DEFAULT = 1024 * 1024         # signed-in JSON (rules, goals, chat, Kakeibo...)
BODY_LIMIT_IMPORT = 12 * 1024 * 1024     # a 5 MB file (MAX_FILE_BYTES) as JSON text, with escaping


def body_limit(path: str) -> int:
    if path == "/api/pair" or path.startswith("/api/app/") or path.startswith("/auth/") or path == "/csp-report":
        return BODY_LIMIT_PUBLIC
    if path.startswith("/api/import/"):
        return BODY_LIMIT_IMPORT
    return BODY_LIMIT_DEFAULT


class BodyTooLarge(BaseException):
    """Not an Exception on purpose: handlers with `except Exception` around request.json() must not swallow it."""


class DemoGuard:
    """In demo mode (demomode.py), refuse every change except editing the sample household's own data."""
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if (demomode.ON and scope["type"] == "http" and scope["method"] not in ("GET", "HEAD", "OPTIONS")
                and not demomode.allowed(scope["path"])):
            await JSONResponse({"error": demomode.MESSAGE}, status_code=403)(scope, receive, send)
            return
        await self.app(scope, receive, send)


class BodyLimit:
    """Answers 413 when a request body is bigger than its path allows: by Content-Length when sent, and by
    counting bytes as they arrive when it isn't (chunked uploads). Outermost middleware, so it runs first."""
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        limit = body_limit(scope["path"])
        try:
            declared = int(dict(scope["headers"]).get(b"content-length", b"0") or 0)
        except ValueError:
            declared = limit + 1
        started = False

        async def too_large():
            await JSONResponse({"error": "That request is too large."}, status_code=413)(scope, receive, send)

        if declared > limit:
            return await too_large()
        seen = 0

        async def counted():
            nonlocal seen
            message = await receive()
            if message["type"] == "http.request":
                seen += len(message.get("body", b""))
                if seen > limit:
                    raise BodyTooLarge()
            return message

        async def watched(message):
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        try:
            await self.app(scope, counted, watched)
        except BodyTooLarge:
            if not started:
                await too_large()


class SecurityHeaders:
    """Defaults on every response a handler didn't set itself: framing, sniffing,
    referrer, browser features, cross-origin reads; and for /api/ and /healthz
    responses, no caching and a deny-all CSP. (Pages set their own CSP in page();
    sw.js gets none, because a CSP on a worker script would govern the worker.)"""
    HEADERS = ((b"x-frame-options", b"DENY"), (b"x-content-type-options", b"nosniff"),
               (b"referrer-policy", b"same-origin"),
               (b"permissions-policy", b"accelerometer=(), camera=(), geolocation=(), gyroscope=(), "
                                       b"magnetometer=(), microphone=(), payment=(), usb=(), browsing-topics=()"),
               (b"cross-origin-resource-policy", b"same-origin"))
    # Tell browsers to use https for this site from now on (only when the app is served over https).
    HSTS = ((b"strict-transport-security", b"max-age=31536000; includeSubDomains"),) if PUBLIC_URL.startswith("https") else ()
    DATA_HEADERS = ((b"cache-control", b"no-store"),
                    (b"content-security-policy", b"default-src 'none'; frame-ancestors 'none'"))

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)

        data_path = scope["path"].startswith(("/api/", "/healthz"))

        async def send_wrapper(message):
            if message["type"] == "http.response.start":
                headers = message.setdefault("headers", [])
                have = {k.lower() for k, _ in headers}
                extra = self.HEADERS + self.HSTS + (self.DATA_HEADERS if data_path else ())
                headers.extend((k, v) for k, v in extra if k not in have)
            await send(message)
        await self.app(scope, receive, send_wrapper)


app = Starlette(
    routes=[
        Route("/", dashboard),
        Route("/banks", banks),
        Route("/setup", setup_page),
        Route("/settings", settings_page),
        Route("/api/setup", api_setup_get),
        Route("/api/setup", api_setup_save, methods=["POST"]),
        Route("/link/oauth-return", banks),
        Route("/help", help_page),
        Route("/auth/login", auth_login, methods=["GET", "POST"]),
        Route("/auth/invite", auth_invite, methods=["GET", "POST"]),
        Route("/auth/signup", auth_signup, methods=["GET", "POST"]),
        Route("/auth/app", auth_app),
        Route("/auth/app/confirm", auth_app_confirm, methods=["POST"]),
        Route("/auth/callback", auth_callback),
        Route("/auth/logout", auth_logout, methods=["GET", "POST"]),
        Route("/api/items", api_items),
        Route("/api/status", api_status),
        Route("/api/sessions", api_sessions),
        Route("/api/security-events", api_security_events),
        Route("/api/sessions/end", api_sessions_end, methods=["POST"]),
        Route("/api/me", api_me),
        Route("/api/help", api_help),
        Route("/api/dashboard", api_dashboard),
        Route("/api/devices/pair", api_devices_pair, methods=["POST"]),
        Route("/api/pair", api_pair, methods=["POST"]),
        Route("/api/app/config", api_app_config, methods=["GET"]),
        Route("/api/app/signin", api_app_signin, methods=["POST"]),
        Route("/api/app/sso-poll", api_app_sso_poll, methods=["POST"]),
        Route("/api/tokens", api_tokens),
        Route("/api/tokens/revoke", api_tokens_revoke, methods=["POST"]),
        Route("/api/tokens/revoke-self", api_tokens_revoke_self, methods=["POST"]),
        Route("/api/link_token", api_link_token, methods=["POST"]),
        Route("/api/exchange", api_exchange, methods=["POST"]),
        Route("/api/link/hosted", api_link_hosted, methods=["POST"]),
        Route("/api/link/hosted/finish", api_link_hosted_finish, methods=["POST"]),
        Route("/api/sync", api_sync, methods=["POST"]),
        Route("/api/review/run", api_review_run, methods=["POST"]),
        Route("/api/chat", api_chat, methods=["POST"]),
        Route("/api/merchant-rules", api_merchant_rules),
        Route("/api/accounts/balance", api_account_balance, methods=["POST"]),
        Route("/api/report", api_report),
        Route("/api/report.csv", api_report_csv),
        Route("/api/reports", api_reports),
        Route("/api/reports/save", api_reports_save, methods=["POST"]),
        Route("/api/reports/delete", api_reports_delete, methods=["POST"]),
        Route("/api/duplicates", api_duplicates),
        Route("/api/duplicates/merge", api_duplicates_merge, methods=["POST"]),
        Route("/api/edit-history", api_edit_history),
        Route("/api/edit-history/undo", api_edit_undo, methods=["POST"]),
        Route("/api/edit-history/redo", api_edit_redo, methods=["POST"]),
        Route("/api/merchant-rules/save", api_merchant_rule_save, methods=["POST"]),
        Route("/api/merchant-rules/delete", api_merchant_rule_delete, methods=["POST"]),
        Route("/api/merchant-rules/bulk", api_merchant_rules_bulk, methods=["POST"]),
        Route("/api/merchant-rules/bulk-delete", api_merchant_rules_bulk_delete, methods=["POST"]),
        Route("/api/categories/save", api_category_save, methods=["POST"]),
        Route("/api/import/apple-card", api_import_apple_card, methods=["POST"]),
        Route("/api/import/preview", api_import_preview, methods=["POST"]),
        Route("/api/import/commit", api_import_commit, methods=["POST"]),
        Route("/api/wallet/sync", api_wallet_sync, methods=["POST"]),
        Route("/api/wallet/remove", api_wallet_remove, methods=["POST"]),
        Route("/users", users_page),
        Route("/welcome", welcome_page),
        Route("/admin", admin_page),
        Route("/api/admin", api_admin),
        Route("/api/admin/signup", api_admin_signup, methods=["POST"]),
        Route("/api/admin/access", api_admin_access, methods=["POST"]),
        Route("/api/admin/plaid", api_admin_plaid, methods=["POST"]),
        Route("/api/admin/ai", api_admin_ai, methods=["POST"]),
        Route("/api/admin/ai/models", api_admin_ai_models, methods=["POST"]),
        Route("/api/admin/households/create", api_admin_household_create, methods=["POST"]),
        Route("/api/admin/households/rename", api_admin_household_rename, methods=["POST"]),
        Route("/api/admin/households/delete", api_admin_household_delete, methods=["POST"]),
        Route("/api/admin/invite", api_admin_invite, methods=["POST"]),
        Route("/api/admin/invite/cancel", api_admin_invite_cancel, methods=["POST"]),
        Route("/api/admin/person", api_admin_person, methods=["POST"]),
        Route("/api/households", api_households),
        Route("/api/households/switch", api_households_switch, methods=["POST"]),
        Route("/api/households/accept", api_households_accept, methods=["POST"]),
        Route("/api/households/decline", api_households_decline, methods=["POST"]),
        Route("/api/households/start", api_households_start, methods=["POST"]),
        Route("/api/households/leave", api_households_leave, methods=["POST"]),
        Route("/api/households/delete", api_households_delete, methods=["POST"]),
        Route("/api/users", api_users),
        Route("/api/users/invite", api_users_invite, methods=["POST"]),
        Route("/api/users/role", api_users_role, methods=["POST"]),
        Route("/api/users/delete", api_users_delete, methods=["POST"]),
        Route("/api/users/reset", api_users_reset, methods=["POST"]),
        Route("/api/users/cancel", api_users_cancel, methods=["POST"]),
        Route("/reminders", reminders_page),
        Route("/subscriptions", subscriptions_page),
        Route("/household", household_page),
        Route("/api/household", api_household),
        Route("/api/household/profile", api_household_profile, methods=["POST"]),
        Route("/api/household/person", api_household_person, methods=["POST"]),
        Route("/api/household/loans", api_household_loans, methods=["POST"]),
        Route("/api/household/rules", api_household_rules, methods=["POST"]),
        Route("/api/household/advice", api_household_advice, methods=["POST"]),
        Route("/api/household/advice/delete", api_household_advice_delete, methods=["POST"]),
        Route("/api/reminders", api_reminders),
        Route("/api/reminders", api_reminders_save, methods=["POST"]),
        Route("/api/reminders/bill", api_reminders_bill, methods=["POST"]),
        Route("/api/reminders/bill/remove", api_reminders_bill_remove, methods=["POST"]),
        Route("/api/reminders/channel", api_reminders_channel, methods=["POST"]),
        Route("/api/reminders/test", api_reminders_test, methods=["POST"]),
        Route("/api/audits", api_audits),
        Route("/api/audits/run", api_audit_run, methods=["POST"]),
        Route("/api/audits/{quarter}", api_audit),
        Route("/api/savings-plan", api_savings_plan),
        Route("/api/savings-plan/focus", api_savings_focus, methods=["POST"]),
        Route("/api/retirement", api_retirement),
        Route("/api/kakeibo", api_kakeibo),
        Route("/api/kakeibo/plan", api_kakeibo_plan, methods=["POST"]),
        Route("/api/kakeibo/map", api_kakeibo_map, methods=["POST"]),
        Route("/api/kakeibo/reflect", api_kakeibo_reflect, methods=["POST"]),
        Route("/api/subscriptions", api_subscriptions),
        Route("/api/subscriptions/save", api_subscriptions_save, methods=["POST"]),
        Route("/api/subscriptions/status", api_subscriptions_status, methods=["POST"]),
        Route("/api/subscriptions/reviewed", api_subscriptions_reviewed, methods=["POST"]),
        Route("/api/yearly/save", api_yearly_save, methods=["POST"]),
        Route("/api/kakeibo/raise-rule", api_raise_rule, methods=["POST"]),
        Route("/api/kakeibo/raise", api_raise_act, methods=["POST"]),
        Route("/api/yearly/delete", api_yearly_delete, methods=["POST"]),
        Route("/api/yearly/hide", api_yearly_hide, methods=["POST"]),
        Route("/api/demo", api_demo, methods=["POST"]),
        Route("/api/enablebanking", api_eb_get),
        Route("/api/enablebanking/key", api_eb_key, methods=["POST"]),
        Route("/api/enablebanking/app", api_eb_app, methods=["POST"]),
        Route("/api/enablebanking/banks", api_eb_banks),
        Route("/api/enablebanking/start", api_eb_start, methods=["POST"]),
        Route("/api/enablebanking/finish", api_eb_finish, methods=["POST"]),
        Route("/api/enablebanking/remove", api_eb_remove, methods=["POST"]),
        Route("/bank/callback", eb_return),
        Route("/api/simplefin/connect", api_simplefin_connect, methods=["POST"]),
        Route("/api/simplefin/remove", api_simplefin_remove, methods=["POST"]),
        Route("/api/items/remove", api_items_remove, methods=["POST"]),
        Route("/api/categories/delete", api_category_delete, methods=["POST"]),
        Route("/api/budgets/save", api_budget_save, methods=["POST"]),
        Route("/api/budgets/fill-preview", api_budget_fill_preview),
        Route("/api/budgets/fill", api_budget_fill, methods=["POST"]),
        Route("/api/accounts/used-by", api_account_user, methods=["POST"]),
        Route("/api/splits/save", api_split_save, methods=["POST"]),
        Route("/api/splits/delete", api_split_delete, methods=["POST"]),
        Route("/api/goals/save", api_goal_save, methods=["POST"]),
        Route("/api/goals/delete", api_goal_delete, methods=["POST"]),
        Route("/api/tidy", api_tidy),
        Route("/api/tidy/ai", api_tidy_ai, methods=["POST"]),
        Route("/api/tidy/apply", api_tidy_apply, methods=["POST"]),
        Route("/api/tidy/split", api_tidy_split, methods=["POST"]),
        Route("/api/chat/conversations", api_chat_conversations),
        Route("/api/ai-spend", api_ai_spend),
        Route("/api/chat/conversations/{cid}", api_chat_transcript),
        Route("/api/advice-feedback", api_advice_feedback, methods=["POST"]),
        Route("/csp-report", csp_report, methods=["POST"]),
        Route("/healthz", healthz),
        Route("/healthz/sync", healthz_sync),
        Route("/favicon.ico", static_file("favicon.ico", "image/x-icon")),
        Route("/apple-touch-icon.png", static_file("apple-touch-icon.png", "image/png")),
        Route("/logo.png", static_file("logo.png", "image/png")),
        Route("/ui.css", static_file("ui.css", "text/css", 300)),
        Route("/page.js", static_file("page.js", "text/javascript", 300)),
        # Installable web app (Brave/Chrome "Install"): manifest, icons, service worker. Public, like
        # the favicon, because browsers fetch the manifest without the sign-in cookie.
        Route("/manifest.webmanifest", branded_file("manifest.webmanifest", "application/manifest+json")),
        Route("/icon-192.png", static_file("icon-192.png", "image/png")),
        Route("/icon-512.png", static_file("favicon-512.png", "image/png")),
        Route("/icon-maskable-512.png", static_file("icon-maskable-512.png", "image/png")),
        Route("/sw.js", service_worker),
    ],
    middleware=[
        Middleware(BodyLimit),
        Middleware(DemoGuard),
        Middleware(SecurityHeaders),
        Middleware(BearerGate),
        Middleware(SessionMiddleware, secret_key=SESSION_SECRET, session_cookie="rexbank_session",
                   # The cookie only carries the session id; websessions enforces the real limits.
                   max_age=websessions.MAX_SECONDS, same_site="lax", https_only=PUBLIC_URL.startswith("https")),
    ],
    lifespan=lifespan,
)

if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=int(os.environ.get("LISTEN_PORT", "8000")),
                proxy_headers=False, server_header=False, log_level="warning")
