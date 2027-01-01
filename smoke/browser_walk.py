"""A real browser walks the app: every page and dashboard tab loads without script or CSP errors or broken text,
nothing sticks out sideways on a phone, the skip link is first, and the offline copy works with a real service
worker. Needs a Chromium-based browser (Chrome, Chromium, Edge, Brave) and Node 22+; skipped when absent, but on CI
(CI=true) a missing browser is a failure.   .venv/bin/python smoke/browser_walk.py"""
import base64
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CANDIDATES = [os.environ.get("BROWSER_PATH"), "google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "microsoft-edge",
              "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome", "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser",
              "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge", "/Applications/Chromium.app/Contents/MacOS/Chromium"]
browser = next((p for p in (shutil.which(c) or (c if c and os.path.exists(c) else None) for c in CANDIDATES if c) if p), None)
node = shutil.which("node")


def skip(why):
    if os.environ.get("CI"):
        print(f"FAIL {why} (it is required on CI)")
        sys.exit(1)
    print(f"All checks passed (skipped: {why})")
    sys.exit(0)


if not node:
    skip("node is not installed")
if not browser:
    skip("no Chromium-based browser found (set BROWSER_PATH)")

sock = socket.socket()
sock.bind(("127.0.0.1", 0))
port = sock.getsockname()[1]
sock.close()
data = Path(tempfile.mkdtemp())
env = {**os.environ, "FIN_DATA_DIR": str(data), "PUBLIC_URL": f"http://127.0.0.1:{port}", "SESSION_SECRET": "walk-secret", "AUTH_MODE": "local",
       "ENABLE_SCHEDULER": "0", "FIN_SECRETS": "env", "PLAID_ENV": "production", "APP_NAME": "RexBank"}
env.pop("ANTHROPIC_API_KEY", None)
os.environ.update(env)
sys.path.insert(0, str(ROOT))
import db  # noqa: E402
import fin  # noqa: E402
import localauth  # noqa: E402
import websessions  # noqa: E402
from sources import demo  # noqa: E402

conn = db.connect("production")
sconn = db.server("production")  # accounts, sessions and app tokens live in the server database
demo.seed(conn)
if os.environ.get("WALK_SEED"):   # extra made-up data for pictures (WALK_SEED=file.py, run with `conn` in scope)
    exec(compile(Path(os.environ["WALK_SEED"]).read_text(), "WALK_SEED", "exec"), {"conn": conn})
conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('setup_done', 'true')")
conn.commit(); sconn.commit()
code = localauth.bootstrap_code(sconn)
user, _ = localauth.redeem(sconn, code, "ann@example.com", "Ann", "correct horse battery staple",
                           localauth.totp(localauth.invite_secret(code), int(time.time() // 30)))
__import__("households").accept_invite("production", sconn, user["sub"], user["email"], user["name"], user["invite"])
sid = websessions.create("production", {"sub": f"local:{user['id']}", "email": user["email"], "name": user["name"]}, "walk", "127.0.0.1",
                         household_id=1)
fin.build_dashboard("production")
import households  # noqa: E402
second = households.create("production", "Beach house", owner_sub=f"local:{user['id']}")   # Ann is in two households
with db.use_household(second):
    c2 = db.connect("production")
    demo.seed(c2)
    c2.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('setup_done', 'true')")
    c2.commit()
    c2.close()
    fin.build_dashboard("production")
from itsdangerous import TimestampSigner  # noqa: E402
cookie = TimestampSigner("walk-secret").sign(base64.b64encode(json.dumps({"sid": sid}).encode())).decode()

server = subprocess.Popen([sys.executable, "-c", "import sys; sys.path.insert(0, %r); import server, uvicorn; "
                           "uvicorn.run(server.app, host='127.0.0.1', port=%d, log_level='warning', proxy_headers=False)" % (str(ROOT), port)],
                          env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
failed = 0
try:
    for _ in range(60):
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.5).close()
            break
        except OSError:
            time.sleep(0.25)
    # Its own process group, so a run that goes over the limit is stopped together with its browser (a killed
    # script would otherwise leave the browser running). The walk takes about a minute; the limit is generous.
    walk = subprocess.Popen([node, str(ROOT / "smoke/browser/walk.js"), browser, str(port), cookie, str(server.pid)],
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, cwd=ROOT / "smoke/browser", start_new_session=True)
    try:
        out, err = walk.communicate(timeout=300)
    except subprocess.TimeoutExpired:
        os.killpg(walk.pid, signal.SIGTERM)
        out, err = walk.communicate()
        done = [ln for ln in out.splitlines() if ln.startswith("{")]
        print(f"FAIL the walk went past 5 minutes; the last step that finished: {done[-1][:200] if done else 'none'}")
        failed += 1
    results = []
    for line in out.splitlines():
        try:
            results.append(json.loads(line))
        except ValueError:
            pass
    for x in results:
        print(("PASS " if x["ok"] else "FAIL ") + x["name"] + ("" if x["ok"] or not x["detail"] else f"  [{x['detail']}]"))
        failed += 0 if x["ok"] else 1
    if len(results) < 40:
        print(f"FAIL the walk produced only {len(results)} results; stderr: {err.strip()[-300:]}")
        failed += 1
finally:
    if server.poll() is None:
        server.terminate()
        try:
            server.wait(5)
        except subprocess.TimeoutExpired:
            server.kill()
print("All checks passed." if not failed else f"{failed} FAILED")
sys.exit(1 if failed else 0)
