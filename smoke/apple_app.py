"""The iPhone app (in a new simulator) and the Mac app against a real server: a wrong password is explained, the
right email, password and authenticator code sign in, the sign-in survives quitting and reopening (it is kept in the
Keychain), every screen shows real data, and signing out removes the device on the server. Slow (a few minutes),
macOS with Xcode only, so it runs only when APPLE_UI_TESTS=1.
    APPLE_UI_TESTS=1 .venv/bin/python smoke/apple_app.py        (screenshots: SHOTS_DIR=/some/folder)
    APPLE_UI_PLATFORMS=mac (or ios; default both)
The Mac run drives the real app on this Mac's screen, so the first time macOS asks to let the test runner control
the computer (System Settings > Privacy & Security > Accessibility). A test run uses its own Keychain entry and
settings, so a copy of the app you really use on this Mac stays signed in."""
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if os.environ.get("APPLE_UI_TESTS") != "1" or not shutil.which("xcodebuild") or not shutil.which("xcodegen"):
    print("All checks passed (skipped: set APPLE_UI_TESTS=1 on a Mac with Xcode and xcodegen)")
    sys.exit(0)

sock = socket.socket()
sock.bind(("127.0.0.1", 0))
port = sock.getsockname()[1]
sock.close()
data = Path(tempfile.mkdtemp())
env = {**os.environ, "FIN_DATA_DIR": str(data), "PUBLIC_URL": f"http://127.0.0.1:{port}", "SESSION_SECRET": "app-secret",
       "AUTH_MODE": "local", "ENABLE_SCHEDULER": "0", "FIN_SECRETS": "env", "PLAID_ENV": "production", "APP_NAME": "RexBank"}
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
if os.environ.get("STORE_SHOTS") == "1":   # goals and budgets in use, for the store pictures
    import demomode
    demomode._showcase(conn)
conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('setup_done', 'true')")
conn.commit(); sconn.commit()
boot = localauth.bootstrap_code(sconn)
secret = localauth.invite_secret(boot)
PASSWORD = "correct horse battery staple"
ann, _ = localauth.redeem(sconn, boot, "ann@example.com", "Ann", PASSWORD, localauth.totp(secret, int(time.time() // 30)))
__import__("households").accept_invite("production", sconn, ann["sub"], ann["email"], ann["name"], ann["invite"])
fin.build_dashboard("production")
__import__("households").create("production", "Beach house", owner_sub=ann["sub"])  # a second, empty one to switch to
conn.close()
time.sleep(30 - time.time() % 30 + 1)  # the code that created the account can't be used again

run = lambda *a, **k: subprocess.run(a, capture_output=True, text=True, **k)  # noqa: E731
server = subprocess.Popen([sys.executable, "-c", "import sys; sys.path.insert(0, %r); import server, uvicorn; "
                           "uvicorn.run(server.app, host='127.0.0.1', port=%d, log_level='warning', proxy_headers=False)" % (str(ROOT), port)],
                          env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
device = None
status = 1
try:
    for _ in range(60):
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.5).close()
            break
        except OSError:
            time.sleep(0.25)
    app_dir = ROOT / "apple/RexBank"
    gen = run("xcodegen", "generate", cwd=app_dir)
    assert gen.returncode == 0, gen.stderr
    STORE = os.environ.get("STORE_SHOTS") == "1"   # App Store pictures only (smoke/store_shots.py names them)
    platforms = [x.strip() for x in os.environ.get("APPLE_UI_PLATFORMS", "ios,mac").split(",") if x.strip()]
    shots = Path(os.environ.get("SHOTS_DIR") or tempfile.mkdtemp())
    passed = True
    for plat in platforms:
        if plat in ("ios", "ipad"):
            # A brand-new simulator, so no earlier pairing or Keychain item is there.
            runtimes = json.loads(run("xcrun", "simctl", "list", "-j", "runtimes", "available").stdout)["runtimes"]
            # the newest general iOS (a runtime made for one model, like iOS-27-2-iPhone19-4, can't run other phones)
            ios = [r for r in runtimes if r["platform"] == "iOS" and re.search(r"iOS-\d+-\d+$", r["identifier"])][-1]["identifier"]
            types = json.loads(run("xcrun", "simctl", "list", "-j", "devicetypes").stdout)["devicetypes"]
            if plat == "ipad":   # the sidebar layout: a full-size iPad (a regular-width window)
                phone = next(t["identifier"] for t in types if "iPad Pro" in t["name"] and "13" in t["name"])
            else:
                phone = next(t["identifier"] for t in types if "iPhone" in t["name"] and "Pro" in t["name"] and "Max" not in t["name"])
            made = run("xcrun", "simctl", "create", "RexBank UI test", phone, ios).stdout
            device = re.search(r"[0-9A-F]{8}-[0-9A-F]{4}-[0-9A-F]{4}-[0-9A-F]{4}-[0-9A-F]{12}", made).group(0)  # newer simctl adds a line
            dest = f"id={device}"
        else:
            dest = "platform=macOS"  # the test launches use their own Keychain entry and settings (AppModel.forLaunch)
        (shots / plat).mkdir(parents=True, exist_ok=True)
        bundle = shots / plat / "result.xcresult"
        shutil.rmtree(bundle, ignore_errors=True)
        # The picture run signs in and never out, so it must not run with the real test.
        only = [("-only-testing:" if STORE else "-skip-testing:") + "RexBankUITests/SignInAndBrowseUITests/testStoreScreenshots"]
        if STORE and device:   # a tidy status bar, as in Apple's own pictures
            run("xcrun", "simctl", "boot", device)
            run("xcrun", "simctl", "status_bar", device, "override", "--time", "9:41", "--batteryState", "charged",
                "--batteryLevel", "100", "--cellularBars", "4", "--wifiBars", "3", "--operatorName", "")
        r = run("xcodebuild", "test", "-project", "RexBank.xcodeproj", "-scheme", "RexBank", "-destination", dest, *only,
                "-resultBundlePath", str(bundle), "CODE_SIGN_IDENTITY=-", cwd=app_dir, timeout=1500,
                env={**os.environ, "TEST_RUNNER_REXBANK_URL": f"http://127.0.0.1:{port}", "TEST_RUNNER_REXBANK_EMAIL": "ann@example.com",
                     "TEST_RUNNER_REXBANK_PASSWORD": PASSWORD, "TEST_RUNNER_REXBANK_TOTP_SECRET": secret,
                     "TEST_RUNNER_REXBANK_SHOTS": str(shots / plat)})
        out = r.stdout + r.stderr
        (shots / plat / "xcodebuild.log").write_text(out)  # the whole run, including what was on screen when a step failed
        # The screenshots, from the result bundle (on a Mac the test runner may not write files itself).
        run("xcrun", "xcresulttool", "export", "attachments", "--path", str(bundle), "--output-path", str(shots / plat))
        ok = "** TEST SUCCEEDED **" in out
        if STORE:
            name_out = {"ios": "iphone", "ipad": "ipad", "mac": "mac"}[plat]
            final = shots / "store" / name_out
            final.mkdir(parents=True, exist_ok=True)
            for group in json.loads((shots / plat / "manifest.json").read_text()):
                for att in group.get("attachments", []):
                    m = re.match(r"(store-\d+-[a-z-]+)_", att["suggestedHumanReadableName"])
                    if m:
                        shutil.copy(shots / plat / att["exportedFileName"], final / (m.group(1) + ".png"))
        passed = passed and ok
        name = {"ios": "iPhone", "ipad": "iPad"}.get(plat, "Mac")
        print(("PASS " if ok else "FAIL ") + f"{name}: the app signs in, stays signed in when reopened, shows every screen with real data, and signs out")
        if not ok:
            print("\n".join(l for l in out.splitlines() if "error:" in l or "failed" in l.lower())[-2500:])
        if device:
            run("xcrun", "simctl", "shutdown", device)
            run("xcrun", "simctl", "delete", device)
            device = None
        time.sleep(30 - time.time() % 30 + 1)  # a sign-in code can't be used twice: the next run gets a fresh one
    c = db.server("production")
    left = c.execute("SELECT COUNT(*) FROM api_tokens").fetchone()[0]
    events = [x[0] for x in c.execute("SELECT kind FROM security_events ORDER BY id")]
    c.close()
    ok_server = left == 0 and events.count("app_paired") == len(platforms) and events.count("app_signed_out") == len(platforms)
    print(("PASS " if ok_server else "FAIL ") + f"the server saw each sign-in and sign-out (tokens left: {left})")
    if passed:
        print(f"screenshots: {shots}")
    if passed and ok_server:
        status = 0
        print("All checks passed.")
finally:
    server.terminate()
    try:
        server.wait(5)
    except subprocess.TimeoutExpired:
        server.kill()
    if device:
        run("xcrun", "simctl", "shutdown", device)
        run("xcrun", "simctl", "delete", device)
sys.exit(status)
