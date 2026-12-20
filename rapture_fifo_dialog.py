# rapture_fifo_dialog.py
# Rapture FIFO「最後まで貼ったときの確認ダイアログ」(docs/specs/rapture_fifo_mode_spec.md §5)。
# 付箋プロセスが、モード中の付箋を親にしたモーダルで出す。
#
#   Win32Foreground  … 前面化・前面窓の判定の小さな口。テストでは丸ごと偽物に差し替える。
#                      user32 はクラスで1回だけ読む(呼ぶたびに WinDLL を作らない)。
#   EndDialog        … 自作 QDialog。出てから guard_ms はキー・クリック・× を受け付けない。
#                      既定ボタン(Enter)と初期フォーカスは「このまま」。E / R / K は有効になってから効く。
#   run_end_dialog   … 戻し先(出す直前の前面窓)を覚える → 出す → 前面化 → 閉じた後の前面が
#                      まだ付箋プロセスのときだけ戻し先へ戻す。結果は "exit" / "restart" / "keep"。
#
# Alt キーは注入しない(貼り先が Excel だとメニューが動く)。

import ctypes
import os
import sys
import time

from PySide6.QtCore import QPoint, Qt, QTimer
from PySide6.QtGui import QCursor, QGuiApplication
from PySide6.QtWidgets import QApplication, QDialog, QHBoxLayout, QLabel, QPushButton, QVBoxLayout

CHOICE_EXIT = "exit"
CHOICE_RESTART = "restart"
CHOICE_KEEP = "keep"

MOUSEEVENTF_MOVE = 0x0001
SW_RESTORE = 9
FLASHW_ALL = 0x3
FLASHW_TIMERNOFG = 0xC

TOAST_RESTORE_FAILED = "貼り先のアプリをクリックしてから続けてください"


class Win32Foreground:
    """前面化まわりの Win32 呼び出し。Windows 以外・読み込み失敗では何もしない(偽を返す)。"""

    _user32 = None
    _loaded = False

    @classmethod
    def _api(cls):
        if not cls._loaded:
            cls._loaded = True
            if sys.platform == "win32":
                try:
                    from ctypes import wintypes
                    u = ctypes.WinDLL("user32", use_last_error=True)
                    u.GetForegroundWindow.restype = wintypes.HWND
                    u.SetForegroundWindow.argtypes = [wintypes.HWND]
                    u.SetForegroundWindow.restype = wintypes.BOOL
                    u.BringWindowToTop.argtypes = [wintypes.HWND]
                    u.GetShellWindow.restype = wintypes.HWND
                    u.IsWindow.argtypes = [wintypes.HWND]
                    u.IsIconic.argtypes = [wintypes.HWND]
                    u.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
                    u.GetWindowThreadProcessId.restype = wintypes.DWORD
                    u.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
                    u.mouse_event.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.DWORD,
                                              wintypes.DWORD, ctypes.c_size_t]
                    cls._user32 = u
                except Exception:  # noqa: BLE001  前面化できないだけ(ダイアログは出る)
                    cls._user32 = None
        return cls._user32

    def foreground(self) -> int:
        u = self._api()
        return int(u.GetForegroundWindow() or 0) if u is not None else 0

    def shell_window(self) -> int:
        u = self._api()
        return int(u.GetShellWindow() or 0) if u is not None else 0

    def pid_of(self, hwnd) -> int:
        u = self._api()
        if u is None or not hwnd:
            return 0
        from ctypes import wintypes
        pid = wintypes.DWORD(0)
        u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        return int(pid.value)

    def is_window(self, hwnd) -> bool:
        u = self._api()
        return bool(u is not None and hwnd and u.IsWindow(hwnd))

    def is_iconic(self, hwnd) -> bool:
        u = self._api()
        return bool(u is not None and hwnd and u.IsIconic(hwnd))

    def bring_to_front(self, hwnd) -> bool:
        """1) 移動量0のマウス入力(カーソルは動かない)→ SetForegroundWindow。
        2) だめなら AttachThreadInput → SetForegroundWindow → BringWindowToTop → 解除。前面になれば True。"""
        u = self._api()
        if u is None or not hwnd:
            return False
        try:
            u.mouse_event(MOUSEEVENTF_MOVE, 0, 0, 0, 0)
            time.sleep(0.05)
            u.SetForegroundWindow(hwnd)
            if self.foreground() == hwnd:
                return True
            fg = self.foreground()
            if fg:
                from ctypes import wintypes
                pid = wintypes.DWORD(0)
                fg_thread = int(u.GetWindowThreadProcessId(fg, ctypes.byref(pid)))
                my_thread = int(ctypes.windll.kernel32.GetCurrentThreadId())
                if fg_thread and fg_thread != my_thread:
                    u.AttachThreadInput(my_thread, fg_thread, True)
                    try:
                        u.SetForegroundWindow(hwnd)
                        u.BringWindowToTop(hwnd)
                    finally:
                        u.AttachThreadInput(my_thread, fg_thread, False)
            return self.foreground() == hwnd
        except Exception:  # noqa: BLE001
            return False

    def flash(self, hwnd) -> None:
        """タスクバーを点滅させる(前面化できなかったとき)。"""
        u = self._api()
        if u is None or not hwnd:
            return
        try:
            from ctypes import wintypes

            class FLASHWINFO(ctypes.Structure):
                _fields_ = [("cbSize", wintypes.UINT), ("hwnd", wintypes.HWND), ("dwFlags", wintypes.DWORD),
                            ("uCount", wintypes.UINT), ("dwTimeout", wintypes.DWORD)]

            info = FLASHWINFO(ctypes.sizeof(FLASHWINFO), hwnd, FLASHW_ALL | FLASHW_TIMERNOFG, 5, 0)
            u.FlashWindowEx(ctypes.byref(info))
        except Exception:  # noqa: BLE001
            pass


