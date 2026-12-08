"""A sleeping Russian Blue for the 64x64 Tuneshine, who sometimes wakes up and yawns.

Pixel art drawn in code: hard pixel-aligned shapes, a 1px darker outline so
the silhouette reads on an LED grid, a small fixed palette, lossless WebP.

Timeline (one loop, ~129 s):
  * sleeping 120 s at 5 fps: breathing, zzz drifting up, a tail flick and an
    ear twitch now and then
  * waking 9 s at 10 fps: ear twitch, head lifts, green eyes open, big yawn,
    blink, settles back down

Animated WebP keeps per-frame durations, so the long sleep costs little.

Usage: python tools/make_cat_animation.py OUT_DIR [--preview]
Needs: pillow, numpy
"""
import sys
from pathlib import Path

import numpy as np
from PIL import Image

N = 64
Y, X = np.mgrid[0:N, 0:N]
PX, PY = X + 0.5, Y + 0.5  # pixel centres

_B4 = np.array([[0, 8, 2, 10], [12, 4, 14, 6], [3, 11, 1, 9], [15, 7, 13, 5]]) / 16 + 1 / 32
BAYER = np.tile(_B4, (N // 4, N // 4))

# Palette -----------------------------------------------------------------
WINDOW_FRAME = [110, 86, 60]
WINDOW_SILL = [140, 110, 74]
WINDOW_SKY = [18, 28, 78]
WINDOW_SKY_LOW = [28, 44, 112]
MOON = [240, 236, 200]
STAR = [200, 210, 255]
CUSHION = [150, 108, 52]
CUSHION_HI = [182, 140, 72]
CUSHION_LO = [112, 78, 38]
CUSHION_SEAM = [96, 66, 32]

# Charcoal coat with a hint of blue. On a black room the silhouette is kept
# readable by a silver rim (outside edge) instead of a dark outline; dark
# lines only separate parts inside the cat.
COAT = [60, 66, 80]
COAT_HI = [104, 112, 132]      # silver tips
COAT_LO = [44, 48, 60]
RIM = [84, 92, 110]
INNER_LINE = [30, 33, 42]
MUZZLE = [76, 82, 98]
EAR_IN = [124, 94, 106]
NOSE = [128, 96, 110]
LID = [22, 24, 30]
EYE = [104, 204, 96]
EYE_HI = [196, 240, 180]
PUPIL = [18, 36, 22]
MOUTH = [86, 36, 50]
TONGUE = [206, 116, 132]
TOOTH = [236, 236, 240]
WHISKER = [110, 118, 138]
ZZZ = [[180, 196, 236], [120, 136, 182], [72, 82, 124]]


# Shape helpers -------------------------------------------------------------

def ellipse(cx, cy, rx, ry):
    return ((PX - cx) / rx) ** 2 + ((PY - cy) / ry) ** 2 <= 1.0


def triangle(a, b, c):
    def side(p, q):
        return (PX - q[0]) * (p[1] - q[1]) - (p[0] - q[0]) * (PY - q[1])
    d1, d2, d3 = side(a, b), side(b, c), side(c, a)
    neg = (d1 < 0) | (d2 < 0) | (d3 < 0)
    pos = (d1 > 0) | (d2 > 0) | (d3 > 0)
    return ~(neg & pos)


def grow(mask):
    g = mask.copy()
    g[1:, :] |= mask[:-1, :]
    g[:-1, :] |= mask[1:, :]
    g[:, 1:] |= mask[:, :-1]
    g[:, :-1] |= mask[:, 1:]
    return g


def put(img, pts, colour):
    for x, y in pts:
        if 0 <= x < N and 0 <= y < N:
            img[y, x] = colour


Z_BIG = ["####", "..#.", ".#..", "####"]
Z_SMALL = ["###", ".#.", "###"]


def glyph(img, rows, x0, y0, colour):
    for dy, row in enumerate(rows):
        for dx, ch in enumerate(row):
            if ch == "#":
                put(img, [(x0 + dx, y0 + dy)], colour)


# Scene ---------------------------------------------------------------------

def background():
    # Plain black room: dark dithered walls turn into scattered dots or vanish
    # on the LEDs at idle brightness. A small night window fills the top.
    img = np.zeros((N, N, 3))
    wx0, wy0, wx1, wy1 = 40, 5, 59, 24
    frame = (X >= wx0) & (X <= wx1) & (Y >= wy0) & (Y <= wy1)
    inner = (X > wx0) & (X < wx1) & (Y > wy0) & (Y < wy1)
    img[frame] = WINDOW_FRAME
    img[inner] = WINDOW_SKY
    img[inner & (Y >= 17)] = WINDOW_SKY_LOW
    img[(X == (wx0 + wx1) // 2) & frame] = WINDOW_FRAME
    img[(Y == (wy0 + wy1) // 2) & frame] = WINDOW_FRAME
    img[(X >= wx0 - 1) & (X <= wx1 + 1) & (Y == wy1 + 1)] = WINDOW_SILL
    moon = ellipse(46, 10.5, 3, 3) & ~ellipse(47.5, 9.5, 2.6, 2.6)
    img[moon & inner] = MOON
    for sx, sy in [(54, 8), (57, 11), (43, 19), (53, 20), (56, 17)]:
        img[sy, sx] = STAR
    cushion = ellipse(33, 51, 27, 7)
    img[cushion] = CUSHION
    img[cushion & (PY < 47.5)] = CUSHION_HI
    img[cushion & (PY > 54.5)] = CUSHION_LO
    img[ellipse(33, 51, 27, 7) & ~ellipse(33, 51, 25, 5.6) & (PY > 50)] = CUSHION_SEAM
    return img


BG = background()


def draw_cat(pose):
    """pose: dict with breath (0..1), head (0 rest .. 1 lifted), tilt, eyes,
    mouth (0..1), ear_twitch, tail_flick."""
    img = BG.copy()
    b = pose["breath"]

    # body: curled loaf that rises 1px as it breathes in
    body = ellipse(37, 43.5 - round(b), 16, 8.5 + 0.6 * b)
    # tail curls round the front
    tail = np.zeros((N, N), bool)
    for a in np.linspace(0.05, 0.92 * np.pi, 40):
        tx, ty = 35 + 16 * np.cos(a), 47.5 + 3.5 * np.sin(a)
        tail |= ellipse(tx, ty, 1.9, 1.7)
    tip_lift = 1 if pose["tail_flick"] else 0
    tail |= ellipse(17.5, 48 - tip_lift, 2.0, 1.6)

    # head: rest (tucked on paws, left) -> lifted (up, alert)
    h = pose["head"]
    hx = 20.0 - 2.0 * h
    hy = 42.0 - 8.0 * h - pose["tilt"]
    head = ellipse(hx, hy, 8.2, 7.0)
    neck = ellipse((hx + 30) / 2, (hy + 41) / 2, 6.5, 6.0) if h > 0.15 else np.zeros((N, N), bool)
    twitch = pose["ear_twitch"]
    ear_l = triangle((hx - 7.5, hy - 2.5), (hx - 6.5 - twitch, hy - 11), (hx - 1.5, hy - 6))
    ear_r = triangle((hx + 1.5, hy - 6), (hx + 6.5, hy - 11), (hx + 7.5, hy - 2.5))
    paws = ellipse(24, 49.5, 4.5, 2.0) | ellipse(30, 50, 3.5, 1.8)

    cat = body | tail | head | neck | ear_l | ear_r | paws

    # base coat + 1px outline around the whole silhouette
    img[grow(cat) & ~cat] = RIM
    img[cat] = COAT
    # silver tips along the top edges, shade along the bottom
    top_edge = cat & ~np.roll(cat, 1, axis=0)
    img[top_edge & (body | neck | head)] = COAT_HI
    img[body & (PY > 43.5 + 0.55 * 8.5 - round(b))] = COAT_LO
    img[tail & (PY > 48.5)] = COAT_LO
    # haunch line
    haunch = ellipse(45, 43.5 - round(b), 6.5, 5.5) & ~ellipse(45, 43.5 - round(b), 5.5, 4.5)
    img[haunch & body & (PX > 40) & (PY < 46)] = COAT_LO
    # tail and paws in front of body/head get their own outline
    img[grow(tail) & ~tail & (body | paws)] = INNER_LINE
    img[grow(paws) & ~paws & body & ~head] = INNER_LINE
    img[paws & (PY < 49)] = COAT_HI

    # head on top, outlined against the body
    img[grow(head | ear_l | ear_r) & ~(head | ear_l | ear_r) & (body | neck | paws | tail)] = INNER_LINE
    img[head | ear_l | ear_r] = COAT
    img[(head | ear_l | ear_r) & ~np.roll(head | ear_l | ear_r, 1, axis=0)] = COAT_HI
    img[triangle((hx - 6.2, hy - 4), (hx - 6.2 - twitch * 0.6, hy - 8.5), (hx - 3.4, hy - 6)) & ear_l] = EAR_IN
    img[triangle((hx + 3.4, hy - 6), (hx + 5.6, hy - 8.5), (hx + 6.2, hy - 4)) & ear_r] = EAR_IN

    # face
    ix, iy = int(np.floor(hx)), int(np.floor(hy))
    img[ellipse(hx, hy + 3.2, 3.6, 2.3) & head] = MUZZLE
    put(img, [(ix - 1, iy + 2), (ix, iy + 2)], NOSE)
    put(img, [(ix - 8, iy + 3), (ix - 7, iy + 3), (ix - 6, iy + 4),
              (ix + 7, iy + 3), (ix + 6, iy + 3), (ix + 5, iy + 4)], WHISKER)

    le, re = ix - 4, ix + 3  # left x of each 2-3px eye
    eyes = pose["eyes"]
    if eyes == "closed":
        for ex in (le, re):
            put(img, [(ex - 1, iy - 1), (ex, iy), (ex + 1, iy), (ex + 2, iy - 1)], LID)
    elif eyes == "squeeze":
        for ex in (le, re):
            put(img, [(ex - 1, iy), (ex, iy - 1), (ex + 1, iy - 1), (ex + 2, iy)], LID)
    elif eyes == "half":
        for ex in (le, re):
            put(img, [(ex - 1, iy - 1), (ex, iy - 1), (ex + 1, iy - 1), (ex + 2, iy - 1)], LID)
            put(img, [(ex, iy), (ex + 1, iy)], EYE)
            put(img, [(ex + 1, iy)], PUPIL)
    else:  # open
        for ex in (le, re):
            put(img, [(ex - 1, iy - 2), (ex, iy - 2), (ex + 1, iy - 2), (ex + 2, iy - 2)], LID)
            put(img, [(ex, iy - 1), (ex + 1, iy - 1), (ex, iy), (ex + 1, iy),
                      (ex - 1, iy - 1), (ex + 2, iy - 1), (ex - 1, iy), (ex + 2, iy)], EYE)
            put(img, [(ex + 1, iy - 1), (ex + 1, iy)], PUPIL)
            put(img, [(ex - 1, iy - 1)], EYE_HI)

    m = pose["mouth"]
    if m > 0:
        ry = 0.8 + 2.4 * m
        mouth = ellipse(hx, hy + 4.2 + ry * 0.6, 1.2 + 1.6 * m, ry)
        img[mouth] = MOUTH
        img[mouth & (PY > hy + 4.2 + ry * 0.9)] = TONGUE
        if m > 0.5:
            put(img, [(ix - 2, iy + 4), (ix + 1, iy + 4)], TOOTH)
    return img


def zzz(img, age, slot):
    """A z that drifts up and right from the sleeping head, fading out."""
    life = 20
    if not 0 <= age < life:
        return
    x = 25 + slot * 2 + age // 4
    y = 32 - age // 2
    colour = ZZZ[0] if age < 8 else ZZZ[1] if age < 15 else ZZZ[2]
    glyph(img, Z_BIG if slot == 0 else Z_SMALL, x, y, colour)


# Timeline ------------------------------------------------------------------

SLEEP_FRAMES, SLEEP_MS = 600, 200   # 120 s
BREATH = 15                         # frames per breath (3 s)


def sleep_frame(k):
    b = 0.5 - 0.5 * np.cos(2 * np.pi * k / BREATH)
    pose = dict(breath=round(b), head=0.0, tilt=0, eyes="closed", mouth=0,
                ear_twitch=1 if 410 <= k < 413 else 0,
                tail_flick=150 <= k < 156 and (k % 2 == 0))
    img = draw_cat(pose)
    # a new z every 20 frames, alternating big/small; none alive at loop end
    for spawn in range(10, SLEEP_FRAMES - 20, 20):
        zzz(img, k - spawn, (spawn // 20) % 2)
    return img


def wake_pose(f):
    p = dict(breath=0, head=0.0, tilt=0, eyes="closed", mouth=0, ear_twitch=0, tail_flick=False)
    if 3 <= f < 6:
        p["ear_twitch"] = 1
    if 10 <= f < 76:
        p["head"] = min(1.0, (f - 10) / 9)
    if f >= 76:
        p["head"] = max(0.0, 1 - (f - 76) / 9)
    if 20 <= f < 24:
        p["eyes"] = "half"
    elif 24 <= f < 36:
        p["eyes"] = "open"
    elif 36 <= f < 56:
        p["eyes"] = "squeeze"
        p["tilt"] = 1 if 40 <= f < 52 else 0
        p["mouth"] = [0, .2, .45, .7, .9, 1, 1, 1, 1, 1, 1, 1, 1, .85, .6, .35, .15, 0, 0, 0][f - 36]
    elif 56 <= f < 61 or 63 <= f < 70:
        p["eyes"] = "open"
    elif 61 <= f < 63:
        p["eyes"] = "closed"   # blink
    elif 70 <= f < 76:
        p["eyes"] = "half"
    return p


WAKE_FRAMES, WAKE_MS = 90, 100      # 9 s


def timeline():
    frames, durations = [], []
    for k in range(SLEEP_FRAMES):
        frames.append(sleep_frame(k))
        durations.append(SLEEP_MS)
    for f in range(WAKE_FRAMES):
        frames.append(draw_cat(wake_pose(f)))
        durations.append(WAKE_MS)
    return frames, durations


def to_images(frames):
    return [Image.fromarray(np.clip(f, 0, 255).astype(np.uint8), "RGB") for f in frames]


def main(out_dir):
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    frames, durations = timeline()
    ims = to_images(frames)
    path = out / "cat.webp"
    ims[0].save(path, save_all=True, append_images=ims[1:], duration=durations, loop=0,
                format="WEBP", lossless=True, quality=100, method=6)
    total = sum(durations) / 1000
    print(f"{path.name}: {path.stat().st_size / 1024:.1f} kB, {len(ims)} frames, {total:.0f} s loop")
    if "--preview" in sys.argv:
        keys = {"sleep": 0, "breathe-in": 7, "zzz": 25, "head up": SLEEP_FRAMES + 20,
                "eyes open": SLEEP_FRAMES + 30, "yawn": SLEEP_FRAMES + 46, "blink": SLEEP_FRAMES + 62}
        sheet = Image.new("RGB", (len(keys) * N * 6, N * 6))
        for i, k in enumerate(keys.values()):
            sheet.paste(ims[k].resize((N * 6, N * 6), Image.NEAREST), (i * N * 6, 0))
        sheet.save(out / "cat-keyframes.png")
        print("cat-keyframes.png:", ", ".join(keys))


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "out")
