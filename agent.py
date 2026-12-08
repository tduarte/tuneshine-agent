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
import signal
import sys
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
IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"}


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

    def show_idle(self, image: bytes, name: str) -> None:
        self.post(image, {"itemId": IDLE_PREFIX + name, "trackName": name,
                          "idle": True, "overridable": True})

    def clear(self) -> None:
        _http("DELETE", f"{self.base}/image", timeout=5)


# --------------------------------------------------------------------------
# Idle images


def to_tuneshine_webp(path: Path) -> bytes:
    """Convert any image or animation to a 64x64 WebP the Tuneshine accepts.

    Centre-crops to a square, scales to 64x64 (nearest-neighbour for small
    pixel art, Lanczos otherwise), keeps animation frames and timing, and
    flattens transparency onto black (black LEDs are off).
    """
    from PIL import Image, ImageEnhance, ImageFilter, ImageSequence

    data = path.read_bytes()
    with Image.open(io.BytesIO(data)) as im:
        if (im.format == "WEBP" and im.size == (PANEL, PANEL) and len(data) <= MAX_UPLOAD):
            return data  # already panel-ready
        frames, durations = [], []
        for frame in ImageSequence.Iterator(im):
            durations.append(max(20, int(frame.info.get("duration", 100) or 100)))
            rgba = frame.convert("RGBA")
            w, h = rgba.size
            side = min(w, h)
            box = ((w - side) // 2, (h - side) // 2, (w - side) // 2 + side, (h - side) // 2 + side)
            sq = rgba.crop(box)
            pixel_art = side <= PANEL * 4 and side % PANEL == 0
            sq = sq.resize((PANEL, PANEL), Image.NEAREST if pixel_art else Image.LANCZOS)
            bg = Image.new("RGB", (PANEL, PANEL), (0, 0, 0))
            bg.paste(sq, mask=sq.split()[3])
            if not pixel_art:
                # Photos lose edge contrast when shrunk this far; win some back.
                bg = bg.filter(ImageFilter.UnsharpMask(radius=0.8, percent=90, threshold=2))
                bg = ImageEnhance.Contrast(bg).enhance(1.08)
                bg = ImageEnhance.Color(bg).enhance(1.15)
            frames.append(bg)

    def encode(frs, durs, lossless, quality=90):
        buf = io.BytesIO()
        opts = dict(format="WEBP", method=6, lossless=lossless, quality=100 if lossless else quality)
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
        raise ValueError(f"{path.name} is still over 768 kB after shrinking")
    return out


class IdleLibrary:
    """Shuffled rotation over the images in the idle folders."""

    def __init__(self, dirs: list[Path]):
        self.dirs = dirs
        self.cache: dict[Path, tuple[float, bytes | None]] = {}  # None = failed
        self.playlist: list[Path] = []
        self.last: Path | None = None

    def files(self) -> list[Path]:
        found = []
        for d in self.dirs:
            if d.is_dir():
                found += [p for p in sorted(d.iterdir())
                          if p.suffix.lower() in IMAGE_SUFFIXES and not p.name.startswith(".")]
        return found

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

    def next(self) -> tuple[str, bytes] | None:
        """Next image in the shuffled rotation, rescanning the folders as needed."""
        for _ in range(2):
            if not self.playlist:
                files = self.files()
                random.shuffle(files)
                if len(files) > 1 and files[0] == self.last:
                    files.append(files.pop(0))  # no immediate repeat across reshuffles
                self.playlist = files
            while self.playlist:
                path = self.playlist.pop(0)
                if not path.exists():
                    continue
                data = self.load(path)
                if data:
                    self.last = path
                    return path.stem, data
        return None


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
    return merge(out, timedelta(seconds=cfg.merge_gap_seconds))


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
        self.next_refresh = utcnow()
        if cfg.fake_meeting:
            # "START:DURATION" in seconds from now, e.g. "10:40"
            offset, duration = (float(x) for x in cfg.fake_meeting.split(":"))
            start = utcnow() + timedelta(seconds=offset)
            self.intervals = [(start, start + timedelta(seconds=duration))]
            log.info("FAKE_MEETING: busy %s -> %s (UTC)", start.strftime("%H:%M:%S"),
                     (start + timedelta(seconds=duration)).strftime("%H:%M:%S"))

    def refresh_if_due(self, now: datetime) -> None:
        if self.cfg.fake_meeting or now < self.next_refresh:
            return
        try:
            ics = _http("GET", self.cfg.calendar_url, timeout=20)
            self.intervals = busy_intervals_from_ics(ics, self.cfg, now)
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


class Agent:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.device = Tuneshine(cfg.tuneshine_url)
        self.calendar = Calendar(cfg)
        self.image = cfg.busy_image.read_bytes()
        self.library = IdleLibrary(cfg.idle_dirs)
        self.plant = PlantWatch(cfg)
        self.idle_name: str | None = None      # idle image currently chosen
        self.idle_data: bytes | None = None
        self.next_rotate = 0.0                 # time.monotonic() deadline
        self.posted_until: datetime | None = None
        self.last_status = None
        self.warned_clock = False
        self.running = True

    def status(self, text: str) -> None:
        if text != self.last_status:
            log.info(text)
            self.last_status = text

    def pick_idle(self) -> None:
        picked = self.library.next()
        self.idle_name, self.idle_data = picked if picked else (None, None)
        self.next_rotate = time.monotonic() + self.cfg.rotate_minutes * 60

    def tick(self) -> None:
        now = utcnow()
        self.calendar.refresh_if_due(now)
        self.plant.refresh_if_due()
        until = busy_until(self.calendar.intervals, now)

        st = self.device.state()
        remote = st.get("remoteMetadata") or {}
        local = st.get("localMetadata") or {}
        item = str(local.get("itemId") or "")
        music_playing = remote.get("idle") is False
        busy_showing = item == BUSY_ID
        foreign_local = bool(local) and not item.startswith(PREFIX)

        if foreign_local:
            self.status("another app's image is on the Tuneshine; leaving it alone")
            return

        # 1) Busy light: only while a meeting is on and no music is playing.
        if until is not None and not music_playing:
            if not busy_showing or self.posted_until != until:
                clock_synced = bool((st.get("schedule") or {}).get("clockSynced"))
                self.device.show_busy(self.image, until, clock_synced)
                self.posted_until = until
                log.info("showing busy until %s", until.astimezone().strftime("%H:%M"))
            self.status(f"busy until {until.astimezone().strftime('%H:%M')}")
            return
        self.posted_until = None

        # 2) Music: the artwork wins. The busy image would cover it, so remove
        #    it; an idle image is fine, the Tuneshine already shows music on top.
        if music_playing:
            if busy_showing:
                self.device.clear()
                log.info("cleared busy image (music playing)")
            self.status("music playing; artwork wins" + (" (meeting on)" if until else ""))
            return

        # 3) Plant reminder: Dumbo needs water (or was just watered).
        scene = self.plant.scene()
        if scene:
            name, data = scene
            if item != IDLE_PREFIX + name:
                self.device.show_idle(data, name)
                log.info("showing %s", name)
            self.status(f"free, plant scene: {name}")
            return

        # 4) Idle art, rotating every ROTATE_MINUTES.
        if self.idle_name is None or time.monotonic() >= self.next_rotate:
            self.pick_idle()
        if self.idle_name is None:
            if busy_showing:
                self.device.clear()
                log.info("cleared busy image (meeting over)")
            self.status("free (no idle images)")
            return
        if item != IDLE_PREFIX + self.idle_name:
            self.device.show_idle(self.idle_data, self.idle_name)
            log.info("showing idle image %s", self.idle_name)
            clock = st.get("clock") or {}
            if clock.get("enabled") and not self.warned_clock:
                log.warning("the Tuneshine clock is on and draws over idle images; "
                            "turn it off in the Tuneshine app to see them")
                self.warned_clock = True
        self.status(f"free, idle image: {self.idle_name}")

    def shutdown(self, *_):
        self.running = False

    def run(self) -> None:
        signal.signal(signal.SIGTERM, self.shutdown)
        signal.signal(signal.SIGINT, self.shutdown)
        log.info("tuneshine-agent starting: device=%s poll=%ss", self.cfg.tuneshine_url,
                 self.cfg.poll_seconds)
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
            deadline = time.monotonic() + self.cfg.poll_seconds
            while self.running and time.monotonic() < deadline:
                time.sleep(0.25)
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
