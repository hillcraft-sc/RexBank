"""Notifications: ntfy when configured (the server), else macOS Notification Center.

Messages never include dollar amounts or account numbers.

Where a message goes: a household's own ntfy topic when it has set one (Reminders page), else the server's
NTFY_URL, NTFY_TOPIC and NTFY_TOKEN (access token with write access to the topic), but those carry a household's
messages only on an install with one household: on a shared server a household's alerts never reach the server's
topic or another household's. Messages that belong to no household (sign-ins, server problems) use the server's.
Tapping a notification opens the dashboard (DASHBOARD_URL, else an https PUBLIC_URL).

A household's topic is set by its owner, so the address is checked (https, and only public addresses unless an
admin set it) and redirects are never followed: the server must not be made to call into its own network.
"""

import ipaddress
import os
import socket
import subprocess
import sys
import urllib.parse
import urllib.request

ENV = os.environ.get("PLAID_ENV", "production")


class ChannelError(ValueError):
    pass


def _token_key() -> str:
    import db
    return "ntfy:" + db.folder_name(ENV, db.household_id(ENV))


def check_url(url: str, private_ok: bool = False) -> str:
    """A household's ntfy server address, cleaned; ChannelError if it isn't one the server should call."""
    url = (url or "").strip().rstrip("/")
    p = urllib.parse.urlsplit(url)
    if p.scheme != "https" and not (private_ok and p.scheme == "http"):
        raise ChannelError("Use the ntfy server's https:// address (for example https://ntfy.sh).")
    if not p.hostname or p.username or p.password or p.query or p.fragment:
        raise ChannelError("Enter just the server's address, like https://ntfy.sh.")
    if not private_ok:
        try:
            addrs = {ai[4][0] for ai in socket.getaddrinfo(p.hostname, p.port or 443, proto=socket.IPPROTO_TCP)}
        except OSError:
            raise ChannelError("That server's name doesn't resolve.") from None
        if not addrs or not all(ipaddress.ip_address(a.split("%")[0]).is_global for a in addrs):
            raise ChannelError("That address is on a private network. Ask the person who runs this server to set it up.")
    return url


def check_topic(topic: str) -> str:
    topic = (topic or "").strip()
    if not topic or len(topic) > 64 or not all(c.isalnum() or c in "-_" for c in topic):
        raise ChannelError("A topic is letters, numbers, - and _ (up to 64).")
    return topic


def household_channel(conn) -> dict | None:
    """This household's own ntfy topic: {url, topic, token, private_ok}, or None."""
    import secretstore
    import settings
    own = settings.get(conn, "ntfy") or {}
    if not (own.get("url") and own.get("topic")):
        return None
    try:
        token = secretstore.get_token(ENV, _token_key())
    except (Exception, SystemExit):   # noqa: BLE001  (a token that can't be read: send without it, ntfy will refuse if needed)
        token = None
    return {"url": own["url"], "topic": own["topic"], "token": token, "private_ok": bool(own.get("private_ok"))}


def save_channel(conn, url: str, topic: str, token: str | None, private_ok: bool) -> None:
    import secretstore
    import settings
    settings.put(conn, ntfy={"url": check_url(url, private_ok), "topic": check_topic(topic), "private_ok": private_ok})
    if token:
        try:
            secretstore.put_token(ENV, _token_key(), token.strip(), conn)
        except SystemExit:   # no TOKEN_ENCRYPTION_KEY on this server
            raise ChannelError("This server can't keep access tokens yet (TOKEN_ENCRYPTION_KEY isn't set). "
                               "Use a topic without one, or ask the person who runs it.") from None
    elif token is not None:   # "" clears it
        secretstore.delete_token(ENV, _token_key())


def clear_channel(conn) -> None:
    import secretstore
    with conn:
        conn.execute("DELETE FROM settings WHERE key = 'ntfy'")
    secretstore.delete_token(ENV, _token_key())


def _server_channel() -> dict | None:
    url, topic = os.environ.get("NTFY_URL"), os.environ.get("NTFY_TOPIC")
    return {"url": url, "topic": topic, "token": os.environ.get("NTFY_TOKEN"), "private_ok": True} if url and topic else None


def target() -> tuple[dict | None, str]:
    """Where a message sent now goes: (channel or None, "household" | "server" | "none")."""
    try:
        import db
        hid = db.current_household()
    except Exception:   # noqa: BLE001
        hid = None
    if hid is not None:
        import db
        import households
        conn = db.connect(ENV)
        try:
            own = household_channel(conn)
        finally:
            conn.close()
        if own:
            return own, "household"
        if len(households.ids(ENV)) > 1:
            return None, "none"
    server = _server_channel()
    return (server, "server") if server else (None, "none")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def dashboard_url() -> str:
    """Where tapping an alert takes you: DASHBOARD_URL, else PUBLIC_URL when it's an https address (a phone can't
    open the server's localhost). Empty: alerts open nothing."""
    url = os.environ.get("DASHBOARD_URL") or ""
    if not url and (os.environ.get("PUBLIC_URL") or "").startswith("https://"):
        url = os.environ["PUBLIC_URL"]
    return url.rstrip("/")


def _post(ch: dict, title: str, message: str, priority: str, tags: str, click: str | None) -> None:
    # A named User-Agent: Cloudflare's browser-integrity check blocks Python's default one.
    headers = {"Title": title, "Priority": priority, "User-Agent": "rexbank/1.0 (+ntfy)"}
    if tags:
        headers["Tags"] = tags
    if ch.get("token"):
        headers["Authorization"] = f"Bearer {ch['token']}"
    if click or dashboard_url():
        headers["Click"] = click or dashboard_url()
    url = ch["url"] if ch.get("private_ok") else check_url(ch["url"])   # checked again: names can change what they point to
    req = urllib.request.Request(f"{url.rstrip('/')}/{ch['topic']}", data=message.encode(), headers=headers, method="POST")
    urllib.request.build_opener(_NoRedirect).open(req, timeout=10).close()


def send(title: str, message: str, priority: str = "default", tags: str = "", click: str | None = None) -> None:
    ch, kind = target()
    if ch:
        try:
            _post(ch, title, message, priority, tags, click)
        except (OSError, ChannelError) as e:
            print(f"ntfy notification failed ({kind}): {e}", file=sys.stderr, flush=True)
        return
    if kind == "none" and os.environ.get("NTFY_URL"):   # a shared server, and this household has no topic of its own
        print(f"[notify] not sent (this household has no notifications set up): {title}", flush=True)
        return
    if sys.platform == "darwin":
        safe = lambda s: s.replace("\\", "").replace('"', "'")
        subprocess.run(["osascript", "-e",
                        f'display notification "{safe(message)}" with title "{safe(title)}"'],
                       capture_output=True)
        return
    print(f"[notify] {title}: {message}")
