"""Shared reservation rules. All wall times are in Japan."""
import secrets
import sqlite3
import unicodedata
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
        columns = {col["name"] for col in db.execute("PRAGMA table_info(reservations)")}
        if "proxy" not in columns:
            db.execute("ALTER TABLE reservations ADD COLUMN proxy INTEGER NOT NULL DEFAULT 0")
        if "series" not in columns:
            db.execute("ALTER TABLE reservations ADD COLUMN series TEXT")
        db.execute("CREATE INDEX IF NOT EXISTS by_series ON reservations(series,day)")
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


def contact_key(name):
    # Compare legacy rows in place, keeping the original spelling for display.
    return "".join(unicodedata.normalize("NFKC", name).casefold().split())


class PersonConflict(Problem):
    def __init__(self, row, same_owner, can_edit):
        when = f'{row["day"]} {clock(row["start"])}〜{clock(row["end"])}'
        reason = "同じブラウザ" if same_owner else "同じ予約者名"
        advice = "時間をずらすか、既存の予約を変更してください。"
        if not same_owner:
            advice = ("別の方なら部署名などを添えてください。ご自身の予約なら"
                      "元のブラウザか管理者から変更できます。")
        super().__init__(f'{reason}で {when} に「{row["name"]}」を予約済みです。'
                         f'今回の操作は保存されていません。{advice}別室を同時に取る場合は「代理予約」を選んでください。', 409)
        self.edit_id = row["id"] if can_edit else None


def check_person(db, day, start, end, owner, contact, exclude, admin):
    rows = db.execute("""SELECT r.id,r.owner,r.day,r.start,r.end,r.contact,rooms.name
        FROM reservations r JOIN rooms ON rooms.id=r.room
        WHERE r.proxy=0 AND r.day=? AND r.start<? AND r.end>? AND r.id<>?
        ORDER BY r.owner=? DESC,r.start,r.id""", (str(day),end,start,exclude,owner))
    key = contact_key(contact)
    for row in rows:
        same_owner = row["owner"] == owner
        if same_owner or contact_key(row["contact"]) == key:
            raise PersonConflict(row, same_owner, same_owner or admin)


def personal_schedule(db, owner, t):
    # v1 may have left overlapping rows. Never change them on read or startup.
    db.create_function("contact_key", 1, contact_key, deterministic=True)
    return db.execute("""SELECT r.*,rooms.name, EXISTS(
            SELECT 1 FROM reservations other
            WHERE r.proxy=0 AND other.proxy=0 AND other.day=r.day AND other.id<>r.id AND other.start<r.end
            AND other.end>r.start AND (other.day>? OR other.end>?)
            AND (other.owner=r.owner OR contact_key(other.contact)=contact_key(r.contact))
        ) AS conflict FROM reservations r JOIN rooms ON rooms.id=r.room
        WHERE r.owner=? AND (r.day>? OR (r.day=? AND r.end>?)) ORDER BY r.day,r.start""",
        (str(t.date()),t.hour*60+t.minute,owner,str(t.date()),str(t.date()),t.hour*60+t.minute))


def reserve(db, data, owner, admin=False, cancel=False, *, preview=False, series=None):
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
    exclude = old["id"] if old else 0
    if overlaps(db, room["id"], day, a, b, exclude):
        raise Problem("この時間に別の予約があります。空き状況を再確認してください。", 409)
    contact = field(data, "contact", "予約者名", 30)
    # Past overlaps imported from v1 cannot be changed by extending a meeting.
    remaining_start = max(a, instant[1]) if day == instant[0] else a
    proxy = data.get("proxy") == "1"
    if not proxy:
        check_person(db, day, remaining_start, b, old["owner"] if old else owner, contact, exclude, admin)
    values = (room["id"], str(day), a, b, count,
              field(data, "title", "件名", 50, False) or "会議",
              contact, int(proxy))
    if preview:
        return
    if old:
        db.execute("""UPDATE reservations SET room=?,day=?,start=?,end=?,people=?,
                   title=?,contact=?,proxy=?,rev=rev+1 WHERE id=?""", (*values, old["id"]))
        return old["id"]
    return db.execute("""INSERT INTO reservations(room,day,start,end,people,title,contact,proxy,owner,series)
                         VALUES(?,?,?,?,?,?,?,?,?,?)""", (*values, owner,series)).lastrowid


