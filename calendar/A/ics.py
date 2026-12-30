"""iCalendar の対応範囲を解析し、UTC の予定区間を返す。"""
from calendar import monthrange
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import re
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from dateutil.rrule import rrulestr

UTC = timezone.utc
DAY = timedelta(days=1)
FIELDS = {"UID", "DTSTART", "DTEND", "DURATION", "RECURRENCE-ID", "STATUS",
          "TRANSP", "RRULE", "RDATE", "EXDATE", "EXRULE"}


def zone(name):
    try:
        if not re.fullmatch(r"[a-zA-Z0-9_+/-]+", name) or name.startswith(("right/", "posix/")) or name in {"localtime", "posixrules"}:
            raise ValueError
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        raise ValueError("未対応の地域名です。IANA地域名を指定してください") from None


def property_line(line):
    quoted = False
    pieces = []
    offset = 0
    for i, char in enumerate(line):
        if char == '"':
            quoted = not quoted
        if not quoted and char in ";:":
            pieces.append(line[offset:i])
            offset = i + 1
            if char == ":":
                break
    else:
        raise ValueError("プロパティの区切りがありません")
    key = pieces[0].upper()
    if not re.fullmatch("[A-Z0-9-]+", key):
        raise ValueError("プロパティ名が不正です")
    params = {}
    for part in pieces[1:]:
        name, eq, value = part.partition("=")
        name = name.upper()
        if not eq or not value or name in params:
            raise ValueError("パラメータが不正です")
        params[name] = value.strip('"')
    return key, params, line[offset:]


def components(raw):
    lines = re.sub(rb"\r?\n[ \t]", b"", raw).decode("utf-8-sig").replace("\r\n", "\n")
    if "\r" in lines or "\x00" in lines:
        raise ValueError("改行または文字が不正です")
    stack = []
    closed = version = False
    allowed = {"": {"VCALENDAR"}, "VCALENDAR": {"VEVENT", "VTIMEZONE", "VTODO", "VJOURNAL"},
               "VTIMEZONE": {"STANDARD", "DAYLIGHT"}, "VEVENT": {"VALARM"}, "VTODO": {"VALARM"}}
    for line in lines.split("\n"):
        if not line:
            continue
        key, params, value = property_line(line)
        parent = stack[-1] if stack else ""
        if closed:
            raise ValueError("複数のVCALENDARはファイルを分けてください")
        if key == "BEGIN":
            child = value.upper()
            if child not in allowed.get(parent, set()):
                raise ValueError("未対応のコンポーネントまたは入れ子です")
            stack.append(child)
            if child == "VEVENT":
                event = defaultdict(list)
        elif key == "END":
            if not stack or stack.pop() != value.upper():
                raise ValueError("BEGINとENDの対応が不正です")
            if parent == "VEVENT":
                yield event
            closed = not stack
        elif not stack:
            raise ValueError("VCALENDARがありません")
        elif parent == "VCALENDAR" and key == "VERSION":
            if version or value != "2.0":
                raise ValueError("VERSIONは2.0を1件指定してください")
            version = True
        elif parent == "VCALENDAR" and key == "METHOD" and value.upper() != "PUBLISH":
            raise ValueError("招待・更新通知には対応しません")
        elif parent == "VCALENDAR" and key in FIELDS - {"UID"}:
            raise ValueError("予定の項目がVEVENTの外にあります")
        elif parent == "VEVENT" and key in FIELDS:
            if not value.strip() or key == "EXRULE" or (event[key] and key not in {"RDATE", "EXDATE"}):
                raise ValueError(f"{key}が空、重複または未対応です")
            event[key].append((params, value))
    if not closed or not version:
        raise ValueError("VCALENDARの終端またはVERSIONがありません")


@dataclass(frozen=True)
class Stamp:
    local: datetime
    date_only: bool
    floating: bool

    @property
    def utc(self):
        return self.local.astimezone(UTC)


def exists(value):
    return value.astimezone(UTC).astimezone(value.tzinfo).replace(tzinfo=None) == value.replace(tzinfo=None)


