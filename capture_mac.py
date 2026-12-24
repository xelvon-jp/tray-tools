# capture_mac.py
# Rapture(範囲選択・付箋)の Mac 用の部品。
#   grab / overlay_screens … 画面の撮影と、範囲選択で覆う画面
#   setup_app              … アプリ全体の下ごしらえ(Dock に出さない・字・実 Control とホイールの読み替え)
#   float_window           … 全画面アプリの上・すべての Space に窓を出す
import os
import subprocess

import objc
from AppKit import NSApp, NSApplicationActivationPolicyAccessory
from PySide6.QtCore import QEvent, QObject, QPoint, QRect, Qt
from PySide6.QtGui import (
    QCursor, QFont, QGuiApplication, QImage, QKeyEvent, QMouseEvent, QPainter, QWheelEvent,
)
from PySide6.QtWidgets import QApplication, QWidget

LEVEL_OVERLAY = 1000   # NSScreenSaverWindowLevel。メニューバーと Dock も覆う
LEVEL_STICKY = 3       # NSFloatingWindowLevel


# ---------------------------------------------------------------
# 撮影
# ---------------------------------------------------------------
def overlay_screens() -> list:
    """範囲選択で覆う画面。Mac の窓は既定では画面をまたげないので、カーソルのある1枚だけにする。"""
    screen = QGuiApplication.screenAt(QCursor.pos()) or QGuiApplication.primaryScreen()
    return [screen] if screen is not None else []


def overlay_geometry() -> QRect:
    geometry = QRect()
    for screen in overlay_screens():
        geometry = geometry.united(screen.geometry())
    return geometry


def grab(rect_global: QRect) -> QImage:
    """Qt の論理座標の矩形を撮る。複数の画面にかかっていれば、それぞれを撮ってつなぐ。"""
    center = QGuiApplication.screenAt(rect_global.center()) or QGuiApplication.primaryScreen()
    dpr = center.devicePixelRatio() or 1.0
    result = QImage(max(1, round(rect_global.width() * dpr)),
                    max(1, round(rect_global.height() * dpr)), QImage.Format_RGB32)
    result.setDevicePixelRatio(dpr)
    result.fill(Qt.black)
    painter = QPainter(result)
    for screen in QGuiApplication.screens():
        part = screen.geometry().intersected(rect_global)
        if part.isEmpty():
            continue
        local = part.topLeft() - screen.geometry().topLeft()
        pixmap = screen.grabWindow(0, local.x(), local.y(), part.width(), part.height())
        if not pixmap.isNull():
            painter.drawPixmap(QRect(part.topLeft() - rect_global.topLeft(), part.size()), pixmap)
    painter.end()
    return result


def grab_bgra(left: int, top: int, width: int, height: int):
    """縦長キャプチャ用。呼ぶ側は「論理座標×画面の倍率」で渡してくるので、割り戻して撮る。"""
    import rapture_long
    dpr = max((s.devicePixelRatio() for s in QGuiApplication.screens()), default=1.0) or 1.0
    rect = QRect(round(left / dpr), round(top / dpr), round(width / dpr), round(height / dpr))
    image = grab(rect)
    if (image.width(), image.height()) != (width, height):
        image = image.scaled(width, height)
    return rapture_long.image_to_array(image)


# ---------------------------------------------------------------
# 窓
# ---------------------------------------------------------------
def float_window(widget, level: int) -> None:
    """showFullScreen() は Mac では別の Space に移ってしまうので使わず、窓の高さを上げて出す。"""
    if QGuiApplication.platformName() != "cocoa":
        return
    window = objc.objc_object(c_void_p=int(widget.winId())).window()
    if window is None:
        return
    window.setLevel_(level)
    window.setHidesOnDeactivate_(False)
    # canJoinAllSpaces | fullScreenAuxiliary
    window.setCollectionBehavior_((1 << 0) | (1 << 8))


def activate() -> None:
    if QGuiApplication.platformName() == "cocoa":
        NSApp.activateIgnoringOtherApps_(True)


