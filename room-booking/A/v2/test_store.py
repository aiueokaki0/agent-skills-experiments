import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import timedelta
from pathlib import Path
from threading import Barrier

from store import Conflict, Invalid, change, connect, initialize, now, owned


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
