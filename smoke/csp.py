"""Smoke test: Content-Security-Policy and the other security headers (security audit F7).

  .venv/bin/python smoke/csp.py

Runs the app in-process (Starlette TestClient) with fake settings, a throwaway
data folder and a forged signed-in session; no network, no real data. Checks
every page in both CSP modes (report and enforce).
"""

import base64
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

if len(sys.argv) == 1:  # run once per mode in a fresh interpreter (the mode is read at import)
    codes = [subprocess.run([sys.executable, __file__, mode]).returncode for mode in ("report", "enforce")]
    print("\n" + ("All checks passed in both modes." if not any(codes) else "Some checks failed."))
    sys.exit(1 if any(codes) else 0)

MODE = sys.argv[1]
tmp = tempfile.mkdtemp()
os.environ.update(FIN_DATA_DIR=tmp, CSP_MODE=MODE, PUBLIC_URL="https://finances.example", SESSION_SECRET="test-secret",
                  OIDC_ISSUER="https://auth.example/", OIDC_CLIENT_ID="x", OIDC_CLIENT_SECRET="x",
                  ENABLE_SCHEDULER="0", FIN_SECRETS="env", PLAID_ENV="production")
os.environ.pop("ANTHROPIC_API_KEY", None)
sys.path.insert(0, str(ROOT))
import itsdangerous  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

import fin  # noqa: E402
import server  # noqa: E402

failures = []


def check(ok: bool, what: str) -> None:
    print(f"{'PASS' if ok else 'FAIL'} [{MODE}] {what}")
    if not ok:
        failures.append(what)


# A built dashboard with hostile data, as fin.build_dashboard would write it.
import db  # noqa: E402
import settings  # noqa: E402
import websessions  # noqa: E402
_c = db.connect("production")
settings.put(_c, setup_done=True)  # otherwise / redirects to the setup wizard
_c.close()
template = (ROOT / "dashboard.html").read_text()
(db.household_dir("production") / "dashboard-production.html").write_text(
    template.replace("/*__DATA__*/null", fin.script_json({"x": "</script><style>body{}</style><script>alert(1)</script>"})))
sid = websessions.create("production", {"sub": "u1", "email": "a@example.com", "name": "Alex"})
__import__("households").add_member(db.server("production"), "u1", 1, "owner")  # a member of the only household
__import__("households").ensure_user(db.server("production"), "u1", "a@example.com", "Alex")
__import__("households").set_admin(db.server("production"), "u1", True)   # and an admin, for the server page
cookie = itsdangerous.TimestampSigner("test-secret").sign(base64.b64encode(json.dumps({"sid": sid}).encode())).decode()
client = TestClient(server.app)  # not as a context manager: no startup jobs
client.cookies.set("rexbank_session", cookie)

STRICT = "content-security-policy" if MODE == "enforce" else "content-security-policy-report-only"


def strip_scripts(html: str) -> str:
    return re.sub(r"<script\b[^>]*>.*?</script>", "", html, flags=re.S)


nonces = {}
FRAMED = {"/banks", "/help", "/settings", "/reminders", "/household", "/users", "/admin"}
# Signing out ends the session, so that page gets its own (throwaway) one.
logout_sid = websessions.create("production", {"sub": "u2", "email": "b@example.com", "name": "Blair"})
__import__("households").add_member(db.server("production"), "u2", 1, "owner")  # a member of the only household
logout_client = TestClient(server.app)
logout_client.cookies.set("rexbank_session", itsdangerous.TimestampSigner("test-secret").sign(
    base64.b64encode(json.dumps({"sid": logout_sid}).encode())).decode())
