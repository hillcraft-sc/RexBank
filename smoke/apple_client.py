"""The Swift client library (apple/RexBankKit) against a real server: pairs with a real code, reads and decodes the
real dashboard, is refused what apps may not reach, and signs out, for both ways in (email, password and authenticator
code; or a pairing code). Also runs the library's own unit tests.
Needs a Mac with a Swift toolchain (Xcode or the command-line tools); skipped elsewhere (CI runs the library's
tests on a macOS runner instead), a failure if REQUIRE_SWIFT is set and there is none.   .venv/bin/python smoke/apple_client.py"""
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
swift = shutil.which("swift") if sys.platform == "darwin" else None  # the library uses Apple's Keychain: Macs only
if not swift:
    if os.environ.get("REQUIRE_SWIFT"):
        print("FAIL swift is not installed (required here)")
        sys.exit(1)
    print("All checks passed (skipped: no Swift toolchain)")
    sys.exit(0)

sock = socket.socket()
sock.bind(("127.0.0.1", 0))
port = sock.getsockname()[1]
sock.close()
data = Path(tempfile.mkdtemp())
env = {**os.environ, "FIN_DATA_DIR": str(data), "PUBLIC_URL": f"http://127.0.0.1:{port}", "SESSION_SECRET": "apple-secret",
       "AUTH_MODE": "local", "APP_PAIRING": "1", "ENABLE_SCHEDULER": "0", "FIN_SECRETS": "env", "PLAID_ENV": "production", "APP_NAME": "RexBank"}
env.pop("ANTHROPIC_API_KEY", None)
sys.path.insert(0, str(ROOT / "smoke/helpers"))
env.update(__import__("fake_ai").start())
os.environ.update(env)
sys.path.insert(0, str(ROOT))
import apitokens  # noqa: E402
import db  # noqa: E402
import fin  # noqa: E402
import localauth  # noqa: E402
from sources import demo  # noqa: E402

conn = db.connect("production")
sconn = db.server("production")  # accounts, sessions and app tokens live in the server database
demo.seed(conn)
conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('setup_done', 'true')")
conn.commit(); sconn.commit()
boot = localauth.bootstrap_code(sconn)
secret = localauth.invite_secret(boot)
PASSWORD = "correct horse battery staple"
user, _ = localauth.redeem(sconn, boot, "ann@example.com", "Ann", PASSWORD, localauth.totp(secret, int(time.time() // 30)))
__import__("households").accept_invite("production", sconn, user["sub"], user["email"], user["name"], user["invite"])
code = apitokens.create_pairing(sconn, {"sub": f"local:{user['id']}", "email": user["email"], "name": user["name"]}, "write")["code"]
fin.build_dashboard("production")
conn.close()
time.sleep(30 - time.time() % 30 + 1)  # the code used to create the account can't be used again, so wait for the next 30 seconds

server = subprocess.Popen([sys.executable, "-c", "import sys; sys.path.insert(0, %r); import server, uvicorn; "
                           "uvicorn.run(server.app, host='127.0.0.1', port=%d, log_level='warning', proxy_headers=False)" % (str(ROOT), port)],
                          env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
code_status = 1
try:
    for _ in range(60):
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.5).close()
            break
        except OSError:
            time.sleep(0.25)
    r = subprocess.run([swift, "test", "--package-path", str(ROOT / "apple/RexBankKit")], capture_output=True, text=True, timeout=900,
                       env={**os.environ, "REXBANK_URL": f"http://127.0.0.1:{port}", "REXBANK_CODE": code, "REXBANK_EMAIL": "ann@example.com",
                                                        "REXBANK_PASSWORD": PASSWORD, "REXBANK_TOTP_SECRET": secret})
    out = r.stdout + r.stderr
    ran_live = all(f"{t}() passed" in out for t in ("signInWithEmailPasswordAndAuthenticatorCode", "pairWithACodeThatWorksOnce", "theServerSaysHowToSignIn"))
    for line in out.splitlines():
        if line.startswith(("✔ Test ", "✘ ", "✘ Test")) and "Suite" not in line or "error:" in line:
            print(("PASS " if line.startswith("✔") else "FAIL ") + line.lstrip("✔✘ ").split(" after ")[0])
    if r.returncode != 0 or not ran_live:
        print("FAIL swift tests did not all pass" if r.returncode else "FAIL the live-server test did not run")
        print(out[-1500:])
    else:
        code_status = 0
        print("All checks passed.")
finally:
    server.terminate()
    try:
        server.wait(5)
    except subprocess.TimeoutExpired:
        server.kill()
sys.exit(code_status)
