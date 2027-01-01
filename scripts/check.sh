#!/bin/sh
# Every check the project has, in one place: CI runs this, and so can you.
#   scripts/check.sh            (uses ./.venv/bin/python if it exists, else python3)
#   PY=/path/to/python PY_SET=1 scripts/check.sh   (use a specific interpreter)
# Needs: the packages in requirements.lock, and node for the page-script check.
set -u
cd "$(dirname "$0")/.."
PY=${PY:-python3}
[ -z "${PY_SET:-}" ] && [ -x .venv/bin/python ] && PY=.venv/bin/python
fail=0

echo "== compile"
$PY -m py_compile $(git ls-files '*.py') || fail=1

echo "== page scripts (node --check)"
if command -v node >/dev/null 2>&1; then
  tmp=$(mktemp -d)
  for f in $(git ls-files '*.html'); do
    $PY - "$f" "$tmp" <<'PYEOF' || fail=1
import re, subprocess, sys, pathlib
src, out = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2])
bad = 0
for i, m in enumerate(re.finditer(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", src.read_text(), re.S)):
    body = m.group(1)
    if not body.strip():
        continue
    p = out / f"{src.stem}-{i}.js"
    p.write_text(body)
    r = subprocess.run(["node", "--check", str(p)], capture_output=True, text=True)
    if r.returncode:
        print(f"{src}: script {i}\n{r.stderr}")
        bad = 1
sys.exit(bad)
PYEOF
  done
  rm -rf "$tmp"
else
  echo "node not found: skipped"
fi

echo "== smoke tests"
for f in smoke/*.py; do
  case "$f" in smoke/mac_store_shots.py|smoke/store_art.py|smoke/store_canvas.py) continue ;; esac   # make App Store pictures; not checks
  out=$(FIN_DATA_DIR=$(mktemp -d) $PY "$f" 2>&1)
  if echo "$out" | grep -iq "passed"; then
    echo "ok   $f"
  else
    echo "FAIL $f"; echo "$out" | grep -v '^PASS' | tail -8; fail=1
  fi
done

[ $fail -eq 0 ] && echo "All checks passed." || echo "Some checks failed."
exit $fail
