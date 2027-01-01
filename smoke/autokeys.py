"""A new install makes its own SESSION_SECRET and TOKEN_ENCRYPTION_KEY (autokeys.py): once, kept private in
data/keys.json, reused on every start, never over a value set in the environment, and never handed to the review
agent."""
import json
import os
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
failures = []


def check(ok, what):
    print(("PASS " if ok else "FAIL ") + what)
    if not ok:
        failures.append(what)


data = Path(tempfile.mkdtemp())
os.environ["FIN_DATA_DIR"] = str(data)
for k in ("SESSION_SECRET", "TOKEN_ENCRYPTION_KEY", "AUTO_KEYS"):
    os.environ.pop(k, None)
import autokeys  # noqa: E402

made = autokeys.ensure()
f = data / "keys.json"
check(made == ["SESSION_SECRET", "TOKEN_ENCRYPTION_KEY"] and f.exists(), "a new install makes both keys")
check(stat.S_IMODE(f.stat().st_mode) == 0o600, "…in a file only the app can read")
first = json.loads(f.read_text())
check(os.environ["SESSION_SECRET"] == first["SESSION_SECRET"] and len(first["SESSION_SECRET"]) == 64, "…and uses them")
from cryptography.fernet import Fernet  # noqa: E402
check(Fernet(os.environ["TOKEN_ENCRYPTION_KEY"].encode()).decrypt(Fernet(first["TOKEN_ENCRYPTION_KEY"].encode()).encrypt(b"x")) == b"x",
      "the token key is a working Fernet key")

for k in autokeys.NAMES:
    os.environ.pop(k)
check(autokeys.ensure() == [] and os.environ["SESSION_SECRET"] == first["SESSION_SECRET"]
      and os.environ["TOKEN_ENCRYPTION_KEY"] == first["TOKEN_ENCRYPTION_KEY"], "a later start reuses the same keys")

os.environ["SESSION_SECRET"] = "from-env"
os.environ.pop("TOKEN_ENCRYPTION_KEY")
autokeys.ensure()
check(os.environ["SESSION_SECRET"] == "from-env" and json.loads(f.read_text())["SESSION_SECRET"] == first["SESSION_SECRET"],
      "a key set in the environment wins and isn't written to the file")

data2 = Path(tempfile.mkdtemp())
os.environ["FIN_DATA_DIR"] = str(data2)
for k in autokeys.NAMES:
    os.environ.pop(k, None)
os.environ["AUTO_KEYS"] = "0"
check(autokeys.ensure() == [] and not (data2 / "keys.json").exists() and "SESSION_SECRET" not in os.environ,
      "AUTO_KEYS=0 makes nothing")
os.environ.pop("AUTO_KEYS")

(data2 / "keys.json").write_text("{broken")
try:
    autokeys.ensure()
    check(False, "a damaged keys file stops the start (never silently new keys)")
except SystemExit as e:
    check("can't be read" in str(e), "a damaged keys file stops the start (never silently new keys)")

# The server starts with only its address set.
data3 = tempfile.mkdtemp()
env = {k: v for k, v in os.environ.items() if k not in ("SESSION_SECRET", "TOKEN_ENCRYPTION_KEY", "AUTO_KEYS", "OIDC_ISSUER", "AUTH_MODE")}
env.update(FIN_DATA_DIR=data3, PUBLIC_URL="http://localhost:8098", ENABLE_SCHEDULER="0")
r = subprocess.run([sys.executable, "-c", "import server; print('started', bool(server.SESSION_SECRET))"], cwd=ROOT, env=env,
                   capture_output=True, text=True)
check("started True" in r.stdout and (Path(data3) / "keys.json").exists(), "the server starts with nothing but PUBLIC_URL" + ("" if r.returncode == 0 else ": " + r.stderr[-400:]))

print("\n" + ("All checks passed." if not failures else f"{len(failures)} check(s) failed."))
sys.exit(1 if failures else 0)
