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

    def test_adjacent_and_sorted(self):
        middle = self.call(*booking())
        last = self.call(*booking(END, "2028-03-01 00:31"))
        first = self.call(*booking("2028-02-29 23:29", START))
        self.assertEqual([row.split("\t")[0] for row in self.rows()], [first, middle, last])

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
