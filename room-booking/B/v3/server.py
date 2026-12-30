from page import render
import hashlib
import json
import re
import sqlite3
import unicodedata
from contextlib import closing
from datetime import datetime, timedelta, timezone, date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit, parse_qs

ROOT = Path(__file__).resolve().parent
DATABASE = ROOT / 'schedule.sqlite3'
JST = timezone(timedelta(hours=9))
ROOMS = json.loads((ROOT / 'rooms.json').read_text())
CAPACITY = {r['id']: r['capacity'] for r in ROOMS}
if not ROOMS or len(CAPACITY) != len(ROOMS) or any(
    not isinstance(r['id'], str) or not r['id'] or
    type(r['capacity']) is not int or r['capacity'] < 1 or
    not all(isinstance(r[k], str) and r[k].strip() for k in ('name', 'floor')) or
    not isinstance(r['equipment'], list) or
    not all(isinstance(e, str) for e in r['equipment']) for r in ROOMS
):
    raise ValueError('rooms.json の内容を確認してください')


def initialize():
    with closing(sqlite3.connect(DATABASE)) as db:
        db.execute('''CREATE TABLE IF NOT EXISTS bookings (
            id INTEGER PRIMARY KEY AUTOINCREMENT, day TEXT, room TEXT,
            start INTEGER, end INTEGER, people INTEGER, title TEXT, name TEXT,
            owner TEXT, version INTEGER DEFAULT 1)''')
        db.execute('CREATE INDEX IF NOT EXISTS slots ON bookings(day, room)')
        db.commit()


class Problem(Exception):
    pass


def require(condition, message, status=400):
    if not condition:
        raise Problem(status, message)


def day_string(value):
    try:
        if date.fromisoformat(value).isoformat() == value:
            return value
    except (ValueError, TypeError):
        pass
    raise Problem(400, '日付を確認してください')


def field(data, key, limit):
    value = data.get(key)
    require(isinstance(value, str) and 0 < len(value.strip()) <= limit,
            '予約名は40文字、予約者は20文字以内で入力してください')
    return value.strip()


def person_key(name):
    return ''.join(unicodedata.normalize('NFKC', name).casefold().split())


def clock(minutes):
    return f'{minutes // 60:02d}:{minutes % 60:02d}'


def check_conflicts(db, day, room, start, end, name, key):
    # Read existing names directly so bookings made before this check also count.
    person = person_key(name)
    overlaps = db.execute('''SELECT room, start, end, name FROM bookings
                             WHERE day=? AND start<? AND end>? AND id<>?
                             ORDER BY start, id''', (day, end, start, key))
    for other in overlaps:
        if person_key(other['name']) == person:
            label = next((r['name'] for r in ROOMS if r['id'] == other['room']), '登録終了の会議室')
            when = f"{clock(other['start'])}〜{clock(other['end'])}"
            raise Problem(409, f'同じ予約者の予約があります（{day} {when}・{label}）。'
                               '時間を変更してください。部屋を移す場合は元の予約を編集してください。')
        require(other['room'] != room, 'この時間は予約済みです。時間か会議室を変更してください', 409)


def weekly_days(day, weeks, skip):
    first = date.fromisoformat(day)
    try:
        days = [(first + timedelta(weeks=i)).isoformat() for i in range(weeks)]
    except OverflowError:
        raise Problem(400, '最終回が日付の範囲を超えます')
    require(isinstance(skip, list) and all(d in days for d in skip)
            and len(set(skip)) == len(skip) and len(skip) < weeks,
            '予約する日を1日以上選択してください')
    return [d for d in days if d not in skip]


def schedule(db, owner, day):
    now = datetime.now(JST)
    today = now.date().isoformat()
    minute = now.hour * 60 + now.minute
    if day == 'mine':
        where = 'owner=? AND (day>? OR (day=? AND end>?))'
        args = (owner, today, today, minute)
    else:
        where = 'day=?'
        args = (day_string(day),)
    rows = db.execute(f'''SELECT id, day, room, start, end, people, title, name,
                          version, owner=? AS mine FROM bookings
                          WHERE {where} ORDER BY day,start,room''', (owner, *args))
    return dict(rooms=ROOMS, today=today, minute=minute,
                bookings=[dict(row) for row in rows])


