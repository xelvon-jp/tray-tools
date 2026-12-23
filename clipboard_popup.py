# clipboard_popup.py
# クリップボード履歴の小窓(Win+V や秀丸の履歴メニューのように、手元に小さく出す)。
#
#   ↑↓ で選び Enter で貼る。1〜9 でも貼れる。打てばそのまま絞り込み。
#   右側には「変換して貼る」の一覧がいつも見えている。→ (か Tab)で右へ、← で左へ移る。
#   右にいる間は、下に変換した結果の見本が出る。マウスなら右の項目を直接押してもよい。
#
# 大きい窓(clipboard_history_window.py)と同じ controller を使い、中身と貼り付けは全部そちらへ
# 任せる。ほかの窓を触ると閉じる。大きい窓は Ctrl+O で開ける(削除のまとめ・自動保存の設定など)。
import ctypes
from ctypes import wintypes

from PySide6.QtCore import QEvent, QPoint, QRect, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (
    QColor, QCursor, QFont, QFontMetrics, QGuiApplication, QPainter, QPen, QPixmap,
)
from PySide6.QtWidgets import (
    QFrame, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem,
    QStyle, QStyledItemDelegate, QVBoxLayout, QWidget,
)

import clipboard_history as ch
import clipboard_transform as ct
from clipboard_history_window import PALETTES, build_style, format_time, resolve_theme

LIST_WIDTH = 400
SIDE_WIDTH = 290
WIDTH = LIST_WIDTH + SIDE_WIDTH
HEIGHT = 530
MAX_ROWS = 100          # 小窓で並べる件数の上限(それより古いものは検索か大きい窓で)
TEXT_ROW = 50
IMAGE_ROW = 70
TRANSFORM_ROW = 29
PREVIEW_LINES = 5

HINT_LIST = "↑↓ 選ぶ　Enter 貼る　1〜9 番号　Shift+Enter 文字だけ　→ 右の「変換して貼る」へ　Ctrl+O 大きい窓"
HINT_TRANSFORM = "↑↓ 選ぶ　Enter 変換して貼る　1〜9 番号　Ctrl+Enter 載せるだけ　← 左の履歴へ"


def caret_position():
    """前面の窓の文字カーソルの位置(画面の物理座標)。分からなければ None。

    窓を出す前に呼ぶ。昔ながらの部品のアプリだけが答える(ブラウザなどは答えない)。"""
    class GuiThreadInfo(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("flags", wintypes.DWORD)] + [
            (n, wintypes.HWND) for n in ("active", "focus", "capture", "menu", "move", "caret")
        ] + [("rect", wintypes.RECT)]
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.GetGUIThreadInfo.argtypes = [wintypes.DWORD, ctypes.POINTER(GuiThreadInfo)]
        user32.GetGUIThreadInfo.restype = wintypes.BOOL
        user32.ClientToScreen.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
        user32.ClientToScreen.restype = wintypes.BOOL
        info = GuiThreadInfo()
        info.cbSize = ctypes.sizeof(info)
        if not user32.GetGUIThreadInfo(0, ctypes.byref(info)) or not info.caret:
            return None
        if info.rect.bottom <= info.rect.top:
            return None
        point = wintypes.POINT(info.rect.left, info.rect.bottom)
        if not user32.ClientToScreen(info.caret, ctypes.byref(point)):
            return None
        return point.x, point.y
    except (AttributeError, OSError):
        return None


def to_logical(x: int, y: int) -> QPoint:
    """物理座標を Qt の論理座標へ(モニタごとの倍率に合わせる)。"""
    for screen in QGuiApplication.screens():
        geo, dpr = screen.geometry(), screen.devicePixelRatio()
        rect = QRect(geo.x(), geo.y(), round(geo.width() * dpr), round(geo.height() * dpr))
        if rect.contains(x, y):
            return QPoint(round(geo.x() + (x - geo.x()) / dpr), round(geo.y() + (y - geo.y()) / dpr))
    return QCursor.pos()


