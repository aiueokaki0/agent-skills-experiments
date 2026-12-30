"""Local, review-only image comparison for Linux."""
import argparse
import hashlib
import json
import os
import stat
import sys
import warnings
from collections import Counter, defaultdict
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

os.environ["OPENBLAS_NUM_THREADS"] = "1"
import numpy as np
from PIL import Image, ImageOps

FORMATS = ("JPEG", "PNG", "WEBP", "BMP", "GIF", "TIFF")
EXTENSIONS = set(".jpg .jpeg .jpe .png .webp .bmp .gif .tif .tiff".split())
FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
BLOCK = 1024 * 1024
LIMITS = dict(min_aspect_ratio=0.90, min_std=6, min_correlation=0.72,
              max_rgb_mae=23, max_centered_mae=16, max_inner_delta=48)


@dataclass
class Photo:
    path: str
    stamp: tuple
    digest: str
    size: tuple
    pixels: np.ndarray

    def info(self):
        return dict(path=self.path, bytes=self.stamp[2], width=self.size[0],
                    height=self.size[1], sha256=self.digest)


def stamp(s):
    return s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns, s.st_nlink


@contextmanager
def reader(path, expected):
    # Reopen every component without following symlinks, including on rechecks.
    parent = os.open("/", FLAGS | os.O_DIRECTORY)
    try:
        parts = Path(path).parts
        for part in parts[1:-1]:
            child = os.open(part, FLAGS | os.O_DIRECTORY, dir_fd=parent)
            os.close(parent)
            parent = child
        fd = os.open(parts[-1], FLAGS, dir_fd=parent)
    finally:
        os.close(parent)
    with os.fdopen(fd, "rb") as f:
        if stamp(os.fstat(fd)) != expected:
            raise OSError("changed")
        yield f
        if stamp(os.fstat(fd)) != expected or stamp(os.lstat(path)) != expected:
            raise OSError("changed")


def load_photo(path, expected):
    with reader(path, expected) as f, warnings.catch_warnings():
        warnings.simplefilter("error", Image.DecompressionBombWarning)
        h = hashlib.sha256()
        while chunk := f.read(BLOCK):
            h.update(chunk)
        f.seek(0)
        with Image.open(f, formats=FORMATS) as im:
            if getattr(im, "n_frames", 1) != 1:
                raise ValueError("multiple_frames")
            im.load()
            view = ImageOps.exif_transpose(im)
            size = view.size
            if "A" in view.getbands() or "transparency" in view.info:
                rgba = view.convert("RGBA")
                view = Image.new("RGB", size, "white")
                view.paste(rgba, mask=rgba.getchannel("A"))
            pixels = np.array(view.convert("RGB").resize((24, 24), Image.Resampling.LANCZOS),
                              dtype=np.float32)
    return Photo(path, expected, h.hexdigest(), size, pixels)


def equal_bytes(a, b):
    with reader(a.path, a.stamp) as left, reader(b.path, b.stamp) as right:
        while True:
            chunk = left.read(BLOCK)
            if chunk != right.read(BLOCK):
                return False
            if not chunk:
                return True


def alignments(a, b, detailed):
    yield "full", a, b
    if not detailed:
        return
    # Margins are fractions in the normalized thumbnail coordinate system.
    boxes = [(0.03, 0.03, 0.94), (0.06, 0.06, 0.88)]
    boxes.extend((x, y, 0.94) for x in (0, 0.06) for y in (0, 0.06))
    for x, y, label in [(a, b, "first"), (b, a, "second")]:
        source = Image.fromarray(x.astype(np.uint8))
        for left, top, scale in boxes:
            box = (left*24, top*24, (left+scale)*24, (top+scale)*24)
            crop = source.resize((24, 24), Image.Resampling.BICUBIC, box=box)
            yield [label, left, top, scale], np.asarray(crop), y


def compare(a, b, detailed):
    best = None
    for label, x, y in alignments(a, b, detailed):
        diff = x - y
        raw = float(np.abs(diff).mean())
        if raw > LIMITS["max_rgb_mae"]:
            continue
        residual = np.abs(diff - diff.mean(axis=(0, 1)))
        centered = float(residual.mean())
        if centered > LIMITS["max_centered_mae"]:
            continue
        # A local subject change can be small in the global average.
        patch = residual[4:20, 4:20].mean(axis=2)
        inner = float((patch[1:, 1:] + patch[1:, :-1] +
                       patch[:-1, 1:] + patch[:-1, :-1]).max() / 4)
        if inner <= LIMITS["max_inner_delta"] and (best is None or centered < best["centered_mae"]):
            best = dict(view=label, rgb_mae=raw, centered_mae=centered, inner_delta=inner)
        if best and centered < 5:
            break
    return best


