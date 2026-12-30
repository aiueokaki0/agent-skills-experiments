"""合成写真のみでスキャンと候補探索を測定する。"""
from pathlib import Path
from random import Random
from tempfile import TemporaryDirectory
from time import perf_counter
import json
import platform
from PIL import Image, ImageDraw, __version__
import photos


def slow(rows, limit):
    groups = []
    for r in rows:
        j = min((i for i,g in enumerate(groups) if photos.matches(g[0], r, limit)),
                key=lambda i: ((groups[i][0]["bits"]^r["bits"]).bit_count(),i), default=None)
        if j is None:
            groups.append([r])
        else:
            groups[j].append(r)
    return [g for g in groups if len(g)>1]


def compare():
    rng = Random(520)
    rows = []
    for i in range(3000):
        bits = rng.getrandbits(64) if i%5!=4 else rows[-1]["bits"]^15
        rows.append(dict(bits=bits,sha=str(i),path=f"{i:04}",color=bytes(192),
                         w=640,h=480,stamp=[0,0,125,0]))
    reference = None
    for method in (slow,photos.group,photos.group,slow)*2:
        start = perf_counter()
        result = method(rows,6)
        elapsed = perf_counter()-start
        ids = [[r["path"] for r in g] for g in result]
        if reference is None:
            reference = ids
        assert ids==reference and len(ids)==600
        print(method.__name__,len(ids),round(elapsed,4))


def scan():
    rng = Random(789)
    with TemporaryDirectory(dir=".") as folder:
        root = Path(folder)/"pictures"
        root.mkdir()
        for i in range(400):
            im = Image.new("RGB",(1024,768),(120,130,140))
            d = ImageDraw.Draw(im)
            for _ in range(60):
                x,y = rng.randrange(960),rng.randrange(700)
                d.rectangle((x,y,x+60,y+60),fill=tuple(rng.randbytes(3)))
            im.save(root/f"{i}.jpg",quality=90)
            im.resize((512,384)).save(root/f"{i}-small.jpg",quality=70)
            (root/f"{i}-copy.jpg").write_bytes((root/f"{i}.jpg").read_bytes())
        for i in range(2):
            out = Path(folder)/str(i)
            start = perf_counter()
            photos.scan(root,out,6,lambda s:None)
            elapsed = perf_counter()-start
            data = json.loads((out/"review.html").read_text().split('type="application/json">')[1].split('</script>')[0])
            groups = data["groups"]
            assert data["count"]==1200 and not data["errors"]
            assert sum(r["copy"] for g in groups for r in g)==400
            correct = sum(len({r["path"].split(".")[0].split("-")[0] for r in g})==1 for g in groups)
            print(round(elapsed,3),"seconds",correct,"pure groups",sum(len(g)==3 for g in groups),"triples",
                  sum(f.stat().st_size for f in out.rglob("*") if f.is_file()),"bytes")


if __name__=="__main__":
    print(platform.python_version(), __version__)
    compare()
    scan()
