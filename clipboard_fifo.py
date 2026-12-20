# clipboard_fifo.py
# クリップボード FIFO 貼り付けの「入力まわり」と「浮かぶ状態表示」。
#
#   FifoPasteHook … FIFO が ON の間だけ Ctrl+V を横取りする(V キーだけを suppress するフック)
#   send_ctrl_v   … 横取りした Ctrl+V の代わりに、本物の Ctrl+V を送り直す(SendInput)
#   FifoChip      … 画面の隅に出す小さな状態表示(フォーカスも入力も奪わない)
#
# キューの中身(状態遷移)は clipboard_history.FifoQueue、クリップボードへの載せ替えと
# 貼り付けの段取りは clipboard_capture.py。ここは Qt の部品と Win32 の薄い層だけ。
#
# ── Ctrl+V 横取りの仕組み ─────────────────────────────────────────────
# keyboard.add_hotkey("ctrl+v", ..., suppress=True) は使えない: Ctrl の押下までアプリへ渡さず
# 止めてしまい、送り直しても Ctrl が付かず `v` だけが入った(実機で確認)。そこで **V キーだけ**を
# keyboard.hook_key("v", handler, suppress=True) で止める。handler は keyboard のフック
# スレッドで同期的に呼ばれ、戻り値が True なら通す・False なら止める。
#   1. 利用者が Ctrl+V → V の down を止め(対応する up も止める)、メインスレッドへシグナル
#   2. メインスレッドがクリップボードを「次の項目」に差し替え、V の押し/離しを送り直す
#      (Ctrl は利用者が押していてアプリへそのまま届いている)
#   3. 送り直した V は再びこの handler に来る。**注入フラグ**で1回だけ通す
# 送り直しの V が自分のフックに再入して止められないための要がこの注入フラグ。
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

HOTKEY_KEY = "v"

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


VK_SHIFT, VK_MENU, VK_LWIN, VK_RWIN = 0x10, 0x12, 0x5B, 0x5C


def modifier_state() -> tuple:
    """(Ctrl, Shift, Alt, Win) がいま押されているか。確かめられなければ全部 False
    (= Ctrl が無いので V は通す側に倒れる)。"""
    try:
        u = _u()
        down = lambda vk: bool(u.GetAsyncKeyState(vk) & 0x8000)  # noqa: E731
        return (down(VK_CONTROL), down(VK_SHIFT), down(VK_MENU), down(VK_LWIN) or down(VK_RWIN))
    except Exception:  # noqa: BLE001
        return (False, False, False, False)


