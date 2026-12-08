"""Pixel-art plant scenes for Dumbo's watering reminder (64x64 Tuneshine).

  thirsty-0..3.webp  drooping elephant-ear plant in dry, cracked soil with a
                     pulsing water drop; a side meter shows soil moisture
                     (0 = almost empty .. 3 = just under the alert level)
  happy.webp         just watered: drops fall, the soil darkens, the leaves
                     perk up and sparkles twinkle

LED-friendly: black background, saturated colours, no dark dithers, every
visible detail at channel values >= ~60, lossless WebP.

Usage: python tools/make_plant_animations.py OUT_DIR [--preview]
Needs: pillow, numpy
"""
import sys
from pathlib import Path

import numpy as np
from PIL import Image

N = 64
Y, X = np.mgrid[0:N, 0:N]
PX, PY = X + 0.5, Y + 0.5
TAU = 2 * np.pi

POT = [196, 104, 60]
POT_HI = [226, 136, 82]
POT_LO = [150, 74, 42]
SOIL_DRY = [150, 112, 72]
SOIL_CRACK = [96, 66, 40]
SOIL_WET = [92, 58, 36]
STEM = [70, 140, 64]
LEAF = [64, 176, 84]
LEAF_HI = [128, 220, 120]
LEAF_VEIN = [40, 120, 60]
LEAF_DRY = [150, 160, 64]
LEAF_DRY_HI = [190, 196, 96]
LEAF_DRY_VEIN = [110, 116, 44]
DROP = [64, 156, 255]
DROP_HI = [200, 230, 255]
DROP_DIM = [30, 80, 150]
METER_FRAME = [80, 90, 110]
METER_FILL = [240, 168, 40]
SPARKLE = [255, 246, 190]


def ellipse(cx, cy, rx, ry):
    return ((PX - cx) / rx) ** 2 + ((PY - cy) / ry) ** 2 <= 1.0


def put(img, pts, colour):
    for x, y in pts:
        x, y = int(round(x)), int(round(y))
        if 0 <= x < N and 0 <= y < N:
            img[y, x] = colour


def pot(img, soil, cracks):
    top, bottom = 45, 61
    for y in range(top, bottom + 1):
        half = 13 - (y - top) * 4 / (bottom - top)
        x0, x1 = int(round(32 - half)), int(round(32 + half)) - 1
        img[y, x0:x1 + 1] = POT
        img[y, x0] = POT_HI
        img[y, x1] = POT_LO
    img[top:top + 3, 18:46] = POT_HI          # rim
    img[top + 3, 19:45] = POT_LO
    soil_mask = ellipse(32, top, 12.5, 2.2) & (PY < top + 0.5)
    img[soil_mask] = soil
    if cracks:
        put(img, [(25, top - 1), (26, top), (36, top - 1), (37, top - 1), (38, top)], SOIL_CRACK)


def bezier(p0, p1, p2, steps=24):
    t = np.linspace(0, 1, steps)[:, None]
    return (1 - t) ** 2 * np.array(p0) + 2 * (1 - t) * t * np.array(p1) + t ** 2 * np.array(p2)


def stem(img, base, ctrl, tip, colour):
    for x, y in bezier(base, ctrl, tip):
        put(img, [(x - 0.5, y), (x + 0.5, y)], colour)


def leaf(img, anchor, angle, length, width, colours):
    """Elephant-ear leaf hanging from anchor, pointing along angle (radians)."""
    fill, hi, vein = colours
    ca, sa = np.cos(angle), np.sin(angle)
    u = (PX - anchor[0]) * ca + (PY - anchor[1]) * sa      # along the leaf
    v = -(PX - anchor[0]) * sa + (PY - anchor[1]) * ca     # across
    t = u / length
    # broad near the stem, tapering to a point; two lobes behind the anchor
    half = width * np.where(t < 0.35, 0.75 + 0.7 * t / 0.35, 1.45 * (1 - t) / 0.65)
    body = (t >= -0.12) & (t <= 1.0) & (np.abs(v) <= np.maximum(half, 0))
    lobes = (t < 0.05) & (t >= -0.28) & (np.abs(v) <= width * 0.9) & (np.abs(v) >= width * 0.15)
    m = body | lobes
    img[m] = fill
    img[m & (v < -width * 0.35)] = hi
    img[m & (np.abs(v) < 0.6) & (t > 0.02) & (t < 0.9)] = vein


