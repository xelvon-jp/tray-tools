# rapture_long.py
# 縦長キャプチャの画面側。撮る範囲を囲む枠・つながり具合を見せるパネル・撮り続ける進行役。
# つなぐ計算は rapture_stitch.py(Qt を使わない)、始める入口と結果の受け取りは capture_window.py。
#
# 【動き】付箋を隠し、同じ場所を短い間隔で撮り続けて、縦のずれを追いかける。止まるのを待たないので、
# 使う人は普段どおりスクロールするだけでよい。枠もパネルもフォーカスを奪わない(チャットの入力欄などを
# 使っている最中でも、そちらのキーボード操作がそのまま続けられる)。
#
# 【写り込み】枠とパネルは SetWindowDisplayAffinity で「撮影に写らない窓」にする。範囲の上に重なっても
# 写らない。それが使えない環境では、範囲の外にだけ描く(パネルは範囲の外に置けなければ端に寄せる)。
import ctypes
import math
import sys
import time

import cv2
import numpy as np
from PySide6.QtCore import QObject, QPointF, QRect, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QGuiApplication, QImage, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QAbstractButton, QWidget

import capture_grab
import rapture_stitch as stitch

ACTIVE_MS = 25            # 動いている間に撮る間隔
IDLE_MS = 90              # 止まっている間に撮る間隔
IDLE_AFTER_S = 0.8        # これだけ動きがなければ間隔を広げる
SETTLE_S = 0.25           # これだけ止まったら「1つ戻す」で戻る地点にする
WARN_AFTER_S = 0.35       # つながらない状態がこれだけ続いたら知らせる(描き途中の一瞬では騒がない)
DISCARD_CONFIRM_MS = 3000
NOTICE_S = 2.5            # 次の1枚に入った知らせを、これだけの間は消さない
ANIMATION_MS = 16

WDA_EXCLUDEFROMCAPTURE = 0x11
FONT = "Yu Gothic UI"

TRACKING, WARNING, FINISHED = "tracking", "warning", "finished"


def exclude_from_capture(widget) -> bool:
    """この窓を、画面の撮影に写らないようにする。できたら True(Windows 10 2004 以降)。"""
    if sys.platform != "win32" or QGuiApplication.platformName() != "windows":
        return False
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.SetWindowDisplayAffinity.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        user32.SetWindowDisplayAffinity.restype = ctypes.c_int
        return bool(user32.SetWindowDisplayAffinity(int(widget.winId()), WDA_EXCLUDEFROMCAPTURE))
    except (OSError, AttributeError):
        return False


def image_to_array(image: QImage) -> np.ndarray:
    """QImage → BGRA の配列(写し)。透明度は使わないので 255 に揃える。"""
    image = image.convertToFormat(QImage.Format_RGB32)
    height, width = image.height(), image.width()
    raw = np.frombuffer(image.constBits(), np.uint8, image.sizeInBytes())
    array = raw.reshape(height, image.bytesPerLine())[:, :width * 4].reshape(height, width, 4).copy()
    array[..., 3] = 255
    return array


def array_to_image(array: np.ndarray, dpr: float = 1.0) -> QImage:
    array = np.ascontiguousarray(array)
    height, width = array.shape[:2]
    image = QImage(array.data, width, height, width * 4, QImage.Format_RGB32).copy()
    image.setDevicePixelRatio(dpr)
    return image


class _Theme:
    def __init__(self, dark: bool):
        def pick(light, night):
            return QColor(night if dark else light)
        self.card = pick("#ffffff", "#202124")
        self.border = QColor(255, 255, 255, 28) if dark else QColor(0, 0, 0, 26)
        self.well = pick("#f1f3f6", "#16171a")
        self.text = pick("#1b1d21", "#f2f3f5")
        self.sub = pick("#626873", "#a3a8b2")
        self.button = pick("#eef0f3", "#303237")
        self.button_hover = pick("#e2e5ea", "#3d4046")
        self.accent = pick("#2563eb", "#4c8dff")
        self.accent_hover = pick("#1d4fc4", "#6aa0ff")
        self.accent_text = pick("#ffffff", "#0b1220")
        self.warn = pick("#c2680a", "#ffb84d")


def current_theme() -> _Theme:
    return _Theme(QGuiApplication.styleHints().colorScheme() == Qt.ColorScheme.Dark)


def mix(a: QColor, b: QColor, t: float) -> QColor:
    return QColor(*(round(x + (y - x) * t) for x, y in zip(a.getRgb(), b.getRgb())))


