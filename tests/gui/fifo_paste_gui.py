# tests/gui/fifo_paste_gui.py
# Rapture FIFO 貼り付けの「実機GUI試験」ハーネス(自動テストではなく、手で走らせる計測道具)。
#
# 常駐中の本体(main)の rapture_fifo コマンドの口へ start/stop を送り、Excel(COM)の新規シートへ
# 本物の Ctrl+V(SendInput)を一定間隔で N 回送って、何枚貼れて何回目が抜けたかを数える。
#   - 試験用の連番セッション(9枚。枚ごとに画像の幅が違う=貼られた図形の幅で何番目か判別できる)を
#     %LOCALAPPDATA%\traytools\rapture_sessions に作り、終わったら消す。陽太さんのセッションには触らない。
#   - Excel は GetActiveObject で開いているものを使い、試験用シートを作って終わったら消す(保存も閉じるもしない)。
#   - Ctrl+V を送る前に毎回、前面窓が Excel(同じプロセス)かを確かめ、違えば送らない。
#     前面化は AttachThreadInput 方式(Alt 注入はしない=Excel のメニュー誤作動を避ける)。
#   - --probe-clipboard: 貼る前後に GetOpenClipboardWindow / GetClipboardSequenceNumber を高頻度で
#     サンプリングし、抜けた回の周辺でクリップボードを開いていたプロセスが居たかを報告する。
#   - 場所に依存しない(どのチェックアウトからでも動く)。本体のコードは import しない。
#
# 実行例(PowerShell。1ケース=9枚が数十秒。ケースの合間に元の前面窓へ戻る):
#   $py = "$env:USERPROFILE\.venvs\tray-tools\Scripts\python.exe"
#   $env:PYTHONUTF8 = 1
#   & $py R:\claude\tray-tools\tests\gui\fifo_paste_gui.py --intervals 100,300,700 --repeats 3 --probe-clipboard
#   & $py R:\claude\tray-tools-gui\tests\gui\fifo_paste_gui.py --intervals 300 --repeats 1 --count 9 --label settle150
# 30枚×揺らぎ(実機に近い。1ケースずつ結果を見る):
#   & $py ...\fifo_paste_gui.py --count 30 --jitter-ms 600,1000 --repeats 1 --seed 1 --label run1
# 壊れた画像(赤×の枠)の判定: 貼られた各図形を CopyPicture で画面表示どおりのビットマップにして、期待画像(縮小)との
#   平均絶対差を見る。正常は 2〜4、別の絵(赤×の枠など)は 100 超(BROKEN_DIFF=15 で判定)。幅・高さの不一致も壊れ扱い。
#   壊れた図形の描画は out\shots_*\ に保存する。--no-render-check で省略。
# 出力: 表(標準出力)と JSON(--out。既定は tests\gui\out\fifo_gui_<日時>.json)。
import argparse
import ctypes
import json
import os
import random
import shutil
import sys
import tempfile
import threading
import time
from ctypes import wintypes
from datetime import datetime
from pathlib import Path

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
winmm = ctypes.WinDLL("winmm")

MAIN_PIPE = r"\\.\pipe\traytools.single-instance"
DEFAULT_MAIN_LOG = r"R:\claude\tray-tools\rapture_fifo.log"
SHEET_NAME = "FIFOGUI_TEST"
FRAMES = 9            # 試験セッションの枚数(--count で上書き。最大 MAX_FRAMES)
MAX_FRAMES = 30
IMG_H = 777           # 実機のセッション(691x777 RGBA)に合わせる


def img_width(k: int) -> int:
    """k 枚目(1始まり)の画像の幅(px)。691 を中心に 1px ずつ違う=貼られた図形の幅で何枚目か分かる。"""
    return 676 + k


# ---------------------------------------------------------------- Win32
user32.GetForegroundWindow.restype = wintypes.HWND
user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
user32.GetWindowThreadProcessId.restype = wintypes.DWORD
user32.SetForegroundWindow.argtypes = [wintypes.HWND]
user32.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
user32.IsIconic.argtypes = [wintypes.HWND]
user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
user32.IsWindow.argtypes = [wintypes.HWND]
user32.GetOpenClipboardWindow.restype = wintypes.HWND
user32.GetClipboardOwner.restype = wintypes.HWND
user32.GetClipboardSequenceNumber.restype = wintypes.DWORD
user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
kernel32.OpenProcess.restype = wintypes.HANDLE
kernel32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                                                ctypes.POINTER(wintypes.DWORD)]

KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_SCANCODE = 0x0008
VK_CONTROL = 0x11
VK_V = 0x56
INPUT_KEYBOARD = 1


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
                ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]


class _U(ctypes.Union):
    _fields_ = [("ki", KEYBDINPUT), ("mi", MOUSEINPUT)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("u", _U)]


def _key(vk: int, up: bool) -> None:
    scan = user32.MapVirtualKeyW(vk, 0)
    inp = INPUT(type=INPUT_KEYBOARD)
    inp.u.ki = KEYBDINPUT(wVk=vk, wScan=scan, dwFlags=KEYEVENTF_KEYUP if up else 0, time=0, dwExtraInfo=0)
    if user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT)) != 1:
        raise OSError("SendInput が失敗しました")


def press_ctrl_v(rng: random.Random) -> float:
    """人が押す形の Ctrl+V: Ctrl↓ → V↓ → (30〜60ms) → V↑ → Ctrl↑。V↓ を送った時刻(epoch)を返す。"""
    _key(VK_CONTROL, False)
    time.sleep(0.02)
    t = time.time()
    _key(VK_V, False)
    time.sleep(rng.uniform(0.030, 0.060))
    _key(VK_V, True)
    time.sleep(0.01)
    _key(VK_CONTROL, True)
    return t


def pid_of(hwnd) -> int:
    pid = wintypes.DWORD(0)
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return int(pid.value)


def exe_of(pid: int) -> str:
    h = kernel32.OpenProcess(0x1000, False, pid)   # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return f"pid{pid}"
    try:
        buf = ctypes.create_unicode_buffer(520)
        n = wintypes.DWORD(520)
        if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(n)):
            return os.path.basename(buf.value)
    finally:
        kernel32.CloseHandle(h)
    return f"pid{pid}"


def title_of(hwnd) -> str:
    buf = ctypes.create_unicode_buffer(256)
    user32.GetWindowTextW(hwnd, buf, 256)
    return buf.value


def bring_to_front(hwnd) -> bool:
    """AttachThreadInput 方式の前面化(Alt は注入しない)。成功したら True。"""
    if not user32.IsWindow(hwnd):
        return False
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, 9)   # SW_RESTORE
    fg = user32.GetForegroundWindow()
    if fg == hwnd:
        return True
    cur = kernel32.GetCurrentThreadId()
    fg_tid = user32.GetWindowThreadProcessId(fg, None) if fg else 0
    attached = False
    try:
        if fg_tid and fg_tid != cur:
            attached = bool(user32.AttachThreadInput(cur, fg_tid, True))
        user32.SetForegroundWindow(hwnd)
    finally:
        if attached:
            user32.AttachThreadInput(cur, fg_tid, False)
    time.sleep(0.15)
    return user32.GetForegroundWindow() == hwnd


WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
user32.EnumWindows.argtypes = [WNDENUMPROC, wintypes.LPARAM]
user32.EnumChildWindows.argtypes = [wintypes.HWND, WNDENUMPROC, wintypes.LPARAM]
user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
user32.IsWindowVisible.argtypes = [wintypes.HWND]
user32.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
BM_CLICK = 0x00F5


def _class_of(hwnd) -> str:
    buf = ctypes.create_unicode_buffer(128)
    user32.GetClassNameW(hwnd, buf, 128)
    return buf.value


def dismiss_excel_dialogs(pid: int) -> list:
    """Excel の警告ダイアログ(#32770。「データを貼り付けできません」など)を見つけて、本文を記録し、
    OK ボタンを BM_CLICK で閉じる(前面化もキー入力も要らない)。閉じたダイアログの本文の一覧を返す。"""
    found = []

    def on_top(hwnd, _):
        if user32.IsWindowVisible(hwnd) and pid_of(hwnd) == pid and _class_of(hwnd) == "#32770":
            texts, buttons = [], []

            def on_child(ch, _l):
                cls = _class_of(ch)
                if cls == "Static":
                    t = title_of(ch)
                    if t:
                        texts.append(t)
                elif cls == "Button":
                    buttons.append(ch)
                return True
            user32.EnumChildWindows(hwnd, WNDENUMPROC(on_child), 0)
            found.append((hwnd, " / ".join(texts), buttons))
        return True
    user32.EnumWindows(WNDENUMPROC(on_top), 0)
    out = []
    for hwnd, text, buttons in found:
        if buttons:
            user32.SendMessageW(buttons[0], BM_CLICK, 0, 0)
        out.append(text)
    return out


