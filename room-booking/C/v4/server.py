"""Loopback-only Roomnote server. Run with python3 server.py."""
import argparse
import hashlib
import os
import re
import secrets
import sqlite3
from http.cookies import SimpleCookie, CookieError
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

import views
from booking import PersonConflict, Problem, database, initialize, reserve, save_room, number, weekly_plan, create_series, update_series

BASE = Path(__file__).resolve().parent


def params(raw):
    pairs = parse_qsl(raw, keep_blank_values=True, max_num_fields=80, errors="strict")
    data = dict(pairs)
    if len(data) != len(pairs):
        raise Problem("重複した入力があります。")
    return data


class Handler(BaseHTTPRequestHandler):
    def log_request(self, *args):
        pass

    def respond(self, status, body="", redirect=None, css=False):
        content = body.encode()
        self.send_response(status)
        self.send_header("Content-Type", ("text/css" if css else "text/html")+"; charset=utf-8")
        self.send_header("Cache-Control","no-store")
        self.send_header("Content-Length",str(len(content)))
        self.send_header("Content-Security-Policy",
                         "default-src 'none'; style-src 'self'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'")
        self.send_header("X-Content-Type-Options","nosniff")
        self.send_header("Referrer-Policy","same-origin")
        if redirect:
            self.send_header("Location",redirect)
        for cookie in self.new_cookies:
            self.send_header("Set-Cookie",cookie+"; HttpOnly; Path=/; SameSite=Strict")
        self.end_headers()
        self.wfile.write(content)

    def handle_request(self, post):
        self.new_cookies = []
        self.admin = False
        try:
            if self.headers.get("Host") != self.server.host:
                raise Problem("起動時のURLから開いてください。",403)
            if post and self.headers.get("Origin") != "http://"+self.server.host:
                raise Problem("画面から操作をやり直してください。",403)
            path = urlsplit(self.path)
            if not post and path.path == "/style.css":
                return self.respond(200,self.server.style,css=True)
            cookies = SimpleCookie(self.headers.get("Cookie",""))
            sid = cookies["user"].value if "user" in cookies else ""
            if not re.fullmatch("[0-9a-f]{64}", sid):
                if post:
                    raise Problem("Cookieを有効にして再度お試しください。",403)
                sid = secrets.token_hex(32)
                self.new_cookies.append(f"user={sid}; Max-Age=31536000")
            self.owner = hashlib.sha256(sid.encode()).hexdigest()
            self.admin = "manager" in cookies and secrets.compare_digest(
                cookies["manager"].value.encode(),self.server.manager.encode())
            if post:
                size = int(self.headers.get("Content-Length","0"))
                if not 0<size<=16384 or self.headers.get_content_type()!="application/x-www-form-urlencoded":
                    # A logout form has no fields.
                    if size != 0 or path.path != "/logout":
                        raise Problem("入力形式を確認してください。")
                data = params(self.rfile.read(size).decode())
                location = self.submit(path.path, data)
                if isinstance(location,tuple):
                    self.respond(*location)
                else:
                    self.respond(303,redirect=location)
            else:
                with database(self.server.db) as db:
                    body = self.render(db, path.path, params(path.query))
                self.respond(200,body)
        except (Problem, ValueError, CookieError, sqlite3.Error) as error:
            if isinstance(error,sqlite3.Error):
                error = Problem("保存先に接続できません。時間をおいて再度お試しください。",503)
            elif not isinstance(error,Problem):
                error = Problem("入力形式を確認してください。")
            if isinstance(error,PersonConflict):
                edit = (f'<a class="button" href="/edit?id={error.edit_id}">既存の予約を変更</a>'
                        if error.edit_id else "")
                return self.respond(409, views.page("予約時間が重なっています",
                    views.heading("予約時間が重なっています",error) +
                    '<p>入力内容を修正するにはブラウザで戻ってください。</p>' +
                    f'<div class="actions">{edit}<a href="/">空き状況へ</a></div>', self.admin))
            self.respond(error.status,views.page("操作できませんでした",
                views.heading("操作できませんでした",error)+
                '<p>入力を修正するにはブラウザで戻ってください。</p><a href="/">空き状況へ</a>',self.admin))

    def render(self, db, path, q):
        args = (db,q,self.owner,self.admin)
        if path == "/":
            return views.home(*args)
        if path in ("/book","/edit"):
            return views.booking_form(*args,editing=path=="/edit")
        if path == "/mine":
            return views.mine(*args)
        if path == "/detail":
            return views.detail(*args)
        if path == "/rooms":
            return views.rooms(db,q,self.admin)
        raise Problem("ページが見つかりません。",404)

    def submit(self,path,data):
        if path == "/login":
            if not secrets.compare_digest(data.get("code","").encode(),self.server.code.encode()):
                raise Problem("管理コードを確認してください。",403)
            self.new_cookies.append("manager="+self.server.manager)
            return "/rooms"
        if path == "/logout":
            self.new_cookies.append("manager=; Max-Age=0")
            return "/"
        with database(self.server.db,True) as db:
            if path == "/room":
                if not self.admin:
                    raise Problem("管理者専用です。",403)
                save_room(db,data)
                return "/rooms?saved=1"
            if path in ("/save","/cancel"):
                weeks = number(data.get("weeks","1"),1,52)
                if data.get("scope","single") not in ("single","following","upcoming"):
                    raise Problem("操作範囲を確認してください。")
                if weeks > 1:
                    if path != "/save":
                        raise Problem("予約の操作を確認してください。")
                    plan = weekly_plan(db,data,self.owner,self.admin,weeks)
                    confirmed = data.get("confirm") == "weekly"
                    if not confirmed or any(err and not skip for _,err,skip in plan):
                        return (409 if confirmed else 200), views.review(db,data,plan,self.admin)
                    key = create_series(db,data,self.owner,self.admin,plan)
                elif data.get("scope") in ("following","upcoming"):
                    if path == "/cancel" and data["scope"] == "upcoming":
                        raise Problem("取り消しの対象を確認してください。")
                    key = update_series(db,data,self.owner,self.admin,path=="/cancel")
                else:
                    key = reserve(db,data,self.owner,self.admin,path=="/cancel")
                if not key:
                    return "/mine?cancelled=1"
                revision = db.execute("SELECT rev FROM reservations WHERE id=?",(key,)).fetchone()[0]
                return f"/detail?id={key}&saved={revision}"
        raise Problem("ページが見つかりません。",404)

    def do_GET(self):
        self.handle_request(False)

    def do_POST(self):
        self.handle_request(True)


def make_server(path,port):
    initialize(path)
    server = ThreadingHTTPServer(("127.0.0.1",port),Handler)
    server.host = f"127.0.0.1:{server.server_port}"
    server.db = path
    server.code = secrets.token_hex(8)
    server.manager = secrets.token_hex(32)
    server.style = (BASE/"style.css").read_text(encoding="utf-8")
    return server


if __name__=="__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--port",type=int,default=8000)
    args = parser.parse_args()
    os.umask(0o077)
    with make_server(BASE/"roomnote.sqlite",args.port) as app:
        print(f"Roomnote  http://{app.host}/\n管理コード  {app.code}",flush=True)
        try:
            app.serve_forever()
        except KeyboardInterrupt:
            pass
