"""The Cloudflare overlay joins a private network, not a shared one (security audit F2, docs side).
.venv/bin/python smoke/compose_overlays.py"""
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
t = (ROOT / "compose.tunnel.yml").read_text()
code = "\n".join(l for l in t.splitlines() if not l.lstrip().startswith("#"))
ok = True


def check(cond, name):
    global ok
    print(("PASS " if cond else "FAIL ") + name)
    ok = ok and cond


check("${EDGE_NETWORK:-finances_edge}" in code, "the overlay's network defaults to a private one named finances_edge")
check(not re.search(r"name:\s*tunnel\b", code) and not re.search(r"^\s*-\s*tunnel\s*$", code, re.M), "it no longer names a shared 'tunnel' network")
check("external: true" in code, "the network is created outside, so other stacks (cloudflared) can join it")
check("docker network create finances_edge" in t and "cloudflared and finances only" in t, "the comments say how to create it and check who is on it")
env = (ROOT / ".env.example").read_text()
check("EDGE_NETWORK" in env and "nothing else can reach" in env, ".env.example explains the network and the trusted-header condition")
# The port is set in one place, PORT in .env: the app listens on 8000 inside whatever PORT says, so neither
# compose file needs a PORT line of its own, and the default address follows PORT.
for name in ("compose.yml", "install/compose.yml"):
    c = "\n".join(l for l in (ROOT / name).read_text().splitlines() if not l.lstrip().startswith("#"))
    check(not re.search(r"^\s*PORT:", c, re.M), f"{name} has no PORT line of its own")
    check(re.search(r"PUBLIC_URL: \$\{PUBLIC_URL:-http://localhost:\$\{PORT:-", c) is not None, f"{name}'s default address follows PORT")
srv = (ROOT / "server.py").read_text()
check('os.environ.get("LISTEN_PORT", "8000")' in srv and 'environ.get("PORT"' not in srv, "the server ignores PORT (it's only this machine's port)")
check(re.search(r"^PORT=8098$", env, re.M) and re.search(r"^# PUBLIC_URL=", env, re.M), ".env.example sets the port once and leaves PUBLIC_URL off")
print("All checks passed." if ok else "FAILED")
sys.exit(0 if ok else 1)
