import json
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


class Reservations(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(dir=APP.parent)
        self.addCleanup(folder.cleanup)
        self.directory = Path(folder.name)
        self.cmd = [sys.executable, str(APP), "--db", "予約.db"]

    def cli(self, *args, status=0):
        result = subprocess.run(self.cmd + list(args), cwd=self.directory,
                                capture_output=True, text=True, timeout=15,
                                stdin=subprocess.DEVNULL)
        self.assertEqual(result.returncode, status, result.stderr)
        if status:
            self.assertEqual(result.stdout, "")
            self.assertTrue(result.stderr)
            self.assertNotIn("Traceback", result.stderr)
            return result.stderr
        self.assertEqual(result.stderr, "")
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
        self.cli(*book(room="西'会議室"))
        rows = self.cli("list")
        self.assertEqual([(r["start"], r["room"]) for r in rows], [
            ("2028-02-29 23:29", "東"), (START, "東"), (START, "西'会議室"), (END, "東")
        ])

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
        writers = [subprocess.Popen(self.cmd + book(user=str(i)), cwd=self.directory,
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                    text=True) for i in range(6)]
        results = [p.communicate(timeout=15) for p in writers]
        self.assertCountEqual([p.returncode for p in writers], [0] + [1] * 5, results)
        self.assertEqual(sum("重複" in err for _, err in results), 5)
        self.assertEqual(len(self.cli("list")), 1)


if __name__ == "__main__":
    unittest.main()
