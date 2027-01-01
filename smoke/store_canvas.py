"""Puts each Mac window picture from smoke/apple_app.py (STORE_SHOTS=1) on a 2880x1800 canvas, the largest size the
Mac App Store takes for screenshots:  python smoke/store_canvas.py <folder with the window pictures>"""
import sys
from pathlib import Path

from PIL import Image, ImageDraw

W, H = 2880, 1800
for f in sorted(Path(sys.argv[1]).glob("store-*.png")):
    win = Image.open(f).convert("RGBA")
    scale = min((W * 0.86) / win.width, (H * 0.86) / win.height)
    win = win.resize((round(win.width * scale), round(win.height * scale)), Image.LANCZOS)
    canvas = Image.new("RGB", (W, H))
    top, bottom = (232, 233, 252), (196, 198, 246)   # soft indigo, matching the app's accent
    d = ImageDraw.Draw(canvas)
    for y in range(H):
        t = y / H
        d.line([(0, y), (W, y)], fill=tuple(round(a + (b - a) * t) for a, b in zip(top, bottom)))
    x, y = (W - win.width) // 2, (H - win.height) // 2
    shadow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    ImageDraw.Draw(shadow).rounded_rectangle([x, y + 24, x + win.width, y + win.height + 24], 28, fill=(30, 30, 80, 70))
    from PIL import ImageFilter
    canvas.paste(shadow, (0, 0), shadow.filter(ImageFilter.GaussianBlur(40)))
    mask = Image.new("L", win.size, 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, win.width, win.height], 24, fill=255)
    canvas.paste(win, (x, y), mask)
    canvas.save(f.with_name(f.stem + "-2880x1800.png"))
    print(f.name, "->", W, "x", H)
