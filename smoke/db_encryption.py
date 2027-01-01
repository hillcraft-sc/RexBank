"""Database encryption at rest with SQLCipher (security audit F4): the file is unreadable without the key, wrong or
missing keys fail clearly, plain databases convert safely, keys can change, backups stay encrypted, and with no key
nothing changes.   Needs the sqlcipher3 package (installed on Linux by requirements.lock); skipped without it.
.venv/bin/python smoke/db_encryption.py"""
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
try:
    import sqlcipher3  # noqa: F401
except ImportError:
    if os.environ.get("CI"):  # on CI the lock file installs it: a skip there would hide a broken wheel
        print("FAIL sqlcipher3 is not installed on CI")
        sys.exit(1)
    print("SKIP sqlcipher3 is not installed here")
    sys.exit(0)

failed = 0


def check(ok, name):
    global failed
    print(("PASS " if ok else "FAIL ") + name)
    failed += 0 if ok else 1


work = Path(tempfile.mkdtemp())
os.environ.update(FIN_DATA_DIR=str(work), FIN_SECRETS="env", PUBLIC_URL="https://finances.example", SESSION_SECRET="s")
for k in ("DB_KEY", "DB_KEY_FILE", "DB_KEY_NEW"):
    os.environ.pop(k, None)
import db  # noqa: E402

KEY = "ab" * 32
KEY2 = "cd" * 32
SECRET = "SECRET-MERCHANT-XYZ"
dbfile = work / "households" / "1" / "finances-production.db"   # household 1's database
srvfile = work / "server-production.db"                         # the server's: accounts, sessions, app tokens


def put(conn):
    with conn:
        conn.execute("INSERT INTO items (item_id, institution_name) VALUES ('i1', ?)", (SECRET,))


def fin(*args, **env):
    return subprocess.run([sys.executable, str(ROOT / "fin.py"), "--env", "production", *args], capture_output=True, text=True,
                          env={**os.environ, **env}, stdin=subprocess.DEVNULL, timeout=120)


# 1. no key: exactly as before
c = db.connect("production")
put(c)
c.close()
check(dbfile.read_bytes().startswith(db.SQLITE_HEADER) and SECRET.encode() in dbfile.read_bytes()
      and srvfile.read_bytes().startswith(db.SQLITE_HEADER), "without a key the databases are plain, as before")

# 2. a key on a plain database is refused with the way out; nothing is changed
os.environ["DB_KEY"] = KEY
try:
    db.connect("production"); msg = ""
except db.DatabaseKeyError as e:
    msg = str(e)
check("encrypt-db" in msg, "a key with a plain database says to run encrypt-db")
check(dbfile.read_bytes().startswith(db.SQLITE_HEADER), "...and leaves the database alone")

# 3. convert it
r = fin("encrypt-db", DB_KEY=KEY)
check(r.returncode == 0 and "integrity ok" in r.stdout, f"encrypt-db converts ({r.stdout.strip()[:90]} {r.stderr.strip()[:90]})")
raw = dbfile.read_bytes()
check(not raw.startswith(db.SQLITE_HEADER) and SECRET.encode() not in raw and b"items" not in raw, "the file on disk shows no header, table names or data")
check(not srvfile.read_bytes().startswith(db.SQLITE_HEADER) and b"local_users" not in srvfile.read_bytes(), "the server database is encrypted too")
kept = list(dbfile.parent.glob("finances-production.db.plain-*"))
check(len(kept) == 1 and (kept[0].stat().st_mode & 0o077) == 0 and SECRET.encode() in kept[0].read_bytes(), "the plain original is kept, private, until you delete it")
for f in work.rglob("*.plain-*"):
    if f != kept[0]:
        f.unlink()
try:
    db.open_encrypted(dbfile, KEY).execute("SELECT COUNT(*) FROM sqlite_master").fetchone(); master_opens = True
except Exception:   # noqa: BLE001
    master_opens = False
check(not master_opens, "each file has its own key, derived from DB_KEY (the key itself doesn't open the household's file)")
import households  # noqa: E402
h2 = households.create("production", "Second")
db._household.set(1)   # there are two households now: the rest looks at the first
h2file = db.household_path("production", h2)
try:
    db.open_encrypted(h2file, db.key_for("household:1")).execute("SELECT COUNT(*) FROM sqlite_master").fetchone(); cross = True
except Exception:   # noqa: BLE001
    cross = False
