import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


SCRIPT = Path(__file__).with_name("rooms.py")
START = "2028-02-29 23:30"
END = "2028-03-01 00:30"


def booking(start=START, end=END, room="東", user="試A 試B"):
    return ["add", "--user", user, "--room", room, "--start", start, "--end", end]


def update(identifier, room, start, end):
    return ["update", identifier, "--room", room, "--start", start, "--end", end]


class RoomsTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.cli = [sys.executable, SCRIPT, "--db", Path(folder.name) / "予約.db"]

    def call(self, *args, status=0):
        result = subprocess.run([*self.cli, *args], capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, status, result.stderr)
        if status:
            self.assertTrue(result.stderr)
            self.assertNotIn("Traceback", result.stderr)
            self.assertEqual(result.stdout, "")
        return result.stdout.strip()

    def rows(self):
        return self.call("list").splitlines()[1:]

    def test_persistence_rooms_and_cancel(self):
        self.assertEqual(self.rows(), [])
        east = self.call(*booking())
        west = self.call(*booking(room="西", user="O'Neil"))
        self.assertEqual(self.rows(), [
            f"{east}\t試A 試B\t東\t{START}\t{END}",
            f"{west}\tO'Neil\t西\t{START}\t{END}",
        ])
        self.call("cancel", east)
        self.assertEqual(self.rows(), [f"{west}\tO'Neil\t西\t{START}\t{END}"])
        self.assertNotEqual(self.call(*booking()), east)
        self.call("cancel", east, status=1)
        self.assertEqual(len(self.rows()), 2)

    def test_database_paths_are_independent(self):
        self.call(*booking())
        self.cli[-1] = self.cli[-1].with_name("別の予約.db")
        self.assertEqual(self.rows(), [])
        self.call(*booking())

    def test_overlap(self):
        self.call(*booking())
        before = self.rows()
        for start, end in [
            (START, END),
            ("2028-02-29 23:00", "2028-02-29 23:31"),
            ("2028-03-01 00:29", "2028-03-01 01:00"),
            ("2028-02-29 23:31", "2028-03-01 00:29"),
            ("2028-02-29 23:00", "2028-03-01 01:00"),
        ]:
            with self.subTest(start=start, end=end):
                self.call(*booking(start, end, user="試E"), status=1)
        self.assertEqual(self.rows(), before)

    def test_same_user_in_another_room(self):
        self.call(*booking())
        self.call(*booking(room="西", user=" 試A 試B "), status=1)
        self.call(*booking("2028-03-01 00:29", "2028-03-01 00:31", room="西"), status=1)
        self.call(*booking(END, "2028-03-01 00:31", room="西"))
        self.assertEqual(len(self.rows()), 2)
        self.assertEqual(self.call("conflicts"), "")

    def test_existing_conflicts(self):
        self.call("list")
        db = sqlite3.connect(self.cli[-1])
        self.addCleanup(db.close)
        with db:
            db.executemany(
                "INSERT INTO bookings (id, user, room, start, end) VALUES (?, ?, ?, ?, ?)",
                [(2, "甲", "東", START, END),
                 (5, "甲", "西", START, "2028-03-01 00:00"),
                 (9, "甲", "南", START, END),
                 (10, "甲", "北", "2028-03-01 00:00", END),
                 (11, "乙", "中", START, END)],
            )
        before = self.rows()
        self.assertEqual(self.call("conflicts").splitlines(),
                         ["2\t5", "2\t9", "2\t10", "5\t9", "9\t10"])
        self.assertEqual(self.rows(), before)
        self.call("cancel", "9")
        self.assertEqual(self.call("conflicts").splitlines(), ["2\t5", "2\t10"])

        self.call(*update("2", "東", END, "2028-03-01 01:00"))
        self.assertEqual(self.call("conflicts"), "")

    def test_update_keeps_id_and_user(self):
        identifier = self.call(*booking())
        start = "2028-02-29 23:55"
        end = "2028-03-01 01:00"
        self.assertEqual(self.call(*update(identifier, "北", start, end)), identifier)
        self.assertEqual(self.rows(), [f"{identifier}\t試A 試B\t北\t{start}\t{end}"])
        self.call(*booking(user="試E"))
        self.call("cancel", identifier)
        self.assertEqual(len(self.rows()), 1)

    def test_failed_update_preserves_all_rows(self):
        identifier = self.call(*booking())
        later = "2028-03-01 01:00"
        self.call(*booking(END, later, room="西"))
        self.call(*booking(room="南", user="試E"))
        before = self.rows()
        for args, status in [
            (update(identifier, "北", END, later), 1),
            (update(identifier, "南", START, END), 1),
            (update("999", "北", START, END), 1),
            (update(identifier, "北", END, START), 2),
            (update(identifier, "北", START, END + ":00"), 2),
        ]:
            with self.subTest(args=args):
                self.call(*args, status=status)
                self.assertEqual(self.rows(), before)

    def test_adjacent_and_sorted(self):
        middle = self.call(*booking())
        last = self.call(*booking(END, "2028-03-01 00:31"))
        first = self.call(*booking("2028-02-29 23:29", START))
        self.assertEqual([row.split("\t")[0] for row in self.rows()], [first, middle, last])

    def test_weekly_crosses_midnight_and_month(self):
        ids = self.call(*booking(), "--weekly", "2").splitlines()
        self.assertEqual(len(set(ids)), 2)
        self.assertEqual(self.rows(), [
            f"{ids[0]}\t試A 試B\t東\t{START}\t{END}",
            f"{ids[1]}\t試A 試B\t東\t2028-03-07 23:30\t2028-03-08 00:30",
        ])
        self.call("cancel", ids[0])
        self.assertEqual(len(self.rows()), 1)
        self.call(*booking())

    def test_weekly_limits(self):
        for count in ("0", "1", "53", "2.5"):
            self.call(*booking(), "--weekly", count, status=2)
        self.assertEqual(self.rows(), [])
        ids = self.call(*booking(), "--weekly", "52").splitlines()
        self.assertEqual(len(set(ids)), 52)
        self.assertEqual([row.split("\t")[0] for row in self.rows()], ids)
        self.assertTrue(self.rows()[-1].endswith("2029-02-20 23:30\t2029-02-21 00:30"))

    def test_weekly_rollback(self):
        self.call(*booking("2028-03-14 23:30", "2028-03-15 00:30"))
        before = self.rows()
        for args in [booking(room="西"), booking(user="試E"),
                     booking(end="2028-03-07 23:31"),
                     booking("9999-12-25 09:00", "9999-12-25 10:00")]:
            with self.subTest(args=args):
                self.call(*args, "--weekly", "3", status=1)
                self.assertEqual(self.rows(), before)
        self.call(*booking(end="2028-03-07 23:30"), "--weekly", "2")
        self.assertEqual(len(self.rows()), 3)

    def test_cancel_following_uses_original_order(self):
        ids = self.call(*booking(), "--weekly", "6").splitlines()
        other = self.call(*booking(room="西", user="試E"), "--weekly", "6").splitlines()
        self.call("cancel", ids[0])
        self.call("cancel", ids[3])
        self.call(*update(ids[1], "北", "2028-06-20 09:00", "2028-06-20 10:00"))
        self.call(*update(ids[2], "南", "2028-05-01 09:00", "2028-05-01 10:00"))
        self.call(*update(ids[5], "西", "2028-01-01 09:00", "2028-01-01 10:00"))
        self.call("cancel", ids[2], "--following")
        self.assertEqual([row.split("\t")[0] for row in self.rows()], other + [ids[1]])
        self.call("cancel", other[0], "--following")
        self.assertEqual(self.rows(), [
            f"{ids[1]}\t試A 試B\t北\t2028-06-20 09:00\t2028-06-20 10:00"
        ])

    def test_cancel_following_rejects_unrelated_ids(self):
        single = self.call(*booking())
        ids = self.call(*booking(room="西", user="試E"), "--weekly", "2").splitlines()
        self.call("cancel", ids[1], "--following")
        before = self.rows()
        self.assertEqual(len(before), 2)
        for identifier in (single, ids[1], "999"):
            self.call("cancel", identifier, "--following", status=1)
        self.assertEqual(self.rows(), before)

    def test_invalid_inputs(self):
        for args in [
            booking(END, START), booking(START, START), booking(user="  "), booking(room=""),
            booking("2027-02-29 10:00"), booking(START + ":00"), booking(end="2028-03-01 24:00"),
            ["cancel", "abc"], ["cancel", "0"], ["cancel", str(2**63)],
        ]:
            with self.subTest(args=args):
                self.call(*args, status=2)
        self.assertEqual(self.rows(), [])

    def test_concurrent_requests(self):
        commands = [
            subprocess.Popen([*self.cli, *booking()], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            for _ in range(2)
        ]
        for command in commands:
            _, error = command.communicate(timeout=10)
            if command.returncode:
                self.assertIn("重なります", error.decode())
        self.assertCountEqual([command.returncode for command in commands], [0, 1])
        self.assertEqual(len(self.rows()), 1)


if __name__ == "__main__":
    unittest.main()
