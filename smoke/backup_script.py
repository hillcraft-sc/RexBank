"""scripts/backup.sh and restore-check.sh: refuse to write unencrypted, write a verified encrypted file with
the right contents, rotate old files, and fail loudly on a damaged database (security audit F3), for plain and
(when sqlcipher3 is installed) SQLCipher-encrypted databases. Uses a stand-in `age` (scrambles bytes) so it runs
anywhere; real encryption is checked by restore-check.sh on a real backup (docs/backup.md).
.venv/bin/python smoke/backup_script.py"""
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
failed = 0


def check(ok, name):
    global failed
    print(("PASS " if ok else "FAIL ") + name)
    failed += 0 if ok else 1


if not shutil.which("sh") or not shutil.which("sqlite3"):
    print("SKIP sqlite3 or sh missing")
    sys.exit(0)

work = Path(tempfile.mkdtemp())
bin_dir = work / "bin"
bin_dir.mkdir()
log = work / "age-args.txt"
(bin_dir / "age").write_text(f"""#!{sys.executable}
import sys
log = open({str(log)!r}, "a"); log.write(" ".join(sys.argv[1:]) + "\\n"); log.close()
data = open(sys.argv[-1], "rb").read() if sys.argv[1] == "-d" else sys.stdin.buffer.read()  # real age: decrypts a named file
if sys.argv[1] == "-d":
    assert data.startswith(b"FAKEAGE\\n"), "not encrypted"
    sys.stdout.buffer.write(bytes(b ^ 0x5A for b in data[8:]))
else:
    sys.stdout.buffer.write(b"FAKEAGE\\n" + bytes(b ^ 0x5A for b in data))
""")
(bin_dir / "age").chmod(0o755)

# a fake app folder: the repo's code (linked), the scripts (copied), and its own data
app = work / "app"
(app / "scripts").mkdir(parents=True)
for entry in ROOT.iterdir():
    if entry.name not in ("data", "scripts", ".git", ".venv", "smoke", "__pycache__"):
        (app / entry.name).symlink_to(entry)
for name in ("backup.sh", "restore-check.sh"):
    shutil.copy(ROOT / "scripts" / name, app / "scripts" / name)
data = app / "data"
data.mkdir()
house = data / "households" / "1"   # the new layout: a server database plus one folder per household
db = house / "finances-production.db"
os.environ.update(FIN_DATA_DIR=str(data), FIN_SECRETS="env", PUBLIC_URL="https://finances.example", SESSION_SECRET="s")
os.environ.pop("DB_KEY", None)
sys.path.insert(0, str(ROOT))
import db as appdb  # noqa: E402


def make_db():
    c = appdb.connect("production")
    with c:
        c.execute("INSERT INTO items (item_id, institution_name) VALUES ('i1', 'SECRET-MERCHANT-XYZ')")
    c.close()


make_db()
(house / "reviews").mkdir()
(house / "household.toml").write_text('people = ["Ann"]\n')
(house / "reviews" / "2026-12-01.md").write_text("review text")
(house / "dashboard-production.html").write_text("generated")
(house / "review.log").write_text("log")
(app / ".env").write_text("TOKEN_ENCRYPTION_KEY=do-not-back-me-up\n")

dest = work / "dest"
env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}", "BACKUP_MODE": "local", "BACKUP_PYTHON": sys.executable,
       "RESTORE_PYTHON": sys.executable, "FIN_DATA_DIR": str(data)}
for k in ("BACKUP_DEST", "BACKUP_AGE_RECIPIENT", "BACKUP_GPG_RECIPIENT", "BACKUP_KEEP"):
    env.pop(k, None)


def run(script, *args, **extra):
    return subprocess.run(["sh", str(app / "scripts" / script), *args], capture_output=True, text=True,
                          env={**env, **extra}, cwd=work, stdin=subprocess.DEVNULL, timeout=60)


