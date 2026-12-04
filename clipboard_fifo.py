# clipboard_fifo.py
# クリップボード FIFO 貼り付けの「入力まわり」と「浮かぶ状態表示」。
#
#   FifoPasteHook … FIFO が ON の間だけ Ctrl+V を横取りする(keyboard の suppress 付きホットキー)
#   send_ctrl_v   … 横取りした Ctrl+V の代わりに、本物の Ctrl+V を送り直す(SendInput)
#   FifoChip      … 画面の隅に出す小さな状態表示(フォーカスも入力も奪わない)
#
# キューの中身(状態遷移)は clipboard_history.FifoQueue、クリップボードへの載せ替えと
# 貼り付けの段取りは clipboard_capture.py。ここは Qt の部品と Win32 の薄い層だけ。
#
# ── Ctrl+V 横取りの仕組み ─────────────────────────────────────────────
# keyboard.add_hotkey("ctrl+v", cb, suppress=True) の cb は keyboard のフックスレッドで
# 同期的に呼ばれ、**戻り値が「そのキーを通すか」になる**(True=通す / それ以外=握り潰す)。
#   1. 利用者が Ctrl+V → cb が False を返して握り潰し、Qt のメインスレッドへシグナルを送る
#   2. メインスレッドがクリップボードを「次の項目」に差し替え、Ctrl+V を送り直す
#   3. 送り直した V は再びこの cb に来る。**注入フラグ**が立っているので True を返して通す
# 送り直しの V が自分のフックに再入して握り潰されたり、無限に繰り返したりしないための
# 要はこの注入フラグ(begin_injection / cb の先頭の判定)。
#
# FIFO が OFF の間はフックを1つも登録しない(常時フックを増やさない)。
# 「張り直し」(hotkeys._rebind が keyboard.unhook_all() を呼ぶ)でこのフックも消えるので、
# hotkeys.add_rebind_listener で復旧する。
import ctypes
import gc
import sys
import threading
import time

from PySide6.QtCore import QObject, QPointF, QRectF, Qt, QTimer, QVariantAnimation, Signal
from PySide6.QtGui import QColor, QCursor, QFont, QFontMetrics, QGuiApplication, QPainter
from PySide6.QtWidgets import QWidget

import safe_input

VK_V = 0x56
VK_CONTROL = 0x11

HOTKEY_COMBO = "ctrl+v"

# 握り潰したあと、メインスレッドから「貼り終えた」が返ってこないときに、横取りを解く秒数。
# メインスレッドが詰まっていても、Ctrl+V が永久に効かなくなることは無いようにする。
BUSY_TIMEOUT = 1.5
# 送り直しの V がフックに戻ってくるまでの猶予(秒)。これを過ぎた注入フラグは捨てる。
INJECT_TIMEOUT = 0.6


# ---------------------------------------------------------------
# Win32: SendInput / 修飾キーの状態
# ---------------------------------------------------------------
_user32 = None


def _u():
    """専用の WinDLL(他モジュールと argtypes を取り合わない)。"""
    global _user32
    if _user32 is None:
        u = ctypes.WinDLL("user32", use_last_error=True)
        u.SendInput.argtypes = [ctypes.c_uint, ctypes.c_void_p, ctypes.c_int]
        u.SendInput.restype = ctypes.c_uint
        u.GetAsyncKeyState.argtypes = [ctypes.c_int]
        u.GetAsyncKeyState.restype = ctypes.c_short
        _user32 = u
    return _user32


def _default_send(array, count: int) -> int:
    return int(_u().SendInput(count, array, ctypes.sizeof(safe_input.INPUT)))


def ctrl_is_held() -> bool:
    try:
        return bool(_u().GetAsyncKeyState(VK_CONTROL) & 0x8000)
    except Exception:  # noqa: BLE001  確かめられなければ「押されていない」側(Ctrl も送る)
        return False


