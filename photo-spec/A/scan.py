"""ローカルの静止画を読み取り、重複と類似候補を JSON で標準出力に返す。"""
import argparse
from collections import defaultdict
from dataclasses import dataclass
import hashlib
import io
import json
import math
import os
from pathlib import Path
import stat
import sys
import warnings

from PIL import Image, ImageChops, ImageOps, ImageStat

FORMATS = ("JPEG", "PNG", "WEBP", "BMP", "GIF", "TIFF")
EXTENSIONS = {".jpg", ".jpeg", ".jpe", ".jfif", ".png", ".webp", ".bmp",
              ".gif", ".tif", ".tiff", ".apng"}
MAX_BYTES = 128 * 1024**2
Image.MAX_IMAGE_PIXELS = 50_000_000
LIMITS = dict(hamming=31, mean_shift=42, residual=25, min_contrast=6)


@dataclass
class View:
    bits: int
    image: Image.Image
    means: list[float]
    contrast: float


@dataclass
class Group:
    paths: list[str]
    inodes: dict[tuple[int, int], int]
    size: int
    dimensions: tuple[int, int]
    views: tuple[View, ...]


def describe(image):
    small = image.resize((32, 32), Image.Resampling.LANCZOS)
    gray = small.convert("L").resize((16, 16))
    stats = ImageStat.Stat(gray)
    mean = stats.mean[0]
    bits = sum((v > mean) << ((i * 73) % 256) for i, v in enumerate(gray.tobytes()))
    return View(bits, small, ImageStat.Stat(small).mean, stats.stddev[0])


VIEWS = ("full", "center90", "rotate5", "rotate-5")


def tilted(thumb, ratio, degrees):
    angle = math.radians(degrees)
    a = math.cos(angle)
    b = -math.sin(angle) / ratio
    d = math.sin(angle) * ratio
    transform = (a, b, 80 * (1 - a - b), d, a, 80 * (1 - d - a))
    return thumb.transform(thumb.size, Image.Transform.AFFINE, transform,
                           resample=Image.Resampling.BILINEAR)


def decode(data):
    with warnings.catch_warnings():
        warnings.simplefilter("error", Image.DecompressionBombWarning)
        with Image.open(io.BytesIO(data), formats=FORMATS) as source:
            if getattr(source, "n_frames", 1) != 1:
                raise ValueError("multiple_frames")
            source.load()
            ImageOps.exif_transpose(source, in_place=True)
            image = source
            if "A" in image.getbands() or "transparency" in image.info:
                rgba = image.convert("RGBA")
                image = Image.new("RGB", rgba.size, "white")
                image.paste(rgba, mask=rgba.getchannel("A"))
            elif image.mode != "RGB":
                image = image.convert("RGB")
            thumb = image.resize((160, 160), Image.Resampling.LANCZOS, reducing_gap=2)
            ratio = image.width / image.height
            return image.size, (describe(thumb), describe(thumb.crop((8, 8, 152, 152))),
                                describe(tilted(thumb, ratio, 5)),
                                describe(tilted(thumb, ratio, -5)))


def open_root(root):
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open("/", flags)
    try:
        for part in root.parts[1:]:
            child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        return fd
    except OSError:
        os.close(fd)
        raise


def read_image(directory, name, info):
    if info.st_size > MAX_BYTES:
        raise ValueError("file_too_large")
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open(name, flags, dir_fd=directory), "rb") as f:
        def check():
            s = os.fstat(f.fileno())
            if (not os.path.samestat(info, s) or s.st_size != info.st_size
                    or s.st_ctime_ns != info.st_ctime_ns):
                raise ValueError("file_changed")
        check()
        data = f.read(info.st_size + 1)
        check()
        if len(data) != info.st_size:
            raise ValueError("short_read")
        return data


def walk(folder, fd, issues):
    try:
        names = sorted(os.listdir(fd))
    except OSError as error:
        issues.append(dict(path=str(folder), reason=type(error).__name__))
        return
    for name in names:
        path = folder / name
        try:
            info = os.stat(name, dir_fd=fd, follow_symlinks=False)
            if stat.S_ISDIR(info.st_mode):
                child = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
                try:
                    yield from walk(path, child, issues)
                finally:
                    os.close(child)
            else:
                yield fd, path, info
        except OSError as error:
            issues.append(dict(path=str(path), reason=type(error).__name__))


