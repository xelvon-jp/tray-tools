# setup_gui.py
# セットアップの画面。印を付けるか合言葉を入れて「実行」を押すと、setup.py --code を
# 子プロセスで走らせ、終わったら結果の合言葉を出す。合言葉の決まりは setup_code.py を参照。
#
# PySide6 が入る前の PC で最初に開く画面なので、Python に付いてくる tkinter で書く。
import ctypes
import os
import queue
import subprocess
import sys
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, ttk

import setup_code as code

HERE = Path(__file__).resolve().parent
FONT = "Yu Gothic UI"
RESULT_MARK = "結果の合言葉: "


def console_python() -> str:
    """出力を受け取れる python.exe(pythonw で開かれていたら、隣の python.exe)。"""
    current = Path(sys.executable)
    sibling = current.with_name("python.exe")
    return str(sibling if sibling.exists() else current)


def child_env(proxy: str) -> dict:
    """子プロセスの環境変数。プロキシはここだけで渡し、ファイルにもコマンド行にも残さない。"""
    env = {**os.environ, "PYTHONUTF8": "1", "PYTHONUNBUFFERED": "1"}
    proxy = proxy.strip()
    if proxy:
        if "://" not in proxy:
            proxy = "http://" + proxy
        for name in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
            env[name] = proxy
    return env