def build_paste_events(ctrl_held: bool, scan_of=None) -> list:
    """Ctrl+V の代わりに送る INPUT 列。

    利用者が Ctrl を押さえたままなら V の押し/離しだけ(Ctrl を物理的に押している最中に
    Ctrl の離しを注入すると、押しているのに離れたことになってしまう)。もう離していたら
    Ctrl+V をひと揃い送る。"""
    scan_of = scan_of or safe_input._scan_code
    if ctrl_held:
        return [safe_input.key_input(VK_V, scan=scan_of(VK_V)),
                safe_input.key_input(VK_V, up=True, scan=scan_of(VK_V))]
    return safe_input.key_events([VK_CONTROL], VK_V, scan_of=scan_of)


def send_ctrl_v(send=None, ctrl_held=None) -> bool:
    """Ctrl+V を1回送る。**全部のイベントが入力キューに入ったときだけ True**。

    SendInput は、別の入力にブロックされたとき(UIPI・他のスレッドの入力)に 0 や途中までの
    件数を返す。FIFO はこの戻り値を見て「貼れた」と確かめてから次へ進める(失敗を貼れた
    ことにすると、1つ飛ばしてしまう)。途中までしか入らなかったときは、押しっぱなしを
    残さないよう離すイベントを送って後始末する。"""
    send = send or _default_send
    held = ctrl_is_held() if ctrl_held is None else bool(ctrl_held)
    events = build_paste_events(held)
    array = safe_input.to_array(events)
    try:
        sent = int(send(array, len(events)))
    except Exception as e:  # noqa: BLE001
        print(f"[tray-tools] Ctrl+V を送れませんでした: {e}", file=sys.stderr)
        return False
    if sent == len(events):
        return True
    if sent > 0:
        try:
            cleanup = safe_input.to_array(safe_input.key_release_events([] if held else [VK_CONTROL], VK_V))
            send(cleanup, len(cleanup))
        except Exception:  # noqa: BLE001
            pass
    return False


# ---------------------------------------------------------------
# Ctrl+V の横取り
# ---------------------------------------------------------------
class FifoPasteHook(QObject):
    """FIFO が ON の間だけ Ctrl+V を握り潰してメインスレッドへ知らせる。

    can_paste() は「いま貼る項目があるか」を返す関数(フックスレッドから呼ばれる。
    ごく軽い読み取りだけにすること)。無ければ Ctrl+V は通常どおり通す。"""

    paste_requested = Signal()

    def __init__(self, can_paste, parent=None, keyboard_module=None, clock=time.monotonic):
        super().__init__(parent)
        self._can_paste = can_paste
        self._clock = clock
        self._kb = keyboard_module
        self._lock = threading.Lock()
        self._remover = None
        self._wanted = False  # install() されている(張り直しで消えたら復旧する)
        self._busy_since = None
        self._inject_until = 0.0

    # keyboard は import に時間がかかり、無い環境(テスト)もあるので、使うときまで遅らせる。
    def _keyboard(self):
        if self._kb is None:
            import keyboard
            self._kb = keyboard
        return self._kb

    @property
    def installed(self) -> bool:
        return self._wanted

    def install(self) -> bool:
        """フックを登録する。登録できたら True。"""
        with self._lock:
            self._wanted = True
            return self._register_locked()

    def uninstall(self) -> None:
        """フックを外す。外したあとは Ctrl+V に一切触れない。"""
        with self._lock:
            self._wanted = False
            self._busy_since = None
            self._inject_until = 0.0
            remover, self._remover = self._remover, None
        if remover is not None:
            try:
                remover()
            except Exception as e:  # noqa: BLE001  既に unhook_all で消えていても良い
                print(f"[tray-tools] Ctrl+V フックの解除: {e}", file=sys.stderr)

    def _register_locked(self) -> bool:
        if self._remover is not None:
            return True
        # hotkeys._rebind と同じ手当て: add_hotkey は keyboard の初期化(COM でキー名を引く)に
        # 入ることがあり、その最中に GC が comtypes を片付けにくると落ちる。数ミリ秒止める。
        gc.disable()
        try:
            self._remover = self._keyboard().add_hotkey(HOTKEY_COMBO, self._callback, suppress=True)
            return True
        except Exception as e:  # noqa: BLE001
            print(f"[tray-tools] Ctrl+V フックを登録できません: {e}", file=sys.stderr)
            self._remover = None
            return False
        finally:
            gc.enable()

    def on_rebind(self) -> None:
        """hotkeys の張り直し(unhook_all)のあと。消えたフックを登録し直す。"""
        with self._lock:
            if not self._wanted:
                return
            self._remover = None  # unhook_all で既に消えている
            self._register_locked()

    # ---- フックスレッドで呼ばれる ----
    def _callback(self):
        """True なら Ctrl+V を通す。False(None 含む)なら握り潰す。

        例外は必ず飲み込んで **True(通す)** を返す。ここで落とすとフックスレッドが
        止まり、キーボード全体が効かなくなる。"""
        try:
            now = self._clock()
            with self._lock:
                if self._inject_until and now < self._inject_until:
                    # 送り直した V が戻ってきた。1回だけ通す。
                    self._inject_until = 0.0
                    return True
                self._inject_until = 0.0
                if self._busy_since is not None:
                    if now - self._busy_since < BUSY_TIMEOUT:
                        return False  # 前の貼り付けの最中の連打は捨てる(二重に進めない)
                    self._busy_since = None  # 返事が無いまま長すぎる。横取りを解く
                if not self._can_paste():
                    return True  # 貼るものが無い: 普通の Ctrl+V
                self._busy_since = now
            self.paste_requested.emit()
            return False
        except Exception as e:  # noqa: BLE001
            print(f"[tray-tools] Ctrl+V フックで例外: {e}", file=sys.stderr)
            return True

    # ---- メインスレッドから呼ぶ ----
    def begin_injection(self) -> None:
        """これから Ctrl+V を送り直す。戻ってくる V を1回だけ通す印を立てる。"""
        with self._lock:
            self._inject_until = self._clock() + INJECT_TIMEOUT

    def cancel_injection(self) -> None:
        """送れなかった(印だけ立っていても、利用者の本物の Ctrl+V を誤って通さない)。"""
        with self._lock:
            self._inject_until = 0.0

    def finish(self) -> None:
        """この貼り付けの処理が終わった(成否を問わず)。連打の捨てを解く。"""
        with self._lock:
            self._busy_since = None