def place(anchor: QPoint, size: QSize, area: QRect, gap: int = 6) -> QPoint:
    """anchor の下に出す。下に入らなければ上へ。画面の外へは出さない。"""
    x = min(max(anchor.x(), area.left() + gap), area.right() - size.width() - gap)
    y = anchor.y() + gap
    if y + size.height() > area.bottom():
        above = anchor.y() - size.height() - gap - 20
        y = above if above >= area.top() else area.bottom() - size.height() - gap
    y = min(y, area.bottom() - size.height() - gap)
    return QPoint(x, max(area.top() + gap, y))


def two_lines(text: str) -> tuple:
    """一覧に出す先頭の2行(空行は飛ばし、空白は畳む)と、残りの行数。"""
    lines = []
    rest = 0
    for line in text.split("\n", 400):
        body = " ".join(line.split())
        if not body:
            continue
        if len(lines) < 2:
            lines.append(body[:200])
        else:
            rest += 1
    return lines or ["(空白のみ)"], rest


class _Delegate(QStyledItemDelegate):
    def __init__(self, popup):
        super().__init__(popup)
        self.popup = popup

    def _active(self) -> bool:
        """この一覧の側に、いまキー操作があるか。"""
        return not self.popup.in_transform()

    def _base(self, painter, option):
        p = self.popup.palette_
        rect = option.rect.adjusted(6, 1, -6, -1)
        painter.setRenderHint(QPainter.Antialiasing)
        selected = bool(option.state & QStyle.State_Selected)
        if selected or option.state & QStyle.State_MouseOver:
            painter.setPen(Qt.NoPen)
            # 操作していない側の選択は、枠だけを薄く残す(いまどちらにいるかを見分ける)
            painter.setBrush(QColor(p["select"] if selected and self._active() else p["hover"]))
            painter.drawRoundedRect(rect, 7, 7)
        return p, rect

    def _key(self, painter, p, rect, text):
        """番号のキーの絵。"""
        box = QRectF(rect.left() + 8, rect.top() + (rect.height() - 20) / 2, 20, 20)
        if text:
            painter.setPen(QPen(QColor(p["divider"]), 1))
            painter.setBrush(QColor(p["button"]))
            painter.drawRoundedRect(box, 5, 5)
            painter.setPen(QColor(p["sub"]))
            painter.setFont(self.popup.font_small)
            painter.drawText(box, Qt.AlignCenter, text)
        return rect.left() + 38


