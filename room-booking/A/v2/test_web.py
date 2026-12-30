import tempfile
import unittest
from datetime import timedelta
from html.parser import HTMLParser
from http.client import HTTPConnection
from pathlib import Path
from threading import Thread
from urllib.parse import urlencode

from server import create_server
from store import now


class Document(HTMLParser):
    def __init__(self, body):
        super().__init__()
        self.links = []
        self.fields = {}
        self.action = None
        self.body = body
        self.feed(body)

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "a":
            self.links.append(a["href"])
        if tag == "form":
            self.action = a.get("action")
        if tag == "input":
            self.fields[a["name"]] = a.get("value", "")
        if tag == "select":
            self.select = a["name"]
        if tag == "option" and "selected" in a:
            self.fields[self.select] = a["value"]

    def link(self, prefix):
        return next(url for url in self.links if url.startswith(prefix))


class Workflow(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(dir=Path(__file__).parent)
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "bookings.sqlite3"
        self.cookies = {}
        self.start()
        self.addCleanup(self.stop)

    def start(self):
        self.server = create_server(self.path, 0)
        self.thread = Thread(target=self.server.serve_forever)
        self.thread.start()

    def stop(self):
        self.server.shutdown()
        self.thread.join()
        self.server.server_close()

    def visit(self, url, data=None, user="A", status=200):
        client = HTTPConnection(*self.server.server_address, timeout=5)
        headers = {"Cookie": self.cookies.get(user, ""),
                   "Content-Type": "application/x-www-form-urlencoded"}
        client.request("POST" if data else "GET", url, urlencode(data) if data else None, headers)
        response = client.getresponse()
        body = response.read().decode()
        client.close()
        if response.getheader("Set-Cookie"):
            self.cookies[user] = response.getheader("Set-Cookie").split(";")[0]
        if response.status == 303:
            self.assertEqual(status, 200)
            return self.visit(response.getheader("Location"), user=user)
        self.assertEqual(response.status, status, body)
        return Document(body)

    def test_round_trip(self):
        home = self.visit("/")
        self.assertIn("空き状況", home.body)
        self.assertIn("nav", self.visit("/style.css").body)
        day = str(now().date() + timedelta(days=1))
        search = dict(home.fields, day=day, start="10:00", end="11:00", people="8")
        url = "/?" + urlencode(search)
        results = self.visit(url)
        self.assertNotIn("青葉", results.body)
        self.assertIn("空き 2 室", results.body)
        form = self.visit(results.link("/new?"))
        other = self.visit(results.link("/new?"), user="B")
        saved = self.visit(form.action, dict(form.fields, name="予約者甲", title="<資料>"))
        self.assertIn("予約しました", saved.body)
        self.assertIn("&lt;資料&gt;", saved.body)
        self.assertNotIn("<資料>", saved.body)
        self.assertIn("空き 1 室", self.visit(url, user="B").body)
        conflict = self.visit(other.action, dict(other.fields, name="予約者乙"), user="B", status=409)
        self.assertIn("予約済み", conflict.body)
        self.assertEqual(conflict.fields["name"], "予約者乙")
        self.stop()
        self.start()
        mine = self.visit(saved.link("/mine"))
        edit = self.visit(mine.link("/edit"))
        self.visit(mine.link("/edit"), user="B", status=409)
        self.assertIn("変更を保存しました", self.visit(edit.action, dict(edit.fields, end="11:30")).body)
        confirm = self.visit(self.visit("/mine").link("/cancel"))
        self.assertIn("11:30", confirm.body)
        self.assertIn("取り消しました", self.visit(confirm.action, confirm.fields).body)
        self.assertIn("空き 2 室", self.visit(url).body)
        self.assertIn("予約はありません", self.visit("/mine").body)

    def test_two_rooms_one_person(self):
        day = str(now().date() + timedelta(days=1))
        query = urlencode(dict(day=day, start="10:00", end="11:00"))
        first = self.visit("/new?room=a&" + query)
        second = self.visit("/new?room=b&" + query)
        self.visit(first.action, dict(first.fields, name="予約者甲"))
        conflict = self.visit(second.action, dict(second.fields, name="予約者甲", title="打合せ"), status=409)
        self.assertIn("青葉", conflict.body.split('role="alert">')[1].split("</p>")[0])
        self.assertIn("10:00〜11:00", conflict.body)
        self.assertEqual(conflict.fields["title"], "打合せ")
        self.assertEqual(self.visit("/mine").body.count("10:00〜11:00"), 1)
        schedule = self.visit("/?" + query + "&people=8")
        self.assertIn("自分の予約と重なります", schedule.body)
        self.assertNotIn("自分の予約と重なります", self.visit("/?" + query, user="B").body)
