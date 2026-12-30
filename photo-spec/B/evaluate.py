"""Generate only synthetic inputs and measure the scanner in a fresh process."""
import argparse
import json
import random
import resource
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from PIL import Image, ImageDraw, ImageEnhance

import photos


def scene(seed, size=(400, 300)):
    rng = random.Random(seed)
    w, h = size
    def color():
        return tuple(rng.randrange(20, 236) for _ in range(3))
    sky, ground = color(), color()
    image = Image.new("RGB", size)
    draw = ImageDraw.Draw(image)
    for y in range(h):
        draw.line((0, y, w, y), fill=tuple(int(a+(b-a)*y/h) for a,b in zip(sky, ground)))
    for _ in range(42):
        x, y = rng.randrange(w), rng.randrange(h)
        width, height = rng.randrange(5, w//3), rng.randrange(5, h//3)
        shape = rng.choice([draw.rectangle, draw.ellipse])
        shape((x-width//2, y-height//2, x+width//2, y+height//2), fill=color())
    return image


def variants(root, seed):
    im = scene(seed)
    prefix = root / str(seed)
    prefix.mkdir()
    im.save(prefix / "base.png")
    (prefix / "copy.png").write_bytes((prefix / "base.png").read_bytes())
    im.resize((100, 75)).save(prefix / "small.png")
    im.save(prefix / "lossy.jpg", quality=38)
    ImageEnhance.Brightness(im).enhance(1.18).save(prefix / "bright.png")
    im.crop((16, 12, 384, 288)).save(prefix / "crop.png")
    ImageDraw.Draw(im).rectangle((320, 261, 365, 275), fill="white")
    im.save(prefix / "edit.png")


def run(root):
    start = time.perf_counter()
    result = subprocess.run([sys.executable, "-B", photos.__file__, str(root)],
                            stdout=subprocess.PIPE, check=True)
    elapsed = time.perf_counter()-start
    records = [json.loads(line) for line in result.stdout.splitlines()]
    assert records[-1]["kind"] == "summary"
    print(json.dumps(dict(seconds=round(elapsed, 4),
                          children_peak_kib=resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss,
                          **records[-1])))
    return records


def accuracy(records, count):
    hits = dict.fromkeys(["small", "lossy", "bright", "crop", "edit"], 0)
    false = within = exact = 0
    for rec in records:
        if rec["kind"] == "exact":
            assert {Path(p).stem for p in rec["paths"]} == {"base", "copy"}
            assert len({Path(p).parent for p in rec["paths"]}) == 1
            exact += 1
        if rec["kind"] != "similar":
            continue
        a, b = Path(rec["left"][0]), Path(rec["right"][0])
        if a.parent != b.parent:
            false += 1
        else:
            within += 1
            if "base" in (a.stem, b.stem):
                hits[b.stem if a.stem == "base" else a.stem] += 1
    assert records[-1]["images"] == count*7 and records[-1]["contents"] == count*6
    print(json.dumps(dict(base_hits=hits, per_type=count, exact=exact,
                          within=within, positives=count*15,
                          false=false, negatives=count*(count-1)*18)))
    assert exact == count and min(hits.values()) >= count*0.9
    assert false <= count*(count-1)*18*0.001


def compare(groups):
    reference = None
    for block in [1, 256, 256, 1]*2:
        start = time.perf_counter()
        pairs = sorted(json.dumps(p, sort_keys=True) for p in photos.matches(groups, block))
        cost = time.perf_counter()-start
        if reference is None:
            reference = pairs
        assert pairs == reference
        print("block", block, "seconds", round(cost, 5), "pairs", len(pairs))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--bench", type=int, default=0, help="独立した合成画像の枚数")
    parser.add_argument("--large", action="store_true", help="4000×3000 JPEG で計測")
    parser.add_argument("--seed", type=int, default=1000)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(dir=".") as tmp:
        root = Path(tmp).absolute()
        if args.bench:
            for seed in range(args.bench):
                scene(seed, (4000, 3000) if args.large else (800, 600)).save(root / f"{seed}.jpg", quality=85)
            print("bytes", sum(p.stat().st_size for p in root.iterdir()))
            for _ in range(4):
                records = run(root)
                assert records[-1]["images"] == args.bench
        else:
            for seed in range(args.seed, args.seed+32):
                variants(root, seed)
            accuracy(run(root), 32)
            compare(photos.scan(str(root))[0])


if __name__ == "__main__":
    main()
