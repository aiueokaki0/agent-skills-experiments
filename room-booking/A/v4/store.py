import json
import sqlite3
import unicodedata
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import NamedTuple

ROOT = Path(__file__).resolve().parent
ROOMS = json.loads((ROOT / "rooms.json").read_text(encoding="utf-8"))
TIMES = [f"{m // 60:02}:{m % 60:02}" for m in range(480, 1261, 15)]
MAX_WEEKS = 52
JST = timezone(timedelta(hours=9))


def now():
    return datetime.now(JST)


def connect(path):
    db = sqlite3.connect(path)
    db.execute("PRAGMA foreign_keys=ON")
    db.row_factory = sqlite3.Row
    return db


def initialize(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS bookings (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            room TEXT NOT NULL, day TEXT NOT NULL,
            start TEXT NOT NULL, end TEXT NOT NULL,
            name TEXT NOT NULL, title TEXT NOT NULL,
            owner TEXT NOT NULL, revision INTEGER NOT NULL DEFAULT 1
        );
        CREATE TABLE IF NOT EXISTS weekly (
            booking_id INTEGER PRIMARY KEY REFERENCES bookings(id) ON DELETE CASCADE,
            series INTEGER NOT NULL
        );
        CREATE INDEX IF NOT EXISTS schedule ON bookings(day,room,start);
    """)


class Invalid(ValueError):
    pass


class Conflict(Invalid):
    pass


def validate_slot(day, start, end):
    try:
        parsed = date.fromisoformat(day)
    except ValueError:
        raise Invalid("日付を確認してください。") from None
    if parsed.isoformat() != day or not now().date() <= parsed <= date(9999, 12, 30):
        raise Invalid("今日以降の日付を選んでください。")
    if start not in TIMES or end not in TIMES or start >= end:
        raise Invalid("開始より後の終了時刻を選んでください。利用時間は 08:00〜21:00 です。")
    if (day, start) < current_minute():
        raise Invalid("開始時刻を過ぎました。これからの時間を選んでください。")


def current_minute():
    t = now()
    return t.date().isoformat(), t.strftime("%H:%M")


def owned(db, owner, key):
    row = db.execute("SELECT * FROM bookings WHERE id=? AND owner=?", (key, owner)).fetchone()
    if not row:
        raise Conflict("このブラウザで管理できる予約が見つかりません。")
    if (row["day"], row["end"]) <= current_minute():
        raise Invalid("終了した予約です。")
    return row


def name_key(name):
    return "".join(unicodedata.normalize("NFKC", name).casefold().split())


def check_available(db, owner, booking, key, allow_parallel):
    overlaps = db.execute("""
        SELECT room,start,end,owner,name FROM bookings
        WHERE day=? AND start < ? AND end > ? AND id != ?
        ORDER BY (room=?) DESC, start
    """, (booking.day, booking.end, booking.start, key, booking.room))
    for row in overlaps:
        slot = f'{row["start"]}〜{row["end"]}'
        if row["room"] == booking.room:
            raise Conflict(f"{slot} は予約済みです。別の部屋か時間を選んでください。")
        if allow_parallel:
            continue
        if row["owner"] == owner or name_key(row["name"]) == name_key(booking.name):
            who = "このブラウザ" if row["owner"] == owner else "同じ予約者名"
            other = ROOMS[row["room"]]["name"]
            raise Conflict(f"{who}で「{other}」を {slot} に予約済みです。"
                           "代理予約などの場合は「別室の同時予約」で「許可する」を選んでください。")


class Booking(NamedTuple):
    room: str
    day: str
    start: str
    end: str
    name: str
    title: str


def check_schedule(db, owner, entries, allow_parallel):
    conflicts = []
    for key, booking in entries:
        try:
            check_available(db, owner, booking, key, allow_parallel)
        except Conflict as error:
            conflicts.append(f"{booking.day}　{error}")
    if conflicts:
        raise Conflict("予約は保存されていません。 " + " / ".join(conflicts))


def plan(db, owner, form, key=""):
    room, day, start, end, name, title = (
        form.get(k, "").strip() for k in ("room", "day", "start", "end", "name", "title")
    )
    validate_slot(day, start, end)
    if room not in ROOMS:
        raise Invalid("会議室を選んでください。")
    if not name or len(name) > 40 or len(title) > 80:
        raise Invalid("予約者は1〜40文字、件名は80文字以内で入力してください。")
    count = form.get("weeks", "1")
    if count not in {str(n) for n in range(1, MAX_WEEKS + 1)}:
        raise Invalid(f"予約回数は1〜{MAX_WEEKS}回で選んでください。")
    if key and count != "1":
        raise Invalid("変更できるのは選んだ1回だけです。")
    first = date.fromisoformat(day)
    if (date(9999, 12, 30) - first).days < (int(count) - 1) * 7:
        raise Invalid("最終日が予約できる範囲を超えています。")
    dates = [str(first + timedelta(weeks=i)) for i in range(int(count))]
    bookings = [Booking(room, occurrence, start, end, name, title) for occurrence in dates]
    check_schedule(db, owner, ((key, b) for b in bookings), form.get("parallel") == "yes")
    return bookings


def remaining(db, owner, row):
    return db.execute("""
        SELECT b.* FROM bookings b JOIN weekly w ON b.id=w.booking_id
        WHERE w.series=(SELECT series FROM weekly WHERE booking_id=?)
        AND b.owner=? AND (b.day,b.start) >= (?,?)
        ORDER BY b.day,b.start,b.id
    """, (row["id"], owner, row["day"], row["start"])).fetchall()


def snapshot(rows):
    return ",".join(f'{r["id"]}:{r["revision"]}' for r in rows)


def change(db, owner, form, cancel=False):
    if not owner:
        raise Invalid("Cookie を有効にしてから開き直してください。")
    key = form.get("id", "")
    with db:
        db.execute("BEGIN IMMEDIATE")
        if key or cancel:
            old = owned(db, owner, key)
            if str(old["revision"]) != form.get("revision"):
                raise Conflict("予約が変更されています。自分の予約から開き直してください。")
            if cancel:
                targets = [old]
                if "snapshot" in form:
                    targets = remaining(db, owner, old)
                    if not targets or snapshot(targets) != form["snapshot"]:
                        raise Conflict("定例の日程が変わりました。取消対象をもう一度確認してください。")
                db.executemany("DELETE FROM bookings WHERE id=?", [(r["id"],) for r in targets])
                return
            if (old["day"], old["start"]) < current_minute():
                raise Invalid("利用中の予約は変更できません。終了する場合は取り消してください。")

        bookings = plan(db, owner, form, key)
        if key:
            db.execute("""
                UPDATE bookings SET room=?,day=?,start=?,end=?,name=?,title=?,revision=revision+1
                WHERE id=?
            """, (*bookings[0], key))
            return

        series = None
        for values in bookings:
            booking = db.execute("""
                INSERT INTO bookings(room,day,start,end,name,title,owner) VALUES(?,?,?,?,?,?,?)
            """, (*values, owner))
            if len(bookings) > 1:
                series = series or booking.lastrowid
                db.execute("INSERT INTO weekly(booking_id,series) VALUES(?,?)",
                           (booking.lastrowid, series))


def series_targets(db, owner, key):
    first = owned(db, owner, key)
    if (first["day"], first["start"]) < current_minute():
        raise Invalid("開始前の回から選んでください。")
    rows = remaining(db, owner, first)
    if not rows:
        raise Invalid("この予約は定例ではありません。")
    return rows


def reschedule(db, owner, form, *, save=False):
    with db:
        db.execute("BEGIN IMMEDIATE")
        rows = series_targets(db, owner, form.get("id", ""))
        if snapshot(rows) != form.get("snapshot"):
            raise Conflict("定例が変更されています。自分の予約から対象を選び直してください。")
        changes = []
        for row in rows:
            room = form.get("room") or row["room"]
            start = form.get("start") or row["start"]
            end = form.get("end") or row["end"]
            if room not in ROOMS:
                raise Invalid("会議室を選び直してください。")
            validate_slot(row["day"], start, end)
            booking = Booking(room, row["day"], start, end, row["name"], row["title"])
            if (room, start, end) != (row["room"], row["start"], row["end"]):
                changes.append((row, booking))
        if not changes:
            raise Invalid("変更する会議室または時刻を選んでください。")

        db.executemany("""
            UPDATE bookings SET room=?,start=?,end=?,revision=revision+1 WHERE id=?
        """, [(b.room, b.start, b.end, row["id"]) for row, b in changes])
        entries = ((row["id"], booking) for row, booking in changes)
        check_schedule(db, owner, entries, form.get("parallel") == "yes")
        if not save:
            db.rollback()
        return changes