def font(size: float, bold: bool = False) -> QFont:
    result = QFont(FONT)
    result.setPixelSize(round(size))
    if bold:
        result.setWeight(QFont.DemiBold)
    return result


def approach(value: float, target: float, seconds: float, speed: float = 14.0) -> float:
    """value を target へなめらかに寄せる(経過時間で決まるので、コマ落ちしても速さは変わらない)。"""
    if abs(target - value) < 0.4:
        return target
    return value + (target - value) * (1.0 - math.exp(-speed * seconds))


# ---------------------------------------------------------------
# 撮る範囲を囲む枠
# ---------------------------------------------------------------
class FrameOverlay(QWidget):
    """範囲の外側を囲む枠と、範囲の上端に出す短い案内。マウスもキーも素通りする。"""

    PAD = 10

    def __init__(self, region: QRectF):
        super().__init__()
        self.setWindowFlags(Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool
                            | Qt.WindowTransparentForInput | Qt.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self._theme = current_theme()
        outer = region.adjusted(-self.PAD, -self.PAD, self.PAD, self.PAD).toAlignedRect()
        self.setGeometry(outer)
        self._inner = region.translated(-QPointF(outer.topLeft()))
        self.hidden_from_capture = exclude_from_capture(self)
        self._color = QColor(self._theme.accent)
        self._warn = 0.0          # 0=追いかけている 1=つながらない(色をなめらかに移す)
        self._hint = ""
        self._hint_alpha = 0.0
        self._hint_wanted = False
        self._pulse = 0.0

    def set_state(self, state: str, hint: str = ""):
        self._state_warn = state == WARNING
        if hint:
            self._hint = hint
        self._hint_wanted = bool(hint)

    _state_warn = False

    def pulse(self):
        self._pulse = 1.0

    def advance(self, seconds: float):
        before = (self._warn, self._hint_alpha, self._pulse)
        target = 1.0 if self._state_warn else 0.0
        step = seconds * 6
        self._warn += max(-step, min(step, target - self._warn))
        wanted = 1.0 if self._hint_wanted else 0.0
        self._hint_alpha += max(-step, min(step, wanted - self._hint_alpha))
        self._pulse = max(0.0, self._pulse - seconds * 3)
        if before != (self._warn, self._hint_alpha, self._pulse):
            self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        color = mix(self._theme.accent, self._theme.warn, self._warn)
        # 範囲の中には1画素も描かない(写らない設定が効かない環境でも、枠は写り込まない)
        outside = QPainterPath()
        outside.setFillRule(Qt.OddEvenFill)
        outside.addRect(QRectF(self.rect()))
        outside.addRect(QRectF(self._inner))
        painter.setClipPath(outside)
        glow = QColor(color)
        for width, alpha in ((9, 22), (6, 38)):
            glow.setAlpha(int(alpha * (1 + self._pulse * 1.4)))
            painter.setPen(QPen(glow, width))
            painter.drawRoundedRect(self._inner.adjusted(-2, -2, 2, 2), 5, 5)
        painter.setPen(QPen(QColor(255, 255, 255, 150), 4))
        painter.drawRect(self._inner.adjusted(-1.5, -1.5, 1.5, 1.5))
        painter.setPen(QPen(color, 2))
        painter.drawRect(self._inner.adjusted(-1.5, -1.5, 1.5, 1.5))
        # 四隅を太くして、どこからどこまでが範囲かを読み取りやすくする
        r = self._inner.adjusted(-3, -3, 3, 3)
        arm = min(26.0, r.width() / 4, r.height() / 4)
        painter.setPen(QPen(color, 5, Qt.SolidLine, Qt.FlatCap, Qt.MiterJoin))
        for x, y, dx, dy in ((r.left(), r.top(), 1, 1), (r.right(), r.top(), -1, 1),
                             (r.left(), r.bottom(), 1, -1), (r.right(), r.bottom(), -1, -1)):
            painter.drawPolyline([QPointF(x + dx * arm, y), QPointF(x, y), QPointF(x, y + dy * arm)])
        painter.setClipping(False)
        if self._hint_alpha > 0.01 and self.hidden_from_capture and self._hint:
            self._draw_hint(painter)

    def _draw_hint(self, painter):
        painter.setFont(font(14, True))
        metrics = QFontMetricsF(painter.font())
        room = self._inner.width() - 24
        text = metrics.elidedText(self._hint, Qt.ElideRight, room - 36)
        width = metrics.horizontalAdvance(text) + 36
        rect = QRectF(self._inner.center().x() - width / 2, self._inner.top() + 14, width, 36)
        painter.setOpacity(self._hint_alpha)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(0, 0, 0, 40))
        painter.drawRoundedRect(rect.adjusted(-1, 1, 1, 3), 19, 19)
        painter.setBrush(mix(QColor(22, 26, 34, 240), QColor(150, 78, 4, 245), self._warn))
        painter.drawRoundedRect(rect, 18, 18)
        painter.setPen(QColor(255, 255, 255))
        painter.drawText(rect, Qt.AlignCenter, text)


