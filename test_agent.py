"""Offline tests for the calendar logic (no Tuneshine or network needed).

Run: python -m unittest test_agent.py
"""
import json
import unittest
from datetime import datetime, timedelta, timezone

import agent

ICS = b"""BEGIN:VCALENDAR
VERSION:2.0
PRODID:test
BEGIN:VTIMEZONE
TZID:Pacific Standard Time
BEGIN:STANDARD
DTSTART:16011104T020000
RRULE:FREQ=YEARLY;BYDAY=1SU;BYMONTH=11
TZOFFSETFROM:-0700
TZOFFSETTO:-0800
END:STANDARD
BEGIN:DAYLIGHT
DTSTART:16010311T020000
RRULE:FREQ=YEARLY;BYDAY=2SU;BYMONTH=3
TZOFFSETFROM:-0800
TZOFFSETTO:-0700
END:DAYLIGHT
END:VTIMEZONE
BEGIN:VEVENT
UID:standup
SUMMARY:Busy
DTSTART;TZID=Pacific Standard Time:20261201T090000
DTEND;TZID=Pacific Standard Time:20261201T093000
RRULE:FREQ=DAILY
EXDATE;TZID=Pacific Standard Time:20261208T090000
END:VEVENT
BEGIN:VEVENT
UID:back-to-back
SUMMARY:Busy
DTSTART:20261207T173000Z
DTEND:20261207T180000Z
END:VEVENT
BEGIN:VEVENT
UID:free-hold
SUMMARY:Busy
TRANSP:TRANSPARENT
DTSTART:20261207T200000Z
DTEND:20261207T210000Z
END:VEVENT
BEGIN:VEVENT
UID:cancelled
SUMMARY:Busy
STATUS:CANCELLED
DTSTART:20261207T220000Z
DTEND:20261207T230000Z
END:VEVENT
BEGIN:VEVENT
UID:ooo
SUMMARY:Busy
DTSTART:20261208T160000Z
DTEND:20261209T010000Z
END:VEVENT
BEGIN:VEVENT
UID:all-day
SUMMARY:Busy
DTSTART;VALUE=DATE:20261208
DTEND;VALUE=DATE:20261209
END:VEVENT
END:VCALENDAR"""


def cfg(**kw):
    base = dict(tuneshine_url="http://x", busy_image=None, poll_seconds=5,
                calendar_refresh_seconds=120, calendar_url="x", fake_meeting=None,
                max_event_hours=8, merge_gap_seconds=60, include_all_day=False)
    base.update(kw)
    return agent.Config(**base)


def utc(*a):
    return datetime(*a, tzinfo=timezone.utc)


class CalendarTests(unittest.TestCase):
    def setUp(self):
        self.now = utc(2026, 12, 7, 16, 0)
        self.blocks = agent.busy_intervals_from_ics(ICS, cfg(), self.now)

    def test_recurring_meeting_in_windows_timezone(self):
        # 09:00 PST on Dec 7 == 17:00 UTC, merged with the 17:30 meeting
        self.assertEqual(agent.busy_until(self.blocks, utc(2026, 12, 7, 17, 10)),
                         utc(2026, 12, 7, 18, 0))

    def test_back_to_back_meetings_merge(self):
        self.assertIn((utc(2026, 12, 7, 17, 0), utc(2026, 12, 7, 18, 0)), self.blocks)

    def test_exdate_skips_occurrence(self):
        self.assertIsNone(agent.busy_until(self.blocks, utc(2026, 12, 8, 17, 10)))

    def test_free_and_cancelled_are_ignored(self):
        self.assertIsNone(agent.busy_until(self.blocks, utc(2026, 12, 7, 20, 30)))
        self.assertIsNone(agent.busy_until(self.blocks, utc(2026, 12, 7, 22, 30)))

    def test_long_blocks_and_all_day_are_ignored(self):
        self.assertIsNone(agent.busy_until(self.blocks, utc(2026, 12, 8, 20, 0)))

    def test_all_day_can_be_included(self):
        blocks = agent.busy_intervals_from_ics(ICS, cfg(include_all_day=True), self.now)
        self.assertIsNotNone(agent.busy_until(blocks, utc(2026, 12, 8, 20, 0)))

    def test_free_between_meetings(self):
        self.assertIsNone(agent.busy_until(self.blocks, utc(2026, 12, 7, 18, 30)))


