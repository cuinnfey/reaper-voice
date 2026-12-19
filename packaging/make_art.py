"""Draws the dmg art with Pillow (no external files): the app icon and the dmg window background.

    python packaging/make_art.py <out_dir>        writes icon_1024.png, background.png and background@2x.png

build_app.sh turns icon_1024.png into AppIcon.icns with sips and iconutil. Plain shapes only, so the repo carries no binary art."""
from __future__ import annotations

import math
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

BG_TOP, BG_BOTTOM = (38, 45, 66), (16, 20, 34)
ACCENT = (255, 112, 67)
WAVE = (120, 190, 255)
WHITE = (240, 244, 250)
WINDOW = (660, 400)                  # the dmg window (points)


def _gradient(size: tuple[int, int], top, bottom) -> Image.Image:
    w, h = size
    img = Image.new("RGB", size)
    d = ImageDraw.Draw(img)
    for y in range(h):
        t = y / max(1, h - 1)
        d.line([(0, y), (w, y)], fill=tuple(round(a + (b - a) * t) for a, b in zip(top, bottom)))
    return img


def icon(size: int = 1024) -> Image.Image:
    """A microphone over a waveform on a rounded dark square."""
    s = size / 1024
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    base = _gradient((size, size), BG_TOP, BG_BOTTOM).convert("RGBA")
    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).rounded_rectangle([int(40 * s), int(40 * s), int(984 * s), int(984 * s)], radius=int(200 * s), fill=255)
    img.paste(base, (0, 0), mask)
    d = ImageDraw.Draw(img)
    mid = size * 0.60
    n, x0, x1 = 27, 150 * s, 874 * s                                       # waveform bars behind and below the mic
    for i in range(n):
        x = x0 + (x1 - x0) * i / (n - 1)
        env = math.sin(math.pi * i / (n - 1))
        h = (40 + 190 * env * (0.55 + 0.45 * math.sin(i * 1.7))) * s
        d.rounded_rectangle([x - 9 * s, mid - h, x + 9 * s, mid + h], radius=int(9 * s), fill=WAVE + (255,))
    cx = size / 2                                                          # the mic: capsule, cradle, stand
    d.rounded_rectangle([cx - 105 * s, 190 * s, cx + 105 * s, 560 * s], radius=int(105 * s), fill=ACCENT + (255,), outline=WHITE + (255,), width=int(14 * s))
    for k in range(3):
        y = (270 + 70 * k) * s
        d.line([cx - 55 * s, y, cx + 55 * s, y], fill=WHITE + (170,), width=int(10 * s))
    d.arc([cx - 190 * s, 330 * s, cx + 190 * s, 690 * s], start=20, end=160, fill=WHITE + (255,), width=int(22 * s))
    d.line([cx, 690 * s, cx, 790 * s], fill=WHITE + (255,), width=int(22 * s))
    d.line([cx - 90 * s, 800 * s, cx + 90 * s, 800 * s], fill=WHITE + (255,), width=int(26 * s))
    return img


def background(scale: int = 1) -> Image.Image:
    """660 x 400 window: a dark gradient, a hint line and a big arrow from the app (left) to Applications (right)."""
    w, h = WINDOW[0] * scale, WINDOW[1] * scale
    img = _gradient((w, h), BG_TOP, BG_BOTTOM)
    d = ImageDraw.Draw(img)
    y, x0, x1 = 190 * scale, 255 * scale, 405 * scale                      # the icons sit at x=165 and x=495, y=190
    d.line([x0, y, x1 - 26 * scale, y], fill=ACCENT, width=10 * scale)
    d.polygon([(x1, y), (x1 - 40 * scale, y - 30 * scale), (x1 - 40 * scale, y + 30 * scale)], fill=ACCENT)
    try:
        font = ImageFont.truetype("/System/Library/Fonts/Helvetica.ttc", 20 * scale)
        small = ImageFont.truetype("/System/Library/Fonts/Helvetica.ttc", 14 * scale)
    except OSError:
        font = small = ImageFont.load_default()
    for text, yy, f, col in (("Drag REAPER Voice onto Applications", 40 * scale, font, WHITE),
                             ("Then open it from Applications. First open: System Settings > Privacy & Security > Open Anyway.", 340 * scale, small, (170, 180, 200))):
        box = d.textbbox((0, 0), text, font=f)
        d.text(((w - (box[2] - box[0])) / 2, yy), text, font=f, fill=col)
    return img


def main(out: str) -> None:
    d = Path(out)
    d.mkdir(parents=True, exist_ok=True)
    icon(1024).save(d / "icon_1024.png")
    background(1).save(d / "background.png")
    background(2).save(d / "background@2x.png")
    print("wrote", d / "icon_1024.png", d / "background.png", d / "background@2x.png")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "build/art")