def open_path(path) -> None:
    subprocess.Popen(["/usr/bin/open", os.fspath(path)])


def reveal(path) -> None:
    subprocess.Popen(["/usr/bin/open", "-R", os.fspath(path)])


# ---------------------------------------------------------------
# 入力の読み替え
# ---------------------------------------------------------------
class _InputFilter(QObject):
    """実 Control(Qt では Meta)を Ctrl として扱い、トラックパッドの細かいホイールを1目盛りにまとめる。

    Qt は Mac で Ctrl と Cmd を入れ替えるので、Cmd は何もしなくても Ctrl として届く。
    トラックパッドは1回のなぞりで数十回のホイールが来るため、そのままでは付箋の透明度や
    ズームが一気に端まで動く。マウスの1目盛り(120)たまるごとに1回だけ通す。"""

    NOTCH = 120

    def __init__(self, parent=None):
        super().__init__(parent)
        self._rest = 0

    @staticmethod
    def _fold(mods):
        if mods & Qt.MetaModifier:
            return (mods & ~Qt.MetaModifier) | Qt.ControlModifier
        return mods

    def eventFilter(self, obj, event):
        if not isinstance(obj, QWidget):
            return False
        kind = event.type()
        if kind == QEvent.Polish and obj.isWindow() and obj.windowType() == Qt.Tool:
            # 通知やカウントダウンは Qt.Tool。Mac では既定だと、アプリが前面でない間は隠れてしまう
            obj.setAttribute(Qt.WA_MacAlwaysShowToolWindow)
            return False
        if kind in (QEvent.KeyPress, QEvent.KeyRelease):
            key = Qt.Key_Control if event.key() == Qt.Key_Meta else event.key()
            mods = self._fold(event.modifiers())
            if key == event.key() and mods == event.modifiers():
                return False
            QApplication.sendEvent(obj, QKeyEvent(kind, key, mods, event.text(), event.isAutoRepeat()))
            return True
        if kind in (QEvent.MouseButtonPress, QEvent.MouseMove, QEvent.MouseButtonRelease,
                    QEvent.MouseButtonDblClick):
            mods = self._fold(event.modifiers())
            if mods == event.modifiers():
                return False
            QApplication.sendEvent(obj, QMouseEvent(
                kind, event.position(), event.scenePosition(), event.globalPosition(),
                event.button(), event.buttons(), mods))
            return True
        if kind == QEvent.Wheel:
            return self._wheel(obj, event)
        return False

    def _wheel(self, obj, event):
        mods = self._fold(event.modifiers())
        delta = event.angleDelta()
        fine = not event.pixelDelta().isNull() and abs(delta.y()) < self.NOTCH
        if not fine and mods == event.modifiers():
            return False
        y = delta.y()
        if fine:
            if event.phase() == Qt.ScrollBegin or (self._rest and (self._rest > 0) != (y > 0)):
                self._rest = 0
            self._rest += y
            notches = int(self._rest / self.NOTCH)
            if notches == 0:
                return True
            self._rest -= notches * self.NOTCH
            y = notches * self.NOTCH
        QApplication.sendEvent(obj, QWheelEvent(
            event.position(), event.globalPosition(), QPoint(), QPoint(delta.x(), y),
            event.buttons(), mods, Qt.NoScrollPhase, event.inverted()))
        return True


_filter = None


def setup_app(app) -> None:
    """QApplication を作った直後に1回呼ぶ(常駐・付箋の両方)。"""
    global _filter
    for family in ("Meiryo", "Yu Gothic UI"):
        QFont.insertSubstitution(family, "Hiragino Sans")
    if QGuiApplication.platformName() == "cocoa":
        # 付箋は1枚ごとに別プロセスなので、これが無いと付箋の数だけ Dock にアイコンが並ぶ
        NSApp.setActivationPolicy_(NSApplicationActivationPolicyAccessory)
    if _filter is None:
        _filter = _InputFilter(app)
        app.installEventFilter(_filter)
