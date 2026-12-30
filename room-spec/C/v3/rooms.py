"""日本時間で会議室の予約を管理する。"""

import argparse
from contextlib import closing
from datetime import datetime, timedelta
import json
from pathlib import Path
import re
import sqlite3


def name(value):
    value = value.strip()
    if not value:
        raise argparse.ArgumentTypeError("空の名前は使えません")
    return value


def minute(value):
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}[ T][0-9]{2}:[0-9]{2}", value):
        raise argparse.ArgumentTypeError("日本時間で YYYY-MM-DD HH:MM を指定してください")
    try:
        normalized = value.replace("T", " ")
        datetime.strptime(normalized, "%Y-%m-%d %H:%M")
        return normalized
    except ValueError:
        raise argparse.ArgumentTypeError("存在しない日時です") from None


def booking_id(value):
    if not re.fullmatch(r"[0-9]{1,19}", value) or not 1 <= int(value) < 2**63:
        raise argparse.ArgumentTypeError("有効な正の予約IDを指定してください")
    return int(value)


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True, type=name, help="保存先のSQLiteファイル")
    commands = parser.add_subparsers(dest="command", required=True)
    book = commands.add_parser("book", help="予約を登録")
    book.add_argument("--user", type=name, required=True)
    book.add_argument("--weekly", type=int, metavar="COUNT", help="毎週の総回数（2〜52）")
    update = commands.add_parser("update", help="IDを維持して部屋と日時を変更")
    update.add_argument("id", type=booking_id)
    for command in (book, update):
        command.add_argument("--room", type=name, required=True)
        for flag in ("--start", "--end"):
            command.add_argument(flag, type=minute, required=True, metavar="YYYY-MM-DD HH:MM")
    commands.add_parser("list", help="予約を開始順に一覧表示")
    commands.add_parser("conflicts", help="重複する予約IDの組をすべて表示")
    cancel = commands.add_parser("cancel", help="IDで予約を取消")
    cancel.add_argument("id", type=booking_id)
    cancel.add_argument("--following", action="store_true", help="指定回を含む以降を元の回順で取消")
    args = parser.parse_args()
    if args.command == "book" and args.weekly is not None and not 2 <= args.weekly <= 52:
        parser.error("毎週の総回数は2〜52を指定してください")
    if args.command in ("book", "update") and args.start >= args.end:
        parser.error("終了日時は開始日時より後にしてください")
    return args


def execute(db, args):
    # 重複確認から登録・変更まで別プロセスの書き込みを防ぐ。
    db.execute("PRAGMA foreign_keys = ON")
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
    # 初回が取り消されても系列IDは残す。既存の単発予約には行を作らない。
    db.execute("""
        CREATE TABLE IF NOT EXISTS occurrences (
            booking_id INTEGER PRIMARY KEY REFERENCES bookings(id) ON DELETE CASCADE,
            series_id INTEGER NOT NULL,
            occurrence INTEGER NOT NULL CHECK (occurrence BETWEEN 1 AND 52),
            UNIQUE (series_id, occurrence)
        )
    """)
    if args.command == "list":
        rows = db.execute("""
            SELECT b.*, o.series_id, o.occurrence FROM bookings AS b
            LEFT JOIN occurrences AS o ON b.id = o.booking_id
            ORDER BY b.start, b.id
        """)
        return [{k: row[k] for k in row.keys() if row[k] is not None} for row in rows]

    if args.command == "conflicts":
        rows = db.execute("""
            SELECT a.id, b.id
            FROM bookings AS a JOIN bookings AS b
              ON a.id < b.id
             AND (a.room = b.room OR a.user = b.user)
             AND a.start < b.end AND b.start < a.end
            ORDER BY a.id, b.id
        """)
        return [list(row) for row in rows]

    if args.command == "cancel":
        if args.following:
            return cancel_following(db, args.id)
        result = db.execute("DELETE FROM bookings WHERE id = ?", (args.id,))
        if not result.rowcount:
            raise ValueError("指定したIDの予約がありません")
        return {"cancelled": args.id}

    if args.command == "update":
        current = db.execute("SELECT user FROM bookings WHERE id = ?", (args.id,)).fetchone()
        if current is None:
            raise ValueError("指定したIDの予約がありません")
        check_available(db, current["user"], args.room, args.start, args.end, args.id)
        db.execute(
            "UPDATE bookings SET room = ?, start = ?, end = ? WHERE id = ?",
            (args.room, args.start, args.end, args.id),
        )
        return {"id": args.id}

    return register(db, args)


def check_available(db, user, room, start, end, target=None):
    # 変更対象自身を除き、固定幅の日本時間を半開区間 [start, end) として比較する。
    conflict = db.execute(
        """
        SELECT id, room FROM bookings
        WHERE id IS NOT ? AND (room = ? OR user = ?) AND start < ? AND end > ?
        """,
        (target, room, user, end, start),
    ).fetchone()
    if conflict:
        reason = "同室" if conflict["room"] == room else "同じ利用者"
        raise ValueError(f"{reason}の予約と重複しています (ID {conflict['id']})")


def register(db, args):
    first_start = datetime.fromisoformat(args.start)
    first_end = datetime.fromisoformat(args.end)
    ids = []
    for index in range(args.weekly or 1):
        offset = timedelta(weeks=index)
        try:
            start = (first_start + offset).isoformat(" ", timespec="minutes")
            end = (first_end + offset).isoformat(" ", timespec="minutes")
        except OverflowError:
            raise ValueError("定例予約の日時が扱える範囲を超えています") from None

        # 同じトランザクションに登録済みの回も重複判定に含める。
        check_available(db, args.user, args.room, start, end)
        result = db.execute(
            "INSERT INTO bookings (user, room, start, end) VALUES (?, ?, ?, ?)",
            (args.user, args.room, start, end),
        )
        ids.append(result.lastrowid)
        if args.weekly:
            db.execute(
                "INSERT INTO occurrences (booking_id, series_id, occurrence) VALUES (?, ?, ?)",
                (ids[-1], ids[0], index + 1),
            )
    if args.weekly:
        return {"series_id": ids[0], "ids": ids}
    return {"id": ids[0]}


def cancel_following(db, target):
    rows = db.execute("""
        SELECT o.booking_id FROM occurrences AS o
        JOIN occurrences AS anchor ON o.series_id = anchor.series_id
        WHERE anchor.booking_id = ? AND o.occurrence >= anchor.occurrence
        ORDER BY o.occurrence
    """, (target,)).fetchall()
    if not rows:
        raise ValueError("有効な定例予約のIDを指定してください")
    db.executemany("DELETE FROM bookings WHERE id = ?", rows)
    return {"cancelled": [row[0] for row in rows]}


def main():
    args = parse_args()
    try:
        with closing(sqlite3.connect(Path(args.db).absolute(), isolation_level=None)) as db:
            db.row_factory = sqlite3.Row
            with db:
                result = execute(db, args)
    except (sqlite3.Error, ValueError, OSError) as error:
        raise SystemExit(f"エラー: {error}") from None
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