for path, plaid in (("/", False), ("/banks", True), ("/help", False), ("/setup", False), ("/settings", False), ("/reminders", False), ("/household", False), ("/admin", False), ("/welcome", False), ("/auth/logout", False)):
    r = (logout_client if path == "/auth/logout" else client).get(path)
    policy = r.headers.get(STRICT, "")
    check(r.status_code == 200 and bool(policy), f"{path}: served with the strict policy")
    m = re.search(r"'nonce-([^']+)'", policy)
    nonce = m.group(1) if m else None
    nonces[path] = nonce
    tags = re.findall(r"<(?:script|style)\b[^>]*>", r.text)
    check(bool(nonce) and all(f'nonce="{nonce}"' in t for t in tags), f"{path}: every <script>/<style> carries this request's nonce ({len(tags)})")
    script_src = policy.split("script-src")[1].split(";")[0]
    style_src = policy.split("style-src")[1].split(";")[0]
    check("'unsafe-inline'" not in script_src and "'unsafe-eval'" not in policy and " * " not in f" {policy} ",
          f"{path}: scripts nonce-only, no unsafe-eval or wildcard")
    check(("'unsafe-inline'" in style_src) == plaid,
          f"{path}: inline styles {'allowed (Plaid Link injects a <style>)' if plaid else 'blocked'}")
    # The pages the dashboard shows in its main panel may be framed by this site and nobody else.
    ancestors = "frame-ancestors 'self'" if path in FRAMED else "frame-ancestors 'none'"
    check("default-src 'none'" in policy and ancestors in policy and "object-src 'none'" in policy
          and "base-uri 'none'" in policy, f"{path}: default-src, object-src, base-uri are 'none'; {ancestors}")
    enforced = r.headers.get("content-security-policy", "")
    check(ancestors in enforced and "object-src 'none'" in enforced, f"{path}: framing/plugin rules enforced")
    check(r.headers.get("x-frame-options") == ("SAMEORIGIN" if path in FRAMED else "DENY"), f"{path}: X-Frame-Options matches")
    if path == "/":
        check("frame-src 'self'" in policy, "/: the dashboard may frame its own pages (and only those)")
    elif not plaid:
        check("frame-src 'none'" in policy, f"{path}: frames nothing")
    markup = strip_scripts(r.text)
    check(not re.search(r"<[^<>]+\sstyle=\"", markup), f"{path}: no style= attributes in markup")
    check(not re.search(r"<[^<>]+\son[a-z]+=", markup, re.I), f"{path}: no inline on*= handlers in markup")
    if plaid:
        check("https://cdn.plaid.com" in policy.split("script-src")[1].split(";")[0]
              and "frame-src https://cdn.plaid.com" in policy and "https://production.plaid.com" in policy,
              f"{path}: Plaid allowed for script, frame and API calls")
        check(r.headers.get("cross-origin-opener-policy") == "same-origin-allow-popups", f"{path}: COOP allows Plaid's pop-up")
    else:
        check("plaid" not in policy and "require-trusted-types-for 'script'" in policy
              and "trusted-types rexbank-html rexbank-sw" in policy, f"{path}: no Plaid, Trusted Types required")
        check(r.headers.get("cross-origin-opener-policy") == "same-origin", f"{path}: COOP same-origin")
    check("camera=()" in r.headers.get("permissions-policy", "") and r.headers.get("cross-origin-resource-policy") == "same-origin",
          f"{path}: Permissions-Policy and CORP set")
check(len(set(nonces.values())) == len(nonces) and client.get("/").headers.get(STRICT) != client.get("/").headers.get(STRICT),
      "a new nonce on every request")
for f in ("dashboard.html", "banks.html", "help.html"):
    js = "".join(re.findall(r"<script>(.*?)</script>", (ROOT / f).read_text(), re.S))
    check(not re.search(r"setAttribute\(\s*['\"]style|\.innerHTML\s*=(?!\s*HTML_POLICY)|insertAdjacentHTML|outerHTML\s*=", js),
          f"{f}: scripts set styles via CSSOM and HTML only via setHTML")
dash = client.get("/").text
check("<script>alert(1)" not in dash and "\\u003c/script>" in dash, "hostile data stays escaped and unstamped")

anon = TestClient(server.app)
r = anon.get("/api/items")
check(r.status_code == 401 and "default-src 'none'" in r.headers.get("content-security-policy", "")
      and r.headers.get("cache-control") == "no-store", "API responses: deny-all CSP and no-store")
check("content-security-policy" not in anon.get("/sw.js").headers, "sw.js has no CSP (it would govern the worker)")
rep = {"csp-report": {"violated-directive": "script-src", "blocked-uri": "https://evil.example/x.js?token=secret",
                      "document-uri": "https://finances.example/"}}
check(anon.post("/csp-report", json=rep).status_code == 204, "/csp-report accepts a report without signing in")
check(anon.post("/csp-report", content=b"x" * 20000).status_code == 413, "/csp-report rejects oversized bodies")
check(anon.post("/csp-report", content=b"not json").status_code == 204, "/csp-report ignores junk")
check(server.CSP_MODE == MODE, "CSP_MODE read from the environment")

shutil.rmtree(tmp, ignore_errors=True)
sys.exit(1 if failures else 0)
