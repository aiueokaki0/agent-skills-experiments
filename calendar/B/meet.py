"""Common free intervals for local calendar exports."""
import argparse
from datetime import datetime, timedelta
import json
import re
import sys

from calendar_input import CalendarError, DAY, UTC, require, resolve, zone
from recurrence import Budget, busy_file


def boundary(value, tz):
    require(re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}Z?', value),
            '期間は YYYY-MM-DDTHH:MM または末尾 Z で指定してください')
    try:
        wall = datetime.fromisoformat(value.removesuffix('Z'))
    except ValueError:
        raise CalendarError('検索期間の日時が不正です') from None
    return resolve(wall, UTC if value.endswith('Z') else tz)


def gaps(blocks, begin, stop, minimum):
    cursor = begin
    for left, right in sorted(blocks):
        if left > cursor and left - cursor >= minimum:
            yield cursor, left
        cursor = max(cursor, right)
    if stop > cursor and stop - cursor >= minimum:
        yield cursor, stop


def off_hours(spec, begin, stop):
    name, days, opening, closing = spec
    tz = zone(name)
    require(re.fullmatch('[1-7]+', days), '曜日は月曜 1 ～ 日曜 7 の数字で指定してください')
    for value in (opening, closing):
        require(re.fullmatch('(?:[01][0-9]|2[0-3]):[0-5][0-9]', value),
                '勤務時刻は HH:MM で指定してください')
    require(opening < closing, '勤務終了は同日かつ開始より後にしてください')
    day = begin.astimezone(tz).date()
    working = []
    while day <= stop.astimezone(tz).date():
        if str(day.isoweekday()) in days:
            left, right = (boundary(f'{day}T{v}', tz) for v in (opening, closing))
            if left < stop and right > begin:
                working.append((max(begin, left), min(stop, right)))
        day += DAY
    return gaps(working, begin, stop, timedelta())


def result(args):
    output = zone(args.zone)
    begin, stop = boundary(args.begin, output), boundary(args.end, output)
    require(begin < stop <= begin + DAY * 366, '検索期間は正の長さで最大 366 日です')
    require(1 <= args.minutes <= 366 * 1440, '会議長は 1 ～ 527040 分です')
    require(len(args.calendar) <= 32 and len(args.work) <= 32, '各指定は 32 件までです')
    minimum = timedelta(minutes=args.minutes)
    blocks, embedded = [], []
    budget = Budget()
    for i, (name, filename) in enumerate(args.calendar, 1):
        try:
            busy, custom = busy_file(filename, zone(name), begin, stop, args.use_iana, budget)
        except (OSError, UnicodeError):
            raise CalendarError(f'入力 {i} を UTF-8 の通常ファイルとして読めません') from None
        except (OverflowError, ValueError, TypeError, IndexError, KeyError) as exc:
            # Only diagnostics from our own validation should reach the terminal.
            detail = str(exc) if isinstance(exc, CalendarError) else '日時または予定形式が不正です'
            raise CalendarError(f'入力 {i} のエラー　{detail}') from None
        blocks.extend(busy)
        if custom:
            embedded.append(i)
    for spec in args.work:
        blocks.extend(off_hours(spec, begin, stop))
    windows = []
    for left, right in gaps(blocks, begin, stop, minimum):
        windows.append({key: instant.astimezone(output).isoformat()
                        for key, instant in [('start', left), ('latest_start', right - minimum),
                                             ('end', right)]})
    return dict(zone=args.zone, minutes=args.minutes, files=len(args.calendar),
                iana_override_files=embedded, windows=windows)


def main(argv=None):
    parser = argparse.ArgumentParser(description='ローカルの .ics から共通の空き時間を検索',
                                     allow_abbrev=False)
    parser.add_argument('--calendar', nargs=2, action='append', required=True,
                        metavar=('ZONE', 'FILE'), help='終日・浮動時刻の地域とファイル。人数分繰り返す')
    parser.add_argument('--zone', default='UTC', help='表示と検索期間の地域（既定 UTC）')
    parser.add_argument('--from', dest='begin', required=True, help='開始 YYYY-MM-DDTHH:MM（Z 可）')
    parser.add_argument('--to', dest='end', required=True, help='終了 YYYY-MM-DDTHH:MM（含まない）')
    parser.add_argument('--minutes', type=int, required=True, help='会議の実時間（分）')
    parser.add_argument('--work', nargs=4, action='append', default=[],
                        metavar=('ZONE', 'DAYS', 'OPEN', 'CLOSE'), help='例 Asia/Tokyo 12345 09:00 18:00')
    parser.add_argument('--use-iana', action='store_true', help='埋め込み定義の代わりに OS の IANA 定義を採用')
    parser.add_argument('--json', action='store_true', help='機械処理用')
    args = parser.parse_args(argv)
    try:
        data = result(args)
    except CalendarError as exc:
        print(f'検索中止　{exc}', file=sys.stderr)
        return 2
    except (OverflowError, OSError, TypeError, IndexError, KeyError):
        print('検索中止　日時の範囲または形式を確認してください', file=sys.stderr)
        return 2
    if data['iana_override_files']:
        print('注意　埋め込み定義を OS の IANA 定義で置換しました', file=sys.stderr)
    if args.json:
        print(json.dumps(data, ensure_ascii=False))
    else:
        print(f"{data['files']} ファイル / {args.zone} / {args.minutes} 分 / 共通空き {len(data['windows'])} 件")
        for row in data['windows']:
            print(f"{row['start']} ～ {row['end']}  最終開始 {row['latest_start']}")
    return 0


if __name__ == '__main__':
    sys.exit(main())
