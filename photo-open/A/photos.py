"""写真の解析と保留箱の操作。"""
from __future__ import annotations

import hashlib
import json
import math
import os
import secrets
import stat
import warnings
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from threading import Event

from PIL import Image, ImageOps

try:
    from pillow_heif import register_heif_opener
except ImportError:
    pass
else:
    register_heif_opener()

warnings.simplefilter("error", Image.DecompressionBombWarning)
EXTENSIONS = set("jpg jpeg jpe jfif png webp bmp gif tif tiff avif heic heif dng cr2 cr3 nef arw raf orf rw2".split())
HOLD = ".hitokoma-hold"
LIMITS = {"strict": (4, 11), "normal": (9, 19), "wide": (14, 28)}


def stamp(s):
    return s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def picture(path, edge):
    with Image.open(path) as im:
        if getattr(im, "is_animated", False):
            raise ValueError("複数フレーム")
        size = im.size
        if im.getexif().get(274) in (5, 6, 7, 8):
            size = size[::-1]
        im.draft("RGB", (edge, edge))
        im.thumbnail((edge, edge), Image.Resampling.LANCZOS)
        image = ImageOps.exif_transpose(im)
        if "A" in image.getbands() or "transparency" in image.info:
            bg = Image.new("RGB", image.size, "white")
            rgba = image.convert("RGBA")
            bg.paste(rgba, mask=rgba.getchannel("A"))
            image = bg
        return size, image.convert("RGB")


def signature(image):
    gray = image.convert("L").resize((9, 8), Image.Resampling.LANCZOS).tobytes()
    bits = 0
    for i in range(72):
        if i % 9:
            bits = bits * 2 + (gray[i] > gray[i-1] + 2)
    return bits, image.resize((8, 8), Image.Resampling.LANCZOS).tobytes()


@dataclass
class Photo:
    name: str
    version: tuple
    sha: str
    size: tuple = ()
    sig: tuple = ()

    def public(self, i, duplicate):
        return dict(id=i, name=self.name, bytes=self.version[2], size=self.size,
                    duplicate=duplicate, date=datetime.fromtimestamp(self.version[3]/1e9).strftime("%Y/%m/%d"))


