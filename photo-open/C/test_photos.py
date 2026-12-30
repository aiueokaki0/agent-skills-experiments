import contextlib
import io
import json
from pathlib import Path
import os
import shutil
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image, ImageDraw
import photos


def picture(dx=0, color=(50,130,180)):
    im = Image.new("RGB", (960,640), color)
    d = ImageDraw.Draw(im)
    d.ellipse((45+dx,55,225+dx,235),fill="gold")
    d.polygon([(0,450),(330,215),(570,410),(805,138),(960,285),(960,640),(0,640)],
              fill=(50,90,60))
    return im


class TestPhotos(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(dir=".")
        self.addCleanup(folder.cleanup)
        self.tmp = Path(folder.name).resolve()
        self.root = self.tmp/"写真"
        self.root.mkdir()
        self.out = self.tmp/"report"
        self.plan = self.tmp/"selection.json"
        self.a = self.root/"original.jpg"
        self.b = self.root/"旅 & 秋"/"original.jpg"
        self.b.parent.mkdir()
        picture().save(self.a, quality=92)
        shutil.copyfile(self.a, self.b)
        context = contextlib.redirect_stdout(io.StringIO())
        context.__enter__()
        self.addCleanup(context.__exit__,None,None,None)

    def scan(self, limit=6):
        photos.scan(self.root,self.out,limit)
        self.index = photos.load(self.out/"index.json")
        self.rows = self.index["groups"][0]
        self.select([self.rows[1]["id"]])
        page = (self.out/"review.html").read_text()
        return json.loads(page.split('type="application/json">')[1].split('</script>')[0])

    def select(self, ids):
        self.plan.write_text(json.dumps({"run":self.index["run"],"ids":ids}))

    def test_features(self):
        picture().resize((480,320)).save(self.root/"small.jpg",quality=65)
        picture(12).save(self.root/"next.png")
        picture(color=(230,40,70)).save(self.root/"red.png")
        Image.new("RGB",(640,480),"black").save(self.root/"dark.png")
        (self.root/"bad.png").write_bytes(b"broken")
        data = self.scan()
        self.assertEqual((data["count"],len(data["errors"])),(6,1))
        self.assertEqual([len(g) for g in data["groups"]],[4])
        self.assertEqual(sum(r["copy"] for r in self.rows),1)
        self.assertEqual(len(list((self.out/"preview").iterdir())),3)

    def test_orientation(self):
        im = picture()
        exif = Image.Exif()
        exif[274]=6
        im.transpose(Image.Transpose.ROTATE_90).save(self.root/"rotated.jpg",exif=exif)
        self.scan()
        self.assertEqual(len(self.rows),3)
        self.assertTrue(all(r["w"]==960 for r in self.rows))

    def test_exact_only_and_links(self):
        os.link(self.a,self.root/"link.jpg")
        (self.root/"sym.jpg").symlink_to(self.b)
        (self.root/"loop").symlink_to(self.root)
        shutil.copyfile(self.b,self.root/"copy.jpg")
        picture().save(self.root/"near.png")
        data=self.scan(-1)
        self.assertEqual(len(data["errors"]),3)
        self.assertEqual(len(self.rows),2)

    def test_preview_apply_restore(self):
        self.scan()
        expected = self.b.read_bytes()
        n,size,vault = photos.transfer(self.out,self.plan)
        self.assertEqual((n,size),(1,len(expected)))
        self.assertTrue(self.b.exists())
        self.assertFalse(vault.exists())
        photos.transfer(self.out,self.plan,True)
        self.assertFalse(self.b.exists())
        self.assertTrue(self.a.exists())
        self.assertEqual(photos.collect(self.root)[0][0]["path"],self.a.name)
        self.assertEqual(len(photos.collect(self.root)[0]),1)
        self.b.write_bytes(b"new")
        with self.assertRaises(ValueError):
            photos.transfer(self.out,move=True)
        self.assertEqual(self.b.read_bytes(),b"new")
        self.b.unlink()
        photos.transfer(self.out,move=True)
        self.assertEqual(self.b.read_bytes(),expected)
        self.assertEqual(photos.transfer(self.out,move=True)[0],0)

    def test_reject_bad_plan(self):
        self.scan()
        for ids in [[],["99"],["1-1","1-2"],["1-1","1-1"],["1-2","1-6"]]:
            self.select(ids)
            with self.assertRaises(ValueError):
                photos.transfer(self.out,self.plan,True)
        self.plan.write_text('{"run":"other","ids":["1-2"]}')
        with self.assertRaises(ValueError):
            photos.transfer(self.out,self.plan,True)
        self.assertTrue(self.b.exists())

    def test_changed(self):
        self.scan()
        before=self.a.stat()
        self.a.write_bytes(b"x"*before.st_size)
        os.utime(self.a,ns=(before.st_atime_ns,before.st_mtime_ns))
        with self.assertRaises(ValueError):
            photos.transfer(self.out,self.plan,True)
        self.assertTrue(self.b.exists())

    def test_failure_halfway(self):
        third = self.root/"z.jpg"
        shutil.copyfile(self.a,third)
        self.scan()
        self.select(["1-2","1-3"])
        real_link=os.link
        def fail(src,dst,**kw):
            if src==self.b:
                raise OSError("simulated")
            real_link(src,dst,**kw)
        with patch("photos.os.link",fail),self.assertRaises(OSError):
            photos.transfer(self.out,self.plan,True)
        self.assertFalse(third.exists())
        photos.transfer(self.out,move=True)
        self.assertTrue(third.exists() and self.b.exists())

    def test_symlink_destination(self):
        self.scan()
        (self.root/photos.VAULT).symlink_to(self.tmp)
        with self.assertRaises(ValueError):
            photos.transfer(self.out,self.plan,True)
        self.assertTrue(self.b.exists())

    def test_confirmed_selection(self):
        self.scan()
        snapshot = (self.index, photos.load(self.plan))
        self.select(["1-1"])
        with self.assertRaises(ValueError):
            photos.transfer(self.out,self.plan,True,expected=snapshot)
        self.assertTrue(self.a.exists() and self.b.exists())

    def test_interrupted_link(self):
        self.scan()
        original = self.b.read_bytes()
        with patch.object(Path,"unlink",side_effect=OSError("interrupted")),self.assertRaises(OSError):
            photos.transfer(self.out,self.plan,True)
        self.assertEqual(self.b.stat().st_nlink,2)
        photos.transfer(self.out,move=True)
        self.assertEqual(self.b.stat().st_nlink,1)
        self.assertEqual(self.b.read_bytes(),original)

    def test_empty(self):
        empty = self.tmp/"empty"
        empty.mkdir()
        photos.scan(empty,self.out,6)
        self.assertEqual(photos.load(self.out/"index.json")["groups"],[])


if __name__=="__main__":
    unittest.main()
