#!/usr/bin/env python3
"""Tuneshine agent: a busy light for work meetings, plus rotating idle art.

What the Tuneshine shows, highest priority first:
  1. Music artwork (Apple Music etc., sent by the Tuneshine server)
  2. The busy animation, while the work calendar has a meeting right now
  3. A plant reminder, while a Home Assistant plant needs water
  4. Custom idle images/animations, rotating (built-in + a folder of yours)
  5. The Tuneshine's own idle screen

The busy animation is sent as a normal (non-idle) image so it shows even
when the Tuneshine's clock is on. Normal images also cover music artwork, so
this agent enforces "music wins" itself: it polls /state every few seconds,
removes the busy image as soon as music starts, and puts it back when music
stops. Each busy image expires at the meeting's end, so the screen clears on
time even if this agent dies mid-meeting.

Custom idle images are sent with idle=true and overridable=true: the
Tuneshine itself puts music on top and restores the image afterwards. The
Tuneshine draws its clock over idle images, so turn the clock off in the
Tuneshine app to see them.

Configuration is all environment variables; see README.md.
"""
from __future__ import annotations

import io
import json
import logging
import os
import random
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib import error, request

log = logging.getLogger("tuneshine-agent")

PREFIX = "tuneshine-agent:"
BUSY_ID = PREFIX + "busy"
IDLE_PREFIX = PREFIX + "idle:"
MAX_EXPIRY = timedelta(days=7)  # device limit for expiresIn / expiresAt
MAX_UPLOAD = 768 * 1024         # device limit for uploaded WebP
PANEL = 64
VIDEO_SUFFIXES = {".mp4", ".mov", ".m4v", ".webm", ".mkv", ".avi"}
IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"} | VIDEO_SUFFIXES
VIDEO_SECONDS = 10   # default clip length for videos
VIDEO_FPS = 12       # frames per second sampled from videos


# --------------------------------------------------------------------------
# Config


def _env(name: str, default: str | None = None) -> str | None:
    value = os.environ.get(name)
    return value if value not in (None, "") else default


def _secret(name: str) -> str | None:
    """NAME, or the contents of the file named by NAME_FILE (tinysecret)."""
    value = _env(name)
    path = _env(name + "_FILE")
    if not value and path:
        value = Path(path).read_text().strip() or None
    return value


@dataclass
class Config:
    tuneshine_url: str
    busy_image: Path
    poll_seconds: float
    calendar_refresh_seconds: float
    calendar_url: str | None
    fake_meeting: str | None
    max_event_hours: float
    merge_gap_seconds: float
    include_all_day: bool
    idle_dirs: list[Path] = field(default_factory=list)
    rotate_minutes: float = 10
    hass_url: str | None = None
    hass_token: str | None = None
    plant_entity: str | None = None
    plant_poll_seconds: float = 60
    plant_happy_seconds: float = 180
    plant_dir: Path = Path(__file__).resolve().parent / "assets" / "plant"
    builtin_idle_dir: Path | None = Path(__file__).resolve().parent / "assets" / "idle"
    web_port: int = 0
    state_dir: Path | None = None

    @classmethod
    def from_env(cls) -> "Config":
        url = _secret("CALENDAR_URL")
        tuneshine = _env("TUNESHINE_URL")
        if not tuneshine:
            sys.exit("TUNESHINE_URL is required, e.g. http://192.168.4.24")
        fake = _env("FAKE_MEETING")
        if not url and not fake:
            sys.exit("Set CALENDAR_URL or CALENDAR_URL_FILE (or FAKE_MEETING for testing)")
        here = Path(__file__).resolve().parent
        idle_dirs = []
        if _env("INCLUDE_BUILTIN_IDLE", "true").lower() in ("1", "true", "yes"):
            idle_dirs.append(here / "assets" / "idle")
        for d in (_env("IMAGES_DIR") or "").split(":"):
            if d:
                idle_dirs.append(Path(d))
        return cls(
            idle_dirs=idle_dirs,
            rotate_minutes=float(_env("ROTATE_MINUTES", "10")),
            tuneshine_url=tuneshine.rstrip("/"),
            busy_image=Path(_env("BUSY_IMAGE", str(here / "assets" / "busy-drift.webp"))),
            poll_seconds=float(_env("POLL_SECONDS", "5")),
            calendar_refresh_seconds=float(_env("CALENDAR_REFRESH_SECONDS", "120")),
            calendar_url=url,
            fake_meeting=fake,
            max_event_hours=float(_env("MAX_EVENT_HOURS", "8")),
            merge_gap_seconds=float(_env("MERGE_GAP_SECONDS", "60")),
            include_all_day=_env("INCLUDE_ALL_DAY", "false").lower() in ("1", "true", "yes"),
            hass_url=_secret("HASS_URL"),
            hass_token=_secret("HASS_TOKEN"),
            plant_entity=_env("PLANT_ENTITY"),
            plant_poll_seconds=float(_env("PLANT_POLL_SECONDS", "60")),
            plant_happy_seconds=float(_env("PLANT_HAPPY_SECONDS", "180")),
            web_port=int(_env("WEB_PORT", "0") or 0),
            state_dir=Path(_env("STATE_DIR")) if _env("STATE_DIR") else None,
        )


# --------------------------------------------------------------------------
# HTTP helpers (stdlib only)


def _http(method: str, url: str, body: bytes | None = None,
          content_type: str | None = None, timeout: float = 10,
          headers: dict[str, str] | None = None) -> bytes:
    req = request.Request(url, data=body, method=method)
    if content_type:
        req.add_header("Content-Type", content_type)
    req.add_header("User-Agent", "tuneshine-agent/1.0")
    for key, value in (headers or {}).items():
        req.add_header(key, value)
    with request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def _multipart(fields: dict[str, str], files: dict[str, tuple[str, str, bytes]]):
    boundary = uuid.uuid4().hex
    out = bytearray()
    for name, value in fields.items():
        out += (f"--{boundary}\r\nContent-Disposition: form-data; name=\"{name}\"\r\n\r\n"
                f"{value}\r\n").encode()
    for name, (filename, ctype, data) in files.items():
        out += (f"--{boundary}\r\nContent-Disposition: form-data; name=\"{name}\"; "
                f"filename=\"{filename}\"\r\nContent-Type: {ctype}\r\n\r\n").encode()
        out += data + b"\r\n"
    out += f"--{boundary}--\r\n".encode()
    return bytes(out), f"multipart/form-data; boundary={boundary}"


# --------------------------------------------------------------------------
# Tuneshine


