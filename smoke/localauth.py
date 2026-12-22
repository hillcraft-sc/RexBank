"""Smoke test: local accounts, authenticator codes, lock-out, invitations and roles.

  FIN_DATA_DIR=$(mktemp -d) .venv/bin/python smoke/localauth.py
"""

import os
import sys
import tempfile
import time
from pathlib import Path

os.environ["FIN_DATA_DIR"] = tempfile.mkdtemp()
os.environ["SESSION_SECRET"] = "unit-test-secret"
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import db  # noqa: E402
import localauth as la  # noqa: E402

failures = []


def check(ok, what):
    print(("PASS " if ok else "FAIL ") + what)
    if not ok:
        failures.append(what)


def raises(fn, *a, **k):
    try:
        fn(*a, **k)
    except ValueError as e:  # AuthError and HouseholdError
        return str(e)
    return None


# ---- RFC 6238 test vector: secret "12345678901234567890", time 59 s -> 94287082 (8 digits), so 287082 in 6 ----------------
rfc = __import__("base64").b32encode(b"12345678901234567890").decode()
check(la.totp(rfc, 59 // 30) == "287082" and la.totp(rfc, 1111111109 // 30) == "081804", "TOTP matches the RFC 6238 test vectors")
check(la.check_totp(rfc, "287082", 0, now=59) == 1 and la.check_totp(rfc, "287082", 1, now=59) is None, "a code works once (replay refused)")
check(la.check_totp(rfc, "287082", 0, now=59 + 30) == 1 and la.check_totp(rfc, "287082", 0, now=59 + 95) is None, "one step of tolerance, no more")
check(la.check_totp(rfc, "abc", 0, now=59) is None and la.check_totp(rfc, "", 0, now=59) is None, "junk codes are refused")

# ---- passwords -----------------------------------------------------------------------------------------------------------------
h = la.hash_password("correct horse battery")
check(la.verify_password("correct horse battery", h) and not la.verify_password("correct horse batterx", h) and not la.verify_password("x", "garbage"), "scrypt hash and verify")
check(h != la.hash_password("correct horse battery") and "correct" not in h, "salted, and never contains the password")
check(all(raises(la.check_password, p, "samuel@example.com") for p in ("short", "aaaaaaaaaaaaaaaa", "password1234", "x" * 201, "samuel@example.com", "my-samuel-secret-words")), "weak passwords are refused")
check(raises(la.check_password, "three random words here", "sam@example.com") is None, "a passphrase is accepted")

conn = db.connect("production")
sconn = db.server("production")  # accounts, sessions and app tokens live in the server database
check(la.user_count(sconn) == 0, "no accounts at first")
boot = la.bootstrap_code(sconn)
check(boot and la.get_invite(sconn, boot)["email"] is None and la.get_invite(sconn, boot)["role"] == "owner", "a first-run setup code is made")
boot2 = la.bootstrap_code(sconn)
check(la.get_invite(sconn, boot) is None and la.get_invite(sconn, boot2), "a new start-up code replaces the old one")

# ---- redeeming an invitation -------------------------------------------------------------------------------------------
now = time.time()
secret = la.invite_secret(boot2)
check(secret == la.invite_secret(boot2) and secret != la.invite_secret("other"), "the authenticator secret is stable for a code")
good = la.totp(secret, int(now // 30))
check(raises(la.redeem, sconn, "nonsense", "sam@example.com", "Sam", "three random words here", good), "an unknown code is refused")
check(raises(la.redeem, sconn, boot2, "not-an-email", "Sam", "three random words here", good), "a bad email is refused")
check(raises(la.redeem, sconn, boot2, "sam@example.com", "Sam", "short", good), "a weak password is refused")
check(raises(la.redeem, sconn, boot2, "sam@example.com", "Sam", "three random words here", "000000"), "a wrong authenticator code is refused")
check(la.user_count(sconn) == 0 and la.get_invite(sconn, boot2), "…and nothing was created, the code still works")
owner, rec = la.redeem(sconn, boot2, "Sam@Example.com", "Sam", "three random words here", good)
check(owner["email"] == "sam@example.com" and owner["role"] == "owner" and len(rec) == 8 and la.get_invite(sconn, boot2) is None, "the owner is created, the code is used up")
check(la.bootstrap_code(sconn) is None, "no more setup codes once someone exists")
raw = sconn.execute("SELECT * FROM local_users").fetchone()
check(secret not in raw["totp_secret"] and "three random" not in raw["pw_hash"] and rec[0] not in raw["recovery"], "the database holds no password, secret or recovery code in clear")

# ---- signing in -----------------------------------------------------------------------------------------------------------------
T = lambda off=0: la.totp(secret, int((now + off) // 30))
u, err = la.sign_in(sconn, "sam@example.com", "three random words here", T(30), now + 30)
check(u and u["sub"] == f"local:{owner['id']}" and "role" not in u and err is None, "right email, password and code sign in (roles are per household)")
u, err = la.sign_in(sconn, "sam@example.com", "three random words here", T(30), now + 30)
check(u is None and err == la.FAILED, "the same code can't be used twice")
u, err = la.sign_in(sconn, "SAM@example.com", "three random words here", T(60), now + 60)
check(u is not None, "email case doesn't matter; the next code works")
check(la.sign_in(sconn, "sam@example.com", "wrong password here", T(90), now + 90)[1] == la.FAILED
      and la.sign_in(sconn, "nobody@example.com", "whatever whatever", "123456", now)[1] == la.FAILED
      and la.sign_in(sconn, "garbage", "x", "", now)[1] == la.FAILED, "every failure gets the same message")
u, _ = la.sign_in(sconn, "sam@example.com", "three random words here", rec[0], now + 100)
check(u and u["recovery_left"] == 7, "a recovery code signs in once")
check(la.sign_in(sconn, "sam@example.com", "three random words here", rec[0], now + 110)[0] is None, "…and only once")
check(la.sign_in(sconn, "sam@example.com", "wrong password here", rec[1], now + 120)[0] is None, "a recovery code isn't enough without the password")

# ---- lock-out ------------------------------------------------------------------------------------------------------------------------
base = now + 1000
for i in range(la.MAX_FAILS):
    la.sign_in(sconn, "sam@example.com", "wrong password here", "", base + i)
t_ok = la.totp(secret, int((base + 60) // 30))
check(la.sign_in(sconn, "sam@example.com", "three random words here", t_ok, base + 60)[0] is None, "five wrong tries lock the account: even the right details are refused")
t_later = la.totp(secret, int((base + la.LOCK_SECONDS + 100) // 30))
check(la.sign_in(sconn, "sam@example.com", "three random words here", t_later, base + la.LOCK_SECONDS + 100)[0] is not None, "…for 15 minutes")
base2 = base + 5000
for i in range(la.MAX_FAILS):
    la.sign_in(sconn, "sam@example.com", "wrong password here", "", base2 + i)
mid = base2 + la.LOCK_SECONDS + 100
for i in range(la.MAX_FAILS):  # no success in between, so this streak locks for twice as long
    la.sign_in(sconn, "sam@example.com", "three random words here", "000000", mid + i)
tt = lambda at: la.totp(secret, int(at // 30))
check(la.sign_in(sconn, "sam@example.com", "three random words here", tt(mid + la.LOCK_SECONDS + 100), mid + la.LOCK_SECONDS + 100)[0] is None, "an unbroken streak of failures locks for longer")
check(la.sign_in(sconn, "sam@example.com", "three random words here", tt(mid + 2 * la.LOCK_SECONDS + 100), mid + 2 * la.LOCK_SECONDS + 100)[0] is not None, "…and then lets the right details in")

# ---- households, people and roles (households.py) -----------------------------------------------------------------------
import households as hh  # noqa: E402
hh.accept_invite("production", sconn, owner["sub"], owner["email"], owner["name"], owner["invite"])
check(hh.is_admin(sconn, owner["sub"]) and hh.role_of(sconn, owner["sub"], 1) == "owner", "the setup link makes an admin and the first household's owner")
check(hh.get(sconn, 1)["name"] == "Sam's household", "…and the new install's household takes their name")
check(raises(la.create_invite, sconn, "a@example.com", "A", "boss", kind="join", household_id=1)
      and raises(la.create_invite, sconn, "bad", "A", "member", kind="join", household_id=1)
      and raises(la.create_invite, sconn, "a@example.com", "A", "member"), "invite input is checked (joining needs a household)")
code = la.create_invite(sconn, "Pat@Example.com", "Pat", "viewer", "sam@example.com", kind="join", household_id=1)
check(la.get_invite(sconn, code)["email"] == "pat@example.com", "an invite for a person")
check(len(la.invites_pending(sconn, 1)) == 1 and la.invites_pending(sconn, 2) == [], "listed as pending, in its household only")
s2 = la.invite_secret(code)
pat, _ = la.redeem(sconn, code, None, None, "another long passphrase", la.totp(s2, int(time.time() // 30)))
hh.accept_invite("production", sconn, pat["sub"], pat["email"], pat["name"], pat["invite"])
check(pat["email"] == "pat@example.com" and pat["name"] == "Pat" and hh.role_of(sconn, pat["sub"], 1) == "viewer", "the invited person sets their own password and joins as a viewer")
check(hh.role_of(sconn, "oidc-sub", 1) is None and hh.role_of(sconn, "local:999", 1) is None, "role lookup")
check(raises(hh.set_role, sconn, owner["sub"], 1, "member") and raises(hh.remove_member, sconn, owner["sub"], 1), "the last owner can't be demoted or removed")
hh.set_role(sconn, pat["sub"], 1, "owner")
hh.set_role(sconn, owner["sub"], 1, "member")
check(hh.role_of(sconn, owner["sub"], 1) == "member", "with a second owner, the first can step down")
code = la.create_invite(sconn, "pat@example.com", "Pat", "member", "x", kind="join", household_id=1)
check(raises(la.redeem, sconn, code, None, None, "a takeover passphrase", la.totp(la.invite_secret(code), int(time.time() // 30))),
      "a link to join can't change the password of an account that already exists")
check(not hh.can_reset(sconn, pat["sub"], owner["sub"]), "an owner can't reset an admin's sign-in")
code = la.create_invite(sconn, "pat@example.com", "Pat", "member", "x", kind="reset")
pat2, _ = la.redeem(sconn, code, None, None, "a brand new passphrase", la.totp(la.invite_secret(code), int(time.time() // 30)))
check(pat2["reset"] is True and pat2["id"] == pat["id"] and la.user_count(sconn) == 2, "a reset link gives an existing person a new sign-in")
check(la.sign_in(sconn, "pat@example.com", "another long passphrase", "123456", time.time())[0] is None, "the old password no longer works")
check(la.delete_user(sconn, owner["id"]) == "sam@example.com" and la.user_count(sconn) == 1, "an account can be removed")
sconn.execute("UPDATE local_invites SET expires_at = 1")
check(la.get_invite(sconn, code) is None and la.create_invite(sconn, "z@example.com", "Z", "member", kind="join", household_id=1)
      and la.invites_pending(sconn)[0]["email"] == "z@example.com", "expired invites are gone")

if failures:
    print(f"\n{len(failures)} check(s) failed.")
    sys.exit(1)
print("\nAll checks passed.")