class EndDialog(QDialog):
    """最後の確認。choice: "exit" / "restart" / "keep"(既定。Esc・×・Enter・Space もこれ)。"""

    def __init__(self, parent, guard_ms: int = 400, message: str = "最後の1枚まで貼りました。"):
        super().__init__(parent)
        self.setWindowTitle("Rapture FIFO")
        self.setWindowFlags(Qt.Dialog | Qt.WindowStaysOnTopHint | Qt.WindowTitleHint | Qt.WindowCloseButtonHint)
        self.setModal(True)
        self.choice = CHOICE_KEEP
        self._guarded = guard_ms > 0
        self._forced = False
        layout = QVBoxLayout(self)
        label = QLabel(message + "\nこのあとどうしますか？")
        layout.addWidget(label)
        row = QHBoxLayout()
        self.btn_exit = QPushButton("終了する(&E)")
        self.btn_restart = QPushButton("先頭からもう一度(&R)")
        self.btn_keep = QPushButton("このまま(&K)")
        for b, c in ((self.btn_exit, CHOICE_EXIT), (self.btn_restart, CHOICE_RESTART), (self.btn_keep, CHOICE_KEEP)):
            b.setAutoDefault(False)
            b.clicked.connect(lambda _=False, c=c: self._choose(c))
            row.addWidget(b)
        layout.addLayout(row)
        self.btn_keep.setDefault(True)
        self.btn_keep.setAutoDefault(True)
        self.btn_keep.setFocus()
        self._buttons = (self.btn_exit, self.btn_restart, self.btn_keep)
        self._set_enabled(not self._guarded)
        if self._guarded:
            QTimer.singleShot(int(guard_ms), self._end_guard)

    @property
    def guarded(self) -> bool:
        return self._guarded

    def _set_enabled(self, on: bool) -> None:
        for b in self._buttons:
            b.setEnabled(on)
        if on:
            self.btn_keep.setFocus()

    def _end_guard(self) -> None:
        self._guarded = False
        try:
            self._set_enabled(True)
        except RuntimeError:
            pass   # ガード中に閉じられた

    def _choose(self, choice: str) -> None:
        if self._guarded:
            return
        self.choice = choice
        self._forced = True
        self.accept()

    def force_close(self, choice: str = CHOICE_KEEP) -> None:
        """ガードに関係なく閉じる(fifo_ended・付箋が閉じられた)。"""
        self.choice = choice
        self._forced = True
        self.reject()

    def keyPressEvent(self, event):
        # ガード中と、オートリピート(押しっぱなし)は捨てる。
        if self._guarded or event.isAutoRepeat():
            event.accept()
            return
        mods = event.modifiers() & ~Qt.KeypadModifier
        if mods == Qt.NoModifier:
            k = event.key()
            if k == Qt.Key_E:
                self._choose(CHOICE_EXIT)
                return
            if k == Qt.Key_R:
                self._choose(CHOICE_RESTART)
                return
            if k == Qt.Key_K:
                self._choose(CHOICE_KEEP)
                return
        super().keyPressEvent(event)

    def keyReleaseEvent(self, event):
        if self._guarded:
            event.accept()
            return
        super().keyReleaseEvent(event)

    def mousePressEvent(self, event):
        if self._guarded:
            event.accept()
            return
        super().mousePressEvent(event)

    def closeEvent(self, event):
        if self._guarded and not self._forced:
            event.ignore()   # ガード中の × は受け付けない
            return
        super().closeEvent(event)

    def reject(self):
        if self._guarded and not self._forced:
            return   # ガード中の Esc
        super().reject()


