"""Offline tests for the calendar logic (no Tuneshine or network needed).

Run: python -m unittest test_agent.py
"""
import io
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
        self.assertEqual(set(names), {"mine/a.png", "mine/b.png", "mine/c.png"})
        self.assertTrue(all(x != y for x, y in zip(names, names[1:])))

    def test_broken_file_is_skipped(self):
        (self.dir / "broken.png").write_bytes(b"nope")
        from PIL import Image
        Image.new("RGB", (64, 64)).save(self.dir / "ok.png")
        lib = agent.IdleLibrary([self.dir])
        self.assertEqual({lib.next()[0] for _ in range(3)}, {"mine/ok.png"})

    def test_library_skips_disabled(self):
        from PIL import Image
        for name in ("a", "b"):
            Image.new("RGB", (64, 64)).save(self.dir / f"{name}.png")
        lib = agent.IdleLibrary([self.dir])
        self.assertEqual({lib.next({"mine/a.png"})[0] for _ in range(4)}, {"mine/b.png"})

    def test_builtin_folder_is_labelled(self):
        from pathlib import Path
        builtin = Path(agent.__file__).parent / "assets" / "idle"
        lib = agent.IdleLibrary([builtin, self.dir], builtin)
        self.assertIn("built-in/cat.webp", lib.items())
        self.assertEqual(lib.upload_dir, self.dir)

    def test_phone_photo_is_turned_upright(self):
        import io
        from PIL import Image
        # stored landscape, left red / right blue, tagged "rotate 90° clockwise to view"
        im = Image.new("RGB", (400, 400), (255, 0, 0))
        im.paste((0, 0, 255), (200, 0, 400, 400))
        exif = Image.Exif()
        exif[0x0112] = 6
        buf = io.BytesIO()
        im.save(buf, "JPEG", exif=exif)
        out = self._open(agent.to_tuneshine_webp(buf.getvalue(), "phone.jpg")).convert("RGB")
        top, bottom = out.getpixel((32, 4)), out.getpixel((32, 60))
        self.assertGreater(top[0], top[2])        # red is now on top
        self.assertGreater(bottom[2], bottom[0])  # blue at the bottom

    def test_bytes_input(self):
        import io
        from PIL import Image
        buf = io.BytesIO()
        Image.new("RGB", (300, 300), (200, 0, 0)).save(buf, "PNG")
        self.assertEqual(self._open(agent.to_tuneshine_webp(buf.getvalue(), "x.png")).size, (64, 64))


class CropTests(unittest.TestCase):
    def test_crop_box(self):
        self.assertEqual(agent.crop_box(400, 200, None), (100, 0, 300, 200))
        self.assertEqual(agent.crop_box(400, 200, {"x": 0, "y": 0.5, "zoom": 1}), (0, 0, 200, 200))
        self.assertEqual(agent.crop_box(400, 200, {"x": 1, "y": 0, "zoom": 2}), (300, 0, 400, 100))
        self.assertIsNone(agent.normal_crop({"x": 0.5, "y": 0.5, "zoom": 1}))
        self.assertIsNone(agent.normal_crop({"x": "nope"}))

    def test_crop_picks_the_side(self):
        from PIL import Image
        img = Image.new("RGB", (200, 100), (255, 0, 0))
        img.paste((0, 0, 255), (100, 0, 200, 100))
        buf = io.BytesIO(); img.save(buf, "PNG")
        left = Image.open(io.BytesIO(agent.to_tuneshine_webp(buf.getvalue(), crop={"x": 0, "y": 0.5})))
        right = Image.open(io.BytesIO(agent.to_tuneshine_webp(buf.getvalue(), crop={"x": 1, "y": 0.5})))
        self.assertGreater(left.convert("RGB").getpixel((32, 32))[0], 200)
        self.assertGreater(right.convert("RGB").getpixel((32, 32))[2], 200)