# ---------------------------------------------------------------
# 浮かぶ状態表示
# ---------------------------------------------------------------
CHIP_MARGIN = 8  # 拡大の余白(窓はこの分だけ大きく、見た目の本体はその内側)
CHIP_PADDING_X = 14
CHIP_PADDING_Y = 8
CHIP_MAX_WIDTH = 640
CHIP_SCREEN_MARGIN = 12
PULSE_MS = 1400
DONE_VISIBLE_MS = 2600

PULSE_COLORS = {"pasted": QColor(34, 160, 98), "queued": QColor(37, 99, 235)}


def _blend(a: QColor, b: QColor, t: float) -> QColor:
    t = max(0.0, min(1.0, t))
    return QColor(int(a.red() + (b.red() - a.red()) * t),
                  int(a.green() + (b.green() - a.green()) * t),
                  int(a.blue() + (b.blue() - a.blue()) * t),
                  int(a.alpha() + (b.alpha() - a.alpha()) * t))


class FifoChip(QWidget):
    """FIFO 中に画面の隅へ出す小さな状態表示。

    枠なし・半透明・最前面で、**フォーカスもマウスも入力も奪わない**
    (WindowDoesNotAcceptFocus / WA_ShowWithoutActivating / WindowTransparentForInput)。
    貼り付けた瞬間・積まれた瞬間だけ色と大きさでふわっと強調し、1.4 秒で戻る。

    raise_() を一定間隔で呼ぶ(最前面の維持)ことはしない。全画面アプリや他の最前面窓と
    取り合ってちらつくため。最前面の指定は窓の属性(WindowStaysOnTopHint)に任せる。"""

    def __init__(self):
        super().__init__()
        self.setWindowFlags(
            Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool
            | Qt.WindowDoesNotAcceptFocus | Qt.WindowTransparentForInput)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setWindowTitle("FIFO")

        self._font = QFont("Meiryo", 10)
        self._text = ""
        self._pulse_kind = None
        self._intensity = 0.0
        self._done = False
        self._anim = QVariantAnimation(self)
        self._anim.setStartValue(1.0)
        self._anim.setEndValue(0.0)
        self._anim.setDuration(PULSE_MS)
        self._anim.valueChanged.connect(self._on_anim)
        self._hide_timer = QTimer(self)
        self._hide_timer.setSingleShot(True)
        self._hide_timer.timeout.connect(self._hide_now)
        self._relayout()

    # ---- 表示 ----
    def show_status(self, text: str) -> None:
        """常時表示の文言を更新して出す(出ていれば位置は動かさない)。"""
        self._hide_timer.stop()
        self._done = False
        self._text = text
        self._relayout()
        if not self.isVisible():
            self._reposition()
            self.show()
        else:
            self.update()

    def pulse(self, kind: str) -> None:
        """強調する。kind は "pasted"(緑)/ "queued"(青)。"""
        if kind not in PULSE_COLORS:
            return
        self._pulse_kind = kind
        self._anim.stop()
        self._anim.start()
        self._reposition()  # 強調のときだけ、カーソルのある画面へ寄せ直す
        self.update()

    def show_done(self, text: str, ms: int = DONE_VISIBLE_MS) -> None:
        """完了を出して、しばらくしたら消える。"""
        self._done = True
        self._text = text
        self._relayout()
        self._reposition()
        self.pulse("pasted")
        if not self.isVisible():
            self.show()
        self._hide_timer.start(int(ms))

    def hide_chip(self) -> None:
        self._hide_timer.stop()
        self._anim.stop()
        self._hide_now()

    def _hide_now(self) -> None:
        try:
            self._intensity = 0.0
            self.hide()
        except Exception:  # noqa: BLE001
            pass

    def text(self) -> str:
        return self._text

    # ---- 描画 ----
    def _on_anim(self, value) -> None:
        self._intensity = float(value)
        self.update()

    def _relayout(self) -> None:
        metrics = QFontMetrics(self._font)
        text = metrics.elidedText(self._text, Qt.ElideRight, CHIP_MAX_WIDTH - CHIP_PADDING_X * 2)
        width = metrics.horizontalAdvance(text) + CHIP_PADDING_X * 2 + 16
        height = metrics.height() + CHIP_PADDING_Y * 2
        self.resize(width + CHIP_MARGIN * 2, height + CHIP_MARGIN * 2)
        self._shown_text = text

    def _reposition(self) -> None:
        screen = QGuiApplication.screenAt(QCursor.pos()) or QGuiApplication.primaryScreen()
        if screen is None:
            return
        area = screen.availableGeometry()  # タスクバーを除いた領域 = タスクバーの上
        self.move(area.left() + CHIP_SCREEN_MARGIN - CHIP_MARGIN,
                  area.bottom() - self.height() + CHIP_MARGIN - CHIP_SCREEN_MARGIN)

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        base = QColor(24, 24, 28, 225)
        accent = PULSE_COLORS.get(self._pulse_kind, base)
        k = self._intensity
        fill = _blend(base, accent, k * 0.95) if k > 0 else base
        grow = 6.0 * k
        rect = QRectF(self.rect()).adjusted(CHIP_MARGIN - grow, CHIP_MARGIN - grow,
                                            -(CHIP_MARGIN - grow), -(CHIP_MARGIN - grow))
        painter.setPen(Qt.NoPen)
        painter.setBrush(fill)
        painter.drawRoundedRect(rect, rect.height() / 2.2, rect.height() / 2.2)
        # 左の小さな丸(FIFO 中の目印。完了は緑)
        dot = QColor(34, 160, 98) if self._done else QColor(96, 165, 250)
        painter.setBrush(dot)
        cy = rect.center().y()
        painter.drawEllipse(QPointF(rect.left() + CHIP_PADDING_X - 2, cy), 4.0, 4.0)
        painter.setPen(QColor(255, 255, 255))
        painter.setFont(self._font)
        text_rect = rect.adjusted(CHIP_PADDING_X + 12, 0, -CHIP_PADDING_X + 4, 0)
        painter.drawText(text_rect, Qt.AlignVCenter | Qt.AlignLeft, self._shown_text)
