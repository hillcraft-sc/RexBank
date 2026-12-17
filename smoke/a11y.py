"""Accessibility basics on every page: language, landmarks, skip link, labelled fields,
heading order, live status areas, and text/badge contrast (WCAG AA, 4.5:1).
   .venv/bin/python smoke/a11y.py"""
import glob
import re
import sys
from html.parser import HTMLParser
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
failed = 0


def check(ok, name):
    global failed
    print(("PASS " if ok else "FAIL ") + name)
    failed += 0 if ok else 1


def lum(h):
    h = h.lstrip("#")
    r, g, b = [int(h[i:i + 2], 16) / 255 for i in (0, 2, 4)]
    f = lambda c: c / 12.92 if c <= .03928 else ((c + .055) / 1.055) ** 2.4
    return .2126 * f(r) + .7152 * f(g) + .0722 * f(b)


def ratio(a, b):
    hi, lo = sorted([lum(a), lum(b)], reverse=True)
    return (hi + .05) / (lo + .05)


class Audit(HTMLParser):
    def __init__(s):
        super().__init__()
        s.label_for, s.inlabel, s.fields, s.heads, s.ids = set(), 0, [], [], set()
        s.main_id = s.skip = False
    def handle_starttag(s, t, a):
        a = dict(a)
        if a.get("id"):
            s.ids.add(a["id"])
        if t == "main" and a.get("id") == "main":
            s.main_id = True
        if t == "a" and "skip" in (a.get("class") or ""):
            s.skip = a.get("href") == "#" + "main" or a.get("href") == "#tabs"
        if t == "label":
            s.inlabel += 1
            if a.get("for"):
                s.label_for.add(a["for"])
        if t in ("input", "select", "textarea") and a.get("type") not in ("hidden", "submit", "button"):
            s.fields.append((a, s.inlabel > 0))
        if t in ("h1", "h2", "h3", "h4"):
            s.heads.append(int(t[1]))
    def handle_endtag(s, t):
        if t == "label":
            s.inlabel -= 1


UI = (ROOT / "static" / "ui.css").read_text()
pages = sorted(Path(p).name for p in glob.glob(str(ROOT / "*.html")))
for name in pages:
    text = (ROOT / name).read_text()
    if "/ui.css" in text:
        text += UI  # the shared stylesheet is part of the page
    a = Audit()
    a.feed(text)
    check('lang="en"' in text, f"{name}: has a language")
    check(a.main_id and a.skip, f"{name}: has a main landmark and a skip link")
    bad = [f for f, wrapped in a.fields if not (wrapped or f.get("aria-label") or f.get("aria-labelledby") or f.get("id") in a.label_for)]
    check(not bad, f"{name}: every field has a label" + (f" (unlabelled: {[f.get('id') for f in bad]})" if bad else ""))
    check(a.heads.count(1) == 1 and not any(y - x > 1 for x, y in zip(a.heads, a.heads[1:])), f"{name}: one h1 and no skipped heading levels")
    check("focus-visible" in text and "prefers-reduced-motion" in text, f"{name}: focus ring and reduced-motion rules")
    if name != "link.html":
        m = re.search(r"--text-muted:\s*(#[0-9a-fA-F]{6})", text)
        bgs = [re.search(rf"--{k}:\s*(#[0-9a-fA-F]{{6}})", text).group(1) for k in ("page", "surface-1")]
        if m:
            check(all(ratio(m.group(1), bg) >= 4.5 for bg in bgs), f"{name}: muted text is {m.group(1)}, readable on light backgrounds")

# the dark-mode muted colour and the badge colours
def tokens(block):
    return dict(re.findall(r"--([a-z0-9-]+):\s*(#[0-9a-fA-F]{6})", block))
# The dashboard's colours are the shared ones from static/ui.css, copied in when the page is built.
raw_dash = (ROOT / "dashboard.html").read_text()
check("/*__TOKENS__*/" in raw_dash and not re.search(r"--(page|accent|surface-1):", raw_dash),
      "dashboard.html defines no colours of its own (they come from static/ui.css)")