class PhonePhotoTests(unittest.TestCase):
    def test_iphone_jpeg_gain_map_is_not_animation(self):
        # iPhone JPEGs are MPO files: the photo, then a grey HDR gain map.
        from PIL import Image
        photo = Image.new("RGB", (300, 200), (200, 60, 40))
        gain = Image.new("RGB", (150, 100), (113, 113, 113))
        buf = io.BytesIO()
        photo.save(buf, "MPO", save_all=True, append_images=[gain])
        out = Image.open(io.BytesIO(agent.to_tuneshine_webp(buf.getvalue(), "IMG_0888.jpg")))
        self.assertEqual(getattr(out, "n_frames", 1), 1)
        self.assertGreater(out.convert("RGB").getpixel((32, 32))[0], 150)

    def test_gif_can_be_a_still(self):
        from PIL import Image
        frames = [Image.new("RGB", (64, 64), c) for c in ((255, 0, 0), (0, 0, 255))]
        buf = io.BytesIO()
        frames[0].save(buf, "GIF", save_all=True, append_images=frames[1:], duration=100, loop=0)
        anim = Image.open(io.BytesIO(agent.to_tuneshine_webp(buf.getvalue())))
        still = Image.open(io.BytesIO(agent.to_tuneshine_webp(buf.getvalue(), still=True)))
        self.assertEqual(anim.n_frames, 2)
        self.assertEqual(getattr(still, "n_frames", 1), 1)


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




class VideoTests(unittest.TestCase):
    @unittest.skipUnless(__import__("shutil").which("ffmpeg"), "ffmpeg not installed")
    def test_video_becomes_a_short_square_clip(self):
        import io
        import subprocess
        import tempfile
        from pathlib import Path
        from PIL import Image
        with tempfile.TemporaryDirectory() as d:
            clip = Path(d) / "clip.mp4"
            subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                            "testsrc2=size=320x180:rate=30:duration=4", "-pix_fmt", "yuv420p",
                            str(clip)], check=True)
            self.assertAlmostEqual(agent.video_duration(clip), 4.0, places=1)
            im = Image.open(io.BytesIO(agent.video_to_webp(clip, start=1, seconds=2)))
            self.assertEqual(im.size, (64, 64))
            self.assertEqual(im.n_frames, 2 * agent.VIDEO_FPS)
            still = Image.open(io.BytesIO(agent.video_to_webp(clip, start=2, still=True)))
            self.assertEqual(getattr(still, "n_frames", 1), 1)
            short = Path(d) / "live.mov"
            subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                            "testsrc2=size=320x180:rate=30:duration=2.5", "-pix_fmt", "yuv420p",
                            str(short)], check=True)
            self.assertTrue(agent.video_probe(short)["live_photo"])
            self.assertFalse(agent.video_probe(clip)["live_photo"])
            cropped = Image.open(io.BytesIO(agent.video_to_webp(
                clip, still=True, crop={"x": 0, "y": 0.5, "zoom": 2})))
            self.assertEqual(cropped.size, (64, 64))
            frame = Image.open(io.BytesIO(agent.video_frame_jpeg(clip, 1.0)))
            self.assertEqual(max(frame.size), 320)
            # videos dropped in the images folder work too
            self.assertEqual(Image.open(io.BytesIO(agent.to_tuneshine_webp(clip))).n_frames,
                             4 * agent.VIDEO_FPS)


class FakeDevice:
    def __init__(self):
        self.local = None
        self.posts = []
        self.schedule = {"clockSynced": True}

    def state(self):
        return {"remoteMetadata": {"idle": True}, "localMetadata": self.local,
                "schedule": self.schedule, "clock": {"enabled": False}}

    def post(self, image, meta):
        self.posts.append(meta)
        self.local = meta

    def show_busy(self, image, until, clock_synced):
        self.post(image, {"itemId": agent.BUSY_ID})

    def show_idle(self, image, name, key=None):
        self.post(image, {"itemId": key or agent.IDLE_PREFIX + name, "trackName": name})

    def clear(self):
        self.local = None