class _EntryDelegate(_Delegate):
    def sizeHint(self, option, index):
        entry = self.popup.entry_at(index.row())
        if entry is not None and entry.kind == ch.KIND_IMAGE:
            return QSize(10, IMAGE_ROW)
        return QSize(10, TEXT_ROW)

    def paint(self, painter, option, index):
        entry = self.popup.entry_at(index.row())
        if entry is None:
            return
        painter.save()
        p, rect = self._base(painter, option)
        row = index.row()
        left = self._key(painter, p, rect, str(row + 1) if row < 9 else "")
        small = QFontMetrics(self.popup.font_small)
        meta = format_time(entry.time)
        right = rect.right() - 10
        painter.setFont(self.popup.font_small)
        if entry.pinned:
            painter.setPen(QColor(p["pin"]))
            painter.drawText(QRect(right - 14, rect.top() + 5, 14, 16), Qt.AlignCenter, "★")
        painter.setPen(QColor(p["faint"]))
        width = small.horizontalAdvance(meta)
        painter.drawText(QRect(right - width - (18 if entry.pinned else 0), rect.top() + 5, width, 16),
                         Qt.AlignVCenter, meta)
        text_right = right - width - (28 if entry.pinned else 10)
        metrics = QFontMetrics(self.popup.font_body)
        if entry.kind == ch.KIND_IMAGE:
            pixmap = self.popup.thumb(entry)
            box = QRect(left, rect.top() + 6, 150, rect.height() - 12)
            if not pixmap.isNull():
                size = pixmap.size().scaled(box.size(), Qt.KeepAspectRatio)
                painter.setRenderHint(QPainter.SmoothPixmapTransform)
                painter.drawPixmap(QRect(box.topLeft(), size), pixmap)
                left += size.width() + 12
            painter.setPen(QColor(p["sub"]))
            painter.drawText(QRect(left, rect.top(), text_right - left, rect.height()),
                             Qt.AlignVCenter, f"{entry.width}×{entry.height}")
        else:
            lines, rest = self.popup.lines(entry)
            painter.setFont(self.popup.font_body)
            painter.setPen(QColor(p["text"]))
            one = len(lines) == 1
            box = QRect(left, rect.top() + (0 if one else 4), text_right - left,
                        rect.height() if one else 20)
            painter.drawText(box, Qt.AlignVCenter,
                             metrics.elidedText(lines[0], Qt.ElideRight, box.width()))
            if not one:
                note = f"ほか{rest}行" if rest else ""
                painter.setFont(self.popup.font_small)
                note_w = small.horizontalAdvance(note)
                painter.setPen(QColor(p["faint"]))
                line2 = QRect(left, rect.top() + 25, right - left, 18)
                painter.drawText(line2, Qt.AlignRight | Qt.AlignVCenter, note)
                painter.setPen(QColor(p["sub"]))
                painter.drawText(line2, Qt.AlignVCenter, small.elidedText(
                    lines[1], Qt.ElideRight, line2.width() - note_w - 10))
        painter.restore()


class _TransformDelegate(_Delegate):
    def _active(self) -> bool:
        return self.popup.in_transform()

    def sizeHint(self, option, index):
        return QSize(10, TRANSFORM_ROW)

    def paint(self, painter, option, index):
        painter.save()
        p, rect = self._base(painter, option)
        row = index.row()
        _key, title, note, _f, _n = ct.TRANSFORMS[row]
        usable, active = self.popup.can_transform(), self._active()
        # 番号は、右にいる間だけ右の項目に効く(左にいるときは履歴の番号)ので、そのときだけ出す
        left = self._key(painter, p, rect, str(row + 1) if row < 9 and active else "")
        if not active:
            left -= 24
        painter.setFont(self.popup.font_body)
        painter.setPen(QColor(p["text"] if active else p["sub"] if usable else p["faint"]))
        painter.drawText(rect.adjusted(left - rect.left(), 0, -10, 0), Qt.AlignVCenter, title)
        painter.setFont(self.popup.font_small)
        painter.setPen(QColor(p["faint"]))
        painter.drawText(rect.adjusted(0, 0, -10, 0), Qt.AlignVCenter | Qt.AlignRight, note)
        painter.restore()