class ImageTests(unittest.TestCase):
    def setUp(self):
        import tempfile
        from pathlib import Path
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def _open(self, data):
        import io
        from PIL import Image
        return Image.open(io.BytesIO(data))

    def test_photo_is_cropped_and_scaled(self):
        from PIL import Image
        p = self.dir / "photo.jpg"
        Image.new("RGB", (400, 300), (10, 200, 30)).save(p)
        im = self._open(agent.to_tuneshine_webp(p))
        self.assertEqual((im.format, im.size), ("WEBP", (64, 64)))

    def test_animated_gif_keeps_frames(self):
        from PIL import Image
        p = self.dir / "anim.gif"
        frames = [Image.new("RGB", (128, 96), (i * 40, 0, 0)) for i in range(5)]
        frames[0].save(p, save_all=True, append_images=frames[1:], duration=120, loop=0)
        im = self._open(agent.to_tuneshine_webp(p))
        self.assertEqual(im.size, (64, 64))
        self.assertEqual(getattr(im, "n_frames", 1), 5)

    def test_transparent_png_flattens_to_black(self):
        from PIL import Image
        p = self.dir / "logo.png"
        Image.new("RGBA", (64, 64), (255, 255, 255, 0)).save(p)
        im = self._open(agent.to_tuneshine_webp(p)).convert("RGB")
        self.assertLess(max(im.getpixel((32, 32))), 8)

    def test_panel_ready_webp_passes_through(self):
        from pathlib import Path
        p = Path(agent.__file__).parent / "assets" / "idle" / "ocean.webp"
        self.assertEqual(agent.to_tuneshine_webp(p), p.read_bytes())

    def test_library_rotates_without_immediate_repeats(self):
        from PIL import Image
        for name in ("a", "b", "c"):
            Image.new("RGB", (64, 64)).save(self.dir / f"{name}.png")
        (self.dir / "notes.txt").write_text("not an image")
        lib = agent.IdleLibrary([self.dir])
        names = [lib.next()[0] for _ in range(9)]
        self.assertEqual(set(names), {"a", "b", "c"})
        self.assertTrue(all(x != y for x, y in zip(names, names[1:])))

    def test_broken_file_is_skipped(self):
        (self.dir / "broken.png").write_bytes(b"nope")
        from PIL import Image
        Image.new("RGB", (64, 64)).save(self.dir / "ok.png")
        lib = agent.IdleLibrary([self.dir])
        self.assertEqual({lib.next()[0] for _ in range(3)}, {"ok"})


class PlantTests(unittest.TestCase):
    def setUp(self):
        self.reply = {}
        self.calls = []
        self._orig = agent._http

        def fake_http(method, url, body=None, content_type=None, timeout=10, headers=None):
            self.calls.append((url, headers))
            return json.dumps(self.reply).encode()
        agent._http = fake_http
        self.watch = agent.PlantWatch(cfg(hass_url="ha.local:8123", hass_token="tok",
                                          plant_entity="plant.dumbo", plant_poll_seconds=0,
                                          plant_happy_seconds=60))

    def tearDown(self):
        agent._http = self._orig

    def set(self, state, problem="none", moisture=42):
        self.reply = {"state": state, "attributes": {"problem": problem, "moisture": moisture}}
        self.watch.refresh_if_due()

    def test_request(self):
        self.set("ok")
        url, headers = self.calls[0]
        self.assertEqual(url, "http://ha.local:8123/api/states/plant.dumbo")
        self.assertEqual(headers, {"Authorization": "Bearer tok"})

    def test_ok_shows_nothing(self):
        self.set("ok")
        self.assertIsNone(self.watch.scene())

    def test_thirsty_level_follows_moisture(self):
        for moisture, level in ((2, 0), (7, 1), (12, 2), (18, 3), (35, 3), (None, 0)):
            self.set("problem", "moisture low", moisture)
            name, data = self.watch.scene()
            self.assertEqual(name, f"plant-thirsty-{level}")
            self.assertTrue(data.startswith(b"RIFF"))

    def test_other_problems_ignored(self):
        self.set("problem", "battery low")
        self.assertIsNone(self.watch.scene())

    def test_watered_then_happy_then_nothing(self):
        self.set("problem", "moisture low, battery low", 9)
        self.assertEqual(self.watch.scene()[0], "plant-thirsty-1")
        self.set("ok", moisture=40)
        self.assertEqual(self.watch.scene()[0], "plant-happy")
        self.watch.happy_until = 0
        self.assertIsNone(self.watch.scene())

    def test_failure_keeps_last_state(self):
        self.set("problem", "moisture low", 3)
        agent._http = lambda *a, **k: (_ for _ in ()).throw(OSError("down"))
        self.watch.refresh_if_due()
        self.assertEqual(self.watch.scene()[0], "plant-thirsty-0")

    def test_disabled_without_token(self):
        watch = agent.PlantWatch(cfg(hass_url="ha.local:8123", plant_entity="plant.dumbo"))
        watch.refresh_if_due()
        self.assertIsNone(watch.scene())


if __name__ == "__main__":
    unittest.main()
