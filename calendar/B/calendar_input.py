"""Local iCalendar subset. Never resolve URI-valued properties."""
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
import re
import stat
from zoneinfo import ZoneInfo

UTC = timezone.utc
DAY = timedelta(days=1)
LIMIT = 8 * 1024 * 1024
TIME_FIELDS = {'DTSTART', 'DTEND', 'RECURRENCE-ID', 'RDATE', 'EXDATE'}
FIELDS = TIME_FIELDS | {'UID', 'DURATION', 'RRULE', 'STATUS', 'TRANSP'}


class CalendarError(ValueError):
    """Diagnostic safe to print without input content."""


def require(condition, message):
    if not condition:
        raise CalendarError(message)


def zone(name):
    require(re.fullmatch(r'[a-zA-Z0-9_+-]+(?:/[a-zA-Z0-9_+-]+)*', name)
            and not name.startswith(('right/', 'posix/'))
            and name not in {'localtime', 'posixrules'}, 'IANA タイムゾーン名が必要です')
    try:
        return ZoneInfo(name)
    except (KeyError, ValueError, OSError):
        raise CalendarError('認識できないタイムゾーンです') from None


def resolve(wall, tz, *, generated=False):
    """UTC instant, or None for a nonexistent RRULE occurrence."""
    first = wall.replace(tzinfo=tz, fold=0)
    utc = first.astimezone(UTC)
    if utc.astimezone(tz).replace(tzinfo=None) != wall:
        if generated:
            return None
        raise CalendarError('夏時間等で存在しない現地時刻です')
    require(first.utcoffset() == first.replace(fold=1).utcoffset(),
            '夏時間等で二通りある現地時刻です。UTC で指定してください')
    return utc


@dataclass(frozen=True)
class Property:
    params: dict
    value: str


# Whitelist metadata so a misspelled RRULE cannot silently become a one-off.
EVENT_METADATA = {
    'DTSTAMP', 'CREATED', 'LAST-MODIFIED', 'SEQUENCE', 'CLASS', 'CATEGORIES',
    'COMMENT', 'CONTACT', 'DESCRIPTION', 'GEO', 'LOCATION', 'ORGANIZER',
    'PRIORITY', 'RELATED-TO', 'RESOURCES', 'SUMMARY', 'URL', 'ATTACH',
    'ATTENDEE', 'CONFERENCE', 'IMAGE', 'COLOR', 'STYLED-DESCRIPTION',
    'STRUCTURED-DATA', 'LINK', 'LOCATION-TYPE', 'CONCEPT', 'REFID',
}


def content(line):
    # Split only outside quoted parameters (e.g. CN="A:B;C").
    tokens = []
    start = 0
    quoted = False
    for i, char in enumerate(line):
        if char == '"':
            quoted = not quoted
        if not quoted and char in ';:':
            tokens.append(line[start:i])
            start = i + 1
            if char == ':':
                break
    else:
        raise CalendarError('プロパティの区切りがありません')
    key = tokens[0].upper()
    require(re.fullmatch('[A-Z0-9-]+', key), 'プロパティ名が不正です')
    params = {}
    for token in tokens[1:]:
        name, sep, val = token.partition('=')
        name = name.upper()
        require(sep and re.fullmatch('[A-Z0-9-]+', name) and val and name not in params,
                'パラメーターが不正または重複しています')
        if val.startswith('"') and val.endswith('"'):
            val = val[1:-1]
        params[name] = val
    if key in TIME_FIELDS:
        require(params.keys() <= {'VALUE', 'TZID'}, '時刻の未対応パラメーターです（RANGE 等）')
    elif key in {'BEGIN', 'END', 'RRULE', 'VERSION', 'METHOD'}:
        require(not params, '未対応のパラメーターです')
    elif key in FIELDS:
        require(not params or params == {'VALUE': 'DURATION' if key == 'DURATION' else 'TEXT'},
                '未対応の予定パラメーターです')
    return key, Property(params, line[start:])


def lines(data):
    # Unfold before UTF-8 decoding, even if a multi-byte character was split.
    data = data.removeprefix(b'\xef\xbb\xbf').replace(b'\r\n', b'\n')
    require(not re.search(rb'[\x00-\x08\x0b-\x1f\x7f]', data), '不正な制御文字です')
    for raw in re.sub(rb'\n[ \t]', b'', data).split(b'\n'):
        if raw:
            require(len(raw) <= 262144, '1 行が長すぎます')
            yield raw.decode('utf-8')


CHILDREN = {None: {'VCALENDAR'}, 'VCALENDAR': {'VEVENT', 'VTIMEZONE'},
            'VEVENT': {'VALARM'}, 'VTIMEZONE': {'DAYLIGHT', 'STANDARD'}}


