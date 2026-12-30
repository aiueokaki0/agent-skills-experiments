import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from PIL import Image, ImageDraw


def run(root, profile=False):
    cmd = [sys.executable, "-B"]
    if profile:
        cmd.extend(["-m", "cProfile", "-o", str(root.parent / "scan.prof")])
    return subprocess.run(cmd + [str(Path(__file__).with_name("scan.py")), str(root)],
                          capture_output=True, timeout=180)


def scene():
    im = Image.new("RGB", (360, 240), "navy")
    draw = ImageDraw.Draw(im)
    draw.polygon([(0, 230), (100, 15), (340, 100)], "orange")
    draw.ellipse((240, 20, 300, 80), "white")
    return im


class ScanTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=".")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).absolute() / "photos"
        self.root.mkdir()

    def report(self, status=0):
        result = run(self.root)
        self.assertEqual(result.returncode, status, result.stderr)
        return json.loads(result.stdout)

    def test_links_and_savings(self):
        a = self.root / '春 "1"\n.png'
        scene().save(a)
        sub = self.root / "2020"
        sub.mkdir()
        os.link(a, sub / "alias.png")
        shutil.copyfile(a, sub / "copy.jpg")
        before = {p: (p.read_bytes(), p.stat().st_mtime_ns)
                  for p in self.root.rglob("*") if p.is_file()}
        report = self.report()
        self.assertEqual(report["potential_bytes"], a.stat().st_size)
        group, = report["exact"]
        self.assertEqual(group["sha256"], hashlib.sha256(a.read_bytes()).hexdigest())
        self.assertEqual(set(group["paths"]), set(map(str, before)))
        self.assertEqual(report["similar"], [])
        self.assertEqual(before, {p: (p.read_bytes(), p.stat().st_mtime_ns)
                                  for p in self.root.rglob("*") if p.is_file()})
        self.assertEqual(report, self.report())

    def test_edit_and_orientation(self):
        im = scene()
        im.save(self.root / "original.png")
        exif = Image.Exif()
        exif[274] = 6
        im.transpose(Image.Transpose.ROTATE_90).resize((120, 180)).save(
            self.root / "small.jpg", quality=60, exif=exif)
        im.transpose(Image.Transpose.FLIP_LEFT_RIGHT).save(self.root / "other.png")
        r = self.report()
        self.assertFalse(r["exact"])
        pair, = r["similar"]
        self.assertEqual({Path(p).name for p in pair["paths"]}, {"small.jpg", "original.png"})
        self.assertEqual(r["potential_bytes"], 0)

    def test_empty_argument(self):
        self.assertEqual(run("").returncode, 2)

    def test_partial_result_stable(self):
        (self.root / "bad.jpg").write_bytes(b"broken")
        self.assertEqual(self.report(1), self.report(1))

    def test_bad_input(self):
        (self.root / "bad.jpg").write_bytes(b"broken")
        scene().save(self.root / "ok.png")
        (self.root / "loop").symlink_to(self.root)
        (self.root / "link.jpg").symlink_to(self.root / "ok.png")
        os.mkfifo(self.root / "pipe.png")
        result = self.report(1)
        self.assertEqual(result["images"], 1)
        self.assertEqual(len(result["issues"]), 1)
        self.assertEqual(result["skipped"], 3)
        self.assertEqual(run(self.root / "loop").returncode, 2)
        self.assertEqual(run(self.root / "missing").returncode, 2)

    def test_link_only_and_oversize(self):
        a = self.root / "a.png"
        scene().save(a)
        os.link(a, self.root / "b.PNG")
        with (self.root / "huge.jpg").open("xb") as handle:
            handle.truncate(129 * 1024**2)
        report = self.report(1)
        self.assertEqual(report["potential_bytes"], 0)
        self.assertEqual(report["exact"][0]["distinct_inodes"], 1)
        self.assertEqual(report["issues"][0]["detail"], "file_too_large")

    def test_directory_access(self):
        if os.geteuid() == 0:
            self.skipTest("root can bypass directory permissions")
        nested = self.root / "year" / "private"
        nested.mkdir(parents=True)
        scene().save(nested / "hidden.jpg")
        nested.chmod(0)
        try:
            r = self.report(1)
            self.assertEqual(r["issues"][0]["path"], str(nested))
        finally:
            nested.chmod(0o700)

    def test_rotation_and_crop(self):
        im = scene()
        im.save(self.root / "base.png")
        im.rotate(-6).save(self.root / "tilt.jpg")
        im.crop((18, 12, 342, 228)).save(self.root / "center.png")
        r = self.report()
        names = {frozenset(Path(p).stem for p in pair["paths"]) for pair in r["similar"]}
        self.assertIn({"base", "tilt"}, names)
        self.assertIn({"base", "center"}, names)

    def test_flat_and_animation(self):
        self.assertEqual(self.report()["images"], 0)
        colors = [Image.new("RGB", (64, 64), c) for c in ("red", "green", "black")]
        for i, im in enumerate(colors):
            im.save(self.root / f"{i}.png")
        colors[0].save(self.root / "movie.gif", save_all=True, append_images=colors[1:])
        r = self.report(1)
        self.assertFalse(r["similar"])
        self.assertEqual(r["images"], 3)


if __name__ == "__main__":
    unittest.main()
