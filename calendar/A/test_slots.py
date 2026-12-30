"""合成したファイルを実際のCLIに渡し、出力と終了コードを確認する。"""
from pathlib import Path
import random
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

ROOT = Path(__file__).resolve().parent
CLI = [sys.executable, "-B", str(ROOT / "slots.py")]
EXAMPLE = """--start 2026-03-09T21:00+09:00 --end 2026-03-10T00:00+09:00
--minutes 30 --display Asia/Tokyo --calendar A Asia/Tokyo examples/work.ics
--calendar A Asia/Tokyo examples/private.ics --calendar B America/New_York examples/overseas.ics""".split()


def event(body, uid="id"):
    return f"BEGIN:VEVENT\nUID:{uid}\n{body}\nEND:VEVENT\n"


def document(body):
    return f"BEGIN:VCALENDAR\nVERSION:2.0\n{body}END:VCALENDAR\n".encode()


def run(args):
    return subprocess.run(args, cwd=ROOT, capture_output=True, text=True, timeout=10)


class Slots(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(dir=ROOT)
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "data.ics"

    def search(self, data, start="2026-03-09T12:00Z", end="2026-03-09T16:00Z",
               minutes=30, zone="UTC", display="UTC", error=False):
        self.path.write_bytes(data if isinstance(data, bytes) else document(data))
        result = run(CLI + ["--start", start, "--end", end, "--minutes", str(minutes),
                            "--calendar", "A", zone, str(self.path), "--display", display])
        if error:
            self.assertEqual(result.returncode, 2, result)
            self.assertEqual(result.stdout, "")
            self.assertNotIn("Traceback", result.stderr)
            self.assertNotIn("SECRET", result.stderr)
            return
        self.assertEqual(result.returncode, 0, result.stderr)
        lines = result.stdout.splitlines()
        self.assertEqual(lines[0], f"1人 / 1件のカレンダー / {display}")
        if len(lines) == 2:
            self.assertEqual(lines[1], "該当なし")
        return lines[2:]

    def test_example(self):
        result = run(CLI + EXAMPLE)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(), [
            "2人 / 3件のカレンダー / Asia/Tokyo",
            "開始（含む）  終了（含まない）  空き時間",
            "2026-03-09T21:00:00+09:00  2026-03-09T22:00:00+09:00  3600秒",
            "2026-03-09T22:30:00+09:00  2026-03-09T23:00:00+09:00  1800秒"])

    def test_empty_and_exact_fit(self):
        self.assertEqual(self.search("", minutes=240), [
            "2026-03-09T12:00:00+00:00  2026-03-09T16:00:00+00:00  14400秒"])
        self.assertEqual(self.search("", minutes=241), [])

    def test_overlap_adjacent_clip_seconds(self):
        blocks = [("110000", "121500"), ("121500", "130000"), ("125000", "140001"),
                  ("130000", "133000"), ("130000", "133000"), ("143000", "170000")]
        data = "".join(event(f"DTSTART:20260309T{a}Z\nDTEND:20260309T{b}Z", i)
                       for i, (a, b) in enumerate(blocks))
        self.assertEqual(self.search(data), [])
        self.assertEqual(self.search(data, minutes=29), [
            "2026-03-09T14:00:01+00:00  2026-03-09T14:30:00+00:00  1799秒"])

    def test_random_minute_grid(self):
        rng = random.Random(153)
        base = datetime(2026, 3, 9, 12, tzinfo=timezone.utc)
        for _ in range(6):
            data = ""
            grid = [True] * 240
            for uid in range(14):
                left = rng.randrange(-20, 260)
                right = left + rng.randrange(1, 35)
                a, b = (base + timedelta(minutes=i) for i in (left, right))
                data += event(f"DTSTART:{a:%Y%m%dT%H%M%SZ}\nDTEND:{b:%Y%m%dT%H%M%SZ}", uid)
                for i in range(max(left, 0), min(right, 240)):
                    grid[i] = False
            expected = []
            begin = 0
            for i, free in enumerate(grid + [False]):
                if not free:
                    if i - begin >= 10:
                        a = base + timedelta(minutes=begin)
                        b = base + timedelta(minutes=i)
                        expected.append(f"{a.isoformat()}  {b.isoformat()}  {(i-begin)*60}秒")
                    begin = i + 1
            self.assertEqual(self.search(data, minutes=10), expected)

    def test_floating_fold_and_alarm(self):
        data = document(event('DTSTART:20260309T174500\nDURATION:PT1H\nSUMMARY:SECRET\n'
                              'ATTENDEE;CN="a:b;c":urn:example:participant\n'
                              'BEGIN:VALARM\nDURATION:PT5M\nEND:VALARM'))
        data = data.replace(b"DTSTART", b"DTS\n TART").replace(b"\n", b"\r\n")
        self.assertEqual(self.search(b"\xef\xbb\xbf" + data, zone="Asia/Kathmandu"), [
            "2026-03-09T13:00:00+00:00  2026-03-09T16:00:00+00:00  10800秒"])

    def test_free_status_and_instant(self):
        data = "".join(event("DTSTART:20260309T120000Z\nDURATION:PT4H\n" + prop, i)
                       for i, prop in enumerate(["STATUS:CANCELLED", "TRANSP:TRANSPARENT"]))
        data += event("DTSTART:20260309T130000Z")
        data += event("DTSTART:20260309T150000Z\nDURATION:PT1H\nSTATUS:TENTATIVE", "maybe")
        self.assertEqual(self.search(data), [
            "2026-03-09T12:00:00+00:00  2026-03-09T15:00:00+00:00  10800秒"])

    def test_spring_all_day_and_exclusive_end(self):
        for suffix in ("", "\nDTEND;VALUE=DATE:20260309"):
            result = self.search(event("DTSTART;VALUE=DATE:20260308" + suffix),
                                 "2026-03-08T04:00Z", "2026-03-09T05:00Z", zone="America/New_York")
            self.assertEqual(result, [
                "2026-03-08T04:00:00+00:00  2026-03-08T05:00:00+00:00  3600秒",
                "2026-03-09T04:00:00+00:00  2026-03-09T05:00:00+00:00  3600秒"])

    def test_fall_fold_real_elapsed(self):
        data = event('DTSTART;TZID="America/New_York":20261101T013000\nDURATION:PT1H')
        self.assertEqual(self.search(data, "2026-11-01T05:00Z", "2026-11-01T07:00Z",
                                     display="America/New_York"), [
            "2026-11-01T01:00:00-04:00  2026-11-01T01:30:00-04:00  1800秒",
            "2026-11-01T01:30:00-05:00  2026-11-01T02:00:00-05:00  1800秒"])

    def test_daily_gap_skips_without_count(self):
        data = event("DTSTART;TZID=America/New_York:20260307T023000\nDURATION:PT1H\nRRULE:FREQ=DAILY;COUNT=2")
        self.assertEqual(self.search(data, "2026-03-08T00:00Z", "2026-03-09T08:00Z"), [
            "2026-03-08T00:00:00+00:00  2026-03-09T06:30:00+00:00  109800秒",
            "2026-03-09T07:30:00+00:00  2026-03-09T08:00:00+00:00  1800秒"])

    def test_until_inclusive_across_dst(self):
        data = event("DTSTART;TZID=America/New_York:20260302T090000\nDURATION:PT1H\n"
                     "RRULE:FREQ=WEEKLY;UNTIL=20260309T130000Z")
        self.assertEqual(self.search(data), [
            "2026-03-09T12:00:00+00:00  2026-03-09T13:00:00+00:00  3600秒",
            "2026-03-09T14:00:00+00:00  2026-03-09T16:00:00+00:00  7200秒"])

    def test_exdate_rdate_cancel_and_move_in(self):
        data = event("DTSTART:20260308T120000Z\nDURATION:PT1H\nRRULE:FREQ=DAILY\n"
                     "RDATE:20260309T130000Z,20260309T140000Z\nEXDATE:20260309T120000Z")
        data += event("RECURRENCE-ID:20260309T130000Z\nSTATUS:CANCELLED")
        data += event("RECURRENCE-ID:20260310T120000Z\nDTSTART:20260309T150000Z")
        self.assertEqual(self.search(data), [
            "2026-03-09T12:00:00+00:00  2026-03-09T14:00:00+00:00  7200秒"])

    def test_monthly_weekday(self):
        data = event("DTSTART:20260112T120000Z\nDURATION:PT4H\nRRULE:FREQ=MONTHLY;BYDAY=2MO")
        self.assertEqual(self.search(data), [])

    def test_recurring_dates_exclusion_and_addition(self):
        data = event("DTSTART;VALUE=DATE:20260301\nDTEND;VALUE=DATE:20260303\n"
                     "RRULE:FREQ=WEEKLY;UNTIL=20260308\nEXDATE;VALUE=DATE:20260308\n"
                     "RDATE;VALUE=DATE:20260310")
        self.assertEqual(self.search(data, "2026-03-08T00:00Z", "2026-03-12T00:00Z", zone="Asia/Tokyo"), [
            "2026-03-08T00:00:00+00:00  2026-03-09T15:00:00+00:00  140400秒",
            "2026-03-11T15:00:00+00:00  2026-03-12T00:00:00+00:00  32400秒"])

    def test_nominal_and_exact_days(self):
        for duration, expected in [("P1D", "7200秒"), ("PT24H", "3600秒")]:
            data = event("DTSTART;TZID=America/New_York:20260307T120000\nDURATION:" + duration)
            result = self.search(data, "2026-03-08T15:00Z", "2026-03-08T18:00Z")
            self.assertEqual(len(result), 1)
            self.assertEqual(result[0].split()[-1], expected)

    def test_same_uid_in_different_calendars(self):
        self.path.write_bytes(document(event("DTSTART:20260309T120000Z\nDURATION:PT1H", "work-1")))
        result = run(CLI + EXAMPLE + ["--calendar", "B", "UTC", str(self.path)])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines()[2:], [
            "2026-03-09T22:30:00+09:00  2026-03-09T23:00:00+09:00  1800秒"])

    def test_moved_out_and_timezone_component(self):
        data = ("BEGIN:VTIMEZONE\nTZID:America/New_York\nEND:VTIMEZONE\n"
                + event("DTSTART;TZID=America/New_York:20260302T090000\nRRULE:FREQ=WEEKLY\nDURATION:PT1H")
                + event("RECURRENCE-ID:20260309T130000Z\nDTSTART:20260310T100000Z"))
        self.assertEqual(self.search(data), self.search(""))

    def test_rejected_series(self):
        master = event("DTSTART:20260309T120000Z\nDURATION:PT1H\nRRULE:FREQ=DAILY")
        for data in (master + master,
                     master + event("RECURRENCE-ID;RANGE=THISANDFUTURE:20260309T120000Z\nSTATUS:CANCELLED"),
                     master.replace("DAILY", "DAILY;BYMONTH=2;BYMONTHDAY=30"),
                     master.replace("DAILY", "DAILY;UNTIL=20260401T120000"),
                     master.replace("DAILY", "DAILY;COUNT=3;UNTIL=20260401T120000Z"),
                     master.replace("DAILY", "DAILY;BYHOUR=13"),
                     master.replace("DAILY", "DAILY\nRDATE;VALUE=PERIOD:20260309T130000Z/PT1H")):
            self.search(data, error=True)

    def test_errors(self):
        for data in (b"", b"\xff", b"BEGIN:VCALENDAR", document("BEGIN:VEVENT\n"),
                     document("BEGIN:VFREEBUSY\nEND:VFREEBUSY\n"), event("STATUS:CONFIRMED"),
                     event("DTSTART:20260229T000000Z"), event("DTSTART;TZID=SECRET:20260309T090000"),
                     event("DTSTART;TZID=America/New_York:20260308T023000"),
                     event("DTSTART:20260309T120000Z\nDTEND:20260309T120000Z"),
                     event("DTSTART;VALUE=DATE:20260309\nDTEND:20260310T120000Z"),
                     event("DTSTART:20260309T120000Z\nDURATION:-PT1H"),
                     event("DTSTART:20260309T120000Z\nRRULE:FREQ=WEEKLY;INTERVAL=0"),
                     event("DTSTART:20260309T120000Z\nRRULE:FREQ=DAILY;BYDAY=XX"),
                     event("DTSTART:20260309T120000Z\nRRULE:FREQ=SECONDLY"),
                     event("RECURRENCE-ID:20260309T120000Z\nSTATUS:CANCELLED")):
            with self.subTest(data=data):
                self.search(data, error=True)
        for opts in (dict(minutes=0), dict(minutes=-1), dict(zone="SECRET"), dict(display="SECRET"),
                     dict(start="2026-03-09T12:00"), dict(end="2026-03-09T12:00Z"),
                     dict(end="2028-03-09T12:00Z"), dict(start="2026-03-09T12:00+01:70")):
            with self.subTest(opts=opts):
                self.search("", error=True, **opts)

    def test_bad_last_file_no_partial_output(self):
        result = run(CLI + EXAMPLE + ["--calendar", "C", "UTC", "missing.ics"])
        self.assertEqual((result.returncode, result.stdout), (2, ""))

    @unittest.skipUnless(shutil.which("strace"), "通信検査にはstraceが必要です")
    def test_network(self):
        self.path.write_bytes(document(event("DTSTART:20260309T120000Z\nURL:https://example.invalid/\n"
                                            "ATTACH:https://example.invalid/file")))
        log = self.path.with_suffix(".log")
        result = run(["strace", "-f", "-qq", "-e", "trace=network", "-o", str(log)] +
                     CLI + EXAMPLE + ["--calendar", "C", "UTC", str(self.path)])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("3人 / 4件", result.stdout)
        self.assertEqual(log.read_text(), "")
