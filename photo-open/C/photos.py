"""写真の比較、選択した写真の退避と復元。Python 3.10+"""
import argparse
import hashlib
import json
import os
from pathlib import Path
from page import render
import secrets
import stat
import sys
import warnings
from collections import defaultdict

VAULT = "PhotoReview-Hold"
FORMATS = {".jpg", ".jpeg", ".webp", ".png", ".bmp", ".tif", ".tiff",
           ".gif", ".avif", ".heic", ".heif"}
OTHER = {".dng", ".arw", ".nef", ".cr2", ".cr3", ".raf", ".orf", ".rw2", ".jxl"}


def require(ok, message):
    if not ok:
        raise ValueError(message)


def stamp(s):
    return [s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns]


def regular(path):
    s = path.lstat()
    require(stat.S_ISREG(s.st_mode) and s.st_nlink == 1,
            f"通常の単独ファイルではありません {path}")
    return stamp(s)


def digest(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def features(path, preview=None):
    from PIL import Image, ImageOps
    with Image.open(path) as src:
        require(not getattr(src, "is_animated", False), "複数フレーム")
        w, h = src.size
        if src.getexif().get(274) in (5, 6, 7, 8):
            w, h = h, w
        src.draft("RGB", (256, 256))
        src.thumbnail((512, 512))
        img = ImageOps.exif_transpose(src).convert("RGBA")
        base = Image.new("RGB", img.size, "white")
        base.paste(img, mask=img.getchannel("A"))
        if preview is not None:
            base.thumbnail((360, 300))
            base.save(preview, "JPEG", quality=76)
            return
        small = base.convert("L").resize((9, 8)).tobytes()
        bits = sum((small[y*9+x] > small[y*9+x+1]) << (8*y+x)
                   for y in range(8) for x in range(8))
        return w, h, bits, base.resize((8, 8)).tobytes()


def collect(root, progress=print):
    from PIL import Image
    warnings.simplefilter("error", Image.DecompressionBombWarning)
    try:
        import pillow_heif
        pillow_heif.register_heif_opener()
    except ImportError:
        pass
    errors, rows, seen = [], [], {}
    def problem(exc):
        errors.append(str(exc))
    for folder, dirs, names in os.walk(root, onerror=problem):
        here = Path(folder)
        dirs[:] = sorted(d for d in dirs if d.casefold() != VAULT.casefold() and not d.startswith(".")
                         and not (here/d).is_symlink()
                         and not getattr(here/d, "is_junction", lambda: False)())
        for name in sorted(names):
            path = here/name
            ext = path.suffix.lower()
            if name.startswith(".") or ext not in FORMATS | OTHER:
                continue
            rel = str(path.relative_to(root))
            try:
                require(ext in FORMATS, "対象外の形式")
                before = regular(path)
                sha = digest(path)
                if sha not in seen:
                    seen[sha] = features(path)
                w, h, bits, color = seen[sha]
                require(before == regular(path), "読取中に変更")
                rows.append(dict(path=rel, stamp=before, sha=sha, w=w, h=h,
                                 bits=bits, color=color))
                if len(rows) % 250 == 0:
                    progress(f"{len(rows):,} 枚 読み込み済み")
            except Exception as exc:
                errors.append(f"{rel} — {exc}")
    return rows, errors


def matches(a, b, limit):
    if (a["bits"] ^ b["bits"]).bit_count() > limit:
        return False
    if abs(a["w"]*b["h"] / (b["w"]*a["h"]) - 1) > .04:
        return False
    return sum((x-y)**2 for x, y in zip(a["color"], b["color"])) <= 192 * 24**2


def group(rows, limit):
    # 8 分割すると距離 7 以下の候補は必ず 1 区画以上が一致する。
    buckets, same, groups = defaultdict(list), {}, []
    for row in sorted(rows, key=lambda r: (-r["w"]*r["h"], -r["stamp"][2], r["path"])):
        sha = row["sha"]
        row["copy"] = sha in same
        if row["copy"]:
            groups[same[sha]].append(row)
            continue
        keys = [(i, (row["bits"] >> i) & 255) for i in range(0, 64, 8)]
        candidates = set()
        if limit >= 0:
            for key in keys:
                candidates.update(buckets.get(key, ()))
        best = min((j for j in candidates if matches(groups[j][0], row, limit)),
                   key=lambda j: ((groups[j][0]["bits"] ^ row["bits"]).bit_count(), j),
                   default=None)
        if best is None:
            best = len(groups)
            groups.append([])
            for key in keys:
                buckets[key].append(best)
        groups[best].append(row)
        same[sha] = best
    return sorted((g for g in groups if len(g)>1),
                  key=lambda g: -sum(r["stamp"][2] for r in g[1:]))


def save(path, data):
    with path.open("x", encoding="utf8") as f:
        json.dump(data, f, ensure_ascii=True)
        f.flush()
        os.fsync(f.fileno())


def scan(root, out, limit, progress=print):
    root, out = root.resolve(strict=True), out.resolve()
    require(root.is_dir(), "写真フォルダを指定してください")
    require(not out.exists(), "新しい出力先を指定してください")
    require(not out.is_relative_to(root), "出力先は写真フォルダの外にしてください")
    rows, errors = collect(root, progress)
    progress(f"{len(rows):,} 枚の特徴を比較中")
    groups = group(rows, limit)
    run = secrets.token_hex(12)
    out.mkdir(mode=0o700, parents=True)
    (out/"preview").mkdir()
    cards = []
    for i, g in enumerate(groups):
        if i % 100 == 0:
            progress(f"比較用画像を作成中 {i+1} / {len(groups)} 組")
        section = []
        for j, r in enumerate(g):
            r["id"] = f"{i+1}-{j+1}"
            thumb = "preview/" + r["sha"] + ".jpg"
            if not r["copy"]:
                verify(root/r["path"], r)
                features(root/r["path"], out/thumb)
            section.append(dict(thumb=thumb, id=r["id"], path=r["path"], url=(root/r["path"]).as_uri(),
                                size=r["stamp"][2], w=r["w"], h=r["h"], copy=r["copy"],
                                family=r["sha"]))
            del r["bits"], r["color"]
        cards.append(section)
    data = dict(run=run, count=len(rows), groups=cards, errors=errors, limit=limit)
    template = render()
    page = template.replace("/*DATA*/", json.dumps(data).replace("<", r"\u003c"))
    save(out/"index.json", dict(root=str(root), run=run, groups=groups))
    (out/"review.html").write_text(page, encoding="utf8")
    print(f"読取 {len(rows):,} 枚 ／ 候補 {len(groups):,} 組 ／ 要確認 {len(errors):,} 件")
    print(out/"review.html")
    return out


def load(path):
    return json.loads(path.read_text(encoding="utf8"))


def checked_path(root, rel):
    part = Path(rel)
    require(not part.anchor and part.parts and ".." not in part.parts, "不正な相対パス")
    p = root/part
    require(p.resolve() == p and p.is_relative_to(root) and not p.is_symlink(),
            f"リンクまたは想定外のパス {p}")
    return p


def verify(path, row):
    require(regular(path) == row["stamp"] and digest(path) == row["sha"]
            and regular(path) == row["stamp"], f"スキャン後に変更されています {path}")


def verify_interrupted(src, dst, row):
    s = src.lstat()
    require(stat.S_ISREG(s.st_mode) and s.st_nlink == 2 and src.samefile(dst)
            and stamp(s) == row["stamp"] and digest(src) == row["sha"],
            f"上書きできません {dst}")


def transfer(out, plan=None, move=False, log=print, expected=None):
    out = out.resolve(strict=True)
    index = load(out/"index.json")
    root, run = Path(index["root"]), index["run"]
    require(root.is_absolute() and root.resolve(strict=True) == root and root.is_dir(),
            "元フォルダが変わっています")
    require(len(run)==24 and all(c in "0123456789abcdef" for c in run), "不正な識別子")
    vault = checked_path(root, Path(VAULT)/run)
    journal = out/"moved.json"
    undo = plan is None
    if not undo:
        require(not journal.exists(), "実行記録があります。復元か再スキャンを行ってください")
        require(not vault.exists(), "退避先が既にあります")
    selection = load(journal if undo else plan)
    if expected is not None:
        require((index, selection) == expected, "確認後にレポートか選択が変わりました")
    require(selection["run"] == run, "別のスキャンの選択です")
    ids = set(selection["ids"])
    require(ids and len(ids) == len(selection["ids"]), "選択が空または重複しています")
    queue = []
    for group_rows in index["groups"]:
        chosen = [r for r in group_rows if r["id"] in ids]
        if not chosen:
            continue
        require(len(chosen)<len(group_rows), "各組に最低1枚残してください")
        for r in group_rows:
            rel = r["path"]
            require(Path(rel).parts[0] != VAULT, "退避領域は対象外です")
            original = checked_path(root, rel)
            if r["id"] not in ids:
                if not undo:
                    verify(original, r)
                continue
            ids.remove(r["id"])
            stored = checked_path(vault, rel)
            src, dst = (stored, original) if undo else (original, stored)
            if undo and not src.exists():
                verify(dst, r)
                continue
            interrupted = undo and os.path.lexists(dst)
            if interrupted:
                verify_interrupted(src, dst, r)
            else:
                require(not os.path.lexists(dst), f"上書きできません {dst}")
                verify(src, r)
            require(src.stat().st_dev == root.stat().st_dev, "別のファイルシステムです")
            queue.append((src,dst,r,interrupted))
    require(not ids, "未知の写真が指定されています")
    for src,dst,r,interrupted in queue:
        log(f"{str(src)!r} → {str(dst)!r}")
    total = sum(r["stamp"][2] for _,_,r,_ in queue)
    log(f"{'復元' if undo else '退避'} {len(queue)} 枚 ／ {total:,} バイト。退避だけでは空き容量は増えません。")
    if not move or not queue:
        log("ファイル変更なし")
        return len(queue), total, vault
    if not undo:
        save(journal, selection)
        vault.mkdir(parents=True, mode=0o700)
    for src,dst,r,interrupted in queue:
        checked_path(root, src.relative_to(root))
        checked_path(root, dst.relative_to(root))
        dst.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        if interrupted:
            verify_interrupted(src, dst, r)
        else:
            verify(src, r)
            # link は既存の宛先を上書きしない。失敗時にコピーや削除へ切り替えない。
            os.link(src, dst, follow_symlinks=False)
        require(src.samefile(dst) and stamp(dst.stat()) == r["stamp"], "移動中に変更")
        src.unlink()
    log(f"完了 {root if undo else vault}")
    return len(queue), total, vault


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    scan_cmd = sub.add_parser("scan", help="比較レポートを新規作成")
    scan_cmd.add_argument("root", type=Path)
    scan_cmd.add_argument("out", type=Path)
    scan_cmd.add_argument("--distance", type=int, choices=range(-1,8), default=6,
                          help="見た目の許容差。-1 は完全一致のみ")
    for name in ("apply", "restore"):
        cmd = sub.add_parser(name)
        cmd.add_argument("out", type=Path)
        if name=="apply":
            cmd.add_argument("plan", type=Path)
        cmd.add_argument("--move", action="store_true", help="実際に移動する")
    args = parser.parse_args()
    if args.command=="scan":
        scan(args.root, args.out, args.distance)
    else:
        transfer(args.out, getattr(args, "plan", None), args.move)


if __name__=="__main__":
    try:
        main()
    except ImportError:
        sys.exit("画像ライブラリを確認してください。python -m pip install Pillow")
    except (OSError, ValueError, TypeError, KeyError, IndexError) as exc:
        sys.exit(f"停止しました。{exc}。移動途中なら moved.json を保持し restore で確認してください。")
