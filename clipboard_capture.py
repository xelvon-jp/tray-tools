# clipboard_capture.py
# クリップボード履歴・FIFO の「司令塔」。Qt のクリップボードと、履歴(clipboard_history.py)・
# 窓(clipboard_history_window.py)・Ctrl+V の横取りと状態表示(clipboard_fifo.py)をつなぐ。
#
# アイコンを持たない部品(snippets.py と同じ扱い)。トレイメニューとホットキーへの接続は
# feature_screen.py 側が持つ。
#
# 流れ
#   取り込み … QClipboard.dataChanged(Qt のメインスレッド)→ 40ms 束ねて → 読み取り → 履歴へ
#              「履歴に含めない」指定の付いた内容と、自分が載せた変更は取り込まない
#   取り出し … 窓で選ぶ → クリップボードへ載せる(自分の印を付ける)→ 窓を閉じる →
#              直前の窓が前面に戻ったのを確かめてから Ctrl+V を送る
#   FIFO     … ON の間だけ Ctrl+V を横取りし、次の項目を載せてから Ctrl+V を送り直す
import ctypes
import ctypes.wintypes as W
import os
import sys

from PySide6.QtCore import QBuffer, QIODevice, QObject, Qt, QTimer, Signal
from PySide6.QtGui import QGuiApplication, QImage
from PySide6.QtCore import QMimeData

import clipboard_fifo
import clipboard_history as ch
import settings as settings_module

SECTION = "clipboard_history"

# 取り込みを束ねる時間(ms)。アプリによっては1回のコピーで dataChanged が何度も来る。
CAPTURE_DEBOUNCE_MS = 40
# 自動保存を束ねる時間(ms)
SAVE_DEBOUNCE_MS = 1000
# 取り出して貼り付けるとき、直前の窓が前面に戻るのを待つ間隔と回数
PASTE_FIRST_DELAY_MS = 90
PASTE_RETRY_MS = 50
PASTE_RETRIES = 12

# 一覧用サムネの大きさ(px)
THUMB_W = 240
THUMB_H = 120
# これを超える画素数の画像は取り込まない(PNG 化だけで固まるのを避ける)
MAX_IMAGE_PIXELS = 50_000_000

QT_WIN_MIME = 'application/x-qt-windows-mime;value="{}"'


# ---------------------------------------------------------------
# Win32(argtypes / restype を必ず指定)
# ---------------------------------------------------------------
_u32 = None


def _user32():
    global _u32
    if _u32 is None:
        u = ctypes.WinDLL("user32", use_last_error=True)
        u.GetClipboardSequenceNumber.argtypes = []
        u.GetClipboardSequenceNumber.restype = W.DWORD
        u.RegisterClipboardFormatW.argtypes = [W.LPCWSTR]
        u.RegisterClipboardFormatW.restype = W.UINT
        u.IsClipboardFormatAvailable.argtypes = [W.UINT]
        u.IsClipboardFormatAvailable.restype = W.BOOL
        u.GetForegroundWindow.argtypes = []
        u.GetForegroundWindow.restype = ctypes.c_void_p
        u.GetWindowThreadProcessId.argtypes = [ctypes.c_void_p, ctypes.POINTER(W.DWORD)]
        u.GetWindowThreadProcessId.restype = W.DWORD
        _u32 = u
    return _u32


def clipboard_sequence_number() -> int:
    """クリップボードが書き換わるたびに進む番号。自分の変更の見分けに使う。"""
    return int(_user32().GetClipboardSequenceNumber())


def win_format_available(name: str) -> bool:
    """その名前の登録クリップボード形式が載っているか(クリップボードは開かずに確かめる)。"""
    u = _user32()
    fmt = u.RegisterClipboardFormatW(name)
    return bool(fmt) and bool(u.IsClipboardFormatAvailable(fmt))


def foreground_pid() -> int:
    """いま前面の窓を持つプロセスの pid。前面が無ければ 0。"""
    u = _user32()
    hwnd = u.GetForegroundWindow()
    if not hwnd:
        return 0
    pid = W.DWORD(0)
    u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return int(pid.value)