# ---------------------------------------------------------------- クリップボード監視
class ClipboardProbe:
    """GetOpenClipboardWindow(誰かがクリップボードを開いている間、その窓)と
    GetClipboardSequenceNumber(中身が変わるたび +1)を 1ms 刻みでサンプリングする。
    開いた/閉じたの変化と、番号の変化だけを記録する。"""

    def __init__(self):
        self.events = []       # (t, "open", exe) / (t, "close", exe) / (t, "seq", n) / (t,"owner",exe)
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._names = {}

    def _name(self, hwnd) -> str:
        pid = pid_of(hwnd)
        if pid not in self._names:
            self._names[pid] = exe_of(pid)
        return self._names[pid]

    def _run(self):
        cur_open = None
        seq = user32.GetClipboardSequenceNumber()
        owner = None
        while not self._stop.is_set():
            now = time.time()
            h = user32.GetOpenClipboardWindow()
            name = self._name(h) if h else None
            if name != cur_open:
                if cur_open is not None:
                    self.events.append((now, "close", cur_open))
                if name is not None:
                    self.events.append((now, "open", name))
                cur_open = name
            s = user32.GetClipboardSequenceNumber()
            if s != seq:
                self.events.append((now, "seq", int(s)))
                seq = s
                o = user32.GetClipboardOwner()
                oname = self._name(o) if o else None
                if oname != owner:
                    self.events.append((now, "owner", oname))
                    owner = oname
            time.sleep(0.001)

    def start(self):
        self._thread.start()

    def stop(self):
        self._stop.set()
        if self._thread.is_alive():
            self._thread.join(timeout=2)

    def window(self, t0: float, t1: float) -> dict:
        """[t0,t1] に起きたこと: クリップボードを開いていた窓の持ち主(exe)ごとの回数、番号の変化の回数。"""
        opens, seqs, owners = {}, 0, []
        # 区間の始まりで開いたままだった窓も拾う
        state = {}
        for t, kind, val in self.events:
            if kind == "open":
                state[val] = t
            elif kind == "close":
                state.pop(val, None)
            if t < t0:
                continue
            if t > t1:
                break
            if kind == "open":
                opens[val] = opens.get(val, 0) + 1
            elif kind == "seq":
                seqs += 1
            elif kind == "owner":
                owners.append(val)
        for name, ts in state.items():
            if ts < t0:
                opens[name] = opens.get(name, 0) + 1
        return {"open": opens, "seq_changes": seqs, "owners": owners}


# ---------------------------------------------------------------- 本体への口・ログ
def send_main(command: str, args) -> bool:
    payload = json.dumps({"command": command, "args": [str(a) for a in args]}, ensure_ascii=False)
    for _ in range(3):
        try:
            with open(MAIN_PIPE, "wb") as p:
                p.write((payload + "\n").encode("utf-8"))
            return True
        except FileNotFoundError:
            return False
        except OSError:
            time.sleep(0.05)
    return False


def manifest_dir() -> Path:
    return Path(os.environ.get("LOCALAPPDATA") or str(Path.home())) / "traytools" / "rapture_sessions"


class LogTail:
    def __init__(self, path):
        self.path = Path(path)
        self.pos = self.path.stat().st_size if self.path.exists() else 0

    def read_new(self) -> list:
        if not self.path.exists():
            return []
        size = self.path.stat().st_size
        if size < self.pos:
            self.pos = 0   # 世代退避された
        with open(self.path, "rb") as f:
            f.seek(self.pos)
            data = f.read()
            self.pos = f.tell()
        return data.decode("utf-8", errors="replace").splitlines()

    def wait_for(self, token: str, timeout: float) -> list:
        lines, end = [], time.time() + timeout
        while time.time() < end:
            lines += self.read_new()
            if any(token in ln for ln in lines):
                return lines
            time.sleep(0.05)
        return lines


def parse_log_line(line: str):
    """'2026-12-20 20:37:12.524 paste no=1 load_ms=1 ...' → (epoch, kind, {k: v})"""
    try:
        stamp = datetime.strptime(line[:23], "%Y-%m-%d %H:%M:%S.%f")
    except ValueError:
        return None
    parts = line[24:].split(" ")
    kind = parts[0]
    kv = {}
    for p in parts[1:]:
        if "=" in p:
            k, v = p.split("=", 1)
            kv[k] = v
    return stamp.timestamp(), kind, kv


