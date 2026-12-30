"""Shared reservation rules. All wall times are in Japan."""
import sqlite3
from datetime import date, datetime, timedelta, timezone
from contextlib import contextmanager

JST = timezone(timedelta(hours=9))
FEATURES = ("モニター", "ホワイトボード", "Web会議", "プロジェクター")


def now():
    return datetime.now(JST)


def clock(minutes):
    return f"{minutes // 60:02}:{minutes % 60:02}"


class Problem(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def number(value, minimum=1, maximum=999):
    try:
        n = int(value)
        if minimum <= n <= maximum and str(n) == value:
            return n
    except (TypeError, ValueError):
        pass
    raise Problem(f"{minimum}〜{maximum} の整数を入力してください。")


def field(data, key, label, limit, required=True):
    value = data.get(key, "").strip()
    if (required and not value) or len(value) > limit or not value.replace("　", " ").isprintable():
        raise Problem(f"{label}は{limit}文字以内で入力してください。")
    return value


def slot(data):
    try:
        day = date.fromisoformat(data["day"])
        if str(day) != data["day"]:
            raise ValueError
        times = [datetime.strptime(data[k], "%H:%M") for k in ("start", "end")]
    except (KeyError, ValueError):
        raise Problem("日付と開始・終了時刻を確認してください。")
    a, b = [t.hour * 60 + t.minute for t in times]
    if a >= b or a % 15 or b % 15:
        raise Problem("終了は開始より後にし、時刻は15分単位で指定してください。")
    return day, a, b, number(data.get("people"))


@contextmanager
def database(path, write=False):
    db = sqlite3.connect(path, timeout=8)
    db.row_factory = sqlite3.Row
    try:
        with db:
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield db
    finally:
        db.close()


def initialize(path):
    with database(path, True) as db:
        db.execute("""CREATE TABLE IF NOT EXISTS rooms(
            id INTEGER PRIMARY KEY, name TEXT UNIQUE, capacity INTEGER,
            location TEXT, features TEXT, active INTEGER DEFAULT 1, rev INTEGER DEFAULT 1)""")
        db.execute("""CREATE TABLE IF NOT EXISTS reservations(
            id INTEGER PRIMARY KEY AUTOINCREMENT, room INTEGER, day TEXT,
            start INTEGER, end INTEGER, people INTEGER, title TEXT, contact TEXT,
            owner TEXT, rev INTEGER DEFAULT 1)""")
        db.execute("CREATE INDEX IF NOT EXISTS by_day ON reservations(day,room,start)")
        db.execute("CREATE INDEX IF NOT EXISTS by_owner ON reservations(owner,day)")
        if not db.execute("SELECT 1 FROM rooms").fetchone():
            db.executemany("INSERT INTO rooms(name,capacity,location,features) VALUES(?,?,?,?)", [
                ("青葉", 4, "2F 東", "モニター ホワイトボード"),
                ("朝凪", 6, "2F 西", "モニター Web会議"),
                ("木立", 8, "3F 東", "モニター Web会議 ホワイトボード"),
                ("大空", 16, "3F 南", "プロジェクター Web会議 ホワイトボード")])


def lookup(db, table, key):
    row = db.execute(f"SELECT * FROM {table} WHERE id=?", (number(key,1,2**63-1),)).fetchone()
    if not row:
        raise Problem("対象が見つかりません。最新の予定を確認してください。", 404)
    return row


def authorized(db, key, owner, admin):
    r = lookup(db, "reservations", key)
    if not admin and r["owner"] != owner:
        raise Problem("操作できるのは予約したブラウザまたは管理者です。", 403)
    return r


def current(row, data):
    if str(row["rev"]) != data.get("rev"):
        raise Problem("別の操作で更新されました。最新の内容を確認してください。", 409)


def overlaps(db, room, day, start, end, exclude=0):
    return db.execute("""SELECT 1 FROM reservations WHERE room=? AND day=?
        AND start<? AND end>? AND id<>?""", (room, str(day), end, start, exclude)).fetchone()


def reserve(db, data, owner, admin=False, cancel=False):
    key = data.get("id")
    old = authorized(db, key, owner, admin) if key or cancel else None
    if old:
        current(old, data)
    t = now()
    if old and (old["day"], old["end"]) <= (str(t.date()), t.hour*60+t.minute):
        raise Problem("終了済みの予約です。")
    if cancel:
        db.execute("DELETE FROM reservations WHERE id=?", (old["id"],))
        return
    day, a, b, count = slot(data)
    room = lookup(db, "rooms", data.get("room"))
    instant = (t.date(), t.hour*60+t.minute)
    if (day, a) < instant:
        unchanged = old and (old["day"],old["start"],old["room"]) == (str(day),a,room["id"])
        if not unchanged or (day, b) <= instant:
            raise Problem("過去の時間には予約できません。進行中の予約は開始日時と会議室を維持し、終了を未来にしてください。")
    if not room["active"] or count > room["capacity"]:
        raise Problem("会議室が利用停止中か、定員を超えています。")
    if overlaps(db, room["id"], day, a, b, old["id"] if old else 0):
        raise Problem("この時間に別の予約があります。空き状況を再確認してください。", 409)
    values = (room["id"], str(day), a, b, count,
              field(data, "title", "件名", 50, False) or "会議",
              field(data, "contact", "予約者名", 30))
    if old:
        db.execute("""UPDATE reservations SET room=?,day=?,start=?,end=?,people=?,
                   title=?,contact=?,rev=rev+1 WHERE id=?""", (*values, old["id"]))
        return old["id"]
    return db.execute("""INSERT INTO reservations(room,day,start,end,people,title,contact,owner)
                         VALUES(?,?,?,?,?,?,?,?)""", (*values, owner)).lastrowid


def save_room(db, data):
    capacity = number(data.get("capacity"))
    values = (field(data,"name","会議室名",30), capacity,
              field(data,"location","場所",40,False),
              " ".join(f for f in FEATURES if f in data), int("active" in data))
    try:
        if data.get("id"):
            room = lookup(db,"rooms",data["id"])
            current(room, data)
            t = now()
            if db.execute("""SELECT 1 FROM reservations WHERE room=?
                    AND (day>? OR (day=? AND end>?)) AND (people>? OR ?=0)""",
                    (room["id"],str(t.date()),str(t.date()),t.hour*60+t.minute,
                     capacity,values[-1])).fetchone():
                raise Problem("進行中または今後の予約に影響します。先に予約を変更してください。",409)
            db.execute("""UPDATE rooms SET name=?,capacity=?,location=?,features=?,
                        active=?,rev=rev+1 WHERE id=?""", (*values,room["id"]))
        else:
            db.execute("INSERT INTO rooms(name,capacity,location,features,active) VALUES(?,?,?,?,?)",values)
    except sqlite3.IntegrityError:
        raise Problem("同じ名前の会議室があります。",409)
