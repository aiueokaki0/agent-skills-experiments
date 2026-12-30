"""Read the scheduling subset of iCalendar. No URI resolution."""
import io
import re
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from dateutil.rrule import rrulestr
from dateutil.tz import tzical

UTC = timezone.utc
DAY = timedelta(days=1)


class CalendarError(ValueError):
    pass


def check(ok, message="ICS の書式が不正です"):
    if not ok:
        raise CalendarError(message)


def parse(text):
    stack, events, zones, header = [], [], [], defaultdict(list)
    ended = False
    for line in re.sub(r"\r?\n[ \t]", "", text).splitlines():
        if not line:
            continue
        name = re.split("[;:]", line, maxsplit=1)[0].upper()
        check(":" in line and not ended)
        value = line.partition(":")[2]
        if name == "BEGIN":
            kind = value.upper()
            check((stack and kind != "VCALENDAR") or (not stack and kind == "VCALENDAR"))
            check(kind != "VFREEBUSY", "VFREEBUSY は未対応です")
            if kind == "VEVENT":
                check(stack == ["VCALENDAR"])
                events.append(defaultdict(list))
            if kind == "VTIMEZONE":
                check(stack == ["VCALENDAR"])
                zones.append([])
            stack.append(kind)
        check(stack)
        if "VTIMEZONE" in stack:
            if not name.startswith("X-") and name not in ("TZURL", "LAST-MODIFIED"):
                zones[-1].append(line)
        elif stack == ["VCALENDAR", "VEVENT"] and name in {
            "DTSTART", "DTEND", "DURATION", "UID", "RRULE", "RDATE", "EXDATE",
            "RECURRENCE-ID", "TRANSP", "STATUS", "EXRULE", "X-MICROSOFT-CDO-BUSYSTATUS"
        }:
            parts = re.split(r':(?=(?:[^"]*"[^"]*")*[^"]*$)', line, maxsplit=1)
            check(len(parts) == 2)
            params = {}
            for pair in parts[0].split(";")[1:]:
                k, v = pair.split("=", 1)
                params[k.upper()] = v.strip('"')
            events[-1][name].append((params, parts[1]))
        elif stack == ["VCALENDAR"] and name == "X-WR-TIMEZONE":
            header[name].append(({}, value))
        if name == "END":
            check(stack.pop() == value.upper())
            ended = not stack
    check(ended and not stack, "VCALENDAR が未完です")
    check(events, "VEVENT がありません。空のカレンダーは入力から除いてください")
    return events, zones, one(header, "X-WR-TIMEZONE")[1]


def one(event, key):
    items = event.get(key, [])
    check(len(items) <= 1, key + " が重複しています")
    return items[0] if items else ({}, "")


def zone(name, definitions):
    try:
        return ZoneInfo(name)
    except ZoneInfoNotFoundError:
        for lines in definitions:
            if "TZID:" + name in lines:
                return tzical(io.StringIO("\n".join(lines))).get(name)
        raise CalendarError("未対応のタイムゾーンです") from None


def instant(field, default, definitions):
    params, raw = field
    check("RANGE" not in params, "RANGE 指定は未対応です")
    day = bool(re.fullmatch(r"\d{8}", raw))
    check(day or re.fullmatch(r"\d{8}T\d{6}Z?", raw), "日時形式に対応していません")
    check(params.get("VALUE", "DATE" if day else "DATE-TIME").upper()
          == ("DATE" if day else "DATE-TIME"))
    tz = default
    if raw.endswith("Z"):
        check("TZID" not in params)
        tz = UTC
    elif "TZID" in params:
        tz = zone(params["TZID"], definitions)
    return datetime.strptime(raw.rstrip("Z"), "%Y%m%d" if day else "%Y%m%dT%H%M%S").replace(tzinfo=tz), day


def duration(raw):
    match = re.fullmatch(r"\+?P(?:(\d+)W|(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?)", raw)
    check(match and not raw.endswith("T"), "DURATION が不正です")
    w, d, h, m, s = map(int, match.groups("0"))
    return timedelta(days=w*7+d), timedelta(hours=h, minutes=m, seconds=s)