# ---------------------------------------------------------------
# パネル
# ---------------------------------------------------------------
class _Button(QAbstractButton):
    def __init__(self, parent, text: str, primary: bool = False, note: str = ""):
        super().__init__(parent)
        self.setText(text)
        self.setFocusPolicy(Qt.NoFocus)
        self.setCursor(Qt.PointingHandCursor)
        self.primary = primary
        self.note = note
        self.warn = False
        self._hover = 0.0

    def advance(self, seconds: float):
        target = 1.0 if self.underMouse() and self.isEnabled() else 0.0
        if self._hover != target:
            step = seconds * 8
            self._hover += max(-step, min(step, target - self._hover))
            self.update()

    def paintEvent(self, event):
        theme = self.parentWidget().theme
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        if self.primary:
            fill, text = mix(theme.accent, theme.accent_hover, self._hover), theme.accent_text
        else:
            fill, text = mix(theme.button, theme.button_hover, self._hover), theme.text
            if self.warn:
                text = theme.warn
        if not self.isEnabled():
            painter.setOpacity(0.45)
        rect = QRectF(self.rect())
        if self.isDown():
            rect.adjust(1, 1, -1, -1)
        painter.setPen(Qt.NoPen)
        painter.setBrush(fill)
        painter.drawRoundedRect(rect, 9, 9)
        painter.setPen(text)
        painter.setFont(font(15 if self.primary else 13, self.primary))
        if not self.note:
            painter.drawText(rect, Qt.AlignCenter, self.text())
            return
        gap = 10
        main = QFontMetricsF(painter.font()).horizontalAdvance(self.text())
        small = font(11)
        total = main + gap + QFontMetricsF(small).horizontalAdvance(self.note)
        x = rect.center().x() - total / 2
        painter.drawText(QRectF(x, rect.top(), main + 2, rect.height()), Qt.AlignVCenter, self.text())
        painter.setFont(small)
        text = QColor(text)
        text.setAlpha(200)
        painter.setPen(text)
        painter.drawText(QRectF(x + main + gap, rect.top(), total, rect.height()), Qt.AlignVCenter, self.note)