check(not h2file.read_bytes().startswith(db.SQLITE_HEADER) and not cross, "a new household starts encrypted, with a key of its own")
c = db.connect("production")
check(c.execute("SELECT institution_name FROM items").fetchone()[0] == SECRET, "the app reads the data back with the key")
check(db.server("production").execute("SELECT COUNT(*) FROM households").fetchone()[0] == 2, "and the server database")
check(c.execute("PRAGMA cipher_version").fetchone()[0] != "", "it is a SQLCipher connection")
c.close()
r = fin("encrypt-db", DB_KEY=KEY)
check(r.returncode == 0 and r.stdout.count("already encrypted") == 3 and "Encrypted " not in r.stdout,
      "running encrypt-db again says each file is already done and changes nothing")
kept[0].unlink()

# 4. wrong, missing and malformed keys
os.environ["DB_KEY"] = KEY2
try:
    db.connect("production"); msg = ""
except db.DatabaseKeyError as e:
    msg = str(e)
check("wrong" in msg, "a wrong key is refused with a clear message")
os.environ.pop("DB_KEY")
try:
    db.connect("production"); msg = ""
except db.DatabaseKeyError as e:
    msg = str(e)
check("encrypted but no DB_KEY" in msg, "an encrypted database without a key says so (and is not overwritten as plain)")
check(not dbfile.read_bytes().startswith(db.SQLITE_HEADER), "...the encrypted file is untouched")
for bad in ("short", "zz" * 32, "ab" * 31):
    os.environ["DB_KEY"] = bad
    try:
        db.db_key(); ok = False
    except db.DatabaseKeyError:
        ok = True
    check(ok, f"a malformed key is refused ({bad[:8]})")
os.environ.pop("DB_KEY")

# 5. key from a file
kf = work / "key.txt"
kf.write_text(KEY + "\n")
os.environ["DB_KEY_FILE"] = str(kf)
c = db.connect("production")
check(c.execute("SELECT COUNT(*) FROM items").fetchone()[0] == 1, "DB_KEY_FILE works")
c.close()
os.environ["DB_KEY_FILE"] = str(work / "missing.txt")
try:
    db.db_key(); ok = False
except db.DatabaseKeyError:
    ok = True
check(ok, "an unreadable DB_KEY_FILE is a clear error")
os.environ.pop("DB_KEY_FILE")

# 6. change the key
r = fin("rekey-db", DB_KEY=KEY, DB_KEY_NEW=KEY2)
check(r.returncode == 0, f"rekey-db changes the key ({r.stderr.strip()[:80]})")
os.environ["DB_KEY"] = KEY
try:
    db.connect("production"); ok = False
except db.DatabaseKeyError:
    ok = True
check(ok, "the old key no longer opens it")
os.environ["DB_KEY"] = KEY2
c = db.connect("production")
check(c.execute("SELECT institution_name FROM items").fetchone()[0] == SECRET, "the new key does, with the data intact")
c.close()
check("re-encrypted" in r.stdout and r.stdout.count("re-encrypted") == 3, "every database was re-encrypted (server and both households)")

# 7. backups
out = work / "backup.db"
r = fin("--household", "1", "db-backup", str(out), DB_KEY=KEY2)
check(r.returncode == 0 and r.stdout.strip() == "ok", f"db-backup reports ok ({r.stdout.strip()} {r.stderr.strip()[:80]})")
check(SECRET.encode() not in out.read_bytes() and not out.read_bytes().startswith(db.SQLITE_HEADER), "the backup copy is encrypted too")
r = fin("--household", "1", "db-backup", str(out), DB_KEY=KEY2)
check(r.returncode != 0, "db-backup won't overwrite an existing file")
allout = work / "all-backup"
r = fin("db-backup", "--all", str(allout), DB_KEY=KEY2)
copies = sorted(p.relative_to(allout).as_posix() for p in allout.rglob("*.db"))
check(r.returncode == 0 and r.stdout.strip().endswith("ok") and copies == ["households/1/finances-production.db",
      f"households/{h2}/finances-production.db", "server-production.db"], f"db-backup --all copies every database ({copies})")
check(all(not (allout / c).read_bytes().startswith(db.SQLITE_HEADER) for c in copies), "…each still encrypted")

# 8. new installs: with a key from the start the database is created encrypted
os.environ["DB_KEY"] = KEY
db._household.set(None)
c = db.connect("sandbox")
put(c)
c.close()
check(not (work / "households" / "sandbox-1" / "finances-sandbox.db").read_bytes().startswith(db.SQLITE_HEADER)
      and not (work / "server-sandbox.db").read_bytes().startswith(db.SQLITE_HEADER), "a new install with a key starts encrypted")

# 9. the key generator
r = fin("db-key")
check(len(r.stdout.strip()) == 64 and int(r.stdout.strip(), 16) >= 0 and r.stdout.strip() != fin("db-key").stdout.strip(), "db-key prints a fresh 64-hex key each time")

print("All checks passed." if not failed else f"{failed} FAILED")
sys.exit(1 if failed else 0)
