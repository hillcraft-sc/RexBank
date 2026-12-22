"""Where Plaid API keys and per-item access tokens live.

Two backends, chosen by FIN_SECRETS (default: "keychain" on macOS, else "env"):

  keychain - macOS Keychain (see keychain.py). The original Mac setup.
  env      - API keys from environment variables (PLAID_CLIENT_ID,
             PLAID_SECRET_SANDBOX, PLAID_SECRET_PRODUCTION) or, when those
             aren't set, the ones an admin saved on the Server admin page
             (encrypted like the tokens, in the server database); access tokens
             encrypted with Fernet (TOKEN_ENCRYPTION_KEY) in the item_tokens
             table of that environment's database. Used in the container.

Tokens are never logged or returned to a browser.
"""

import os
import sys

import db

BACKEND = os.environ.get("FIN_SECRETS") or ("keychain" if sys.platform == "darwin" else "env")


def _fernet():
    """Encrypts with the FIRST key in TOKEN_ENCRYPTION_KEY and decrypts with any of them (comma-separated),
    so a key can be rotated without relinking banks: see rotate_tokens (security audit F10)."""
    from cryptography.fernet import Fernet, MultiFernet
    keys = [k.strip() for k in (os.environ.get("TOKEN_ENCRYPTION_KEY") or "").split(",") if k.strip()]
    if not keys:
        raise SystemExit("TOKEN_ENCRYPTION_KEY is not set.")
    try:
        return MultiFernet([Fernet(k.encode()) for k in keys])
    except ValueError:
        raise SystemExit("TOKEN_ENCRYPTION_KEY must be one or more Fernet keys separated by commas.") from None


def rotate_tokens(env: str, conn=None) -> tuple[int, int]:
    """Re-encrypt every stored bank token with the first (newest) key. Returns (re-encrypted, unreadable).
    Tokens no listed key can open are left as they are, not lost."""
    if BACKEND == "keychain":
        raise SystemExit("Tokens are in the macOS Keychain here, not encrypted in the database: nothing to rotate.")
    from cryptography.fernet import InvalidToken
    fernet = _fernet()
    own = conn is None
    conn = conn or db.connect(env)
    done = bad = 0
    try:
        for item_id, token_enc in conn.execute("SELECT item_id, token_enc FROM item_tokens").fetchall():
            try:
                new = fernet.rotate(token_enc.encode()).decode()
            except InvalidToken:
                bad += 1
                continue
            with conn:
                conn.execute("UPDATE item_tokens SET token_enc = ? WHERE item_id = ?", (new, item_id))
            done += 1
    finally:
        if own:
            conn.close()
    return done, bad


def api_keys(env: str) -> tuple[str, str]:
    if BACKEND == "keychain":
        import keychain
        return keychain.api_keys(env)
    client_id = os.environ.get("PLAID_CLIENT_ID")
    secret = os.environ.get(f"PLAID_SECRET_{env.upper()}")
    if client_id and secret:
        return client_id, secret
    saved = saved_api_keys(env)
    if saved:
        return saved
    raise SystemExit(f"Plaid isn't set up: an admin adds its keys on the Server admin page "
                     f"(or set PLAID_CLIENT_ID and PLAID_SECRET_{env.upper()}).")


def _keys_setting(env: str) -> str:
    return f"plaid_keys:{env}"


def api_keys_source(env: str) -> str | None:
    """Where this server's Plaid keys come from: "env" (the environment, which wins and can't be changed in the
    app), "saved" (an admin saved them in the app) or None (Plaid isn't set up)."""
    if BACKEND == "keychain":
        try:
            api_keys(env)
            return "env"
        except (Exception, SystemExit):
            return None
    if os.environ.get("PLAID_CLIENT_ID") and os.environ.get(f"PLAID_SECRET_{env.upper()}"):
        return "env"
    return "saved" if saved_api_keys(env) else None


def saved_secret(name: str, sconn=None, env: str | None = None) -> dict | None:
    """A JSON value an admin saved in the app (Plaid's keys, the AI service), kept Fernet-encrypted in the
    server database's settings. None when unset, or written under a TOKEN_ENCRYPTION_KEY that is gone."""
    import json
    own = sconn is None
    try:
        sconn = sconn or db.server(env or os.environ.get("PLAID_ENV", "production"))
    except Exception:
        return None
    try:
        row = sconn.execute("SELECT value FROM server_settings WHERE key = ?", (name,)).fetchone()
    finally:
        if own:
            sconn.close()
    if not row:
        return None
    try:
        return json.loads(_fernet().decrypt(row[0].encode()))
    except Exception:
        return None


def save_secret(name: str, data: dict, sconn) -> None:
    import json
    value = _fernet().encrypt(json.dumps(data).encode()).decode()
    with sconn:
        sconn.execute("INSERT INTO server_settings (key, value) VALUES (?, ?) "
                      "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (name, value))


def forget_secret(name: str, sconn) -> None:
    with sconn:
        sconn.execute("DELETE FROM server_settings WHERE key = ?", (name,))


def saved_api_keys(env: str, sconn=None) -> tuple[str, str] | None:
    keys = saved_secret(_keys_setting(env), sconn, env)
    try:
        return (keys["client_id"], keys["secret"]) if keys else None
    except (KeyError, TypeError):
        return None


def save_api_keys(env: str, client_id: str, secret: str, sconn) -> None:
    save_secret(_keys_setting(env), {"client_id": client_id, "secret": secret}, sconn)


def forget_api_keys(env: str, sconn) -> None:
    forget_secret(_keys_setting(env), sconn)


def get_token(env: str, item_id: str) -> str | None:
    if BACKEND == "keychain":
        import keychain
        return keychain.get_token(env, item_id)
    conn = db.connect(env)
    try:
        row = conn.execute("SELECT token_enc FROM item_tokens WHERE item_id = ?", (item_id,)).fetchone()
    finally:
        conn.close()
    return _fernet().decrypt(row[0].encode()).decode() if row else None


def put_token(env: str, item_id: str, token: str, conn=None) -> None:
    if BACKEND == "keychain":
        import keychain
        return keychain.put_token(env, item_id, token)
    store_encrypted(conn or db.connect(env), item_id, token, _fernet())


def store_encrypted(conn, item_id: str, token: str, fernet) -> None:
    conn.execute(
        """INSERT INTO item_tokens (item_id, token_enc) VALUES (?, ?)
           ON CONFLICT(item_id) DO UPDATE SET token_enc = excluded.token_enc""",
        (item_id, fernet.encrypt(token.encode()).decode()),
    )
    conn.commit()


def delete_token(env: str, item_id: str) -> None:
    if BACKEND == "keychain":
        import keychain
        return keychain.delete_token(env, item_id)
    conn = db.connect(env)
    with conn:
        conn.execute("DELETE FROM item_tokens WHERE item_id = ?", (item_id,))
    conn.close()