class Panel(QWidget):
    """つながり具合を見せる小さなパネル。大きいほうは今つないでいる所、右の細い帯は全体。"""

    done = Signal()
    undo = Signal()
    cancel = Signal()
    restart = Signal()
    split = Signal()

    SHADOW = 16
    WIDTH = 304
    MARGIN = 16
    MAP_WIDTH = 46

    def __init__(self, hotkey: str = "", preview_height: int = 280):
        super().__init__()
        self.setWindowFlags(Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool
                            | Qt.WindowDoesNotAcceptFocus | Qt.NoDropShadowWindowHint)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setWindowTitle("縦長キャプチャ")
        self.theme = current_theme()
        self.stitcher = None
        self.dpr = 1.0
        self.view_pos = 0          # 今の画面の位置(ページの行)
        self.direction = 1
        self.state = TRACKING
        self.message = ""
        self.parts = 0             # 区切って撮り終えた枚数
        self._center = None        # プレビューの真ん中の行(なめらかに動かした値)
        self._shown_pos = 0.0
        self._shown_rows = 0.0
        self._glow = 0.0
        self._clock = 0.0
        self._map = None
        self._map_key = None
        self._map_time = 0.0
        self._drag = None

        s, m, w = self.SHADOW, self.MARGIN, self.WIDTH
        self._card = QRectF(s, s, w, 0)
        self._well = QRectF(s + m, s + 48, w - m * 2 - self.MAP_WIDTH - 8, preview_height)
        self._map_rect = QRectF(self._well.right() + 8, self._well.top(), self.MAP_WIDTH, preview_height)
        y = self._well.bottom() + 12
        self._stats = QRectF(s + m, y, w - m * 2, 30)
        self._message = QRectF(s + m, y + 32, w - m * 2, 38)
        y = self._message.bottom() + 10
        self.done_button = _Button(self, "完了", True, hotkey)
        self.done_button.setGeometry(s + m, int(y), w - m * 2, 42)
        self.split_button = _Button(self, "ここから次の1枚")
        self.split_button.setGeometry(s + m, int(y) + 50, w - m * 2, 34)
        self.split_button.setEnabled(False)
        half = (w - m * 2 - 8) // 2
        self.undo_button = _Button(self, "1つ戻す")
        self.undo_button.setGeometry(s + m, int(y) + 92, half, 34)
        self.cancel_button = _Button(self, "中止")
        self.cancel_button.setGeometry(s + m + half + 8, int(y) + 92, half, 34)
        self._card.setHeight(y + 126 + m - s)
        self.resize(w + s * 2, int(self._card.bottom()) + s)
        self.done_button.clicked.connect(self.done)
        self.split_button.clicked.connect(self.split)
        self.undo_button.clicked.connect(self._undo_clicked)
        self.cancel_button.clicked.connect(self._cancel_clicked)
        self._can_restart = False
        self._confirm_timer = QTimer(self)
        self._confirm_timer.setSingleShot(True)
        self._confirm_timer.timeout.connect(self._cancel_reset)
        self.hidden_from_capture = exclude_from_capture(self)

    # --- ボタン ---
    def set_restartable(self, value: bool):
        """まだ1枚目だけのとき、見失ったら「ここから撮る」に変える。"""
        if value != self._can_restart:
            self._can_restart = value
            self.undo_button.setText("ここから撮る" if value else "1つ戻す")
            self.undo_button.update()

    def _undo_clicked(self):
        (self.restart if self._can_restart else self.undo).emit()

    def _cancel_clicked(self):
        # 長く撮ったあとの押し間違いで全部消えないよう、伸びているときだけ一度聞き返す
        if self.stitcher is not None and (self.stitcher.grown or self.parts) and not self._confirm_timer.isActive():
            self.cancel_button.setText(f"{self.parts + 1}枚とも破棄？" if self.parts else "破棄する？")
            self.cancel_button.warn = True
            self.cancel_button.update()
            self._confirm_timer.start(DISCARD_CONFIRM_MS)
            return
        self.cancel.emit()

    def _cancel_reset(self):
        self.cancel_button.setText("中止")
        self.cancel_button.warn = False
        self.cancel_button.update()

    # --- 状態 ---
    def set_message(self, state: str, message: str):
        if (state, message) != (self.state, self.message):
            self.state, self.message = state, message
            self.split_button.warn = state == WARNING
            self.split_button.update()
            self.update()

    def grew(self):
        self._glow = 1.0

    def advance(self, seconds: float):
        self._clock += seconds
        for button in (self.done_button, self.split_button, self.undo_button, self.cancel_button):
            button.advance(seconds)
        self.update(QRectF(self._card.left(), self._card.top(), self._card.width(), 44).toRect())
        if self.stitcher is None:
            return
        height = self.stitcher.height
        window = self._window_rows()
        # 進む側の端が見えるように置く。画面1枚分より小さければ真ん中に。
        top, bottom = self.view_pos + self.stitcher.top, self.view_pos + height - self.stitcher.bottom
        if window >= bottom - top:
            target = (top + bottom) / 2
        else:
            target = bottom - window * 0.42 if self.direction > 0 else top + window * 0.42
        low, high = self.stitcher.low, self.stitcher.low + self.stitcher.rows
        target = max(low + window / 2, min(high - window / 2, target)) if window < high - low \
            else (low + high) / 2
        before = (self._center, self._shown_pos, self._shown_rows, self._glow)
        if self._center is None:
            self._center, self._shown_pos = target, float(self.view_pos)
            self._shown_rows = float(self.stitcher.rows)
        self._center = approach(self._center, target, seconds)
        self._shown_pos = approach(self._shown_pos, self.view_pos, seconds, 20)
        self._shown_rows = approach(self._shown_rows, self.stitcher.rows, seconds)
        self._glow = max(0.0, self._glow - seconds * 1.6)
        if before != (self._center, self._shown_pos, self._shown_rows, self._glow):
            self.update()

    def refresh(self):
        self._map_key = None
        self.update()

    # --- 描画 ---
    def _scale(self) -> float:
        """プレビューの縮小率(元の画素→論理px)。広い範囲でも、文字の見当がつく大きさを保つ。"""
        fit = self._well.width() / self.stitcher.width
        return max(fit, 0.3 / self.dpr)

    def _window_rows(self) -> float:
        return self._well.height() / self._scale()

    def paintEvent(self, event):
        theme = self.theme
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setRenderHint(QPainter.SmoothPixmapTransform)
        painter.setPen(Qt.NoPen)
        for i in range(self.SHADOW, 0, -2):
            painter.setBrush(QColor(0, 0, 0, 4 + (self.SHADOW - i) // 3))
            painter.drawRoundedRect(self._card.adjusted(-i, -i + 4, i, i), 14 + i, 14 + i)
        painter.setBrush(theme.card)
        painter.setPen(QPen(theme.border, 1))
        painter.drawRoundedRect(self._card.adjusted(0.5, 0.5, -0.5, -0.5), 14, 14)
        self._draw_header(painter)
        if self.stitcher is None:
            return
        self._draw_preview(painter)
        self._draw_map(painter)
        self._draw_texts(painter)

    def _draw_header(self, painter):
        color = self.theme.warn if self.state == WARNING else self.theme.accent
        center = QPointF(self._card.left() + self.MARGIN + 6, self._card.top() + 25)
        wave = (self._clock * 0.75) % 1.0
        ring = QColor(color)
        ring.setAlphaF((1 - wave) * 0.4)
        painter.setPen(Qt.NoPen)
        painter.setBrush(ring)
        painter.drawEllipse(center, 4 + wave * 7, 4 + wave * 7)
        painter.setBrush(color)
        painter.drawEllipse(center, 4, 4)
        painter.setPen(self.theme.text)
        painter.setFont(font(14, True))
        painter.drawText(QRectF(center.x() + 16, self._card.top() + 8, 200, 34), Qt.AlignVCenter, "縦長キャプチャ")

    def _draw_preview(self, painter):
        well, theme = self._well, self.theme
        painter.save()
        clip = QPainterPath()
        clip.addRoundedRect(well, 8, 8)
        painter.setPen(Qt.NoPen)
        painter.setBrush(theme.well)
        painter.drawPath(clip)
        painter.setClipPath(clip)
        scale, low, rows = self._scale(), self.stitcher.low, self.stitcher.rows
        window = self._window_rows()
        center = self._center if self._center is not None else low + rows / 2
        top = center - window / 2
        y0, y1 = max(low, math.floor(top)), min(low + rows, math.ceil(top + window))
        # 横にはみ出すときは左端から。文章は左から始まることが多く、つなぎ目の具合が分かりやすい
        cols = min(self.stitcher.width, math.ceil(well.width() / scale))
        if y1 > y0:
            piece = self.stitcher.view(y0 - low, y1 - low)[:, :cols]
            screen = self.devicePixelRatioF() or 1.0
            size = (max(1, round(cols * scale * screen)), max(1, round((y1 - y0) * scale * screen)))
            image = array_to_image(cv2.resize(piece, size, interpolation=cv2.INTER_AREA))
            left = well.left() + max(0.0, (well.width() - cols * scale) / 2)
            painter.drawImage(QRectF(left, well.top() + (y0 - top) * scale, cols * scale, (y1 - y0) * scale), image)
        if self._glow > 0:
            edge = low + rows if self.direction > 0 else low
            y = well.top() + (edge - top) * scale
            y = max(well.top() + 1, min(well.bottom() - 1, y))
            color = QColor(theme.accent)
            for reach, alpha in ((14, 40), (6, 90), (2, 255)):
                color.setAlpha(int(alpha * self._glow))
                painter.setBrush(color)
                painter.setPen(Qt.NoPen)
                painter.drawRect(QRectF(well.left(), y - reach / 2, well.width(), reach))
        painter.restore()
        painter.setBrush(Qt.NoBrush)
        painter.setPen(QPen(theme.border, 1))
        painter.drawRoundedRect(well.adjusted(0.5, 0.5, -0.5, -0.5), 8, 8)

    def _map_image(self, width: float, height: float):
        """全体の縮小。長い絵を毎回縮めると重いので、伸びている間は間を空けて作り直す。"""
        key = (self.stitcher.low, self.stitcher.high)
        now = time.monotonic()
        if self._map is None or (key != self._map_key and now - self._map_time > 0.12):
            screen = self.devicePixelRatioF() or 1.0
            size = (max(1, round(width * screen)), max(1, round(height * screen)))
            small = np.ascontiguousarray(self.stitcher.view(
                0, self.stitcher.rows, max(1, self.stitcher.rows // (size[1] * 4)),
                max(1, self.stitcher.width // (size[0] * 4))))
            self._map = array_to_image(cv2.resize(small, size, interpolation=cv2.INTER_AREA))
            self._map_key, self._map_time = key, now
        return self._map

    def _draw_map(self, painter):
        area, theme = self._map_rect, self.theme
        rows = max(1.0, self._shown_rows or self.stitcher.rows)
        scale = min(area.width() / self.stitcher.width, area.height() / rows)
        width, height = max(6.0, self.stitcher.width * scale), rows * scale
        page = QRectF(area.center().x() - width / 2, area.top(), width, height)
        painter.setPen(Qt.NoPen)
        painter.setBrush(theme.well)
        painter.drawRoundedRect(area, 8, 8)
        painter.drawImage(page, self._map_image(width, height))
        y = page.top() + (self._shown_pos - self.stitcher.low) * scale
        here = QRectF(area.left() + 1, y, area.width() - 2, max(6.0, self.stitcher.height * scale))
        here = here.intersected(area.adjusted(1, 1, -1, -1))
        color = QColor(theme.warn if self.state == WARNING else theme.accent)
        painter.setPen(QPen(color, 2))
        color.setAlpha(45)
        painter.setBrush(color)
        painter.drawRoundedRect(here.adjusted(1, 1, -1, -1), 3, 3)

    def _draw_texts(self, painter):
        theme, box = self.theme, self._stats
        number = f"{self.stitcher.rows:,}"
        painter.setPen(theme.text)
        painter.setFont(font(22, True))
        width = QFontMetricsF(painter.font()).horizontalAdvance(number)
        painter.drawText(box, Qt.AlignLeft | Qt.AlignVCenter, number)
        painter.setPen(theme.sub)
        painter.setFont(font(12))
        painter.drawText(box.adjusted(width + 6, 5, 0, 0), Qt.AlignLeft | Qt.AlignVCenter, "px")
        screens = f"{self.stitcher.rows / self.stitcher.height:.1f} 画面分"
        if self.parts:
            screens = f"{self.parts + 1}枚目 ・ {screens}"
        painter.drawText(box.adjusted(0, 5, 0, 0), Qt.AlignRight | Qt.AlignVCenter, screens)
        painter.setPen(theme.warn if self.state == WARNING else theme.sub)
        painter.setFont(font(12.5))
        painter.drawText(self._message, Qt.AlignLeft | Qt.AlignTop | Qt.TextWordWrap, self.message)

    # --- 動かす ---
    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self._drag = event.globalPosition().toPoint() - self.pos()

    def mouseMoveEvent(self, event):
        if self._drag is not None:
            self.move(event.globalPosition().toPoint() - self._drag)

    def mouseReleaseEvent(self, event):
        self._drag = None


def panel_position(region: QRect, size: QSize, area: QRect, gap: int = 6) -> tuple:
    """パネルの置き場所 (x, y, 範囲の外に置けたか)。右 → 左 → 範囲の内側の右下 の順。"""
    y = max(area.top(), min(region.top() - 8, area.bottom() + 1 - size.height()))
    right = region.right() + 1 + gap
    if right + size.width() <= area.right() + 1:
        return right, y, True
    left = region.left() - gap - size.width()
    if left >= area.left():
        return left, y, True
    x = min(region.right() + 1, area.right() + 1) - size.width() - 8
    y = min(region.bottom() + 1, area.bottom() + 1) - size.height() - 8
    return max(area.left(), x), max(area.top(), y), False


# ---------------------------------------------------------------
# 進行役
# ---------------------------------------------------------------
class LongCapture(QObject):
    """1回の縦長キャプチャ。finished は、できた画像の一覧(撮った順。伸びていなければ空)を渡す。

    長さの上限に来たとき(自動)と、「ここから次の1枚」を押したときは、そこまでを1枚として取っておき、
    今の画面を1枚目にして撮り続ける。"""

    finished = Signal(object)
    canceled = Signal()

    def __init__(self, base: QImage, positions: list, hotkey: str = "", max_rows: int = 30000,
                 grab=None, parent=None):
        """base: 1枚目。positions: 撮る場所の候補(論理座標の左上)。画面と合うものを選び、なければ先頭。"""
        super().__init__(parent)
        self.dpr = base.devicePixelRatio() or 1.0
        self._first = image_to_array(base)
        self._size = (base.width(), base.height())
        self._grab = grab or capture_grab.grab_bgra
        self._hotkey = hotkey
        self._max_rows = max_rows
        self.stitcher = stitch.Stitcher(self._first, max_rows)
        self.stitcher.mark()
        self._origin = self._choose(positions)
        self.region = QRectF(QPointF(self._origin), QPointF(
            self._origin.x() + self._size[0] / self.dpr, self._origin.y() + self._size[1] / self.dpr))
        self.frame = None
        self.panel = None
        self._active = False
        self._last_change = time.monotonic()
        self._marked = True
        self._trouble_since = None
        self._current = None
        self._undone = False
        self._parts = []           # 区切って撮り終えた絵
        self._fresh = False        # 今の1枚の最初の画面に、まだどこにも入っていない中身があるか
        self._state = stitch.SAME
        self._notice_until = 0.0
        self._timer = QTimer(self)
        self._timer.setTimerType(Qt.PreciseTimer)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._tick)
        self._animation = QTimer(self)
        self._animation.setTimerType(Qt.PreciseTimer)
        self._animation.timeout.connect(self._animate)
        self._animated = time.monotonic()

    def _shoot(self, origin=None):
        origin = origin or self._origin
        return self._grab(int(origin.x() * self.dpr), int(origin.y() * self.dpr), *self._size)

    def _choose(self, positions):
        """付箋を動かしてから始めても、1枚目を撮った場所を見つける。"""
        unique = list(dict.fromkeys((p.x(), p.y()) for p in positions))
        points = [type(positions[0])(*p) for p in unique]
        if len(points) > 1:
            for point in points:
                trial = stitch.Stitcher(self._first)
                if trial.feed(self._shoot(point)).state in (stitch.SAME, stitch.GREW):
                    return point
        return points[0]

    def start(self):
        self._active = True
        region = self.region.toAlignedRect()
        screen = QGuiApplication.screenAt(region.center()) or QGuiApplication.primaryScreen()
        area = screen.availableGeometry()
        self.frame = FrameOverlay(self.region)
        preview = max(120, min(280, area.height() - 312))
        self.panel = Panel(self._hotkey, preview)
        self.panel.stitcher = self.stitcher
        self.panel.dpr = self.dpr
        x, y, _ = panel_position(region, self.panel.size(), area)
        self.panel.move(x, y)
        self.panel.done.connect(self.finish)
        self.panel.cancel.connect(self.cancel)
        self.panel.undo.connect(self.undo)
        self.panel.restart.connect(self.restart)
        self.panel.split.connect(self.split)
        self._say(TRACKING, "ふだんどおりスクロールしてください。上へも下へも伸びます。", "スクロールすると、つながっていきます")
        self.panel.undo_button.setEnabled(False)
        self.frame.show()
        self.panel.show()
        self._animated = time.monotonic()
        self._animation.start(ANIMATION_MS)
        self._timer.start(ACTIVE_MS)

    @property
    def active(self) -> bool:
        return self._active

    # --- 撮り続ける ---
    def _tick(self):
        if not self._active:
            return
        try:
            self._step(self._shoot())
        except Exception as e:  # noqa: BLE001  1枚撮り損ねても、次で続ける(スロットの例外で落とさない)
            self._say(WARNING, f"画面を撮れませんでした（{type(e).__name__}）")
        if self._active:
            idle = time.monotonic() - self._last_change > IDLE_AFTER_S
            self._timer.start(IDLE_MS if idle else ACTIVE_MS)

    def _step(self, shot):
        now = time.monotonic()
        moved = self._current is None or not np.array_equal(shot, self._current)
        self._current = shot
        result = self.stitcher.feed(shot)
        self._state = result.state
        if moved:
            self._last_change = now
        if result.state in (stitch.GREW, stitch.MOVED):
            self._undone = False
            self._marked = False
            self._trouble_since = None
            self.panel.view_pos = self.stitcher.pos
            self.panel.direction = self.stitcher.direction
            self.panel.set_restartable(False)
            if result.state == stitch.GREW:
                self.panel.grew()
                self.frame.pulse()
                if now >= self._notice_until:
                    self._say(TRACKING, "つながっています。そのまま続けられます。")
            elif now >= self._notice_until:
                self._say(TRACKING, "撮影済みのところです。続きまで動かすと伸びます。")
        elif result.state == stitch.SAME:
            if self._trouble_since is not None:
                self._trouble_since = None
                self.panel.set_restartable(False)
                self._say(TRACKING, "つながりました。続けられます。")
            if not self._marked and now - self._last_change > SETTLE_S:
                self._marked = True
                self.stitcher.mark()
        elif result.state == stitch.FULL:
            self.split()           # この画面は前の1枚と重なっているので、途切れずに続けられる
        else:
            self._trouble(result.state, now)
        self.panel.undo_button.setEnabled(self.panel._can_restart or self.stitcher.can_undo)
        self.panel.split_button.setEnabled(self.stitcher.grown or bool(self._parts))

    def _trouble(self, state, now):
        if self._trouble_since is None:
            self._trouble_since = now
        if now - self._trouble_since < WARN_AFTER_S or self.stitcher.searching:
            return
        splittable = self.stitcher.grown or bool(self._parts)
        self.panel.set_restartable(not splittable)
        if state == stitch.AMBIGUOUS:
            text = "同じ模様が続いていて、つなぐ位置を決められません。文字や図が見えるところまで動かしてください。"
            if splittable:
                text = "同じ模様で位置が決まりません。動かすか、「ここから次の1枚」で続けられます。"
            self._say(WARNING, text, "同じ模様が続いています")
            return
        arrow, side = ("↑", "上") if self.stitcher.direction > 0 else ("↓", "下")
        text = "つながりません。撮れた所まで戻すか、「ここから次の1枚」で続けられます。"
        if not splittable:
            text = "1枚目とつながりません。戻すか、「ここから撮る」で始め直せます。"
        self._say(WARNING, text, f"{arrow} 少し{side}へ戻してください")

    def _say(self, state, message, hint=""):
        self.panel.set_message(state, message)
        self.frame.set_state(state, hint)

    def _animate(self):
        now = time.monotonic()
        seconds, self._animated = min(0.1, now - self._animated), now
        self.frame.advance(seconds)
        self.panel.advance(seconds)

    # --- ボタン ---
    def undo(self):
        if self._active and self.stitcher.undo():
            self._trouble_since = None
            self._marked = True
            self.panel.view_pos = self.stitcher.pos
            self.panel.refresh()
            self._say(TRACKING, "ひとつ前に止まったところまで戻しました。")
            self.panel.undo_button.setEnabled(self.stitcher.can_undo)

    def restart(self):
        """今の画面を1枚目にして始め直す。"""
        if not self._active:
            return
        self._begin_from(self._shoot())
        self._fresh = True
        self._say(TRACKING, "ここを1枚目にしました。スクロールしてください。", "ここから始めます")

    def _begin_from(self, shot):
        direction = self.stitcher.direction
        self._first = shot
        self.stitcher = self.panel.stitcher = stitch.Stitcher(shot, self._max_rows)
        self.stitcher.direction = direction
        self.stitcher.mark()
        self._marked = True
        self._trouble_since = None
        self.panel.view_pos = 0
        self.panel._center = None
        self.panel.refresh()
        self.panel.set_restartable(False)
        self.panel.undo_button.setEnabled(False)

    def _keep_part(self):
        """今の1枚を取っておく。前の1枚に全部入っている画面だけなら、何もしない。"""
        if self.stitcher.grown or self._fresh:
            self._parts.append(array_to_image(self.stitcher.compose(), self.dpr))

    def split(self):
        """ここまでを1枚にして、今の画面から次の1枚を撮り続ける。"""
        if not self._active or not (self.stitcher.grown or self._parts):
            return
        shot = self._current if self._current is not None else self._shoot()
        self._keep_part()
        # つながっている間に区切ったなら、今の画面は前の1枚に入っている
        self._fresh = self._state in (stitch.LOST, stitch.AMBIGUOUS, stitch.FULL)
        full = self._state == stitch.FULL
        self._state = stitch.SAME
        self._begin_from(shot)
        self.panel.parts = len(self._parts)
        self._notice_until = time.monotonic() + NOTICE_S
        number = len(self._parts) + 1
        self._say(TRACKING, ("長くなったので、" if full else "") + f"{number}枚目に入りました。そのまま続けられます。",
                  f"ここから{number}枚目です")

    def finish(self):
        if not self._active:
            return
        self._keep_part()
        images, self._parts = self._parts, []
        self._close()
        self.finished.emit(images)

    def cancel(self):
        if self._active:
            self._close()
            self.canceled.emit()

    def _close(self):
        self._active = False
        self._timer.stop()
        self._animation.stop()
        for widget in (self.frame, self.panel):
            if widget is not None:
                widget.hide()
                widget.deleteLater()