def _center_on(dialog: QDialog, parent) -> None:
    dialog.adjustSize()
    screen = None
    center = None
    if parent is not None and parent.isVisible() and not parent.isMinimized():
        screen = QGuiApplication.screenAt(parent.frameGeometry().center())
        if screen is not None:
            center = parent.frameGeometry().center()
    if screen is None:
        screen = QGuiApplication.screenAt(QCursor.pos()) or QGuiApplication.primaryScreen()
        center = screen.availableGeometry().center()
    size = dialog.size()
    dialog.move(QPoint(center.x() - size.width() // 2, center.y() - size.height() // 2))


def restore_target(win, target, own_pid: int, toast=None) -> bool:
    """閉じた直後の前面がまだ自分のプロセスの窓のときだけ、戻し先へ前面を戻す(ユーザーが既に別の窓へ
    移っていたら何もしない)。戻し先が無い・無くなった・最小化されているときも戻さない。
    戻そうとして前面にならなかったときだけトーストを出す。戻せたら True。"""
    if not target:
        return False
    fg = win.foreground()
    if not fg or win.pid_of(fg) != own_pid:
        return False
    if not win.is_window(target) or win.is_iconic(target):
        return False
    ok = win.bring_to_front(target) and win.foreground() == target
    if not ok and toast is not None:
        toast(TOAST_RESTORE_FAILED)
    return ok


def run_end_dialog(parent, guard_ms: int = 400, win=None, message: str = "最後の1枚まで貼りました。",
                   on_unfocused=None, toast=None, on_created=None) -> str:
    """ダイアログを出して選択(CHOICE_*)を返す。出す直前の前面窓(貼り先)を覚え、閉じた後に戻す。
    on_created(dialog): 出した直後の通知(付箋が fifo_ended で閉じに来るため)。
    on_unfocused(): 前面化に失敗したとき(本体のチップへ頼む)。"""
    win = win if win is not None else Win32Foreground()
    own_pid = os.getpid()
    target = 0
    try:
        prev = win.foreground()
        if prev and win.pid_of(prev) != own_pid and prev != win.shell_window() and win.is_window(prev):
            target = prev
    except Exception:  # noqa: BLE001
        target = 0
    dlg = EndDialog(parent, guard_ms=guard_ms, message=message)
    _center_on(dlg, parent)
    if on_created is not None:
        on_created(dlg)

    def _front():
        try:
            hwnd = int(dlg.winId())
            dlg.raise_()
            dlg.activateWindow()
            if not win.bring_to_front(hwnd):
                win.flash(hwnd)
                if on_unfocused is not None:
                    on_unfocused()
        except Exception:  # noqa: BLE001  前面化の失敗でダイアログ自体は止めない
            pass

    QTimer.singleShot(0, _front)
    dlg.exec()
    choice = dlg.choice
    dlg.deleteLater()
    QApplication.processEvents()
    try:
        restore_target(win, target, own_pid, toast)
    except Exception:  # noqa: BLE001
        pass
    return choice