class ClipboardPopup(QWidget):
    closed = Signal()

    def __init__(self, controller, theme: str = None, anchor: QPoint = None):
        super().__init__(None, Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint)
        self.setWindowTitle("クリップボード履歴")
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.controller = controller
        theme = theme or resolve_theme(controller.config.get("theme", "auto"))
        self.palette_ = PALETTES[theme]
        self.font_body = QFont("Yu Gothic UI", 10)
        self.font_small = QFont("Yu Gothic UI", 8)
        self._entries = []
        self._lines = {}
        self._thumbs = {}
        self._was_active = False
        self._closed_emitted = False
        self._anchor = anchor
        self._side = False          # 右(変換)の側にいるか

        card = QFrame(self)
        card.setObjectName("card")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(card)
        box = QVBoxLayout(card)
        box.setContentsMargins(0, 8, 0, 8)
        box.setSpacing(6)

        self.search = QLineEdit(card)
        self.search.setObjectName("search")
        self.search.setPlaceholderText("打つと絞り込み")
        self.search.setFont(self.font_body)
        self.list = self._make_list(_EntryDelegate(self))
        columns = QHBoxLayout()
        columns.setSpacing(0)
        box.addLayout(columns, 1)
        left = QVBoxLayout()
        left.setSpacing(6)
        head = QVBoxLayout()
        head.setContentsMargins(8, 0, 8, 0)
        head.addWidget(self.search)
        left.addLayout(head)
        left.addWidget(self.list, 1)
        columns.addLayout(left, 1)
        side = QFrame(card)
        side.setObjectName("side")
        side.setFixedWidth(SIDE_WIDTH)
        columns.addWidget(side)
        inner = QVBoxLayout(side)
        inner.setContentsMargins(0, 0, 0, 0)
        inner.setSpacing(4)
        self.title = QLabel(side)
        self.title.setFont(self.font_body)
        self.title.setContentsMargins(12, 0, 8, 0)
        self.title.setFixedHeight(self.search.sizeHint().height())
        inner.addWidget(self.title)
        self.transforms = self._make_list(_TransformDelegate(self))
        for _ in ct.TRANSFORMS:
            self.transforms.addItem(QListWidgetItem())
        inner.addWidget(self.transforms, 1)
        self.preview_title = QLabel(side)
        self.preview_title.setObjectName("hint")
        self.preview_title.setFont(self.font_small)
        self.preview_title.setContentsMargins(12, 0, 8, 0)
        inner.addWidget(self.preview_title)
        self.preview = QLabel(side)
        self.preview.setObjectName("previewText")
        self.preview.setTextFormat(Qt.PlainText)
        self.preview.setAlignment(Qt.AlignTop | Qt.AlignLeft)
        self.preview.setFont(self.font_small)
        self.preview.setFixedHeight(
            QFontMetrics(self.font_small).lineSpacing() * (PREVIEW_LINES + 1) + 16)
        wrap = QVBoxLayout()
        wrap.setContentsMargins(8, 0, 8, 0)
        wrap.addWidget(self.preview)
        inner.addLayout(wrap)

        self.empty = QLabel("まだ何もありません", self.list)
        self.empty.setObjectName("sub")
        self.empty.setAlignment(Qt.AlignCenter)
        self.hint = QLabel(HINT_LIST, card)
        self.hint.setObjectName("hint")
        self.hint.setFont(self.font_small)
        self.hint.setAlignment(Qt.AlignCenter)
        box.addWidget(self.hint)

        p = self.palette_
        self.setStyleSheet(build_style(theme) + f"""
            #card {{ border-radius: 10px; }}
            #side {{ border: none; border-left: 1px solid {p['divider']}; background: transparent; }}
            #previewText {{ background: {p['preview']}; border: 1px solid {p['divider']};
                            border-radius: 7px; padding: 6px 8px; color: {p['sub']}; }}""")
        self.resize(WIDTH, HEIGHT)

        self.search.textChanged.connect(lambda _t: self.refresh(reset=True))
        self.search.installEventFilter(self)
        self.list.itemClicked.connect(lambda _i: self._pick())
        self.transforms.itemClicked.connect(lambda _i: self._pick_transform())
        self.transforms.currentRowChanged.connect(lambda _r: self._show_preview())
        self.list.currentRowChanged.connect(lambda _r: self._show_side())
        controller.history_changed.connect(self.refresh)
        self.refresh(reset=True)

    def _make_list(self, delegate):
        widget = QListWidget()
        widget.setItemDelegate(delegate)
        widget.setMouseTracking(True)
        widget.setFocusPolicy(Qt.NoFocus)      # 打鍵はいつも検索欄が受ける
        widget.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        widget.setVerticalScrollMode(QListWidget.ScrollPerPixel)
        return widget

    # ---------------- 中身 ----------------
    def entry_at(self, row: int):
        return self._entries[row] if 0 <= row < len(self._entries) else None

    def lines(self, entry):
        if entry.id not in self._lines:
            self._lines[entry.id] = two_lines(entry.text)
        return self._lines[entry.id]

    def thumb(self, entry):
        pixmap = self._thumbs.get(entry.id)
        if pixmap is None:
            pixmap = QPixmap()
            pixmap.loadFromData(entry.thumb or entry.image)
            self._thumbs[entry.id] = pixmap
        return pixmap

    def refresh(self, reset: bool = False) -> None:
        kept = self.entry_at(self.list.currentRow())
        row = max(0, self.list.currentRow())
        self._entries = self.controller.history.entries(self.search.text())[:MAX_ROWS]
        self.list.clear()
        for _ in self._entries:
            self.list.addItem(QListWidgetItem())
        if self._entries:
            ids = [e.id for e in self._entries]
            if reset or kept is None:
                row = 0
            elif kept.id in ids:
                row = ids.index(kept.id)
            self.list.setCurrentRow(min(row, len(ids) - 1))
        self.empty.setText("見つかりません" if self.search.text() else "まだ何もありません")
        self.empty.setVisible(not self._entries)
        if self._side and not self.can_transform():
            self.close_transforms()
        self._show_side()

    # ---------------- 変換 ----------------
    def in_transform(self) -> bool:
        return self._side

    def can_transform(self) -> bool:
        entry = self.entry_at(self.list.currentRow())
        return entry is not None and entry.kind == ch.KIND_TEXT

    def open_transforms(self) -> bool:
        if not self.can_transform():
            return False
        self._side = True
        self.setFocus()
        self.transforms.setCurrentRow(0)
        self._show_side()
        return True

    def close_transforms(self) -> None:
        self._side = False
        self.transforms.setCurrentRow(-1)
        self.search.setFocus()
        self._show_side()

    def _show_side(self) -> None:
        """右側の見出し・見本・下の案内を、いまいる側に合わせる。"""
        self.title.setText("変換して貼る" if self._side else
                           "→ 変換して貼る" if self.can_transform() else "変換して貼る（文字だけ）")
        self.hint.setText(HINT_TRANSFORM if self._side else HINT_LIST)
        self._show_preview()
        self.list.viewport().update()
        self.transforms.viewport().update()

    def _show_preview(self) -> None:
        entry = self.entry_at(self.list.currentRow())
        row = self.transforms.currentRow()
        metrics = QFontMetrics(self.font_small)
        width = SIDE_WIDTH - 40
        if not self._side or entry is None or row < 0:
            self.preview_title.setText("いまの文字")
            lines = []
            if self.can_transform():
                lines = ct.normalize(entry.text[:4000]).split("\n")
            shown = [metrics.elidedText(line, Qt.ElideRight, width) for line in lines[:PREVIEW_LINES]]
            self.preview.setText("\n".join(shown + (["…"] if len(lines) > PREVIEW_LINES else [])))
            return
        self.preview_title.setText("変換した結果")
        # 見本は先頭だけでよいので、長い本文は頭だけを変換する
        text, newline = ct.transform(ct.TRANSFORMS[row][0], entry.text[:4000])
        lines = text.split("\n")
        mark = "" if ct.TRANSFORMS[row][0] not in ("crlf", "lf") else (
            " ↵" if newline == "\n" else " CR↵")
        shown = [metrics.elidedText(line + mark, Qt.ElideRight, width) for line in lines[:PREVIEW_LINES]]
        if len(lines) > PREVIEW_LINES:
            shown.append("…")
        self.preview.setText("\n".join(shown))

    # ---------------- 貼る ----------------
    def _pick(self, row: int = None, paste: bool = True, plain: bool = False) -> bool:
        entry = self.entry_at(self.list.currentRow() if row is None else row)
        if entry is None:
            return False
        if plain and entry.kind == ch.KIND_TEXT:
            return self.controller.pick_text(ct.normalize(entry.text), "\r\n", paste)
        return self.controller.pick(entry.id, paste)

    def _pick_transform(self, row: int = None, paste: bool = True) -> bool:
        entry = self.entry_at(self.list.currentRow())
        row = self.transforms.currentRow() if row is None else row
        if entry is None or not 0 <= row < len(ct.TRANSFORMS):
            return False
        text, newline = ct.transform(ct.TRANSFORMS[row][0], entry.text)
        return self.controller.pick_text(text, newline, paste)

    # ---------------- キー ----------------
    def _step(self, widget, delta: int) -> None:
        count = widget.count()
        if count:
            widget.setCurrentRow(min(count - 1, max(0, widget.currentRow() + delta)))

    def handle_key(self, event) -> bool:
        key, mods = event.key(), event.modifiers()
        ctrl, shift = bool(mods & Qt.ControlModifier), bool(mods & Qt.ShiftModifier)
        inside = self.in_transform()
        widget = self.transforms if inside else self.list
        steps = {Qt.Key_Up: -1, Qt.Key_Down: 1, Qt.Key_PageUp: -7, Qt.Key_PageDown: 7}
        if key in steps:
            self._step(widget, steps[key])
        elif key == Qt.Key_Escape:
            self.close()
        elif key in (Qt.Key_Return, Qt.Key_Enter):
            if inside:
                self._pick_transform(paste=not ctrl)
            else:
                self._pick(paste=not ctrl, plain=shift)
        elif Qt.Key_1 <= key <= Qt.Key_9 and not ctrl and (inside or not self.search.text()):
            row = key - Qt.Key_1
            self._pick_transform(row) if inside else self._pick(row)
        elif inside and key in (Qt.Key_Left, Qt.Key_Backspace, Qt.Key_Backtab):
            self.close_transforms()
        elif not inside and (key == Qt.Key_Tab or (
                key == Qt.Key_Right and self.search.cursorPosition() == len(self.search.text()))):
            self.open_transforms()
        elif not inside and ctrl and key == Qt.Key_P:
            entry = self.entry_at(self.list.currentRow())
            if entry is not None:
                self.controller.toggle_pin(entry.id)
        elif ctrl and key == Qt.Key_O:
            controller = self.controller
            self.close()
            QTimer.singleShot(0, controller.show_window)
        elif (not inside and key == Qt.Key_Delete
              and self.search.cursorPosition() == len(self.search.text())):
            entry = self.entry_at(self.list.currentRow())
            if entry is not None:
                self.controller.delete(entry.id)
        else:
            return False
        return True

    def eventFilter(self, obj, event):
        if obj is self.search and event.type() == QEvent.KeyPress and self.handle_key(event):
            return True
        return super().eventFilter(obj, event)

    def keyPressEvent(self, event):
        if not self.handle_key(event):
            super().keyPressEvent(event)

    def focusNextPrevChild(self, _next):    # Tab は変換の一覧を開くのに使う
        return False

    # ---------------- 窓 ----------------
    def focus_search(self) -> None:
        if self.in_transform():
            self.close_transforms()
        self.search.setFocus()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        anchor = self._anchor or QCursor.pos()
        screen = QGuiApplication.screenAt(anchor) or QGuiApplication.primaryScreen()
        if screen is not None:
            self.move(place(anchor, self.size(), screen.availableGeometry()))
        self.raise_()
        self.activateWindow()
        self.search.setFocus()
        QTimer.singleShot(0, self._ensure_foreground)

    def _ensure_foreground(self) -> None:
        """ホットキーから開くとフォーカスが来ないことがある(大きい窓と同じ対処)。"""
        import clipboard_history_window
        clipboard_history_window.ClipboardHistoryWindow._ensure_foreground(self)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.empty.setGeometry(0, 0, LIST_WIDTH, 120)

    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        if event.type() == QEvent.ActivationChange:
            if self.isActiveWindow():
                self._was_active = True
            elif self._was_active:
                QTimer.singleShot(0, self.close)    # ほかの窓を触ったら消える(Win+V と同じ)

    def closeEvent(self, event) -> None:
        super().closeEvent(event)
        if not self._closed_emitted:
            self._closed_emitted = True
            self.closed.emit()
