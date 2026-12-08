"""Pixel-art app icon for the web app's home-screen shortcut.

A 36x36 "LED matrix": a beamed music note with a soft shadow over the busy
light's red-to-purple drift, plus a few sparkles. Each cell is drawn as a
round, glowing LED.

Writes web/icon-180.png (iOS), icon-192.png and icon-512.png (Android/PWA),
and favicon.png.

Usage: python tools/make_icon.py [OUT_DIR]     (default: web/)
Needs: pillow, numpy
"""
import sys
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

G = 36
Y, X = np.mgrid[0:G, 0:G] + 0.5

RED = np.array([255, 78, 96])
VIOLET = np.array([116, 72, 255])
NOTE = np.array([255, 246, 236])
SHADOW = np.array([70, 24, 120])
SPARKLE = np.array([255, 236, 170])


def note_mask(dx=0.0, dy=0.0):
    x, y = X - dx, Y - dy
    m = np.zeros((G, G), bool)
    # note heads: tilted ellipses
    for cx, cy in ((11.6, 26.0), (22.6, 23.6)):
        u, v = (x - cx), (y - cy)
        a = -0.45
        ru, rv = u * np.cos(a) - v * np.sin(a), u * np.sin(a) + v * np.cos(a)
        m |= (ru / 4.3) ** 2 + (rv / 3.1) ** 2 <= 1
    # stems
    m |= (x >= 14.2) & (x <= 16.4) & (y >= 9.5) & (y <= 26)
    m |= (x >= 25.2) & (x <= 27.4) & (y >= 7.2) & (y <= 23.5)
    # beam: a slanted band from the first stem to the second
    top = 9.6 - (x - 14.2) * (2.4 / 13.2)
    m |= (x >= 14.2) & (x <= 27.4) & (y >= top) & (y <= top + 3.6)
    return m


def matrix() -> np.ndarray:
    t = np.clip((X * 0.55 + Y * 0.45) / G, 0, 1)[..., None]
    img = RED * (1 - t) + VIOLET * t
    img *= (0.82 + 0.18 * np.cos((X - 8) / 9) * np.cos((Y - 6) / 11))[..., None]  # gentle drift
    img[note_mask(1.3, 1.3)] = SHADOW
    img[note_mask()] = NOTE
    for sx, sy, big in ((6, 7, True), (30, 29, False), (8, 31, False), (31, 13, False)):
        img[sy, sx] = SPARKLE
        if big:
            for ox, oy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                img[sy + oy, sx + ox] = SPARKLE * 0.8
    return np.clip(img, 0, 255)


def render(cells: np.ndarray, size: int, dots: bool = True) -> Image.Image:
    """Draw the matrix at `size` px: round LEDs with a soft glow on near-black."""
    scale = 4  # supersample for smooth dots
    big = size * scale
    cell = big / G
    base = Image.new("RGB", (big, big), (12, 10, 20))
    draw = ImageDraw.Draw(base)
    for j in range(G):
        for i in range(G):
            c = tuple(int(v) for v in cells[j, i])
            if dots:
                r = cell * 0.43
                cx, cy = (i + 0.5) * cell, (j + 0.5) * cell
                draw.ellipse([cx - r, cy - r, cx + r, cy + r], fill=c)
            else:
                draw.rectangle([i * cell, j * cell, (i + 1) * cell, (j + 1) * cell], fill=c)
    if dots:
        glow = base.filter(ImageFilter.GaussianBlur(cell * 0.9))
        base = Image.blend(base, glow, 0.0)
        arr = np.asarray(base, float) + np.asarray(glow, float) * 0.55
        base = Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8))
    return base.resize((size, size), Image.LANCZOS)


def main(out_dir: str) -> None:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    cells = matrix()
    render(cells, 180).save(out / "icon-180.png", optimize=True)
    render(cells, 192).save(out / "icon-192.png", optimize=True)
    render(cells, 512).save(out / "icon-512.png", optimize=True)
    render(cells, 72, dots=False).save(out / "favicon.png", optimize=True)
    for f in ("icon-180.png", "icon-192.png", "icon-512.png", "favicon.png"):
        print(f, (out / f).stat().st_size // 1024, "kB")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else str(Path(__file__).resolve().parent.parent / "web"))