class Index:
    """同一内容をまとめ、代表写真と直接似ている写真だけを同じ組にする。"""
    def __init__(self, root):
        self.root = root
        self.photos = []
        self.groups = []
        self.errors = []
        self.hidden = self.links = self.unsupported = self.other = 0
        self.token = secrets.token_hex(12)

    def scan(self, level="normal", progress=lambda *args: None, stop=None):
        stop = stop or Event()
        contents = defaultdict(list)
        def failed(err):
            self.errors.append(str(err))
        for parent, dirs, files in os.walk(self.root, onerror=failed):
            base = Path(parent)
            valid = []
            for d in sorted(dirs):
                if d.startswith(".") or d.lower().endswith((".photoslibrary", ".photolibrary")) or (base/d).is_symlink() or getattr(base/d, "is_junction", lambda: False)():
                    self.hidden += 1
                else:
                    valid.append(d)
            dirs[:] = valid
            for file in sorted(files):
                if stop.is_set():
                    return
                path = base/file
                if file.startswith(".") or path.suffix.lower()[1:] not in EXTENSIONS:
                    self.other += 1
                    continue
                name = str(path.relative_to(self.root))
                try:
                    s = path.lstat()
                    if not stat.S_ISREG(s.st_mode) or s.st_nlink != 1:
                        self.links += 1
                        continue
                    sha = digest(path)
                    p = Photo(name, stamp(s), sha)
                    if sha in contents:
                        p.size = self.photos[contents[sha][0]].size
                    else:
                        try:
                            p.size, image = picture(path, 256)
                            p.sig = signature(image)
                        except Exception as exc:
                            p.size = ()
                            self.errors.append(f"{name} — 画像を展開できません ({type(exc).__name__})")
                    if stamp(path.lstat()) != p.version:
                        raise ValueError("解析中に変更されました")
                    if not p.size:
                        self.unsupported += 1
                    contents[sha].append(len(self.photos))
                    self.photos.append(p)
                except (OSError, ValueError) as e:
                    self.errors.append(f"{name} — {e}")
                progress("写真を解析中", len(self.photos))
        progress("似た写真を比較中", len(self.photos))
        distance, color = LIMITS[level]
        # 大きい画像を基準にし、平均輝度の近い候補から比較する。
        def rank(ids):
            p = self.photos[ids[0]]
            return -math.prod(p.size or (0,)), -p.version[2], p.name
        buckets = defaultdict(list)
        groups = {}
        for ids in sorted(contents.values(), key=rank):
            if stop.is_set():
                return
            i = ids[0]
            p = self.photos[i]
            anchor = i
            if p.sig:
                h, rgb = p.sig
                mean = sum(rgb)//len(rgb)
                ratio = math.log(p.size[0]/p.size[1])
                # 平均色差の上限から外れる組は除外する。
                key = (mean//color, math.floor(ratio/.08))
                best = float("inf")
                for a in range(key[0]-1, key[0]+2):
                    for b in range(key[1]-1, key[1]+2):
                        for j, r, avg in buckets[a,b]:
                            if abs(mean-avg)>color or abs(ratio-r)>.08:
                                continue
                            h2, rgb2 = self.photos[j].sig
                            diff = (h ^ h2).bit_count()
                            if diff > distance:
                                continue
                            delta = sum(abs(x-y) for x,y in zip(rgb, rgb2))/len(rgb)
                            if delta <= color and delta + diff < best:
                                best, anchor = delta + diff, j
                if anchor == i:
                    buckets[key].append((i, ratio, mean))
            groups.setdefault(anchor, []).append(ids)
        self.groups = sorted((g for g in groups.values() if len(g)>1 or len(g[0])>1),
                             key=lambda g: -sum(self.photos[i].version[2] for ids in g for i in ids if i != g[0][0]))

    def public(self):
        groups = []
        for group in self.groups:
            groups.append([[self.photos[i].public(i, k>0) for k,i in enumerate(ids)] for ids in group])
        return dict(token=self.token, groups=groups, count=len(self.photos),
                    total=sum(p.version[2] for p in self.photos), errors=self.errors[:100],
                    errorCount=len(self.errors), links=self.links, hidden=self.hidden,
                    unsupported=self.unsupported, other=self.other)

    def checked(self, i, verify=True):
        p = self.photos[i]
        path = safe(self.root, p.name)
        s = path.lstat()
        if s.st_nlink != 1 or stamp(s)!=p.version or (verify and digest(path)!=p.sha):
            raise ValueError(f"写真が変更されています。再解析してください — {p.name}")
        return path

    def move(self, selected):
        ids = set(selected)
        if not ids or any(type(i) is not int for i in ids):
            raise ValueError("写真を選択してください")
        plan = []
        for group in self.groups:
            members = [i for same in group for i in same]
            chosen = ids.intersection(members)
            if not chosen:
                continue
            keep = [i for i in members if i not in ids]
            if not keep:
                raise ValueError("各組に1枚以上残してください")
            # 混在する組でも、残す同一コピーがあればその実体を検証する。
            for same in group:
                if not chosen.intersection(same):
                    continue
                keeper = next((i for i in same if i not in chosen), keep[0])
                plan.extend((i, keeper) for i in same if i in chosen)
        if len(plan) != len(ids):
            raise ValueError("候補外の写真です")
        for i in {j for pair in plan for j in pair}:
            self.checked(i)
        folder = safe(self.root, HOLD)
        folder.mkdir(exist_ok=True, mode=0o700)
        batch = folder/(datetime.now().strftime("%Y%m%d-%H%M%S-")+secrets.token_hex(4))
        batch.mkdir(mode=0o700)
        (batch/"files").mkdir()
        entries = {self.photos[i].name:self.photos[i].sha for i,_ in plan}
        with (batch/"index.json").open("x", encoding="utf8") as f:
            json.dump(entries, f)
            f.flush()
            os.fsync(f.fileno())
        for i, keep in plan:
            self.checked(keep, False)
            transfer(self.checked(i, False), safe(batch/"files", self.photos[i].name))
        return len(plan)


def safe(root, name):
    rel = Path(name)
    if rel.is_absolute() or rel.drive or ".." in rel.parts or not rel.parts:
        raise ValueError("不正なパスです")
    p = root
    for part in rel.parts:
        p = p/part
        if p.is_symlink() or getattr(p, "is_junction", lambda: False)():
            raise ValueError(f"リンクは使用できません — {name}")
    if not p.resolve().is_relative_to(root.resolve()):
        raise ValueError("フォルダ外のパスです")
    return p


def transfer(src, dst):
    # 上書きなしで同一ファイルを別名にしてから元の名前を外す。
    dst.parent.mkdir(parents=True, exist_ok=True)
    os.link(src, dst, follow_symlinks=False)
    if not src.samefile(dst):
        raise ValueError("移動中にファイルが変更されました")
    src.unlink()


def history(root):
    folder = safe(root, HOLD)
    if not folder.exists():
        return []
    result = []
    for b in sorted(folder.iterdir(), reverse=True):
        if b.is_symlink() or not b.is_dir():
            continue
        manifest = safe(root, b.relative_to(root)/"index.json")
        if not manifest.is_file():
            continue
        entries = json.loads(manifest.read_text("utf8"))
        if not isinstance(entries, dict):
            raise ValueError("保留箱の記録を読み取れません")
        present = {}
        for name, sha in entries.items():
            rel = Path(name)
            if rel.is_absolute() or rel.drive or ".." in rel.parts or not rel.parts:
                raise ValueError("保留箱の記録に不正なパスがあります")
            path = safe(root, b.relative_to(root)/"files"/rel)
            if path.is_file():
                present[name] = sha
        if present:
            result.append((b.name, present))
    return result


def restore(root, batch):
    entries = dict(history(root)).get(batch)
    if not entries:
        raise ValueError("対象がありません")
    plan = []
    for name, sha in entries.items():
        if Path(name).parts[0].lower() == HOLD:
            raise ValueError("保留箱内には復元できません")
        src = safe(root, Path(HOLD)/batch/"files"/name)
        dst = safe(root, name)
        if dst.exists() or src.stat().st_nlink != 1 or digest(src)!=sha:
            raise ValueError(f"復元先に同名ファイルがあるか、保留中の写真が変わっています — {name}")
        plan.append((src,dst))
    for src, dst in plan:
        transfer(src,dst)
    return len(plan)
