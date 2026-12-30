"""小さい画像を多数用意して照合時の負荷を確認する。"""
import json
from pathlib import Path
import random
import resource
import statistics
import tempfile
import time

from PIL import Image
from test_scan import run

with tempfile.TemporaryDirectory(dir=".") as tmp:
    root = Path(tmp).absolute()
    rng = random.Random(9040)
    expected = set()
    for i in range(2048):
        im = Image.frombytes("RGB", (12, 8), rng.randbytes(288)).resize((180, 120))
        p = root / f"{i}.jpg"
        im.save(p, quality=90)
        if i % 64 == 0:
            q = root / f"{i}-small.jpg"
            im.resize((90, 60)).save(q, quality=75)
            expected.add(frozenset([str(p), str(q)]))
    elapsed = []
    previous = None
    for _ in range(5):
        start = time.perf_counter()
        result = run(root)
        elapsed.append(round(time.perf_counter() - start, 4))
        assert result.returncode == 0, result.stderr
        assert previous is None or previous == result.stdout
        previous = result.stdout
        report = json.loads(previous)
        assert not report["issues"] and not report["skipped"]
        assert report["unique"] == report["images"] == 2080
        found = {frozenset(pair["paths"]) for pair in report["similar"]}
        assert found == expected
    print(json.dumps(dict(seconds=elapsed, median=statistics.median(elapsed),
                          bytes=sum(p.stat().st_size for p in root.iterdir()),
                          peak_kib=resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss,
                          pairs=len(found))))