class Tuneshine:
    def __init__(self, base_url: str):
        self.base = base_url

    def state(self) -> dict:
        return json.loads(_http("GET", f"{self.base}/state", timeout=5))

    def post(self, image: bytes, meta: dict) -> None:
        meta = {"serviceName": "Tuneshine Agent", **meta}
        body, ctype = _multipart({"metadata": json.dumps(meta)},
                                 {"image": ("image.webp", "image/webp", image)})
        _http("POST", f"{self.base}/image", body, ctype)

    def show_busy(self, image: bytes, until: datetime, clock_synced: bool) -> None:
        meta: dict = {"itemId": BUSY_ID}
        remaining = min(until - utcnow(), MAX_EXPIRY)
        if clock_synced:
            meta["expiresAt"] = (utcnow() + remaining).strftime("%Y-%m-%dT%H:%M:%SZ")
        else:
            meta["expiresIn"] = max(1, int(remaining.total_seconds()))
        self.post(image, meta)

    def show_idle(self, image: bytes, name: str, key: str | None = None) -> None:
        self.post(image, {"itemId": key or IDLE_PREFIX + name, "trackName": name,
                          "idle": True, "overridable": True})

    def clear(self) -> None:
        _http("DELETE", f"{self.base}/image", timeout=5)


# --------------------------------------------------------------------------
# Idle images


def _enhance(img):
    """Photos and video lose edge contrast when shrunk this far; win some back."""
    from PIL import ImageEnhance, ImageFilter
    img = img.filter(ImageFilter.UnsharpMask(radius=0.8, percent=90, threshold=2))
    img = ImageEnhance.Contrast(img).enhance(1.08)
    return ImageEnhance.Color(img).enhance(1.15)


def _encode_panel(frames, durations, label: str) -> bytes:
    """Encode 64x64 frames as a WebP under the Tuneshine's 768 kB limit."""
    def encode(frs, durs, lossless, quality=90):
        buf = io.BytesIO()
        opts = dict(format="WEBP", method=4, lossless=lossless, quality=100 if lossless else quality)
        if len(frs) == 1:
            frs[0].save(buf, **opts)
        else:
            frs[0].save(buf, save_all=True, append_images=frs[1:], duration=durs, loop=0, **opts)
        return buf.getvalue()

    # Lossless keeps every LED exact; fall back to lossy, then fewer frames.
    out = encode(frames, durations, lossless=True)
    if len(out) > MAX_UPLOAD:
        out = encode(frames, durations, lossless=False)
    while len(out) > MAX_UPLOAD and len(frames) > 1:
        durations = [a + b for a, b in zip(durations[::2], durations[1::2] + [0])]
        frames = frames[::2]
        out = encode(frames, durations, lossless=False, quality=80)
    if len(out) > MAX_UPLOAD:
        raise ValueError(f"{label} is still over 768 kB after shrinking")
    return out


def normal_crop(crop: dict | None) -> dict | None:
    """A crop is the centre of a square (x, y as 0-1 fractions of the width and
    height) and a zoom (1 = the largest square that fits, up to 6). None means
    the default: the centre, zoomed all the way out."""
    if not crop:
        return None
    try:
        x = min(1.0, max(0.0, float(crop.get("x", 0.5))))
        y = min(1.0, max(0.0, float(crop.get("y", 0.5))))
        zoom = min(6.0, max(1.0, float(crop.get("zoom", 1))))
    except (TypeError, ValueError, AttributeError):
        return None
    if abs(x - 0.5) < 1e-3 and abs(y - 0.5) < 1e-3 and zoom < 1.001:
        return None
    return {"x": x, "y": y, "zoom": zoom}


def crop_box(w: int, h: int, crop: dict | None) -> tuple[int, int, int, int]:
    """The square (left, top, right, bottom) a crop picks out of a w x h image."""
    crop = normal_crop(crop) or {"x": 0.5, "y": 0.5, "zoom": 1.0}
    side = max(1, round(min(w, h) / crop["zoom"]))
    left = min(max(0, round(crop["x"] * w - side / 2)), w - side)
    top = min(max(0, round(crop["y"] * h - side / 2)), h - side)
    return left, top, left + side, top + side


def _ffmpeg_crop(crop: dict | None) -> str:
    crop = normal_crop(crop) or {"x": 0.5, "y": 0.5, "zoom": 1.0}
    side = f"min(iw,ih)/{crop['zoom']:.4f}"
    return (f"crop='{side}':'{side}':'clip({crop['x']:.4f}*iw-ow/2,0,iw-ow)'"
            f":'clip({crop['y']:.4f}*ih-oh/2,0,ih-oh)'")


def open_upright(data: bytes):
    """First frame of an image, turned the way the camera meant it."""
    from PIL import Image, ImageOps
    im = Image.open(io.BytesIO(data))
    im.seek(0)
    return ImageOps.exif_transpose(im.convert("RGBA") if im.mode == "P" else im)


# Formats whose extra frames are an animation. Others can hold extra pictures
# too (iPhone JPEGs carry an HDR gain map as a second image), which are not.
ANIMATED_FORMATS = {"GIF", "WEBP", "PNG"}


def is_animation(im) -> bool:
    return im.format in ANIMATED_FORMATS and getattr(im, "n_frames", 1) > 1


def to_tuneshine_webp(path: Path | bytes, name: str = "image", crop: dict | None = None,
                      still: bool = False) -> bytes:
    """Convert any image, animation or video to a 64x64 WebP the Tuneshine accepts.

    Centre-crops to a square, scales to 64x64 (nearest-neighbour for small
    pixel art, Lanczos otherwise), keeps animation frames and timing, and
    flattens transparency onto black (black LEDs are off). Videos use their
    first VIDEO_SECONDS seconds.
    """
    from PIL import Image, ImageSequence

    crop = normal_crop(crop)
    if isinstance(path, Path) and path.suffix.lower() in VIDEO_SUFFIXES:
        return video_to_webp(path, crop=crop)
    if isinstance(path, (bytes, bytearray)):
        data, label = bytes(path), name
    else:
        data, label = path.read_bytes(), path.name
    with Image.open(io.BytesIO(data)) as im:
        if (im.format == "WEBP" and im.size == (PANEL, PANEL) and len(data) <= MAX_UPLOAD
                and crop is None and not still):
            return data  # already panel-ready
        # Phone photos are often stored sideways with an EXIF "orientation" tag.
        orientation = im.getexif().get(0x0112, 1)
        upright = {2: Image.Transpose.FLIP_LEFT_RIGHT, 3: Image.Transpose.ROTATE_180,
                   4: Image.Transpose.FLIP_TOP_BOTTOM, 5: Image.Transpose.TRANSPOSE,
                   6: Image.Transpose.ROTATE_270, 7: Image.Transpose.TRANSVERSE,
                   8: Image.Transpose.ROTATE_90}.get(orientation)
        frames, durations = [], []
        sources = ImageSequence.Iterator(im) if is_animation(im) and not still else [im]
        for frame in sources:
            durations.append(max(20, int(frame.info.get("duration", 100) or 100)))
            rgba = frame.convert("RGBA")
            if upright is not None:
                rgba = rgba.transpose(upright)
            w, h = rgba.size
            box = crop_box(w, h, crop)
            side = box[2] - box[0]
            sq = rgba.crop(box)
            pixel_art = side <= PANEL * 4 and side % PANEL == 0
            sq = sq.resize((PANEL, PANEL), Image.NEAREST if pixel_art else Image.LANCZOS)
            bg = Image.new("RGB", (PANEL, PANEL), (0, 0, 0))
            bg.paste(sq, mask=sq.split()[3])
            frames.append(bg if pixel_art else _enhance(bg))
    return _encode_panel(frames, durations, label)


