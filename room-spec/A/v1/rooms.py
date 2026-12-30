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
    add.add_argument("--user", required=True, type=name, help="利用者")
    add.add_argument("--room", required=True, type=name, help="部屋")
    for option in ("--start", "--end"):
        add.add_argument(option, required=True, type=minute, metavar="'YYYY-MM-DD HH:MM'")
    commands.add_parser("list", help="開始順に一覧表示")
    cancel = commands.add_parser("cancel", help="指定した ID の予約を取り消す")
    cancel.add_argument("id", type=int)
    args = parser.parse_args()
    if args.command == "add" and args.start >= args.end:
        parser.error("終了は開始より後にしてください")
    if args.command == "cancel" and not 1 <= args.id < 2**63:
        parser.error("ID は正の64ビット符号付き整数で指定してください")
    return args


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
    if args.command == "add":
        cursor = db.execute("""
            INSERT INTO bookings (user, room, start, end)
            SELECT :user, :room, :start, :end
            WHERE NOT EXISTS (
                SELECT 1 FROM bookings
                WHERE room = :room AND start < :end AND end > :start
            )
        """, vars(args))
        if not cursor.rowcount:
            raise ValueError("同じ部屋の予約と時間が重なります")
        return cursor.lastrowid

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
