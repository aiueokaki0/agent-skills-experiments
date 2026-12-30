import argparse
import sqlite3
import sys
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path


def minute(value):
    try:
        parsed = datetime.strptime(value, "%Y-%m-%d %H:%M")
    except ValueError:
        parsed = None
    if not parsed or parsed.isoformat(" ", timespec="minutes") != value:
        raise argparse.ArgumentTypeError("日本時間で YYYY-MM-DD HH:MM を指定してください")
    return value


def name(value):
    value = value.strip()
    if not value or not value.replace("　", " ").isprintable():
        raise argparse.ArgumentTypeError("空の名前や制御文字は使えません")
    return value


def parse_args():
    parser = argparse.ArgumentParser(description="会議室予約（日本時間）")
    parser.add_argument("--db", required=True, type=Path, help="保存先ファイル")
    commands = parser.add_subparsers(dest="command", required=True)
    add = commands.add_parser("add", help="予約して ID を表示")
    add.add_argument("--user", required=True, type=name, help="利用者")
    add.add_argument("--weekly", type=int, metavar="N", help="初回を含め毎週 N 回予約（2〜52）")
    update = commands.add_parser("update", help="ID と利用者を保って部屋と日時を変更")
    update.add_argument("id", type=int)
    move = commands.add_parser("move", help="定例の指定回以降を移動")
    move.add_argument("id", type=int)
    move.add_argument("--minutes", required=True, type=int, help="各回の現在日時に加算する分数（負数可）")
    for command in (add, update, move):
        command.add_argument("--room", required=True, type=name, help="部屋")
    for command in (add, update):
        for option in ("--start", "--end"):
            command.add_argument(option, required=True, type=minute, metavar="'YYYY-MM-DD HH:MM'")
    commands.add_parser("list", help="開始順に一覧表示")
    commands.add_parser("conflicts", help="重複する予約 ID の組を表示")
    cancel = commands.add_parser("cancel", allow_abbrev=False, help="指定した ID の予約を取り消す")
    cancel.add_argument("id", type=int)
    cancel.add_argument("--following", action="store_true", help="定例の指定回と元の回順でそれ以降を取り消す")
    args = parser.parse_args()
    if args.command == "add" and args.weekly is not None and not 2 <= args.weekly <= 52:
        parser.error("毎週の予約回数は 2〜52 回で指定してください")
    if args.command in ("add", "update") and args.start >= args.end:
        parser.error("終了は開始より後にしてください")
    if args.command in ("cancel", "update", "move") and not 1 <= args.id < 2**63:
        parser.error("ID は正の64ビット符号付き整数で指定してください")
    return args


def following(db, identifier):
    rows = db.execute("""
        SELECT b.id, b.start, b.end FROM occurrences AS target
        JOIN occurrences AS member ON member.series_id = target.series_id
        JOIN bookings AS b ON b.id = member.booking_id
        WHERE target.booking_id = ? AND member.position >= target.position
        ORDER BY member.position
    """, (identifier,)).fetchall()
    if not rows:
        raise ValueError(f"予約 ID {identifier} は有効な定例予約ではありません")
    return rows


def save(db, args):
    if args.command == "move":
        rows = following(db, args.id)
        try:
            delta = timedelta(minutes=args.minutes)
            for identifier, start, end in rows:
                new_start = datetime.fromisoformat(start) + delta
                new_end = datetime.fromisoformat(end) + delta
                db.execute("""
                    UPDATE bookings SET room = ?, start = ?, end = ? WHERE id = ?
                """, (args.room, new_start.isoformat(" ", timespec="minutes"),
                      new_end.isoformat(" ", timespec="minutes"), identifier))
        except OverflowError:
            raise ValueError("移動後の日時が西暦1〜9999年の範囲を外れます") from None
        return [row[0] for row in rows]

    if args.command == "update":
        cursor = db.execute("""
            UPDATE bookings SET room = :room, start = :start, end = :end WHERE id = :id
        """, vars(args))
        if not cursor.rowcount:
            raise ValueError(f"予約 ID {args.id} が見つかりません")
        return [args.id]

    ids = []
    for position, (start, end) in enumerate(weekly_slots(args.start, args.end, args.weekly or 1), 1):
        cursor = db.execute("""
            INSERT INTO bookings (user, room, start, end) VALUES (?, ?, ?, ?)
        """, (args.user, args.room, start, end))
        ids.append(cursor.lastrowid)
        if args.weekly:
            db.execute("""
                INSERT INTO occurrences (booking_id, series_id, position) VALUES (?, ?, ?)
            """, (cursor.lastrowid, ids[0], position))
    return ids


