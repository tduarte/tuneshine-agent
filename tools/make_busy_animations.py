"""Generate abstract red/purple 'busy' animations for a 64x64 Tuneshine.

Each variant is a seamless loop (phase runs 0..2pi), slow enough to look
calm on a webcam. Outputs 64x64 animated WebP files plus an LED-style
preview GIF that puts all variants side by side.
"""
import sys
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

N = 64
FRAMES = 72          # 72 frames x 80 ms = 5.76 s loop
FRAME_MS = 80
TAU = 2 * np.pi

# Palette stops (sRGB): deep red -> crimson -> magenta -> violet -> indigo
STOPS = np.array([
    [200, 20, 40],
    [230, 30, 80],
    [190, 30, 150],
    [120, 40, 210],
    [70, 30, 170],
], dtype=float)


def palette(v):
    """Map v in [0,1] (any shape) through the palette, looping back smoothly."""
    v = np.mod(v, 1.0)
    # mirror so the palette loops: 0->1->0
    v = 1 - np.abs(2 * v - 1)
    pos = v * (len(STOPS) - 1)
    i = np.clip(np.floor(pos).astype(int), 0, len(STOPS) - 2)
    f = (pos - i)[..., None]
    f = f * f * (3 - 2 * f)  # smoothstep between stops
    return STOPS[i] * (1 - f) + STOPS[i + 1] * f


yy, xx = np.mgrid[0:N, 0:N] / (N - 1)


def drift(t):
    """Diagonal bands slowly sliding across the panel."""
    v = 0.55 * (xx + yy) / 2 + t / TAU
    return palette(v)


def breathe(t):
    """Soft radial glow that slowly breathes from the centre."""
    r = np.hypot(xx - 0.5, yy - 0.5) / 0.7071
    v = 0.6 * r - t / TAU
    rgb = palette(v)
    # gentle brightness swell, 85%..100%
    return rgb * (0.925 + 0.075 * np.cos(t))


def aurora(t):
    """Two blurry colour fields orbiting each other (lava-lamp feel)."""
    ax, ay = 0.5 + 0.28 * np.cos(t), 0.5 + 0.28 * np.sin(t)
    bx, by = 0.5 + 0.28 * np.cos(t + np.pi), 0.5 + 0.28 * np.sin(t + np.pi)
    da = np.hypot(xx - ax, yy - ay)
    db = np.hypot(xx - bx, yy - by)
    w = da / (da + db + 1e-6)          # 0 near blob A, 1 near blob B
    v = 0.15 + 0.5 * w + 0.05 * np.sin(t + 3 * xx)
    return palette(v)


VARIANTS = {"drift": drift, "breathe": breathe, "aurora": aurora}


def frames_for(fn):
    out = []
    for k in range(FRAMES):
        t = TAU * k / FRAMES
        rgb = np.clip(fn(t), 0, 255).astype(np.uint8)
        out.append(Image.fromarray(rgb, "RGB"))
    return out


def led_preview(frame, scale=6, gap=1):
    """Upscale a 64x64 frame so each pixel looks like a round LED."""
    size = N * scale
    img = Image.new("RGB", (size, size), (12, 12, 14))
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
    all_frames = {}
    for name, fn in VARIANTS.items():
        fr = frames_for(fn)
        all_frames[name] = fr
        path = out / f"busy-{name}.webp"
        fr[0].save(path, save_all=True, append_images=fr[1:], duration=FRAME_MS,
                   loop=0, format="WEBP", quality=85, method=6)
        print(f"{path.name}: {path.stat().st_size / 1024:.1f} kB, {len(fr)} frames")

    # side-by-side LED preview, every 2nd frame to keep the GIF small
    scale, pad = 5, 24
    w = len(VARIANTS) * N * scale + (len(VARIANTS) + 1) * pad
    h = N * scale + 2 * pad + 18
    preview = []
    for k in range(0, FRAMES, 2):
        canvas = Image.new("RGB", (w, h), (24, 24, 28))
        d = ImageDraw.Draw(canvas)
        for i, name in enumerate(VARIANTS):
            x = pad + i * (N * scale + pad)
            canvas.paste(led_preview(all_frames[name][k], scale=scale), (x, pad))
            d.text((x, pad + N * scale + 6), name, fill=(200, 200, 205))
        preview.append(canvas)
    gif = out / "busy-preview.gif"
    preview[0].save(gif, save_all=True, append_images=preview[1:],
                    duration=FRAME_MS * 2, loop=0, optimize=True)
    print(f"{gif.name}: {gif.stat().st_size / 1024:.1f} kB")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "out")
