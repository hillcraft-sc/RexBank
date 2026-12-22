"""Keys a new install makes for itself, so it starts with nothing but its address.

SESSION_SECRET (signs the browser's session cookie) and TOKEN_ENCRYPTION_KEY (encrypts bank access tokens in the
database) are read from the environment as always. When one isn't set, it is made once and kept in
data/keys.json (mode 600, next to the databases), and read from there on every later start. Setting either in the
environment (.env) still wins: hosts who keep secrets apart from the data, as docs/install.md describes, do that.

The file is in the backup (scripts/backup.sh encrypts the whole archive): without TOKEN_ENCRYPTION_KEY a restored
install would have to link every bank again. Set AUTO_KEYS=0 to require the keys in the environment instead."""
from __future__ import annotations

import json
import os
import secrets
from pathlib import Path

NAMES = ("SESSION_SECRET", "TOKEN_ENCRYPTION_KEY")
FILE = "keys.json"


def _data_dir() -> Path:
    return Path(os.environ.get("FIN_DATA_DIR") or Path(__file__).parent / "data")


def _make(name: str) -> str:
    if name == "TOKEN_ENCRYPTION_KEY":
        from cryptography.fernet import Fernet
        return Fernet.generate_key().decode()
    return secrets.token_hex(32)


def ensure() -> list[str]:
    """Fill in the keys the environment doesn't set. Returns the names made just now (empty on later starts)."""
    if os.environ.get("AUTO_KEYS", "1") == "0":
        return []
    missing = [n for n in NAMES if not os.environ.get(n)]
    if not missing:
        return []
    path = _data_dir() / FILE
    try:
        kept = json.loads(path.read_text())
    except FileNotFoundError:
        kept = {}
    except (OSError, ValueError) as e:
        raise SystemExit(f"{path} can't be read ({e}). Restore it from a backup, or set {', '.join(missing)} in .env.") from None
    made = [n for n in missing if not kept.get(n)]
    if made:
        kept.update({n: _make(n) for n in made})
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".new")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(kept, f, indent=1)
        os.replace(tmp, path)
        print(f"[keys] made {' and '.join(made)} for this install, kept in data/{FILE}. Keep a copy of it with your "
              "backups: without it, linked banks have to be linked again.", flush=True)
    for n in missing:
        os.environ[n] = kept[n]
    return made
