import http.client
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from html.parser import HTMLParser
from http.cookies import SimpleCookie
from pathlib import Path
from urllib.parse import urlencode

from booking import now
from server import make_server


class Page(HTMLParser):
    def __init__(self, raw):
        super().__init__()
        self.links, self.values, self.forms = [], {}, []
        self.feed(raw)

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == 'a':
            self.links.append(a['href'])
        if tag == 'form':
            self.forms.append(a['action'])
        if tag == 'option' and 'selected' in a:
            self.values['room'] = a['value']
        if tag == 'input' and (a.get('type') != 'checkbox' or 'checked' in a):
            self.values[a['name']] = a.get('value','')


class Client:
    def __init__(self,server):
        self.server = server
        self.cookies = SimpleCookie()

    def request(self, path, data=None, status=200, origin=None):
        conn = http.client.HTTPConnection(self.server.host, timeout=10)
        headers = {"Cookie":self.cookies.output(header='',sep=';').strip(),
                   "Origin":origin or "http://"+self.server.host,
                   "Content-Type":"application/x-www-form-urlencoded"}
        conn.request('GET' if data is None else 'POST',path,
                     None if data is None else urlencode(data),headers)
        response = conn.getresponse()
        body = response.read().decode()
        for k,v in response.getheaders():
            if k.lower() == "set-cookie":
                self.cookies.load(v)
        conn.close()
        if status is not None and status != response.status:
            raise AssertionError((path,status,response.status,body[:950]))
        if status is None:
            return response.status
        return response.getheader("Location") or body

    def post(self,path,data):
        return self.request(path,data,303)


