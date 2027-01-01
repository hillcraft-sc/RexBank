"""Name, currency, locale and region settings: defaults, sanitizing, and use on the pages."""
import importlib
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
failures = []


def check(cond, msg):
    if not cond:
        failures.append(msg)


def load(**env):
    for k in ("APP_NAME", "CURRENCY", "LOCALE", "PLAID_COUNTRIES", "TAX_REGION"):
        os.environ.pop(k, None)
    os.environ.update(env)
    sys.modules.pop("branding", None)
    return importlib.import_module("branding")


b = load()
check(b.APP_NAME == "RexBank" and b.CURRENCY == "USD" and b.LOCALE == "en-US", "defaults")
check(b.PLAID_COUNTRIES == ["US"] and b.TAX_REGION == "us", "default region")

b = load(APP_NAME='<b>"Evil"</b> Home', CURRENCY="eur", LOCALE="de-DE", PLAID_COUNTRIES="gb, ie,xx1,",
         TAX_REGION="None")
check(b.APP_NAME == "bEvilb Home", f"name sanitized: {b.APP_NAME!r}")
check(b.CURRENCY == "EUR" and b.LOCALE == "de-DE", "currency and locale")
check(b.PLAID_COUNTRIES == ["GB", "IE"], f"countries: {b.PLAID_COUNTRIES}")
check(b.TAX_REGION == "none", "tax region lowercased")

b = load(CURRENCY='"; alert(1)//', LOCALE='en-US"; alert(1)//')
check(b.CURRENCY == "USD" and b.LOCALE == "en-US", "injection falls back to defaults")

import taxes  # noqa: E402
b = load(TAX_REGION="none")
importlib.reload(taxes)
check(not taxes.enabled(), "tax pack off for none")
b = load()
importlib.reload(taxes)
check(taxes.enabled(), "tax pack on for us")

root = Path(__file__).resolve().parent.parent
for f in ("dashboard.html", "banks.html"):
    t = (root / f).read_text()
    check("{{APP_NAME}}" in t and 'content="Finances"' not in t, f"{f}: the name comes from APP_NAME")
check('"USD"' not in (root / "dashboard.html").read_text(), "dashboard has no hard-coded currency")
# Every page uses the shared icon files, so changing the logo changes it everywhere (a page that carried its
# own copy kept showing the old icon in the browser tab).
for f in sorted(root.glob("*.html")):
    check("data:image" not in f.read_text(), f"{f.name}: no icon built into the page; use /favicon.ico")

if failures:
    print("FAILED:\n  " + "\n  ".join(failures)); sys.exit(1)
print("All checks passed.")