# ---------------------------------------------------------------
# 読み取り / 書き込み
# ---------------------------------------------------------------
def mime_is_excluded(mime, win_available=win_format_available) -> bool:
    """この内容に「履歴に含めない」指定が付いているか。clipboard_history.is_excluded の
    入口を、Qt の QMimeData と Win32 の両方に繋いだもの。"""
    def has(name):
        return bool(mime.hasFormat(QT_WIN_MIME.format(name))) or bool(win_available(name))

    def read(name):
        return bytes(mime.data(QT_WIN_MIME.format(name)))

    return ch.is_excluded(has, read)


def set_raw_text(text: str) -> bool:
    """文字を、改行に手を加えずにクリップボードへ載せる(CF_UNICODETEXT だけ)。"""
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        user32.OpenClipboard.argtypes = [ctypes.c_void_p]
        user32.OpenClipboard.restype = ctypes.c_bool
        user32.SetClipboardData.argtypes = [ctypes.c_uint, ctypes.c_void_p]
        user32.SetClipboardData.restype = ctypes.c_void_p
        kernel32.GlobalAlloc.argtypes = [ctypes.c_uint, ctypes.c_size_t]
        kernel32.GlobalAlloc.restype = ctypes.c_void_p
        kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
        kernel32.GlobalLock.restype = ctypes.c_void_p
        kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
        kernel32.GlobalFree.argtypes = [ctypes.c_void_p]
        data = text.encode("utf-16-le", "surrogatepass") + b"\0\0"
        handle = kernel32.GlobalAlloc(0x0002, len(data))    # GMEM_MOVEABLE
        pointer = kernel32.GlobalLock(handle) if handle else None
        if not pointer:
            return False
        ctypes.memmove(pointer, data, len(data))
        kernel32.GlobalUnlock(handle)
        if not user32.OpenClipboard(None):
            kernel32.GlobalFree(handle)
            return False
        try:
            user32.EmptyClipboard()
            if user32.SetClipboardData(13, handle):         # CF_UNICODETEXT
                return True
            kernel32.GlobalFree(handle)
            return False
        finally:
            user32.CloseClipboard()
    except (AttributeError, OSError) as e:
        print(f"[tray-tools] クリップボードへ載せられません: {e}", file=sys.stderr)
        return False


def _png_bytes(image: QImage) -> bytes:
    buffer = QBuffer()
    buffer.open(QIODevice.WriteOnly)
    image.save(buffer, "PNG")
    data = bytes(buffer.data())
    buffer.close()
    return data


