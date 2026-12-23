# editor/view_parts.py
# 本文のまわりに出す小さな部品: ルーラー(桁の目盛り)と、見出しバー
# (カーソルのある所が、どの見出しの中かを上に出す)。
from PySide6.QtCore import QPointF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPolygonF
from PySide6.QtWidgets import QHBoxLayout, QLabel, QToolButton, QWidget


class Ruler(QWidget):
    """本文の上の目盛り。10桁ごとに数字、カーソルの桁に印を出す。"""

    def __init__(self, edit):
        super().__init__(edit)
        self._edit = edit

    def height_hint(self):
        return self._edit.fontMetrics().height() + 4

    def paintEvent(self, _event):  # noqa: N802  Qt の上書き
        edit = self._edit
        scheme = edit.color_scheme()
        painter = QPainter(self)
        painter.fillRect(self.rect(),
                         QColor(scheme["line_number_background"]))
        painter.setPen(QColor(scheme["line_number_foreground"]))
        half = edit._rect_half()
        if half <= 0:
            return
        left = edit.viewport().x() - self.x()
        origin = (left + edit.contentOffset().x()
                  + edit.document().documentMargin())
        font = QFont(edit.font())
        font.setPointSizeF(max(6.0, edit.font().pointSizeF() * 0.75))
        painter.setFont(font)
        height = self.height()
        painter.setClipRect(left, 0, self.width() - left, height)
        first = max(0, int((left - origin) / half))
        for column in range(first, int((self.width() - origin) / half) + 1):
            x = round(origin + column * half)
            size = (height * 0.55 if column % 10 == 0
                    else height * 0.35 if column % 5 == 0 else height * 0.2)
            painter.drawLine(x, round(height - size), x, height)
            if column % 10 == 0:
                painter.drawText(x + 2, round(height * 0.62), str(column))
        x = left + edit.cursorRect().x()
        painter.setBrush(QColor(scheme["current_line"]))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawPolygon(QPolygonF([
            QPointF(x - 4, height - 7), QPointF(x + 4, height - 7),
            QPointF(x, height - 1)]))


class HeadingBar(QWidget):
    """「章 › 節 › 項」のように、今いる見出しを出す。押すとそこへ飛ぶ。"""

    jump_requested = Signal(int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._layout = QHBoxLayout(self)
        self._layout.setContentsMargins(8, 1, 8, 1)
        self._layout.setSpacing(2)
        self._entries = []
        self._shown = None
        self.set_line(0)

    def set_entries(self, entries, line):
        """見出しの並び(outline.OutlineEntry)を差し替える。"""
        self._entries = list(entries)
        self._shown = None
        self.set_line(line)

    def trail(self, line):
        """その行を含む見出しを、浅い順に並べたもの。"""
        path = []
        for entry in self._entries:
            if entry.line > line:
                break
            while path and path[-1].level >= entry.level:
                path.pop()
            path.append(entry)
        return path

    def set_line(self, line):
        path = self.trail(line)
        key = [(entry.line, entry.text) for entry in path]
        if key == self._shown:
            return
        self._shown = key
        while self._layout.count():
            widget = self._layout.takeAt(0).widget()
            if widget is not None:
                widget.hide()
                widget.deleteLater()
        if not path:
            self._layout.addWidget(QLabel("（見出しの外）"))
        for index, entry in enumerate(path):
            if index:
                self._layout.addWidget(QLabel("›"))
            title = entry.text.strip()
            button = QToolButton()
            button.setAutoRaise(True)
            button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            button.setText(title if len(title) <= 30 else title[:29] + "…")
            button.setToolTip(f"{title}（{entry.line + 1} 行目）")
            button.clicked.connect(
                lambda _checked=False, n=entry.line:
                self.jump_requested.emit(n))
            self._layout.addWidget(button)
        self._layout.addStretch(1)