def similar(photos):
    if len(photos) < 2:
        return
    # Compare coarse spatial structure in bounded batches, then check RGB.
    coarse = np.stack([p.pixels.reshape(8, 3, 8, 3, 3).mean(axis=(1, 3))
                       for p in photos])
    gray = (coarse @ np.array([.299, .587, .114], np.float32)).reshape(-1, 64)
    gray -= gray.mean(axis=1, keepdims=True)
    std = gray.std(axis=1)
    gray /= np.maximum(std[:, None] * 8, 1e-6)
    aspect = np.array([p.size[0] / p.size[1] for p in photos])
    for start in range(0, len(photos), 128):
        end = min(start + 128, len(photos))
        corr = gray[start:end] @ gray[:end].T
        for i in range(start, end):
            row = corr[i-start, :i]
            ratio = aspect[:i] / aspect[i]
            ratio = np.minimum(ratio, 1 / ratio)
            valid = ratio >= LIMITS["min_aspect_ratio"]
            detailed = np.minimum(std[:i], std[i]) >= LIMITS["min_std"]
            for j in np.flatnonzero(valid & ((row >= LIMITS["min_correlation"]) | ~detailed)):
                a, b = photos[j], photos[i]
                if not detailed[j] and not np.array_equal(a.pixels, b.pixels):
                    continue
                score = compare(a.pixels, b.pixels, detailed[j])
                if score:
                    yield dict(kind="similar", paths=[a.path, b.path],
                               reason="structure_color" if detailed[j] else "same_thumbnail",
                               correlation=float(np.clip(row[j], -1, 1)) if detailed[j] else None,
                               aspect_ratio=float(ratio[j]), **score)


def scan(root, output):
    counts = Counter()
    seen = {}
    groups = defaultdict(list)

    def emit(kind, **fields):
        counts[kind] += 1
        print(json.dumps(dict(kind=kind, **fields), allow_nan=False), file=output)

    def visit(directory, fd):
        try:
            names = sorted(os.listdir(fd))
        except OSError:
            emit("error", path=directory, reason="directory")
            return
        for name in names:
            path = os.path.join(directory, name)
            try:
                s = os.stat(name, dir_fd=fd, follow_symlinks=False)
                if stat.S_ISDIR(s.st_mode):
                    child = os.open(name, FLAGS | os.O_DIRECTORY, dir_fd=fd)
                    try:
                        visit(path, child)
                    finally:
                        os.close(child)
                    continue
                if not stat.S_ISREG(s.st_mode):
                    emit("skip", path=path, reason="link_or_special")
                    continue
                if Path(name).suffix.lower() not in EXTENSIONS:
                    emit("skip", path=path, reason="extension")
                    continue
                key = stamp(s)[:2]
                if key in seen:
                    emit("alias", path=path, original=seen[key])
                    continue
                photo = load_photo(path, stamp(s))
            except Exception as exc:
                emit("error", path=path, reason="read_decode_or_change",
                     detail=type(exc).__name__)
                continue
            seen[key] = path
            groups[(s.st_size, photo.digest)].append(photo)
            emit("photo", **photo.info(), links=s.st_nlink)

    fd = os.open(root, FLAGS | os.O_DIRECTORY)
    try:
        emit("header", version=1, root=root, review_only=True, limits=LIMITS)
        visit(root, fd)
    finally:
        os.close(fd)
    representatives = []
    estimate = 0
    for members in groups.values():
        first = members[0]
        representatives.append(first)
        identical = [first]
        for other in members[1:]:
            try:
                match = equal_bytes(first, other)
            except OSError:
                match = False
            if match:
                identical.append(other)
            else:
                emit("error", path=other.path, reference=first.path, reason="unconfirmed")
        if len(identical) > 1:
            savings = (len(identical)-1) * first.stamp[2] if all(
                p.stamp[-1] == 1 for p in identical) else 0
            estimate += savings
            emit("exact", paths=[p.path for p in identical], reason="byte_equal",
                 logical_extra_bytes=savings)
    for pair in similar(representatives):
        emit(**pair)
    emit("summary", counts=dict(counts), logical_extra_bytes=estimate,
         errors=counts["error"])
    return 2 if counts["error"] else 0


def main():
    parser = argparse.ArgumentParser(description="写真の確認用 JSON Lines を新規作成")
    parser.add_argument("root", type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    root = args.root.absolute()
    dest = args.output.absolute()
    try:
        if root.resolve(strict=True) != root or not root.is_dir():
            parser.error("入力はリンクや .. を含まないディレクトリを指定してください")
        if dest.resolve().is_relative_to(root):
            parser.error("出力先は入力の外に指定してください")
        fd = os.open(dest, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf8") as output:
            return scan(str(root), output)
    except (OSError, RuntimeError) as exc:
        print(f"処理失敗 ({type(exc).__name__})。出力先・権限・入力を確認してください。", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