def read_entry(clipboard, config: dict, win_available=win_format_available):
    """いまのクリップボードを Entry にする。(Entry か None, 理由)を返す。

    理由は None(取り込める)/ "excluded"(履歴に含めない指定)/ "empty" / "too_large"。
    テキストがあればテキスト(HTML があれば書式の原形も一緒に持つ)、無ければ画像。
    Excel のセルのように両方載る場合はテキストを優先する。"""
    mime = clipboard.mimeData()
    if mime is None:
        return None, "empty"
    if mime_is_excluded(mime, win_available):
        return None, "excluded"

    if mime.hasText():
        text = mime.text()
        if text.strip():
            if len(text.encode("utf-8", "surrogatepass")) > config["max_text_bytes"]:
                return None, "too_large"
            html = mime.html() if mime.hasHtml() else ""
            return ch.Entry(kind=ch.KIND_TEXT, text=text, html=html), None

    if mime.hasImage():
        image = clipboard.image()
        if image is None or image.isNull():
            return None, "empty"
        if image.width() * image.height() > MAX_IMAGE_PIXELS:
            return None, "too_large"
        data = _png_bytes(image)
        if not data or len(data) > config["max_image_bytes"]:
            return None, "too_large"
        thumb = image.scaled(THUMB_W, THUMB_H, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        return ch.Entry(kind=ch.KIND_IMAGE, image=data, thumb=_png_bytes(thumb),
                        width=image.width(), height=image.height()), None
    return None, "empty"


def build_mime(entry) -> QMimeData:
    """項目をクリップボードへ載せる QMimeData にする(書式の原形があれば HTML も載せる)。"""
    mime = QMimeData()
    if entry.kind == ch.KIND_IMAGE:
        image = QImage()
        if not image.loadFromData(entry.image, "PNG"):
            raise ValueError("画像を復元できません")
        mime.setImageData(image)
    else:
        mime.setText(entry.text)
        if entry.html:
            mime.setHtml(entry.html)
    return mime


# ---------------------------------------------------------------
# 司令塔
# ---------------------------------------------------------------
class ClipboardHistoryController(QObject):
    """履歴・FIFO・窓・状態表示をまとめて持つ。ScreenFeature が1つだけ作って保持する
    (持たないと GC で消える)。"""

    history_changed = Signal()
    fifo_changed = Signal()

    def __init__(self, app_settings, settings_path=None, notify=None, clipboard=None,
                 store_path=None, send=None, foreground=None, own_pid=None,
                 hook=None, register_rebind=True, parent=None):
        super().__init__(parent)
        self.app_settings = app_settings if app_settings is not None else {}
        self.settings_path = settings_path
        self._notify = notify or (lambda title, message: None)
        self._clipboard = clipboard or QGuiApplication.clipboard()
        self._store_path = store_path
        self._send = send  # None なら本物の SendInput(テストでは差し替える)
        self._foreground = foreground or foreground_pid
        self._own_pid = own_pid if own_pid is not None else os.getpid()
        self._win_available = win_format_available  # テストで差し替える
        self._put_raw = set_raw_text                # 同上

        self.config = ch.load_config(self.app_settings)
        self.history = ch.ClipboardHistory(
            limit=self.config["limit"], max_text_bytes=self.config["max_text_bytes"],
            max_image_bytes=self.config["max_image_bytes"],
            max_total_image_bytes=self.config["max_total_image_bytes"])
        self.fifo = ch.FifoQueue()
        self.guard = ch.SelfChangeGuard(clipboard_sequence_number)
        self.window = None
        self.chip = None

        self.hook = hook or clipboard_fifo.FifoPasteHook(self.fifo.has_next, parent=self)
        self.hook.paste_requested.connect(self._on_fifo_paste_requested, Qt.QueuedConnection)
        if register_rebind:
            try:
                import hotkeys
                hotkeys.add_rebind_listener(self.hook.on_rebind)
            except Exception as e:  # noqa: BLE001  復旧の登録に失敗しても履歴は使える
                print(f"[tray-tools] FIFO フックの復旧を登録できません: {e}", file=sys.stderr)

        self._capture_timer = QTimer(self)
        self._capture_timer.setSingleShot(True)
        self._capture_timer.timeout.connect(self._process_clipboard)
        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.timeout.connect(self.save_now)

        if self.config["autosave"]:
            ch.load_history(self.history, self._store_path)

        if self.config["enabled"]:
            self._clipboard.dataChanged.connect(self._on_clipboard_changed)

        app = QGuiApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(self.shutdown)

    # ---------------- 取り込み ----------------
    def _on_clipboard_changed(self) -> None:
        # Qt のスロットから例外を投げ切るとプロセスごと落ちる。ここは束ねるだけだが、念のため。
        try:
            self._capture_timer.start(CAPTURE_DEBOUNCE_MS)
        except Exception as e:  # noqa: BLE001
            print(f"[tray-tools] クリップボード履歴: {e}", file=sys.stderr)

    def _process_clipboard(self) -> None:
        try:
            self.capture_current()
        except Exception as e:  # noqa: BLE001
            print(f"[tray-tools] クリップボードの取り込みに失敗: {e}", file=sys.stderr)

    def capture_current(self):
        """いまのクリップボードを履歴へ(必要なら FIFO にも)取り込む。取り込んだ項目か None。"""
        if not self.config["enabled"]:
            return None
        entry, _reason = read_entry(self._clipboard, self.config, self._win_available)
        if entry is None:
            return None
        if self.guard.is_self(entry.signature()):
            return None  # 自分が載せた変更(取り出し・FIFO の載せ替え)
        stored = self.history.add(entry)
        if stored is None:
            return None
        self.history_changed.emit()
        self._schedule_save()
        if self.fifo.active:
            index = self.fifo.push(stored)
            if index is not None:
                self._update_chip()
                if self.chip is not None:
                    self.chip.pulse("queued")
                self.fifo_changed.emit()
        return stored

    # ---------------- クリップボードへ載せる ----------------
    def apply_entry(self, entry) -> bool:
        """項目をクリップボードへ載せる。**自分の変更の印**を付けるので、履歴にも FIFO にも
        再び取り込まれない。載せられなければ False。"""
        try:
            mime = build_mime(entry)
            self._clipboard.setMimeData(mime)
        except Exception as e:  # noqa: BLE001
            print(f"[tray-tools] クリップボードへ載せられません: {e}", file=sys.stderr)
            return False
        self.guard.mark(entry.signature())
        return True

    def mark_own_change(self) -> None:
        """別の部品(Rapture FIFO)が自分でクリップボードへ載せた変更を、履歴にも FIFO にも
        取り込ませない印を付ける。載せた直後に呼ぶ。"""
        self.guard.mark()

    # ---------------- 取り出し(履歴窓から) ----------------
    def pick(self, entry_id: int, paste: bool) -> bool:
        entry = self.history.get(entry_id)
        if entry is None:
            return False
        if not self.apply_entry(entry):
            self._notify("クリップボード履歴", "クリップボードへ載せられませんでした")
            return False
        self.history.touch(entry_id)
        self.history_changed.emit()
        self._schedule_save()
        self.close_window()
        if paste:
            QTimer.singleShot(PASTE_FIRST_DELAY_MS, lambda: self._paste_when_ready(0))
        return True

    def pick_text(self, text: str, newline: str, paste: bool) -> bool:
        """変換した文字(改行は \\n)を newline の改行で載せ、paste なら貼る。履歴には足さない。"""
        entry = ch.Entry(kind=ch.KIND_TEXT, text=text)
        if newline == "\n" and "\n" in text:
            # Qt は載せるときに必ず CRLF へ直すので、LF のままなら Win32 で直接載せる。
            ok = self._put_raw(text)
            if ok:
                self.guard.mark(entry.signature())
        else:
            ok = self.apply_entry(entry)
        if not ok:
            self._notify("クリップボード履歴", "クリップボードへ載せられませんでした")
            return False
        self.close_window()
        if paste:
            QTimer.singleShot(PASTE_FIRST_DELAY_MS, lambda: self._paste_when_ready(0))
        return True

    def _paste_when_ready(self, tries: int) -> None:
        """窓を閉じて直前の窓が前面に戻ったのを確かめてから Ctrl+V を送る。

        **前面化の API は呼ばない**(他アプリを引き戻さない)。窓を閉じれば OS が直前の窓へ
        戻す。前面が自分のプロセスのまま・前面が無いときは、少し待って確かめ直し、それでも
        戻らなければ貼り付けを諦めて知らせる(クリップボードには載っている)。"""
        try:
            pid = self._foreground()
            if pid == 0 or pid == self._own_pid:
                if tries < PASTE_RETRIES:
                    QTimer.singleShot(PASTE_RETRY_MS, lambda: self._paste_when_ready(tries + 1))
                else:
                    self._notify("クリップボード履歴",
                                 "貼り付け先の窓が見つかりませんでした\nクリップボードには載せてあります（Ctrl+V で貼れます）")
                return
            hooked = self.hook.installed
            if hooked:
                self.hook.begin_injection()  # FIFO 中でも、この Ctrl+V で FIFO を進めない
            if not clipboard_fifo.send_ctrl_v(self._send):
                if hooked:
                    self.hook.cancel_injection()
                self._notify("クリップボード履歴",
                             "貼り付けを送れませんでした\nクリップボードには載せてあります（Ctrl+V で貼れます）")
        except Exception as e:  # noqa: BLE001
            print(f"[tray-tools] 貼り付けの送出に失敗: {e}", file=sys.stderr)

    # ---------------- 窓 ----------------
    def show_window(self) -> None:
        if self.window is not None:
            self.window.raise_()
            self.window.activateWindow()
            self.window.focus_search()
            return
        import clipboard_history_window
        window = clipboard_history_window.ClipboardHistoryWindow(self)
        window.closed.connect(self._on_window_closed)
        self.window = window
        window.show()

    def show_popup(self) -> None:
        """手元に出す小窓。もう出ていれば(大きい窓でも)それを前に出す。"""
        if self.window is not None:
            self.show_window()
            return
        import clipboard_popup
        caret = clipboard_popup.caret_position()    # 窓を出す前に、前面のアプリへ聞く
        popup = clipboard_popup.ClipboardPopup(
            self, anchor=clipboard_popup.to_logical(*caret) if caret else None)
        popup.closed.connect(self._on_window_closed)
        self.window = popup
        popup.show()

    def close_window(self) -> None:
        window = self.window
        if window is not None:
            window.close()

    def _on_window_closed(self) -> None:
        window, self.window = self.window, None
        if window is not None:
            window.deleteLater()

    # ---------------- 履歴の編集(窓から) ----------------
    def delete(self, entry_id: int) -> None:
        if self.history.delete(entry_id):
            self.history_changed.emit()
            self._schedule_save()

    def toggle_pin(self, entry_id: int) -> None:
        if self.history.toggle_pinned(entry_id) is not None:
            self.history_changed.emit()
            self._schedule_save()

    def clear_all(self) -> int:
        """全消去(ピン留めは残す)。消した件数を返す。"""
        count = self.history.clear(keep_pinned=True)
        self.history_changed.emit()
        self._schedule_save()
        return count

    # ---------------- 設定 ----------------
    def _save_setting(self, key: str, value) -> None:
        """clipboard_history.<key> を保存する。丸ごとは書かず、該当キーだけ差し替える。"""
        section = self.app_settings.get(SECTION)
        if not isinstance(section, dict):
            section = self.app_settings[SECTION] = {}
        section[key] = value
        if not self.settings_path:
            return
        try:
            settings_module.update_settings_section(SECTION, {key: value}, self.settings_path)
        except Exception as e:  # noqa: BLE001
            print(f"[tray-tools] クリップボード履歴の設定を保存できません: {e}", file=sys.stderr)

    def set_autosave(self, enabled: bool) -> None:
        enabled = bool(enabled)
        self.config["autosave"] = enabled
        self._save_setting("autosave", enabled)
        if enabled:
            self.save_now()
            self._notify("クリップボード履歴",
                         "自動保存をオンにしました（テキストのみ・%LOCALAPPDATA%\\traytools\\ に保存）")
        else:
            self._save_timer.stop()
            ch.remove_store(self._store_path)
            self._notify("クリップボード履歴", "自動保存をオフにしました（保存済みのファイルは削除しました）")

    def set_paste_on_pick(self, enabled: bool) -> None:
        self.config["paste_on_pick"] = bool(enabled)
        self._save_setting("paste_on_pick", bool(enabled))

    def _schedule_save(self) -> None:
        if self.config["autosave"]:
            self._save_timer.start(SAVE_DEBOUNCE_MS)

    def save_now(self) -> bool:
        if not self.config["autosave"]:
            return False
        return ch.save_history(self.history, self._store_path)

    def shutdown(self) -> None:
        """終了時: 保存を済ませ、Ctrl+V のフックを外す。"""
        try:
            if self._save_timer.isActive():
                self._save_timer.stop()
                self.save_now()
            self.hook.uninstall()
        except Exception as e:  # noqa: BLE001
            print(f"[tray-tools] クリップボード履歴の終了処理: {e}", file=sys.stderr)

    # ---------------- FIFO ----------------
    @property
    def fifo_active(self) -> bool:
        return self.fifo.active

    def toggle_fifo(self) -> None:
        if self.fifo.active:
            self.stop_fifo()
        else:
            self.start_fifo()

    def start_fifo(self) -> None:
        """空のキューから FIFO を始める。以後コピーしたものが ①②③… と積まれる。"""
        if self.fifo.active:
            return
        self.fifo.start()
        if not self.hook.install():
            self.fifo.stop()
            self._notify("FIFO貼り付け", "Ctrl+V のフックを登録できませんでした")
            return
        self._ensure_chip()
        self._update_chip()
        self.fifo_changed.emit()

    def stop_fifo(self) -> None:
        if not self.fifo.active:
            return
        self.hook.uninstall()  # 先にフックを外す(以後 Ctrl+V には一切触れない)
        self.fifo.stop()
        if self.chip is not None:
            self.chip.hide_chip()
        self.fifo_changed.emit()

    def _finish_fifo(self) -> None:
        """全部貼り終えた。「完了」を出して FIFO を終える。"""
        total = self.fifo.total
        self.hook.uninstall()
        self.fifo.stop()
        if self.chip is not None:
            self.chip.show_done(f"FIFO　全部貼付け済（{total}/{total}）　完了")
        self.fifo_changed.emit()

    def fifo_rewind(self) -> None:
        if not self.fifo.active:
            self._notify("FIFO貼り付け", "FIFO がオフです")
            return
        self.fifo.rewind()
        self._update_chip()
        self.fifo_changed.emit()

    def fifo_skip(self) -> None:
        if not self.fifo.active:
            self._notify("FIFO貼り付け", "FIFO がオフです")
            return
        if self.fifo.skip():
            self._after_advance()
        else:
            self._notify("FIFO貼り付け", "飛ばす項目がありません")

    def fifo_reset(self) -> None:
        if not self.fifo.active:
            self._notify("FIFO貼り付け", "FIFO がオフです")
            return
        self.fifo.reset()
        self._update_chip()
        self.fifo_changed.emit()

    def _after_advance(self) -> None:
        if self.fifo.done and self.config["fifo_auto_finish"]:
            self._finish_fifo()
        else:
            self._update_chip()
            self.fifo_changed.emit()

    def _on_fifo_paste_requested(self) -> None:
        """メインスレッド。Ctrl+V を握り潰した後始末: 次の項目を載せて、Ctrl+V を送り直す。"""
        try:
            self._do_fifo_paste()
        except Exception as e:  # noqa: BLE001
            print(f"[tray-tools] FIFO の貼り付けに失敗: {e}", file=sys.stderr)
        finally:
            try:
                self.hook.finish()
            except Exception:  # noqa: BLE001
                pass

    def _do_fifo_paste(self) -> None:
        entry = self.fifo.current()
        if not self.fifo.active or entry is None:
            return
        if not self.apply_entry(entry):
            self._notify("FIFO貼り付け", "クリップボードへ載せられませんでした\n「1つ飛ばす」で次へ進めます")
            return
        self.hook.begin_injection()
        if not clipboard_fifo.send_ctrl_v(self._send):
            # 送れていないので進めない(1つ飛ばしてしまうのを防ぐ)
            self.hook.cancel_injection()
            self._notify("FIFO貼り付け", "貼り付けを送れませんでした\nもう一度 Ctrl+V を押してください")
            return
        self.fifo.mark_pasted()
        if self.chip is not None:
            self.chip.pulse("pasted")
        self._after_advance()

    # ---------------- 状態表示 ----------------
    def _ensure_chip(self) -> None:
        if self.chip is None:
            self.chip = clipboard_fifo.FifoChip()

    def _update_chip(self) -> None:
        if self.chip is not None and self.fifo.active:
            self.chip.show_status(self.fifo.status_text())
