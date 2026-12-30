import json
import subprocess
import sys
import unittest
from datetime import datetime, timedelta
from unittest.mock import patch
from zoneinfo import ZoneInfo

from calendar_io import UTC, intervals
from meet import closed, gaps, main


def utc(day, hour=0):
    return datetime(2026, 3, day, hour, tzinfo=UTC)


def calendar(*entries):
    return "BEGIN:VCALENDAR\r\nVERSION:2.0\r\n" + "".join(
        "BEGIN:VEVENT\n" + e + "\nEND:VEVENT\n" for e in entries) + "END:VCALENDAR\n"


def busy(*entries, zone="UTC"):
    return sorted(intervals(calendar(*entries), ZoneInfo(zone), utc(1), utc(31)))


class CalendarTests(unittest.TestCase):
    def test_dst(self):
        data = "DTSTART;TZID=America/New_York:20260302T090000\nDURATION:PT1H\nRRULE:FREQ=WEEKLY;COUNT=2"
        self.assertEqual(busy(data), [(utc(2,14), utc(2,15)), (utc(9,13), utc(9,14))])

    def test_nonexistent_occurrence(self):
        data = "DTSTART;TZID=America/New_York:20260307T023000\nDURATION:PT1H\nRRULE:FREQ=DAILY;COUNT=2"
        self.assertEqual([a.day for a,b in busy(data)], [7,9])

    def test_all_day(self):
        self.assertEqual(busy("DTSTART;VALUE=DATE:20260308", zone="America/New_York"),
                         [(utc(8,5), utc(9,4))])

    def test_float_and_end(self):
        self.assertEqual(busy("DTSTART:20260302T090000\nDTEND:20260302T100000",zone="Asia/Tokyo"),
                         [(utc(2),utc(2,1))])

    def test_moved_cancelled_folded(self):
        common = "UID:abc\n"
        data = common+"DTSTART:20260301T100000Z\nDURATION:PT1H\nRRULE:FREQ=DAILY;\r\n COUNT=4\nEXDATE:20260302T100000Z\nRDATE:20260310T100000Z"
        move = common+"RECURRENCE-ID:20260303T100000Z\nDTSTART:20260305T120000Z\nDURATION:PT2H"
        cancel = common+"RECURRENCE-ID:20260304T100000Z\nSTATUS:CANCELLED"
        self.assertEqual(busy(move,data,cancel),[(utc(1,10),utc(1,11)),(utc(5,12),utc(5,14)),(utc(10,10),utc(10,11))])

    def test_until(self):
        data = "DTSTART:20260223T100000Z\nDURATION:PT1H\nRRULE:FREQ=WEEKLY;UNTIL=20260309T100000Z"
        self.assertEqual([a.day for a,b in busy(data)], [2,9])

    def test_cross_boundary(self):
        self.assertEqual(busy("DTSTART:20260228T230000Z\nDURATION:PT2H"),[(utc(1),utc(1,1))])

    def test_transparent(self):
        self.assertFalse(busy("DTSTART:20260302\nTRANSP:TRANSPARENT","DTSTART:20260303T090000Z"))

    def test_invalid(self):
        for value in ["DTSTART;TZID=Mars/Base:20260301T000000","DTSTART:20260301\nRRULE:FREQ=DAILY;INTERVAL=0","DTSTART:20260302\nDTEND:20260301"]:
            with self.assertRaises(ValueError):
                busy(value)

    def test_unsupported(self):
        for data in [calendar(), calendar("DTSTART:20260302\nEXRULE:FREQ=DAILY"),
                     calendar("DTSTART:20260302").replace("VEVENT","VFREEBUSY"),
                     calendar("DTSTART:20260302").split("END:VEVENT")[0]]:
            with self.assertRaises(ValueError):
                list(intervals(data,UTC,utc(1),utc(3)))

    def test_fall_back(self):
        text = calendar("DTSTART;TZID=America/New_York:20261101T013000\nDURATION:PT2H")
        a,b = list(intervals(text, UTC, utc(1), datetime(2026,12,1,tzinfo=UTC)))[0]
        self.assertEqual((a.hour,b.hour),(5,7))

    def test_custom_zone(self):
        block = """BEGIN:VTIMEZONE
TZID:Custom
BEGIN:STANDARD
DTSTART:19700101T000000
TZOFFSETFROM:+0200
TZOFFSETTO:+0200
END:STANDARD
END:VTIMEZONE
"""
        data = calendar("DTSTART;TZID=Custom:20260302T100000\nDURATION:PT1H").replace("BEGIN:VEVENT",block+"BEGIN:VEVENT")
        self.assertEqual(list(intervals(data,UTC,utc(1),utc(3))),[(utc(2,8),utc(2,9))])

    def test_merge_exact(self):
        blocks = [(utc(1,2),utc(1,4)),(utc(1,1),utc(1,3)),(utc(1,4),utc(1,5))]
        self.assertEqual(list(gaps(utc(1),utc(1,6),blocks,timedelta(hours=1))),
                         [(utc(1),utc(1,1)),(utc(1,5),utc(1,6))])

    def test_hours(self):
        blocks = closed("Asia/Tokyo=09:00-17:00",utc(1),utc(2))
        self.assertEqual(list(gaps(utc(1),utc(2),blocks,timedelta(minutes=1))),[(utc(1),utc(1,8))])


ARGS = ["meet.py","examples/tokyo.ics","examples/ny.ics","--zone","Asia/Tokyo",
        "--show","America/New_York","--start","2026-03-09","--end","2026-03-09",
        "--hours","Asia/Tokyo=21:00-23:30","--hours","America/New_York=09:00-17:00","--json"]


class CliTests(unittest.TestCase):
    def test_offline(self):
        with patch.object(sys,"argv",ARGS+["--minutes","45"]), patch("socket.socket",side_effect=AssertionError), patch("builtins.print") as output:
            main()
            result = output.call_args.args[0]
            self.assertNotIn("Example",result)
            self.assertEqual(json.loads(result)[0]["Asia/Tokyo"]["start"],"2026-03-09T22:45:00+09:00")

    def test_none(self):
        self.assertEqual(subprocess.check_output([sys.executable,"-B",*ARGS,"--minutes","46"]),b"[]\n")

    def test_bad_minutes(self):
        result = subprocess.run([sys.executable,"-B",*ARGS,"--minutes","0"],capture_output=True)
        self.assertEqual((result.returncode,result.stdout),(2,b""))


if __name__ == "__main__":
    unittest.main()
