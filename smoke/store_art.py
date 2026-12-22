"""App Store header (3840x1646) and search-results (3840x2560) art from the icon and the Mac pictures:
    python smoke/store_art.py <folder with store-*.png from mac_store_shots.py> <output folder>
Key art stays inside Apple's safe areas (header 1646x661, search results 2168x1030, both centered)."""
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

ROOT = Path(__file__).resolve().parent.parent
shots, out = Path(sys.argv[1]), Path(sys.argv[2])
out.mkdir(parents=True, exist_ok=True)
icon = Image.open(ROOT / "apple/RexBank/Resources/Assets.xcassets/AppIcon.appiconset/icon-1024.png").convert("RGBA")
TOP, BOTTOM = (79, 70, 229), (49, 46, 129)   # the app's indigo, light to deep


def font(size, weight="Bold"):
    f = ImageFont.truetype("/System/Library/Fonts/SFNS.ttf", size)
    try:
        f.set_variation_by_name(weight)
    except Exception:
        pass
    return f


def background(w, h):
    img = Image.new("RGB", (w, h))
    d = ImageDraw.Draw(img)
    for y in range(h):
        t = y / h
        d.line([(0, y), (w, y)], fill=tuple(round(a + (b - a) * t) for a, b in zip(TOP, BOTTOM)))
    glow = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    ImageDraw.Draw(glow).ellipse([-w * 0.1, -h * 0.5, w * 0.55, h * 0.7], fill=(140, 132, 255, 70))
    return Image.alpha_composite(img.convert("RGBA"), glow.filter(ImageFilter.GaussianBlur(h // 6)))


def rounded(im, radius):
    mask = Image.new("L", im.size, 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, *im.size], radius, fill=255)
    im = im.convert("RGBA"); im.putalpha(mask)
    return im


def shadowed(canvas, im, xy, blur=50, dy=30):
    sh = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    ImageDraw.Draw(sh).rounded_rectangle([xy[0], xy[1] + dy, xy[0] + im.width, xy[1] + im.height + dy], 40, fill=(10, 8, 60, 140))
    canvas.alpha_composite(sh.filter(ImageFilter.GaussianBlur(blur)))
    canvas.alpha_composite(im, xy)


def wrap(text, f, width):
    lines, line = [], ""
    for word in text.split():
        trial = (line + " " + word).strip()
        if f.getlength(trial) <= width:
            line = trial
        else:
            lines.append(line); line = word
    return lines + [line]


# --- header: 3840 x 1646; the icon, name and idea in the centered 1646 x 661 safe area ------------------------------
W, H = 3840, 1646
c = background(W, H)
# soft app pictures bleeding off both sides (outside the safe area, so nothing important is cropped away)
for name, x, rot in (("store-4-spending.png", -520, 6), ("store-2-month-plan.png", W - 900, -6)):
    p = rounded(Image.open(shots / name).resize((1500, 938), Image.LANCZOS), 40)
    p.putalpha(p.getchannel("A").point(lambda v: int(v * 0.35)))
    c.alpha_composite(p.rotate(rot, expand=True, resample=Image.BICUBIC), (x, 330))
d = ImageDraw.Draw(c)
sx, sy, sw, sh = 1097, 493, 1646, 661
ic = rounded(icon.resize((300, 300), Image.LANCZOS), 70)
shadowed(c, ic, (sx, sy + (sh - 300) // 2), 30, 16)
tx = sx + 300 + 56
d.text((tx, sy + 70), "RexBank", font=font(170), fill="white")
for i, line in enumerate(("Your household finances,", "on a server you own.")):
    d.text((tx, sy + 290 + i * 100), line, font=font(78, "Medium"), fill=(224, 222, 255))
c.convert("RGB").save(out / "header-3840x1646.png")

# --- search results: 3840 x 2560; text left, the app right, inside the centered 2168 x 1030 safe area --------------
W, H = 3840, 2560
c = background(W, H)
sx, sy, sw, sh = 836, 765, 2168, 1030
d = ImageDraw.Draw(c)
ic = rounded(icon.resize((190, 190), Image.LANCZOS), 44)
shadowed(c, ic, (sx, sy), 24, 12)
d.text((sx + 230, sy + 30), "RexBank", font=font(110), fill="white")
head = font(122)
for i, line in enumerate(wrap("Household budgeting and money tracking", head, 920)):
    d.text((sx, sy + 270 + i * 150), line, font=head, fill="white")
sub = font(62, "Medium")
for i, line in enumerate(wrap("Spending, plans, goals and forecasts for everyone at home.", sub, 920)):
    d.text((sx, sy + 270 + 3 * 150 + 40 + i * 82), line, font=sub, fill=(224, 222, 255))
# the cards only (no sidebar), so the numbers stay readable at search-result size
app = rounded(Image.open(shots / "store-1-today.png").crop((600, 110, 2720, 1160)).resize((1160, 574), Image.LANCZOS), 36)
shadowed(c, app, (sx + sw - 1160, sy + (sh - 574) // 2), 50, 30)
c.convert("RGB").save(out / "search-results-3840x2560.png")
print("done")