class Roomnote(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=Path(__file__).parent)
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)/"test.sqlite"
        self.start()
        self.day = str(now().date()+timedelta(days=2))
        self.args = dict(day=self.day,start="10:00",end="11:00",people="3")
        self.booking = dict(self.args,room="1",contact="試験",title="打合せ")
        self.a = self.client()
        self.b = self.client()

    def start(self):
        self.server = make_server(self.path,0)
        threading.Thread(target=self.server.serve_forever,args=(.02,),daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def client(self):
        c = Client(self.server)
        c.request("/")
        return c

    def search(self,**kwargs):
        return self.a.request("/?"+urlencode(dict(self.args,**kwargs)))

    def test_flow(self):
        result = self.search(ホワイトボード=1)
        self.assertIn("空き 3 / 3 室",result)
        self.assertNotIn("朝凪",result)
        page = Page(result)
        form = Page(self.a.request(next(x for x in page.links if x.startswith("/book?"))))
        self.assertEqual(form.values,dict(self.args,room="1",contact="",title=""))
        link = self.a.post(form.forms[0],dict(form.values,contact="試験",title="<b>非公開&"))
        detail = self.a.request(link)
        self.assertIn("予約しました",detail)
        self.assertIn("&lt;b&gt;非公開&amp;",detail)
        self.assertIn("試験",self.a.request("/mine"))
        self.assertNotIn("試験",self.b.request("/mine"))
        self.assertIn("次の空き 11:00",self.search())
        self.assertNotIn("青葉",self.search(free=1))
        edit = Page(self.a.request(next(x for x in Page(detail).links if x.startswith("/edit"))))
        link = self.a.post(edit.forms[0],dict(edit.values,room=2,end="11:30"))
        self.assertIn("朝凪",self.a.request(link))
        self.assertIn("青葉",self.search(free=1))
        self.a.request("/save",edit.values,409)
        self.a.request("/cancel",edit.values,409)
        confirm = next(x for x in Page(self.a.request(link)).links if "confirm" in x)
        form = Page(self.a.request(confirm))
        self.a.post(form.forms[0],form.values)
        self.assertIn("空き 4 / 4 室",self.search())
        self.a.request(link,status=404)

    def test_intervals(self):
        self.a.post("/save",self.booking)
        for start,end in [("09:45","10:15"),("10:15","10:30"),("09:00","12:00"),
                          ("10:45","11:15"),("10:00","11:00")]:
            self.b.request("/save",dict(self.booking,start=start,end=end,contact="別の人"),409)
        self.b.post("/save",dict(self.booking,start="09:00",end="10:00"))
        self.b.post("/save",dict(self.booking,start="11:00",end="11:30"))
        self.b.post("/save",dict(self.booking,room=2,contact="別の人"))
        self.a.request("/save",dict(self.booking,id=1,rev=1,room=2),409)
        self.assertIn("次の空き 11:30",self.search())
        self.assertIn("青葉",self.a.request("/detail?id=1"))

    def test_access(self):
        link = self.a.post("/save",self.booking)
        self.b.request(link,status=403)
        self.b.request("/edit?id=1",status=403)
        self.b.request("/save",dict(self.booking,id=1,rev=1),403)
        self.b.request("/cancel",dict(id=1,rev=1),403)
        self.a.request("/cancel",dict(id=1,rev=1),403,origin="http://127.0.0.1:1")
        self.b.request("/room",dict(name="試験",capacity=8),403)
        self.b.request("/login",dict(code="wrong"),403)
        self.b.post("/login",dict(code=self.server.code))
        self.b.post("/cancel",dict(id=1,rev=1))
        self.b.post("/logout",{})
        self.b.request("/room",dict(name="試験",capacity=8),403)

    def test_rooms(self):
        self.b.post("/login",dict(code=self.server.code))
        room = dict(name="試験室",capacity=5,active="on",モニター=1)
        self.b.post("/room",room)
        self.b.request("/room",room,409)
        self.assertIn("試験室",self.search(モニター=1))
        self.a.post("/save",dict(self.booking,room=5))
        update = dict(room,id=5,rev=1)
        self.b.request("/room",dict(update,capacity=2),409)
        del update["active"]
        self.b.request("/room",update,409)
        self.a.post("/cancel",dict(id=1,rev=1))
        self.b.post("/room",update)
        self.assertNotIn("試験室",self.search())
        self.a.request("/save",dict(self.booking,room=5),400)

    def test_invalid(self):
        for change in [dict(day="2026-02-30"),dict(day="2000-01-01"),dict(people=0),
                       dict(people=5),dict(start="10:01"),dict(end="10:00"),dict(end="09:30"),
                       dict(title="a"*51),dict(contact="  "),dict(contact="　　"),dict(contact="a\nb"),dict(room="-1")]:
            self.a.request("/save",dict(self.booking,**change),400)
        self.assertIn("空き 4 / 4 室",self.search())

    def test_race(self):
        clients = [self.client() for _ in range(6)]
        gate = threading.Barrier(len(clients))
        def compete(client):
            gate.wait(timeout=5)
            return client.request("/save",self.booking,None)
        with ThreadPoolExecutor(max_workers=6) as pool:
            self.assertEqual(sorted(pool.map(compete, clients)),[303]+[409]*5)
        self.assertEqual(self.search().count("打合せ"),1)

    def test_restart(self):
        link = self.a.post("/save",self.booking)
        self.server.shutdown()
        self.server.server_close()
        self.start()
        self.a.server = self.server
        self.assertIn("打合せ",self.a.request(link))

    def test_japanese_name(self):
        self.a.post("/save",dict(self.booking,contact="試験　利用者"))

    def test_ongoing(self):
        from unittest.mock import patch
        t = now().replace(hour=9,minute=0)
        data = dict(self.booking,day=str(t.date()))
        with patch("booking.now",return_value=t):
            self.a.post("/save",data)
        with patch("booking.now",return_value=t.replace(hour=10,minute=5)):
            self.a.post("/save",dict(data,id=1,rev=1,end="11:30"))
            self.a.request("/save",dict(data,id=1,rev=2,start="09:45"),400)
            self.a.request("/save",dict(data,id=1,rev=2,room=2),400)
            self.a.post("/cancel",dict(id=1,rev=2))

    def test_person_intervals(self):
        self.a.post("/save",self.booking)
        other = dict(self.booking,room=2,contact="別表記")
        for start,end in [("09:45","10:15"),("10:15","10:30"),("09:00","12:00"),
                          ("10:45","11:15"),("10:00","11:00")]:
            with self.subTest(start=start):
                message = self.a.request("/save",dict(other,start=start,end=end),409)
                self.assertIn("青葉",message)
                self.assertIn("10:00",message)
                self.assertIn("/edit?id=1",Page(message).links)
        self.a.post("/save",dict(other,start="09:00",end="10:00"))
        self.a.post("/save",dict(other,start="11:00",end="11:30"))
        self.a.post("/save",dict(other,day=str(now().date()+timedelta(days=3))))

    def test_contact_across_browsers(self):
        self.a.post("/save",dict(self.booking,contact="Ａb　テスト"))
        data = dict(self.booking,room=2,contact="  a B ﾃｽﾄ ")
        message = self.b.request("/save",data,409)
        self.assertIn("同じ予約者名",message)
        self.assertNotIn("/edit?id=1",Page(message).links)
        self.b.request("/edit?id=1",status=403)
        self.b.post("/save",dict(data,contact="営業 Ａb テスト"))
        self.a.post("/cancel",dict(id=1,rev=1))
        self.client().post("/save",dict(data,room=3))

    def test_admin_edits_use_original_owner(self):
        self.a.post("/save",self.booking)
        later = dict(self.booking,room=2,start="11:00",end="12:00",contact="別表記")
        self.a.post("/save",later)
        self.b.post("/save",dict(self.booking,room=3,contact="担当者"))
        self.b.post("/login",dict(code=self.server.code))
        edit = dict(later,id=2,rev=1,start="10:45")
        self.b.request("/save",edit,409)
        self.assertIn("11:00",self.a.request("/detail?id=2"))
        self.b.post("/save",dict(self.booking,id=1,rev=1,room=4))
        self.assertIn("大空",self.a.request("/detail?id=1"))
        self.b.request("/save",dict(self.booking,id=1,rev=2,room=4,contact="担当者"),409)

    def test_person_race(self):
        clients = [self.client() for _ in range(4)]
        gate = threading.Barrier(4)
        def compete(room):
            gate.wait(timeout=5)
            return clients[room-1].request("/save",dict(self.booking,room=room),None)
        with ThreadPoolExecutor(max_workers=4) as pool:
            self.assertEqual(sorted(pool.map(compete,range(1,5))),[303]+[409]*3)
        self.assertEqual(self.search().count("打合せ"),1)

    def test_search_avoids_own_schedule(self):
        self.a.post("/save",self.booking)
        self.a.post("/save",dict(self.booking,room=3,start="11:00",end="11:30"))
        self.b.post("/save",dict(self.booking,room=2,start="12:00",end="13:00",contact="別の人"))
        result = self.search(free=1,people=5)
        self.assertIn("自分の予約（10:00",result)
        self.assertIn("/edit?id=1",Page(result).links)
        links = [x for x in Page(result).links if x.startswith("/book?")]
        self.assertEqual(len(links),3)
        for link in links:
            form = Page(self.a.request(link))
            self.assertEqual(form.values["start"],"13:00" if form.values["room"]=="2" else "11:30")
        self.assertIn("予約する",self.b.request("/?"+urlencode(self.args)))

    def test_existing_overlaps_are_preserved_and_resolvable(self):
        from booking import database, initialize
        self.a.post("/save",self.booking)
        with database(self.path,True) as db:
            db.execute("""INSERT INTO reservations(room,day,start,end,people,title,contact,owner)
                SELECT 2,day,start,end,people,title,'別表記',owner FROM reservations WHERE id=1""")
            db.execute("""INSERT INTO reservations(room,day,start,end,people,title,contact,owner)
                SELECT 3,day,start,end,people,title,'試 験','another' FROM reservations WHERE id=1""")
        initialize(self.path)
        self.assertEqual(self.a.request("/mine").count("重なっています"),2)
        self.a.post("/cancel",dict(id=2,rev=1))
        self.assertEqual(self.a.request("/mine").count("重なっています"),1)
        self.a.post("/save",dict(self.booking,id=1,rev=1,start="11:00",end="12:00"))
        self.assertNotIn("重なっています",self.a.request("/mine"))
        self.assertEqual(self.search().count("打合せ"),2)
        self.a.request("/detail?id=3",status=403)

    def test_ongoing_extension_checks_remaining_time(self):
        from unittest.mock import patch
        from booking import database
        t = now().replace(hour=9,minute=0)
        data = dict(self.booking,day=str(t.date()))
        with patch("booking.now",return_value=t):
            self.a.post("/save",data)
            self.a.post("/save",dict(data,room=3,start="11:15",end="12:00"))
        with database(self.path,True) as db:
            db.execute("""INSERT INTO reservations(room,day,start,end,people,title,contact,owner)
                SELECT 2,day,start,615,people,title,contact,owner FROM reservations WHERE id=1""")
        with patch("booking.now",return_value=t.replace(hour=10,minute=30)):
            self.a.request("/save",dict(data,id=1,rev=1,end="11:30"),409)
            self.a.post("/save",dict(data,id=1,rev=1,end="11:15"))

    def weekly(self, weeks=4, **overrides):
        data = dict(self.booking,weeks=str(weeks))
        data.update(overrides)
        return data

    def week(self,n):
        from datetime import date
        return str(date.fromisoformat(self.day)+timedelta(weeks=n))

    def test_weekly_preview_and_confirm(self):
        preview = self.a.request("/save",self.weekly())
        self.assertIn("毎週",preview)
        self.assertIn("今後の予約はありません",self.a.request("/mine"))
        for n in range(4):
            self.assertIn(self.week(n),preview)
        form = Page(preview)
        link = self.a.post("/save",form.values)
        detail = self.a.request(link)
        self.assertIn("全4件",detail)
        for n in range(4):
            self.assertIn(self.week(n),detail)
        self.assertEqual(self.a.request("/mine").count("打合せ"),4)
        self.a.request("/save",form.values,409)
        self.assertEqual(self.a.request("/mine").count("打合せ"),4)

    def test_weekly_skip_and_late_conflicts(self):
        self.b.post("/save",dict(self.booking,day=self.week(1),contact="別の人"))
        self.b.post("/save",dict(self.booking,day=self.week(2),room=2))
        preview = self.a.request("/save",self.weekly())
        self.assertIn("この時間に別の予約",preview)
        self.assertIn("同じ予約者名",preview)
        form = Page(preview).values
        self.a.request("/save",form,409)
        self.assertIn("今後の予約はありません",self.a.request("/mine"))
        for n in (1,2):
            form["skip_"+self.week(n)] = "1"
        self.b.post("/save",dict(self.booking,day=self.week(3),contact="別の人"))
        conflict = self.a.request("/save",form,409)
        self.assertIn(self.week(3),conflict)
        self.assertIn("今後の予約はありません",self.a.request("/mine"))
        form = Page(conflict).values
        form["skip_"+self.week(3)] = "1"
        link = self.a.post("/save",form)
        self.assertIn("全1件",self.a.request(link))
        self.assertEqual(self.a.request("/mine").count("打合せ"),1)

    def test_weekly_limits(self):
        for weeks in (0,53,-1,"1.5",""):
            self.a.request("/save",self.weekly(weeks),400)
        self.a.request("/save",self.weekly(day="9999-12-30"),400)
        form = Page(self.a.request("/save",self.weekly(52))).values
        for n in range(52):
            form["skip_"+self.week(n)] = "1"
        self.a.request("/save",form,400)
        form.pop("skip_"+self.week(51))
        link = self.a.post("/save",form)
        self.assertIn(self.week(51),self.a.request(link))

    def test_weekly_concurrent_confirm(self):
        first = Page(self.a.request("/save",self.weekly())).values
        second = Page(self.b.request("/save",self.weekly(day=self.week(3),room=2))).values
        gate = threading.Barrier(2)
        def compete(pair):
            gate.wait(timeout=5)
            return pair[0].request("/save",pair[1],None)
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = pool.map(compete,[(self.a,first),(self.b,second)])
            self.assertEqual(sorted(results),[303,409])
        self.assertEqual(sorted(c.request("/mine").count("打合せ") for c in (self.a,self.b)),[0,4])

    def create_weekly(self):
        return self.a.post("/save",Page(self.a.request("/save",self.weekly())).values)

    def test_weekly_single_and_following(self):
        self.create_weekly()
        single = Page(self.a.request("/edit?id=1")).values
        self.a.post("/save",dict(single,title="初回のみ"))
        detail = self.a.request("/detail?id=2")
        self.assertIn("打合せ",detail)
        edit_url = next(x for x in Page(detail).links if "/edit?" in x and "following" in x)
        form = Page(self.a.request(edit_url)).values
        self.b.request(edit_url,status=403)
        self.b.request("/save",form,403)
        self.a.post("/save",dict(form,room=2,start="09:30",title="更新"))
        self.assertIn("初回のみ",self.a.request("/detail?id=1"))
        self.assertEqual(self.a.request("/mine").count("更新"),3)
        cancel_url = next(x for x in Page(detail).links if "confirm" in x and "following" in x)
        cancel = Page(self.a.request(cancel_url)).values
        self.b.request("/cancel",cancel,403)
        self.a.post("/cancel",dict(id=3,rev=2))
        self.a.request("/cancel",cancel,409)
        self.assertEqual(self.a.request("/mine").count("更新"),2)
        self.a.post("/cancel",Page(self.a.request(cancel_url)).values)
        self.assertNotIn("更新",self.a.request("/mine"))
        self.assertIn("初回のみ",self.a.request("/mine"))

    def test_weekly_bulk_conflict_rolls_back(self):
        self.create_weekly()
        self.b.post("/save",dict(self.booking,day=self.week(3),room=2,contact="別の人"))
        self.b.post("/login",dict(code=self.server.code))
        form = Page(self.b.request("/edit?id=2&scope=following")).values
        error = self.b.request("/save",dict(form,room=2),409)
        self.assertIn(self.week(3),error)
        self.assertEqual(self.a.request("/mine").count("青葉"),4)
        self.b.post("/save",dict(form,room=3))
        self.assertEqual(self.a.request("/mine").count("木立"),3)
        self.assertNotIn("木立",self.b.request("/mine"))

    def test_weekly_migration(self):
        from booking import database,initialize
        self.a.post("/save",self.booking)
        with database(self.path,True) as db:
            db.execute("DROP INDEX by_series")
            db.execute("ALTER TABLE reservations DROP COLUMN series")
        initialize(self.path)
        initialize(self.path)
        self.assertIn("打合せ",self.a.request("/mine"))
        self.a.request("/edit?id=1&scope=following",status=400)
        form = self.a.request("/save",self.weekly(day=self.week(1)))
        self.a.post("/save",Page(form).values)
        self.assertEqual(self.a.request("/mine").count("打合せ"),5)

    def test_full_year_from_form_and_restart(self):
        from datetime import date
        first = date(now().year+1,12,29)
        page = self.a.request("/book?"+urlencode(dict(self.args,day=first,room=1)))
        self.assertIn('select name="weeks"',page)
        self.assertIn('value="52"',page)
        form = Page(page)
        preview = self.a.request(form.forms[0],dict(form.values,weeks=52,contact="試験"))
        self.assertIn(str(first+timedelta(days=7)),preview)
        link = self.a.post("/save",Page(preview).values)
        self.server.shutdown()
        self.server.server_close()
        self.start()
        self.a.server = self.server
        detail = self.a.request(link)
        self.assertIn("全52件",detail)
        for n in range(52):
            self.assertIn(str(first+timedelta(weeks=n)),detail)
        self.assertEqual(self.a.request("/mine").count("定例"),52)
        self.a.post("/cancel",Page(self.a.request("/detail?id=1&confirm=1&scope=following")).values)
        self.assertIn("今後の予約はありません",self.a.request("/mine"))

    def test_proxy_booking(self):
        self.a.post("/save",self.booking)
        other = dict(self.booking,room=2,proxy="1")
        self.a.request("/save",dict(other,room=1),409)
        link = self.a.post("/save",other)
        self.assertIn("代理予約",self.a.request(link))
        self.b.request(link,status=403)
        self.assertNotIn("重なっています",self.a.request("/mine"))
        edit = Page(self.a.request("/edit?id=2")).values
        self.assertEqual(edit.pop("proxy"),"1")
        self.a.request("/save",edit,409)
        self.a.post("/save",dict(edit,proxy="1",room=3))
        self.a.post("/cancel",dict(id=1,rev=1))
        self.a.post("/save",self.booking)
        self.assertEqual(self.a.request("/mine").count("打合せ"),2)

    def test_bulk_preserves_exceptions(self):
        self.create_weekly()
        self.a.post("/save",dict(self.booking,day=self.week(2),id=3,rev=1,
                                title="特別回",start="09:15",end="10:00",people=2))
        form = Page(self.a.request("/edit?id=2&scope=following")).values
        self.a.post("/save",dict(form,room=2))
        third = Page(self.a.request("/edit?id=3")).values
        self.assertEqual((third["room"],third["title"],third["people"],third["start"]),
                         ("2","特別回","2","09:15"))

    def test_proxy_from_search_and_weekly(self):
        self.create_weekly()
        link = next(x for x in Page(self.search()).links if "proxy=1" in x)
        result = self.a.request(link)
        self.assertIn("代理予約中",result)
        new = next(x for x in Page(result).links if x.startswith("/book?") and "room=2" in x)
        form = Page(self.a.request(new)).values
        self.assertEqual((form["start"],form["proxy"]),("10:00","1"))
        preview = self.a.request("/save",dict(form,weeks=4,contact="試験"))
        self.assertIn("代理予約",preview)
        self.a.post("/save",Page(preview).values)
        self.assertEqual(self.a.request("/mine").count("代理予約"),4)
        self.assertEqual(self.a.request("/mine").count("定例"),8)
        bulk = Page(self.a.request("/edit?id=5&scope=upcoming")).values
        self.a.request("/save",dict(bulk,room=1),409)
        self.a.request("/save",dict(bulk,proxy="0"),409)
        self.a.post("/save",dict(bulk,room=3,start="10:15",end="11:15"))
        self.assertEqual(self.a.request("/mine").count("木立"),4)
        self.assertEqual(self.a.request("/mine").count("代理予約"),4)

    def test_upcoming_scope_from_middle_and_align(self):
        self.create_weekly()
        edit = Page(self.a.request("/edit?id=2")).values
        self.a.post("/save",dict(edit,room=2,proxy="1",start="09:15",end="10:15"))
        detail = self.a.request("/detail?id=3")
        link = next(x for x in Page(detail).links if "upcoming" in x)
        form = Page(self.a.request(link)).values
        self.b.request("/save",dict(form,room=3),403)
        self.a.post("/save",dict(form,room=3,start="10:30",end="11:30"))
        mine = self.a.request("/mine")
        self.assertEqual(mine.count("木立"),4)
        self.assertEqual(mine.count("10:30"),4)
        self.assertEqual(mine.count("代理予約"),1)
        self.a.request("/save",dict(form,room=4),409)
        edit = Page(self.a.request("/edit?id=2")).values
        self.a.post("/save",dict(edit,room=2,start="09:15",end="10:15"))
        form = Page(self.a.request(link)).values
        self.a.post("/save",dict(form,align_room="on",align_time="on"))
        self.assertEqual(self.a.request("/mine").count("木立"),4)
        self.assertEqual(self.a.request("/mine").count("10:30"),4)

    def test_upcoming_excludes_started(self):
        from datetime import datetime
        from unittest.mock import patch
        self.create_weekly()
        stale = Page(self.a.request("/edit?id=3&scope=upcoming")).values
        t = datetime.fromisoformat(self.week(1)+"T10:15:00+09:00")
        with patch("booking.now",return_value=t),patch("views.now",return_value=t):
            self.a.request("/save",dict(stale,room=2),409)
            link = next(x for x in Page(self.a.request("/detail?id=1")).links if "upcoming" in x)
            form = Page(self.a.request(link)).values
            self.a.post("/save",dict(form,room=2))
            self.assertEqual(self.a.request("/mine").count("朝凪"),2)
            self.assertEqual(self.a.request("/mine").count("青葉"),1)
        self.assertEqual(self.a.request("/mine").count("青葉"),2)

    def test_proxy_race_same_room(self):
        clients = [self.client() for _ in range(4)]
        gate = threading.Barrier(4)
        def compete(c):
            gate.wait(timeout=5)
            return c.request("/save",dict(self.booking,proxy="1"),None)
        with ThreadPoolExecutor(max_workers=4) as pool:
            self.assertEqual(sorted(pool.map(compete,clients)),[303,409,409,409])

    def test_v3_series_migration(self):
        from booking import database,initialize
        self.create_weekly()
        with database(self.path,True) as db:
            db.execute("ALTER TABLE reservations DROP COLUMN proxy")
        initialize(self.path)
        initialize(self.path)
        self.assertEqual(self.a.request("/mine").count("定例"),4)
        self.a.request("/save",dict(self.booking,room=2),409)
        self.a.post("/save",dict(self.booking,room=2,proxy="1"))