class SetupWindow:
    def __init__(self, root: tk.Tk, check: bool = True):
        self.root = root
        self.events = queue.Queue()
        self.process = None
        self._syncing = False
        root.title("tray-tools セットアップ")
        self.env = tk.IntVar(value=code.current_environment() or 0)
        self.marks = {k: tk.BooleanVar() for k in code.ITEMS}
        self.order = tk.StringVar(value=str(self.env.get() or ""))
        self.proxy = tk.StringVar()
        self.source = tk.StringVar()
        self.result = tk.StringVar(value="調べています…")
        self.message = tk.StringVar()
        self.states = {}
        self._build()
        self.order.trace_add("write", lambda *_: self._order_typed())
        root.protocol("WM_DELETE_WINDOW", self._close)
        root.after(100, self._poll)
        if check:
            self.refresh(first=True)

    # ---- 画面 ----
    def _build(self) -> None:
        style = ttk.Style(self.root)
        style.configure(".", font=(FONT, 10))
        style.configure("Head.TLabel", font=(FONT, 11, "bold"))
        style.configure("Note.TLabel", foreground="#666666")
        style.configure("Run.TButton", font=(FONT, 11, "bold"), padding=(18, 6))
        body = ttk.Frame(self.root, padding=16)
        body.pack(fill="both", expand=True)
        body.columnconfigure(0, weight=1)

        ttk.Label(body, text="1. この PC はどれですか", style="Head.TLabel").grid(sticky="w")
        envs = ttk.Frame(body)
        envs.grid(sticky="w", pady=(4, 12))
        for number, note in code.ENVIRONMENTS.items():
            ttk.Radiobutton(envs, text=f"環境{number}　{note}", value=number, variable=self.env,
                            command=self._env_chosen).pack(anchor="w")

        ttk.Label(body, text="2. 入れるもの（本体は必ず入ります）", style="Head.TLabel").grid(sticky="w")
        items = ttk.Frame(body)
        items.grid(sticky="ew", pady=(4, 12))
        items.columnconfigure(2, weight=1)
        self.state_labels = {}
        for row, (key, (name, size)) in enumerate(code.ITEMS.items()):
            ttk.Checkbutton(items, text=f"{key}　{name}", variable=self.marks[key],
                            command=lambda k=key: self._mark_clicked(k)).grid(row=row, column=0, sticky="w")
            ttk.Label(items, text=size, style="Note.TLabel").grid(row=row, column=1, sticky="w", padx=16)
            self.state_labels[key] = ttk.Label(items, text="", style="Note.TLabel")
            self.state_labels[key].grid(row=row, column=2, sticky="w")

        ttk.Label(body, text="3. 合言葉（上の印と連動。ここに直接入れてもよい）", style="Head.TLabel").grid(sticky="w")
        line = ttk.Frame(body)
        line.grid(sticky="ew", pady=(4, 2))
        self.order_entry = ttk.Entry(line, textvariable=self.order, font=("Consolas", 18), width=12)
        self.order_entry.pack(side="left")
        self.order_entry.bind("<Return>", lambda _e: self.run())
        self.run_button = ttk.Button(line, text="実行", style="Run.TButton", command=self.run)
        self.run_button.pack(side="left", padx=12)
        ttk.Label(line, textvariable=self.message, foreground="#b00020").pack(side="left")

        more = ttk.Frame(body)
        more.grid(sticky="ew", pady=(6, 12))
        more.columnconfigure(1, weight=1)
        ttk.Label(more, text="プロキシ").grid(row=0, column=0, sticky="w")
        ttk.Entry(more, textvariable=self.proxy, show="").grid(row=0, column=1, sticky="ew", padx=8)
        ttk.Label(more, text="つながらないときだけ。保存しません", style="Note.TLabel").grid(row=0, column=2, sticky="w")
        ttk.Label(more, text="ファイルのある場所").grid(row=1, column=0, sticky="w")
        ttk.Entry(more, textvariable=self.source).grid(row=1, column=1, sticky="ew", padx=8, pady=4)
        ttk.Button(more, text="選ぶ…", command=self._choose_source).grid(row=1, column=2, sticky="w")

        self.log = tk.Text(body, height=10, width=84, font=("BIZ UDGothic", 9), state="disabled",
                           background="#f6f6f6", relief="flat", padx=8, pady=6)
        self.log.grid(sticky="nsew")
        body.rowconfigure(self.log.grid_info()["row"], weight=1)

        ttk.Label(body, text="今の状態（この文字を Claude に送れば伝わります）", style="Head.TLabel").grid(
            sticky="w", pady=(12, 0))
        foot = ttk.Frame(body)
        foot.grid(sticky="ew", pady=(4, 0))
        ttk.Entry(foot, textvariable=self.result, font=("Consolas", 18), state="readonly", width=26).pack(side="left")
        self.copy_button = ttk.Button(foot, text="コピー", command=self._copy)
        self.copy_button.pack(side="left", padx=8)
        self.refresh_button = ttk.Button(foot, text="調べ直す", command=self.refresh)
        self.refresh_button.pack(side="left")
        self.start_button = ttk.Button(foot, text="tray-tools を起動・再起動", command=self._start_app)
        self.start_button.pack(side="right")

    # ---- 印と合言葉の連動 ----
    def _letters(self) -> str:
        return "".join(k for k, v in self.marks.items() if v.get())

    def _set_order(self) -> None:
        self._syncing = True
        self.order.set(code.make_order(self.env.get(), self._letters()))
        self._syncing = False
        self.message.set("")

    def _env_chosen(self) -> None:
        for key, var in self.marks.items():
            var.set(key in code.PRESETS[self.env.get()])
        self._set_order()

    def _mark_clicked(self, key: str) -> None:
        if key == "E" and self.marks["E"].get():
            self.marks["D"].set(True)
        if key == "D" and not self.marks["D"].get():
            self.marks["E"].set(False)
        self._set_order()

    def _order_typed(self) -> None:
        if self._syncing:
            return
        try:
            env, letters = code.parse_order(self.order.get())
        except ValueError as e:
            self.message.set(str(e) if self.order.get().strip() else "")
            return
        self.message.set("")
        self.env.set(env or 0)
        for key, var in self.marks.items():
            var.set(key in letters)

    def _choose_source(self) -> None:
        folder = filedialog.askdirectory(parent=self.root, title="認識用のファイルがあるフォルダ")
        if folder:
            self.source.set(folder)

    # ---- 実行 ----
    def _busy(self, on: bool) -> None:
        for button in (self.run_button, self.refresh_button, self.start_button, self.copy_button):
            button.configure(state="disabled" if on else "normal")

    def _write(self, text: str) -> None:
        self.log.configure(state="normal")
        self.log.insert("end", text)
        self.log.see("end")
        self.log.configure(state="disabled")

    def run(self) -> None:
        if str(self.run_button["state"]) == "disabled":
            return
        try:
            env, letters = code.parse_order(self.order.get())
        except ValueError as e:
            self.message.set(str(e))
            return
        if env is None:
            self.message.set("環境 1・2・3 を選んでください")
            return
        self.message.set("")
        argv = [console_python(), str(HERE / "setup.py"), "--code", code.make_order(env, letters)]
        if self.source.get().strip():
            argv += ["--from", self.source.get().strip()]
        self._busy(True)
        self.result.set("実行中…")
        self.log.configure(state="normal")
        self.log.delete("1.0", "end")
        self.log.configure(state="disabled")
        threading.Thread(target=self._work, args=(argv, child_env(self.proxy.get())), daemon=True).start()

    def _work(self, argv, env) -> None:
        try:
            self.process = subprocess.Popen(argv, cwd=str(HERE), env=env, stdin=subprocess.DEVNULL,
                                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                            creationflags=code.CREATE_NO_WINDOW)
            for raw in self.process.stdout:
                self.events.put(("log", raw.decode("utf-8", "replace").replace("\r\n", "\n")))
            self.process.wait()
        except OSError as e:
            self.events.put(("log", f"実行できませんでした: {e}\n"))
        self.process = None
        self._check()

    def refresh(self, first: bool = False) -> None:
        self._busy(True)
        self.result.set("調べています…")
        threading.Thread(target=self._check, args=(first,), daemon=True).start()

    def _check(self, first: bool = False) -> None:
        try:
            self.events.put(("state", (*code.current_result(), first)))
        except Exception as e:  # noqa: BLE001  画面を「調べています」のまま固めない
            self.events.put(("failed", f"状態を調べられませんでした: {e}\n"))

    def _poll(self) -> None:
        while True:
            try:
                kind, value = self.events.get_nowait()
            except queue.Empty:
                break
            if kind == "log":
                self._write(value)
            elif kind == "state":
                self.show_state(*value)
            else:
                self._write(value)
                self.result.set("")
                self._busy(False)
        self.root.after(100, self._poll)

    def show_state(self, result: str, states: dict, first: bool = False) -> None:
        self.states = states
        self.result.set(result)
        shown = code.reported(states, code.load_state()["order"], code.load_state()["failed"])
        for key, label in self.state_labels.items():
            value = shown.get(key)
            if value == "ok":
                label.configure(text="✓ 入っています", foreground="#1a7f37")
            elif value is None:
                label.configure(text="", foreground="#666666")
            else:
                label.configure(text=f"× {code.REASONS[value]}（{key}{value}）", foreground="#b00020")
        if first:
            self._write("\n".join(code.read_result(result)) + "\n")
            # 開いた時点の印は「今入っているもの＋前回頼んだもの」。人が先に触っていたら変えない
            if not self._letters() and len(self.order.get()) <= 1 and self.env.get():
                for key, var in self.marks.items():
                    var.set(key in shown)
                self._set_order()
        self._busy(False)

    def _copy(self) -> None:
        self.root.clipboard_clear()
        self.root.clipboard_append(self.result.get())

    def _start_app(self) -> None:
        """動いていれば再起動、いなければ起動(traytools_send がどちらも面倒を見る)。"""
        python = code.TRAY_PYTHON.with_name("pythonw.exe")
        if not python.exists():
            self.message.set("先に「実行」で本体を入れてください")
            return
        import traytools_send

        running = traytools_send.PIPE_PATH.rsplit("\\", 1)[-1] in os.listdir("\\\\.\\pipe\\")
        argv = [str(python), str(HERE / "traytools_send.py"), "restart"] if running \
            else [str(python), str(HERE / "main.py")]
        try:
            subprocess.Popen(argv, cwd=str(HERE),
                             creationflags=traytools_send.DETACHED_PROCESS | traytools_send.CREATE_NEW_PROCESS_GROUP)
        except OSError as e:
            self.message.set(f"起動できませんでした: {e}")
            return
        self._write("tray-tools を再起動しています…\n" if running else "tray-tools を起動しています…\n")

    def _close(self) -> None:
        if self.process is not None:
            self.message.set("実行中です。終わるまで待ってください")
            return
        self.root.destroy()


def main() -> int:
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)      # 文字がぼやけないように
    except (AttributeError, OSError):
        pass
    try:
        root = tk.Tk()
    except tk.TclError:
        return 1
    SetupWindow(root)
    root.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
