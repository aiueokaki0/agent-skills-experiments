from datetime import date, timedelta
from html import escape as e
from urllib.parse import urlencode

from store import MAX_WEEKS, ROOMS, TIMES, Invalid, current_minute, now, snapshot, validate_slot


def page(title, content, mine=False):
    return f"""<!doctype html>
<html lang="ja"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{title} | 会議室予約</title><link rel="stylesheet" href="/style.css">
<header><nav><a class="brand" href="/">◫　会議室予約</a>
<a class="{'active' if not mine else ''}" href="/">空き状況</a>
<a class="{'active' if mine else ''}" href="/mine">自分の予約</a></nav></header>
<main><h1>{title}</h1>{content}</main>
<footer>日本時間　08:00〜21:00　｜　15分単位<br>予約の変更・取消には同じブラウザが必要です。</footer></html>"""


def options(items, selected):
    return "".join(f'<option value="{e(k)}" {"selected" if k == selected else ""}>{e(v)}</option>'
                   for k, v in items)


def fields(form):
    start = options(zip(TIMES[:-1], TIMES[:-1]), form.get("start"))
    end = options(zip(TIMES[1:], TIMES[1:]), form.get("end"))
    return f"""<label>利用日<input type="date" required name="day" min="{now().date()}"
    max="9999-12-30" value="{e(form.get('day',''))}"></label>
    <label>開始<select name="start">{start}</select></label>
    <label>終了<select name="end">{end}</select></label>"""


def summary(row, controls):
    room = e(ROOMS[row["room"]]["name"])
    badge = '<small class="slot">定例</small> ' if "series" in row.keys() and row["series"] else ""
    return f"""<div class="event"><div>{badge}<strong>{row['day']}　{row['start']}〜{row['end']}　{room}</strong>
    <br>{e(row['title'] or '会議')} ・ {e(row['name'])}</div>{controls}</div>"""


def actions(row):
    edit = f'<a href="/edit?id={row["id"]}">変更</a>'
    if (row["day"], row["end"]) <= current_minute():
        return "<small>終了</small>"
    if (row["day"], row["start"]) < current_minute():
        edit = "<small>利用中</small>"
    elif row["series"]:
        edit += f'<a href="/series?id={row["id"]}">この回以降を変更</a>'
    return f"""<div class="links">{edit}
    <a class="danger" href="/cancel?id={row['id']}">取消</a></div>"""


def personal(db, owner, notice):
    rows = db.execute("""
        SELECT bookings.*, weekly.series FROM bookings LEFT JOIN weekly ON id=booking_id
        WHERE owner=? AND (day,end) > (?,?) ORDER BY day,start
    """, (owner, *current_minute()))
    items = "".join(summary(r, actions(r)) for r in rows)
    message = {"created": "予約しました。", "edited": "変更を保存しました。", "cancelled": "取り消しました。"}.get(notice)
    banner = f'<p role="status">{message}</p>' if message else ""
    return page("自分の予約", banner + '<p>このブラウザで予約した、利用中と今後の予定です。</p><section>'
                + (items or '<p>予約はありません。</p>') + '</section><a href="/">空き状況を見る</a>', True)


def hidden(form, keys=("id", "revision")):
    return "".join(f'<input type="hidden" name="{k}" value="{e(str(form[k]))}">'
                   for k in keys if k in form)


def confirm(row, targets, bulk):
    extra = ""
    if bulk:
        title = f"この回以降の{len(targets)}件を取り消しますか？"
        extra = f'<input type="hidden" name="snapshot" value="{snapshot(targets)}">'
        items = "".join(summary(r, "") for r in targets)
        button = f"{len(targets)}件を取り消す"
    else:
        title = "この1件を取り消しますか？"
        items = summary(row, "")
        button = "取り消す"
        if len(targets) > 1:
            items += f'<p><a href="/cancel?id={row["id"]}&amp;scope=future">この回以降の{len(targets)}件をまとめて確認</a></p>'
    return page(title, f"""<section>{items}
    <form method="post" action="/cancel">{hidden(row)}{extra}
    <a href="/mine">戻る</a><button class="remove">{button}</button></form></section>""", True)


def parallel_field(form):
    choices = [("no", "許可しない"), ("yes", "許可する（代理予約など）")]
    return f"""<label class="wide">別室の同時予約
    <select name="parallel">{options(choices, form.get('parallel', 'no'))}</select></label>
    <small class="wide">今回の操作だけに適用します。同じ部屋の重複は許可できません。</small>"""


