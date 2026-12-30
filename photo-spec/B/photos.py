"""Offline still-image candidate report. Only stdout receives results."""
import argparse
import hashlib
import io
import json
import os
import stat
import sys
import warnings
from dataclasses import dataclass

import numpy as np
from PIL import Image, ImageOps

FORMATS = ("JPEG", "PNG", "WEBP", "BMP", "GIF", "TIFF")
EXTENSIONS = (".jpg", ".jpeg", ".jpe", ".jfif", ".png", ".webp", ".bmp", ".gif", ".tif", ".tiff")
MAX_BYTES = 128 * 1024**2
MAX_PIXELS = 50_000_000
MIN_CORR = 0.94
MAX_COLOR = 25
MAX_BRIGHTNESS = 60
MAX_RATIO = 1.12
MIN_STD = 4
BOXES = ((0, 0, 96, 96), (4, 4, 92, 92), (0, 0, 91, 91),
         (5, 0, 96, 91), (0, 5, 91, 96), (5, 5, 96, 96))


@dataclass
class Entry:
    path: str
    info: os.stat_result


def stamp(info):
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def read_file(path, expected):
    if os.path.realpath(path) != path:
        raise OSError("link")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        if stamp(os.fstat(fd)) != stamp(expected):
            raise OSError("changed")
        data = stream.read(expected.st_size + 1)
        if len(data) != expected.st_size or stamp(os.fstat(fd)) != stamp(expected):
            raise OSError("changed")
        return data


def describe(data):
    with warnings.catch_warnings():
        warnings.simplefilter("error", Image.DecompressionBombWarning)
        with Image.open(io.BytesIO(data), formats=FORMATS) as image:
            if image.width * image.height > MAX_PIXELS:
                raise ValueError("pixel_limit")
            if getattr(image, "n_frames", 1) != 1:
                raise ValueError("multiple_frames")
            image.load()
            ImageOps.exif_transpose(image, in_place=True)
            if image.has_transparency_data:
                rgba = image.convert("RGBA")
                rgb = Image.new("RGB", image.size, "white")
                rgb.paste(rgba, mask=rgba.getchannel("A"))
            else:
                rgb = image if image.mode == "RGB" else image.convert("RGB")
            small = rgb.resize((96, 96), Image.Resampling.LANCZOS, reducing_gap=3)
            return image.size, features(small)


def features(small):
    views = []
    for box in BOXES:
        tile = small.crop(box).resize(
            (16, 16), Image.Resampling.LANCZOS)
        gray = np.asarray(tile.convert("L"), dtype=np.float32).ravel()
        color = np.asarray(tile.resize((4, 4), Image.Resampling.BOX), dtype=np.float32)
        centered = gray - gray.mean()
        std = float(gray.std())
        views.append((centered / max(16 * std, 1), color, std))
    return views


def matches(groups, block=256):
    # Bound temporary matrices by block size. No transitive grouping.
    valid = [g for g in groups if g["visual"]]
    if len(valid) < 2:
        return
    vectors = np.array([[v[0] for v in g["features"]] for g in valid])
    ratios = np.array([g["width"] / g["height"] for g in valid])
    n = len(valid)
    alignments = [(0, 0)]
    for index in range(1, len(BOXES)):
        alignments.extend([(index, 0), (0, index)])
    for a in range(0, n, block):
        for b in range(a, n, block):
            left = vectors[a:a+block]
            right = vectors[b:b+block]
            scores = {}
            for x, y in alignments:
                corr = np.einsum("ik,jk->ij", left[:, x], right[:, y])
                for u, v in zip(*np.nonzero(corr >= MIN_CORR)):
                    i, j = a + int(u), b + int(v)
                    if i >= j or max(ratios[i], ratios[j]) > MAX_RATIO * min(ratios[i], ratios[j]):
                        continue
                    _, c1, s1 = valid[i]["features"][x]
                    _, c2, s2 = valid[j]["features"][y]
                    if min(s1, s2) < MIN_STD:
                        continue
                    delta = c1 - c2
                    brightness = float(delta.mean())
                    error = float(np.abs(delta - brightness).mean())
                    if abs(brightness) > MAX_BRIGHTNESS or error > MAX_COLOR:
                        continue
                    score = float(corr[u, v])
                    if (i, j) not in scores or score > scores[i, j][0]:
                        scores[i, j] = score, error, brightness, x, y
            for (i, j), (score, error, brightness, x, y) in sorted(scores.items()):
                first, second = valid[i], valid[j]
                yield dict(kind="similar", left=first["paths"], right=second["paths"],
                           correlation=round(min(score, 1), 6), color_error=round(error, 3),
                           brightness_delta=round(brightness, 3), boxes_96=[BOXES[x], BOXES[y]])


