from contextlib import closing
from datetime import datetime, timedelta
import json
import sqlite3
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


APP = Path(__file__).with_name("rooms.py").absolute()
START = "2028-02-29 23:30"
END = "2028-03-01 00:30"


def book(start=START, end=END, room="東", user="試A 試C"):
    return ["book", "--room", room, "--user", user, "--start", start, "--end", end]


def change(number, room, start=START, end=END):
    return ["change", str(number), "--room", room, "--start", start, "--end", end]


def move(number, room, minutes):
    return ["move", str(number), "--room", room, "--minutes", str(minutes)]


class Reservations(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(dir=APP.parent)
        self.addCleanup(folder.cleanup)
        self.directory = Path(folder.name)
        self.cmd = [sys.executable, str(APP), "--db", "予約.db"]

    def cli(self, *args, status=0, warnings=()):
        result = subprocess.run(self.cmd + list(args), cwd=self.directory,
                                capture_output=True, text=True, timeout=15,
                                stdin=subprocess.DEVNULL)
        self.assertEqual(result.returncode, status, result.stderr)
        if status:
            self.assertEqual(result.stdout, "")
            self.assertTrue(result.stderr)
            self.assertNotIn("Traceback", result.stderr)
            self.assertNotIn("警告", result.stderr)
            return result.stderr
        self.assertEqual(result.stderr.splitlines(), [
            f"警告: 予約 ID {target} は同じ利用者の別室予約 ID {other} と重複しています"
            for target, other in warnings
        ])
        return json.loads(result.stdout)

    def test_persistence_and_cancellation(self):
        self.assertEqual(self.cli("list"), [])
        first = self.cli(*book())
        self.assertEqual(self.cli("list"), [
            dict(first, user="試A 試C", room="東", start=START, end=END)
        ])
        self.assertEqual(self.cli("cancel", str(first["id"])), first)
        self.assertEqual(self.cli("list"), [])
        second = self.cli(*book())
        self.assertNotEqual(first, second)
        self.cli("cancel", str(first["id"]), status=1)
        self.assertEqual(self.cli("list")[0]["id"], second["id"])

    def test_overlap(self):
        self.cli(*book())
        before, middle, after = "2028-02-29 23:29", "2028-03-01 00:00", "2028-03-01 00:31"
        for start, end in [(START, END), (before, after), (before, middle),
                           (middle, after), (middle, "2028-03-01 00:01"),
                           (START, middle), (middle, END)]:
            with self.subTest(start=start, end=end):
                error = self.cli(*book(start, end, room=" 東 ", user="試E"), status=1)
                self.assertIn("重複", error)
        self.assertEqual(len(self.cli("list")), 1)

    def test_adjacent_and_different_rooms(self):
        self.cli(*book())
        self.cli(*book(END.replace(" ", "T"), "2028-03-01 00:31"))
        self.cli(*book("2028-02-29 23:29", START))
        self.cli(*book(room="西'会議室", user="試E"))
        rows = self.cli("list")
        self.assertEqual([(r["start"], r["room"]) for r in rows], [
            ("2028-02-29 23:29", "東"), (START, "東"), (START, "西'会議室"), (END, "東")
        ])

    def test_user_overlap(self):
        self.cli(*book())
        self.cli(*book("2028-03-01 00:29", "2028-03-01 01:00",
                       room="南", user=" 試A 試C "), warnings=[(2, 1)])
        self.cli(*book(room="西"), warnings=[(3, 1), (3, 2)])
        self.assertEqual(self.cli("conflicts"), [[1, 2], [1, 3], [2, 3]])
        self.cli("cancel", "2")
        self.cli(*change(3, "南"), warnings=[(3, 1)])
        self.cli(*change(3, "南", END, "2028-03-01 01:00"))
        self.assertEqual(self.cli("conflicts"), [])

    def test_legacy_pairs(self):
        self.cli(*book())
        # 旧版で可能だった同じ利用者の別室予約を作る。
        with closing(sqlite3.connect(self.directory / self.cmd[-1])) as db, db:
            db.executemany("""
                INSERT INTO bookings (user, room, start, end) VALUES ('試A 試C', ?, ?, ?)
            """, [("北", START, "2028-03-01 00:00"),
                  ("西", "2028-02-29 23:59", END),
                  ("南", "2028-03-01 00:00", END)])
        before = self.cli("list")
        self.assertEqual(self.cli("conflicts"), [[1, 2], [1, 3], [1, 4], [2, 3], [3, 4]])
        self.cli(*change(1, "新室"), warnings=[(1, 2), (1, 3), (1, 4)])
        before[0]["room"] = "新室"
        self.assertEqual(before, self.cli("list"))
        self.cli(*change(1, "新室", END, "2028-03-01 01:00"))
        self.assertEqual(self.cli("conflicts"), [[2, 3], [3, 4]])
        self.cli("cancel", "3")
        self.assertEqual(self.cli("conflicts"), [])

    def test_change_preserves_identity(self):
        first = self.cli(*book())
        start, end = "2028-02-29 23:31", "2028-03-01 00:31"
        self.assertEqual(self.cli(*change(first["id"], "北", start, end)), first)
        self.assertEqual(self.cli("list"), [
            dict(first, user="試A 試C", room="北", start=start, end=end)
        ])
        self.assertEqual(self.cli(*book(user="試E")), {"id": 2})

    def test_failed_change(self):
        self.cli(*book())
        self.cli(*book(room="西", user="試E"))
        self.cli(*book(END, "2028-03-01 01:00", room="北"))
        before = self.cli("list")
        for args, status in [(change(1, "西"), 1), (change(1, "北", START, "2028-03-01 00:31"), 1),
                             (change(1, "南", END, START), 2), (change(99, "南"), 1),
                             (change(1, "南")[:-2], 2), (change(1, "南") + ["--user", "別人"], 2)]:
            with self.subTest(args=args):
                self.cli(*args, status=status)
                self.assertEqual(self.cli("list"), before)
        with closing(sqlite3.connect(self.directory / self.cmd[-1])) as db, db:
            db.execute("""
                CREATE TRIGGER fail AFTER UPDATE ON bookings
                BEGIN SELECT RAISE(FAIL, 'write failed'); END
            """)
        self.assertIn("write failed", self.cli(*change(1, "南"), status=1))
        self.assertEqual(self.cli("list"), before)

    def test_weekly_limits(self):
        for count in ["0", "1", "53", "-2", "2.5", "x"]:
            self.cli(*book(), "--weekly", count, status=2)
        self.assertEqual(self.cli("list"), [])
        ids = self.cli(*book(), "--weekly", "52")["ids"]
        rows = self.cli("list", "--series")
        self.assertEqual(len(set(ids)), 52)
        self.assertEqual(len(rows), 52)
        for index, row in enumerate(rows):
            offset = timedelta(days=7 * index)
            self.assertEqual(row["id"], ids[index])
            self.assertEqual((row["series_id"], row["position"]), (ids[0], index + 1))
            for key, value in [("start", START), ("end", END)]:
                self.assertEqual(datetime.fromisoformat(row[key]), datetime.fromisoformat(value) + offset)
        self.assertEqual(self.cli("cancel", str(ids[0]), "--from-here"), {"ids": ids})
        self.assertEqual(self.cli("list"), [])

    def test_weekly_rollback(self):
        self.cli(*book("2028-03-14 23:30", "2028-03-15 00:30", user="試E"))
        self.cli(*book("2028-03-07 23:30", "2028-03-08 00:30", room="北"))
        before = self.cli("list")
        for args, position in [(book(user="別人"), 3), (book(room="北"), 2)]:
            message = self.cli(*args, "--weekly", "3", status=1)
            self.assertIn(f"第{position}回", message)
            self.assertEqual(self.cli("list"), before)
        self.assertEqual(self.cli(*book()), {"id": 3})

    def test_weekly_self_overlap_and_range(self):
        self.cli(*book(START, "2028-03-07 23:31"), "--weekly", "2", status=1)
        self.cli(*book("9999-12-24 23:30", "9999-12-25 00:30"), "--weekly", "2", status=1)
        self.assertEqual(self.cli("list"), [])
        self.assertEqual(self.cli(*book(START, "2028-03-07 23:30"), "--weekly", "2"),
                         {"ids": [1, 2]})
        self.assertEqual(self.cli("conflicts"), [])

    def test_original_order_after_changes(self):
        self.cli(*book(), "--weekly", "5")
        self.cli(*book(room="北", user="試E"), "--weekly", "2")
        self.cli(*book(room="南", user="別人"))
        self.cli(*change(2, "西", "2028-05-01 10:00", "2028-05-01 11:00"))
        self.cli(*change(3, "北", "2028-01-01 10:00", "2028-01-01 11:00"))
        self.cli("cancel", "1")
        self.cli("cancel", "4")
        before = self.cli("list", "--series")
        self.assertEqual([(r["id"], r["series_id"], r["position"]) for r in before],
                         [(3, 1, 3), (6, 6, 1), (8, None, None), (7, 6, 2), (5, 1, 5), (2, 1, 2)])
        for number in ("1", "8", "99"):
            self.cli("cancel", number, "--from-here", status=1)
        self.cli(*change(3, "西", "2028-05-01 10:30", "2028-05-01 11:30"), status=1)
        self.assertEqual(self.cli("list", "--series"), before)
        self.assertEqual(self.cli("cancel", "3", "--from-here"), {"ids": [3, 5]})
        self.assertEqual(self.cli("list", "--series"), [r for r in before if r["id"] not in (3, 5)])
        self.assertEqual(self.cli("cancel", "7", "--from-here"), {"ids": [7]})

    def test_series_write_failures(self):
        self.cli(*book(), "--weekly", "3")
        before = self.cli("list", "--series")
        with closing(sqlite3.connect(self.directory / self.cmd[-1])) as db, db:
            db.executescript("""
                CREATE TRIGGER fail_insert AFTER INSERT ON occurrences WHEN NEW.position = 2
                BEGIN SELECT RAISE(FAIL, 'insert failed'); END;
                CREATE TRIGGER fail_delete AFTER DELETE ON bookings WHEN OLD.id = 2
                BEGIN SELECT RAISE(FAIL, 'delete failed'); END;
            """)
        self.assertIn("insert failed", self.cli(*book(room="北", user="試E"),
                                                "--weekly", "2", status=1))
        self.assertIn("delete failed", self.cli("cancel", "1", "--from-here", status=1))
        self.assertEqual(self.cli("list", "--series"), before)

    def test_concurrent_weekly(self):
        self.check_race([book(user=user) + ["--weekly", "3"] for user in ("東", "北")])
        rows = self.cli("list", "--series")
        self.assertEqual(len(rows), 3)
        self.assertEqual(len({r["series_id"] for r in rows}), 1)

    def test_weekly_warnings_and_failure(self):
        self.cli(*book(), "--weekly", "3")
        self.cli(*book(room="北"), "--weekly", "3", warnings=[(4, 1), (5, 2), (6, 3)])
        self.cli(*book("2028-03-14 23:30", "2028-03-15 00:30", room="南", user="別人"))
        before = self.cli("list", "--series")
        self.cli(*book(room="南"), "--weekly", "3", status=1)
        self.cli(*move(4, "南", 0), status=1)
        self.assertEqual(self.cli("list", "--series"), before)
        self.assertEqual(self.cli(*move(4, "西", "-15"), warnings=[(4, 1), (5, 2), (6, 3)]),
                         {"ids": [4, 5, 6]})
        self.assertEqual(self.cli("conflicts"), [[1, 4], [2, 5], [3, 6]])

    def test_move_current_times_and_original_order(self):
        self.cli(*book(), "--weekly", "5")
        self.cli(*book(room="別室", user="別人"), "--weekly", "2")
        self.cli(*change(2, "南", "2028-12-31 23:50", "2029-01-01 01:25"))
        self.cli(*change(5, "北", "2028-01-01 00:01", "2028-01-01 00:15"))
        self.cli("cancel", "3")
        rows = self.cli("list", "--series")
        for minutes in ("+30", "-60", "0"):
            result = self.cli(*move(2, "西", minutes))
            self.assertEqual(result, {"ids": [2, 4, 5]})
            for row in rows:
                if row["id"] in result["ids"]:
                    row["room"] = "西"
                    for field in ("start", "end"):
                        value = datetime.fromisoformat(row[field]) + timedelta(minutes=int(minutes))
                        row[field] = value.isoformat(" ", timespec="minutes")
            rows.sort(key=lambda r: (r["start"], r["id"]))
            self.assertEqual(self.cli("list", "--series"), rows)
        self.assertEqual(self.cli("cancel", "4", "--from-here"), {"ids": [4, 5]})

    def test_move_final_state(self):
        self.cli(*book(), "--weekly", "3")
        # 第1回が元の第2回の枠へ移る。第2回も移動するので空く。
        self.cli(*change(1, "南"))
        self.cli(*move(1, "東", 10080))
        self.assertEqual(self.cli("conflicts"), [])
        self.cli(*change(1, "北", "2028-03-14 23:30", "2028-03-15 00:30"), warnings=[(1, 2)])
        before = self.cli("list", "--series")
        self.cli(*move(1, "西", 30), status=1)
        self.assertEqual(self.cli("list", "--series"), before)
        self.cli(*move(2, "西", 0), warnings=[(2, 1)])

    def test_move_failures(self):
        self.cli(*book(), "--weekly", "4")
        self.cli(*book(room="南", user="別人"))
        self.cli("cancel", "2")
        self.cli(*change(4, "東", "9999-12-31 23:00", "9999-12-31 23:59"))
        before = self.cli("list", "--series")
        for number in (2, 5, 99):
            self.cli(*move(number, "北", 0), status=1)
        for minutes in (1, 10**30, -10**30):
            self.cli(*move(1, "北", minutes), status=1)
        self.cli(*move(1, "北", "1.5"), status=2)
        self.cli(*move(1, " ", 10), status=2)
        with closing(sqlite3.connect(self.directory / self.cmd[-1])) as db, db:
            db.execute("""
                CREATE TRIGGER fail AFTER UPDATE ON bookings WHEN OLD.id = 3
                BEGIN SELECT RAISE(FAIL, 'write failed'); END
            """)
        self.assertIn("write failed", self.cli(*move(1, "北", -1), status=1))
        self.assertEqual(self.cli("list", "--series"), before)

    def test_invalid_inputs(self):
        for args in [book(END, END), book(END, START), book(user=" "), book(room=""),
                     book("2027-02-29 23:30"), book(START + ":00"), book(START + "Z"),
                     book("2028-02-29 24:00"), book("2028-2-29 23:30"),
                     ["cancel", "0"], ["cancel", "1 OR 1"], ["cancel", "9" * 20],
                     ["book"], []]:
            with self.subTest(args=args):
                self.cli(*args, status=2)
        self.assertEqual(self.cli("list"), [])

    def test_storage(self):
        self.cli(*book())
        self.cmd[-1] = "別.db"
        self.assertEqual(self.cli("list"), [])
        self.cmd[-1] = "missing/file.db"
        self.cli(*book(), status=1)
        self.cmd[-1] = "invalid.db"
        file = self.directory / self.cmd[-1]
        file.write_bytes(b"invalid database")
        self.cli(*book(), status=1)
        self.assertEqual(file.read_bytes(), b"invalid database")

    def test_concurrent_writers(self):
        self.check_race([book(user=str(i)) for i in range(6)])

    def test_concurrent_change_and_book(self):
        self.cli(*book("2028-02-29 22:00", START))
        self.check_race([change(1, "北"), book(room="北")])
        self.assertEqual(self.cli("conflicts"), [])
        self.assertEqual(self.cli("list")[0]["id"], 1)

    def check_race(self, commands):
        writers = [subprocess.Popen(self.cmd + args, cwd=self.directory,
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                    text=True) for args in commands]
        results = [p.communicate(timeout=15) for p in writers]
        self.assertCountEqual([p.returncode for p in writers], [0] + [1] * (len(commands) - 1), results)
        self.assertEqual(sum("重複" in err for _, err in results), len(commands) - 1)
        self.assertEqual(sum(row["start"] == START for row in self.cli("list")), 1)


if __name__ == "__main__":
    unittest.main()
