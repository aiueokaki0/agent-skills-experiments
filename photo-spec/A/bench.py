"""合成データで公開 CLI の検出結果と実行時間を測る。"""
from collections import Counter
from itertools import combinations
import json
from pathlib import Path
import random
import resource
import shutil
import statistics
import tempfile
import time

from PIL import Image, ImageDraw, ImageEnhance
from test_scan import run


def build(root, count):
    for i in range(count):
        rng = random.Random(871300 + 100 * count + i // 2)
        im = Image.new("RGB", (960, 640), (85, 150, 205))
        d = ImageDraw.Draw(im)
        d.rectangle((0, 380, 960, 640), fill=(60, 115, 45))
        for _ in range(36):
            x, y = rng.randrange(910), rng.randrange(590)
            box = (x, y, x + rng.randint(32, 270), y + rng.randint(32, 200))
            rng.choice([d.ellipse, d.rectangle])(box, fill=rng.randrange(1 << 24))
        if i % 2:
            x = rng.randrange(100, 650)
            d.rectangle((x, 160, x+200, 440), fill="ivory")
        base = root / f"{i}-base.jpg"
        im.save(base, quality=94)
        shutil.copyfile(base, root / f"{i}-copy.jpg")
        with Image.open(base) as source:
            variants = dict(small=source.resize((240, 160)), jpeg=source,
                            light=ImageEnhance.Brightness(source).enhance(1.14),
                            crop=source.crop((48, 32, 912, 608)),
                            mark=source.copy(), rotate=source.rotate((-7, 4, 6, -3)[i % 4]))
            ImageDraw.Draw(variants["mark"]).rectangle((700, 565, 935, 620), "white")
            for kind, image in variants.items():
                image.save(root / f"{i}-{kind}.jpg", quality=35 if kind == "jpeg" else 85)


def evaluate(report, count):
    assert report["images"] == 8 * count and report["unique"] == 7 * count
    assert not report["issues"] and report["skipped"] == 0
    expected = [{f"{i}-base", f"{i}-copy"} for i in range(count)]
    assert sorted(sorted(Path(p).stem for p in g["paths"]) for g in report["exact"]) == sorted(
        sorted(g) for g in expected)
    hits = Counter()
    tp = fp = hard = 0
    seen = set()
    for pair in report["similar"]:
        key = frozenset(pair["paths"])
        assert len(key) == 2 and key not in seen
        seen.add(key)
        (i, a), (j, b) = [Path(p).stem.split("-") for p in pair["paths"]]
        if i == j:
            tp += 1
            if a == "base":
                hits[b] += 1
        else:
            fp += 1
            hard += int(int(i)//2 == int(j)//2)
    positives = count * len(list(combinations(range(7), 2)))
    return dict(tp=tp, fp=fp, hard_fp=hard, fn=positives-tp,
                negatives=(count*(count-1)//2)*49, base_hits=hits,
                precision=tp/(tp+fp), recall=tp/positives)


def benchmark(count):
    with tempfile.TemporaryDirectory(dir=".") as tmp:
        root = Path(tmp).absolute() / "generated"
        root.mkdir()
        build(root, count)
        times = []
        cpu = []
        previous = None
        for _ in range(5):
            before = resource.getrusage(resource.RUSAGE_CHILDREN)
            start = time.perf_counter()
            result = run(root)
            times.append(round(time.perf_counter()-start, 4))
            after = resource.getrusage(resource.RUSAGE_CHILDREN)
            cpu.append(round(after.ru_utime + after.ru_stime - before.ru_utime - before.ru_stime, 4))
            assert result.returncode == 0, result.stderr
            if previous is not None:
                assert result.stdout == previous
            previous = result.stdout
            scores = evaluate(json.loads(result.stdout), count)
        print(json.dumps(dict(originals=count, bytes=sum(p.stat().st_size for p in root.iterdir()),
                              seconds=times, median=statistics.median(times), cpu_seconds=cpu,
                              peak_kib=after.ru_maxrss, **scores)), flush=True)
        if count == 64:
            import pstats
            profiled = run(root, profile=True)
            assert profiled.stdout == previous and profiled.returncode == 0, profiled.stderr
            pstats.Stats(str(root.parent / "scan.prof")).strip_dirs().sort_stats("time").print_stats(10)


if __name__ == "__main__":
    for n in (16, 64):
        benchmark(n)
