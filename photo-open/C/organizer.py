"""写真の整理帳のデスクトップ起動画面。"""
from datetime import datetime
from pathlib import Path
from queue import Queue, Empty
from threading import Thread
import webbrowser
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from tkinter.scrolledtext import ScrolledText

import photos


class Organizer:
    def __init__(self, window):
        self.window = window
        window.title("写真の整理帳")
        window.minsize(540, 440)
        self.events = Queue()
        self.busy = False
        self.report = None
        self.buttons = []
        pane = ttk.Frame(window, padding=22)
        pane.pack(expand=True, fill="both")
        ttk.Label(pane, text="写真の整理帳", font=("", 20, "bold")).pack(anchor="w")
        ttk.Label(pane, text="写真は端末内で比較します。退避前に移動するファイルを確認できます。").pack(anchor="w",pady=8)
        top = ttk.Frame(pane)
        top.pack(fill="x")
        self.button(top, "1　写真フォルダを選ぶ", self.start)
        self.exact = tk.BooleanVar(value=False)
        ttk.Checkbutton(top, text="完全一致だけ調べる", variable=self.exact).pack(side="left")
        self.path = tk.StringVar(value="比較画面で写真を選び、「選択を保存」を押してください。")
        ttk.Label(pane, textvariable=self.path, wraplength=490).pack(anchor="w",pady=10)
        row = ttk.Frame(pane)
        row.pack(fill="x")
        self.button(row, "2　選択リストを読み込む", lambda:self.prepare(False))
        self.button(row, "退避を元に戻す", lambda:self.prepare(True))
        self.button(row, "別のレポートを開く", self.open_existing)
        self.log = ScrolledText(pane, height=10, width=65, state="disabled", wrap="word")
        self.log.pack(fill="both", expand=True,pady=10)
        self.status = tk.StringVar(value="待機中")
        ttk.Label(pane, textvariable=self.status, wraplength=500).pack(anchor="w")
        self.bar = ttk.Progressbar(pane, mode="indeterminate")
        self.bar.pack(fill="x",pady=5)
        window.protocol("WM_DELETE_WINDOW", self.close)
        window.after(100,self.poll)

    def close(self):
        if self.busy:
            messagebox.showinfo("処理中", "ファイルの保護のため、処理の完了をお待ちください。")
        else:
            self.window.destroy()

    def button(self, parent, text, fn):
        button = ttk.Button(parent, text=text, command=fn)
        button.pack(side="left",padx=(0,6))
        self.buttons.append(button)

    def show(self, text):
        self.log.configure(state="normal")
        self.log.delete("1.0","end")
        self.log.insert("end",text)
        self.log.configure(state="disabled")

    def run(self, status, work, done):
        self.status.set(status)
        self.busy = True
        self.bar.start()
        for button in self.buttons:
            button.configure(state="disabled")
        def task():
            try:
                self.events.put((done,work()))
            except Exception as exc:
                self.events.put((self.failed,str(exc)))
        Thread(target=task).start()

    def failed(self, reason):
        self.status.set("停止しました")
        messagebox.showerror("処理を停止しました",reason+"\n移動途中ならレポートを残し、退避を元に戻してください。")

    def poll(self):
        try:
            while True:
                done,value = self.events.get_nowait()
                if done is None:
                    self.status.set(value)
                    continue
                self.busy = False
                self.bar.stop()
                for button in self.buttons:
                    button.configure(state="normal")
                done(value)
        except Empty:
            pass
        finally:
            self.window.after(100,self.poll)

    def start(self):
        folder = filedialog.askdirectory(title="写真のフォルダを選択",mustexist=True)
        if not folder:
            return
        dest = filedialog.askdirectory(title="レポートの保存場所を選択（写真フォルダの外）",mustexist=True)
        if not dest:
            return
        out = Path(dest)/datetime.now().strftime("Review-%Y%m%d-%H%M%S")
        limit = -1 if self.exact.get() else 6
        self.show(f"読取先　{folder}\n保存先　{out}")
        self.run("写真を読み込み中", lambda: photos.scan(Path(folder),out,limit,
                 lambda s:self.events.put((None,s))), self.open_report)

    def open_existing(self):
        folder = filedialog.askdirectory(title="index.json のあるレポートフォルダ",mustexist=True)
        if folder:
            if not (Path(folder)/"index.json").is_file():
                self.failed("レポートが見つかりません")
                return
            self.open_report(Path(folder))

    def open_report(self, out):
        self.report = out
        self.path.set(f"レポート　{out}")
        self.status.set("review.html で選択を保存し、この画面に戻ってください。")
        if not (out/"moved.json").exists():
            webbrowser.open((out/"review.html").resolve().as_uri())
        else:
            self.status.set("退避の記録があります。復元できます。")

    def prepare(self, undo):
        if self.report is None:
            self.open_existing()
            if self.report is None:
                return
        out = self.report
        plan = None
        if not undo:
            selected = filedialog.askopenfilename(title="保存した selection.json を選択",
                                                  filetypes=[("JSON","*.json")])
            if not selected:
                return
            plan = Path(selected)
        action = "復元" if undo else "退避"
        messages = []
        snapshot = []
        def preview():
            snapshot.extend([photos.load(out/"index.json"), photos.load(plan or out/"moved.json")])
            return photos.transfer(out, plan, False, messages.append, tuple(snapshot))
        def done(result):
            count,size,vault = result
            self.show("\n".join(messages))
            self.status.set("確認が終わりました")
            if not count:
                return
            dialog = tk.Toplevel(self.window)
            dialog.title("移動する写真の確認")
            dialog.transient(self.window)
            dialog.grab_set()
            ttk.Label(dialog, text=f"{action}する写真　{count} 枚（{size:,} バイト）",
                      font=("", 14, "bold")).pack(anchor="w", padx=15, pady=10)
            details = ScrolledText(dialog, width=76, height=18, wrap="word")
            details.insert("end","\n\n".join(messages[:-2]))
            details.configure(state="disabled")
            details.pack(fill="both", expand=True, padx=15)
            ttk.Label(dialog, text="退避だけでは空き容量は増えません。").pack(pady=8)
            def finish(result):
                self.status.set(f"{action}しました　{result[0]} 枚")
                self.show(f"{action}しました。\n退避先　{vault}\n復元用レポート　{out}")
            def commit():
                dialog.destroy()
                self.run(action+"中",lambda:photos.transfer(out,plan,True,lambda s:None,tuple(snapshot)),finish)
            ttk.Button(dialog,text="キャンセル",command=dialog.destroy).pack(side="left",padx=15,pady=10)
            ttk.Button(dialog,text=f"{count} 枚を{action}する",command=commit).pack(side="right",padx=15,pady=10)
        self.run("ファイルを照合中",preview,done)


if __name__=="__main__":
    root = tk.Tk()
    Organizer(root)
    root.mainloop()
