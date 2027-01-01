"""Smoke test: data embedded in pages can't break out of its <script> (security audit F8).

  .venv/bin/python smoke/embed_escaping.py                 # helper + template checks
  .venv/bin/python smoke/embed_escaping.py --built FILE    # also check a built dashboard,
                                                           # e.g. data/dashboard-production.html

Prints only pass/fail lines, never the page's data.
"""

import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import fin  # noqa: E402

failures = []


def check(ok: bool, what: str) -> None:
    print(("PASS " if ok else "FAIL ") + what)
    if not ok:
        failures.append(what)


HOSTILE = ["</script><img src=x onerror=alert(1)>", "<!--<script>", "</SCRIPT >", "a b c",
           "<\\/script>", "'\"`${x}`", "<!-- -->"]
payload = {"merchant": HOSTILE, "nested": {"name": "<!--<script>alert(1)</script>"}}
blob = fin.script_json(payload)
check("<" not in blob, "no '<' left in the embedded JSON")
check(" " not in blob and " " not in blob, "U+2028/U+2029 are escaped")
check(json.loads(blob) == payload, "the data round-trips unchanged")

node = shutil.which("node")
if node:
    with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False) as f:
        f.write(f"const DATA = {blob};\nif (JSON.stringify(DATA) !== JSON.stringify({json.dumps(payload)})) process.exit(3);\n")
    r = subprocess.run([node, f.name], capture_output=True)
    check(r.returncode == 0, "JavaScript reads back the same data")
else:
    print("SKIP JavaScript check (node not installed)")

template = (ROOT / "dashboard.html").read_text()
check(template.count("/*__DATA__*/null") == 1, "dashboard.html has exactly one DATA marker")
scripts = re.findall(r"<script[^>]*>(.*?)</script>", template, re.S)
check(any("/*__DATA__*/null" in s for s in scripts), "the DATA marker sits inside a <script> element")

if "--built" in sys.argv:
    built = Path(sys.argv[sys.argv.index("--built") + 1]).read_text()
    line = next((l for l in built.splitlines() if l.lstrip().startswith("const DATA = ")), "")
    check(bool(line), "built page has its DATA line")
    check("<" not in line.split("=", 1)[1], "built page's DATA contains no '<'")
    check(built.count("</script>") == template.count("</script>"), "built page has the template's </script> count")

print("\n" + ("All checks passed." if not failures else f"{len(failures)} check(s) failed."))
sys.exit(1 if failures else 0)
