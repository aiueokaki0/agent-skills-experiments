import argparse
import sqlite3
import sys
from contextlib import closing
from datetime import datetime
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
    add.set_defaults(id=None)
    add.add_argument("--user", required=True, type=name, help="利用者")
    update = commands.add_parser("update", help="ID と利用者を保って部屋と日時を変更")
    update.add_argument("id", type=int)
    for command in (add, update):
        command.add_argument("--room", required=True, type=name, help="部屋")
        for option in ("--start", "--end"):
            command.add_argument(option, required=True, type=minute, metavar="'YYYY-MM-DD HH:MM'")
    commands.add_parser("list", help="開始順に一覧表示")
    commands.add_parser("conflicts", help="重複する予約 ID の組を表示")
    cancel = commands.add_parser("cancel", help="指定した ID の予約を取り消す")
    cancel.add_argument("id", type=int)
    args = parser.parse_args()
    if args.command in ("add", "update") and args.start >= args.end:
        parser.error("終了は開始より後にしてください")
    if args.command in ("cancel", "update") and not 1 <= args.id < 2**63:
        parser.error("ID は正の64ビット符号付き整数で指定してください")
    return args


def save(db, args):
    db.execute("BEGIN IMMEDIATE")
    if args.command == "update":
        row = db.execute("SELECT user FROM bookings WHERE id = ?", (args.id,)).fetchone()
        if row is None:
            raise ValueError(f"予約 ID {args.id} が見つかりません")
        user = row[0]
    else:
        user = args.user

    conflict = db.execute("""
        SELECT id FROM bookings
        WHERE id IS NOT ? AND (room = ? OR user = ?) AND start < ? AND end > ?
        LIMIT 1
    """, (args.id, args.room, user, args.end, args.start)).fetchone()
    if conflict:
        raise ValueError(f"同じ部屋または同じ利用者の予約 ID {conflict[0]} と時間が重なります")

    if args.command == "update":
        db.execute("""
            UPDATE bookings SET room = :room, start = :start, end = :end WHERE id = :id
        """, vars(args))
        return args.id

    cursor = db.execute("""
        INSERT INTO bookings (user, room, start, end) VALUES (:user, :room, :start, :end)
    """, vars(args))
    return cursor.lastrowid


def execute(db, args):
    db.execute("""
        CREATE TABLE IF NOT EXISTS bookings (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user TEXT NOT NULL,
            room TEXT NOT NULL,
            start TEXT NOT NULL,
            end TEXT NOT NULL CHECK (start < end)
        )
    """)
    if args.command in ("add", "update"):
        return save(db, args)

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
    try:
        with closing(sqlite3.connect(args.db.absolute())) as db, db:
            result = execute(db, args)
    except (ValueError, sqlite3.Error, OSError) as error:
        sys.exit(f"エラー: {error}")
    if result is not None:
        print(result)


if __name__ == "__main__":
    main()
