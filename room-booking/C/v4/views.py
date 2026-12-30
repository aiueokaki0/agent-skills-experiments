from datetime import date, timedelta
from html import escape
from urllib.parse import urlencode

from booking import FEATURES, Problem, authorized, clock, lookup, now, overlaps, personal_schedule, slot, members, snapshot


def h(value):
    return escape(str(value))


def url(path, **params):
    return path + "?" + h(urlencode(params))


def hidden(**params):
    return "".join(f'<input type="hidden" name="{k}" value="{h(v)}">' for k,v in params.items())


def page(title, content, admin=False, tab="/"):
    links = "".join(f'<a href="{path}" class="{"selected" if path == tab else ""}">{label}</a>'
                    for path,label in [("/", "空き状況"),("/mine","自分の予約"),("/rooms","会議室管理")])
    mode = '<form action="/logout" method="post"><button class="minor">管理を終了</button></form>' if admin else ""
    return f"""<!doctype html><html lang="ja"><meta charset="utf-8">
    <meta name="viewport" content="width=device-width,initial-scale=1">
    <title>{h(title)} | Roomnote</title><link rel="stylesheet" href="/style.css">
    <header><div class="wrap"><a class="brand" href="/"><i></i>Roomnote</a>
    <nav>{links}</nav>{mode}</div></header><main class="wrap">{content}</main>
    <footer class="wrap">日本時間（JST） · 15分単位で予約できます</footer></html>"""


def heading(title, detail=""):
    return f"<h1>{h(title)}</h1><p>{h(detail)}</p>"


def inputs(day, a, b, count, fixed=False):
    return f"""<label>利用日<input required type="date" {"readonly" if fixed else ""} name="day" value="{day}" max="9999-12-31"></label>
    <label>開始<input required type="time" step="900" name="start" value="{clock(a)}"></label>
    <label>終了<input required type="time" step="900" name="end" value="{clock(b)}"></label>
    <label>人数<input required type="number" min="1" max="999" name="people" value="{count}"></label>"""


def features(data):
    return "".join(f'<label class="check"><input type="checkbox" name="{f}" value="1" '
                   f'{"checked" if f in data else ""}>{f}</label>' for f in FEATURES)


def span(r):
    return f'{clock(r["start"])} – {clock(r["end"])}'


def booking_link(r, owner, admin):
    mine = r["owner"] == owner
    summary = f'<b>{span(r)}</b>　{h(r["title"])} ・ {h(r["contact"])}（{r["people"]}人）'
    if r["proxy"]:
        summary += " ・ 代理予約"
    if r["series"]:
        summary += " ・ 定例"
    if mine or admin:
        return f'<a href="/detail?id={r["id"]}">{summary}　{"自分" if mine else "管理"} ›</a>'
    return summary


def next_slot(rows, start, duration):
    for r in rows:
        if start + duration <= r["start"]:
            break
        start = max(start, r["end"])
    if start + duration <= 1425:
        return start


