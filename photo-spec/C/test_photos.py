import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import photos
from bench import scene
from PIL import Image


class ScanTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=".")
        self.addCleanup(tmp.cleanup)
        self.parent = Path(tmp.name).resolve()
        self.root = self.parent / "写真"
        self.root.mkdir()
        self.output = self.parent / "out.jsonl"

    def cli(self, code=0, root=None, output=None):
        result = subprocess.run([sys.executable, photos.__file__, root or self.root,
                                 "--output", output or self.output], capture_output=True,
                                timeout=20)
        self.assertEqual(result.returncode, code, result.stderr)
        if output is None and self.output.exists() and code in (0, 2) and self.output.stat().st_size:
            return [json.loads(line) for line in self.output.read_text().splitlines()]

    def test_copy_and_links(self):
        path = self.root / 'a "改行\n.PNG'
        scene(1).save(path)
        sub = self.root / "sub"
        sub.mkdir()
        copy = sub / "copy.png"
        copy.write_bytes(path.read_bytes())
        alias = self.root / "z.png"
        os.link(path, alias)
        (sub / "loop").symlink_to(self.root)
        (self.root / "link.png").symlink_to(path)
        os.mkfifo(self.root / "pipe.jpg")
        def snapshot():
            return {p: (photos.stamp(p.stat()), hashlib.sha256(p.read_bytes()).digest())
                    for p in [path, copy, alias]}
        before = snapshot()
        rows = self.cli()
        self.assertEqual(before, snapshot())
        self.assertEqual(rows[-1]["counts"]["skip"], 3)
        self.assertEqual(rows[-1]["counts"]["alias"], 1)
        self.assertEqual(rows[-1]["logical_extra_bytes"], 0)
        self.assertEqual([r["paths"] for r in rows if r["kind"] == "exact"],
                         [[str(path), str(copy)]])
        self.assertEqual(self.output.stat().st_mode & 0o077, 0)

    def test_orientation_and_similar(self):
        img = scene(4)
        img.save(self.root / "1.png")
        exif = Image.Exif()
        exif[274] = 6
        img.transpose(Image.Transpose.ROTATE_90).save(self.root / "2.png", exif=exif)
        img.resize((160, 120)).save(self.root / "3.jpg", quality=40)
        scene(3).save(self.root / "4.png")
        rows = self.cli()
        self.assertEqual(rows[-1]["counts"]["similar"], 3)
        self.assertEqual(rows[-1]["logical_extra_bytes"], 0)
        self.assertTrue(all(r["width"] == 640 for r in rows
                            if r["kind"] == "photo" and r["path"].endswith("png")))

    def test_empty(self):
        self.assertEqual(self.cli()[-1]["errors"], 0)

    def test_bad_input_continue(self):
        (self.root / "bad.jpg").write_bytes(b"broken")
        (self.root / "note.txt").write_text("ignore")
        Image.new("RGB", (3, 3), "red").save(self.root / "movie.gif", save_all=True,
            append_images=[Image.new("RGB", (3, 3), "blue")])
        for name in ["x.png", "y.png"]:
            Image.new("RGB", (8, 8), "blue").save(self.root / name)
        rows = self.cli(2)
        self.assertEqual(rows[-1]["errors"], 2)
        self.assertEqual(rows[-1]["logical_extra_bytes"], (self.root / "x.png").stat().st_size)

    def test_refuse_output(self):
        target = self.root / "new"
        self.cli(2, output=target)
        self.assertFalse(target.exists())
        self.output.write_text("preserve")
        self.cli(1)
        self.assertEqual(self.output.read_text(), "preserve")
        link = self.parent / "linked"
        link.symlink_to(self.root)
        self.cli(2, root=link, output=self.parent / "other")
        self.cli(2, output=link / "new")
        self.assertFalse(target.exists())

    def test_byte_recheck_and_change(self):
        path = self.root / "a.png"
        other = self.root / "b.png"
        for p, color in [(path, "red"), (other, "blue")]:
            Image.new("RGB", (5, 5), color).save(p, compress_level=0)
        a, b = (photos.load_photo(str(p), photos.stamp(p.stat())) for p in [path, other])
        b.digest = a.digest
        self.assertFalse(photos.equal_bytes(a, b))
        other.write_bytes(path.read_bytes())
        with self.assertRaises(OSError):
            photos.equal_bytes(a, b)

    def test_low_detail(self):
        for i, color in enumerate(["red", "red", "blue"]):
            Image.new("RGB", (20+i, 20+i), color).save(self.root / f"{i}.png")
        pairs = [r for r in self.cli() if r["kind"] == "similar"]
        self.assertEqual(len(pairs), 1)
        self.assertEqual(pairs[0]["reason"], "same_thumbnail")


if __name__ == "__main__":
    unittest.main()
