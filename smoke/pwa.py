"""The installable app: manifest, icons, service worker (offline copy), and the page's
accessibility basics.   .venv/bin/python smoke/pwa.py
Needs node for the service-worker run; without it that part is skipped."""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
os.environ.update(FIN_DATA_DIR=tempfile.mkdtemp(), PUBLIC_URL="https://finances.example", SESSION_SECRET="test-secret",
                  OIDC_ISSUER="https://auth.example/", OIDC_CLIENT_ID="x", OIDC_CLIENT_SECRET="x",
                  ENABLE_SCHEDULER="0", FIN_SECRETS="env", PLAID_ENV="production")
os.environ.pop("ANTHROPIC_API_KEY", None)
sys.path.insert(0, str(ROOT))

failed = 0


def check(ok, name):
    global failed
    print(("PASS " if ok else "FAIL ") + name)
    failed += 0 if ok else 1


# --- manifest and icons ---
m = json.loads((ROOT / "static/manifest.webmanifest").read_text())
check(m["display"] == "standalone" and m["start_url"] == "/" and m["id"] == "/", "manifest installs as a standalone app")
sizes = {i["sizes"] for i in m["icons"]}
check({"192x192", "512x512"} <= sizes and any(i["purpose"] == "maskable" for i in m["icons"]), "manifest has 192, 512 and maskable icons")

from starlette.testclient import TestClient  # noqa: E402
import server  # noqa: E402

c = TestClient(server.app, follow_redirects=False)
for i in m["icons"]:
    r = c.get(i["src"])
    check(r.status_code == 200 and r.headers["content-type"] == "image/png", f"{i['src']} is served without sign-in")
r = c.get("/manifest.webmanifest")
check(r.status_code == 200 and "{{" not in r.text, "the manifest is served with the app name filled in")
for sc in m["shortcuts"]:
    check(sc["url"].startswith("/"), f"shortcut {sc['name']} stays on this site")

# --- service worker ---
r = c.get("/sw.js")
check(r.status_code == 200 and "{{" not in r.text and r.headers["cache-control"] == "no-cache", "sw.js is served fresh with the name filled in")
check("content-security-policy" not in {k.lower() for k in r.headers}, "sw.js carries no page CSP")
if shutil.which("node"):
    with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False) as f:
        f.write(r.text)
    out = subprocess.run(["node", str(ROOT / "smoke/pwa_sw_test.js"), f.name], capture_output=True, text=True)
    print(out.stdout, end="")
    check(out.returncode == 0, "the service worker keeps, serves and deletes the offline copy as designed")
else:
    print("node not found: service-worker run skipped")

# --- page basics ---
html = (ROOT / "dashboard.html").read_text()
check('id="skip"' in html and 'id="main"' in html, "the page has a skip link and a focusable main")
check("prefers-reduced-motion" in html, "the page respects reduced motion")
check("forced-colors" in html, "the page has a forced-colors rule")
check("beforeinstallprompt" in html and "offline-copy" in html, "the page offers install and the offline copy")
check(not re.search(r"<[a-z]+[^>]* style=", html), "no inline style attributes")

print("All checks passed." if not failed else f"{failed} check(s) failed.")
sys.exit(1 if failed else 0)