def build_paste_events(ctrl_held: bool, scan_of=None) -> list:
    """Ctrl+V の代わりに送る INPUT 列。

    フックは **V だけ**を止めていて Ctrl には触れていない(Ctrl の押下はアプリへそのまま
    届いている)ので、Ctrl が押されたままなら V の押し/離しだけを送る。Ctrl を物理的に
    押している最中に Ctrl の押し/離しを注入すると、状態が食い違う。
    送り直す前に Ctrl が離されていたら、Ctrl 押し→V→Ctrl 離しをひと揃い送る。"""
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
    """FIFO が ON の間だけ、Ctrl が押された V を止めてメインスレッドへ知らせる。

    **止めるのは V のキーだけ**(keyboard.hook_key("v", ..., suppress=True))。
    add_hotkey("ctrl+v", suppress=True) は Ctrl の押下までアプリへ渡さず止めてしまい、
    送り直しても Ctrl が付かず `v` だけが入った(2026-12-04 実機)。V だけなら Ctrl は
    そのままアプリに届いているので、V の押し/離しだけを送り直せば Ctrl+V になる。

    handler の戻り値は keyboard の規約で、True=通す / False=止める。
      止める … V の down で、Ctrl が押され・Shift/Alt/Win が押されておらず、送り直しの V
               でなく、貼るものがあるとき。止めた down に対応する up と、押しっぱなしの
               オートリピートの down も止める(1回の押下で1回だけ進む)
      通す   … それ以外すべて(Ctrl 無しの V・Ctrl+Shift+V・貼るもの無し・送り直しの V・例外)

    can_paste() は「いま貼る項目があるか」(フックスレッドから呼ばれる。ごく軽く)。
    mods() は (Ctrl, Shift, Alt, Win) の押下状態(テストで差し替える)。"""

    paste_requested = Signal()

    def __init__(self, can_paste, parent=None, keyboard_module=None, clock=time.monotonic,
                 mods=None, queue_limit=0, on_event=None, may_intercept=None):
        """queue_limit / on_event は Rapture FIFO だけが使うオプション(既定のままなら従来の挙動)。
        queue_limit > 0 なら、処理中に来た Ctrl+V を捨てずに最大 queue_limit 件まで順番待ちにする
        (押しっぱなしのオートリピートは積まない)。on_event(kind, **fields) は診断ログ用で、
        フックスレッドから呼ばれる(例外は握りつぶす)。
        may_intercept() も Rapture FIFO だけが使う任意引数。Ctrl+V のたびにフックスレッドから呼ばれ、
        False を返したら**横取りせず通す**(前面が付箋・本体自身のとき。既定 None は常に横取り)。
        ごく軽く答えること。例外は「横取りする」側(従来どおり)に倒す。"""
        super().__init__(parent)
        self._may_intercept = may_intercept
        self._queue_limit = max(0, int(queue_limit or 0))
        self._on_event = on_event
        self._pending = 0
        self._last_down_at = None
        self._repeat_logged = False
        self._can_paste = can_paste
        self._clock = clock
        self._kb = keyboard_module
        self._mods = mods or self._lib_modifier_state
        self._lock = threading.Lock()
        self._remover = None
        self._wanted = False  # install() されている(張り直しで消えたら復旧する)
        self._busy_since = None  # 貼り付け処理中(メインスレッドの返事待ち)
        self._inject_until = 0.0  # 送り直しの V の down を1回通す期限
        self._inject_up = False  # 送り直しの V の up を通す
        self._blocked_down = False  # 止めた down があり、up がまだ来ていない
        self._blocked_at = 0.0

    # keyboard は import に時間がかかり、無い環境(テスト)もあるので、使うときまで遅らせる。
    def _keyboard(self):
        if self._kb is None:
            import keyboard
            self._kb = keyboard
        return self._kb

    def _lib_modifier_state(self) -> tuple:
        """(Ctrl, Shift, Alt, Win)。フックの中では **keyboard が持つ押下状態**を読む。

        GetAsyncKeyState は低レベルフックの中では、直前のキー(同じ SendInput の束の中の
        Ctrl の押し)をまだ反映していないことがある。実測(2026-12-04)で、V の down の
        フックから見て Ctrl は「押されていない」と答えた。keyboard は V のフックを呼ぶ前に
        自分の押下状態(_pressed_events)を更新するので、こちらなら食い違わない。
        読めなければ全部 False(= Ctrl が無いので V は通す側に倒れる)。"""
        try:
            kb = self._keyboard()
            with kb._pressed_events_lock:
                names = [str(getattr(e, "name", "") or "").lower() for e in list(kb._pressed_events.values())]
            has = lambda word: any(word in n for n in names)  # noqa: E731
            return (has("ctrl"), has("shift"), has("alt"), has("windows"))
        except Exception:  # noqa: BLE001
            return (False, False, False, False)

    @property
    def installed(self) -> bool:
        return self._wanted

    def install(self) -> bool:
        """フックを登録する。登録できたら True。"""
        with self._lock:
            self._wanted = True
            return self._register_locked()

    def uninstall(self) -> None:
        """フックを外す。外したあとは V にも Ctrl+V にも一切触れない。"""
        with self._lock:
            self._wanted = False
            self._busy_since = None
            self._inject_until = 0.0
            self._inject_up = False
            self._blocked_down = False
            self._pending = 0
            remover, self._remover = self._remover, None
        if remover is not None:
            try:
                remover()
            except Exception as e:  # noqa: BLE001  既に unhook_all で消えていても良い
                print(f"[tray-tools] V フックの解除: {e}", file=sys.stderr)

    def _register_locked(self) -> bool:
        if self._remover is not None:
            return True
        # hotkeys._rebind と同じ手当て: 登録は keyboard の初期化(COM でキー名を引く)に
        # 入ることがあり、その最中に GC が comtypes を片付けにくると落ちる。数ミリ秒止める。
        gc.disable()
        try:
            self._remover = self._keyboard().hook_key(HOTKEY_KEY, self._handler, suppress=True)
            return True
        except Exception as e:  # noqa: BLE001
            print(f"[tray-tools] V フックを登録できません: {e}", file=sys.stderr)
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
            self._blocked_down = False
            self._register_locked()

    # ---- フックスレッドで呼ばれる ----
    def _handler(self, event) -> bool:
        """True なら通す。False なら止める。例外は必ず飲み込んで **True(通す)** を返す
        (ここで落とすとフックスレッドが止まり、キーボード全体が効かなくなる)。"""
        try:
            is_up = getattr(event, "event_type", "down") == "up"
            now = self._clock()
            with self._lock:
                if is_up:
                    if self._inject_up:
                        self._inject_up = False
                        return True  # 送り直した V の up
                    if self._blocked_down:
                        self._blocked_down = False
                        return False  # 止めた down の up も止める
                    return True
                # ---- down ----
                if self._inject_until and now < self._inject_until:
                    # 送り直した V が戻ってきた。1回だけ通す。
                    self._inject_until = 0.0
                    self._inject_up = True
                    return True
                self._inject_until = 0.0
                ctrl, shift, alt, win = self._mods()
                if self._blocked_down:
                    # 止めている最中の down = オートリピート。Ctrl がまだ押され、直近なら止める。
                    # (up を取り逃がした古い印で V が効かなくなるのを避けて期限を設ける)
                    if ctrl and now - self._blocked_at < BUSY_TIMEOUT:
                        self._blocked_at = now
                        if not self._repeat_logged:
                            self._repeat_logged = True
                            self._event("drop", reason="repeat", gap_ms=self._gap_ms(now, update=False))
                        return False
                    self._blocked_down = False
                if not ctrl or shift or alt or win:
                    return True  # Ctrl+V ではない
                if self._may_intercept is not None and not self._safe_may_intercept():
                    self._event("pass_own_window")
                    return True  # 付箋・本体自身が前面: 貼り先ではないので V をそのまま通す
                gap = self._gap_ms(now)
                self._repeat_logged = False
                if self._busy_since is not None:
                    if now - self._busy_since < BUSY_TIMEOUT:
                        self._blocked_down = True  # 処理中の連打(オートリピートではない: up を挟んでいる)
                        self._blocked_at = now
                        if self._queue_limit > 0 and self._pending < self._queue_limit:
                            self._pending += 1  # 捨てずに順番待ちへ
                            self._event("queued", pending=self._pending, gap_ms=gap)
                        else:
                            self._event("drop", reason="full" if self._queue_limit > 0 else "busy",
                                        gap_ms=gap)
                        return False
                    self._busy_since = None  # 返事が無いまま長すぎる。横取りを解く
                    self._pending = 0
                if not self._can_paste():
                    return True  # 貼るものが無い: 普通の Ctrl+V
                self._busy_since = now
                self._blocked_down = True
                self._blocked_at = now
                self._event("request", gap_ms=gap)
            self.paste_requested.emit()
            return False
        except Exception as e:  # noqa: BLE001
            print(f"[tray-tools] V フックで例外: {e}", file=sys.stderr)
            return True

    def _safe_may_intercept(self) -> bool:
        try:
            return bool(self._may_intercept())
        except Exception:  # noqa: BLE001  判定できなければ従来どおり横取りする
            return True

    def _gap_ms(self, now, update=True) -> int:
        """直前の Ctrl+V の down からの間隔(ms)。診断ログ用。ロックの中で呼ぶ。"""
        last = self._last_down_at
        if update:
            self._last_down_at = now
        return -1 if last is None else int(round((now - last) * 1000))

    def _event(self, kind, **fields) -> None:
        if self._on_event is None:
            return
        try:
            self._on_event(kind, **fields)
        except Exception:  # noqa: BLE001  ログの失敗でキー入力を止めない
            pass

    # ---- メインスレッドから呼ぶ ----
    def take_pending(self) -> bool:
        """順番待ちが1件あれば取り出して True(Rapture FIFO 用)。"""
        with self._lock:
            if self._pending > 0:
                self._pending -= 1
                return True
            return False

    def clear_pending(self) -> int:
        """順番待ちを全部捨てる。捨てた件数を返す。"""
        with self._lock:
            n, self._pending = self._pending, 0
            return n

    @property
    def pending(self) -> int:
        return self._pending

    def touch_busy(self) -> None:
        """処理が続いている(順番待ちを続けて処理する)。処理中の期限(BUSY_TIMEOUT)を延ばす。"""
        with self._lock:
            if self._busy_since is not None:
                self._busy_since = self._clock()

    def begin_injection(self) -> None:
        """これから V(か Ctrl+V)を送り直す。戻ってくる V を1回だけ通す印を立てる。"""
        with self._lock:
            self._inject_until = self._clock() + INJECT_TIMEOUT

    def cancel_injection(self) -> None:
        """送れなかった(印だけ立っていても、利用者の本物の V を誤って通さない)。"""
        with self._lock:
            self._inject_until = 0.0
            self._inject_up = False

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
