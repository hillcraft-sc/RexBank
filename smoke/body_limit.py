"""Request bodies are capped before a handler reads them (security audit F5).   .venv/bin/python smoke/body_limit.py"""
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
os.environ.update(FIN_DATA_DIR=tempfile.mkdtemp(), PUBLIC_URL="https://finances.example", SESSION_SECRET="test-secret",
                  AUTH_MODE="local", ENABLE_SCHEDULER="0", FIN_SECRETS="env", PLAID_ENV="production")
os.environ.pop("ANTHROPIC_API_KEY", None)
sys.path.insert(0, str(ROOT))

failed = 0


def check(ok, name):
    global failed
    print(("PASS " if ok else "FAIL ") + name)
    failed += 0 if ok else 1


import server  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

c = TestClient(server.app, base_url="https://finances.example")

# the limits by path
check(server.body_limit("/api/pair") == server.BODY_LIMIT_PUBLIC, "public paths get the small limit")
check(server.body_limit("/auth/login") == server.BODY_LIMIT_PUBLIC, "sign-in gets the small limit")
check(server.body_limit("/api/rules") == server.BODY_LIMIT_DEFAULT, "signed-in JSON gets the default limit")
check(server.body_limit("/api/import/commit") == server.BODY_LIMIT_IMPORT, "imports get the large limit")
check(server.BODY_LIMIT_IMPORT > server.MAX_FILE_BYTES, "the import limit leaves room for a 5 MB file")

# declared by Content-Length
big = b"x" * (server.BODY_LIMIT_PUBLIC + 1)
for path in ("/api/pair", "/auth/login", "/csp-report"):
    r = c.post(path, content=big, headers={"content-type": "application/json"})
    check(r.status_code == 413, f"{path}: oversize body is 413 (got {r.status_code})")
r = c.post("/api/pair", json={"code": "ABCDEFGHJKMN", "name": "Phone"})
check(r.status_code != 413, "a normal pairing request is not refused for size")

# no Content-Length (chunked): counted as it arrives
def chunks():
    for _ in range(4):
        yield b"y" * (server.BODY_LIMIT_PUBLIC // 2)
r = c.post("/api/pair", content=chunks(), headers={"content-type": "application/json"})
check(r.status_code == 413, f"/api/pair: chunked oversize body is 413 (got {r.status_code})")

# a signed-in-only path is capped too, and is refused before sign-in matters
r = c.post("/api/rules", content=b"z" * (server.BODY_LIMIT_DEFAULT + 1), headers={"content-type": "application/json"})
check(r.status_code == 413, f"/api/rules: over 1 MB is 413 (got {r.status_code})")

# a bad Content-Length value is refused, not trusted
r = c.post("/api/pair", content=b"{}", headers={"content-length": "abc", "content-type": "application/json"})
check(r.status_code in (400, 413), f"garbage Content-Length is refused (got {r.status_code})")

print("All checks passed." if not failed else f"{failed} FAILED")
sys.exit(1 if failed else 0)
