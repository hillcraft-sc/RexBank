"""The Today home screen: it is the first tab, it renders from a built dashboard, and it copes
with missing data.   .venv/bin/python smoke/today.py   (the render run needs node)"""
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
os.environ["FIN_DATA_DIR"] = tempfile.mkdtemp()
sys.path.insert(0, str(ROOT))

import db  # noqa: E402
import fin  # noqa: E402
from sources import demo  # noqa: E402

failed = 0


def check(ok, name):
    global failed
    print(("PASS " if ok else "FAIL ") + name)
    failed += 0 if ok else 1


conn = db.connect("sandbox")
demo.seed(conn)
conn.close()
page = fin.build_dashboard("sandbox")
html = page.read_text()
check('id="tab-today"' in html and 'id: "today"' in html, "the page has a Today tab")
check(html.index('id: "today"') < html.index('id: "overview"'), "Today is the first tab, so it is the default")
check("renderToday();" in html, "Today is drawn at start")
if shutil.which("node"):
    out = subprocess.run(["node", str(ROOT / "smoke/today_test.js"), str(page)], capture_output=True, text=True)
    print(out.stdout, end="")
    if out.returncode:
        print(out.stderr[-600:])
    check(out.returncode == 0, "renderToday runs against real dashboard data")
else:
    print("node not found: render run skipped")
print("All checks passed." if not failed else f"{failed} check(s) failed.")
sys.exit(1 if failed else 0)
