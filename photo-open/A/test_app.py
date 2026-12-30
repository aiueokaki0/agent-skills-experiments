"""専用の一時フォルダに合成画像を作って検証する。"""
import json
import os
import shutil
import tempfile
import threading
import time
import unittest
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from PIL import Image, ImageDraw

from app import make_server
from photos import HOLD, Index, history, restore


def sample(path):
    im=Image.new("RGB",(480,320),"#b2dbef")
    pen=ImageDraw.Draw(im)
    pen.ellipse((320,55,380,115),fill="#ffb040")
    pen.polygon([(0,260),(210,60),(360,240),(480,170),(480,320),(0,320)],fill="#397353")
    im.save(path)
    return im


class Tests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory(dir=".")
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name).resolve()
        self.a=self.root/"風景.png"
        self.b=self.root/"旅行"/"コピー.PNG"
        self.b.parent.mkdir()
        self.im=sample(self.a)
        shutil.copyfile(self.a,self.b)

    def scan(self,level="normal"):
        index=Index(self.root)
        index.scan(level)
        return index

    def test_similarity(self):
        self.im.resize((240,160)).save(self.root/"縮小.jpg",quality=85)
        Image.new("RGB",(480,320),"navy").save(self.root/"夜.png")
        index=self.scan()
        self.assertEqual(len(index.photos),4)
        self.assertEqual(len(index.groups),1)
        self.assertEqual([len(ids) for ids in index.groups[0]],[2,1])
        self.assertEqual(sum(p["duplicate"] for s in index.public()["groups"][0] for p in s),1)

    def test_restore_after_restart(self):
        original=self.b.read_bytes()
        index=self.scan()
        self.assertEqual(index.move([1]),1)
        self.assertFalse(self.b.exists())
        self.assertTrue(self.a.exists())
        self.assertEqual(len(self.scan().photos),1)
        batch, entries=history(self.root)[0]
        self.assertEqual(len(entries),1)
        self.assertEqual(restore(self.root,batch),1)
        self.assertEqual(self.b.read_bytes(),original)
        self.assertEqual(history(self.root),[])

    def test_conflict(self):
        self.scan().move([1])
        self.b.write_bytes(b"new")
        with self.assertRaises(ValueError):
            restore(self.root,history(self.root)[0][0])
        self.assertEqual(self.b.read_bytes(),b"new")
        self.assertEqual(len(history(self.root)),1)

    def test_changed_retained_copy(self):
        index=self.scan()
        meta=self.a.stat()
        self.a.write_bytes(b"x"*meta.st_size)
        os.utime(self.a,ns=(meta.st_atime_ns,meta.st_mtime_ns))
        with self.assertRaises(ValueError):
            index.move([1])
        self.assertTrue(self.b.exists())

    def test_bad_selection(self):
        index=self.scan()
        for ids in ([],[0,1],[2],[-1],[True]):
            with self.assertRaises(ValueError):
                index.move(ids)
        self.assertTrue(self.a.exists() and self.b.exists())

    def test_unreadable_and_links(self):
        (self.root/"壊れ.jpg").write_bytes(b"oops")
        (self.root/"隠れ.txt").write_bytes(b"hello")
        (self.root/"link.jpg").symlink_to(self.a)
        index=self.scan()
        self.assertEqual((index.links,index.other,index.unsupported),(1,1,1))
        (self.root/HOLD).symlink_to(self.b.parent,target_is_directory=True)
        with self.assertRaises(ValueError):
            index.move([1])
        self.assertTrue(self.b.exists())

    def test_mixed_omitted_keeper(self):
        self.im.resize((240,160)).save(self.root/"small.jpg")
        shutil.copyfile(self.root/"small.jpg",self.root/"more.jpg")
        index=self.scan()
        self.assertEqual([len(s) for s in index.groups[0]],[2,2])
        a,b=index.groups[0][1]
        (self.root/index.photos[a].name).unlink()
        with self.assertRaises(OSError):
            index.move([b])
        self.assertTrue((self.root/index.photos[b].name).is_file())

    def test_stale_destination(self):
        index=self.scan()
        self.b.write_bytes(b"changed")
        with self.assertRaises(ValueError):
            index.move([1])
        self.assertFalse((self.root/HOLD).exists())

    def test_link_failure_preserves_files(self):
        from unittest.mock import patch
        with patch("photos.os.link",side_effect=OSError("unsupported")):
            with self.assertRaises(OSError):
                self.scan().move([1])
        self.assertTrue(self.a.is_file() and self.b.is_file())
        self.assertEqual(history(self.root),[])

    def test_interrupted_batch(self):
        from unittest.mock import patch
        from photos import transfer
        c=self.root/"旅行"/"複製.png"
        shutil.copyfile(self.a,c)
        def fail_second(src,dst):
            if src==c:
                raise OSError("interrupted")
            transfer(src,dst)
        with patch("photos.transfer",side_effect=fail_second):
            with self.assertRaises(OSError):
                self.scan().move([1,2])
        self.assertTrue(self.a.exists() and c.exists())
        self.assertEqual(restore(self.root,history(self.root)[0][0]),1)
        self.assertTrue(self.b.exists())

    def test_http(self):
        with make_server(self.root) as server:
            threading.Thread(target=server.serve_forever,daemon=True).start()
            base="http://"+server.host
            def get(path):
                with urlopen(base+path,timeout=5) as f:
                    return f.read()
            def post(path,data,key=server.key):
                req=Request(base+path,data=json.dumps(data).encode(),headers={"Origin":base,"X-Key":key})
                with urlopen(req,timeout=5) as f:
                    f.read()
                for _ in range(100):
                    result=json.loads(get("/state"))
                    if not result["busy"]:
                        return result
                    time.sleep(.02)
                self.fail("timeout")
            try:
                self.assertIn(server.key.encode(),get("/"))
                with self.assertRaises(HTTPError) as cm:
                    post("/scan",{"level":"normal"},"bad")
                self.assertEqual(cm.exception.code,403)
                cm.exception.close()
                state=post("/scan",{"level":"normal"})
                self.assertTrue(get("/image/"+state["token"]+"/0/small").startswith(b"\xff\xd8"))
                saved=post("/move",dict(token=state["token"],ids=[1]))
                self.assertEqual(saved["count"],1)
                with self.assertRaises(HTTPError) as cm:
                    post("/move",dict(token=state["token"],ids=[1]))
                cm.exception.close()
                done=post("/restore",dict(token=saved["token"],batch=saved["batches"][0]["batch"]))
                self.assertEqual(done["count"],2)
            finally:
                server.shutdown()

if __name__=="__main__":
    unittest.main()