def scan(root, fd):
    groups = {}
    issues = []
    skipped = 0

    for directory, path, info in walk(root, fd, issues):
        try:
            if not stat.S_ISREG(info.st_mode) or path.suffix.lower() not in EXTENSIONS:
                skipped += 1
                continue
            data = read_image(directory, path.name, info)
            digest = hashlib.sha256(data).hexdigest()
            if digest not in groups:
                dimensions, views = decode(data)
                groups[digest] = Group([], {}, len(data), dimensions, views)
            group = groups[digest]
            group.paths.append(str(path))
            inode = (info.st_dev, info.st_ino)
            group.inodes[inode] = info.st_nlink
            del data
        except (MemoryError, RecursionError):
            raise
        except Exception as error:
            issues.append(dict(path=str(path), reason=type(error).__name__,
                               detail=str(error) if isinstance(error, ValueError) else None))
    return list(groups.items()), issues, skipped


def exact_groups(groups):
    for digest, group in groups:
        if len(group.paths) < 2:
            continue
        single = sum(n == 1 for n in group.inodes.values())
        copies = min(single, len(group.inodes) - 1)
        yield dict(sha256=digest, paths=group.paths, bytes=group.size,
                   pixels=group.dimensions, distinct_inodes=len(group.inodes),
                   potential_bytes=copies * group.size)


def compare(a, b):
    distance = (a.bits ^ b.bits).bit_count()
    if distance > LIMITS["hamming"]:
        return
    shifts = [abs(x - y) for x, y in zip(a.means, b.means)]
    if max(shifts) > LIMITS["mean_shift"]:
        return
    diff = ImageChops.difference(a.image, b.image)
    mse = sum(ImageStat.Stat(diff).sum2) / (32 * 32 * 3)
    residual = math.sqrt(max(0, mse - sum(v*v for v in shifts) / 3))
    if residual <= LIMITS["residual"]:
        return dict(hamming=distance, mean_shift=round(max(shifts), 3),
                    residual=round(residual, 3))


def blocks(bits):
    for i in range(16):
        yield i, bits & 65535
        bits >>= 16


def similar_groups(groups):
    full_index = defaultdict(list)
    all_index = defaultdict(list)
    masks = [0] + [1 << i for i in range(16)]
    for j, (_, current) in enumerate(groups):
        best = {}
        for right, view in enumerate(current.views):
            if view.contrast < LIMITS["min_contrast"]:
                continue
            candidates = set()
            index = full_index if right else all_index
            for k, block in blocks(view.bits):
                for mask in masks:
                    candidates.update(index.get((k, block ^ mask), ()))
            for i, left in candidates:
                previous = groups[i][1]
                score = compare(previous.views[left], view)
                if score is None:
                    continue
                rank = (score["residual"], score["hamming"], left, right)
                if i not in best or rank < best[i][0]:
                    best[i] = rank, dict(paths=[previous.paths[0], current.paths[0]],
                                         pixels=[previous.dimensions, current.dimensions],
                                         views=[VIEWS[left], VIEWS[right]], **score)
        for i in sorted(best):
            yield best[i][1]
        for left, view in enumerate(current.views):
            if view.contrast >= LIMITS["min_contrast"]:
                entry = (j, left)
                for key in blocks(view.bits):
                    all_index[key].append(entry)
                    if not left:
                        full_index[key].append(entry)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", help="対象ディレクトリ（再帰、リンク除外）")
    args = parser.parse_args()
    if not args.root:
        parser.error("空のパスは指定できません")
    root = Path(args.root).absolute()
    try:
        fd = open_root(root)
        try:
            groups, issues, skipped = scan(root, fd)
        finally:
            os.close(fd)
    except (OSError, RecursionError, MemoryError) as error:
        print(json.dumps(dict(error=str(error), root=str(root))))
        return 2
    exact = list(exact_groups(groups))
    report = dict(schema=1, root=str(root), limits=LIMITS, issues=issues,
                  skipped=skipped, images=sum(len(g.paths) for _, g in groups),
                  unique=len(groups), exact=exact,
                  potential_bytes=sum(g["potential_bytes"] for g in exact))
    sys.stdout.write(json.dumps(report)[:-1] + ', "similar":[')
    for i, pair in enumerate(similar_groups(groups)):
        if i:
            sys.stdout.write(",")
        sys.stdout.write(json.dumps(pair))
    print("]}")
    return 1 if issues else 0


if __name__ == "__main__":
    sys.exit(main())
