"""Offline tests for the calendar logic (no Tuneshine or network needed).

Run: python -m unittest test_agent.py
"""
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


if __name__ == "__main__":
    unittest.main()
