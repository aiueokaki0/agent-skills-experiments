"""Expand a bounded iCalendar subset in local wall time, compare in UTC."""
from collections import defaultdict
from datetime import timedelta
import re

from dateutil.rrule import rrulestr

from calendar_input import (CalendarError, Property, compatible, length, read_file, require,
                            resolve, stamp)


def check_rule(raw, start, stop):
    require(raw.isascii() and len(raw) <= 2048, 'RRULE の文字または長さが不正です')
    parts = {}
    for field in raw.upper().split(';'):
        key, sep, value = field.partition('=')
        require(sep and key not in parts and value, 'RRULE の項目が不正です')
        parts[key] = value
    freq = parts.get('FREQ')
    require(freq in {'DAILY', 'WEEKLY', 'MONTHLY', 'YEARLY'}, '未対応の繰り返し頻度です')
    require(not ('COUNT' in parts and 'UNTIL' in parts), 'COUNT と UNTIL は併用できません')
    count = parts.pop('COUNT', None)
    if count is not None:
        require(re.fullmatch('[0-9]{1,9}', count) and int(count) > 0, 'COUNT が不正です')
        count = int(count)
    until = parts.pop('UNTIL', None)
    if until is not None:
        params = {'VALUE': 'DATE'} if start.kind == 'DATE' else {}
        last = stamp(Property(params, until), start.tz)
        require(last.kind == ('utc' if start.kind == 'local' else start.kind)
                and last.utc >= start.utc, 'UNTIL の型または範囲が不正です')
        stop = min(stop, last.utc + timedelta(seconds=1))
    require(not ('BYMONTHDAY' in parts and freq == 'WEEKLY'), '週次の BYMONTHDAY は不正です')
    if 'BYSETPOS' in parts:
        require(any(k in parts for k in ('BYDAY', 'BYMONTH', 'BYMONTHDAY')),
                'BYSETPOS の対象がありません')
    weekdays = {'MO', 'TU', 'WE', 'TH', 'FR', 'SA', 'SU'}
    parts.setdefault('WKST', 'MO')
    for key, value in parts.items():
        if key == 'FREQ':
            continue
        if key == 'WKST':
            require(value in weekdays, 'WKST が不正です')
        elif key == 'INTERVAL':
            require(re.fullmatch('[0-9]{1,4}', value) and int(value) > 0, 'INTERVAL が不正です')
        elif key == 'BYDAY':
            require(len({len(token) == 2 for token in value.split(',')}) == 1,
                    '順序付きと通常の BYDAY を混在できません')
            for token in value.split(','):
                require(token[-2:] in weekdays and
                        (len(token) == 2 or (freq in {'MONTHLY', 'YEARLY'} and
                         re.fullmatch('[+-]?[0-9]{1,2}', token[:-2]) and
                         1 <= abs(int(token[:-2])) <= 53)), 'BYDAY が不正です')
        else:
            limits = {'BYMONTH': 12, 'BYMONTHDAY': 31, 'BYSETPOS': 366}
            require(key in limits, '未対応の RRULE 項目です')
            for token in value.split(','):
                require(re.fullmatch('[+-]?[0-9]{1,3}', token)
                        and 1 <= abs(int(token)) <= limits[key]
                        and (key != 'BYMONTH' or int(token) > 0), 'RRULE の数値が不正です')
    return ';'.join(f'{k}={v}' for k, v in parts.items()), count, stop


class Budget:
    def __init__(self):
        self.remaining = 250000

    def use(self):
        self.remaining -= 1
        require(self.remaining >= 0, '展開数の上限を超えました。対象を絞ってください')


def occurrences(raw, start, stop, budget):
    # dateutil may include gap times in COUNT. Count verified dates ourselves.
    rule, count, stop = check_rule(raw, start, stop)
    horizon = stop.astimezone(start.tz).replace(tzinfo=None) + timedelta(days=2)
    if start.utc >= stop:
        return
    try:
        dates = rrulestr(rule, dtstart=start.wall, ignoretz=True)
    except (TypeError, ValueError, IndexError, KeyError):
        raise CalendarError('RRULE を解釈できません') from None
    seen = 0
    for wall in dates:
        budget.use()
        require(seen or wall == start.wall, 'DTSTART が RRULE と一致しません')
        if wall > horizon:
            break
        when = resolve(wall, start.tz, generated=True)
        if when is None:
            continue
        if when >= stop:
            break
        yield when
        seen += 1
        if seen == count:
            break
    require(seen, 'RRULE に開始日が含まれません')


def listed(event, key, start, fallback, budget):
    result = set()
    for prop in event.get(key, []):
        for value in prop.value.split(','):
            budget.use()
            entry = stamp(Property(prop.params, value), fallback)
            compatible(start, entry)
            result.add(entry.utc)
    return result


def status(event):
    state = event.get('STATUS', Property({}, 'CONFIRMED')).value.upper()
    transp = event.get('TRANSP', Property({}, 'OPAQUE')).value.upper()
    require(state in {'TENTATIVE', 'CONFIRMED', 'CANCELLED'}
            and transp in {'OPAQUE', 'TRANSPARENT'}, 'STATUS または TRANSP が不正です')
    return state == 'CANCELLED', transp == 'TRANSPARENT'


def series(group, fallback, stop, budget):
    masters = [event for event in group if 'RECURRENCE-ID' not in event]
    require(len(masters) == 1, 'UID ごとの親予定が欠落または重複しています')
    master = masters[0]
    cancelled, transparent = status(master)
    if cancelled:
        require(len(group) == 1, '取消済みの親と例外が競合しています')
        return
    require('DTSTART' in master, 'DTSTART がありません')
    start = stamp(master['DTSTART'], fallback)
    duration = length(master, start, fallback)
    extras = listed(master, 'RDATE', start, fallback, budget)
    excluded = listed(master, 'EXDATE', start, fallback, budget)
    replaced = set()
    if len(group) > 1 or excluded:
        require('RRULE' in master or extras, '繰り返しのない親に例外があります')

    # Moved events may enter the query from outside either boundary.
    for event in group:
        if event is master:
            continue
        require(not {'RRULE', 'EXDATE', 'RDATE'}.intersection(event),
                '例外予定の再繰り返しには対応していません')
        original = stamp(event['RECURRENCE-ID'], fallback)
        compatible(start, original)
        require(original.utc not in replaced, '同じ回の変更が重複しています')
        replaced.add(original.utc)
        removed, free = status(event)
        if removed:
            continue
        require('DTSTART' in event, '変更後の DTSTART がありません')
        moved = stamp(event['DTSTART'], fallback)
        span = length(event, moved, fallback)
        if not free:
            yield moved.utc, span.end(moved.utc, moved.tz)

    starts = {start.utc} | extras
    if 'RRULE' in master:
        starts.update(occurrences(master['RRULE'].value, start, stop, budget))
    if not transparent:
        for instant in starts - excluded - replaced:
            if instant < stop:
                yield instant, duration.end(instant, start.tz)


def busy_file(filename, fallback, begin, stop, use_iana, budget):
    events, embedded = read_file(filename, use_iana)
    groups = defaultdict(list)
    for event in events:
        budget.use()
        groups[event['UID'].value].append(event)
    intervals = []
    for group in groups.values():
        for left, right in series(group, fallback, stop, budget):
            require(right > left, '予定の長さが不正です')
            if left < stop and right > begin:
                intervals.append((max(left, begin), min(right, stop)))
    return intervals, embedded