def series_editor(rows, form, error=""):
    first = rows[0]
    keys = {"id": first["id"], "snapshot": snapshot(rows)}
    rooms = [(k, r["name"]) for k, r in ROOMS.items()]
    fields = []
    for key, label, choices in (
        ("room", "会議室", rooms),
        ("start", "開始", zip(TIMES[:-1], TIMES[:-1])),
        ("end", "終了", zip(TIMES[1:], TIMES[1:])),
    ):
        choices = [("", "各回のまま"), *choices]
        fields.append(f'<label>{label}<select name="{key}">{options(choices, form.get(key, ""))}</select></label>')
    warning = f'<p role="alert">{e(error)}</p>' if error else ""
    return page("この回以降を変更", f"""<section>{warning}
    <h2>{first['day']} からの定例 ・ {len(rows)}件</h2>
    <p>変更したい項目だけ選んでください。開催日、件名、予約者は変わりません。</p>
    <form method="post" action="/series">{hidden(keys, keys)}
    {''.join(fields)}{parallel_field(form)}
    <a href="/mine">戻る</a><button>変更内容を確認</button></form></section>
    <section><h2>現在の予定</h2>{''.join(summary(r, "") for r in rows)}</section>""", True)


def series_preview(changes, form):
    items = []
    for row, new in changes:
        before = e(ROOMS[row["room"]]["name"])
        after = e(ROOMS[new.room]["name"])
        items.append(f"""<div class="event"><div><strong>{new.day}　{e(new.title or '会議')}</strong>
            <br>変更前　{before}　{row['start']}〜{row['end']}
            <br>変更後　{after}　{new.start}〜{new.end}</div></div>""")
    keys = ("id", "snapshot", "room", "start", "end", "parallel")
    permission = "別室の同時予約を許可します。" if form.get("parallel") == "yes" else ""
    return page("一括変更の確認", f"""<section>
    <p>変更のある{len(items)}件を表示しています。{permission}まだ保存されていません。</p>
    {''.join(items)}
    <form method="post" action="/series">{hidden(form, keys)}
    <button class="back" formaction="/series/back">入力に戻る</button>
    <button name="confirm" value="yes">{len(items)}件を変更する</button></form></section>""", True)


def preview(bookings, parallel):
    first = bookings[0]
    count = len(bookings)
    weekday = "月火水木金土日"[date.fromisoformat(first.day).weekday()]
    dates = "".join(f"<li>{b.day}</li>" for b in bookings)
    values = dict(first._asdict(), weeks=count, parallel=parallel)
    permission = "別室の同時予約を許可します。" if parallel == "yes" else ""
    return page("定例の日程を確認", f"""<section>
    <h2>毎週{weekday}曜日　{first.start}〜{first.end}　全{count}回</h2>
    <p>{e(ROOMS[first.room]['name'])} ・ {e(first.name)} ・ {e(first.title or '会議')}</p>
    <ol class="dates">{dates}</ol>
    <p>{permission}まだ予約は確定していません。確定時に全日程の空きを再確認します。</p>
    <form method="post" action="/save">{hidden(values, values)}
    <button class="back" formaction="/revise">入力に戻る</button>
    <button name="confirm" value="yes">{count}回分を予約</button></form></section>""")


def editor(form, error=""):
    title = "予約を変更" if form.get("id") else "新しい予約"
    repeat = '<small class="wide">選んだ1回だけを変更します。</small>'
    if not form.get("id"):
        choices = [("1", "今回のみ")] + [(str(i), f"毎週 ・ 全{i}回") for i in range(2, MAX_WEEKS + 1)]
        repeat = f"""<label class="wide">繰り返し（初回を含む）
        <select name="weeks">{options(choices, form.get('weeks', '1'))}</select></label>
        <small class="wide">毎週を選ぶと確定前に全日程を確認できます。重複がある場合は1件も登録されません。</small>"""
    rooms = options(((k, f"{r['name']} ・ {r['capacity']}名") for k, r in ROOMS.items()), form.get("room"))
    warning = f'<p role="alert">{e(error)}</p>' if error else ""
    return page(title, f"""<section class="editor">{warning}
    <form method="post" action="/save">{hidden(form)}
    <label class="wide">会議室<select name="room">{rooms}</select></label>{fields(form)}{repeat}
    <label class="wide">予約者<input name="name" required maxlength="40" value="{e(form.get('name',''))}"></label>
    {parallel_field(form)}
    <label class="wide">件名（任意）<input name="title" maxlength="80" value="{e(form.get('title',''))}"></label>
    <small class="wide">予約者と件名は全員に表示されます。機密情報は入力しないでください。</small>
    <a href="/mine" >自分の予約</a><button>{"変更を保存" if form.get("id") else "予約する（毎週は確認へ）"}</button>
    </form></section>""")