def stamp(params, value, default):
    if "RANGE" in params:
        raise ValueError("RANGE付き例外には対応しません")
    kind = params.get("VALUE", "DATE-TIME").upper()
    date_only = kind == "DATE"
    zulu = value.endswith("Z")
    name = params.get("TZID")
    if (kind not in {"DATE", "DATE-TIME"} or (name is not None and (date_only or zulu))
            or not re.fullmatch(r"[0-9]{8}" if date_only else r"[0-9]{8}T[0-9]{6}Z?", value)):
        raise ValueError("DATEまたはDATE-TIMEの形式が不正です")
    tz = UTC if zulu else zone(name) if name is not None else default
    try:
        wall = datetime.strptime(value.removesuffix("Z"), "%Y%m%d" if date_only else "%Y%m%dT%H%M%S")
    except ValueError:
        raise ValueError("存在しない日付または時刻です") from None
    local = wall.replace(tzinfo=tz)
    if not exists(local):
        raise ValueError("現地に存在しない時刻です。UTCで指定してください")
    return Stamp(local, date_only, name is None and not zulu)


def single(event, key, default=""):
    return event[key][0][1] if event[key] else default


def field(event, key, default):
    if not event[key]:
        raise ValueError(f"{key}が必要です")
    params, value = event[key][0]
    return stamp(params, value, default)


def length(event, start, default):
    if event["DTEND"]:
        end = field(event, "DTEND", default)
        if event["DURATION"] or end.date_only != start.date_only or end.utc <= start.utc:
            raise ValueError("DTENDの型・順序またはDURATIONとの併用が不正です")
        if start.date_only:
            return (end.local - start.local).days, timedelta()
        return 0, end.utc - start.utc
    if not event["DURATION"]:
        return int(start.date_only), timedelta()
    value = single(event, "DURATION")
    match = re.fullmatch(r"\+?P(?:(\d+)W|(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?)", value)
    if not match or value.endswith("T") or (start.date_only and "T" in value):
        raise ValueError("DURATIONの形式が不正です")
    weeks, days, hours, minutes, seconds = [int(n or 0) for n in match.groups()]
    if not any((weeks, days, hours, minutes, seconds)):
        raise ValueError("DURATIONは正の長さが必要です")
    return weeks * 7 + days, timedelta(hours=hours, minutes=minutes, seconds=seconds)


def rule_dates(rule, start, limit):
    parts = {}
    for token in rule.upper().split(";"):
        key, sep, value = token.partition("=")
        if key in parts or not sep or not value:
            raise ValueError("RRULEの区切り、空値または重複が不正です")
        parts[key] = value
    freq = parts.get("FREQ")
    if freq not in {"DAILY", "WEEKLY", "MONTHLY", "YEARLY"}:
        raise ValueError("FREQは日・週・月・年を指定してください")
    if parts.keys() - {"FREQ", "INTERVAL", "COUNT", "UNTIL", "BYDAY", "BYMONTH",
                        "BYMONTHDAY", "BYSETPOS", "WKST"}:
        raise ValueError("未対応のRRULE指定です")
    if "UNTIL" in parts and "COUNT" in parts:
        raise ValueError("UNTILとCOUNTは併用できません")
    for key in ("INTERVAL", "COUNT"):
        if not re.fullmatch("[0-9]{1,9}", parts.get(key, "1")) or int(parts.get(key, "1")) < 1:
            raise ValueError("INTERVALとCOUNTは正の整数が必要です")
    for key, maximum in (("BYMONTH", 12), ("BYMONTHDAY", 31), ("BYSETPOS", 366)):
        if key in parts:
            for n in parts[key].split(","):
                if (not re.fullmatch(r"[+-]?[0-9]{1,3}", n) or not 1 <= abs(int(n)) <= maximum
                        or (key == "BYMONTH" and int(n) < 0)):
                    raise ValueError(f"{key}が範囲外です")
    weekday = "(MO|TU|WE|TH|FR|SA|SU)"
    if not re.fullmatch(weekday, parts.setdefault("WKST", "MO")):
        raise ValueError("WKSTが不正です")
    for day in parts.get("BYDAY", "MO").split(","):
        m = re.fullmatch(r"([+-]?[0-9]{1,2})?" + weekday, day)
        if not m or (m[1] and (freq not in {"MONTHLY", "YEARLY"} or not 1 <= abs(int(m[1])) <= 53)):
            raise ValueError("BYDAYが不正です")
    if (("BYMONTHDAY" in parts and freq == "WEEKLY") or
            ("BYSETPOS" in parts and not parts.keys() & {"BYDAY", "BYMONTH", "BYMONTHDAY"})):
        raise ValueError("RRULEの組み合わせが不正です")

    count = int(parts.pop("COUNT", "999999999"))
    until = None
    if "UNTIL" in parts:
        raw = parts.pop("UNTIL")
        until = stamp({"VALUE": "DATE"} if start.date_only else {}, raw, start.local.tzinfo)
        if start.floating != until.floating or until.utc < start.utc:
            raise ValueError("UNTILの地域指定または順序が不正です")
    wall = start.local.replace(tzinfo=None)
    pattern = ";".join(f"{k}={v}" for k, v in parts.items())
    if "BYMONTH" in parts and wall.month not in map(int, parts["BYMONTH"].split(",")):
        raise ValueError("DTSTARTがBYMONTHに一致しません")
    if "BYMONTHDAY" in parts:
        negative = wall.day - monthrange(wall.year, wall.month)[1] - 1
        if {wall.day, negative}.isdisjoint(map(int, parts["BYMONTHDAY"].split(","))):
            raise ValueError("DTSTARTがBYMONTHDAYに一致しません")
    sequence = rrulestr(pattern, dtstart=wall)
    if next(iter(sequence.replace(until=wall)), None) != wall:
        raise ValueError("DTSTARTがRRULEに一致しません")
    if start.utc >= limit:
        return
    horizon = min(limit, until.utc) if until else limit
    # UTCと現地の差は24時間未満。重複する現地時刻でも最後にUTCで判定する。
    last = min(horizon.replace(tzinfo=None), datetime.max - DAY) + DAY
    for local in sequence.replace(until=last):
        value = local.replace(tzinfo=start.local.tzinfo)
        if not exists(value):
            continue
        utc = value.astimezone(UTC)
        if utc >= limit or (until and utc > until.utc):
            return
        yield value
        count -= 1
        if not count:
            return


