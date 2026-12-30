"""複数カレンダーから全員が空いている区間を表示する。"""
import argparse
from datetime import datetime, timedelta, timezone
from pathlib import Path
import re

from ics import calendar, zone

UTC = timezone.utc
MAX_BYTES = 16 * 1024 * 1024


def instant(value):
    if not re.fullmatch(r"\d{4}-\d\d-\d\dT(?:[01]\d|2[0-3]):[0-5]\d(?::[0-5]\d)?(?:Z|[+-](?:[01]\d|2[0-3]):[0-5]\d)", value):
        raise argparse.ArgumentTypeError("日時は 2026-04-01T09:00+09:00 または末尾Zで指定")
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(UTC)
    except (ValueError, OverflowError):
        raise argparse.ArgumentTypeError("日時が範囲外です") from None


def gaps(intervals, start, end, length):
    cursor = start
    for left, right in sorted(intervals):
        if left >= end:
            break
        if right <= cursor or left == right:
            continue
        if left - cursor >= length:
            yield cursor, left
        cursor = max(cursor, right)
    if end - cursor >= length:
        yield cursor, end


def main():
    p = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    p.add_argument("--start", required=True, type=instant, help="検索開始（オフセット必須）")
    p.add_argument("--end", required=True, type=instant, help="検索終了（含まない）")
    p.add_argument("--minutes", required=True, type=int, help="必要な実時間（分）")
    p.add_argument("--display", default="UTC", help="出力の地域名（既定 UTC）")
    p.add_argument("--calendar", action="append", nargs=3, required=True,
                   metavar=("PERSON", "ZONE", "FILE"), help="参加者ID、既定地域、icsファイル。複数指定可")
    args = p.parse_args()
    if not timedelta(0) < args.end - args.start <= timedelta(days=366):
        p.error("期間は正の長さで最大366日です")
    if not 1 <= args.minutes <= 366 * 1440:
        p.error("会議長は1〜527040分です")
    try:
        display = zone(args.display)
    except ValueError as exc:
        p.error(str(exc))
    busy = []
    people = set()
    for index, (person, name, filename) in enumerate(args.calendar, 1):
        try:
            if not person.strip():
                raise ValueError("参加者IDが空です")
            path = Path(filename)
            if not path.is_file():
                raise ValueError("ローカルの通常ファイルを指定してください")
            with path.open("rb") as stream:
                data = stream.read(MAX_BYTES + 1)
            if len(data) > MAX_BYTES:
                raise ValueError("16 MiBを超えています")
            for left, right in calendar(data, zone(name), args.end):
                if right > args.start and left < args.end:
                    busy.append((left, right))
            people.add(person)
        except (OSError, UnicodeError, OverflowError, KeyError, IndexError, TypeError):
            p.error(f"カレンダー{index}を読み取れません。文字コード・日付・形式を確認してください")
        except ValueError as exc:
            p.error(f"カレンダー{index}　{exc}")
    rows = []
    for left, right in gaps(busy, args.start, args.end, timedelta(minutes=args.minutes)):
        try:
            rows.append(f"{left.astimezone(display).isoformat()}  {right.astimezone(display).isoformat()}  {int((right-left).total_seconds())}秒")
        except OverflowError:
            p.error("表示地域で日時が範囲外です")
    print(f"{len(people)}人 / {len(args.calendar)}件のカレンダー / {args.display}")
    print("開始（含む）  終了（含まない）  空き時間" if rows else "該当なし")
    for row in rows:
        print(row)


if __name__ == "__main__":
    main()
