"""Generate crisp pixel-art idle animations for the 64x64 Tuneshine panel.

Designed for an LED grid, where every pixel is a visible dot:
  * small fixed palettes per scene, no soft blending
  * ordered (Bayer) dithering for in-between shades; the pattern is fixed
    to the pixel grid, so it doesn't crawl or shimmer
  * hard, pixel-aligned shapes (sun, hills, pines, moon, stars)
  * saved as lossless WebP, so no compression blur
  * no red/purple, so nothing reads as the "busy" light

Each scene loops seamlessly (phase t runs 0..2pi).

Usage: python tools/make_idle_animations.py OUT_DIR [--preview]
Needs: pillow, numpy
"""
import sys
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

N = 64
FRAMES = 96          # 96 x 100 ms = 9.6 s loop
FRAME_MS = 100
TAU = 2 * np.pi
Y, X = np.mgrid[0:N, 0:N]
yy, xx = Y / (N - 1), X / (N - 1)

_B4 = np.array([[0, 8, 2, 10], [12, 4, 14, 6], [3, 11, 1, 9], [15, 7, 13, 5]]) / 16 + 1 / 32
BAYER = np.tile(_B4, (N // 4, N // 4))


def dither(v, palette):
    """Ordered-dither a [0,1] field onto a small palette -> HxWx3 floats."""
    pal = np.asarray(palette, dtype=float)
    x = np.clip(v, 0, 1) * (len(pal) - 1)
    idx = np.clip(np.floor(x + BAYER), 0, len(pal) - 1).astype(int)
    return pal[idx]


def paint(img, mask, colour):
    img[mask] = colour
    return img


def disc(cx, cy, r):
    return (X - cx) ** 2 + (Y - cy) ** 2 <= r * r


def step(v, n):
    """Quantise a 0..1 value to n discrete steps (keeps motion crisp)."""
    return np.round(v * (n - 1)) / (n - 1)


# --------------------------------------------------------------------------
# Scenes


def ocean(t):
    """Banded waves rolling toward you, with foam on each crest."""
    pal = [[10, 40, 92], [12, 56, 112], [16, 84, 140], [28, 124, 168], [52, 168, 188], [96, 204, 204]]
    # perspective: bands get taller toward the bottom
    depth = yy ** 1.6
    p = depth * 5 + 0.18 * np.sin(TAU * xx * 1.0 + t) + 0.08 * np.sin(TAU * xx * 2 - 2 * t)
    phase = np.mod(p - t / TAU, 1.0)
    v = 0.15 + 0.85 * (0.35 * depth + 0.65 * phase)
    img = dither(v, pal)
    foam = (phase > 0.93) & (Y > 6)
    return paint(img, foam, [210, 240, 240])


def sunrise(t):
    """Banded dawn sky, a crisp sun bobbing at the horizon, layered hills."""
    sky = [[22, 26, 64], [34, 52, 108], [66, 92, 142], [150, 140, 120], [232, 168, 80], [250, 204, 112]]
    horizon = 44
    v = np.clip(Y / horizon, 0, 1) ** 1.3 + 0.03 * np.sin(TAU * xx + t)
    img = dither(v, sky)
    cy = horizon - 4 + round(2 * np.sin(t))
    img = paint(img, disc(32, cy, 10), [255, 196, 84])          # halo ring
    img = paint(img, disc(32, cy, 9), [255, 226, 128])
    img = paint(img, disc(32, cy, 6), [255, 244, 196])           # hot core
    far = 46 + np.round(3 * np.sin(TAU * xx * 1.3 + 1.0) + 2 * np.sin(TAU * xx * 3.1)).astype(int)
    near = 53 + np.round(4 * np.sin(TAU * xx * 0.8 + 2.4) + 1.5 * np.sin(TAU * xx * 4.7)).astype(int)
    img = paint(img, Y >= far, [60, 70, 104])
    img = paint(img, Y >= near, [0, 0, 0])      # silhouette: dark greys vanish on LEDs
    return img


_rng = np.random.default_rng(11)
_STARS = [(int(x), int(y), int(s), p) for x, y, s, p in
          zip(_rng.integers(0, N, 60), _rng.integers(0, 40, 60), _rng.integers(1, 4, 60),
              _rng.random(60) * TAU)]


def twinkle(img, t, stars, levels):
    for x, y, speed, phase in stars:
        lvl = int(step(0.5 + 0.5 * np.sin(speed * t + phase), len(levels)) * (len(levels) - 1))
        if levels[lvl] is not None:
            img[y, x] = levels[lvl]
    return img


def pine(img, cx, base, h, colour):
    """Pixel pine: stacked, stepped triangles."""
    for r in range(h):
        y = base - h + r
        tier = r % (h // 3 + 1)
        half = 1 + (r // 2) // 2 + tier // 2
        x0, x1 = max(0, cx - half), min(N - 1, cx + half)
        if 0 <= y < N:
            img[y, x0:x1 + 1] = colour
    img[base - 1:base + 2, cx] = colour  # trunk
    return img


def forest(t):
    """Aurora ribbons over a pine ridge."""
    # black sky (no dark dither), teal glow behind the ridge so pines read
    img = np.zeros((N, N, 3))
    img[Y >= 42] = [12, 52, 50]
    img[Y >= 49] = [20, 80, 72]
    img[Y >= 55] = [30, 112, 96]
    img = twinkle(img, t, _STARS[:30], [None, [90, 110, 150], [170, 190, 230]])
    a = np.zeros((N, N))
    for k, (speed, height, width) in enumerate([(1, 0.30, 0.05), (-1, 0.42, 0.06), (1, 0.55, 0.04)]):
        centre = height + 0.07 * np.sin(TAU * xx * (1 + 0.35 * k) + speed * t + k)
        band = np.exp(-((yy - centre) ** 2) / (2 * width ** 2))
        shimmer = 0.65 + 0.35 * np.sin(TAU * 2.5 * xx - speed * 2 * t + k * 1.7)
        a = np.maximum(a, band * shimmer)
    lvl = np.clip(np.floor(np.clip(a, 0, 1) * 3 + BAYER), 0, 3).astype(int)
    for i, col in enumerate([[18, 96, 74], [32, 160, 110], [110, 226, 150]], start=1):
        img = paint(img, lvl == i, col)
    img = paint(img, Y >= 60, [0, 0, 0])
    for cx, h in [(4, 14), (13, 20), (22, 12), (31, 17), (41, 22), (50, 13), (59, 18)]:
        img = pine(img, cx, 61, h, [0, 0, 0])
    return img


def night(t):
    """Crescent moon, twinkling stars, and a shooting star once per loop."""
    # flat steps from black to a visible blue: dark dithers break up on LEDs
    img = np.zeros((N, N, 3))
    img[Y >= 38] = [14, 22, 64]
    img[Y >= 46] = [22, 34, 92]
    img[Y >= 52] = [32, 48, 124]
    img = twinkle(img, t, _STARS, [[60, 70, 120], [130, 140, 190], [235, 240, 255]])
    hills = 54 + np.round(3 * np.sin(TAU * xx * 1.1 + 0.6) + 1.5 * np.sin(TAU * xx * 3.3)).astype(int)
    img = paint(img, Y >= hills, [0, 0, 0])
    moon = disc(46, 15, 8) & ~disc(49, 12, 7)
    img = paint(img, disc(46, 15, 9) & ~disc(49, 12, 7) & ~moon, [50, 60, 100])  # faint rim
    img = paint(img, moon, [240, 236, 206])
    # shooting star during the first 15% of the loop
    u = (t / TAU) / 0.15
    if 0 <= u <= 1:
        hx, hy = 6 + u * 34, 4 + u * 17
        for i, col in enumerate([[255, 255, 255], [190, 200, 230], [120, 130, 170], [70, 80, 120]]):
            px, py = int(round(hx - i * 2)), int(round(hy - i * 1))
            if 0 <= px < N and 0 <= py < N:
                img[py, px] = col
                if i < 2 and px + 1 < N:
                    img[py, px + 1] = col
    return img


VARIANTS = {"ocean": ocean, "sunrise": sunrise, "forest": forest, "night": night}


# --------------------------------------------------------------------------
# Output


def frames_for(fn):
    return [Image.fromarray(np.clip(fn(TAU * k / FRAMES), 0, 255).astype(np.uint8), "RGB")
            for k in range(FRAMES)]


def led(frame, scale=5, gap=1):
    img = Image.new("RGB", (N * scale, N * scale), (12, 12, 14))
    d = ImageDraw.Draw(img)
    px = frame.load()
    for y in range(N):
        for x in range(N):
            x0, y0 = x * scale + gap, y * scale + gap
            d.ellipse([x0, y0, x0 + scale - 2 * gap, y0 + scale - 2 * gap], fill=px[x, y])
    return img


def main(out_dir):
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    frames = {}
    for name, fn in VARIANTS.items():
        fr = frames_for(fn)
        frames[name] = fr
        path = out / f"{name}.webp"
        fr[0].save(path, save_all=True, append_images=fr[1:], duration=FRAME_MS,
                   loop=0, format="WEBP", lossless=True, quality=100, method=6)
        print(f"{path.name}: {path.stat().st_size / 1024:.1f} kB (lossless)")
    if "--preview" in sys.argv:
        scale, pad = 4, 20
        w = len(VARIANTS) * N * scale + (len(VARIANTS) + 1) * pad
        h = N * scale + 2 * pad + 16
        pv = []
        for k in range(0, FRAMES, 2):
            c = Image.new("RGB", (w, h), (24, 24, 28))
            d = ImageDraw.Draw(c)
            for i, name in enumerate(VARIANTS):
                x = pad + i * (N * scale + pad)
                c.paste(led(frames[name][k], scale), (x, pad))
                d.text((x, pad + N * scale + 4), name, fill=(200, 200, 205))
            pv.append(c)
        gif = out / "idle-preview.gif"
        pv[0].save(gif, save_all=True, append_images=pv[1:], duration=FRAME_MS * 2,
                   loop=0, optimize=True)
        print(f"{gif.name}: {gif.stat().st_size / 1024:.1f} kB")
        # a still at 1:1 pixels x8 for close inspection
        still = Image.new("RGB", (len(VARIANTS) * N * 8, N * 8))
        for i, name in enumerate(VARIANTS):
            still.paste(frames[name][4].resize((N * 8, N * 8), Image.NEAREST), (i * N * 8, 0))
        still.save(out / "idle-still.png")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "out")