def repeat(raw, start, day, upper):
    pairs = raw.upper().split(";")
    fields = dict(p.split("=", 1) for p in pairs)
    check(len(fields) == len(pairs) and fields.get("FREQ") in
          {"DAILY", "WEEKLY", "MONTHLY", "YEARLY", "HOURLY"}, "未対応の繰り返し規則です")
    check(int(fields.get("INTERVAL", 1)) > 0)
    check(not day or not fields.keys() & {"BYHOUR", "BYMINUTE", "BYSECOND"})
    check(not day or fields["FREQ"] != "HOURLY")
    count = int(fields.pop("COUNT", "1000000000"))
    check(count > 0 and ("COUNT" not in raw.upper() or "UNTIL" not in fields))
    until = fields.pop("UNTIL", None)
    if until:
        limit, is_day = instant(({}, until), start.tzinfo, [])
        check(is_day == day)
        upper = min(upper, limit.astimezone(UTC))
    rule = rrulestr(";".join(f"{k}={v}" for k, v in fields.items()), dtstart=start)
    for index, item in enumerate(rule):
        check(index < 200000, "繰り返しが多すぎます")
        utc = item.astimezone(UTC)
        if utc > upper:
            break
        if utc.astimezone(item.tzinfo) != item:
            continue
        yield item
        count -= 1
        if not count:
            break


def intervals(text, fallback, lower, upper, override=None):
    events, definitions, header = parse(text)
    default = override or (zone(header, definitions) if header else fallback)

    def read(field):
        return instant(field, default, definitions)

    seen = set()
    exceptions = defaultdict(set)
    for i, event in enumerate(events):
        uid = one(event, "UID")[1] or i
        rid = None
        if "RECURRENCE-ID" in event:
            check(isinstance(uid, str), "例外には UID が必要です")
            rid = read(one(event, "RECURRENCE-ID"))[0].astimezone(UTC)
            exceptions[uid].add(rid)
        check((uid, rid) not in seen, "同じ予定の複数版が含まれています")
        seen.add((uid, rid))

    for i, event in enumerate(events):
        if (one(event, "STATUS")[1].upper() == "CANCELLED" or
                one(event, "TRANSP")[1].upper() == "TRANSPARENT" or
                one(event, "X-MICROSOFT-CDO-BUSYSTATUS")[1].upper() == "FREE"):
            continue
        check("EXRULE" not in event, "EXRULE は未対応です")
        start, day = read(one(event, "DTSTART"))
        if "RECURRENCE-ID" in event:
            check(not event.keys() & {"RRULE", "EXDATE", "RDATE"}, "例外の再繰り返しは未対応です")
        nominal, exact = DAY if day else timedelta(), timedelta()
        if "DTEND" in event:
            check("DURATION" not in event)
            end, end_day = read(one(event, "DTEND"))
            check(day == end_day)
            delta = end.astimezone(UTC) - start.astimezone(UTC)
            check(delta >= timedelta(), "終了が開始より前です")
            if day:
                nominal = end - start
            else:
                exact = delta
        elif "DURATION" in event:
            nominal, exact = duration(one(event, "DURATION")[1])
            check(not day or not exact)
        starts = {start.astimezone(UTC): start}
        excluded = set()
        if "RECURRENCE-ID" not in event:
            excluded.update(exceptions[one(event, "UID")[1] or i])
            if "RRULE" in event:
                for item in repeat(one(event, "RRULE")[1], start, day, upper):
                    starts[item.astimezone(UTC)] = item
            for key in ("EXDATE", "RDATE"):
                for params, values in event.get(key, []):
                    for raw in values.split(","):
                        item, is_day = read((params, raw))
                        check(day == is_day)
                        if key == "EXDATE":
                            excluded.add(item.astimezone(UTC))
                        else:
                            starts[item.astimezone(UTC)] = item
        for a, local in starts.items():
            if a in excluded:
                continue
            b = (local + nominal).astimezone(UTC) + exact
            if b > lower and a < upper and b > a:
                yield max(a, lower), min(b, upper)