# --------------------------------------------------------------------------
# Video (needs ffmpeg)


def _ffmpeg() -> str:
    exe = shutil.which("ffmpeg")
    if not exe:
        raise RuntimeError("ffmpeg is not installed, so videos can't be converted")
    return exe


LIVE_PHOTO_MAX_SECONDS = 3.5


def video_probe(path: Path) -> dict:
    """Length in seconds, and whether it looks like an iPhone Live Photo."""
    proc = subprocess.run([_ffmpeg(), "-hide_banner", "-i", str(path)],
                          capture_output=True, text=True, timeout=30)
    report = proc.stderr
    if "Invalid data" in report or "Stream" not in report:
        raise ValueError("not a video ffmpeg can read")
    m = re.search(r"Duration: (\d+):(\d+):(\d+(?:\.\d+)?)", report)
    duration = None
    if m:
        h, mnt, sec = m.groups()
        duration = int(h) * 3600 + int(mnt) * 60 + float(sec)
    tagged = "live-photo" in report or "content.identifier" in report
    short = duration is not None and duration <= LIVE_PHOTO_MAX_SECONDS
    return {"duration": duration, "live_photo": tagged or short}


def video_frame_jpeg(path: Path, at: float = 0.0, longest: int = 480) -> bytes:
    """One frame of a video as a JPEG, for picking the crop."""
    cmd = [_ffmpeg(), "-hide_banner", "-loglevel", "error", "-nostdin",
           "-ss", f"{max(0.0, at):.2f}", "-i", str(path), "-frames:v", "1", "-an", "-sn",
           "-vf", f"scale='if(gt(iw,ih),min({longest},iw),-2)':'if(gt(iw,ih),-2,min({longest},ih))'",
           "-f", "image2", "-c:v", "mjpeg", "-q:v", "4", "-"]
    proc = subprocess.run(cmd, capture_output=True, timeout=60)
    if proc.returncode != 0 or not proc.stdout:
        raise ValueError("couldn't read that frame")
    return proc.stdout


def video_duration(path: Path) -> float | None:
    return video_probe(path)["duration"]


def video_to_webp(path: Path, start: float = 0.0, seconds: float | None = None,
                  fps: int | None = None, still: bool = False,
                  crop: dict | None = None) -> bytes:
    """A short clip of a video (or one frame, with still=True) as a 64x64 WebP.

    ffmpeg applies the phone's rotation, samples `fps` frames a second,
    centre-crops to a square and scales to 64x64; then the same sharpening
    as photos.
    """
    from PIL import Image
    seconds = VIDEO_SECONDS if seconds is None else seconds
    fps = fps or VIDEO_FPS
    square = f"{_ffmpeg_crop(crop)},scale={PANEL}:{PANEL}:flags=lanczos"
    if still:
        timing, vf = ["-frames:v", "1"], square
    else:
        timing, vf = ["-t", f"{max(0.5, seconds):.2f}"], f"fps={fps}," + square
    cmd = [_ffmpeg(), "-hide_banner", "-loglevel", "error", "-nostdin",
           "-ss", f"{max(0.0, start):.2f}", "-i", str(path), *timing,
           "-an", "-sn", "-vf", vf, "-f", "rawvideo", "-pix_fmt", "rgb24", "-"]
    proc = subprocess.run(cmd, capture_output=True, timeout=180)
    size = PANEL * PANEL * 3
    raw = proc.stdout
    if proc.returncode != 0 or len(raw) < size:
        raise ValueError("couldn't read that video")
    frames = [_enhance(Image.frombytes("RGB", (PANEL, PANEL), raw[i:i + size]))
              for i in range(0, len(raw) - size + 1, size)]
    return _encode_panel(frames, [round(1000 / fps)] * len(frames), path.name)


def clean_name(name: str, fallback: str = "image") -> str:
    """A safe file or folder name: letters (any language), digits, spaces, - and _."""
    cleaned = re.sub(r"[^\w \-]+", "", name).strip(" -_")[:40]
    return cleaned or fallback


def folder_of(item_id: str) -> str:
    """"Beach" for "mine/Beach/x.webp"; "" for "mine/x.webp"."""
    parts = item_id.split("/")
    return parts[1] if len(parts) == 3 else ""


def folder_key(folder: str, source: str = "mine") -> str:
    """How a whole folder is listed in Settings.disabled."""
    return f"{source}/{folder}/"


class IdleLibrary:
    """The idle images: built-in scenes plus your folders, in a shuffled rotation.

    Each image has an id "<source>/<file name>", e.g. "built-in/forest.webp" or
    "mine/beach.jpg"; images in a subfolder (one level) are "mine/Beach/x.webp".
    The first folder of yours is "mine" (uploads go there).
    """

    def __init__(self, dirs: list[Path], builtin: Path | None = None):
        self.sources: list[tuple[str, Path]] = []
        mine = 0
        for d in dirs:
            if builtin is not None and d.resolve() == builtin.resolve():
                self.sources.append(("built-in", d))
            else:
                mine += 1
                self.sources.append(("mine" if mine == 1 else f"mine{mine}", d))
        self.cache: dict[Path, tuple[float, bytes | None]] = {}  # None = failed
        self.playlist: list[str] = []
        self.last: str | None = None

    @property
    def upload_dir(self) -> Path | None:
        return next((d for label, d in self.sources if label == "mine"), None)

    @staticmethod
    def _images_in(d: Path) -> list[Path]:
        try:
            return sorted((p for p in d.iterdir() if p.is_file() and not p.name.startswith(".")
                           and p.suffix.lower() in IMAGE_SUFFIXES), key=lambda p: p.name.lower())
        except OSError:
            return []

    def items(self) -> dict[str, Path]:
        found: dict[str, Path] = {}
        for label, d in self.sources:
            if not d.is_dir():
                continue
            for p in self._images_in(d):
                found[f"{label}/{p.name}"] = p
            for sub in self.folders(d):
                for p in self._images_in(d / sub):
                    found[f"{label}/{sub}/{p.name}"] = p
        return found

    @staticmethod
    def folders(d: Path | None) -> list[str]:
        if d is None or not d.is_dir():
            return []
        try:
            return sorted((p.name for p in d.iterdir()
                           if p.is_dir() and not p.name.startswith((".", "@"))), key=str.lower)
        except OSError:
            return []

    def load(self, path: Path) -> bytes | None:
        try:
            mtime = path.stat().st_mtime
        except OSError:
            return None
        cached = self.cache.get(path)
        if cached and cached[0] == mtime:
            return cached[1]  # bytes, or None for a file that failed before
        try:
            data = to_tuneshine_webp(path)
        except Exception as exc:
            log.warning("skipping %s: %s", path.name, exc)
            data = None
        self.cache[path] = (mtime, data)
        return data

    def get(self, item_id: str) -> bytes | None:
        path = self.items().get(item_id)
        return self.load(path) if path else None

    def next(self, skip: set[str] | frozenset = frozenset()) -> tuple[str, bytes] | None:
        """Next (id, image) in the shuffled rotation, rescanning the folders as needed."""
        for _ in range(2):
            if not self.playlist:
                ids = [i for i in self.items() if i not in skip]
                random.shuffle(ids)
                if len(ids) > 1 and ids[0] == self.last:
                    ids.append(ids.pop(0))  # no immediate repeat across reshuffles
                self.playlist = ids
            while self.playlist:
                item_id = self.playlist.pop(0)
                if item_id in skip:
                    continue
                data = self.get(item_id)
                if data:
                    self.last = item_id
                    return item_id, data
        return None