def read_file(filename, use_iana):
    path = Path(filename)
    require(stat.S_ISREG(path.stat().st_mode), '通常ファイルを指定してください')
    with path.open('rb') as stream:
        data = stream.read(LIMIT + 1)
    require(len(data) <= LIMIT, '8 MiB を超えています')
    stack = []
    events = []
    version = method = seen = False
    embedded = set()
    for line in lines(data):
        key, prop = content(line)
        parent = stack[-1] if stack else None
        value = prop.value.upper()
        if key == 'BEGIN':
            require(value in CHILDREN.get(parent, set()) and (parent or not seen),
                    '未対応のコンポーネントまたは入れ子です')
            seen = True
            stack.append(value)
            if value == 'VEVENT':
                event = {}
            elif value == 'VTIMEZONE':
                require(use_iana, 'VTIMEZONE があります。IANA 定義との一致を確認後 --use-iana を指定してください')
                tzid = None
        elif key == 'END':
            require(parent == value, 'BEGIN と END が一致しません')
            stack.pop()
            if value == 'VEVENT':
                require('UID' in event and event['UID'].value.strip(), 'UID がありません')
                events.append(event)
                require(len(events) <= 30000, '予定数が上限を超えました')
            elif value == 'VTIMEZONE':
                require(tzid and tzid not in embedded, 'VTIMEZONE の TZID が不正です')
                embedded.add(tzid)
        elif parent == 'VCALENDAR':
            if key == 'VERSION':
                require(value == '2.0' and not version, 'VERSION:2.0 が必要です')
                version = True
            elif key == 'METHOD':
                require(value == 'PUBLISH' and not method, '招待・差分ファイルは使用できません')
                method = True
            else:
                require(key not in FIELDS, '予定の項目が VEVENT の外にあります')
        elif parent == 'VTIMEZONE' and key == 'TZID':
            require(tzid is None, 'TZID が重複しています')
            tzid = zone(prop.value).key
        elif parent == 'VEVENT':
            if key in FIELDS:
                require(prop.value, '空の予定項目です')
                if key in {'EXDATE', 'RDATE'}:
                    event.setdefault(key, []).append(prop)
                else:
                    require(key not in event, '単一項目が重複しています')
                    event[key] = prop
            else:
                require(key in EVENT_METADATA or key.startswith('X-'),
                        '未対応の予定項目です。綴りも確認してください')
        else:
            require(parent, 'カレンダー外にデータがあります')
            if parent == 'VALARM':
                require(key not in TIME_FIELDS | {'RRULE'}, 'アラーム内に予定の時刻があります')
    require(version and not stack and events, '未完のカレンダー、VERSION 欠落または予定が空です')
    return events, bool(embedded)


@dataclass(frozen=True)
class Stamp:
    wall: datetime
    tz: object
    kind: str
    utc: datetime


def stamp(prop, fallback):
    value, params = prop.value, prop.params
    kind = params.get('VALUE', 'DATE-TIME').upper()
    tz = fallback
    if kind == 'DATE':
        require('TZID' not in params and re.fullmatch('[0-9]{8}', value), '終日の DATE が不正です')
        fmt = '%Y%m%d'
    else:
        require(kind == 'DATE-TIME' and re.fullmatch('[0-9]{8}T[0-9]{6}Z?', value),
                'DATE-TIME が不正または未対応の値型です')
        if value.endswith('Z'):
            require('TZID' not in params, 'UTC と TZID は併用できません')
            value, tz, kind = value[:-1], UTC, 'utc'
        elif 'TZID' in params:
            tz, kind = zone(params['TZID']), 'local'
        else:
            kind = 'floating'
        fmt = '%Y%m%dT%H%M%S'
    try:
        wall = datetime.strptime(value, fmt)
    except ValueError:
        raise CalendarError('実在しない日時です') from None
    return Stamp(wall, tz, kind, resolve(wall, tz))


def compatible(start, other):
    require(start.kind == other.kind or {start.kind, other.kind} <= {'utc', 'local'},
            '日時の型が一致しません')


@dataclass(frozen=True)
class Length:
    days: int
    elapsed: timedelta

    def end(self, instant, tz):
        if self.days:
            wall = instant.astimezone(tz).replace(tzinfo=None)
            instant = resolve(wall + DAY * self.days, tz)
        return instant + self.elapsed


def length(event, start, fallback):
    date = start.kind == 'DATE'
    if 'DTEND' in event:
        require('DURATION' not in event, 'DTEND と DURATION が重複しています')
        end = stamp(event['DTEND'], fallback)
        compatible(start, end)
        require(end.utc > start.utc, 'DTEND が開始以前です')
        if date:
            return Length((end.wall - start.wall).days, timedelta())
        return Length(0, end.utc - start.utc)
    if 'DURATION' in event:
        value = event['DURATION'].value
        match = re.fullmatch(r'\+?P(?:(\d+)W|(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?)',
                             value, re.ASCII)
        require(match and not value.endswith('T') and not (date and 'T' in value),
                'DURATION が不正です')
        weeks, days, hours, minutes, seconds = [int(n or 0) for n in match.groups()]
        require(any((weeks, days, hours, minutes, seconds)), '長さがゼロです')
        return Length(weeks * 7 + days, timedelta(hours=hours, minutes=minutes, seconds=seconds))
    require(date, '時刻付き予定の長さが不明です。DTEND または DURATION が必要です')
    return Length(1, timedelta())