def weekly_plan(db, data, owner, admin, weeks):
    if data.get("id") or "scope" in data:
        raise Problem("繰り返しは新規予約で指定してください。")
    first = slot(data)[0]
    if first < now().date():
        raise Problem("初回は今日以降を選んでください。")
    try:
        dates = [str(first + timedelta(weeks=n)) for n in range(weeks)]
    except OverflowError:
        raise Problem("繰り返しの最終日が指定可能な日付を超えます。")
    plan = []
    for day in dates:
        error = ""
        try:
            reserve(db, dict(data,day=day), owner, admin, preview=True)
        except Problem as problem:
            if problem.status != 409:
                raise
            error = str(problem)
        plan.append((day, error, data.get("skip_"+day)=="1"))
    if all(skip for _,_,skip in plan):
        raise Problem("予約する日を1日以上残してください。")
    return plan


def create_series(db, data, owner, admin, plan):
    # The write transaction covers both the conflict check and all inserts.
    series = secrets.token_hex(16)
    keys = [reserve(db, dict(data,day=day), owner, admin, series=series)
            for day,_,skip in plan if not skip]
    return keys[0]


def members(db, row, scope="all"):
    if not row["series"]:
        raise Problem("定例予約ではありません。")
    rows = db.execute("""SELECT r.*,rooms.name FROM reservations r JOIN rooms ON rooms.id=r.room
        WHERE series=? AND owner=? ORDER BY day,start,r.id""",
        (row["series"], row["owner"])).fetchall()
    if scope == "following":
        return [r for r in rows if r["day"] >= row["day"]]
    if scope == "upcoming":
        t = now()
        instant = (str(t.date()), t.hour*60+t.minute)
        future = [r for r in rows if (r["day"],r["start"]) > instant]
        if not any(r["id"] == row["id"] for r in future):
            raise Problem("開始時刻を過ぎました。今後の予約から開き直してください。",409)
        return future
    return rows


def editable_values(row):
    return dict(room=str(row["room"]), start=clock(row["start"]), end=clock(row["end"]),
                contact=row["contact"], people=str(row["people"]), title=row["title"],
                proxy=str(row["proxy"]))


def series_changes(first, data):
    before = editable_values(first)
    changes = {}
    for key, value in before.items():
        new = data.get(key, "0" if key == "proxy" else "")
        if new != value or (key == "room" and "align_room" in data):
            changes[key] = new
    # Start and end are one time range. Keep both when only changing the room.
    if "align_time" in data or "start" in changes or "end" in changes:
        changes.update(start=data.get("start",""),end=data.get("end",""))
    return changes


def snapshot(rows):
    return ",".join(f'{r["id"]}-{r["rev"]}' for r in rows)


def update_series(db, data, owner, admin, cancel):
    first = authorized(db,data.get("id"),owner,admin)
    current(first,data)
    rows = members(db,first,data["scope"])
    if data.get("snapshot") != snapshot(rows):
        raise Problem("定例予約が更新されました。対象の一覧を再確認してください。",409)
    if not cancel and data.get("day") != first["day"]:
        raise Problem("日付を移動するには今回のみを選んでください。")
    changes = {} if cancel else series_changes(first,data)
    if not cancel and not changes:
        raise Problem("変更する項目を入力するか、部屋・時間をそろえる項目を選んでください。")
    for row in rows:
        occurrence = editable_values(row)
        occurrence.update(changes)
        occurrence.update(id=str(row["id"]),rev=str(row["rev"]),day=row["day"])
        try:
            reserve(db,occurrence,owner,admin,cancel)
        except Problem as error:
            raise Problem(f'{row["day"]} の処理ができず、全件を元のままにしました。{error}',
                          error.status) from error
    return None if cancel else first["id"]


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
