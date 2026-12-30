import secrets
import sqlite3
from contextlib import closing
from html import escape
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qsl, urlsplit

import views
from store import (
    ROOT, ROOMS, Conflict, Invalid, change, connect, initialize, owned, plan,
    remaining, reschedule, series_targets, snapshot, validate_slot,
)


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.handle_request(False)

    def do_POST(self):
        self.handle_request(True)

    def handle_request(self, post):
        host = self.headers.get("Host", "")
        port = self.server.server_port
        if host not in (f"127.0.0.1:{port}", f"localhost:{port}"):
            return self.send_error(403)
        if post and self.headers.get("Origin", "http://" + host) != "http://" + host:
            return self.send_error(403)
        cookies = SimpleCookie()
        try:
            cookies.load(self.headers.get("Cookie", ""))
        except CookieError:
            cookies.clear()
        token = cookies.get("reservation")
        self.owner = token.value if token and len(token.value) == 43 else ""
        if not post and not self.owner:
            self.owner = secrets.token_urlsafe(32)
        try:
            url = urlsplit(self.path)
            if post:
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= 8192 or self.headers.get_content_type() != "application/x-www-form-urlencoded":
                    return self.send_error(400)
                raw = self.rfile.read(size).decode()
            else:
                raw = url.query
            form = dict(parse_qsl(raw, keep_blank_values=True, max_num_fields=16))
            with closing(connect(self.server.database)) as db:
                if post:
                    return self.write_booking(db, url.path, form)
                return self.show(db, url.path, form)
        except Invalid as error:
            self.respond(views.page("予約を確認してください",
                         f'<p role="alert">{escape(str(error))}</p><a href="/mine">自分の予約を見る</a>'),
                         409 if isinstance(error, Conflict) else 400)
        except ValueError:
            self.send_error(400)
        except sqlite3.Error:
            self.respond(views.page("保存先に接続できません", "しばらくしてから再度お試しください。"), 503)

    def show(self, db, path, form):
        if path == "/":
            return self.respond(views.schedule(db, self.owner, form))
        if path == "/style.css":
            return self.respond((ROOT / "style.css").read_text(encoding="utf-8"), mime="text/css")
        if path == "/mine":
            return self.respond(views.personal(db, self.owner, form.get("notice")))
        if path == "/series":
            rows = series_targets(db, self.owner, form.get("id", ""))
            return self.respond(views.series_editor(rows, {}))
        if path in ("/edit", "/cancel"):
            row = dict(owned(db, self.owner, form.get("id", "")))
            if path == "/edit":
                return self.respond(views.editor(row))
            targets = remaining(db, self.owner, row)
            bulk = form.get("scope") == "future"
            if bulk and not targets:
                raise Invalid("この予約は定例ではありません。")
            return self.respond(views.confirm(row, targets, bulk))
        if path == "/new":
            validate_slot(form.get("day", ""), form.get("start", ""), form.get("end", ""))
            if form.get("room") not in ROOMS:
                raise Invalid("会議室を選び直してください。")
            last = db.execute("SELECT name FROM bookings WHERE owner=? ORDER BY id DESC LIMIT 1",
                              (self.owner,)).fetchone()
            data = {k: form[k] for k in ("room", "day", "start", "end")}
            data["name"] = last["name"] if last else ""
            return self.respond(views.editor(data))
        self.send_error(404)

    def write_booking(self, db, path, form):
        if path == "/revise":
            return self.respond(views.editor(form))
        if path in ("/series", "/series/back"):
            if path == "/series/back":
                return self.series_form(db, form)
            save = form.get("confirm") == "yes"
            try:
                changes = reschedule(db, self.owner, form, save=save)
            except Invalid as error:
                return self.series_form(db, form, error)
            if not save:
                return self.respond(views.series_preview(changes, form))
            return self.redirect("edited")
        if path not in ("/save", "/cancel"):
            return self.send_error(404)
        cancel = path == "/cancel"
        try:
            if (not cancel and not form.get("id") and form.get("weeks", "1") != "1"
                    and form.get("confirm") != "yes"):
                bookings = plan(db, self.owner, form)
                parallel = "yes" if form.get("parallel") == "yes" else "no"
                return self.respond(views.preview(bookings, parallel))
            change(db, self.owner, form, cancel)
        except Invalid as error:
            if cancel:
                raise
            return self.respond(views.editor(form, str(error)), 409 if isinstance(error, Conflict) else 400)
        notice = "cancelled" if cancel else "edited" if form.get("id") else "created"
        self.redirect(notice)

    def series_form(self, db, form, error=None):
        rows = series_targets(db, self.owner, form.get("id", ""))
        if snapshot(rows) != form.get("snapshot"):
            raise Conflict("定例が変更されています。自分の予約から対象を選び直してください。")
        status = 409 if isinstance(error, Conflict) else 400 if error else 200
        return self.respond(views.series_editor(rows, form, str(error) if error else ""), status)

    def redirect(self, notice):
        self.send_response(303)
        self.send_header("Location", "/mine?notice=" + notice)
        self.end_headers()

    def respond(self, content, status=200, mime="text/html"):
        body = content.encode()
        self.send_response(status)
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy", "default-src 'self'; frame-ancestors 'none'; form-action 'self'")
        if self.owner:
            self.send_header("Set-Cookie", f"reservation={self.owner}; HttpOnly; SameSite=Strict; Path=/; Max-Age=31536000")
        self.end_headers()
        self.wfile.write(body)


def create_server(database, port=8000):
    with closing(connect(database)) as db:
        initialize(db)
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    server.database = database
    return server


if __name__ == "__main__":
    with create_server(ROOT / "rooms.sqlite3") as server:
        print("会議室予約 http://127.0.0.1:8000/  終了は Ctrl+C", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