def defaults():
    today, clock = current_minute()
    start = next((t for t in TIMES[:-1] if t >= clock), None)
    if not start:
        today = str(date.fromisoformat(today) + timedelta(days=1))
        start = "09:00"
    return dict(day=today, start=start, end=TIMES[min(TIMES.index(start)+4, len(TIMES)-1)])


def gaps(rows, day):
    first = current_minute()[1] if day == str(now().date()) else TIMES[0]
    cursor = next((t for t in TIMES if t >= first), TIMES[-1])
    for r in rows:
        if cursor < r["start"]:
            yield cursor, r["start"]
        cursor = max(cursor, r["end"])
    if cursor < TIMES[-1]:
        yield cursor, TIMES[-1]


def reserve_link(room, day, start, end, label, style):
    query = urlencode(dict(room=room, day=day, start=start, end=end))
    return f'<a class="{style}" href="/new?{e(query)}">{label}</a>'


def card(room, rows, owner, query):
    info = ROOMS[room]
    day, start, end = (query[k] for k in ("day", "start", "end"))
    free = not any(r["start"] < end and r["end"] > start for r in rows)
    button = reserve_link(room, day, start, end, f"{start}〜{end} を予約", "primary") if free else '<b>予約あり</b>'
    links = []
    duration = TIMES.index(end) - TIMES.index(start)
    for a, b in gaps(rows, day):
        finish = TIMES[min(TIMES.index(a)+duration, TIMES.index(b))]
        links.append(reserve_link(room, day, a, finish, f"{a}〜{b}", "slot"))
    events = "".join(summary(r, actions(r) if r["owner"] == owner else "") for r in rows)
    return free, f"""<section><div class="heading"><div>
    <h3>{e(info['name'])} <small>定員 {info['capacity']}名</small></h3>
    <small>{e(info['equipment'])}</small></div>{button}</div>
    <div class="slots">空き時間　{''.join(links) or 'なし'}</div>{events}</section>"""


def schedule(db, owner, params):
    query = defaults() | params
    capacity = query.get("people", "1")
    people = options([(str(n), f"{n}名以上") for n in range(1, max(r["capacity"] for r in ROOMS.values())+1)], capacity)
    form = f"""<section><form method="get">{fields(query)}
    <label>定員<select name="people">{people}</select></label><button>空きを検索</button></form></section>"""
    day, start, end = (query[k] for k in ("day", "start", "end"))
    try:
        validate_slot(day, start, end)
        if not capacity.isascii() or not capacity.isdecimal() or len(capacity) > 5:
            raise Invalid("定員を選んでください。")
    except Invalid as error:
        return page("空き状況", form + f'<p role="alert">{e(str(error))}</p><a href="/">次の空き時間を探す</a>')
    rows = db.execute("""
        SELECT bookings.*, weekly.series FROM bookings LEFT JOIN weekly ON id=booking_id
        WHERE day=? ORDER BY start
    """, (day,)).fetchall()
    warning = ""
    for row in rows:
        if row["owner"] == owner and row["start"] < end and row["end"] > start:
            warning = f"""<p role="alert">自分の予約と重なります。{e(ROOMS[row['room']]['name'])}
            {row['start']}〜{row['end']} を予約済みです。代理予約の場合は予約画面で「別室の同時予約」を許可できます。
            <a href="/mine">自分の予約を確認</a></p>"""
            break
    cards = [card(k, [r for r in rows if r["room"] == k], owner, query)
             for k, room in ROOMS.items() if room["capacity"] >= int(capacity)]
    cards.sort(key=lambda pair: not pair[0])
    count = sum(free for free, _ in cards)
    weekday = "月火水木金土日"[date.fromisoformat(day).weekday()]
    return page("空き状況", f"""{form}{warning}<h2>{day}（{weekday}） {start}〜{end}　<span>空き {count} 室</span></h2>
    <p>空き時間を選ぶと、その枠の先頭から予約できます。確定前に時刻を調整できます。</p>"""
                + "".join(html for _, html in cards))