def included(event):
    status = single(event, "STATUS", "CONFIRMED").upper()
    transp = single(event, "TRANSP", "OPAQUE").upper()
    if status not in {"CANCELLED", "TENTATIVE", "CONFIRMED"} or transp not in {"TRANSPARENT", "OPAQUE"}:
        raise ValueError("STATUSまたはTRANSPが不正です")
    return status != "CANCELLED" and transp != "TRANSPARENT"


def dates(event, key, start, default):
    for params, values in event[key]:
        for value in values.split(","):
            current = stamp(params, value, default)
            if current.date_only != start.date_only:
                raise ValueError(f"{key}とDTSTARTの型が異なります")
            yield current.local.astimezone(start.local.tzinfo)


def interval(local, duration):
    days, exact = duration
    end = local + timedelta(days=days) if days else local
    if not exists(end):
        raise ValueError("予定の終了が現地に存在しない時刻です")
    return local.astimezone(UTC), end.astimezone(UTC) + exact


def series(master, changes, default, limit):
    busy = included(master)
    if single(master, "STATUS").upper() == "CANCELLED":
        return
    start = field(master, "DTSTART", default)
    span = length(master, start, default)
    excluded = {v.astimezone(UTC) for v in dates(master, "EXDATE", start, default)}
    replaced = set()
    for change in changes:
        if change["RRULE"] or change["EXDATE"] or change["RDATE"]:
            raise ValueError("例外に繰り返しを指定できません")
        original = field(change, "RECURRENCE-ID", default)
        if original.date_only != start.date_only or original.utc in replaced:
            raise ValueError("RECURRENCE-IDの型または重複が不正です")
        replaced.add(original.utc)
        if not included(change):
            continue
        moved = field(change, "DTSTART", default)
        if change["DTEND"] or change["DURATION"] or moved.date_only != start.date_only:
            duration = length(change, moved, default)
        else:
            duration = span
        yield interval(moved.local, duration)
    if not busy:
        return
    excluded.update(replaced)
    additional = list(dates(master, "RDATE", start, default))
    ordinary = rule_dates(single(master, "RRULE"), start, limit) if master["RRULE"] else [start.local]
    for source in (ordinary, additional):
        for local in source:
            if local.astimezone(UTC) not in excluded:
                yield interval(local, span)


def calendar(data, default, limit):
    groups = defaultdict(list)
    for event in components(data):
        if not event["UID"]:
            raise ValueError("UIDがありません")
        groups[single(event, "UID")].append(event)
    remaining = 200_000
    for events in groups.values():
        masters = [ev for ev in events if not ev["RECURRENCE-ID"]]
        changes = [ev for ev in events if ev["RECURRENCE-ID"]]
        if len(masters) != 1:
            raise ValueError("同じUIDの親予定が重複または欠落しています")
        for item in series(masters[0], changes, default, limit):
            remaining -= 1
            if remaining < 0:
                raise ValueError("1ファイルの展開数が20万件を超えました")
            yield item
