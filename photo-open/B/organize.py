"""比較画面で選んだ写真を退避し、元の場所に戻す。"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import stat
import sys

PREFIX = ".photo-hold-"
FORMATS = {".jpg", ".jpeg", ".png", ".webp", ".avif", ".bmp"}


def check(condition, message):
    if not condition:
        raise ValueError(message)


def linked(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0) & 0x400)


def reserved(part):
    if os.name != "nt":
        return False
    if hasattr(os.path, "isreserved"):
        return os.path.isreserved(part)
    return part.endswith((" ", ".")) or Path(part).is_reserved()


def safe_path(root, name):
    check(isinstance(name, str), "パスが不正です")
    parts = name.split("/")
    for part in parts:
        check(part not in ("", ".", "..") and not part.startswith(PREFIX)
              and not any(c in part for c in "\\:\x00")
              and not reserved(part),
              f"使用できないパス {name!r}")
    path = root
    for part in parts:
        path /= part
        check(not linked(path), f"リンクを検出 {path!r}")
    check(path.suffix.lower() in FORMATS, f"対象外の形式 {name!r}")
    return path


def verify(path, record, links=1):
    info = path.lstat()
    check(stat.S_ISREG(info.st_mode) and info.st_nlink == links,
          f"通常ファイル以外または複数のリンク {path!r}")
    check(info.st_size == record["size"], f"サイズが変化 {path!r}")
    with path.open("rb") as stream:
        hasher = hashlib.sha256()
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            hasher.update(block)
        digest = hasher.hexdigest()
    check(digest == record["sha256"], f"内容が変化 {path!r}")
    return info.st_dev, info.st_ino


def prepare(root, hold, plan, restore):
    check(isinstance(plan, dict) and plan.get("version") == 1 and plan.get("root") == root.name,
          "フォルダー名またはリストの形式が一致しません")
    groups = plan.get("groups")
    check(isinstance(groups, list) and groups, "退避リストが空です")
    seen, identities, jobs = set(), set(), []
    for group in groups:
        check(isinstance(group, dict), "組の形式が不正です")
        for role in ("keep", "move"):
            records = group.get(role)
            check(isinstance(records, list) and records, "残す写真と退避する写真が必要です")
            if restore and role == "keep":
                continue
            for record in records:
                check(isinstance(record, dict), "写真の形式が不正です")
                name = record.get("path")
                original = safe_path(root, name)
                check(original not in seen, f"パスが重複 {name!r}")
                seen.add(original)
                staged = safe_path(hold / "files", name)
                if restore and not staged.exists():
                    verify(original, record)
                    continue
                source, target = (staged, original) if restore else (original, staged)
                interrupted = restore and target.exists() and source.samefile(target)
                identity = verify(source, record, 2 if interrupted else 1)
                check(identity not in identities, f"同じファイルを複数指定 {name!r}")
                identities.add(identity)
                if role == "move":
                    check(interrupted or not target.exists(), f"移動先に既存ファイル {target!r}")
                    jobs.append((source, target, record, interrupted))
    return jobs


def execute(root, hold, plan, restore):
    jobs = prepare(root, hold, plan, restore)
    if not jobs:
        print("すべて復元済みです。")
        return
    for source, target, record, interrupted in jobs:
        print(f"{str(source)!r} → {str(target)!r}")
    action = "RESTORE" if restore else "MOVE"
    size = sum(record["size"] for _, _, record, _ in jobs)
    print(f"合計 {len(jobs)} 枚 / {size:,} バイト。退避しても空き容量は増えません。")
    if input(f"実行するには {action} と入力してください。ほかの入力で中止します。\n> ") != action:
        print("中止しました。")
        return
    check(jobs == prepare(root, hold, plan, restore), "確認後に対象が変わりました")
    if not restore:
        hold.mkdir(mode=0o700)
        with (hold / "selection.json").open("x", encoding="utf-8") as output:
            json.dump(plan, output, ensure_ascii=False, indent=2)
            output.flush()
            os.fsync(output.fileno())
        (hold / "files").mkdir()
    print(f"退避フォルダー {str(hold)!r}", flush=True)
    for source, target, record, interrupted in jobs:
        target.parent.mkdir(parents=True, exist_ok=True)
        verify(source, record, 2 if interrupted else 1)
        if not interrupted:
            os.link(source, target, follow_symlinks=False)
        check(source.samefile(target), f"移動中に変更を検出 {source!r}")
        source.unlink()
    print("復元しました。" if restore else "退避しました。復元には退避フォルダー全体を残してください。")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path, help="写真フォルダー。復元時は退避フォルダー")
    parser.add_argument("selection", nargs="?", type=Path, help="保存した selection.json")
    parser.add_argument("--restore", action="store_true", help="退避フォルダーから復元")
    args = parser.parse_args()
    folder = args.folder.expanduser()
    check(not linked(folder) and folder.is_dir(), "フォルダーを確認してください")
    folder = folder.resolve(strict=True)
    if args.restore:
        check(not args.selection and re.fullmatch(r"\.photo-hold-[a-f0-9]{16}", folder.name),
              "復元には退避フォルダーを1つ指定してください")
        root, hold = folder.parent, folder
        selection = hold / "selection.json"
        files = hold / "files"
        check(files.is_dir() and not linked(files), "退避先が不正です")
    else:
        check(args.selection and folder.name and not folder.name.startswith(PREFIX),
              "写真フォルダーとリストを指定してください")
        root = folder
        hold = root / (PREFIX + secrets.token_hex(8))
        selection = args.selection.expanduser()
    check(selection.is_file() and not selection.is_symlink(), "リストを確認してください")
    execute(root, hold, json.loads(selection.read_text(encoding="utf-8")), args.restore)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, TypeError, EOFError, KeyboardInterrupt) as error:
        print(f"停止しました。{error!s}\n退避途中の場合は退避フォルダーを残してください。", file=sys.stderr)
        sys.exit(1)
