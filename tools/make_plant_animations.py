"""Pixel-art scenes for Dumbo the Monstera's watering reminder (64x64 Tuneshine).

  thirsty-0..3.webp  a sad Monstera: leaves droop and yellow, the pot has a
                     sad face, sighs, and now and then sheds a tear.
                     0 = very dry (most wilted) .. 3 = just under the alert level
  happy.webp         just watered: drops fall, the leaves lift and green up,
                     the pot smiles, sparkles twinkle

No text, meters or icons: the plant's mood says it.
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

POT = [200, 106, 62]
POT_HI = [232, 140, 86]
POT_LO = [150, 74, 42]
FACE = [70, 26, 14]          # reads as "dark" on the terracotta
BLUSH = [255, 120, 130]
SOIL_DRY = [150, 112, 72]
SOIL_WET = [96, 60, 36]
STEM = [70, 150, 70]
STEM_DRY = [130, 130, 50]
LEAF = [40, 170, 80]
LEAF_HI = [110, 220, 120]
LEAF_VEIN = [140, 230, 150]
LEAF_DRY = [150, 156, 50]
LEAF_DRY_HI = [196, 196, 80]
LEAF_DRY_VEIN = [210, 206, 110]
DROP = [70, 160, 255]
DROP_HI = [190, 225, 255]
SPARKLE = [255, 246, 190]

POT_TOP, POT_BOTTOM = 45, 62


def ellipse(cx, cy, rx, ry):
    return ((PX - cx) / rx) ** 2 + ((PY - cy) / ry) ** 2 <= 1.0


def put(img, pts, colour):
    for x, y in pts:
        x, y = int(round(x)), int(round(y))
        if 0 <= x < N and 0 <= y < N:
            img[y, x] = colour


def mix(a, b, f):
    return np.array(a) * (1 - f) + np.array(b) * f


# --------------------------------------------------------------------------
# Pot with a face


def pot(img, soil):
    top, bottom = POT_TOP, POT_BOTTOM
    for y in range(top, bottom + 1):
        half = 15 - (y - top) * 4 / (bottom - top)
        x0, x1 = int(round(32 - half)), int(round(32 + half)) - 1
        img[y, x0:x1 + 1] = POT
        img[y, x0] = POT_HI
        img[y, x1] = POT_LO
    img[top:top + 3, 16:48] = POT_HI          # rim
    img[top + 3, 17:47] = POT_LO
    img[ellipse(32, top, 14.5, 2.2) & (PY < top + 0.5)] = soil


def face(img, mood, blink=False):
    """mood: 'sad', 'calm' or 'happy'."""
    ey = 53
    for ex in (26, 37):
        if mood == "happy":     # ^ ^ smiling eyes
            put(img, [(ex - 1, ey + 1), (ex, ey), (ex + 1, ey), (ex + 2, ey + 1)], FACE)
        elif blink or mood == "sad":   # eyes closed, lids down
            put(img, [(ex - 1, ey), (ex, ey + 1), (ex + 1, ey + 1), (ex + 2, ey)], FACE)
        else:
            img[ey:ey + 2, ex:ex + 2] = FACE
    if mood == "sad":           # brows tilted up toward the middle
        put(img, [(24, 51), (25, 51), (26, 50), (27, 50)], FACE)
        put(img, [(36, 50), (37, 50), (38, 51), (39, 51)], FACE)
        put(img, [(30, 59), (31, 58), (32, 58), (33, 58), (34, 59)], FACE)   # frown
    elif mood == "calm":
        put(img, [(31, 58), (32, 58), (33, 58)], FACE)
    else:
        put(img, [(29, 57), (30, 58), (31, 59), (32, 59), (33, 59), (34, 58), (35, 57)], FACE)
        put(img, [(23, 56), (24, 56)], BLUSH)
        put(img, [(40, 56), (41, 56)], BLUSH)


def tear(img, phase):
    """phase 0..1: a tear wells under the left eye, runs down the pot and drips off."""
    x = 25
    if phase < 0.25:
        if phase > 0.1:
            put(img, [(x, 55)], DROP)
    elif phase < 0.75:
        y = 55 + (phase - 0.25) / 0.5 * 7
        put(img, [(x, y - 1)], DROP_HI)
        put(img, [(x, y), (x, y + 1)], DROP)


# --------------------------------------------------------------------------
# Monstera


def bezier(p0, p1, p2, steps=30):
    t = np.linspace(0, 1, steps)[:, None]
    return (1 - t) ** 2 * np.array(p0) + 2 * (1 - t) * t * np.array(p1) + t ** 2 * np.array(p2)


def stem(img, base, ctrl, tip, colour):
    for x, y in bezier(base, ctrl, tip):
        put(img, [(x, y)], colour)


def _half_width(t):
    # heart-shaped outline: wide shoulders near the stem, pointed tip
    t = np.clip(t, 0, 1)
    return np.sqrt(t) * (1 - t) ** 0.85 / 0.4


def leaf(img, anchor, angle, length, width, colours, flip=1):
    """Monstera leaf from its stem attachment, pointing along angle (radians).

    Heart-shaped with a notch at the base and three split pairs (the
    fenestrations) cut in from the edge toward the midrib.
    """
    fill, hi, vein = colours
    ca, sa = np.cos(angle), np.sin(angle)
    u = (PX - anchor[0]) * ca + (PY - anchor[1]) * sa
    v = (-(PX - anchor[0]) * sa + (PY - anchor[1]) * ca) * flip
    t = u / length
    half = width * _half_width(t)
    body = (t >= 0) & (t <= 1) & (np.abs(v) <= half)
    lobes = ((t < 0.12) & (t >= -0.16) & (np.abs(v) >= width * 0.22)
             & ((t + 0.02) ** 2 / 0.14 ** 2 + (np.abs(v) - width * 0.55) ** 2 / (width * 0.42) ** 2 <= 1))
    m = body | lobes
    img[m] = fill
    img[m & (v < -half * 0.35) & (t > 0.08)] = hi
    # splits: slanted cuts from the edge, angled toward the tip
    a = np.abs(v) / np.maximum(width, 1)
    for tk in (0.30, 0.52, 0.72):
        cut = m & (np.abs(t - (tk + 0.22 * a)) < 0.022 + 0.01 * a) & (np.abs(v) > half * 0.42)
        img[cut] = 0
    img[m & (np.abs(v) < 0.55) & (t > 0.03) & (t < 0.9)] = vein


# per leaf: perky stem tip, wilted stem tip, perky angle, wilted angle, length, width
LEAVES = [
    ((19, 26), (17, 31), -2.55, 1.95, 17, 8.0),   # left, hangs down-left
    ((44, 23), (46, 31), -0.65, 1.22, 17, 8.0),   # right, hangs down-right
    ((31, 17), (33, 22), -1.62, 1.45, 16, 7.5),   # centre, bends over and hangs
]


def plant(img, droop, t, colours, stem_colour):
    """droop: 0 = perky, 1 = wilted. t: phase for sway/sigh."""
    base = (32, POT_TOP)
    for i, (tip_up, tip_down, a_up, a_down, ll, w) in enumerate(LEAVES):
        tip = (tip_up[0] * (1 - droop) + tip_down[0] * droop,
               tip_up[1] * (1 - droop) + tip_down[1] * droop)
        ctrl = ((base[0] + tip[0]) / 2, min(base[1], tip[1]) - 4 - 5 * droop)
        stem(img, base, ctrl, tip, stem_colour)
        sway = 0.05 * np.sin(t + i * 2.1)
        ang = a_up * (1 - droop) + a_down * droop + sway
        leaf(img, tip, ang, ll - 1.5 * droop, w * (1 - 0.12 * droop), colours,
             flip=1 if i != 1 else -1)


# --------------------------------------------------------------------------
# Scenes

DROOP_BY_LEVEL = {0: 1.0, 1: 0.88, 2: 0.76, 3: 0.64}


def thirsty_frames(level, frames=60):
    out = []
    base = DROOP_BY_LEVEL[level]
    dry = 0.55 + 0.45 * base   # drier = yellower
    colours = tuple(mix(a, b, dry) for a, b in
                    zip((LEAF, LEAF_HI, LEAF_VEIN), (LEAF_DRY, LEAF_DRY_HI, LEAF_DRY_VEIN)))
    stem_c = mix(STEM, STEM_DRY, dry)
    for k in range(frames):
        t = TAU * k / frames
        img = np.zeros((N, N, 3))
        pot(img, SOIL_DRY)
        sigh = 0.06 * (0.5 - 0.5 * np.cos(t))    # a slow sigh: sag a little, recover
        plant(img, min(1.0, base + sigh), t, colours, stem_c)
        face(img, "sad")
        tear(img, (k / frames * 1.0 + 0.3) % 1.0)
        out.append(img)
    return out


def happy_frames(frames=100):
    out = []
    rng = np.random.default_rng(3)
    sparkles = [(int(x), int(y), p) for x, y, p in
                zip(rng.integers(6, 58, 10), rng.integers(3, 34, 10), rng.random(10) * TAU)]
    for k in range(frames):
        t = TAU * k / frames
        img = np.zeros((N, N, 3))
        wet = k > 14
        pot(img, SOIL_WET if wet else SOIL_DRY)
        perk = min(1.0, max(0.0, (k - 12) / 20))
        perk = perk * perk * (3 - 2 * perk)        # ease in/out
        colours = tuple(mix(a, b, perk) for a, b in
                        zip((LEAF_DRY, LEAF_DRY_HI, LEAF_DRY_VEIN), (LEAF, LEAF_HI, LEAF_VEIN)))
        plant(img, droop=1 - perk, t=t * 3, colours=colours,
              stem_colour=mix(STEM_DRY, STEM, perk))
        face(img, "sad" if k < 16 else "calm" if k < 30 else "happy",
             blink=(k in (24, 25)))
        if k < 18:  # watering: drops falling into the pot
            for j, x in enumerate((22, 32, 42)):
                y = (k * 3 + j * 9) % 44
                put(img, [(x, y - 1)], DROP_HI)
                put(img, [(x, y), (x, y + 1)], DROP)
        elif k > 30:
            for x, y, p in sparkles:
                s = 0.5 + 0.5 * np.sin(t * 4 + p)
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
        sheet_src.append(ims[(0, 20, 30, 40)[level]])
    ims = save(happy_frames(), out / "happy.webp")
    sheet_src += [ims[6], ims[22], ims[60]]
    if "--preview" in sys.argv:
        sheet = Image.new("RGB", (len(sheet_src) * N * 6, N * 6))
        for i, im in enumerate(sheet_src):
            sheet.paste(im.resize((N * 6, N * 6), Image.NEAREST), (i * N * 6, 0))
        sheet.save(out / "plant-sheet.png")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "out")
