"""Bank-token encryption keys can be rotated without relinking (security audit F10).
.venv/bin/python smoke/key_rotation.py"""
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
os.environ.update(FIN_DATA_DIR=tempfile.mkdtemp(), FIN_SECRETS="env", PUBLIC_URL="https://finances.example",
                  SESSION_SECRET="test-secret", PLAID_ENV="production")
sys.path.insert(0, str(ROOT))

failed = 0


def check(ok, name):
    global failed
    print(("PASS " if ok else "FAIL ") + name)
    failed += 0 if ok else 1


from cryptography.fernet import Fernet  # noqa: E402
import db  # noqa: E402
import secretstore  # noqa: E402

old, new, other = (Fernet.generate_key().decode() for _ in range(3))
conn = db.connect("production")
with conn:
    for i in ("a", "b"):
        conn.execute("INSERT INTO items (item_id, institution_name) VALUES (?, ?)", (i, i))

os.environ["TOKEN_ENCRYPTION_KEY"] = old
secretstore.put_token("production", "a", "access-AAA", conn)
secretstore.put_token("production", "b", "access-BBB", conn)
check(secretstore.get_token("production", "a") == "access-AAA", "a single key works as before")
raw_old = conn.execute("SELECT token_enc FROM item_tokens WHERE item_id='a'").fetchone()[0]
check(Fernet(old.encode()).decrypt(raw_old.encode()) == b"access-AAA", "single-key ciphertext is plain Fernet (compatible with older installs)")

# add the new key in front: old tokens still open, new ones use the new key
os.environ["TOKEN_ENCRYPTION_KEY"] = f"{new}, {old}"
check(secretstore.get_token("production", "b") == "access-BBB", "with the new key added in front, old tokens still decrypt")
secretstore.put_token("production", "b", "access-B2", conn)
raw_b = conn.execute("SELECT token_enc FROM item_tokens WHERE item_id='b'").fetchone()[0]
check(Fernet(new.encode()).decrypt(raw_b.encode()) == b"access-B2", "new tokens are encrypted with the first key")

done, bad = secretstore.rotate_tokens("production", conn)
check((done, bad) == (2, 0), f"rotate re-encrypts every token ({done}, {bad})")
raw_a = conn.execute("SELECT token_enc FROM item_tokens WHERE item_id='a'").fetchone()[0]
check(Fernet(new.encode()).decrypt(raw_a.encode()) == b"access-AAA", "after rotation the old token is under the new key")

# the old key can now be dropped
os.environ["TOKEN_ENCRYPTION_KEY"] = new
check(secretstore.get_token("production", "a") == "access-AAA", "with only the new key, everything still decrypts")

# a token nobody can open is counted and left alone, not destroyed
with conn:
    conn.execute("UPDATE item_tokens SET token_enc = ? WHERE item_id = 'b'", (Fernet(other.encode()).encrypt(b"x").decode(),))
before = conn.execute("SELECT token_enc FROM item_tokens WHERE item_id='b'").fetchone()[0]
done, bad = secretstore.rotate_tokens("production", conn)
after = conn.execute("SELECT token_enc FROM item_tokens WHERE item_id='b'").fetchone()[0]
check((done, bad) == (1, 1) and before == after, f"an unreadable token is reported and left unchanged ({done}, {bad})")

# bad configuration says so plainly
os.environ["TOKEN_ENCRYPTION_KEY"] = "not-a-key"
try:
    secretstore.get_token("production", "a"); msg = ""
except SystemExit as e:
    msg = str(e)
check("Fernet keys" in msg, "a malformed key gives a clear message")
os.environ["TOKEN_ENCRYPTION_KEY"] = " , "
try:
    secretstore.get_token("production", "a"); msg = ""
except SystemExit as e:
    msg = str(e)
check("not set" in msg, "an empty key list is treated as not set")

# the command line
os.environ["TOKEN_ENCRYPTION_KEY"] = new
import subprocess  # noqa: E402
r = subprocess.run([sys.executable, str(ROOT / "fin.py"), "--env", "production", "rotate-key"], capture_output=True, text=True, env=os.environ)
check("1 could not be read" in r.stdout and r.returncode == 1, f"fin.py rotate-key reports unreadable tokens and exits 1 ({r.returncode}: {r.stdout.strip()[:100]})")

print("All checks passed." if not failed else f"{failed} FAILED")
sys.exit(1 if failed else 0)
