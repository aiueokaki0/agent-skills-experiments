import hashlib
import json
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest
import zlib

TOOL = Path(__file__).with_name("organize.py").resolve()


def png(tone):
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    header = struct.pack(">IIBBBBB", 16, 16, 8, 2, 0, 0, 0)
    row = b"\0" + bytes([tone + 40]*21 + [tone]*27)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(row*16)) + chunk(b"IEND", b"")


class Organize(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=".")
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        self.root = self.home / "家族 写真"
        self.root.mkdir()
        self.selection = self.home / "selection.json"
        self.original = self.root / "元.png"
        self.copy = self.root / "旅" / "元.png"
        self.copy.parent.mkdir()
        self.variant = self.root / "似た.png"
        self.original.write_bytes(png(10))
        self.copy.write_bytes(png(10))
        self.variant.write_bytes(png(16))

        def item(path):
            data = path.read_bytes()
            return dict(path=path.relative_to(self.root).as_posix(), size=len(data),
                        sha256=hashlib.sha256(data).hexdigest())
        self.group = dict(keep=[item(self.original)], move=[item(self.copy), item(self.variant)])
        self.plan = dict(version=1, root=self.root.name, groups=[self.group])

    def call(self, answer="MOVE", restore=None, success=True):
        self.selection.write_text(json.dumps(self.plan))
        args = ["--restore", restore] if restore else [self.root, self.selection]
        result = subprocess.run([sys.executable, TOOL, *args], input=answer+"\n",
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0 if success else 1, result)
        return result

    def holds(self):
        return list(self.root.glob(".photo-hold-*"))

    def test_roundtrip(self):
        self.call()
        hold, = self.holds()
        self.assertEqual(self.original.read_bytes(), png(10))
        self.assertFalse(self.copy.exists())
        self.assertFalse(self.variant.exists())
        self.assertEqual((hold/"files/旅/元.png").read_bytes(), png(10))
        self.call("RESTORE", hold)
        self.call("RESTORE", hold)
        self.assertEqual(self.copy.read_bytes(), png(10))
        self.assertEqual(self.variant.read_bytes(), png(16))

    def test_cancel(self):
        self.call("")
        self.assertEqual(self.holds(), [])
        self.assertTrue(self.copy.exists())

    def test_conflict(self):
        self.call()
        hold, = self.holds()
        self.variant.write_bytes(b"other")
        self.call("RESTORE", hold, False)
        self.assertEqual(self.variant.read_bytes(), b"other")
        self.assertFalse(self.copy.exists())

    def test_interrupted_batch(self):
        self.call()
        hold, = self.holds()
        (hold/"files/旅/元.png").rename(self.copy)
        self.call("RESTORE", hold)
        self.assertEqual(self.variant.read_bytes(), png(16))
        self.assertEqual(self.copy.read_bytes(), png(10))

    def test_interrupted_link(self):
        self.call()
        hold, = self.holds()
        self.copy.hardlink_to(hold/"files/旅/元.png")
        self.call("RESTORE", hold)
        self.assertEqual(self.copy.read_bytes(), png(10))
        self.assertEqual(self.copy.stat().st_nlink, 1)

    def test_changed_keep(self):
        self.original.write_bytes(b"x"*self.original.stat().st_size)
        self.call(success=False)
        self.assertEqual(self.holds(), [])

    def test_changed_last(self):
        self.variant.write_bytes(b"new")
        self.call(success=False)
        self.assertEqual(self.holds(), [])
        self.assertTrue(self.copy.exists())

    def test_escape(self):
        outside = self.home / "outside.png"
        outside.write_bytes(png(10))
        for name in ("../outside.png", str(outside), "元.png"):
            self.group["move"][0]["path"] = name
            self.call(success=False)
            self.assertTrue(outside.exists())
            self.assertEqual(self.holds(), [])

    def test_link(self):
        self.copy.unlink()
        self.copy.symlink_to(self.original)
        self.call(success=False)
        self.assertEqual(self.holds(), [])

    def test_missing_keep(self):
        self.group["keep"] = []
        self.call(success=False)
        self.assertEqual(self.holds(), [])


if __name__ == "__main__":
    unittest.main()