def weekly_slots(start, end, count):
    first = datetime.fromisoformat(start)
    last = datetime.fromisoformat(end)
    for week in range(count):
        offset = timedelta(weeks=week)
        try:
            yield ((first + offset).isoformat(" ", timespec="minutes"),
                   (last + offset).isoformat(" ", timespec="minutes"))
        except OverflowError:
            raise ValueError("定例予約の日時が西暦9999年を超えます") from None


def check_changes(db, ids):
    warnings = []
    for identifier in ids:
        for other, same_room in db.execute("""
            SELECT b.id, a.room = b.room FROM bookings AS a
            JOIN bookings AS b ON b.id != a.id
            WHERE a.id = ? AND (a.room = b.room OR a.user = b.user)
              AND a.start < b.end AND b.start < a.end
            ORDER BY b.id
        """, (identifier,)):
            if same_room:
                raise ValueError(f"同じ部屋の予約 ID {other} と時間が重なります")
            warnings.append((identifier, other))
    return warnings


def initialize(db):
    db.execute("PRAGMA foreign_keys = ON")
    db.execute("""
        CREATE TABLE IF NOT EXISTS bookings (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user TEXT NOT NULL,
            room TEXT NOT NULL,
            start TEXT NOT NULL,
            end TEXT NOT NULL CHECK (start < end)
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS occurrences (
            booking_id INTEGER PRIMARY KEY REFERENCES bookings(id) ON DELETE CASCADE,
            series_id INTEGER NOT NULL,
            position INTEGER NOT NULL,
            UNIQUE (series_id, position)
        )
    """)


def execute(db, args):
    if args.command == "conflicts":
        for pair in db.execute("""
            SELECT a.id, b.id FROM bookings AS a
            JOIN bookings AS b ON a.id < b.id
            WHERE (a.room = b.room OR a.user = b.user)
              AND a.start < b.end AND b.start < a.end
            ORDER BY a.id, b.id
        """):
            print(*pair, sep="\t")
        return

    if args.command == "cancel" and args.following:
        rows = following(db, args.id)
        db.executemany("DELETE FROM bookings WHERE id = ?", [(row[0],) for row in rows])
        return f"予約 ID {args.id} 以降の {len(rows)} 件を取り消しました"

    if args.command == "cancel":
        cursor = db.execute("DELETE FROM bookings WHERE id = ?", (args.id,))
        if not cursor.rowcount:
            raise ValueError(f"予約 ID {args.id} が見つかりません")
        return f"予約 ID {args.id} を取り消しました"

    print("ID", "利用者", "部屋", "開始(JST)", "終了(JST)", sep="\t")
    for row in db.execute("SELECT id, user, room, start, end FROM bookings ORDER BY start, id"):
        print(*row, sep="\t")


def main():
    args = parse_args()
    warnings = []
    try:
        with closing(sqlite3.connect(args.db.absolute())) as db, db:
            initialize(db)
            if args.command in ("add", "update", "move", "cancel"):
                db.execute("BEGIN IMMEDIATE")
            if args.command in ("add", "update", "move"):
                ids = save(db, args)
                warnings = check_changes(db, ids)
                result = "\n".join(map(str, ids))
            else:
                result = execute(db, args)
    except (ValueError, sqlite3.Error, OSError) as error:
        sys.exit(f"エラー: {error}")
    for identifier, other in warnings:
        print(f"警告: 予約 ID {identifier} と予約 ID {other} は同じ利用者で時間が重なります", file=sys.stderr)
    if result is not None:
        print(result)


if __name__ == "__main__":
    main()
