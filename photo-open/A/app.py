"""ひとこま — ローカル写真整理"""
import argparse
import io
import json
import secrets
import threading
import webbrowser
from functools import lru_cache
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from page import render
from urllib.parse import urlsplit

from photos import HOLD, LIMITS, Index, history, picture, restore


class Library:
    def __init__(self, root):
        self.root = root
        self.lock = threading.Lock()
        self.decode = threading.Semaphore(2)
        self.index = None
        self.state = {"busy": False}
        self.stop = threading.Event()
        self.level = "normal"

    def start(self, action, data):
        with self.lock:
            if action == "cancel":
                self.stop.set()
                return
            if self.state["busy"]:
                raise ValueError("処理中です")
            if action == "scan":
                if data["level"] not in LIMITS:
                    raise ValueError("比較条件が不正です")
                self.level = data["level"]
            elif action not in ("move","restore") or not self.index or data["token"] != self.index.token:
                raise ValueError("結果が更新されています。画面を再読み込みしてください")
            self.stop.clear()
            self.state = dict(busy=True, stage={"scan":"解析準備中","move":"保留箱に移動中","restore":"復元中"}[action], count=0)
            threading.Thread(target=self.run, args=(action,data), daemon=(action == "scan")).start()

    def run(self, action, data):
        note = error = ""
        try:
            if action == "move":
                note = f"{self.index.move(data['ids'])}枚を保留箱に移しました"
            if action == "restore":
                note = f"{restore(self.root,data['batch'])}枚を復元しました"
        except Exception as e:
            error = f"処理を中断しました。移動済みの写真は保留箱を確認してください。{e}"
        def progress(stage, count):
            self.state = dict(busy=True, stage=stage, count=count, canStop=True)
        try:
            progress("写真を解析中", 0)
            index = Index(self.root)
            index.scan(self.level, progress, self.stop)
            if self.stop.is_set():
                self.index = None
                self.state = dict(busy=False, error="解析を中止しました。再解析でやり直せます。")
                return
            batches = []
            try:
                for batch, entries in history(self.root):
                    folder = self.root/HOLD/batch
                    size = sum((folder/"files"/name).stat().st_size for name in entries)
                    batches.append(dict(batch=batch, count=len(entries), names=list(entries)[:30],
                                        path=str(folder), bytes=size))
            except Exception as e:
                error += f" 保留箱を読み取れません。{e}"
            result = dict(**index.public(), busy=False, note=note, error=error, batches=batches)
            self.index = index
            self.preview.cache_clear()
            self.state = result
        except Exception as e:
            self.index = None
            self.state = dict(busy=False, error=f"解析に失敗しました。{e}")

    @lru_cache(maxsize=80)
    def preview(self, token, i, large):
        index = self.index
        if not index or index.token != token or i < 0 or not index.photos[i].size:
            raise ValueError()
        with self.decode:
            _, im = picture(index.checked(i, False), 2200 if large else 480)
        out = io.BytesIO()
        im.save(out, "JPEG", quality=92 if large else 82)
        return out.getvalue()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def respond(self, body, mime="application/json", status=200):
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.headers.get("Host") != self.server.host or self.headers.get("Sec-Fetch-Site") in ("cross-site","same-site"):
            return self.respond(b"", status=403)
        path = urlsplit(self.path).path
        lib = self.server.lib
        if path in ("/","/style.css","/ui.js"):
            name, mime = {"/":("index.html","text/html"),"/style.css":("style.css","text/css"),"/ui.js":("ui.js","text/javascript")}[path]
            body = render().encode() if path == "/" else Path(__file__).with_name(name).read_bytes()
            if path == "/":
                body = body.replace(b"__KEY__",self.server.key.encode())
            return self.respond(body,mime+"; charset=utf-8")
        if path == "/state":
            return self.respond(json.dumps(dict(lib.state, root=str(lib.root),level=lib.level)).encode())
        if path.startswith("/image/"):
            try:
                _, _, token, id_, kind = path.split("/")
                body = lib.preview(token, int(id_), kind=="large")
            except Exception:
                return self.respond(b"", status=404)
            return self.respond(body, "image/jpeg")
        self.respond(b"",status=404)

    def do_POST(self):
        if (self.headers.get("Host") != self.server.host or
            self.headers.get("Origin") != "http://"+self.server.host or
            self.headers.get("X-Key") != self.server.key):
            return self.respond(b"",status=403)
        try:
            n = int(self.headers.get("Content-Length","0"))
            if not 0 < n <= 8000000:
                raise ValueError("要求サイズが不正です")
            self.server.lib.start(self.path[1:], json.loads(self.rfile.read(n)))
        except (KeyError,TypeError,ValueError) as e:
            return self.respond(json.dumps(str(e)).encode(),status=400)
        self.respond(b"{}")


def make_server(root):
    server = ThreadingHTTPServer(("127.0.0.1",0),Handler)
    server.host = f"127.0.0.1:{server.server_port}"
    server.key = secrets.token_urlsafe()
    server.lib = Library(root)
    return server


def main():
    parser = argparse.ArgumentParser(description="ひとこま — 写真の整理")
    parser.add_argument("folder",nargs="?",help="写真フォルダ")
    parser.add_argument("--no-browser",action="store_true",help="ブラウザを自動で開かない")
    args = parser.parse_args()
    name = args.folder
    if not name:
        try:
            from tkinter import Tk, filedialog
            window = Tk()
            window.withdraw()
            name = filedialog.askdirectory(title="整理する写真フォルダを選択")
            window.destroy()
        except Exception:
            name = input("写真フォルダのパスを入力してください > ").strip().strip('"')
    if not name:
        return
    root = Path(name).expanduser().resolve()
    if not root.is_dir() or root.parent == root or any(part.lower() == HOLD or part.lower().endswith((".photoslibrary", ".photolibrary")) for part in root.parts):
        parser.error("保留箱とドライブ直下を避け、写真フォルダを選んでください")
    with make_server(root) as server:
        server.lib.start("scan",{"level":"normal"})
        url = "http://"+server.host+"/"
        print(f"ひとこま  {url}\n終了は処理完了後に Ctrl+C",flush=True)
        if not args.no_browser:
            webbrowser.open(url)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass

if __name__ == "__main__":
    main()