class AgentTests(unittest.TestCase):
    def setUp(self):
        import tempfile
        from pathlib import Path
        from PIL import Image
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name) / "images"
        self.dir.mkdir()
        for name, colour in (("red", (255, 0, 0)), ("blue", (0, 0, 255))):
            Image.new("RGB", (64, 64), colour).save(self.dir / f"{name}.png")
        here = Path(agent.__file__).parent
        self.agent = agent.Agent(cfg(fake_meeting="999999:1", busy_image=here / "assets" / "busy-drift.webp",
                                     idle_dirs=[self.dir], builtin_idle_dir=None,
                                     state_dir=Path(self.tmp.name)))
        self.dev = self.agent.device = FakeDevice()

    def tearDown(self):
        self.tmp.cleanup()

    def test_play_pin_skip(self):
        a = self.agent
        a.tick()
        a.play("mine/red.png")
        a.tick()
        self.assertEqual(self.dev.local["itemId"], agent.IDLE_PREFIX + "mine/red.png")
        a.set_pinned(True)
        a.next_rotate = 0
        a.tick()
        self.assertEqual(a.idle_id, "mine/red.png")          # pinned: no rotation
        a.skip()
        a.tick()
        self.assertEqual(a.idle_id, "mine/blue.png")

    def test_disabled_items_leave_the_rotation(self):
        a = self.agent
        a.update_settings({"enabled": {"mine/red.png": False}})
        for _ in range(4):
            a.skip(); a.tick()
            self.assertEqual(a.idle_id, "mine/blue.png")
        saved = (self.agent.cfg.state_dir / "settings.json").read_text()
        self.assertIn("mine/red.png", saved)
        self.assertEqual(agent.Settings.load(self.agent.cfg).disabled, ["mine/red.png"])

    def test_try_scene_then_back(self):
        a = self.agent
        a.tick()
        a.try_scene("busy", seconds=60)
        a.tick()
        self.assertEqual(self.dev.local["itemId"], agent.PREFIX + "preview:busy")
        self.assertEqual(a.snapshot()["showing"]["kind"], "preview")
        a.stop_preview()
        a.tick()
        self.assertTrue(self.dev.local["itemId"].startswith(agent.IDLE_PREFIX + "mine/"))

    def test_snapshot_and_listing(self):
        a = self.agent
        a.tick()
        snap = a.snapshot()
        self.assertEqual(snap["showing"]["kind"], "idle")
        self.assertTrue(snap["uploads"])
        ids = {i["id"] for i in a.library_listing()["items"]}
        self.assertEqual(ids, {"mine/red.png", "mine/blue.png"})
        specials = a.library_listing()["specials"]
        self.assertTrue(all(a.special(s["id"]) for s in specials))
        self.assertFalse(any(s["deletable"] for s in specials))
        a.update_settings({"busy_enabled": False})
        busy = next(s for s in a.library_listing()["specials"] if s["id"] == "busy")
        self.assertFalse(busy["enabled"])


class SleepTests(AgentTests):
    def test_agent_stands_down_while_the_tuneshine_sleeps(self):
        a, dev = self.agent, self.dev
        a.tick()
        self.assertTrue(dev.local["itemId"].startswith(agent.IDLE_PREFIX))
        dev.schedule = {"clockSynced": True, "sleepUntil": 480}
        a.tick()
        self.assertIsNone(dev.local)                        # our image is off: screen can sleep
        self.assertEqual(a.showing, {"kind": "asleep", "title": "Asleep until 8:00 AM",
                                     "until": "8:00 AM"})
        posted = len(dev.posts)
        a.skip(); a.play("mine/red.png"); a.tick(); a.tick()
        self.assertEqual(len(dev.posts), posted)            # nothing posted while asleep
        dev.schedule = {"clockSynced": True, "sleepUntil": None}
        a.tick()
        self.assertEqual(dev.local["itemId"], agent.IDLE_PREFIX + "mine/red.png")

    def test_sleep_label(self):
        self.assertEqual(agent.sleep_label(480), "8:00 AM")
        self.assertEqual(agent.sleep_label(1300), "9:40 PM")
        self.assertEqual(agent.sleep_label(0), "12:00 AM")
        self.assertEqual(agent.sleep_label(None), "later")


