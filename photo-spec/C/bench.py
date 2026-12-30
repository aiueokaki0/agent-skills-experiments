"""Generate only synthetic inputs, exercise the CLI, and score all representative pairs."""
import argparse
from collections import Counter
import json
from pathlib import Path
import random
import resource
import subprocess
import sys
import tempfile
import time

import numpy as np
from PIL import Image, ImageDraw, ImageEnhance


def scene(seed):
    rng = random.Random(seed)
    def color():
        return tuple(rng.randrange(256) for _ in range(3))
    img = Image.new("RGB", (640, 480), color())
    draw = ImageDraw.Draw(img)
    for _ in range(45):
        x, y = rng.randrange(-50, 620), rng.randrange(-50, 460)
        shape = rng.choice([draw.rectangle, draw.ellipse])
        shape((x, y, x+rng.randrange(20, 220), y+rng.randrange(20, 180)), fill=color())
    noise = np.random.default_rng(seed).normal(0, 7, (480, 640, 1)).astype(np.int16)
    return Image.fromarray(np.clip(np.asarray(img) + noise, 0, 255).astype(np.uint8))


def make(root, n, seed, challenge, large):
    labels = {}
    for i in range(n):
        base = scene(seed+i)
        if large:
            base = base.resize((4000, 3000))
        folder = root / str(i)
        folder.mkdir()
        def save(tag, image, quality=90, identity=i):
            path = folder / (tag+".jpg")
            image.save(path, quality=quality)
            labels[str(path)] = (identity, tag)
        save("base", base)
        with Image.open(folder / "base.jpg") as img:
            save("small", img.resize((160, 120)))
            save("lossy", img, 35)
            save("bright", ImageEnhance.Brightness(img).enhance(1.13))
            def box(coords):
                return tuple(round(v * img.width / 640) for v in coords)
            save("crop", img.crop(box((0, 0, 600, 450) if challenge else (19, 14, 621, 466))))
            edit = img.copy()
            ImageDraw.Draw(edit).rectangle(box((460, 405, 610, 450)), fill="white")
            save("mark", edit)
            # A distinct subject occupying the middle of an otherwise shared scene.
            changed = img.copy()
            ImageDraw.Draw(changed).ellipse(box((288, 208, 352, 272) if challenge else (220, 140, 420, 340)), fill=(230, 55, 40))
            save("other", changed, identity=n+i)
        (folder / "copy.jpg").write_bytes((folder / "base.jpg").read_bytes())
    return labels


def run(n, seed, challenge, large):
    with tempfile.TemporaryDirectory(dir=".") as tmp:
        out = Path(tmp).resolve() / "report.jsonl"
        root = out.parent / "input"
        root.mkdir()
        labels = make(root, n, seed, challenge, large)
        start = time.perf_counter()
        subprocess.run([sys.executable, str(Path(__file__).with_name("photos.py")),
                        str(root), "--output", str(out)], check=True)
        elapsed = time.perf_counter()-start
        rss = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
        rows = [json.loads(line) for line in out.read_text().splitlines()]
        assert rows[-1]["kind"] == "summary" and rows[-1]["errors"] == 0
        exact = [r["paths"] for r in rows if r["kind"] == "exact"]
        assert len(exact) == n and all(
            a.endswith("/base.jpg") and b == str(Path(a).with_name("copy.jpg"))
            for a, b in exact)
        tp = fp = hard = 0
        hits = Counter()
        pairs = set()
        for r in rows:
            if r["kind"] != "similar":
                continue
            pair = frozenset(r["paths"])
            assert len(pair) == 2 and pair not in pairs
            pairs.add(pair)
            (a, x), (b, y) = map(labels.get, r["paths"])
            if a == b:
                tp += 1
                if "base" in (x, y):
                    hits[y if x == "base" else x] += 1
            else:
                fp += 1
                hard += int(a % n == b % n)
        print(json.dumps(dict(n=n, large=large, challenge=challenge, seed=seed, files=8*n, exact=len(exact),
              seconds=round(elapsed, 3), peak_KiB=rss, files_per_s=round(8*n/elapsed, 1),
              positives=15*n, negatives=7*n*(7*n-1)//2-15*n, tp=tp, fp=fp,
              hard_fp=hard, hard_total=6*n, base_hits=hits,
              precision=tp/max(tp+fp, 1), recall=tp/(15*n)), indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--n", type=int, default=100)
    parser.add_argument("--seed", type=int, default=5000)
    parser.add_argument("--challenge", action="store_true")
    parser.add_argument("--large", action="store_true")
    args = parser.parse_args()
    run(args.n, args.seed, args.challenge, args.large)
