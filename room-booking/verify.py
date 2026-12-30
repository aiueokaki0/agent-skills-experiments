"""公開した各版を一時領域で実行し、確定時の試験数と照合する。"""
import csv
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parent


def verify(row):
    case = row["ID"] + "/v" + row["版"]
    with tempfile.TemporaryDirectory() as tmp:
        app = shutil.copytree(ROOT / case, Path(tmp) / "app",
                              ignore=shutil.ignore_patterns("*.sqlite*", "__pycache__"))
        result = subprocess.run(
            [sys.executable, "-E", "-s", "-B", "-m", "unittest", "discover"],
            cwd=app, env={"HOME": tmp, "TMPDIR": tmp, "PATH": os.defpath},
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=120,
        )
        count = re.search(r"^Ran (\d+) tests? in ", result.stdout, re.M)
        if (result.returncode or not count or count[1] != row["成功数"]
                or not result.stdout.rstrip().endswith("\nOK")):
            raise SystemExit(case + "\n" + result.stdout)
        print(case, count[1], "OK", flush=True)


if __name__ == "__main__":
    with (ROOT / "changes.csv").open(encoding="utf-8", newline="") as data:
        rows = list(csv.DictReader(data))
    if [(r["ID"], r["版"]) for r in rows] != [(c, v) for c in "ABC" for v in "1234"]:
        raise SystemExit("変更量の行を確認してください")
    for row in rows:
        verify(row)