def plant(img, droop, t, colours):
    """droop: 0 = perky, 1 = wilted. t: phase for a gentle sway."""
    sway = 0.06 * np.sin(t)
    base = (32, 44)
    # per leaf: perky stem tip, wilted stem tip, perky angle, wilted angle, length, width
    # (angles in image space: 0 = right, +pi/2 = down). Wilted stems still arch
    # up and out; the leaves hang down over the rim.
    specs = [
        ((24, 30), (22, 33), -2.35, 2.05, 15, 6.5),   # left
        ((33, 25), (35, 30), -1.57, 1.30, 15, 6.0),   # centre
        ((41, 31), (43, 34), -0.80, 1.00, 14, 6.0),   # right
    ]
    for i, (tip_up, tip_down, a_up, a_down, ll, w) in enumerate(specs):
        tip = (tip_up[0] * (1 - droop) + tip_down[0] * droop,
               tip_up[1] * (1 - droop) + tip_down[1] * droop)
        bow = (-4, 0, 4)[i] * (1 + droop)
        ctrl = ((base[0] + tip[0]) / 2 + bow, min(base[1], tip[1]) - 2 * droop)
        stem(img, base, ctrl, tip, STEM if droop < 0.5 else LEAF_DRY_VEIN)
        ang = a_up * (1 - droop) + a_down * droop
        leaf(img, tip, ang + sway * (1 if i % 2 else -1), ll - 2 * droop, w * (1 - 0.15 * droop), colours)


def drop_icon(img, cx, cy, colour, hi):
    body = ellipse(cx, cy + 2, 3.2, 3.2) | (
        (PY >= cy - 4) & (PY <= cy + 2) & (np.abs(PX - cx) <= (PY - (cy - 4)) * 0.55))
    img[body] = colour
    put(img, [(cx - 2, cy + 1), (cx - 2, cy + 2), (cx - 1, cy)], hi)


def meter(img, level):
    """Vertical moisture meter on the left; level 0..4 segments."""
    x0, x1, y0, y1 = 3, 7, 14, 42
    img[y0, x0:x1 + 1] = METER_FRAME
    img[y1, x0:x1 + 1] = METER_FRAME
    img[y0:y1 + 1, x0] = METER_FRAME
    img[y0:y1 + 1, x1] = METER_FRAME
    seg = (y1 - y0 - 1) // 4
    for s in range(level):
        ya = y1 - 1 - (s + 1) * seg + 2
        img[ya:ya + seg - 1, x0 + 1:x1] = METER_FILL


def thirsty_frames(level, frames=40):
    out = []
    for k in range(frames):
        t = TAU * k / frames
        img = np.zeros((N, N, 3))
        pot(img, SOIL_DRY, cracks=True)
        plant(img, droop=1.0, t=t, colours=(LEAF_DRY, LEAF_DRY_HI, LEAF_DRY_VEIN))
        pulse = 0.5 + 0.5 * np.cos(t * 2)
        drop_icon(img, 52, 10, DROP if pulse > 0.35 else DROP_DIM, DROP_HI if pulse > 0.35 else DROP_DIM)
        meter(img, level)
        out.append(img)
    return out


def happy_frames(frames=60):
    out = []
    rng = np.random.default_rng(3)
    sparkles = [(int(x), int(y), p) for x, y, p in
                zip(rng.integers(10, 56, 9), rng.integers(4, 30, 9), rng.random(9) * TAU)]
    for k in range(frames):
        t = TAU * k / frames
        img = np.zeros((N, N, 3))
        wet = k > 12
        pot(img, SOIL_WET if wet else SOIL_DRY, cracks=not wet)
        perk = min(1.0, max(0.0, (k - 10) / 18))
        droop = 1 - perk
        colours = tuple(np.array(a) * (1 - perk) + np.array(b) * perk for a, b in
                        zip((LEAF_DRY, LEAF_DRY_HI, LEAF_DRY_VEIN), (LEAF, LEAF_HI, LEAF_VEIN)))
        plant(img, droop=droop, t=t * 2, colours=colours)
        if k < 16:  # watering: drops falling into the pot
            for j, x in enumerate((26, 32, 38)):
                y = (k * 3 + j * 7) % 40
                if y < 42:
                    put(img, [(x, y), (x, y + 1)], DROP)
                    put(img, [(x, y - 1)], DROP_DIM)
        else:
            for x, y, p in sparkles:
                s = 0.5 + 0.5 * np.sin(t * 3 + p)
                if s > 0.55:
                    put(img, [(x, y)], SPARKLE)
                    if s > 0.85:
                        put(img, [(x - 1, y), (x + 1, y), (x, y - 1), (x, y + 1)], SPARKLE)
        out.append(img)
    return out


def save(frames, path, ms=100):
    ims = [Image.fromarray(np.clip(f, 0, 255).astype(np.uint8), "RGB") for f in frames]
    ims[0].save(path, save_all=True, append_images=ims[1:], duration=ms, loop=0,
                format="WEBP", lossless=True, quality=100, method=6)
    print(f"{path.name}: {path.stat().st_size / 1024:.1f} kB, {len(ims)} frames")
    return ims


def main(out_dir):
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    sheet_src = []
    for level in range(4):
        ims = save(thirsty_frames(level), out / f"thirsty-{level}.webp")
        sheet_src.append(ims[0])
    ims = save(happy_frames(), out / "happy.webp")
    sheet_src += [ims[5], ims[20], ims[45]]
    if "--preview" in sys.argv:
        sheet = Image.new("RGB", (len(sheet_src) * N * 6, N * 6))
        for i, im in enumerate(sheet_src):
            sheet.paste(im.resize((N * 6, N * 6), Image.NEAREST), (i * N * 6, 0))
        sheet.save(out / "plant-sheet.png")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "out")
