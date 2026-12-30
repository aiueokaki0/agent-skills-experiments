"""Probe ambiguous edits separately from the fixed acceptance set."""
import argparse
from pathlib import Path
from tempfile import TemporaryDirectory

from PIL import Image, ImageDraw

from evaluate import run, scene


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--seed", type=int, default=5000)
    args = parser.parse_args()
    found = {}
    with TemporaryDirectory(dir=".") as tmp:
        root = Path(tmp).absolute()
        for i in range(32):
            directory = root / str(i)
            directory.mkdir()
            im = scene(args.seed+i)
            im.save(directory / "base.png")
            label = im.copy()
            ImageDraw.Draw(label).text((18, 28), "B", fill="white")
            x, y = 20*(i%2), 15*((i//2)%2)
            for key, variant in {
                "small_label": label,
                "rotate2": im.rotate(2, Image.Resampling.BICUBIC),
                "off_center": im.crop((x, y, x+380, y+285)),
                "heavy_crop": im.crop((60, 45, 340, 255)),
                "grayscale": im.convert("L"),
                "mirror": im.transpose(Image.Transpose.FLIP_LEFT_RIGHT),
            }.items():
                found.setdefault(key, 0)
                variant.save(directory / f"{key}.png")
        records = run(root)
        for row in records:
            if row["kind"] != "similar":
                continue
            a, b = Path(row["left"][0]), Path(row["right"][0])
            if a.parent == b.parent and "base" in (a.stem, b.stem):
                found[b.stem if a.stem == "base" else a.stem] += 1
    print("out of 32", found)


if __name__ == "__main__":
    main()
