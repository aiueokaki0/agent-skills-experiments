import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest


START = "2028-02-29 23:30"
END = "2028-03-01 00:30"


class RoomsTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(dir=".")
        self.addCleanup(directory.cleanup)
        self.db = Path(directory.name) / "予約 表.db"

    def command(self, *args):
        return [sys.executable, Path(__file__).with_name("rooms.py"), "--db", self.db, *args]

    def cli(self, *args, error=0):
        result = subprocess.run(self.command(*args), capture_output=True, text=True)
        self.assertEqual(result.returncode, error, result.stderr)
        if error:
            self.assertFalse(result.stdout)
            self.assertTrue(result.stderr)
            self.assertNotIn("Traceback", result.stderr)
            return result.stderr
        return json.loads(result.stdout)

    def book(self, start=START, end=END, room="東", user="試A", error=0):
        return self.cli("book", "--user", user, "--room", room,
                        "--start", start, "--end", end, error=error)

    def test_persistence_and_order(self):
        self.assertEqual(self.cli("list"), [])
        first = self.book(user=" O'Neil ")
        other = self.book(room="西")
        earlier = self.book("2028-02-29 23:29", START)
        later = self.book(END, "2028-03-01 00:31")
        rows = self.cli("list")
        self.assertEqual([r["id"] for r in rows],
                         [x["id"] for x in (earlier, first, other, later)])
        self.assertEqual(rows[1], dict(first, user="O'Neil", room="東", start=START, end=END))
        self.db = self.db.with_name("other.db")
        self.assertEqual(self.cli("list"), [])

    def test_overlap(self):
        self.book()
        before, inside, after = "2028-02-29 22:00", "2028-03-01T00:00", "2028-03-01 01:00"
        for start, end in [(START, END), (before, after), (before, inside),
                           (inside, after), (inside, "2028-03-01 00:01")]:
            with self.subTest(start=start, end=end):
                self.assertIn("重複", self.book(start, end, " 東 ", "試D", error=1))
        self.assertEqual(len(self.cli("list")), 1)

    def test_user_overlap(self):
        self.book()
        self.assertEqual(self.book(room="西", user=" 試A "), {
            "id": 2, "warnings": [{"id": 2, "overlapping_ids": [1]}],
        })
        self.assertEqual(self.book(room="南")["warnings"], [{"id": 3, "overlapping_ids": [1, 2]}])
        self.assertEqual(self.cli("conflicts"), [[1, 2], [1, 3], [2, 3]])
        self.cli("cancel", "2")
        self.cli("cancel", "3")
        self.book("2028-02-29 22:00", START, room="西")
        self.book(END, "2028-03-01 01:00", room="西")
        self.assertEqual(self.cli("conflicts"), [])

    def seed_legacy(self):
        self.book()
        with sqlite3.connect(self.db) as db:
            db.executemany(
                "INSERT INTO bookings VALUES (?, ?, ?, ?, ?)",
                [(3, "試A", "西", START, END),
                 (5, "試A", "北", "2028-03-01 00:10", END),
                 (7, "試A", "南", END, "2028-03-01 01:00")],
            )
        db.close()

    def test_all_pairs(self):
        self.seed_legacy()
        before = self.cli("list")
        self.assertEqual(self.cli("conflicts"), [[1, 3], [1, 5], [3, 5]])
        self.assertEqual(self.cli("list"), before)
        self.assertEqual(self.book(room="南", user="試D"), {"id": 8})
        self.cli("cancel", "3")
        self.assertEqual(self.cli("conflicts"), [[1, 5]])

    def update(self, target, room, start, end, error=0):
        return self.cli("update", str(target), "--room", room, "--start", start,
                        "--end", end, error=error)

    def test_update(self):
        original = self.book()
        start = "2028-02-29 23:45"
        self.assertEqual(self.update(original["id"], "西", start, END), original)
        self.assertEqual(self.cli("list"), [
            dict(original, user="試A", room="西", start=start, end=END)
        ])
        self.book(room="東", user="試D")
        self.cli("cancel", str(original["id"]))
        self.assertEqual(len(self.cli("list")), 1)

    def test_update_failure(self):
        self.book()
        later = "2028-03-01 01:00"
        self.book(END, later, "南")
        self.book(room="西", user="試D")
        before = self.cli("list")
        self.update(1, "西", START, END, error=1)
        self.update(1, "南", END, later, error=1)
        self.update(1, "北", END, START, error=2)
        self.update(99, "北", START, END, error=1)
        self.assertEqual(self.cli("list"), before)

    def test_resolve_legacy(self):
        self.seed_legacy()
        self.assertEqual(self.update(3, "南", START, END)["warnings"],
                         [{"id": 3, "overlapping_ids": [1, 5]}])
        self.update(3, "南", "2028-02-29 23:00", START)
        self.assertEqual(self.cli("conflicts"), [[1, 5]])
        self.assertEqual(len(self.cli("list")), 4)

    def test_cancel(self):
        keep = self.book(room="西", user="試D")
        target = self.book()["id"]
        self.assertEqual(self.cli("cancel", str(target)), {"cancelled": target})
        self.cli("cancel", str(target), error=1)
        self.assertEqual([r["id"] for r in self.cli("list")], [keep["id"]])
        self.assertGreater(self.book()["id"], target)

    def test_invalid_input(self):
        for start in (END, "2028-03-01 00:31", "2027-02-29 12:00", START + ":01",
                      START + "+09:00", "2028-02-29 24:00", "2028-02-29 9:5"):
            self.book(start, error=2)
        self.book(user=" ", error=2)
        self.book(room="", error=2)
        for value in ("0", "-1", "abc", str(2**63)):
            self.cli("cancel", value, error=2)
        self.assertEqual(self.cli("list"), [])

    def weekly(self, count, start=START, end=END, room="東", user="試A", error=0):
        return self.cli("book", "--user", user, "--room", room, "--start", start,
                        "--end", end, "--weekly", str(count), error=error)

    def test_weekly_limits(self):
        for count in (0, 1, 53, "2.5"):
            self.weekly(count, error=2)
        self.weekly(2, "9999-12-23 23:30", "9999-12-25 00:30", error=1)
        self.assertEqual(self.cli("list"), [])
        result = self.weekly(52)
        self.assertEqual(result, {"series_id": 1, "ids": list(range(1, 53))})
        rows = self.cli("list")
        self.assertEqual(len(rows), 52)
        self.assertEqual(rows[1], dict(id=2, user="試A", room="東", series_id=1,
                                       occurrence=2, start="2028-03-07 23:30",
                                       end="2028-03-08 00:30"))
        self.assertEqual(rows[-1]["start"], "2029-02-20 23:30")
        self.assertEqual(rows[-1]["occurrence"], 52)
        self.assertEqual(self.cli("cancel", "1", "--following")["cancelled"], result["ids"])
        self.assertEqual(self.cli("list"), [])

    def test_weekly_atomicity(self):
        self.book("2028-03-14 23:55", "2028-03-15 00:10")
        before = self.cli("list")
        for room, user in [("東", "試A"), ("東", "試D")]:
            self.assertIn("重複", self.weekly(3, room=room, user=user, error=1))
            self.assertEqual(self.cli("list"), before)
        self.assertEqual(self.weekly(2)["ids"], [2, 3])
        self.assertEqual(self.cli("conflicts"), [])

    def test_weekly_warnings(self):
        self.weekly(2)
        self.assertEqual(self.weekly(3, room="西")["warnings"], [
            {"id": 3, "overlapping_ids": [1]}, {"id": 4, "overlapping_ids": [2]},
        ])
        self.assertEqual(self.cli("conflicts"), [[1, 3], [2, 4]])
        self.assertEqual(self.update(3, "北", END, "2028-03-01 01:00"), {"id": 3})
        self.assertEqual(self.cli("conflicts"), [[2, 4]])

    def test_weekly_self_overlap(self):
        self.weekly(2, end="2028-03-07 23:31", error=1)
        self.assertEqual(self.cli("list"), [])
        self.assertEqual(self.weekly(2, end="2028-03-07 23:30")["ids"], [1, 2])

    def test_following_uses_original_order(self):
        self.weekly(5)
        self.weekly(2, room="西", user="試D")
        self.cli("cancel", "1")
        self.cli("cancel", "4")
        self.update(2, "南", "2028-05-01 09:00", "2028-05-01 10:00")
        self.update(3, "北", "2028-04-01 09:00", "2028-04-01 10:00")
        before = self.cli("list")
        self.assertEqual([r["id"] for r in before], [6, 7, 5, 3, 2])
        self.update(3, "西", START, END, error=1)
        self.cli("cancel", "4", "--following", error=1)
        self.assertEqual(self.cli("list"), before)
        self.assertEqual(self.cli("cancel", "3", "--following"), {"cancelled": [3, 5]})
        after = self.cli("list")
        self.assertEqual([r["id"] for r in after], [6, 7, 2])
        self.assertEqual((after[-1]["series_id"], after[-1]["occurrence"]), (1, 2))

    def test_old_database(self):
        with sqlite3.connect(self.db) as db:
            db.execute("""CREATE TABLE bookings (
                id INTEGER PRIMARY KEY AUTOINCREMENT, user TEXT NOT NULL, room TEXT NOT NULL,
                start TEXT NOT NULL, end TEXT NOT NULL, CHECK (start < end))""")
            db.execute("INSERT INTO bookings VALUES (12, '試A', '東', ?, ?)", (START, END))
        db.close()
        self.assertEqual(self.weekly(2, room="西", user="試D")["ids"], [13, 14])
        self.cli("cancel", "12", "--following", error=1)
        self.assertEqual(self.cli("list")[0], dict(id=12, user="試A", room="東",
                                                  start=START, end=END))
        self.cli("cancel", "12")
        self.assertEqual(self.cli("cancel", "14", "--following"), {"cancelled": [14]})
        self.assertEqual([row["id"] for row in self.cli("list")], [13])

    def move(self, target, room, minutes, error=0):
        return self.cli("move", str(target), "--room", room, "--minutes", str(minutes),
                        error=error)

    def test_move_current_times_in_original_order(self):
        self.weekly(5)
        self.weekly(2, room="南", user="試D")
        self.cli("cancel", "3")
        self.update(1, "東", "2028-05-01 10:00", "2028-05-01 11:00")
        self.update(4, "北", "2028-01-01 00:10", "2028-01-01 00:30")
        before = {r["id"]: r for r in self.cli("list")}
        self.assertEqual(self.move(2, "西", -20), {"moved": [2, 4, 5]})
        after = {r["id"]: r for r in self.cli("list")}
        self.assertEqual(after[4], dict(before[4], room="西", start="2027-12-31 23:50",
                                        end="2028-01-01 00:10"))
        self.assertEqual(after[2]["start"], "2028-03-07 23:10")
        self.assertEqual(after[5]["end"], "2028-03-29 00:10")
        for i in (1, 6, 7):
            self.assertEqual(after[i], before[i])
        self.assertEqual(self.cli("cancel", "4", "--following"), {"cancelled": [4, 5]})

    def test_move_final_state(self):
        self.weekly(3)
        self.update(2, "西", "2028-03-07 23:30", "2028-03-08 00:30")
        self.book("2028-03-21 23:30", "2028-03-22 00:30", room="南")
        self.assertEqual(self.move(1, "西", "+10080"), {
            "moved": [1, 2, 3], "warnings": [{"id": 3, "overlapping_ids": [4]}],
        })
        self.assertEqual(self.cli("conflicts"), [[3, 4]])
        self.assertEqual(self.move(3, "北", 60), {"moved": [3]})
        self.assertEqual(self.cli("conflicts"), [])

    def test_move_atomicity(self):
        self.weekly(3)
        self.book("2028-03-15 00:00", "2028-03-15 01:00", room="西", user="試D")
        before = self.cli("list")
        self.move(1, "西", 30, error=1)
        self.move(1, "西", 10**30, error=1)
        self.move(1, "西", "1.5", error=2)
        self.move(4, "西", 0, error=1)
        self.assertEqual(self.cli("list"), before)
        self.update(2, "北", START, END)
        before = self.cli("list")
        self.move(1, "南", 0, error=1)
        self.assertEqual(self.cli("list"), before)
        self.cli("cancel", "2")
        self.move(2, "南", 0, error=1)
        self.assertEqual(self.move(1, "南", 0), {"moved": [1, 3]})

    def test_concurrent_bookings(self):
        args = self.command("book", "--user", "試A", "--room", "東",
                            "--start", START, "--end", END)
        processes = [subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                      text=True) for _ in range(5)]
        errors = [p.communicate(timeout=15)[1] for p in processes]
        self.assertEqual(sorted(p.returncode for p in processes), [0, 1, 1, 1, 1])
        self.assertEqual(sum("重複" in msg for msg in errors), 4)
        self.assertEqual(len(self.cli("list")), 1)


if __name__ == "__main__":
    unittest.main()