def scan(root):
    issues = []
    buckets = {}
    identities = {}
    ignored = 0

    def issue(path, reason):
        issues.append(dict(kind="issue", path=path, reason=reason))

    def walk_error(exc):
        issue(exc.filename or root, "directory_error")

    for directory, dirs, files in os.walk(root, onerror=walk_error, followlinks=False):
        dirs.sort()
        for name in dirs.copy():
            path = os.path.join(directory, name)
            if os.path.islink(path):
                dirs.remove(name)
                issue(path, "symlink")
        for name in sorted(files):
            path = os.path.join(directory, name)
            if not name.lower().endswith(EXTENSIONS):
                ignored += 1
                continue
            try:
                info = os.lstat(path)
                if not stat.S_ISREG(info.st_mode):
                    issue(path, "symlink" if stat.S_ISLNK(info.st_mode) else "nonregular")
                    continue
                if info.st_size > MAX_BYTES:
                    issue(path, "file_limit")
                    continue
                key = stamp(info)
                group = identities.get(key)
                if group is None:
                    data = read_file(path, info)
                    digest = hashlib.sha256(data).hexdigest()
                    bucket = buckets.setdefault(digest, [])
                    for candidate in bucket:
                        ref = candidate["entries"][0]
                        if data == read_file(ref.path, ref.info):
                            group = candidate
                            break
                    if group is None:
                        try:
                            (w, h), views = describe(data)
                        except Exception as exc:
                            reason = str(exc) if str(exc) in ("multiple_frames", "pixel_limit") else "decode_error"
                            issue(path, reason)
                            continue
                        group = dict(entries=[], width=w, height=h, features=views,
                                     visual=views[0][2] >= MIN_STD)
                        bucket.append(group)
                    identities[key] = group
                    del data
                group["entries"].append(Entry(path, info))
            except OSError:
                issue(path, "read_error_or_changed")

    groups = []
    for digest, bucket in buckets.items():
        for group in bucket:
            members = []
            for entry in group.pop("entries"):
                try:
                    if (os.path.realpath(entry.path) == entry.path and
                            stamp(os.lstat(entry.path)) == stamp(entry.info)):
                        members.append(entry)
                        continue
                except OSError:
                    pass
                issue(entry.path, "changed")
            if not members:
                continue
            group["paths"] = [e.path for e in members]
            group["sha256"] = digest
            group["bytes"] = members[0].info.st_size
            inodes = {}
            for entry in members:
                inodes.setdefault((entry.info.st_dev, entry.info.st_ino), []).append(entry)
            group["physical_files"] = len(inodes)
            group["hardlinks"] = [[e.path for e in links] for links in inodes.values()
                                  if links[0].info.st_nlink > 1]
            group["potential_bytes"] = sum(links[0].info.st_nlink == 1
                                           for links in inodes.values()) * group["bytes"]
            group["potential_bytes"] = min(group["potential_bytes"],
                                           (len(inodes)-1) * group["bytes"])
            groups.append(group)
    return groups, issues, ignored


def report(root):
    groups, issues, ignored = scan(root)
    for issue in issues:
        yield issue
    for group in groups:
        kind = "exact" if group["physical_files"] > 1 else (
            "alias" if len(group["paths"]) > 1 else "single")
        yield dict(kind=kind, **{k: v for k, v in group.items() if k != "features"})
    count = 0
    for pair in matches(groups):
        count += 1
        yield pair
    yield dict(kind="summary", schema=1, review_only=True, images=sum(len(g["paths"]) for g in groups),
               contents=len(groups), exact_groups=sum(g["physical_files"] > 1 for g in groups),
               potential_bytes=sum(g["potential_bytes"] for g in groups), similar_pairs=count,
               low_detail=sum(not g["visual"] for g in groups), ignored_extensions=ignored,
               issues=len(issues))


def main():
    parser = argparse.ArgumentParser(description="写真の確認候補を JSON Lines で標準出力します")
    parser.add_argument("directory", help="静止画のあるディレクトリ")
    supplied = parser.parse_args().directory
    root = os.path.abspath(supplied)
    if (not supplied or os.path.realpath(supplied) != root or
            os.path.realpath(root) != root or not os.path.isdir(root)):
        parser.error("実ディレクトリを指定してください（シンボリックリンク不可）")
    for record in report(root):
        print(json.dumps(record, ensure_ascii=True, allow_nan=False))
    return 1 if record["issues"] or not record["images"] else 0


if __name__ == "__main__":
    sys.exit(main())
