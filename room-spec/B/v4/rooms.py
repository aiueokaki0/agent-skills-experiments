"""日本時間で会議室を予約するローカルCLI。"""

import argparse
from contextlib import closing
from datetime import datetime, timedelta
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
    book.add_argument("--weekly", type=int, metavar="N", help="初回を含む毎週の予約回数（2〜52）")
    change = commands.add_parser("change", help="予約の部屋と時間を変更する", allow_abbrev=False)
    change.add_argument("id", type=booking_id)
    for command in (book, change):
        command.add_argument("--room", required=True, type=name, help="部屋名")
        for flag in ("--start", "--end"):
            command.add_argument(flag, required=True, type=minute, help="日本時間 YYYY-MM-DD HH:MM")
    move = commands.add_parser("move", help="定例の指定回以降を一括移動する", allow_abbrev=False)
    move.add_argument("id", type=booking_id)
    move.add_argument("--room", required=True, type=name, help="移動先の部屋名")
    move.add_argument("--minutes", required=True, type=int, help="各回に加える分数（例 +30, -15, 0）")
    commands.add_parser("conflicts", help="重複する予約IDの全組を表示する")
    listing = commands.add_parser("list", help="開始順に全件表示する", allow_abbrev=False)
    listing.add_argument("--series", action="store_true", help="系列IDと元の回番号を併記する")
    cancel = commands.add_parser("cancel", help="指定IDの予約を取り消す", allow_abbrev=False)
    cancel.add_argument("id", type=booking_id)
    cancel.add_argument("--from-here", action="store_true", help="定例の指定回以降を取り消す")
    args = parser.parse_args()
    if args.command == "book" and args.weekly is not None and not 2 <= args.weekly <= 52:
        parser.error("--weekly は2〜52回で指定してください")
    if args.command in ("book", "change") and args.start >= args.end:
        parser.error("終了は開始より後にしてください")
    return args


def execute(db, args):
    # 空き確認から登録・変更まで、別プロセスの書き込みを待たせる。
    if args.command in ("book", "change", "cancel", "move"):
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
    if (args.command == "move"
            or (args.command == "book" and args.weekly)
            or (args.command == "list" and args.series)
            or (args.command == "cancel" and args.from_here)):
        # series_id は初回取消後も残すため、初回予約への外部キーにしない。
        db.execute("""
            CREATE TABLE IF NOT EXISTS occurrences (
                booking_id INTEGER PRIMARY KEY REFERENCES bookings(id) ON DELETE CASCADE,
                series_id INTEGER NOT NULL,
                position INTEGER NOT NULL CHECK (position BETWEEN 1 AND 52),
                UNIQUE (series_id, position)
            )
        """)
    if args.command == "list":
        if args.series:
            return [dict(row) for row in db.execute("""
                SELECT id, user, room, start, end, series_id, position
                FROM bookings LEFT JOIN occurrences ON booking_id = id
                ORDER BY start, id
            """)]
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
    if args.command == "move":
        return move_from(db, args)
    if args.command == "cancel":
        if args.from_here:
            return cancel_from(db, args.id)
        if not db.execute("DELETE FROM bookings WHERE id = ?", (args.id,)).rowcount:
            raise ValueError("指定IDの予約がありません")
        return {"id": args.id}

    if args.command == "book":
        return register(db, args)

    cursor = db.execute("""
        UPDATE bookings SET room = ?, start = ?, end = ? WHERE id = ?
    """, (args.room, args.start, args.end, args.id))
    if not cursor.rowcount:
        raise ValueError("指定IDの予約がありません")
    return {"id": args.id}


def validate_changes(db, ids, weekly=False):
    # 全件更新後、コミット前に検査する。移動前の枠は判定に含めない。
    warnings = []
    for position, number in enumerate(ids, 1):
        overlaps = db.execute("""
            SELECT b.id, a.room = b.room AS same_room
            FROM bookings AS a JOIN bookings AS b ON a.id <> b.id
            WHERE a.id = ? AND (a.room = b.room OR a.user = b.user)
              AND a.start < b.end AND b.start < a.end
            ORDER BY b.id
        """, (number,))
        for other, same_room in overlaps:
            if same_room:
                label = f"第{position}回" if weekly else f"予約 ID {number}"
                raise ValueError(f"{label}が同室の予約 ID {other} と重複しています")
            warnings.append(f"警告: 予約 ID {number} は同じ利用者の別室予約 ID {other} と重複しています")
    return warnings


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
            raise ValueError(f"第{index + 1}回が日時の範囲を超えます") from None
        cursor = db.execute("""
            INSERT INTO bookings (user, room, start, end) VALUES (?, ?, ?, ?)
        """, (args.user, args.room, start, end))
        ids.append(cursor.lastrowid)
        if args.weekly:
            db.execute("""
                INSERT INTO occurrences (booking_id, series_id, position) VALUES (?, ?, ?)
            """, (ids[-1], ids[0], index + 1))
    return {"ids": ids} if args.weekly else {"id": ids[0]}


def series_from(db, booking_id):
    rows = db.execute("""
        SELECT active.id, active.start, active.end FROM occurrences AS anchor
        JOIN bookings AS first ON first.id = anchor.booking_id
        JOIN occurrences AS o ON o.series_id = anchor.series_id
        JOIN bookings AS active ON active.id = o.booking_id
        WHERE anchor.booking_id = ? AND o.position >= anchor.position
        ORDER BY o.position
    """, (booking_id,))
    targets = rows.fetchall()
    if not targets:
        raise ValueError("有効な定例予約のIDを指定してください")
    return targets


def move_from(db, args):
    targets = series_from(db, args.id)
    try:
        offset = timedelta(minutes=args.minutes)
        for row in targets:
            start = datetime.fromisoformat(row["start"]) + offset
            end = datetime.fromisoformat(row["end"]) + offset
            cursor = db.execute("""
                UPDATE bookings SET room = ?, start = ?, end = ? WHERE id = ?
            """, (args.room, start.isoformat(" ", timespec="minutes"),
                  end.isoformat(" ", timespec="minutes"), row["id"]))
            if cursor.rowcount != 1:
                raise ValueError(f"予約 ID {row['id']} を変更できません")
    except OverflowError:
        raise ValueError("移動後の日時が範囲を超えます") from None
    return {"ids": [row["id"] for row in targets]}


def cancel_from(db, booking_id):
    ids = [row["id"] for row in series_from(db, booking_id)]
    db.executemany("DELETE FROM bookings WHERE id = ?", [(number,) for number in ids])
    return {"ids": ids}


def main():
    args = arguments()
    try:
        with closing(sqlite3.connect(args.db.absolute())) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys = ON")
            result = execute(db, args)
            warnings = []
            if args.command in ("book", "change", "move"):
                ids = result["ids"] if "ids" in result else [result["id"]]
                warnings = validate_changes(db, ids, args.command == "book" and args.weekly)
    except (sqlite3.Error, OSError, ValueError) as error:
        print(f"エラー: {error}", file=sys.stderr)
        return 1
    for warning in warnings:
        print(warning, file=sys.stderr)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
