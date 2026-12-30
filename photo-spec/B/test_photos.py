import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image, ImageDraw

import photos
from evaluate import scene


class Tests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=".")
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).absolute()
        self.root = self.base / "入力 folder"
        self.root.mkdir()
        self.image = scene(33)

    def cli(self, expected=0, root=None):
        proc = subprocess.run([sys.executable, "-B", photos.__file__, root or self.root],
                              capture_output=True, timeout=20)
        self.assertEqual(proc.returncode, expected, proc.stderr)
        return [json.loads(line) for line in proc.stdout.splitlines()]

    def test_exact_alias_and_unchanged(self):
        path = self.root / 'x"\n.PNG'
        self.image.save(path)
        linked = self.root / "linked.png"
        os.link(path, linked)
        records = self.cli()
        self.assertEqual(records[0]["kind"], "alias")
        self.assertEqual(records[-1]["potential_bytes"], 0)
        sub = self.root / ".sub"
        sub.mkdir()
        copy = sub / "file.jpg"
        copy.write_bytes(path.read_bytes())
        def snapshot():
            return {p: (p.stat().st_mode, p.stat().st_mtime_ns, p.stat().st_ino,
                        p.read_bytes() if p.is_file() else None) for p in self.root.rglob("*")}
        before = snapshot()
        exact, total = self.cli()
        self.assertEqual(before, snapshot())
        self.assertEqual(exact["kind"], "exact")
        self.assertEqual(set(exact["paths"]), set(map(str, (path, linked, copy))))
        self.assertEqual(total["potential_bytes"], path.stat().st_size)
        self.assertEqual(total["similar_pairs"], 0)

    def test_collision_and_offline(self):
        self.image.save(self.root / "a.png")
        scene(2).save(self.root / "b.png")
        with patch.object(photos.hashlib, "sha256") as sha, patch.object(
                socket, "socket", side_effect=AssertionError("network")):
            sha.return_value.hexdigest.return_value = "constant"
            total = list(photos.report(str(self.root)))[-1]
        self.assertEqual(total["contents"], 2)
        self.assertEqual(total["exact_groups"], 0)

    def test_errors(self):
        self.image.save(self.base / "outside.png")
        (self.root / "x.png").symlink_to(self.base / "outside.png")
        (self.root / "loop").symlink_to(self.root)
        os.mkfifo(self.root / "pipe.jpg")
        (self.root / "empty.jpg").touch()
        (self.root / "skip.txt").touch()
        self.image.save(self.root / "ok.webp")
        self.image.save(self.root / "frames.gif", save_all=True, append_images=[scene(5)])
        records = self.cli(1)
        self.assertEqual(records[-1]["images"], 1)
        self.assertEqual(records[-1]["ignored_extensions"], 1)
        self.assertCountEqual([r["reason"] for r in records if r["kind"] == "issue"],
                              ["symlink", "symlink", "nonregular", "decode_error", "multiple_frames"])
        self.assertFalse(self.cli(2, self.root / "loop"))
        self.assertFalse(self.cli(2, self.base / "absent"))

    def test_ambiguous_root(self):
        sub = self.root / "back"
        sub.symlink_to(self.base)
        self.assertFalse(self.cli(2, str(sub) + "/.."))

    def test_limits_and_empty(self):
        self.assertEqual(self.cli(1)[-1]["images"], 0)
        self.image.save(self.root / "ok.tiff")
        for limit, reason in [("MAX_BYTES", "file_limit"), ("MAX_PIXELS", "pixel_limit")]:
            with patch.object(photos, limit, 10):
                self.assertEqual(next(photos.report(str(self.root)))["reason"], reason)

    def test_changed(self):
        path = self.root / "a.png"
        self.image.save(path)
        old = path.stat()
        path.write_bytes(b"changed")
        with self.assertRaises(OSError):
            photos.read_file(path, old)

    def test_orientation_and_metadata(self):
        self.image.save(self.root / "a.png")
        exif = Image.Exif()
        exif[274] = 6
        self.image.transpose(Image.Transpose.ROTATE_90).save(self.root / "b.png", exif=exif)
        first, second, similar, total = self.cli()
        self.assertEqual(first["width"], second["width"])
        self.assertEqual(similar["correlation"], 1)
        self.assertEqual(total["exact_groups"], 0)

    def test_color_and_flat(self):
        for i, color in enumerate(("red", "blue")):
            image = Image.new("RGB", (100,100), color)
            image.save(self.root / f"flat{i}.png")
            ImageDraw.Draw(image).ellipse((25,25,75,75), fill="white")
            image.save(self.root / f"shape{i}.bmp")
        total = self.cli()[-1]
        self.assertEqual(total["low_detail"], 2)
        self.assertEqual(total["similar_pairs"], 0)

    def test_across_blocks(self):
        self.image.save(self.root / "a.png")
        self.image.resize((90, 68)).save(self.root / "b.jpg")
        groups = photos.scan(str(self.root))[0]
        blank = photos.features(Image.new("RGB", (96, 96), "black"))
        groups = groups[:1] + [dict(groups[0], features=blank)]*255 + groups[1:]
        self.assertEqual(len(list(photos.matches(groups))), 1)

    def test_distinct_detail(self):
        self.image.save(self.root / "a.png")
        ImageDraw.Draw(self.image).text((20,20), "2", fill="black")
        self.image.save(self.root / "b.png")
        total = self.cli()[-1]
        self.assertEqual(total["similar_pairs"], 1)
        self.assertEqual(total["potential_bytes"], 0)


if __name__ == "__main__":
    unittest.main()
