"""日本時間で会議室を予約するローカルCLI。"""

import argparse
from contextlib import closing
from datetime import datetime
import json
from pathlib import Path
import re
import sqlite3
import sys


def minute(value):
    if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}[ T][0-9]{2}:[0-9]{2}", value):
        try:
            normalized = value.replace("T", " ")
            datetime.strptime(normalized, "%Y-%m-%d %H:%M")
            return normalized
        except ValueError:
            pass
    raise argparse.ArgumentTypeError("日本時間で YYYY-MM-DD HH:MM を指定してください")


def name(value):
    value = value.strip()
    if not value:
        raise argparse.ArgumentTypeError("空の名前は使えません")
    return value


def booking_id(value):
    if re.fullmatch("[1-9][0-9]{0,18}", value) and int(value) < 2**63:
        return int(value)
    raise argparse.ArgumentTypeError("一覧に表示された正の整数IDを指定してください")


def arguments():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--db", required=True, type=Path, help="保存するSQLiteファイル")
    commands = parser.add_subparsers(dest="command", required=True)
    book = commands.add_parser("book", help="予約する", allow_abbrev=False)
    book.add_argument("--user", required=True, type=name, help="利用者名")
    change = commands.add_parser("change", help="予約の部屋と時間を変更する", allow_abbrev=False)
    change.add_argument("id", type=booking_id)
    for command in (book, change):
        command.add_argument("--room", required=True, type=name, help="部屋名")
        for flag in ("--start", "--end"):
            command.add_argument(flag, required=True, type=minute, help="日本時間 YYYY-MM-DD HH:MM")
    commands.add_parser("conflicts", help="重複する予約IDの全組を表示する")
    commands.add_parser("list", help="開始順に全件表示する")
    cancel = commands.add_parser("cancel", help="指定IDの予約を取り消す")
    cancel.add_argument("id", type=booking_id)
    args = parser.parse_args()
    if args.command in ("book", "change") and args.start >= args.end:
        parser.error("終了は開始より後にしてください")
    return args


def execute(db, args):
    # 空き確認から登録・変更まで、別プロセスの書き込みを待たせる。
    if args.command in ("book", "change", "cancel"):
        db.execute("BEGIN IMMEDIATE")
    db.execute("""
        CREATE TABLE IF NOT EXISTS bookings (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user TEXT NOT NULL,
            room TEXT NOT NULL,
            start TEXT NOT NULL,
            end TEXT NOT NULL,
            CHECK (start < end)
        )
    """)
    if args.command == "list":
        return [dict(row) for row in db.execute(
            "SELECT id, user, room, start, end FROM bookings ORDER BY start, id"
        )]
    if args.command == "conflicts":
        return [list(row) for row in db.execute("""
            SELECT a.id, b.id FROM bookings AS a
            JOIN bookings AS b ON a.id < b.id
            WHERE (a.user = b.user OR a.room = b.room)
              AND a.start < b.end AND b.start < a.end
            ORDER BY a.id, b.id
        """)]
    if args.command == "cancel":
        if not db.execute("DELETE FROM bookings WHERE id = ?", (args.id,)).rowcount:
            raise ValueError("指定IDの予約がありません")
        return {"id": args.id}

    if args.command == "change":
        current = db.execute("SELECT user FROM bookings WHERE id = ?", (args.id,)).fetchone()
        if current is None:
            raise ValueError("指定IDの予約がありません")
        user = current["user"]
        excluded = args.id
    else:
        user = args.user
        excluded = None

    conflict = db.execute("""
        SELECT id, room FROM bookings
        WHERE id IS NOT ? AND (room = ? OR user = ?)
          AND start < ? AND end > ? LIMIT 1
    """, (excluded, args.room, user, args.end, args.start)).fetchone()
    if conflict:
        reason = "同室" if conflict["room"] == args.room else "同じ利用者"
        raise ValueError(f"{reason}の予約 ID {conflict['id']} と重複しています")
    if args.command == "change":
        db.execute("""
            UPDATE bookings SET room = ?, start = ?, end = ? WHERE id = ?
        """, (args.room, args.start, args.end, args.id))
        return {"id": args.id}
    cursor = db.execute("""
        INSERT INTO bookings (user, room, start, end) VALUES (?, ?, ?, ?)
    """, (user, args.room, args.start, args.end))
    return {"id": cursor.lastrowid}


def main():
    args = arguments()
    try:
        with closing(sqlite3.connect(args.db.absolute())) as db, db:
            db.row_factory = sqlite3.Row
            result = execute(db, args)
    except (sqlite3.Error, OSError, ValueError) as error:
        print(f"エラー: {error}", file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