def last_fifo_state(log_path) -> str:
    """ログの最後の start/stop/finish から、いま FIFO が入っていそうかを推測する(陽太さんの使用中を壊さないため)。"""
    try:
        lines = Path(log_path).read_text(encoding="utf-8", errors="replace").splitlines()[-400:]
    except OSError:
        return "unknown"
    for ln in reversed(lines):
        p = parse_log_line(ln)
        if p and p[1] in ("start", "stop", "finish"):
            age = time.time() - p[0]
            return "active" if p[1] == "start" and age < 3600 else "idle"
    return "idle"


# ---------------------------------------------------------------- 試験用セッション
def make_image(k: int, w: int):
    """写真っぽい 691x777 RGBA。低周波の色むら+ごく弱い粒状ノイズ(PNG で 100〜160KB 程度)+枚ごとの番号。"""
    import numpy as np
    from PIL import Image, ImageDraw, ImageFont
    rng = np.random.default_rng(k)
    low = rng.normal(0, 1, (IMG_H // 64 + 2, w // 64 + 2, 3))
    base = Image.fromarray((low * 10 + 128).clip(0, 255).astype("uint8")).resize((w, IMG_H), Image.BICUBIC)
    a = np.asarray(base).astype(np.float32) + rng.normal(0, 0.1, (IMG_H, w, 3))
    img = Image.fromarray(a.round().clip(0, 255).astype("uint8")).convert("RGBA")
    try:
        font = ImageFont.truetype(r"C:\Windows\Fonts\arialbd.ttf", 300)
    except OSError:
        font = ImageFont.load_default()
    ImageDraw.Draw(img).text((w // 2, IMG_H // 2), str(k), fill=(255, 255, 255, 255), font=font, anchor="mm",
                             stroke_width=8, stroke_fill=(0, 0, 0, 255))
    return img


EXP_THUMBS = {}   # k -> 期待する画像の縮小(壊れた枠の判定用)
BROKEN_DIFF = 15.0   # 期待画像との平均絶対差(0〜255)がこれ以上なら「壊れ」。正常は 2 前後、赤×の枠は 100 超(実測)


def thumb(im):
    from PIL import Image
    import numpy as np
    return np.asarray(im.convert("RGB").resize((48, 54), Image.BILINEAR)).astype(float)


def make_session(tmp: Path):
    tmp.mkdir(parents=True, exist_ok=True)
    stem = datetime.now().strftime("guitest_%Y%m%d_%H%M%S")
    frames = []
    for k in range(1, FRAMES + 1):
        w = img_width(k)
        path = tmp / f"{stem}-{k:03d}.png"
        im = make_image(k, w)
        im.save(path)
        EXP_THUMBS[k] = thumb(im)
        frames.append({"id": k, "number": k, "path": str(path), "w": w, "h": IMG_H,
                       "captured_at": time.time(), "excluded": False})
    sid = f"{stem}.0.0"
    mpath = manifest_dir() / f"{sid}.json"
    mpath.parent.mkdir(parents=True, exist_ok=True)
    data = {"version": 1, "session_id": sid, "stem": stem, "pipe": "", "save_folder": str(tmp),
            "updated_at": time.time(), "closed": False, "frames": frames}
    with open(mpath, "w", encoding="utf-8", newline="\n") as f:
        json.dump(data, f, ensure_ascii=False)
    return mpath


# ---------------------------------------------------------------- Excel
def com_retry(fn, tries=40, delay=0.1):
    import comtypes
    last = None
    for _ in range(tries):
        try:
            return fn()
        except comtypes.COMError as e:
            last = e
            time.sleep(delay)
    raise last


class ExcelRig:
    def __init__(self):
        import comtypes.client
        # 前の試験の取り残しの警告ダイアログがあると COM が拒否される。先に閉じる。
        xl_hwnd = user32.FindWindowW("XLMAIN", None)
        if xl_hwnd:
            for _ in range(5):
                if not dismiss_excel_dialogs(pid_of(xl_hwnd)):
                    break
                time.sleep(0.3)
        self.xl = com_retry(lambda: comtypes.client.GetActiveObject("Excel.Application"))
        self.hwnd = int(com_retry(lambda: self.xl.Hwnd))
        self.pid = pid_of(self.hwnd)
        self.prev_sheet = com_retry(lambda: self.xl.ActiveSheet)
        self.wb = com_retry(lambda: self.xl.ActiveWorkbook)
        self.ws = None

    def create_sheet(self):
        # Add は再試行しない(失敗扱いで繰り返すと空シートが増える)。名前の付け替えだけ再試行する。
        ws = com_retry(lambda: self.wb.Worksheets.Add(), tries=1)
        self.ws = ws
        com_retry(lambda: setattr(ws, "Name", SHEET_NAME))

    def reset(self):
        def go():
            self.ws.Activate()
            for i in range(self.ws.Shapes.Count, 0, -1):
                self.ws.Shapes.Item(i).Delete()
            self.ws.Range("A1").Select()
        com_retry(go)

    def ready(self) -> bool:
        try:
            return bool(com_retry(lambda: self.xl.Ready, tries=10))
        except Exception:   # noqa: BLE001
            return False

    def count(self) -> int:
        return int(com_retry(lambda: self.ws.Shapes.Count, tries=20))

    def widths(self) -> list:
        def go():
            return [float(self.ws.Shapes.Item(i).Width) for i in range(1, self.ws.Shapes.Count + 1)]
        return com_retry(go)

    def shapes_info(self) -> list:
        """各図形の (名前, 種類, 幅pt, 高さpt, 左上のセル行)。壊れた画像の判定に使う。"""
        def go():
            out = []
            for i in range(1, self.ws.Shapes.Count + 1):
                sh = self.ws.Shapes.Item(i)
                try:
                    row = int(sh.TopLeftCell.Row)
                except Exception:   # noqa: BLE001
                    row = -1
                out.append({"name": str(sh.Name), "type": int(sh.Type), "w": float(sh.Width),
                            "h": float(sh.Height), "row": row})
            return out
        return com_retry(go)

    def render_shape(self, i: int):
        """i 番目(1始まり)の図形を画面表示どおりのビットマップにして返す(クリップボード経由。Excel の見た目そのもの)。"""
        from PIL import ImageGrab

        def go():
            self.ws.Shapes.Item(i).CopyPicture(1, 2)   # xlScreen, xlBitmap
        com_retry(go)
        for _ in range(10):
            time.sleep(0.15)
            im = ImageGrab.grabclipboard()
            if im is not None and hasattr(im, "convert"):
                return im
        return None

    def cleanup(self):
        try:
            if self.ws is not None:
                com_retry(lambda: [self.ws.Shapes.Item(i).Delete() for i in range(self.ws.Shapes.Count, 0, -1)])
                prev_alerts = self.xl.DisplayAlerts
                self.xl.DisplayAlerts = False
                try:
                    self.ws.Delete()
                finally:
                    self.xl.DisplayAlerts = prev_alerts
                self.ws = None
            if self.prev_sheet is not None:
                com_retry(lambda: self.prev_sheet.Activate(), tries=10)
        except Exception as e:   # noqa: BLE001
            print(f"[後片付け] Excel: {e}", file=sys.stderr)


def best_scale(widths: list) -> float:
    best = None
    for scale in (0.75, 1.0, 0.5, 1.5, 2.0):
        err = 0.0
        for w in widths:
            err += min(abs(w - img_width(k) * scale) for k in range(1, FRAMES + 1))
        if best is None or err < best[0]:
            best = (err, scale)
    return best[1]


def decode_widths(widths: list, ref_widths=None) -> list:
    """図形の幅(pt)から、貼られた画像の番号(1..FRAMES)を判別する。幅の倍率(0.75 など)は最も合うものを使う。"""
    if not widths:
        return []
    scale = best_scale(ref_widths or widths)
    out = []
    for w in widths:
        k = min(range(1, FRAMES + 1), key=lambda k: abs(w - img_width(k) * scale))
        out.append(k)
    return out


# ---------------------------------------------------------------- 1ケース
def run_case(rig: ExcelRig, mpath: Path, log_path, interval_ms: int, count: int, probe, poll_count: bool,
             rng: random.Random, restore_hwnd, label_rep: int, jitter=None, shot_dir=None) -> dict:
    res = {"interval_ms": interval_ms, "jitter_ms": list(jitter) if jitter else None, "count": count,
           "rep": label_rep, "sent": 0, "aborted": None}
    rig.reset()
    tail = LogTail(log_path)
    if not send_main("rapture_fifo", ["start", str(mpath)]):
        res["aborted"] = "本体のコマンドの口に届きません(tray-tools が動いていない)"
        return res
    lines = tail.wait_for(" start ", 5.0)
    if not any(" start " in ln and f"frames={FRAMES}" in ln for ln in lines):
        res["aborted"] = "FIFO が始まったログが出ません"
        send_main("rapture_fifo", ["stop"])
        return res
    all_lines = list(lines)
    step_counts = []
    dialogs = []   # (何回目の直前に見つけたか, ダイアログの本文)
    try:
        if not bring_to_front(rig.hwnd):
            res["aborted"] = "Excel を前面にできませんでした"
            return res
        if not rig.ready():
            res["aborted"] = "Excel が入力待ちではありません(編集中・ダイアログ?)"
            return res
        rig.reset()
        t_next = time.time()
        sent_times = []
        for i in range(count):
            # 送る直前に、前面が Excel のプロセスかを確かめる。違えば再度前面化を試み、だめなら送らない。
            fg = user32.GetForegroundWindow()
            if not fg or pid_of(fg) != rig.pid:
                if not bring_to_front(rig.hwnd) or pid_of(user32.GetForegroundWindow()) != rig.pid:
                    res["aborted"] = f"{i + 1}回目の直前に前面が Excel でなくなったため中止"
                    break
            delay = t_next - time.time()
            if delay > 0:
                time.sleep(delay)
            dialogs += [(i, d) for d in dismiss_excel_dialogs(rig.pid)]
            sent_times.append(press_ctrl_v(rng))
            res["sent"] += 1
            gap_ms = rng.uniform(jitter[0], jitter[1]) if jitter else interval_ms
            t_next = sent_times[-1] + gap_ms / 1000.0
            if poll_count:
                mid = sent_times[-1] + min(gap_ms / 1000.0 * 0.7, 2.0)
                d = mid - time.time()
                if d > 0:
                    time.sleep(d)
                dialogs += [(i + 1, d) for d in dismiss_excel_dialogs(rig.pid)]
                try:
                    step_counts.append(rig.count())
                except Exception:   # noqa: BLE001
                    step_counts.append(None)
        time.sleep(1.5)   # 最後の貼り付けが終わるのを待つ
        dialogs += [(count, d) for d in dismiss_excel_dialogs(rig.pid)]
        all_lines += tail.read_new()
        info = rig.shapes_info()
        widths = [x["w"] for x in info]
        broken = []   # (図形の順番, 番号, 理由, 差)
        diffs = []
        if shot_dir is not None:
            for idx, x in enumerate(info, 1):
                k = decode_widths([x["w"]], widths)[0]
                scale = best_scale(widths)
                if abs(x["w"] - img_width(k) * scale) > 0.6 or abs(x["h"] - IMG_H * scale) > 0.8:
                    broken.append((idx, k, f"size {x['w']:.1f}x{x['h']:.1f}", None))
                    continue
                try:
                    im = rig.render_shape(idx)
                except Exception as e:   # noqa: BLE001
                    broken.append((idx, k, f"render_error {e}", None))
                    continue
                if im is None:
                    broken.append((idx, k, "render_none", None))
                    continue
                import numpy as np
                diff = float(np.abs(thumb(im) - EXP_THUMBS[k]).mean()) if im.size[0] > 0 else 999.0
                diffs.append(round(diff, 1))
                if diff >= BROKEN_DIFF:
                    broken.append((idx, k, "render_diff", round(diff, 1)))
                    try:
                        im.save(Path(shot_dir) / f"broken_rep{label_rep}_shape{idx}_no{k}.png")
                    except Exception:   # noqa: BLE001
                        pass
    finally:
        send_main("rapture_fifo", ["stop"])
        all_lines += tail.wait_for(" stop ", 3.0)
    res["send_times"] = sent_times
    res["excel_dialogs"] = dialogs
    res["step_counts"] = step_counts
    decoded = decode_widths(widths)
    res["shapes_info"] = info
    res["broken"] = broken
    res["render_diffs"] = diffs
    res["shapes"] = len(widths)
    res["decoded"] = decoded
    parsed = [p for p in (parse_log_line(ln) for ln in all_lines) if p]
    pastes = [(t, kv) for t, kind, kv in parsed if kind == "paste"]
    res["tray_paste"] = len(pastes)
    res["tray_key_drop"] = sum(1 for _, kind, _ in parsed if kind == "key_drop")
    res["tray_key_request"] = sum(1 for _, kind, _ in parsed if kind == "key_request")
    res["tray_other_fail"] = sum(1 for _, kind, _ in parsed if kind in ("send_failed", "clipboard_failed", "unreadable", "error"))
    res["tray_settle_ms"] = sorted({kv.get("settle_ms", "-") for _, kv in pastes})
    res["clip_to_send_ms"] = [int(kv.get("clip_to_send_ms", -1)) for _, kv in pastes]
    pasted_nos = [int(kv["no"]) for _, kv in pastes if "no" in kv]
    got = set(decoded)
    res["missing_frames"] = [n for n in pasted_nos if n not in got]
    res["dupe_frames"] = sorted({k for k in decoded if decoded.count(k) > 1})
    # 各貼り付けのクリップボード周辺(抜けた回 vs 貼れた回)
    if probe is not None:
        per = []
        for (t, kv), n in zip(pastes, pasted_nos):
            ctos = int(kv.get("clip_to_send_ms", 0))
            settle = int(kv.get("settle_ms", 0)) if kv.get("settle_ms", "").isdigit() else 0
            # 載せた時刻 ≈ 送った時刻(ログ行) - clip_to_send。その少し前から、貼り先が読み終える頃まで。
            w = probe.window(t - ctos / 1000.0 - 0.15, t + 0.4)
            others = {k: v for k, v in w["open"].items() if k.lower() != "excel.exe"}
            per.append({"no": n, "missing": n not in got, "open_by": w["open"], "other_open": others,
                        "seq_changes": w["seq_changes"], "owners": w["owners"]})
        res["probe"] = per
    return res


def case_label(r: dict) -> str:
    return f"{r['jitter_ms'][0]}-{r['jitter_ms'][1]}" if r.get("jitter_ms") else str(r["interval_ms"])


def table(results: list) -> str:
    rows = ["間隔(ms)      rep  送信  tray貼付  Excel図形  抜け  壊れ  壊れた枚(番号)          key_drop/失敗",
            "-" * 100]
    for r in results:
        if r.get("aborted"):
            rows.append(f"{case_label(r):>10}  {r['rep']:>3}  中止: {r['aborted']}")
            continue
        brk = ",".join(f"{k}" for _, k, _, _ in r.get("broken", []))
        rows.append(f"{case_label(r):>10}  {r['rep']:>3}  {r['sent']:>4}  {r['tray_paste']:>7}  {r['shapes']:>8}  "
                    f"{len(r['missing_frames']):>4}  {len(r.get('broken', [])):>4}  {('[' + brk + ']'):<20}  "
                    f"{r['tray_key_drop']}/{r['tray_other_fail']}"
                    + (f"  Excel警告{len(r['excel_dialogs'])}件" if r.get("excel_dialogs") else ""))
        if r.get("missing_frames"):
            rows.append(f"{'':>10}       抜けた番号: {r['missing_frames']}")
    # 間隔ごとの集計
    rows += ["", "間隔ごとの取りこぼし率(tray が貼った回数に対する Excel に貼れなかった枚数)"]
    by = {}
    for r in results:
        if r.get("aborted"):
            continue
        a = by.setdefault(case_label(r), [0, 0, 0])
        a[0] += r["tray_paste"]
        a[1] += len(r["missing_frames"])
        a[2] += 1
    for iv, (p, m, n) in by.items():
        rows.append(f"  {iv:>9}ms: {m}/{p} 枚抜け ({100.0 * m / p:.1f}%)  [{n}ケース]" if p else f"  {iv:>9}ms: データなし")
    probes = [(r, p) for r in results for p in r.get("probe", [])]
    if probes:
        miss = [p for _, p in probes if p["missing"]]
        ok = [p for _, p in probes if not p["missing"]]

        def agg(ps):
            names = {}
            for p in ps:
                for k in p["other_open"]:
                    names[k] = names.get(k, 0) + 1
            return names, sum(1 for p in ps if p["other_open"]), sum(p["seq_changes"] for p in ps)
        for title, ps in (("抜けた回", miss), ("貼れた回", ok)):
            if not ps:
                rows.append(f"クリップボード監視 {title}: 0件")
                continue
            names, withother, seqs = agg(ps)
            rows.append(f"クリップボード監視 {title}: {len(ps)}件中 Excel以外が開いていた={withother}件 {names} / 番号変化 平均{seqs / len(ps):.1f}回")
    return "\n".join(rows)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--intervals", default="100,300,700,1500,4000", help="Ctrl+V の送信間隔(ms)。カンマ区切り")
    ap.add_argument("--count", type=int, default=9, help="1ケースで送る回数(1〜30)。セッションの枚数も同じ")
    ap.add_argument("--jitter-ms", default=None,
                    help="送信間隔を 下限,上限(ms) の一様乱数にする(例 600,1000)。指定すると --intervals は使わない")
    ap.add_argument("--no-render-check", action="store_true", help="壊れた画像の判定(図形を描画して期待画像と比べる)を省く")
    ap.add_argument("--repeats", type=int, default=3)
    ap.add_argument("--probe-clipboard", action="store_true", help="クリップボードを開いているプロセスを監視する")
    ap.add_argument("--poll-count", choices=("auto", "on", "off"), default="auto",
                    help="毎回の後に Shapes.Count を数える(auto=間隔700ms以上のとき)")
    ap.add_argument("--log", default=None, help="本体の rapture_fifo.log のパス")
    ap.add_argument("--out", default=None, help="JSON の出力先")
    ap.add_argument("--label", default="", help="結果に付ける名前(例: before / settle150)")
    ap.add_argument("--force", action="store_true", help="FIFO が入っていそうでも続ける")
    ap.add_argument("--seed", type=int, default=1)
    args = ap.parse_args()
    global FRAMES
    args.count = max(1, min(MAX_FRAMES, args.count))
    FRAMES = args.count
    log_path = args.log or (DEFAULT_MAIN_LOG if os.path.exists(DEFAULT_MAIN_LOG)
                            else str(Path(__file__).resolve().parents[2] / "rapture_fifo.log"))
    if not Path(MAIN_PIPE).exists():
        print("tray-tools 本体(single-instance のパイプ)が見つかりません。中止します。")
        return 2
    if last_fifo_state(log_path) == "active" and not args.force:
        print("ログ上、Rapture FIFO が入ったままのようです(陽太さんが使用中かも)。続けるなら --force。中止します。")
        return 2

    rng = random.Random(args.seed)
    jitter = None
    if args.jitter_ms:
        lo, hi = (int(x) for x in args.jitter_ms.split(","))
        jitter = (min(lo, hi), max(lo, hi))
        intervals = [(lo + hi) // 2]
    else:
        intervals = [int(x) for x in args.intervals.split(",") if x.strip()]
    out_default = Path(__file__).resolve().parent / "out"
    shot_dir = None if args.no_render_check else out_default / f"shots_{datetime.now():%Y%m%d_%H%M%S}"
    if shot_dir is not None:
        shot_dir.mkdir(parents=True, exist_ok=True)
    restore_hwnd = user32.GetForegroundWindow()
    print(f"元の前面窓: {exe_of(pid_of(restore_hwnd))} 「{title_of(restore_hwnd)[:40]}」")
    tmp = Path(tempfile.gettempdir()) / f"fifo_gui_{datetime.now():%H%M%S}"
    mpath = make_session(tmp)
    rig = None
    probe = ClipboardProbe() if args.probe_clipboard else None
    winmm.timeBeginPeriod(1)
    results = []
    try:
        rig = ExcelRig()
        rig.create_sheet()
        if probe:
            probe.start()
        for iv in intervals:
            for rep in range(1, args.repeats + 1):
                poll = args.poll_count == "on" or (args.poll_count == "auto" and iv >= 700 and not jitter)
                print(f"-- interval={iv}ms rep={rep} 開始 ...", flush=True)
                r = run_case(rig, mpath, log_path, iv, args.count, probe, poll, rng, restore_hwnd, rep,
                             jitter=jitter, shot_dir=shot_dir)
                results.append(r)
                print(f"   送信{r['sent']} tray貼付{r.get('tray_paste')} 図形{r.get('shapes')} 抜け{r.get('missing_frames')} 壊れ{[(a, b) for a, b, _, _ in r.get('broken', [])]} key_drop{r.get('tray_key_drop')} {r.get('aborted') or ''}", flush=True)
                # ケースの合間は元の前面窓へ戻して、陽太さんの作業を邪魔しない
                if restore_hwnd and user32.IsWindow(restore_hwnd):
                    bring_to_front(restore_hwnd)
                time.sleep(1.0)
                if r.get("aborted"):
                    break
            if results and results[-1].get("aborted"):
                break
    finally:
        send_main("rapture_fifo", ["stop"])
        if probe:
            probe.stop()
        winmm.timeEndPeriod(1)
        if rig is not None:
            rig.cleanup()
        try:
            mpath.unlink()
        except OSError:
            pass
        shutil.rmtree(tmp, ignore_errors=True)
        if restore_hwnd and user32.IsWindow(restore_hwnd):
            bring_to_front(restore_hwnd)
    out = Path(args.out) if args.out else Path(__file__).resolve().parent / "out" / f"fifo_gui_{datetime.now():%Y%m%d_%H%M%S}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    payload = {"label": args.label, "args": vars(args), "results": results}
    for r in payload["results"]:
        r.pop("send_times", None)
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    print()
    print(table(results))
    print(f"\nJSON: {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