r = run("backup.sh")
check(r.returncode == 2 and "BACKUP_DEST" in r.stderr, "no destination: refused")
r = run("backup.sh", BACKUP_DEST=str(dest))
check(r.returncode == 2 and "unencrypted" in r.stderr and not dest.exists(), "no recipient: refuses to write anything unencrypted")
r = run("backup.sh", BACKUP_DEST=str(dest), BACKUP_AGE_RECIPIENT="age1abc", BACKUP_KEEP="0")
check(r.returncode == 2, "BACKUP_KEEP=0 is refused (it would delete everything)")

r = run("backup.sh", BACKUP_DEST=str(dest), BACKUP_AGE_RECIPIENT="age1testkey")
files = sorted(dest.glob("rexbank-*.tar.age"))
check(r.returncode == 0 and len(files) == 1, f"a backup is written ({r.returncode}: {r.stderr.strip()[:120]})")
blob = files[0].read_bytes() if files else b""
check(blob.startswith(b"FAKEAGE") and b"SQLite format" not in blob and b"SECRET-MERCHANT" not in blob, "the file is the encrypted stream, not plain data")
check("-r age1testkey" in log.read_text(), "it encrypts to the given public key")
check((dest.stat().st_mode & 0o777) == 0o700 and (files[0].stat().st_mode & 0o077) == 0, "folder is 700 and the file is private")
check((dest / ".last-ok").exists() and not list(dest.glob("*.part")), "heartbeat written, no half-written file left")

# contents, via the restore check
r = run("restore-check.sh", str(files[0]), "key.txt")
check(r.returncode == 0 and "integrity: ok" in r.stdout and "RESTORE CHECK PASSED" in r.stdout, f"restore-check passes ({r.stdout.strip()[-80:]})")
check("household.toml present" in r.stdout and "reviews: 1 file" in r.stdout, "settings and reviews are in the backup")
out = work / "x"
out.mkdir()
subprocess.run(f"{bin_dir}/age -d -i k {files[0]} | tar -C {out} -xf -", shell=True, check=True, env=env)
names = {p.name for p in out.rglob("*")}
check("finances-production.db" in names and "server-production.db" in names and "dashboard-production.html" not in names and "review.log" not in names and ".env" not in names,
      "database included; generated pages, logs and .env are not")
import sqlite3  # noqa: E402
copy = sqlite3.connect(out / "households" / "1" / "finances-production.db")
check(copy.execute("SELECT institution_name FROM items").fetchone()[0] == "SECRET-MERCHANT-XYZ", "the restored database has the data")
copy.close()
check(run("restore-check.sh", str(files[0])).returncode == 2, "restore-check asks for the private key file")

# rotation: only this script's files, newest KEEP stay
for i in range(3):
    f = dest / f"rexbank-2020-01-0{i + 1}-000000.tar.age"
    f.write_text("old")
    t = time.time() - 86400 * (10 - i)
    os.utime(f, (t, t))
(dest / "notes.txt").write_text("mine")
r = run("backup.sh", BACKUP_DEST=str(dest), BACKUP_AGE_RECIPIENT="age1testkey", BACKUP_KEEP="2")
left = sorted(p.name for p in dest.glob("rexbank-*"))
check(r.returncode == 0 and len(left) == 2 and (dest / "notes.txt").exists(), f"only the newest 2 backups stay, other files untouched ({left})")

