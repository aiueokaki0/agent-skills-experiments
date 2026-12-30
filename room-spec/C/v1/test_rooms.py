import json
from pathlib import Path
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

    def test_cancel(self):
        keep = self.book(room="西")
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
