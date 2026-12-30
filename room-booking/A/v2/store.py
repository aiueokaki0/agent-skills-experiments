import json
import sqlite3
import unicodedata
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
ROOMS = json.loads((ROOT / "rooms.json").read_text(encoding="utf-8"))
TIMES = [f"{m // 60:02}:{m % 60:02}" for m in range(480, 1261, 15)]
JST = timezone(timedelta(hours=9))


def now():
    return datetime.now(JST)


def connect(path):
    db = sqlite3.connect(path)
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
                db.execute("DELETE FROM bookings WHERE id=?", (key,))
                return
            if (old["day"], old["start"]) < current_minute():
                raise Invalid("利用中の予約は変更できません。終了する場合は取り消してください。")

        room, day, start, end, name, title = (
            form.get(k, "").strip() for k in ("room", "day", "start", "end", "name", "title")
        )
        validate_slot(day, start, end)
        if room not in ROOMS:
            raise Invalid("会議室を選んでください。")
        if not name or len(name) > 40 or len(title) > 80:
            raise Invalid("予約者は1〜40文字、件名は80文字以内で入力してください。")
        overlaps = db.execute("""
            SELECT room,start,end,owner,name FROM bookings
            WHERE day=? AND start < ? AND end > ? AND id != ?
            ORDER BY start
        """, (day, end, start, key))
        person = name_key(name)
        occupied = None
        for row in overlaps:
            slot = f'{row["start"]}〜{row["end"]}'
            if row["owner"] == owner or name_key(row["name"]) == person:
                who = "このブラウザ" if row["owner"] == owner else "同じ予約者名"
                other = ROOMS[row["room"]]["name"]
                raise Conflict(f"{who}で「{other}」を {slot} に予約済みです。"
                               "時間をずらすか、部屋を移す場合は元の予約を変更してください。")
            if row["room"] == room:
                occupied = slot
        if occupied:
            raise Conflict(f"{occupied} は予約済みです。別の部屋か時間を選んでください。")
        values = (room, day, start, end, name, title)
        if key:
            db.execute("""
                UPDATE bookings SET room=?,day=?,start=?,end=?,name=?,title=?,revision=revision+1
                WHERE id=?
            """, (*values, key))
        else:
            db.execute("""
                INSERT INTO bookings(room,day,start,end,name,title,owner) VALUES(?,?,?,?,?,?,?)
            """, (*values, owner))