def sleep_label(minutes) -> str:
    """The Tuneshine gives its sleep end as minutes after midnight: 480 -> "8:00 AM"."""
    try:
        h, m = divmod(int(minutes) % 1440, 60)
    except (TypeError, ValueError):
        return "later"
    return f"{(h % 12) or 12}:{m:02d} {'AM' if h < 12 else 'PM'}"


def title_of(item_id: str) -> str:
    return Path(item_id).stem.replace("-", " ").replace("_", " ")


# --------------------------------------------------------------------------
# Calendar


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _to_utc(value) -> datetime | None:
    if isinstance(value, datetime):
        if value.tzinfo is None:  # floating time: treat as local time of the container
            value = value.astimezone()
        return value.astimezone(timezone.utc)
    return None


def _all_day_to_utc(value: date) -> datetime:
    return datetime(value.year, value.month, value.day).astimezone().astimezone(timezone.utc)


def busy_intervals_from_ics(ics: bytes, cfg: Config, now: datetime) -> list[tuple[datetime, datetime]]:
    """Busy blocks, with back-to-back meetings merged."""
    return merge(busy_events_from_ics(ics, cfg, now), timedelta(seconds=cfg.merge_gap_seconds))


def busy_events_from_ics(ics: bytes, cfg: Config, now: datetime) -> list[tuple[datetime, datetime]]:
    """Each busy event on its own (not merged)."""
    import icalendar
    import recurring_ical_events

    cal = icalendar.Calendar.from_ical(ics)
    window_start, window_end = now - timedelta(days=1), now + timedelta(days=2)
    out: list[tuple[datetime, datetime]] = []
    for ev in recurring_ical_events.of(cal).between(window_start, window_end):
        if str(ev.get("TRANSP", "")).upper() == "TRANSPARENT":
            continue
        if str(ev.get("STATUS", "")).upper() == "CANCELLED":
            continue
        if str(ev.get("X-MICROSOFT-CDO-BUSYSTATUS", "")).upper() == "FREE":
            continue
        start_raw = ev.get("DTSTART").dt
        end_prop = ev.get("DTEND")
        if end_prop is not None:
            end_raw = end_prop.dt
        elif ev.get("DURATION") is not None:
            end_raw = start_raw + ev.get("DURATION").dt
        else:
            continue
        if isinstance(start_raw, datetime):
            start, end = _to_utc(start_raw), _to_utc(end_raw)
        else:  # all-day event
            if not cfg.include_all_day:
                continue
            start, end = _all_day_to_utc(start_raw), _all_day_to_utc(end_raw)
        if start is None or end is None or end <= start:
            continue
        if isinstance(start_raw, datetime) and (end - start) > timedelta(hours=cfg.max_event_hours):
            continue  # long timed blocks (e.g. "OOO 9-6") are not meetings
        out.append((start, end))
    return sorted(out)


def merge(intervals, gap: timedelta):
    merged: list[tuple[datetime, datetime]] = []
    for start, end in sorted(intervals):
        if merged and start - merged[-1][1] <= gap:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def busy_until(intervals, now: datetime) -> datetime | None:
    for start, end in intervals:
        if start <= now < end:
            return end
    return None


class Calendar:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.intervals: list[tuple[datetime, datetime]] = []
        self.starts: list[datetime] = []       # start of every busy event (unmerged)
        self.next_refresh = utcnow()
        if cfg.fake_meeting:
            # "START:DURATION" in seconds from now, e.g. "10:40"
            offset, duration = (float(x) for x in cfg.fake_meeting.split(":"))
            start = utcnow() + timedelta(seconds=offset)
            self.intervals = [(start, start + timedelta(seconds=duration))]
            self.starts = [start]
            log.info("FAKE_MEETING: busy %s -> %s (UTC)", start.strftime("%H:%M:%S"),
                     (start + timedelta(seconds=duration)).strftime("%H:%M:%S"))

    def refresh_if_due(self, now: datetime) -> None:
        if self.cfg.fake_meeting or now < self.next_refresh:
            return
        try:
            ics = _http("GET", self.cfg.calendar_url, timeout=20)
            events = busy_events_from_ics(ics, self.cfg, now)
            self.intervals = merge(events, timedelta(seconds=self.cfg.merge_gap_seconds))
            self.starts = sorted({start for start, _ in events})
            self.next_refresh = now + timedelta(seconds=self.cfg.calendar_refresh_seconds)
            upcoming = [i for i in self.intervals if i[1] > now]
            summary = f"calendar: {len(upcoming)} busy blocks in the next 2 days"
            if upcoming:
                summary += f", next {upcoming[0][0].astimezone().strftime('%a %H:%M')}"
            if summary != getattr(self, "_last_summary", None):
                log.info(summary)  # counts and times only, never the URL or titles
                self._last_summary = summary
        except Exception as exc:  # keep the last good copy and retry soon
            log.warning("calendar refresh failed (%s); keeping %d cached blocks",
                        type(exc).__name__, len(self.intervals))
            self.next_refresh = now + timedelta(seconds=30)


# --------------------------------------------------------------------------
# Plant (Home Assistant)


