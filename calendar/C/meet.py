"""Find common availability without storing calendar details."""
import argparse
import json
import resource
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from calendar_io import CalendarError, DAY, UTC, check, intervals


def gaps(lower, upper, busy, length):
    cursor = lower
    for a, b in sorted(busy):
        if a - cursor >= length:
            yield cursor, a
        cursor = max(cursor, b)
    if upper - cursor >= length:
        yield cursor, upper


def midnight(d, tz):
    return datetime.combine(d, time(), tz).astimezone(UTC)


def closed(spec, lower, upper):
    name, hours = spec.rsplit("=", 1)
    tz = ZoneInfo(name)
    left, right = map(time.fromisoformat, hours.split("-"))
    check(left < right and not left.tzinfo and not right.tzinfo, "勤務時間の指定が不正です")
    d = lower.astimezone(tz).date()
    cursor = lower
    while d <= upper.astimezone(tz).date():
        a, b = [datetime.combine(d, t, tz).astimezone(UTC) for t in (left, right)]
        if a > cursor:
            yield cursor, min(a, upper)
        cursor = max(cursor, b)
        d += DAY
    if cursor < upper:
        yield cursor, upper


def search(args):
    base = ZoneInfo(args.zone)
    zones = dict.fromkeys([args.zone] + args.show)
    display = [ZoneInfo(name) for name in zones]
    first, last = date.fromisoformat(args.start), date.fromisoformat(args.end)
    check(0 <= (last-first).days < 366, "検索期間は開始日から1〜366日で指定してください")
    check(args.minutes > 0, "会議時間は正の整数で指定してください")
    lower, upper = midnight(first, base), midnight(last + DAY, base)
    length = timedelta(minutes=args.minutes)
    busy = []
    for spec in args.hours:
        busy.extend(closed(spec, lower, upper))
    if args.weekdays:
        for n in range((last-first).days+1):
            d = first + n*DAY
            if d.weekday() >= 5:
                busy.append((midnight(d, base), midnight(d + DAY, base)))
    overrides = {}
    for spec in args.file_zone:
        number, name = spec.split("=", 1)
        index = int(number)
        check(1 <= index <= len(args.files) and index not in overrides, "ファイル番号を確認してください")
        overrides[index] = ZoneInfo(name)
    for i, path in enumerate(args.files, 1):
        try:
            with open(path, "rb") as stream:
                raw = stream.read(16*1024*1024+1)
            check(len(raw) <= 16*1024*1024, "16 MiB を超えています")
            busy.extend(intervals(raw.decode("utf-8-sig"), base, lower, upper, overrides.get(i)))
        except Exception as exc:
            reason = str(exc) if isinstance(exc, CalendarError) else "読み込みまたは解析に失敗しました"
            raise ValueError(f"{i} 番目のファイル　{reason}") from None
    rows = []
    for a, b in gaps(lower, upper, busy, length):
        rows.append({z.key: dict(zip(("start", "end", "free_until"),
                                    (t.astimezone(z).isoformat() for t in (a, a+length, b))))
                     for z in display})
    return rows


def main():
    p = argparse.ArgumentParser(description="全員の空き枠ごとに最早の会議案を表示します。")
    p.add_argument("files", nargs="+", metavar="ICS")
    p.add_argument("--start", required=True, help="開始日 YYYY-MM-DD")
    p.add_argument("--end", required=True, help="最終日（この日も含む）")
    p.add_argument("--minutes", required=True, type=int, help="会議の長さ（分）")
    p.add_argument("--zone", default="UTC", help="基準地域（既定 UTC）")
    p.add_argument("--show", action="append", default=[], help="追加表示地域（複数可）")
    p.add_argument("--file-zone", action="append", default=[], help="番号=地域（終日・地域なし日時用）")
    p.add_argument("--hours", action="append", default=[], help="地域=09:00-17:00（複数指定で共通部分）")
    p.add_argument("--weekdays", action="store_true", help="基準地域の月〜金のみ")
    p.add_argument("--json", action="store_true", help="JSON 形式で表示")
    args = p.parse_args()
    try:
        rows = search(args)
    except ZoneInfoNotFoundError:
        p.error("地域名と tzdata を確認してください")
    except (ValueError, OverflowError) as exc:
        p.error(str(exc))
    if args.json:
        print(json.dumps(rows, ensure_ascii=False, indent=2))
    elif not rows:
        print("条件を満たす空き時間はありません。")
    else:
        for n, row in enumerate(rows, 1):
            print(f"候補 {n}")
            for name, times in row.items():
                a, b, limit = (v.replace("T", " ") for v in times.values())
                print(f"  {name}  {a} → {b} （空き終了 {limit}）")


if __name__ == "__main__":
    for key, cap in [(resource.RLIMIT_CPU, 30), (resource.RLIMIT_AS, 512*1024**2),
                     (resource.RLIMIT_CORE, 0)]:
        soft, hard = resource.getrlimit(key)
        if soft == resource.RLIM_INFINITY or soft > cap:
            resource.setrlimit(key, (cap, hard))
    main()
