#!/usr/bin/env python3
"""Tuneshine agent: show a "busy" animation while the work calendar has a meeting.

What the Tuneshine shows, highest priority first:
  1. Music artwork (Apple Music etc., sent by the Tuneshine server)
  2. The busy animation, while the work calendar has a meeting right now
  3. The Tuneshine's own idle screen (the clock)

The busy animation is sent as a normal (non-idle) image so it covers the
clock. Normal images also cover music artwork, so this agent enforces
"music wins" itself: it polls /state every few seconds and removes its image
as soon as music starts, then puts it back when music stops.

Every image is posted with an expiry at the meeting's end, so the screen
clears on time even if this agent dies mid-meeting.

Configuration is all environment variables; see README.md.
"""
from __future__ import annotations

import json
import logging
import os
import signal
import sys
import time
import uuid
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib import error, request

log = logging.getLogger("tuneshine-agent")

ITEM_ID = "tuneshine-agent:busy"
MAX_EXPIRY = timedelta(days=7)  # device limit for expiresIn / expiresAt


# --------------------------------------------------------------------------
# Config


def _env(name: str, default: str | None = None) -> str | None:
    value = os.environ.get(name)
    return value if value not in (None, "") else default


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

    @classmethod
    def from_env(cls) -> "Config":
        url = _env("CALENDAR_URL")
        url_file = _env("CALENDAR_URL_FILE")
        if not url and url_file:
            url = Path(url_file).read_text().strip()
        tuneshine = _env("TUNESHINE_URL")
        if not tuneshine:
            sys.exit("TUNESHINE_URL is required, e.g. http://192.168.4.24")
        fake = _env("FAKE_MEETING")
        if not url and not fake:
            sys.exit("Set CALENDAR_URL or CALENDAR_URL_FILE (or FAKE_MEETING for testing)")
        here = Path(__file__).resolve().parent
        return cls(
            tuneshine_url=tuneshine.rstrip("/"),
            busy_image=Path(_env("BUSY_IMAGE", str(here / "assets" / "busy-drift.webp"))),
            poll_seconds=float(_env("POLL_SECONDS", "5")),
            calendar_refresh_seconds=float(_env("CALENDAR_REFRESH_SECONDS", "120")),
            calendar_url=url,
            fake_meeting=fake,
            max_event_hours=float(_env("MAX_EVENT_HOURS", "8")),
            merge_gap_seconds=float(_env("MERGE_GAP_SECONDS", "60")),
            include_all_day=_env("INCLUDE_ALL_DAY", "false").lower() in ("1", "true", "yes"),
        )


# --------------------------------------------------------------------------
# HTTP helpers (stdlib only)


def _http(method: str, url: str, body: bytes | None = None,
          content_type: str | None = None, timeout: float = 10) -> bytes:
    req = request.Request(url, data=body, method=method)
    if content_type:
        req.add_header("Content-Type", content_type)
    req.add_header("User-Agent", "tuneshine-agent/1.0")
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

    def show(self, image: bytes, until: datetime, clock_synced: bool) -> None:
        meta: dict = {"itemId": ITEM_ID, "serviceName": "Tuneshine Agent"}
        remaining = min(until - utcnow(), MAX_EXPIRY)
        if clock_synced:
            meta["expiresAt"] = (utcnow() + remaining).strftime("%Y-%m-%dT%H:%M:%SZ")
        else:
            meta["expiresIn"] = max(1, int(remaining.total_seconds()))
        body, ctype = _multipart({"metadata": json.dumps(meta)},
                                 {"image": ("busy.webp", "image/webp", image)})
        _http("POST", f"{self.base}/image", body, ctype)

    def clear(self) -> None:
        _http("DELETE", f"{self.base}/image", timeout=5)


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
# Main loop


class Agent:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.device = Tuneshine(cfg.tuneshine_url)
        self.calendar = Calendar(cfg)
        self.image = cfg.busy_image.read_bytes()
        self.posted_until: datetime | None = None
        self.last_status = None
        self.running = True

    def status(self, text: str) -> None:
        if text != self.last_status:
            log.info(text)
            self.last_status = text

    def tick(self) -> None:
        now = utcnow()
        self.calendar.refresh_if_due(now)
        until = busy_until(self.calendar.intervals, now)

        st = self.device.state()
        remote = st.get("remoteMetadata") or {}
        local = st.get("localMetadata") or {}
        music_playing = remote.get("idle") is False
        ours_showing = local.get("itemId") == ITEM_ID
        foreign_local = bool(local) and not ours_showing

        want_busy = until is not None and not music_playing

        if want_busy and foreign_local:
            self.status("busy, but another app's image is on the Tuneshine; leaving it alone")
            return

        if want_busy:
            if not ours_showing or self.posted_until != until:
                clock_synced = bool((st.get("schedule") or {}).get("clockSynced"))
                self.device.show(self.image, until, clock_synced)
                self.posted_until = until
                log.info("showing busy until %s", until.astimezone().strftime("%H:%M"))
            self.status(f"busy until {until.astimezone().strftime('%H:%M')}")
            return

        if ours_showing:
            self.device.clear()
            log.info("cleared busy image (%s)", "music playing" if music_playing else "meeting over")
        self.posted_until = None
        if until is not None and music_playing:
            self.status("busy, but music is playing; artwork wins")
        else:
            self.status("free")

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
        # On shutdown, take our image down so the clock comes back.
        try:
            st = self.device.state()
            if (st.get("localMetadata") or {}).get("itemId") == ITEM_ID:
                self.device.clear()
                log.info("cleared busy image on shutdown")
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