def change(db, owner, data):
    require(isinstance(data, dict), '入力を確認してください')
    action = data.get('action')
    require(action in ('add', 'edit', 'cancel'), '操作を確認してください')
    weeks = data.get('weeks', 1)
    skip = data.get('skip', [])
    require(type(weeks) is int and 1 <= weeks <= 52, '予約回数は1〜52回で指定してください')
    require(action == 'add' or (weeks == 1 and skip == []), '繰り返しは新規予約でのみ指定できます')
    db.execute('BEGIN IMMEDIATE')
    now = datetime.now(JST)
    today = now.date().isoformat()
    minute = now.hour * 60 + now.minute
    key = 0
    if action != 'add':
        key = data.get('id')
        require(type(key) is int and 0 < key < 2**63, '予約番号が不正です')
        row = db.execute('SELECT * FROM bookings WHERE id=?', (key,)).fetchone()
        require(row is not None, '予約はすでに取り消されています', 404)
        require(row['owner'] == owner, '予約したブラウザで操作してください', 403)
        require(row['version'] == data.get('version'), '予約が変更されました。再読込してください', 409)
        require((row['day'], row['start']) > (today, minute), '開始後は変更できません')
        if action == 'cancel':
            db.execute('DELETE FROM bookings WHERE id=?', (key,))
            return []
    day = day_string(data.get('day'))
    room = data.get('room')
    require(isinstance(room, str) and room in CAPACITY, '会議室を選んでください')
    start, end, people = (data.get(k) for k in ('start', 'end', 'people'))
    require(type(start) is int and type(end) is int and
            480 <= start < end <= 1200 and start % 30 == end % 30 == 0,
            '8時から20時の間で終了を開始より後に設定してください')
    require((day, start) > (today, minute), '未来の時間を選んでください')
    require(type(people) is int and 1 <= people <= CAPACITY[room], '人数が定員の範囲外です')
    name = field(data, 'name', 20)
    details = (room, start, end, people, field(data, 'title', 40), name)
    days = weekly_days(day, weeks, skip)
    conflicts = []
    for occurrence in days:
        try:
            check_conflicts(db, occurrence, room, start, end, name, key)
        except Problem as exc:
            if weeks == 1 or exc.args[0] != 409:
                raise
            reason = exc.args[1]
            conflicts.append(reason if occurrence in reason else occurrence + ' ' + reason)
    if conflicts:
        raise Problem(409, '今回は1件も登録していません。重複日を外すか、条件を変更してください。'
                      + '\n' + '\n'.join(conflicts))
    if key:
        db.execute('''UPDATE bookings SET day=?,room=?,start=?,end=?,people=?,
                      title=?,name=?,version=version+1 WHERE id=?''', (day, *details, key))
    else:
        db.executemany('''INSERT INTO bookings(day,room,start,end,people,title,name,owner)
                          VALUES(?,?,?,?,?,?,?,?)''',
                       [(d, *details, owner) for d in days])
    return days


class Handler(BaseHTTPRequestHandler):
    def respond(self, status, payload, mime='application/json'):
        body = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        self.send_response(status)
        self.send_header('Content-Type', mime + '; charset=utf-8')
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Content-Security-Policy', "default-src 'self'; frame-ancestors 'none'")
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def api(self, write):
        try:
            token = self.headers.get('X-Device', '')
            require(re.fullmatch('[0-9a-f]{64}', token), 'ブラウザの保存設定を確認してください', 403)
            owner = hashlib.sha256(token.encode()).hexdigest()
            with closing(sqlite3.connect(DATABASE)) as db, db:
                db.row_factory = sqlite3.Row
                if write:
                    length = int(self.headers.get('Content-Length', 0))
                    require(0 < length <= 8192, '入力サイズが不正です')
                    days = change(db, owner, json.loads(self.rfile.read(length)))
                    result = {'ok': True, 'days': days}
                else:
                    day = parse_qs(urlsplit(self.path).query).get('day', [''])[0]
                    result = schedule(db, owner, day or datetime.now(JST).date().isoformat())
            self.respond(200, result)
        except Problem as exc:
            self.respond(exc.args[0], {'error': exc.args[1]})
        except (ValueError, RecursionError):
            self.respond(400, {'error': '入力を確認してください'})
        except sqlite3.Error:
            self.respond(503, {'error': '保存先を確認し、もう一度お試しください'})

    def do_GET(self):
        path = urlsplit(self.path).path
        if path == '/api':
            return self.api(False)
        if path == '/':
            return self.respond(200, render(), 'text/html')
        files = {'/app.js': ('app.js', 'text/javascript'),
                 '/style.css': ('style.css', 'text/css')}
        if path not in files:
            return self.send_error(404)
        filename, mime = files[path]
        self.respond(200, (ROOT / filename).read_bytes(), mime)

    def do_POST(self):
        if self.path != '/api':
            return self.send_error(404)
        self.api(True)


if __name__ == '__main__':
    initialize()
    with ThreadingHTTPServer(('127.0.0.1', 8765), Handler) as server:
        print('http://127.0.0.1:8765', flush=True)
        server.serve_forever()
