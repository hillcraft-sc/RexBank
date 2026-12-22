"""Mac App Store pictures: runs the Debug Mac app against a throwaway demo server (DEMO_MODE) and takes a picture of
its window, one screen at a time, at 2880x1800 (a 1440x900 window on a Retina screen).
    .venv/bin/python smoke/mac_store_shots.py <output folder>
Needs a Mac with Xcode and xcodegen; the window opens on this Mac's screen for a few seconds per picture, and only that
window is captured."""
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
out = Path(sys.argv[1]).resolve()
out.mkdir(parents=True, exist_ok=True)
work = Path(tempfile.mkdtemp())
SCREENS = [("today", "Today"), ("month-plan", "Month plan"), ("goals", "Goals"), ("spending", "Spending"),
           ("transactions", "Transactions"), ("cash-flow", "Cash flow"), ("advisor", "Advisor")]

sock = socket.socket(); sock.bind(("127.0.0.1", 0)); port = sock.getsockname()[1]; sock.close()
env = {**os.environ, "FIN_DATA_DIR": str(work / "data"), "PUBLIC_URL": f"http://127.0.0.1:{port}", "SESSION_SECRET": "x",
       "AUTH_MODE": "local", "ENABLE_SCHEDULER": "0", "FIN_SECRETS": "env", "PLAID_ENV": "production", "APP_NAME": "RexBank",
       "DEMO_MODE": "1", "LISTEN_PORT": str(port)}
env.pop("ANTHROPIC_API_KEY", None)
awake = subprocess.Popen(["caffeinate", "-dimsu"])   # a sleeping display can't be captured
server = subprocess.Popen([sys.executable, str(ROOT / "server.py")], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
try:
    for _ in range(120):
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.5).close(); break
        except OSError:
            time.sleep(0.5)
    time.sleep(3)
    app_dir = ROOT / "apple/RexBank"
    dd = work / "dd"
    local = app_dir / "Local.xcconfig"
    held = work / "Local.xcconfig"
    if local.exists():   # the store pictures need no signing: a team's entitlements would need a certificate
        shutil.move(local, held)
    try:
        b = subprocess.run(["xcodebuild", "-scheme", "RexBank", "-destination", "platform=macOS", "CODE_SIGNING_ALLOWED=NO",
                            "-derivedDataPath", str(dd), "build"], cwd=app_dir, capture_output=True, text=True)
    finally:
        if held.exists():
            shutil.move(held, local)
    app = dd / "Build/Products/Debug/RexBank.app"
    assert app.exists(), b.stdout[-2000:]
    helper = work / "w.swift"
    helper.write_text('''import CoreGraphics
import Foundation
let pid = Int32(CommandLine.arguments[1])!
let list = CGWindowListCopyWindowInfo([.optionOnScreenOnly], kCGNullWindowID) as! [[String: Any]]
var best: (Int, Double) = (0, 0)
for w in list where (w[kCGWindowOwnerPID as String] as? Int32) == pid {
    let b = w[kCGWindowBounds as String] as! [String: Double]
    let area = b["Width"]! * b["Height"]!
    if area > best.1 { best = (w[kCGWindowNumber as String] as! Int, area) }
}
print(best.0)
''')
    for i, (name, section) in enumerate(SCREENS, 1):
        subprocess.run(["pkill", "-x", "RexBank"]); time.sleep(1)
        flags = ["--env", "REXBANK_UI_TEST=1", "--env", f"REXBANK_UI_TEST_SIGNIN=http://127.0.0.1:{port}|demo@example.com|demo",
                 "--env", "REXBANK_WINDOW=1440x900", "--env", f"REXBANK_START_SECTION={section}"]
        if i == 1:
            flags += ["--env", "REXBANK_UI_TEST_FRESH=1"]
        subprocess.run(["open", "-n", "-F", str(app), *flags], check=True)
        time.sleep(9)   # sign in, load, draw the charts
        pid = subprocess.run(["pgrep", "-nx", "RexBank"], capture_output=True, text=True).stdout.strip()
        wid = subprocess.run(["swift", str(helper), pid], capture_output=True, text=True).stdout.strip()
        assert wid and wid != "0", "no window"
        f = out / f"store-{i}-{name}.png"
        subprocess.run(["screencapture", "-l", wid, "-o", "-x", str(f)], check=True)   # that window only, no shadow
        print(f.name)
finally:
    subprocess.run(["pkill", "-x", "RexBank"])
    server.terminate()
    awake.terminate()
    shutil.rmtree(work, ignore_errors=True)
