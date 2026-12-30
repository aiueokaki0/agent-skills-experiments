import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import timedelta
from pathlib import Path
from threading import Barrier

from store import Conflict, Invalid, change, connect, initialize, now, owned, remaining, snapshot


class Reservations(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(dir=Path(__file__).parent)
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "test.sqlite3"
        self.db = connect(self.path)
        self.addCleanup(self.db.close)
        initialize(self.db)
        self.form = dict(room="a", day=str(now().date()+timedelta(days=1)),
                         start="10:00", end="11:00", name="テスト")

    def test_boundaries(self):
        change(self.db, "A", self.form)
        for start, end in [("09:45", "10:15"), ("10:15", "10:45"), ("09:00", "12:00"),
                           ("10:30", "11:15"), ("10:00", "11:00")]:
            with self.assertRaises(Conflict):
                change(self.db, "B", dict(self.form, start=start, end=end))
        change(self.db, "B", dict(self.form, room="b", name="別人"))
        change(self.db, "B", dict(self.form, start="11:00", end="12:00"))

    def test_validation(self):
        for bad in [dict(name=" "), dict(day="2000-01-01"), dict(start="10:01"),
                    dict(room="missing"), dict(end="10:00"), dict(end="09:30")]:
            with self.assertRaises(Invalid):
                change(self.db, "A", self.form | bad)

    def test_ownership_and_version(self):
        change(self.db, "A", self.form)
        edit = dict(self.form, id="1", revision="1", room="b")
        for cancel in [True, False]:
            with self.assertRaises(Conflict):
                change(self.db, "B", edit, cancel)
        change(self.db, "A", edit)
        with self.assertRaises(Conflict):
            change(self.db, "A", edit, True)
        change(self.db, "B", dict(self.form, name="別人"))
        with self.assertRaises(Conflict):
            change(self.db, "A", dict(edit, room="a", revision="2"))
        self.assertEqual(owned(self.db, "A", "1")["room"], "b")
        change(self.db, "A", dict(edit, revision="2"), True)
        change(self.db, "C", dict(self.form, room="b", name="第三者"))

    def test_person_across_rooms(self):
        change(self.db, "A", dict(self.form, name="試験　ＡＢ"))
        for owner, name in [("A", "別名"), ("B", "試験ab"), ("B", " 試 験 AB ")]:
            with self.subTest(owner=owner, name=name), self.assertRaises(Conflict):
                change(self.db, owner, dict(self.form, room="b", name=name, start="09:45", end="10:15"))
        change(self.db, "A", dict(self.form, room="b", start="11:00", end="12:00"))
        change(self.db, "A", dict(self.form, room="c", day=str(now().date()+timedelta(days=2))))
        with self.assertRaises(Conflict):
            change(self.db, "A", dict(self.form, room="c", id="2", revision="1"))
        self.assertEqual(owned(self.db, "A", "2")["start"], "11:00")
        change(self.db, "A", dict(id="1", revision="1"), cancel=True)
        change(self.db, "A", dict(self.form, room="c", id="2", revision="1"))

    def test_race(self):
        self.check_race([self.form, dict(self.form, name="別人")])

    def test_cross_room_race(self):
        self.check_race([self.form, dict(self.form, room="b")])

    def check_race(self, forms):
        gate = Barrier(2)

        def book(owner, form):
            with closing(connect(self.path)) as db:
                gate.wait()
                try:
                    change(db, owner, form)
                    return "saved"
                except Conflict:
                    return "conflict"

        with ThreadPoolExecutor(2) as pool:
            self.assertCountEqual(pool.map(book, ["A", "B"], forms), ["saved", "conflict"])

    def test_release_running_meeting(self):
        from unittest.mock import patch

        change(self.db, "A", self.form)
        edit = dict(self.form, id="1", revision="1", start="10:45")
        with patch("store.current_minute", return_value=(self.form["day"], "10:30")):
            with self.assertRaises(Invalid):
                change(self.db, "A", edit)
            change(self.db, "A", edit, True)
            change(self.db, "B", dict(self.form, start="10:45"))

    def test_weekly_dates_and_individual_edit(self):
        first = now().date().replace(month=12, day=28) + timedelta(days=365)
        change(self.db, "A", dict(self.form, day=str(first), weeks="4"))
        for i in range(4):
            row = owned(self.db, "A", str(i+1))
            self.assertEqual(row["day"], str(first + timedelta(days=7*i)))
            self.assertEqual(row["room"], "a")
        change(self.db, "A", dict(self.form, room="b", id="2", revision="1"))
        self.assertEqual(owned(self.db, "A", "2")["room"], "b")
        self.assertEqual(owned(self.db, "A", "3")["room"], "a")

    def test_weekly_all_or_nothing(self):
        later = str(now().date() + timedelta(days=15))
        change(self.db, "B", dict(self.form, day=later, name="別人"))
        with self.assertRaisesRegex(Conflict, later):
            change(self.db, "A", dict(self.form, weeks="3"))
        change(self.db, "A", self.form)
        with self.assertRaisesRegex(Conflict, later):
            change(self.db, "B", dict(self.form, room="b", weeks="4", name="別人"))
        change(self.db, "C", dict(self.form, room="b", name="第三者"))

    def test_invalid_week_count(self):
        for count in ["0", "-1", "53", "1.5", "", "2x", "9"*5000]:
            with self.subTest(count=count[:4]), self.assertRaises(Invalid):
                change(self.db, "A", dict(self.form, weeks=count))
        with self.assertRaises(Invalid):
            change(self.db, "A", dict(self.form, day="9999-12-29", weeks="2"))

    def test_weekly_race(self):
        later = str(now().date() + timedelta(days=8))
        self.check_race([dict(self.form, weeks="3"), dict(self.form, day=later, name="別人")])
        days = [row["day"] for row in self.db.execute("SELECT day FROM bookings ORDER BY day")]
        self.assertIn(days, [[later], [self.form["day"], later, str(now().date()+timedelta(days=15))]])

    def test_cancel_remaining(self):
        change(self.db, "A", dict(self.form, weeks="4"))
        change(self.db, "A", dict(self.form, start="12:00", end="13:00", weeks="4"))
        second = owned(self.db, "A", "2")
        cancel = dict(id="2", revision="1", snapshot=snapshot(remaining(self.db, "A", second)))
        with self.assertRaises(Conflict):
            change(self.db, "B", cancel, True)
        change(self.db, "A", dict(owned(self.db, "A", "3"), id="3", revision="1", title="変更"))
        with self.assertRaises(Conflict):
            change(self.db, "A", cancel, True)
        self.assertEqual(owned(self.db, "A", "3")["title"], "変更")
        cancel["snapshot"] = snapshot(remaining(self.db, "A", second))
        change(self.db, "A", cancel, True)
        for key in ("2", "3", "4"):
            with self.assertRaises(Conflict):
                owned(self.db, "A", key)
        for key in ("1", "5", "6", "7", "8"):
            self.assertEqual(owned(self.db, "A", key)["room"], "a")