def _why(exc: Exception) -> str:
    """A short, secret-free reason for a failed request."""
    import socket
    import ssl
    if isinstance(exc, error.HTTPError):
        return {401: "HTTP 401: token rejected", 404: "HTTP 404: entity not found"}.get(
            exc.code, f"HTTP {exc.code}")
    reason = getattr(exc, "reason", exc)
    if isinstance(reason, (TimeoutError, socket.timeout)):
        return "timed out: host unreachable from the container, or wrong port"
    if isinstance(reason, socket.gaierror):
        return "could not resolve the host name"
    if isinstance(reason, ConnectionRefusedError):
        return "connection refused: wrong port?"
    if isinstance(reason, ssl.SSLError):
        return "TLS error: use https:// only if Home Assistant serves HTTPS"
    if isinstance(exc, json.JSONDecodeError):
        return "reply was not JSON: is this the Home Assistant address?"
    return type(reason).__name__


class PlantWatch:
    """Watches a Home Assistant plant entity and picks a plant scene.

    Thirsty (state "problem" with "moisture low"): a sad, wilting Monstera;
    the drier the soil, the more it droops. Right after it is watered: a short happy
    scene. Other problems (battery, temperature) are left to Home Assistant.
    """

    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.enabled = bool(cfg.hass_url and cfg.hass_token and cfg.plant_entity)
        base = cfg.hass_url or ""
        base = base.strip().rstrip("/")
        if "://" not in base:  # "host:port" only; port 443 means HTTPS
            base = ("https://" if base.endswith(":443") else "http://") + base
        self.base = base
        self.next_poll = 0.0
        self.thirsty = False
        self.moisture: float | None = None
        self.state: str | None = None
        self.happy_until = 0.0
        self.failures = 0
        self.images: dict[str, bytes] = {}

    def refresh_if_due(self) -> None:
        if not self.enabled or time.monotonic() < self.next_poll:
            return
        self.next_poll = time.monotonic() + self.cfg.plant_poll_seconds
        try:
            raw = _http("GET", f"{self.base}/api/states/{self.cfg.plant_entity}", timeout=10,
                        headers={"Authorization": f"Bearer {self.cfg.hass_token}"})
            st = json.loads(raw)
        except Exception as exc:  # never log the URL or token
            self.failures += 1
            if self.failures in (1, 10) or self.failures % 60 == 0:
                log.warning("plant: Home Assistant check failed (%s), attempt %d",
                            _why(exc), self.failures)
            return
        if not getattr(self, "_said_hello", False):
            log.info("plant: watching %s (state %s)", self.cfg.plant_entity, st.get("state"))
            self._said_hello = True
        if self.failures:
            log.info("plant: Home Assistant reachable again")
        self.failures = 0
        attrs = st.get("attributes") or {}
        self.state = st.get("state")
        try:
            self.moisture = float(attrs.get("moisture"))
        except (TypeError, ValueError):
            self.moisture = None
        thirsty = (st.get("state") == "problem"
                   and "moisture low" in str(attrs.get("problem", "")).lower())
        if thirsty and not self.thirsty:
            log.info("plant: %s is thirsty (moisture %s%%)", self.cfg.plant_entity,
                     "?" if self.moisture is None else f"{self.moisture:g}")
        elif self.thirsty and not thirsty:
            log.info("plant: %s was watered", self.cfg.plant_entity)
            self.happy_until = time.monotonic() + self.cfg.plant_happy_seconds
        self.thirsty = thirsty

    def _image(self, name: str) -> bytes:
        if name not in self.images:
            self.images[name] = (self.cfg.plant_dir / f"{name}.webp").read_bytes()
        return self.images[name]

    def scene(self) -> tuple[str, bytes] | None:
        if not self.enabled:
            return None
        if self.thirsty:
            level = 0 if self.moisture is None else max(0, min(3, int(self.moisture // 5)))
            return f"plant-thirsty-{level}", self._image(f"thirsty-{level}")
        if time.monotonic() < self.happy_until:
            return "plant-happy", self._image("happy")
        return None


# --------------------------------------------------------------------------
# Main loop


@dataclass
class Settings:
    """What the web app can change. Saved to STATE_DIR/settings.json."""
    rotate_minutes: float = 10
    busy_enabled: bool = True
    plant_enabled: bool = True
    disabled: list[str] = field(default_factory=list)   # ids left out of the rotation
    only_folder: str = ""          # when set, the rotation plays just this folder of yours

    @classmethod
    def load(cls, cfg: Config) -> "Settings":
        s = cls(rotate_minutes=cfg.rotate_minutes)
        path = cfg.state_dir / "settings.json" if cfg.state_dir else None
        if path and path.exists():
            try:
                raw = json.loads(path.read_text())
                for key in ("rotate_minutes", "busy_enabled", "plant_enabled", "disabled",
                            "only_folder"):
                    if key in raw:
                        setattr(s, key, raw[key])
            except Exception as exc:
                log.warning("ignoring unreadable settings.json: %s", exc)
        s.path = path
        return s

    def save(self) -> None:
        path = getattr(self, "path", None)
        if not path:
            return
        data = {k: getattr(self, k) for k in ("rotate_minutes", "busy_enabled",
                                               "plant_enabled", "disabled", "only_folder")}
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=2))
        tmp.replace(path)


SPECIALS = {  # smart scenes: they can be tried and switched off, never deleted
    "busy": "Busy light",
    "plant-thirsty-0": "Dumbo, very thirsty",
    "plant-thirsty-2": "Dumbo, thirsty",
    "plant-happy": "Dumbo, just watered",
}
SPECIAL_SETTING = {"busy": "busy_enabled", "plant": "plant_enabled"}


class Agent:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.device = Tuneshine(cfg.tuneshine_url)
        self.calendar = Calendar(cfg)
        self.image = cfg.busy_image.read_bytes()
        self.library = IdleLibrary(cfg.idle_dirs, cfg.builtin_idle_dir)
        self.plant = PlantWatch(cfg)
        self.settings = Settings.load(cfg)
        self.lock = threading.RLock()          # tick vs. web requests
        self.wake = threading.Event()          # web requests wake the loop early
        self.idle_id: str | None = None        # idle image currently chosen
        self.idle_data: bytes | None = None
        self.next_rotate = 0.0                 # time.monotonic() deadline
        self.pinned = False
        self.preview: tuple[str, str, bytes, float] | None = None  # id, title, data, until
        self.posted_until: datetime | None = None
        self.busy_skip: tuple[datetime, datetime] | None = None   # busy light off from, until
        self.sent: dict[str, bytes] = {}       # itemId -> image we last posted
        self.showing: dict = {"kind": "starting"}
        self.state: dict = {}                  # last /state from the Tuneshine
        self.device_ok = False
        self.last_status = None
        self.warned_clock = False
        self.running = True

    # -- helpers ----------------------------------------------------------

    def status(self, text: str) -> None:
        if text != self.last_status:
            log.info(text)
            self.last_status = text

    def _show_idle(self, key: str, title: str, data: bytes) -> None:
        self.device.show_idle(data, title, key)
        self._posted(key, data)

    def _posted(self, key: str | None, data: bytes | None = None) -> None:
        """Remember what we just put on the Tuneshine (for the web app's mirror)."""
        self.sent = {key: data} if key else {}
        self.state = {**self.state, "localMetadata": {"itemId": key} if key else None}

    def is_disabled(self, item_id: str) -> bool:
        off = self.settings.disabled
        folder = folder_of(item_id)
        return item_id in off or (bool(folder) and folder_key(folder, item_id.split("/")[0]) in off)

    def only_folder_items(self) -> list[str]:
        """The playable images in the "only this folder" folder, if one is chosen."""
        only = self.settings.only_folder
        return [i for i in self.library.items()
                if only and i.startswith(f"mine/{only}/") and not self.is_disabled(i)]

    def in_rotation(self, item_id: str) -> bool:
        if self.is_disabled(item_id):
            return False
        only = self.settings.only_folder
        # A chosen folder with nothing playable in it falls back to everything.
        return not only or item_id.startswith(f"mine/{only}/") or not self.only_folder_items()

    def pick_idle(self) -> None:
        skip = {i for i in self.library.items() if not self.in_rotation(i)}
        # never "change" to the image already showing, unless it's the only one
        picked = self.library.next(skip | {self.idle_id}) or self.library.next(skip)
        self.idle_id, self.idle_data = picked if picked else (None, None)
        self.next_rotate = time.monotonic() + self.settings.rotate_minutes * 60

    def special(self, name: str) -> bytes | None:
        if name == "busy":
            return self.image
        if name.startswith("plant-"):
            path = self.cfg.plant_dir / f"{name[len('plant-'):]}.webp"
            return path.read_bytes() if path.exists() else None
        return None

    # -- the loop ---------------------------------------------------------

    def tick(self) -> None:
        with self.lock:
            self._tick()

    def _tick(self) -> None:
        now = utcnow()
        self.calendar.refresh_if_due(now)
        if self.settings.plant_enabled:
            self.plant.refresh_if_due()
        until = busy_until(self.calendar.intervals, now) if self.settings.busy_enabled else None
        if self.busy_skip and now >= self.busy_skip[1]:
            self.busy_skip = None
        if until and self.busy_skip and self.busy_skip[0] <= now:
            until = None  # skipped from the web app

        try:
            st = self.device.state()
        except Exception:
            self.device_ok = False
            raise
        self.device_ok, self.state = True, st
        remote = st.get("remoteMetadata") or {}
        local = st.get("localMetadata") or {}
        item = str(local.get("itemId") or "")
        music_playing = remote.get("idle") is False
        busy_showing = item == BUSY_ID
        foreign_local = bool(local) and not item.startswith(PREFIX)

        # 0) The Tuneshine's own sleep schedule (set in the Tuneshine app). Any
        #    image we post lights the screen, so take ours off and wait.
        sleep_until = (st.get("schedule") or {}).get("sleepUntil")
        if sleep_until is not None:
            wake = sleep_label(sleep_until)
            if item.startswith(PREFIX):
                self.device.clear()
                self._posted(None)
                log.info("Tuneshine asleep until %s: took our image off", wake)
            self.showing = {"kind": "asleep", "title": f"Asleep until {wake}", "until": wake}
            self.status(f"Tuneshine asleep until {wake}")
            return

        if foreign_local:
            self.showing = {"kind": "other", "title": local.get("trackName") or "Another app"}
            self.status("another app's image is on the Tuneshine; leaving it alone")
            return

        # 1) Busy light: only while a meeting is on and no music is playing.
        if until is not None and not music_playing:
            if not busy_showing or self.posted_until != until:
                clock_synced = bool((st.get("schedule") or {}).get("clockSynced"))
                self.device.show_busy(self.image, until, clock_synced)
                self._posted(BUSY_ID, self.image)
                self.posted_until = until
                log.info("showing busy until %s", until.astimezone().strftime("%H:%M"))
            self.showing = {"kind": "busy", "title": "Busy light", "until": until.isoformat()}
            self.status(f"busy until {until.astimezone().strftime('%H:%M')}")
            return
        self.posted_until = None

        # 2) Music: the artwork wins. The busy image would cover it, so remove
        #    it; an idle image is fine, the Tuneshine already shows music on top.
        if music_playing:
            if busy_showing:
                self.device.clear()
                self._posted(None)
                log.info("cleared busy image (music playing)")
            self.showing = {"kind": "music", "title": remote.get("trackName") or "Music",
                            "artist": remote.get("artistName"), "album": remote.get("albumName")}
            self.status("music playing; artwork wins" + (" (meeting on)" if until else ""))
            return

        # 3) A scene you are trying from the web app.
        if self.preview and time.monotonic() < self.preview[3]:
            pid, title, data, end = self.preview
            key = PREFIX + "preview:" + pid
            if item != key:
                self._show_idle(key, title, data)
                log.info("previewing %s", pid)
            self.showing = {"kind": "preview", "id": pid, "title": title,
                            "seconds_left": int(end - time.monotonic())}
            return
        self.preview = None

        # 4) Plant reminder: Dumbo needs water (or was just watered).
        scene = self.plant.scene() if self.settings.plant_enabled else None
        if scene:
            name, data = scene
            if item != IDLE_PREFIX + name:
                self._show_idle(IDLE_PREFIX + name, name, data)
                log.info("showing %s", name)
            self.showing = {"kind": "plant", "id": name,
                            "title": "Dumbo was watered" if name == "plant-happy"
                            else "Dumbo needs water"}
            self.status(f"free, plant scene: {name}")
            return

        # 5) Idle art, rotating every rotate_minutes unless pinned.
        if (self.idle_id is None
                or (not self.pinned and time.monotonic() >= self.next_rotate)
                or (not self.pinned and not self.in_rotation(self.idle_id))
                or (self.idle_id not in self.library.items())):
            self.pick_idle()
        if self.idle_id is None:
            if busy_showing:
                self.device.clear()
                self._posted(None)
                log.info("cleared busy image (meeting over)")
            self.showing = {"kind": "none", "title": "Nothing in the rotation"}
            self.status("free (no idle images)")
            return
        key = IDLE_PREFIX + self.idle_id
        if item != key:
            self._show_idle(key, title_of(self.idle_id), self.idle_data)
            log.info("showing idle image %s", self.idle_id)
            clock = st.get("clock") or {}
            if clock.get("enabled") and not self.warned_clock:
                log.warning("the Tuneshine clock is on and draws over idle images; "
                            "turn it off in the Tuneshine app to see them")
                self.warned_clock = True
        self.showing = {"kind": "idle", "id": self.idle_id, "title": title_of(self.idle_id)}
        self.status(f"free, idle image: {self.idle_id}")

    # -- actions from the web app -----------------------------------------

    def play(self, item_id: str, pin: bool = False) -> None:
        with self.lock:
            data = self.library.get(item_id)
            if not data:
                raise KeyError(item_id)
            self.idle_id, self.idle_data = item_id, data
            self.next_rotate = time.monotonic() + self.settings.rotate_minutes * 60
            self.pinned = pin
            self.preview = None
        self.wake.set()

    def set_pinned(self, pinned: bool) -> None:
        with self.lock:
            self.pinned = pinned
            if not pinned:
                self.next_rotate = time.monotonic() + self.settings.rotate_minutes * 60
        self.wake.set()

    def skip(self) -> None:
        with self.lock:
            self.pinned = False
            self.preview = None
            self.next_rotate = 0.0
        self.wake.set()

    def try_scene(self, scene_id: str, seconds: int = 60) -> None:
        with self.lock:
            if scene_id in SPECIALS:
                data, title = self.special(scene_id), SPECIALS[scene_id]
            else:
                data, title = self.library.get(scene_id), title_of(scene_id)
            if not data:
                raise KeyError(scene_id)
            self.preview = (scene_id, title, data, time.monotonic() + seconds)
        self.wake.set()

    def skip_meeting(self) -> datetime:
        """Busy light off until the next meeting starts.

        In a meeting: from now until the next event starts (or this busy
        block ends). Before a meeting: the same for the next meeting.
        Returns when the busy light may show again.
        """
        with self.lock:
            now = utcnow()
            block = next(((s, e) for s, e in self.calendar.intervals if e > now), None)
            if block is None:
                raise KeyError("no meeting to skip")
            frm = max(now, block[0])
            nxt = next((s for s in self.calendar.starts if s > frm), None)
            until = min(nxt, block[1]) if nxt else block[1]
            self.busy_skip = (frm, until)
            log.info("busy light skipped until %s", until.astimezone().strftime("%H:%M"))
        self.wake.set()
        return until

    def unskip_meeting(self) -> None:
        with self.lock:
            self.busy_skip = None
        self.wake.set()

    def stop_preview(self) -> None:
        with self.lock:
            self.preview = None
        self.wake.set()

    def update_settings(self, changes: dict) -> None:
        with self.lock:
            s = self.settings
            if "rotate_minutes" in changes:
                s.rotate_minutes = max(1.0, min(24 * 60.0, float(changes["rotate_minutes"])))
                self.next_rotate = min(self.next_rotate, time.monotonic() + s.rotate_minutes * 60)
            for key in ("busy_enabled", "plant_enabled"):
                if key in changes:
                    setattr(s, key, bool(changes[key]))
            if "only_folder" in changes:
                only = str(changes["only_folder"] or "")
                if only and only not in self.library.folders(self.library.upload_dir):
                    raise LookupError(f"there's no folder called {only}")
                s.only_folder = only
                if only:
                    self.pinned = False        # "only this folder" starts rotating it now
            for item_id, on in (changes.get("enabled") or {}).items():
                if on and item_id in s.disabled:
                    s.disabled.remove(item_id)
                elif not on and item_id not in s.disabled:
                    s.disabled.append(item_id)
            s.save()
        self.wake.set()

    # -- your images and folders (only the "mine" folder is managed) -------

    def _mine_dir(self) -> Path:
        d = self.library.upload_dir
        if d is None:
            raise ValueError("no images folder is set up (IMAGES_DIR)")
        return d

    def _mine_item(self, item_id: str) -> Path:
        path = self.library.items().get(item_id)
        if not path or not item_id.startswith("mine/"):
            raise LookupError("only your own images can be changed")
        return path

    def _folder_dir(self, folder: str, must_exist: bool = True) -> Path:
        base = self._mine_dir()
        if not folder:
            return base
        if folder != clean_name(folder, "") or folder.startswith("."):
            raise ValueError("that isn't a valid folder name")
        d = base / folder
        if must_exist and not d.is_dir():
            raise LookupError(f"there's no folder called {folder}")
        return d

    @staticmethod
    def _free_path(d: Path, stem: str, suffix: str, current: Path | None = None) -> Path:
        target, n = d / f"{stem}{suffix}", 2
        while target.exists() and target != current:
            target, n = d / f"{stem}-{n}{suffix}", n + 1
        return target

    def _relabel(self, mapping: dict[str, str]) -> None:
        """After files or folders moved: carry ids over in settings and state."""
        if not mapping:
            return
        s = self.settings
        s.disabled = [mapping.get(i, i) for i in s.disabled]
        s.save()
        if self.idle_id in mapping:
            self.idle_id = mapping[self.idle_id]
        lib = self.library
        lib.playlist = [mapping.get(i, i) for i in lib.playlist]
        if lib.last in mapping:
            lib.last = mapping[lib.last]

    def _move_file(self, item_id: str, path: Path, target: Path) -> str:
        if target != path:
            path.rename(target)
            if path in self.library.cache:
                self.library.cache[target] = self.library.cache.pop(path)
        folder = target.parent.name if target.parent != self._mine_dir() else ""
        new_id = f"mine/{folder}/{target.name}" if folder else f"mine/{target.name}"
        self._relabel({item_id: new_id})
        return new_id

    def save_upload(self, data: bytes, name: str, folder: str = "") -> str:
        with self.lock:
            d = self._folder_dir(folder)
            target = self._free_path(d, clean_name(name), ".webp")
            target.write_bytes(data)
        return f"mine/{folder}/{target.name}" if folder else f"mine/{target.name}"

    def rename_item(self, item_id: str, name: str) -> str:
        with self.lock:
            path = self._mine_item(item_id)
            target = self._free_path(path.parent, clean_name(name), path.suffix, current=path)
            new_id = self._move_file(item_id, path, target)
        log.info("renamed %s to %s", item_id, new_id)
        return new_id

    def move_item(self, item_id: str, folder: str) -> str:
        with self.lock:
            path = self._mine_item(item_id)
            d = self._folder_dir(folder)
            if d == path.parent:
                return item_id
            target = self._free_path(d, path.stem, path.suffix)
            new_id = self._move_file(item_id, path, target)
        log.info("moved %s to %s", item_id, new_id)
        return new_id

    def create_folder(self, name: str) -> str:
        with self.lock:
            name = clean_name(name, "")
            if not name:
                raise ValueError("give the folder a name")
            d = self._folder_dir(name, must_exist=False)
            if d.exists():
                raise ValueError(f"there's already a folder called {name}")
            d.mkdir()
        log.info("created folder %s", name)
        return name

    def rename_folder(self, folder: str, new_name: str) -> str:
        with self.lock:
            old = self._folder_dir(folder)
            new_name = clean_name(new_name, "")
            if not new_name:
                raise ValueError("give the folder a name")
            if new_name == folder:
                return folder
            new = self._folder_dir(new_name, must_exist=False)
            if new.exists():
                raise ValueError(f"there's already a folder called {new_name}")
            before = [i for i in self.library.items() if i.startswith(f"mine/{folder}/")]
            old.rename(new)
            for path in [p for p in self.library.cache if p.parent == old]:
                self.library.cache[new / path.name] = self.library.cache.pop(path)
            mapping = {i: f"mine/{new_name}/{i.split('/', 2)[2]}" for i in before}
            mapping[folder_key(folder)] = folder_key(new_name)
            if self.settings.only_folder == folder:
                self.settings.only_folder = new_name
            self._relabel(mapping)
        log.info("renamed folder %s to %s", folder, new_name)
        return new_name

    def delete_folder(self, folder: str) -> int:
        """Remove a folder; its images move back to the top level, never deleted."""
        with self.lock:
            d = self._folder_dir(folder)
            if not folder:
                raise ValueError("pick a folder")
            moved = 0
            for item_id, path in list(self.library.items().items()):
                if item_id.startswith(f"mine/{folder}/"):
                    self._move_file(item_id, path, self._free_path(self._mine_dir(), path.stem, path.suffix))
                    moved += 1
            for leftover in d.iterdir():       # hidden files (.DS_Store and the like)
                if leftover.is_file() and leftover.name.startswith("."):
                    leftover.unlink()
            d.rmdir()                          # fails if anything else is still in it
            if self.settings.only_folder == folder:
                self.settings.only_folder = ""
            self._relabel({folder_key(folder): ""})
            self.settings.disabled = [i for i in self.settings.disabled if i]
            self.settings.save()
        log.info("deleted folder %s (%d images moved out)", folder, moved)
        return moved

    def set_brightness(self, active: int | None = None, idle: int | None = None) -> None:
        body = {k: max(1, min(100, int(v))) for k, v in (("active", active), ("idle", idle))
                if v is not None}
        if body:
            _http("POST", f"{self.cfg.tuneshine_url}/brightness", json.dumps(body).encode(),
                  "application/json", timeout=5)
        self.wake.set()

    # -- what the web app reads -------------------------------------------

    def snapshot(self) -> dict:
        now = utcnow()
        st = self.state or {}
        upcoming = [(s, e) for s, e in self.calendar.intervals if e > now]
        cal: dict = {"ok": bool(self.calendar.intervals) or self.cfg.calendar_url is not None,
                     "enabled": self.settings.busy_enabled}
        if upcoming:
            s, e = upcoming[0]
            cal["in_meeting"] = s <= now
            cal["start"], cal["end"] = s.isoformat(), e.isoformat()
        if self.busy_skip:
            cal["skipped_from"] = self.busy_skip[0].isoformat()
            cal["skipped_until"] = self.busy_skip[1].isoformat()
        p = self.plant
        brightness = (st.get("config") or {}).get("brightness") or {}
        return {
            "showing": self.showing,
            "device": {"ok": self.device_ok, "name": st.get("name"),
                       "brightness": {"active": brightness.get("active"),
                                      "idle": brightness.get("idle")},
                       "clock_on": bool((st.get("clock") or {}).get("enabled"))},
            "rotation": {"id": self.idle_id, "pinned": self.pinned,
                         "next_in": max(0, int(self.next_rotate - time.monotonic())),
                         "minutes": self.settings.rotate_minutes},
            "calendar": cal,
            "plant": {"available": p.enabled, "enabled": self.settings.plant_enabled,
                      "entity": self.cfg.plant_entity, "state": p.state,
                      "moisture": p.moisture, "thirsty": p.thirsty,
                      "reachable": p.enabled and p.failures == 0 and p.state is not None},
            "settings": {"busy_enabled": self.settings.busy_enabled,
                         "plant_enabled": self.settings.plant_enabled,
                         "rotate_minutes": self.settings.rotate_minutes},
            "uploads": self.library.upload_dir is not None,
            "image_key": self._image_key(),
        }

    def _image_key(self) -> str:
        st = self.state or {}
        local = st.get("localMetadata") or {}
        remote = st.get("remoteMetadata") or {}
        if remote.get("idle") is False:
            return "remote:" + str(remote.get("imageUrl") or remote.get("itemId"))
        if local:
            return "local:" + str(local.get("itemId"))
        return "remote:" + str(remote.get("imageUrl") or remote.get("itemId"))

    def library_listing(self) -> dict:
        disabled = set(self.settings.disabled)
        items = []
        for i in self.library.items():
            source, folder = i.split("/", 1)[0], folder_of(i)
            items.append({"id": i, "title": title_of(i), "source": source, "folder": folder,
                          "enabled": i not in disabled,
                          "folder_enabled": not folder or folder_key(folder, source) not in disabled,
                          "deletable": i.startswith("mine/")})
        folders = [{"name": f, "count": sum(1 for i in items if i["source"] == "mine"
                                             and i["folder"] == f),
                    "enabled": folder_key(f) not in disabled}
                   for f in self.library.folders(self.library.upload_dir)]
        specials = []
        for k, v in SPECIALS.items():
            setting = SPECIAL_SETTING[k.split("-", 1)[0]]
            available = setting != "plant_enabled" or self.plant.enabled
            specials.append({"id": k, "title": v, "setting": setting, "available": available,
                             "enabled": available and getattr(self.settings, setting),
                             "deletable": False})
        only = self.settings.only_folder
        return {"items": items, "folders": folders, "specials": specials, "only_folder": only,
                "only_folder_empty": bool(only) and not self.only_folder_items()}

    # -- run --------------------------------------------------------------

    def shutdown(self, *_):
        self.running = False
        self.wake.set()

    def run(self) -> None:
        signal.signal(signal.SIGTERM, self.shutdown)
        signal.signal(signal.SIGINT, self.shutdown)
        log.info("tuneshine-agent starting: device=%s poll=%ss", self.cfg.tuneshine_url,
                 self.cfg.poll_seconds)
        if self.cfg.web_port:
            import web
            web.start(self, self.cfg.web_port)
        failures = 0
        while self.running:
            try:
                self.tick()
                failures = 0
            except (error.URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
                failures += 1
                if failures in (1, 10) or failures % 120 == 0:
                    log.warning("Tuneshine unreachable (%s), attempt %d", exc, failures)
            except Exception:
                log.exception("unexpected error")
            self.wake.wait(self.cfg.poll_seconds)
            self.wake.clear()
        # On shutdown, take our image down so the Tuneshine's own idle screen returns.
        try:
            st = self.device.state()
            if str((st.get("localMetadata") or {}).get("itemId") or "").startswith(PREFIX):
                self.device.clear()
                log.info("cleared our image on shutdown")
        except Exception as exc:
            log.warning("could not clear image on shutdown: %s", exc)
        log.info("stopped")


def main() -> None:
    logging.basicConfig(
        level=getattr(logging, (_env("LOG_LEVEL", "INFO") or "INFO").upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    Agent(Config.from_env()).run()


if __name__ == "__main__":
    main()