class FolderTests(AgentTests):
    """Runs AgentTests' setUp (red.png and blue.png in the images folder)."""

    def test_folders_rename_move_and_rotation(self):
        a = self.agent
        self.assertEqual(a.create_folder("Beach trip!"), "Beach trip")
        with self.assertRaises(ValueError):
            a.create_folder("Beach trip")
        a.play("mine/red.png", pin=True)
        a.update_settings({"enabled": {"mine/red.png": False}})
        moved = a.move_item("mine/red.png", "Beach trip")
        self.assertEqual(moved, "mine/Beach trip/red.png")
        self.assertTrue((self.dir / "Beach trip" / "red.png").exists())
        self.assertEqual(a.idle_id, moved)                  # what's showing follows the file
        self.assertIn(moved, a.settings.disabled)           # and so does "off"
        renamed = a.rename_item(moved, "Sunset/../x")
        self.assertEqual(renamed, "mine/Beach trip/Sunsetx.png")
        listing = a.library_listing()
        self.assertEqual(listing["folders"], [{"name": "Beach trip", "count": 1, "enabled": True}])
        item = next(i for i in listing["items"] if i["id"] == renamed)
        self.assertEqual((item["folder"], item["title"]), ("Beach trip", "Sunsetx"))
        # a whole folder can leave the rotation
        a.update_settings({"enabled": {renamed: True, "mine/Beach trip/": False}})
        self.assertTrue(a.is_disabled(renamed))
        a.set_pinned(False)
        for _ in range(3):
            a.skip(); a.tick()
            self.assertEqual(a.idle_id, "mine/blue.png")
        # renaming the folder keeps it switched off; deleting it keeps the images
        self.assertEqual(a.rename_folder("Beach trip", "Coast"), "Coast")
        self.assertIn("mine/Coast/", a.settings.disabled)
        (self.dir / "Coast" / ".DS_Store").write_text("x")
        self.assertEqual(a.delete_folder("Coast"), 1)
        self.assertFalse((self.dir / "Coast").exists())
        self.assertTrue((self.dir / "Sunsetx.png").exists())
        self.assertNotIn("mine/Coast/", a.settings.disabled)

    def test_names_cant_escape_the_images_folder(self):
        a = self.agent
        for bad in ("..", "../etc", "a/b", ".hidden"):
            with self.assertRaises((ValueError, LookupError)):
                a.move_item("mine/red.png", bad)
        self.assertEqual(a.create_folder("../../evil"), "evil")
        self.assertTrue((self.dir / "evil").is_dir())
        with self.assertRaises(LookupError):
            a.rename_item("built-in/forest.webp", "x")

    def test_play_only_one_folder(self):
        a = self.agent
        a.create_folder("Art")
        a.move_item("mine/red.png", "Art")
        a.tick()
        a.update_settings({"only_folder": "Art"})
        for _ in range(3):
            a.tick()
            self.assertEqual(a.idle_id, "mine/Art/red.png")
            a.skip()
        # renaming the folder keeps the choice; it's saved
        a.rename_folder("Art", "Gallery")
        a.tick()
        self.assertEqual((a.settings.only_folder, a.idle_id), ("Gallery", "mine/Gallery/red.png"))
        self.assertIn('"only_folder": "Gallery"', (a.cfg.state_dir / "settings.json").read_text())
        # nothing playable in it: everything rotates again, and the listing says so
        a.update_settings({"enabled": {"mine/Gallery/red.png": False}})
        a.skip(); a.tick()
        self.assertEqual(a.idle_id, "mine/blue.png")
        self.assertTrue(a.library_listing()["only_folder_empty"])
        # deleting the folder clears the choice; unknown folders are refused
        a.delete_folder("Gallery")
        self.assertEqual(a.settings.only_folder, "")
        with self.assertRaises(LookupError):
            a.update_settings({"only_folder": "Nope"})

    def test_upload_into_a_folder(self):
        a = self.agent
        a.create_folder("Art")
        self.assertEqual(a.save_upload(b"RIFFfake", "Samurai", "Art"), "mine/Art/Samurai.webp")
        self.assertEqual(a.save_upload(b"RIFFfake", "Samurai", "Art"), "mine/Art/Samurai-2.webp")


class SkipMeetingTests(unittest.TestCase):
    def test_skip_until_next_event(self):
        from datetime import timedelta
        from pathlib import Path
        here = Path(agent.__file__).parent
        a = agent.Agent(cfg(fake_meeting="999999:1", busy_image=here / "assets" / "busy-drift.webp",
                            builtin_idle_dir=None, idle_dirs=[here / "assets" / "idle"]))
        a.device = FakeDevice()
        now = agent.utcnow()
        # two back-to-back meetings: merged into one block, two starts
        m1 = (now - timedelta(minutes=10), now + timedelta(minutes=20))
        m2 = (m1[1], m1[1] + timedelta(minutes=30))
        a.calendar.intervals = agent.merge([m1, m2], timedelta(seconds=60))
        a.calendar.starts = [m1[0], m2[0]]
        a.tick()
        self.assertEqual(a.device.local["itemId"], agent.BUSY_ID)
        until = a.skip_meeting()
        self.assertEqual(until, m2[0])             # back on when the next meeting starts
        a.tick()
        self.assertNotEqual(a.device.local["itemId"], agent.BUSY_ID)
        self.assertEqual(a.snapshot()["calendar"]["skipped_until"], m2[0].isoformat())
        a.unskip_meeting()
        a.tick()
        self.assertEqual(a.device.local["itemId"], agent.BUSY_ID)


class WebTests(unittest.TestCase):
    def test_safe_stem(self):
        import web
        self.assertEqual(web.safe_stem("../../etc/pass wd!.png"), "pass wd")
        self.assertEqual(web.safe_stem("...."), "image")


if __name__ == "__main__":
    unittest.main()
