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
            self.b.request("/save",dict(self.booking,start=start,end=end),409)
        self.b.post("/save",dict(self.booking,start="09:00",end="10:00"))
        self.b.post("/save",dict(self.booking,start="11:00",end="11:30"))
        self.b.post("/save",dict(self.booking,room=2))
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
