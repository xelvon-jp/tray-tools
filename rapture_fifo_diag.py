# rapture_fifo_diag.py
# Rapture FIFO の貼り付けの後、「貼り先・クリップボード・メインスレッドの様子」を1回ぶん採る診断。
# 貼った画像が Excel などで壊れ画像(赤×)になったときに、原因を後から切り分けるための材料(ログ用)。
# 方針: クリップボードを開かない(開くと占有して貼り先の邪魔になる)。待たない・列挙しない。
# 呼ぶのは数個の Win32 の軽い問い合わせだけ(1回あたり数ms以内)。例外は握りつぶして err= に出す。
# 前面窓のタイトルは個人情報を含みうるので先頭30字だけ。ログはローカルファイルでリポジトリには入れない。
import os
import sys

TITLE_CHARS = 30
CF_BITMAP = 2
CF_DIB = 8
CF_DIBV5 = 17
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000


class _Win:
    """ctypes の薄い包み。テストでは丸ごと差し替える(snapshot が使う口は下の関数だけ)。"""

    def __init__(self):
        import ctypes
        from ctypes import wintypes
        self.ct = ctypes
        self.wt = wintypes
        self.u = ctypes.WinDLL("user32", use_last_error=True)
        self.k = ctypes.WinDLL("kernel32", use_last_error=True)
        W, D, P = wintypes.HWND, wintypes.DWORD, ctypes.c_void_p
        self.u.GetForegroundWindow.restype = W
        self.u.GetClipboardOwner.restype = W
        self.u.GetOpenClipboardWindow.restype = W
        self.u.GetClipboardSequenceNumber.restype = D
        self.u.IsHungAppWindow.argtypes = [W]
        self.u.IsHungAppWindow.restype = wintypes.BOOL
        self.u.GetWindowThreadProcessId.argtypes = [W, ctypes.POINTER(D)]
        self.u.GetWindowThreadProcessId.restype = D
        self.u.GetWindowTextW.argtypes = [W, wintypes.LPWSTR, ctypes.c_int]
        self.u.IsClipboardFormatAvailable.argtypes = [wintypes.UINT]
        self.u.IsClipboardFormatAvailable.restype = wintypes.BOOL
        self.u.RegisterClipboardFormatW.argtypes = [wintypes.LPCWSTR]
        self.u.RegisterClipboardFormatW.restype = wintypes.UINT
        self.k.OpenProcess.argtypes = [D, wintypes.BOOL, D]
        self.k.OpenProcess.restype = wintypes.HANDLE
        self.k.CloseHandle.argtypes = [wintypes.HANDLE]
        self.k.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, D, wintypes.LPWSTR, ctypes.POINTER(D)]
        self.k.QueryFullProcessImageNameW.restype = wintypes.BOOL
        self._png = None

    def foreground(self):
        return self.u.GetForegroundWindow() or 0

    def foreground_pid(self):
        hwnd = self.u.GetForegroundWindow()
        if not hwnd:
            return 0
        pid = self.wt.DWORD(0)
        self.u.GetWindowThreadProcessId(hwnd, self.ct.byref(pid))
        return int(pid.value)

    def clipboard_owner(self):
        return self.u.GetClipboardOwner() or 0

    def clipboard_open_window(self):
        return self.u.GetOpenClipboardWindow() or 0

    def clip_seq(self):
        return int(self.u.GetClipboardSequenceNumber())

    def is_hung(self, hwnd):
        return bool(self.u.IsHungAppWindow(hwnd))

    def title(self, hwnd):
        buf = self.ct.create_unicode_buffer(128)
        self.u.GetWindowTextW(hwnd, buf, 128)
        return buf.value

    def exe(self, hwnd):
        pid = self.wt.DWORD(0)
        self.u.GetWindowThreadProcessId(hwnd, self.ct.byref(pid))
        if not pid.value:
            return ""
        h = self.k.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
        if not h:
            return ""
        try:
            buf = self.ct.create_unicode_buffer(520)
            n = self.wt.DWORD(520)
            if self.k.QueryFullProcessImageNameW(h, 0, buf, self.ct.byref(n)):
                return os.path.basename(buf.value)
            return ""
        finally:
            self.k.CloseHandle(h)

    def has_format(self, fmt):
        if fmt == "PNG":
            if self._png is None:
                self._png = int(self.u.RegisterClipboardFormatW("PNG"))
            fmt = self._png
        return bool(self.u.IsClipboardFormatAvailable(fmt))


_default = None


def default_win():
    global _default
    if _default is None and sys.platform == "win32":
        _default = _Win()
    return _default


def clip_seq(win=None) -> int:
    """載せた直後の基準にする GetClipboardSequenceNumber。取れなければ -1。"""
    try:
        w = win or default_win()
        return w.clip_seq() if w is not None else -1
    except Exception:  # noqa: BLE001
        return -1


def foreground_pid(win=None) -> int:
    """前面の窓のプロセス id。取れなければ 0(= 自分の窓ではない扱い)。"""
    try:
        w = win or default_win()
        return int(w.foreground_pid()) if w is not None else 0
    except Exception:  # noqa: BLE001
        return 0


def _safe(errs, name, fn, default):
    try:
        return fn()
    except Exception as e:  # noqa: BLE001  1項目の失敗で他を欠かさない
        errs.append(f"{name}:{type(e).__name__}")
        return default


def snapshot(base_seq: int, superseded: bool = False, win=None) -> dict:
    """ログ用の項目(名前→値)。例外は投げない。superseded のとき clip_seq_delta は意味を持たないので "-"。"""
    errs = []
    w = win
    if w is None:
        w = _safe(errs, "init", default_win, None)
    out = {}
    if w is None:
        out["err"] = ",".join(errs) or "no_win32"
        return out
    hwnd = _safe(errs, "fg", w.foreground, 0)
    exe = _safe(errs, "fg_exe", lambda: w.exe(hwnd), "") if hwnd else ""
    title = _safe(errs, "fg_title", lambda: w.title(hwnd), "") if hwnd else ""
    title = title.replace('"', "'").replace("\r", " ").replace("\n", " ")[:TITLE_CHARS]
    out["fg_exe"] = exe or "-"
    out["fg_title"] = f'"{title}"'
    out["fg_hung"] = int(_safe(errs, "hung", lambda: w.is_hung(hwnd), False)) if hwnd else "-"
    seq = _safe(errs, "seq", w.clip_seq, -1)
    if superseded:
        out["superseded"] = 1
        out["clip_seq_delta"] = "-"
    elif seq < 0 or base_seq < 0:
        out["clip_seq_delta"] = "-"
    else:
        out["clip_seq_delta"] = (seq - base_seq) & 0xFFFFFFFF
    opener = _safe(errs, "open_by", w.clipboard_open_window, 0)
    out["clip_open_by"] = (_safe(errs, "open_exe", lambda: w.exe(opener), "") or "?") if opener else "-"
    owner = _safe(errs, "owner", w.clipboard_owner, 0)
    out["clip_owner"] = (_safe(errs, "owner_exe", lambda: w.exe(owner), "") or "?") if owner else "-"
    fmts = []
    for name, fid in (("DIB", CF_DIB), ("DIBV5", CF_DIBV5), ("BITMAP", CF_BITMAP), ("PNG", "PNG")):
        if _safe(errs, "fmt_" + name, lambda: w.has_format(fid), False):
            fmts.append(name)
    out["fmts"] = "+".join(fmts) or "-"
    if errs:
        out["err"] = ",".join(errs)
    return out