# docker mode (the default on a server): the app makes the copy inside the container and it is streamed out.
# The stand-in runs "compose exec" commands here, with the container's /tmp in its own folder, and refuses
# "compose cp" from /tmp like the real thing (the container's /tmp is a tmpfs; that broke the first real run).
ctmp = work / "container-tmp"
ctmp.mkdir()
(bin_dir / "docker").write_text(f"""#!{sys.executable}
import subprocess, sys
a = sys.argv[1:]
import os
if a[:2] == ["compose", "cp"]:
    sys.exit("Error response from daemon: Could not find the file " + a[2].split(":", 1)[1] + " in container")
if a[:2] == ["compose", "ps"]:
    print("" if os.environ.get("FAKE_STOPPED") else "finances")
    sys.exit(0)
assert a[:3] == ["compose", "exec", "-T"] and a[3] == "finances", a
cmd = [{sys.executable!r} if x == ".venv/bin/python" else
       x.replace("/tmp/", {str(ctmp) + "/"!r}).replace("/app/data", {str(app / "data")!r}) for x in a[4:]]
sys.exit(subprocess.run(cmd, cwd={str(app)!r}).returncode)
""")
(bin_dir / "docker").chmod(0o755)
ddest = work / "ddest"
r = run("backup.sh", BACKUP_DEST=str(ddest), BACKUP_AGE_RECIPIENT="age1testkey", BACKUP_MODE="docker")
dfiles = sorted(ddest.glob("rexbank-*.tar.age"))
check(r.returncode == 0 and len(dfiles) == 1, f"docker mode: a backup is written ({r.returncode}: {r.stderr.strip()[:160]})")
r = run("restore-check.sh", str(dfiles[0]), "key.txt") if dfiles else None
check(r is not None and "RESTORE CHECK PASSED" in r.stdout, "docker mode: the backup restores")
check(not list(ctmp.iterdir()), "docker mode: no copy is left inside the container")
r = run("backup.sh", BACKUP_DEST=str(ddest), BACKUP_AGE_RECIPIENT="age1testkey", BACKUP_MODE="docker", FAKE_STOPPED="1")
check(r.returncode == 2 and "isn't running" in r.stderr, "docker mode: a stopped app is reported, not backed up half")

# a damaged database stops the backup before anything is written
before = set(dest.iterdir())
db.write_bytes(b"this is not a database" * 100)
r = run("backup.sh", BACKUP_DEST=str(dest), BACKUP_AGE_RECIPIENT="age1testkey")
check(r.returncode != 0 and set(dest.iterdir()) == before, "a damaged database fails the run and writes nothing")

# the same with an encrypted database: the archive holds it encrypted, and restore-check needs the key
try:
    import sqlcipher3  # noqa: F401
    have_cipher = True
except ImportError:
    have_cipher = False
if have_cipher:
    KEY = "ab" * 32
    shutil.rmtree(data / "households")
    for f in data.glob("server-production.db*"):
        f.unlink()
    shutil.rmtree(dest)
    os.environ["DB_KEY"] = KEY
    env["DB_KEY"] = KEY
    make_db()
    r = run("backup.sh", BACKUP_DEST=str(dest), BACKUP_AGE_RECIPIENT="age1testkey")
    files = sorted(dest.glob("rexbank-*.tar.age"))
    check(r.returncode == 0 and len(files) == 1, f"encrypted database: a backup is written ({r.returncode}: {r.stderr.strip()[:140]})")
    out2 = work / "y"
    out2.mkdir()
    subprocess.run(f"{bin_dir}/age -d -i k {files[0]} | tar -C {out2} -xf -", shell=True, check=True, env=env)
    raw = (out2 / "households" / "1" / "finances-production.db").read_bytes()
    check(not raw.startswith(appdb.SQLITE_HEADER) and b"SECRET-MERCHANT" not in raw, "the database inside the archive is still encrypted")
    r = run("restore-check.sh", str(files[0]), "key.txt")
    check(r.returncode == 0 and "RESTORE CHECK PASSED" in r.stdout, f"restore-check passes with the key ({r.stdout.strip()[-60:]} {r.stderr.strip()[:80]})")
    r = run("restore-check.sh", str(files[0]), "key.txt", DB_KEY="", DB_KEY_FILE="")
    check(r.returncode == 2 and "set DB_KEY" in r.stderr, "restore-check asks for the key when the database is encrypted")
    r = run("restore-check.sh", str(files[0]), "key.txt", DB_KEY="cd" * 32)
    check(r.returncode != 0, "restore-check fails with the wrong key")
elif os.environ.get("CI"):
    check(False, "sqlcipher3 is installed on CI")
else:
    print("SKIP encrypted-database backup (sqlcipher3 not installed)")

shutil.rmtree(work, ignore_errors=True)
print("All checks passed." if not failed else f"{failed} FAILED")
sys.exit(1 if failed else 0)