def timeline(rows, a, b, earliest):
    # Show 12 hours around the selected interval. Detailed list covers the full day.
    first = min(12, max(0, min(8, a//60, (a+b)//120-6), (b+59)//60-12))
    cells = []
    for hour in range(first, first+12):
        quarters = ""
        for m in range(hour*60,hour*60+60,15):
            status = "past" if m < earliest else "free"
            if any(r["start"] <= m < r["end"] for r in rows):
                status = "busy"
            quarters += f'<i class="{status} {"focus" if a<=m<b else ""}"></i>'
        cells.append(f'<div><small>{hour:02}</small><section>{quarters}</section></div>')
    return '<div aria-hidden="true" class="timeline">'+"".join(cells)+"</div>"


def home(db, q, owner, admin):
    t = now()
    minute = t.hour*60+t.minute
    default = max(540, (minute//15+1)*15)
    today = t.date()
    day = today
    if default+60 > 1425:
        day += timedelta(days=1)
        default = 540
    if q:
        day,a,b,count = slot(q)
    else:
        a,b,count = default,default+60,1
    earliest = 0 if day>today else 1440 if day<today else minute
    wanted = [f for f in FEATURES if f in q]
    search = dict(start=clock(a),end=clock(b),people=count,**dict.fromkeys(wanted,1))
    if "free" in q:
        search["free"] = 1
    proxy = q.get("proxy") == "1"
    if proxy:
        search["proxy"] = 1
    arrows = ""
    for delta,label in [(-1,"‹ 前日"),(0,"今日"),(1,"翌日 ›")]:
        try:
            target = day + timedelta(days=delta) if delta else today
        except OverflowError:
            continue
        arrows += f'<a class="minor" href="{url("/",day=target,**search)}">{label}</a>'
    body = f"""<div class="line"><h1>会議室を探す</h1><a href="/">条件をリセット</a></div>
    <form class="panel" action="/"><div class="fields">{inputs(day,a,b,count)}
    <button>空き状況を検索</button></div><div class="checks">{features(q)}
    <label class="check"><input type="checkbox" name="proxy" value="1"
    {"checked" if proxy else ""}>代理予約（別室の同時予約）</label>
    <label class="check"><input type="checkbox" name="free" value="1"
    {"checked" if "free" in q else ""}>空室のみ</label></div></form>"""
    grouped = {}
    personal = []
    for r in db.execute("SELECT * FROM reservations WHERE day=? ORDER BY start",(str(day),)):
        grouped.setdefault(r["room"],[]).append(r)
        if not proxy and not r["proxy"] and r["owner"] == owner:
            personal.append(r)
    cards = []
    available = 0
    total = 0
    for room in db.execute("SELECT * FROM rooms WHERE active AND capacity>=? ORDER BY capacity,name",(count,)):
        if any(f not in room["features"].split() for f in wanted):
            continue
        total += 1
        rid = room["id"]
        rows = grouped.get(rid,[])
        # Only personal bookings constrain suggestions for other rooms.
        free = a >= earliest and not any(r["start"] < b and r["end"] > a for r in rows)
        blocked = sorted(rows + personal, key=lambda r:r["start"])
        start = next_slot(blocked, max(a, (earliest+14)//15*15), b-a)
        available += free
        if not free and "free" in q:
            continue
        state = "空きあり" if free else "時間経過" if a<earliest else "予約あり"
        action = '<small>この日の後続枠なし</small>'
        if start is not None:
            link = url("/book",day=day,start=clock(start),end=clock(start+b-a),people=count,room=rid,**({"proxy":1} if proxy else {}))
            label = ("代理予約する" if proxy else "予約する") if start == a else f"次の空き {clock(start)} から"
            action = f'<a class="{"button" if start == a else "minor"}" href="{link}">{label}　›</a>'
        tags = "".join(f'<em>{f}</em>' for f in room["features"].split())
        listing = "".join(f'<li>{booking_link(r,owner,admin)}</li>' for r in rows)
        details = f'<details><summary>この日の予約 {len(rows)}件</summary><ul>{listing}</ul></details>' if rows else '<small>この日の予約はありません</small>'
        cards.append((not free, f"""<article class="panel"><div class="line">
        <div><div class="title"><h2>{h(room["name"])}</h2>
        <strong class="{"ok" if free else "off"}">● {state}</strong></div>
        <p>{h(room["location"])}　定員 {room["capacity"]}人</p><div class="tags">{tags}</div></div>
        {action}</div>{timeline(rows,a,b,earliest)}{details}</article>"""))
    body += f"""<div class="line result"><h2>{day.month}月{day.day}日（{"月火水木金土日"[day.weekday()]}）
    {clock(a)} – {clock(b)}</h2><div class="actions">{arrows}</div></div>
    <div class="line legend"><b>空き {available} / {total} 室</b>
    <small><i class="free"></i>空き　<i class="busy"></i>予約済　<i class="past"></i>経過　下線は希望時間</small></div>"""
    if a<earliest:
        body += '<p class="notice">開始時刻が過ぎています。これからの時間を選んでください。</p>'
    elif proxy:
        body += '<p class="notice">代理予約中です。自分の予定にかかわらず、会議室の空きを表示しています。</p>'
    else:
        for r in personal:
            if r["start"] < b and r["end"] > a:
                body += (f'<p class="notice">自分の予約（{span(r)}）と重なります。'
                         '空室数は部屋の空き状況です。次の候補は自分の予定を避けています。 '
                         f'<a href="/edit?id={r["id"]}">予約の部屋や時間を変更 ›</a>　'
                         f'<a href="{url("/",day=day,proxy=1,**search)}">同じ時間に別室を代理予約 ›</a></p>')
    body += "".join(c[1] for c in sorted(cards,key=lambda c:c[0])) or '<div class="panel">該当する会議室がありません。日時や条件を変更してください。</div>'
    return page("空き状況", body, admin)


def weekday(day):
    return "月火水木金土日"[date.fromisoformat(day).weekday()]


def repeat_options():
    options = "".join(f'<option value="{n}">毎週 ・ 全{n}回</option>' for n in range(2,53))
    return f"""<label>繰り返し<select name="weeks"><option value="1">今回のみ</option>{options}</select>
    <small>初回を含む回数です。毎週の場合は確定前に各日を確認でき、休みの週も除外できます。</small></label>"""


def review(db,data,plan,admin):
    room = lookup(db,"rooms",data["room"])
    first,last = plan[0][0],plan[-1][0]
    fields = {k:data.get(k,"") for k in ("room","day","start","end","title","contact","people","weeks")}
    if data.get("proxy") == "1":
        fields["proxy"] = "1"
    items = []
    for day,error,skip in plan:
        status = f'<span class="red">{h(error)}</span>' if error else '<strong class="ok">空きあり</strong>'
        items.append(f"""<li><div class="line"><b>{day}（{weekday(day)}）</b>
            <label class="check"><input type="checkbox" name="skip_{day}" value="1"
            {"checked" if skip else ""}>この日を除外</label></div>{status}</li>""")
    return page("定例予約の確認",f"""<div class="narrow">{heading("定例予約の確認","まだ保存されていません。重複した日は除外するか、ブラウザで戻って条件を変更してください。")}
        <form class="panel stack" method="post" action="/save">
        {hidden(**fields,confirm="weekly")}<h2>{"代理予約 ・ " if "proxy" in fields else ""}{h(room["name"])} ・ 毎週{weekday(first)}曜日</h2>
        <div>{first} 〜 {last}（全{len(plan)}週）<br>{h(data["start"])} – {h(data["end"])}
        ・ {h(data.get("title") or "会議")} ・ {h(data["contact"])}（{h(data["people"])}人）</div>
        <ul>{"".join(items)}</ul>
        <small>除外していない日に重複がある場合は、1件も保存しません。</small>
        <button>除外した日を除いて予約を確定</button><a href="/">予約をやめる</a></form></div>""",admin)


def series_list(rows):
    items = "".join(f'<li><a href="/detail?id={r["id"]}">{r["day"]}（{weekday(r["day"])}） '
                    f'{span(r)}　{h(r["name"])} ›</a></li>' for r in rows)
    return f'<details class="panel" open><summary>定例予約 ・ 全{len(rows)}件</summary><ul>{items}</ul></details>'


def bulk_fields(db,r,scope="following"):
    rows = members(db,r,scope)
    label = "今後の未開始分" if scope == "upcoming" else "この日以降"
    items = "".join(f'<li>{row["day"]}　{span(row)}　{h(row["name"])} ・ '
                    f'{"代理予約 ・ " if row["proxy"] else ""}{h(row["title"])} ・ {h(row["contact"])}（{row["people"]}人）</li>' for row in rows)
    return (hidden(scope=scope,snapshot=snapshot(rows)) +
            f'<section><b>対象は{label}の全{len(rows)}件です</b><ul>{items}</ul></section>')


def booking_form(db, q, owner, admin, editing):
    scope = q.get("scope")
    bulk = editing and scope in ("following","upcoming")
    if editing:
        r = authorized(db,q.get("id"),owner,admin)
        day,a,b,count = (r[k] for k in ("day","start","end","people"))
        rid = r["room"]
        extra = hidden(id=r["id"],rev=r["rev"])
        title,contact = r["title"],r["contact"]
        if bulk:
            extra += bulk_fields(db,r,scope) + """<p class="notice">開いた回から変更した項目だけを全件に反映します。
            開始・終了はセットで反映します。日付は変わりません。</p>"""
    else:
        day,a,b,count = slot(q)
        rid = lookup(db,"rooms",q.get("room"))["id"]
        title = contact = extra = ""
        if overlaps(db,rid,day,a,b):
            raise Problem("選んだ枠は予約済みです。別の時間を選んでください。",409)
    options = ""
    for room in db.execute("SELECT * FROM rooms WHERE active ORDER BY capacity,name"):
        options += f'<option value="{room["id"]}" {"selected" if room["id"]==rid else ""}>{h(room["name"])}　{h(room["location"])} / {room["capacity"]}人</option>'
    if not lookup(db,"rooms",str(rid))["active"]:
        raise Problem("この会議室は利用停止中です。",409)
    proxy = r["proxy"] if editing else q.get("proxy") == "1"
    label = "予約を変更" if editing else "新しい予約"
    if editing and r["series"]:
        label = {"following":"この日以降を一括変更","upcoming":"今後の全回を変更"}.get(scope,"今回のみ変更")
    align = """<fieldset><legend>個別に変更した回も今の入力値にそろえる</legend>
        <label class="check"><input type="checkbox" name="align_room">会議室をそろえる</label>
        <label class="check"><input type="checkbox" name="align_time">時間をそろえる</label>
        <small>開いた回と同じ値に統一するときだけ選んでください。</small></fieldset>""" if bulk else ""
    body = f"""<div class="narrow">{heading(label,"予約者名と件名は予定表に表示されます。機密情報は入力しないでください。")}
    <form class="panel stack" method="post" action="/save">{extra}
    <label>会議室<select name="room">{options}</select></label>
    <div class="fields">{inputs(day,a,b,count,bulk)}</div>
    {align}{"" if editing else repeat_options()}
    <label class="check"><input type="checkbox" name="proxy" value="1" {"checked" if proxy else ""}>代理予約（別室の同時予約を許可）</label>
    <label>予約者名<input required maxlength="30" name="contact" value="{h(contact)}" placeholder="氏名（同姓同名なら部署名も）">
    <small>通常は同じブラウザ・同じ名前の重複を防ぎます。代理予約は別室との重複を許可し、このブラウザで管理します。</small></label>
    <label>件名（任意）<input maxlength="50" name="title" value="{h(title)}" placeholder="会議"></label>
    <div class="actions"><button>{"対象を一括変更" if bulk else "変更を保存" if editing else "予約を確定（毎週は確認へ）"}</button><a href="/">空き状況へ</a></div></form></div>"""
    return page(label,body,admin)


def detail(db,q,owner,admin):
    r = authorized(db,q.get("id"),owner,admin)
    room = lookup(db,"rooms",str(r["room"]))
    t = now()
    active = (r["day"],r["end"]) > (str(t.date()),t.hour*60+t.minute)
    title = "予約の詳細"
    if q.get("saved") == str(r["rev"]):
        title = "予約しました" if r["rev"]==1 else "予約を変更しました"
    cancel = "confirm" in q
    bulk = cancel and q.get("scope") == "following"
    if cancel:
        title = "この日以降を取り消しますか？" if bulk else "この予約を取り消しますか？"
    actions = "終了済み"
    if active and cancel:
        actions = f"""<form class="stack" method="post" action="/cancel">{hidden(id=r["id"],rev=r["rev"])}
        {bulk_fields(db,r) if bulk else ""}
        <button class="danger">{"対象をすべて取り消す" if bulk else "取り消しを確定"}</button></form><a href="/detail?id={r["id"]}">戻る</a>"""
    elif active:
        actions = f"""<a class="button" href="/edit?id={r["id"]}">変更する</a>
        <a class="red" href="/detail?id={r["id"]}&amp;confirm=1">予約を取り消す</a>"""
        if r["series"]:
            actions = f"""<a class="button" href="/edit?id={r["id"]}">今回のみ変更</a>
            <a class="minor" href="/edit?id={r["id"]}&amp;scope=following">この日以降を変更</a>
            <a class="red" href="/detail?id={r["id"]}&amp;confirm=1">今回のみ取り消す</a>
            <a class="red" href="/detail?id={r["id"]}&amp;confirm=1&amp;scope=following">この日以降を取り消す</a>"""
    group = ""
    if r["series"] and not cancel:
        rows = members(db,r)
        group = series_list(rows)
        future = [x["id"] for x in rows if (x["day"],x["start"]) > (str(t.date()),t.hour*60+t.minute)]
        if future:
            key = r["id"] if r["id"] in future else future[0]
            actions += f' <a class="minor" href="/edit?id={key}&amp;scope=upcoming">今後の全回を変更（{len(future)}件）</a>'
    return page(title,f"""<div class="narrow">{heading(title)}<div class="panel stack">
        <h2>{"代理予約 ・ " if r["proxy"] else ""}{h(room["name"])}　{h(room["location"])}</h2><b>{r["day"]}　{span(r)}</b>
        <div>{h(r["title"])} ・ {h(r["contact"])}（{r["people"]}人）</div>
        <div class="actions">{actions}</div></div>{group}<a href="/mine">自分の予約へ</a>　<a href="/">空き状況へ</a></div>""",admin,"/mine")


def mine(db,q,owner,admin):
    t = now()
    body = heading("自分の予約","このブラウザから登録した進行中・今後の予約です。Cookieを消すと操作できなくなります。")
    if "cancelled" in q:
        body += '<p class="notice">予約を取り消しました。</p>'
    cards = []
    for r in personal_schedule(db,owner,t):
        warning = ('<p class="notice">同じブラウザまたは予約者名の予定と重なっています。'
                   '予約を開いて時間の変更や取り消しができます。</p>' if r["conflict"] else "")
        cards.append(f'<article class="panel"><h3>{r["day"]}　{h(r["name"])}</h3>'
                     f'{warning}{booking_link(r,owner,admin)}</article>')
    return page("自分の予約",body+("".join(cards) or '<p class="panel">今後の予約はありません。</p>')+'<a href="/">会議室を探す ›</a>',admin,"/mine")


def rooms(db,q,admin):
    body = heading("会議室管理")
    if not admin:
        body += """<form class="panel stack" action="/login" method="post">
        <label>起動時に表示された管理コード<input type="password" name="code" required></label>
        <button>管理を開始</button></form>"""
    else:
        body += '<p>管理中は空き状況の「この日の予約」から、全員の予約を操作できます。</p>'
        if "saved" in q:
            body += '<p class="notice">会議室を保存しました。</p>'
        for r in [*db.execute("SELECT * FROM rooms ORDER BY id"),None]:
            name = h(r["name"]) if r else "＋ 会議室を追加"
            state = "（利用停止中）" if r and not r["active"] else ""
            extra = hidden(id=r["id"],rev=r["rev"]) if r else ""
            body += f"""<details class="panel"><summary>{name}{state}</summary>
            <form class="stack" method="post" action="/room">{extra}
            <label>会議室名<input required maxlength="30" name="name" value="{name if r else ""}"></label>
            <label>場所<input maxlength="40" name="location" value="{h(r["location"]) if r else ""}"></label>
            <label>定員<input type="number" required min="1" max="999" name="capacity" value="{r["capacity"] if r else 4}"></label>
            <div class="checks">{features(r["features"].split() if r else [])}</div>
            <label class="check"><input type="checkbox" name="active" {"checked" if not r or r["active"] else ""}>予約を受け付ける</label>
            <button>会議室を保存</button></form></details>"""
    return page("会議室管理",'<div class="narrow">'+body+"</div>",admin,"/rooms")