sys.path.insert(0, str(ROOT))
import fin  # noqa: E402
dash = fin.dashboard_template()
check("/*__TOKENS__*/" not in dash and fin.ui_tokens() in dash, "the built dashboard carries the shared design tokens")
dark = re.search(r':root\[data-theme="dark"\] \{(.*?)\}', dash, re.S).group(1)
dk = {k: re.search(rf"--{k}:\s*(#[0-9a-fA-F]{{6}})", dark).group(1) for k in ("page", "surface-1", "surface-2", "text-muted", "text-secondary", "accent-ink", "good-text")}
check(all(ratio(dk["text-muted"], dk[b]) >= 4.5 for b in ("page", "surface-1", "surface-2")), "muted text is readable on dark backgrounds")
check(all(ratio(dk[f], dk["surface-1"]) >= 4.5 for f in ("text-secondary", "accent-ink", "good-text")), "dashboard dark: secondary, accent and good text are readable")
chips = dict(re.findall(r"\.chip\.(action|watch|good) \{ --c: (#[0-9a-f]{6})", dash))
check(len(chips) == 3 and all(ratio(c, "#ffffff") >= 4.5 for c in chips.values()), "advice badges have white text at 4.5:1 or better")
light = re.search(r":root \{(.*?)\n\}", dash, re.S).group(1)
lk = {k: re.search(rf"--{k}:\s*(#[0-9a-fA-F]{{6}})", light).group(1) for k in ("page", "surface-1", "text-muted", "text-secondary", "accent-ink", "good-text", "critical", "accent")}
check(all(ratio(lk["text-muted"], lk[b]) >= 4.5 for b in ("page", "surface-1")), "dashboard light: muted text is readable")
check(all(ratio(lk[f], lk["surface-1"]) >= 4.5 for f in ("text-secondary", "accent-ink", "good-text", "critical")), "dashboard light: secondary, accent, good and critical text are readable")
dkc = tokens(dark)
check(all(ratio(m["on-accent"], m[k]) >= 4.5 for m in (tokens(light), dkc) for k in ("accent", "critical")), "text on the accent button and the count badge is readable in both themes")

# status messages are announced
for name, needle in (("banks.html", 'id="msg" role="status"'), ("setup.html", 'id="msg" role="status"'), ("link.html", 'id="log" role="status"')):
    check(needle in (ROOT / name).read_text(), f"{name}: messages are announced to screen readers")
srv = (ROOT / "server.py").read_text()
check('<html lang="en">' in srv and '<main class="box">' in srv, "the small sign-in and message pages have a language and a main landmark")

# the shared stylesheet's colours (used by every page, the dashboard included)
ui_light = tokens(re.search(r":root \{(.*?)\n\}", UI, re.S).group(1))
ui_dark = tokens(re.search(r':root\[data-theme="dark"\] \{(.*?)\}', UI, re.S).group(1))
ui_auto = tokens(re.search(r'@media \(prefers-color-scheme: dark\) \{(.*?)\n\}', UI, re.S).group(1))
check(ui_auto == ui_dark, f"dark by device setting and dark by choice are the same colours {set(ui_auto.items()) ^ set(ui_dark.items())}")
check(':root[data-theme="light"] { color-scheme: light; }' in dash, "choosing Light on a dark device makes scrollbars and controls light too")
check(all(ratio(ui_light[f], ui_light["surface-1"]) >= 4.5 for f in ("text-secondary", "text-muted", "accent-ink", "good-text", "critical")), "ui.css: light text colours are readable on cards")
check(all(ratio(ui_dark[f], ui_dark["surface-1"]) >= 4.5 for f in ("text-secondary", "text-muted", "accent-ink", "good-text", "critical")), "ui.css: dark text colours are readable on cards")
check(ratio(ui_light["on-accent"], ui_light["accent"]) >= 4.5 and ratio(ui_dark["on-accent"], ui_dark["accent"]) >= 4.5, "ui.css: text on the accent button is readable in both themes")

print("All checks passed." if not failed else f"{failed} check(s) failed.")
sys.exit(1 if failed else 0)
