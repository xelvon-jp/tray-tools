# clipboard_history_window.py
# クリップボード履歴の窓。ホットキーで開き、検索ボックスにすぐ打てる。
#
#   上   … 検索ボックス(入力で即絞り込み)と FIFO の切り替えボタン
#   左   … 履歴の一覧(ピン留め → 新しい順。1行 = 番号・先頭行・文字数/種別・時刻)
#   右   … 選んだ項目のプレビュー(テキストは全文・画像は縮小表示)
#   下   … 「取り出しと同時に貼り付け」「自動保存」のチェック、操作ボタン、キーの早見
#
# 見た目は picker.py に合わせて枠なし・最前面・Tool 窓。ダーク/ライトの両方を持ち、既定は
# OS の設定に従う(設定 clipboard_history.theme で固定できる)。
#
# 窓は状態を持たず、履歴の中身と操作はすべて controller(clipboard_capture.py の
# ClipboardHistoryController)へ任せる。窓は controller の history_changed / fifo_changed を
# 受けて描き直すだけ。
#
# キー操作(検索ボックスにフォーカスがある状態で全部効く)
#   ↑ ↓ PageUp PageDown … 選択      Enter … 取り出し(「貼り付けも」がオンなら直前の窓へ貼る)
#   Ctrl+Enter … 載せるだけ          Esc … 閉じる      Ctrl+P … ピン留めの切替
#   Delete … 選択を削除(検索欄の末尾にカーソルがあるとき。文字の削除と取り合わない)
#   1〜9 … その番号を取り出し(**検索欄が空のときだけ**。何か打ち始めたら数字は検索に入る)
#   Alt+1〜9 … 検索欄の中身に関係なく、その番号を取り出し
import datetime

from PySide6.QtCore import QEvent, QRect, QSize, Qt, Signal
from PySide6.QtGui import (
    QBrush, QColor, QFont, QFontMetrics, QGuiApplication, QCursor, QPainter, QPixmap,
)
from PySide6.QtWidgets import (
    QCheckBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QPushButton,
    QStackedWidget,
    QStyledItemDelegate,
    QStyle,
    QVBoxLayout,
    QWidget,
)

import clipboard_history as ch

WINDOW_WIDTH = 920
WINDOW_HEIGHT = 560
LIST_WIDTH = 470
ROW_HEIGHT = 38
VERTICAL_OFFSET = -60
PREVIEW_CHAR_LIMIT = 30000
CLEAR_ARM_MS = 3000

PLACEHOLDER = "検索（入力で即絞り込み）"
HINT = ("↑↓ 選択　Enter 取り出し　Ctrl+Enter 載せるだけ　1〜9 番号で取り出し（検索が空のとき）　"
        "Ctrl+P 固定　Del 削除　Esc 閉じる")

# 色(ダーク/ライト)。QSS と delegate の両方がここを見る。
PALETTES = {
    "dark": {
        "window": "#1e1f24", "border": "#34363d", "text": "#ececef", "sub": "#9a9ca6",
        "faint": "#6f717b", "accent": "#4f8cff", "accent_text": "#ffffff",
        "select": "#2c4a86", "hover": "#292b32", "input": "#15161a",
        "preview": "#17181c", "divider": "#2e3037", "button": "#2a2c33",
        "button_hover": "#34373f", "danger": "#e5484d", "pin": "#f5b942",
    },
    "light": {
        "window": "#fbfbfc", "border": "#d9dbe0", "text": "#1f2024", "sub": "#6a6d77",
        "faint": "#9c9fa8", "accent": "#2563eb", "accent_text": "#ffffff",
        "select": "#d9e6ff", "hover": "#eef0f4", "input": "#ffffff",
        "preview": "#ffffff", "divider": "#e6e8ec", "button": "#eef0f4",
        "button_hover": "#e2e5eb", "danger": "#d92d33", "pin": "#d9922b",
    },
}


def resolve_theme(setting: str = "auto") -> str:
    """"auto" なら OS の配色(ダークモードか)で決める。判定できなければダーク
    (picker.py など既存の窓がダーク基調のため)。"""
    if setting in ("dark", "light"):
        return setting
    try:
        scheme = QGuiApplication.styleHints().colorScheme()
        if scheme == Qt.ColorScheme.Dark:
            return "dark"
        if scheme == Qt.ColorScheme.Light:
            return "light"
    except Exception:  # noqa: BLE001  古い Qt / 判定不能
        pass
    return "dark"


def build_style(theme: str) -> str:
    p = PALETTES[theme]
    return f"""
    #card {{ background-color: {p['window']}; border: 1px solid {p['border']}; border-radius: 14px; }}
    QLabel {{ color: {p['text']}; background: transparent; }}
    #sub {{ color: {p['sub']}; }}
    #hint {{ color: {p['faint']}; }}
    #metaLine {{ color: {p['sub']}; }}
    #search {{ background-color: {p['input']}; color: {p['text']}; border: 1px solid {p['border']};
              border-radius: 9px; padding: 7px 12px; selection-background-color: {p['accent']}; }}
    #search:focus {{ border: 1px solid {p['accent']}; }}
    QListWidget {{ background: transparent; border: none; outline: none; }}
    QListWidget::item {{ border: none; }}
    #previewBox {{ background-color: {p['preview']}; border: 1px solid {p['divider']}; border-radius: 10px; }}
    QPlainTextEdit {{ background: transparent; color: {p['text']}; border: none;
                      selection-background-color: {p['accent']}; padding: 6px; }}
    #imageLabel {{ background: transparent; }}
    QScrollBar:vertical {{ background: transparent; width: 10px; margin: 2px; }}
    QScrollBar::handle:vertical {{ background: {p['divider']}; border-radius: 4px; min-height: 28px; }}
    QScrollBar::handle:vertical:hover {{ background: {p['faint']}; }}
    QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
    QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background: transparent; }}
    QPushButton {{ background-color: {p['button']}; color: {p['text']}; border: none;
                   border-radius: 8px; padding: 6px 12px; }}
    QPushButton:hover {{ background-color: {p['button_hover']}; }}
    QPushButton:disabled {{ color: {p['faint']}; }}
    QPushButton:checked {{ background-color: {p['accent']}; color: {p['accent_text']}; }}
    #primary {{ background-color: {p['accent']}; color: {p['accent_text']}; }}
    #primary:hover {{ background-color: {p['accent']}; }}
    #danger[armed="true"] {{ background-color: {p['danger']}; color: #ffffff; }}
    QCheckBox {{ color: {p['text']}; spacing: 7px; background: transparent; }}
    QCheckBox::indicator {{ width: 15px; height: 15px; border-radius: 4px;
                            border: 1px solid {p['faint']}; background: {p['input']}; }}
    QCheckBox::indicator:checked {{ background: {p['accent']}; border: 1px solid {p['accent']}; }}
    #fifoBar {{ background-color: {p['hover']}; border-radius: 9px; }}
    #divider {{ background-color: {p['divider']}; }}
    """


def format_time(timestamp: float, now: datetime.datetime = None) -> str:
    """今日なら時刻だけ、それ以外は 月/日 時刻。"""
    try:
        moment = datetime.datetime.fromtimestamp(timestamp)
    except (OverflowError, OSError, ValueError):
        return ""
    now = now or datetime.datetime.now()
    if moment.date() == now.date():
        return moment.strftime("%H:%M")
    return moment.strftime("%m/%d %H:%M")


class _RowDelegate(QStyledItemDelegate):
    """一覧の1行を描く。番号 / (固定の印)/ 先頭行 or サムネ / 右に文字数・時刻。"""

    def __init__(self, window):
        super().__init__(window)
        self._w = window
        self._font = QFont("Meiryo", 10)
        self._small = QFont("Meiryo", 8)

    def sizeHint(self, option, index):
        return QSize(option.rect.width(), ROW_HEIGHT)

    def paint(self, painter, option, index):
        entry = self._w.entry_at(index.row())
        if entry is None:
            return
        p = PALETTES[self._w.theme]
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        rect = option.rect.adjusted(4, 2, -4, -2)
        selected = bool(option.state & QStyle.State_Selected)
        hovered = bool(option.state & QStyle.State_MouseOver)
        if selected:
            painter.setPen(Qt.NoPen)
            painter.setBrush(QBrush(QColor(p["select"])))
            painter.drawRoundedRect(rect, 8, 8)
        elif hovered:
            painter.setPen(Qt.NoPen)
            painter.setBrush(QBrush(QColor(p["hover"])))
            painter.drawRoundedRect(rect, 8, 8)

        # 番号
        painter.setFont(self._small)
        painter.setPen(QColor(p["sub"] if selected else p["faint"]))
        number_rect = QRect(rect.left() + 4, rect.top(), 26, rect.height())
        painter.drawText(number_rect, Qt.AlignVCenter | Qt.AlignRight, str(index.row() + 1))
        x = rect.left() + 38

        # 固定の印(小さな丸いタグ)
        if entry.pinned:
            tag = QRect(x, rect.center().y() - 8, 30, 16)
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(p["pin"]))
            painter.drawRoundedRect(tag, 8, 8)
            painter.setPen(QColor("#1b1b1b"))
            painter.drawText(tag, Qt.AlignCenter, "固定")
            x += 36

        # 右の説明(文字数/種別 + 時刻)
        meta = f"{entry.meta()}  {format_time(entry.time)}"
        painter.setFont(self._small)
        meta_metrics = QFontMetrics(self._small)
        meta_width = meta_metrics.horizontalAdvance(meta) + 6
        meta_rect = QRect(rect.right() - meta_width - 8, rect.top(), meta_width, rect.height())
        painter.setPen(QColor(p["sub"]))
        painter.drawText(meta_rect, Qt.AlignVCenter | Qt.AlignRight, meta)

        text_right = meta_rect.left() - 10
        # 画像はサムネ
        if entry.kind == ch.KIND_IMAGE:
            thumb = self._w.thumb_pixmap(entry)
            if thumb is not None and not thumb.isNull():
                scaled = thumb.scaled(44, rect.height() - 6, Qt.KeepAspectRatio, Qt.SmoothTransformation)
                painter.drawPixmap(x, rect.center().y() - scaled.height() // 2, scaled)
                x += scaled.width() + 8

        painter.setFont(self._font)
        painter.setPen(QColor(p["text"]))
        metrics = QFontMetrics(self._font)
        label = entry.title(200)
        elided = metrics.elidedText(label, Qt.ElideRight, max(20, text_right - x))
        painter.drawText(QRect(x, rect.top(), max(20, text_right - x), rect.height()),
                         Qt.AlignVCenter | Qt.AlignLeft, elided)
        painter.restore()


class ClipboardHistoryWindow(QWidget):
    """履歴の窓。closed は閉じられたときに1回だけ出る。"""

    closed = Signal()

    def __init__(self, controller, theme: str = None):
        super().__init__()
        self._c = controller
        self.theme = resolve_theme(theme or controller.config.get("theme", "auto"))
        self._rows = []
        self._thumbs = {}
        self._closed_emitted = False
        self._clear_armed = False
        self._preview_pixmap = None

        self.setWindowFlags(Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setWindowTitle("クリップボード履歴")
        self.resize(WINDOW_WIDTH, WINDOW_HEIGHT)
        self.setStyleSheet(build_style(self.theme))
        font = QFont("Meiryo", 10)
        self.setFont(font)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        card = QFrame()
        card.setObjectName("card")
        outer.addWidget(card)
        root = QVBoxLayout(card)
        root.setContentsMargins(16, 14, 16, 12)
        root.setSpacing(10)

        # ---- 上: 検索 + FIFO ----
        top = QHBoxLayout()
        top.setSpacing(8)
        self.search = QLineEdit()
        self.search.setObjectName("search")
        self.search.setPlaceholderText(PLACEHOLDER)
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(lambda _t: self.refresh(reset=True))
        self.search.installEventFilter(self)
        top.addWidget(self.search, 1)
        self.fifo_button = QPushButton("FIFOを始める")
        self.fifo_button.setCheckable(True)
        self.fifo_button.setFocusPolicy(Qt.NoFocus)
        self.fifo_button.setToolTip("空のキューから始め、コピーしたものを順に積んで、Ctrl+V のたびに先頭から1つずつ貼ります")
        self.fifo_button.clicked.connect(lambda: self._c.toggle_fifo())
        top.addWidget(self.fifo_button)
        root.addLayout(top)

        # ---- FIFO 操作の帯(FIFO 中だけ) ----
        self.fifo_bar = QFrame()
        self.fifo_bar.setObjectName("fifoBar")
        bar = QHBoxLayout(self.fifo_bar)
        bar.setContentsMargins(12, 6, 8, 6)
        self.fifo_label = QLabel("")
        bar.addWidget(self.fifo_label, 1)
        for text, tip, slot in (
            ("先頭へ戻す", "貼ったものを貼り直せるよう、キューの先頭へ戻します", lambda: self._c.fifo_rewind()),
            ("1つ飛ばす", "貼らずに次へ進めます", lambda: self._c.fifo_skip()),
            ("空にする", "キューを空にします（FIFO は続けます）", lambda: self._c.fifo_reset()),
        ):
            button = QPushButton(text)
            button.setToolTip(tip)
            button.setFocusPolicy(Qt.NoFocus)
            button.clicked.connect(slot)
            bar.addWidget(button)
        root.addWidget(self.fifo_bar)

        # ---- 中: 一覧 + プレビュー ----
        middle = QHBoxLayout()
        middle.setSpacing(14)
        self.list = QListWidget()
        self.list.setFocusPolicy(Qt.NoFocus)
        self.list.setMouseTracking(True)
        self.list.setVerticalScrollMode(QListWidget.ScrollPerPixel)
        self.list.setItemDelegate(_RowDelegate(self))
        self.list.setFixedWidth(LIST_WIDTH)
        self.list.currentRowChanged.connect(self._on_row_changed)
        self.list.itemDoubleClicked.connect(lambda _i: self._pick(self._c.config["paste_on_pick"]))
        middle.addWidget(self.list)

        right = QVBoxLayout()
        right.setSpacing(6)
        self.meta_line = QLabel("")
        self.meta_line.setObjectName("metaLine")
        right.addWidget(self.meta_line)
        preview_box = QFrame()
        preview_box.setObjectName("previewBox")
        pbox = QVBoxLayout(preview_box)
        pbox.setContentsMargins(4, 4, 4, 4)
        self.stack = QStackedWidget()
        self.text_view = QPlainTextEdit()
        self.text_view.setReadOnly(True)
        self.text_view.setFocusPolicy(Qt.NoFocus)
        self.image_label = QLabel()
        self.image_label.setObjectName("imageLabel")
        self.image_label.setAlignment(Qt.AlignCenter)
        self.stack.addWidget(self.text_view)
        self.stack.addWidget(self.image_label)
        pbox.addWidget(self.stack)
        right.addWidget(preview_box, 1)
        middle.addLayout(right, 1)
        root.addLayout(middle, 1)

        # ---- 下: チェック・ボタン・ヒント ----
        line = QFrame()
        line.setObjectName("divider")
        line.setFixedHeight(1)
        root.addWidget(line)

        bottom = QHBoxLayout()
        bottom.setSpacing(14)
        self.paste_check = QCheckBox("取り出しと同時に貼り付け")
        self.paste_check.setFocusPolicy(Qt.NoFocus)
        self.paste_check.setChecked(bool(self._c.config["paste_on_pick"]))
        self.paste_check.toggled.connect(lambda v: self._c.set_paste_on_pick(v))
        self.autosave_check = QCheckBox("自動保存")
        self.autosave_check.setFocusPolicy(Qt.NoFocus)
        self.autosave_check.setToolTip("テキストだけを %LOCALAPPDATA%\\traytools\\ に保存し、起動時に復元します（既定はオフ）")
        self.autosave_check.setChecked(bool(self._c.config["autosave"]))
        self.autosave_check.toggled.connect(lambda v: self._c.set_autosave(v))
        bottom.addWidget(self.paste_check)
        bottom.addWidget(self.autosave_check)
        bottom.addStretch(1)
        self.pin_button = QPushButton("固定")
        self.pin_button.setToolTip("上に固定します（全消去の対象外）  Ctrl+P")
        self.delete_button = QPushButton("削除")
        self.delete_button.setToolTip("選んだ項目を消します  Del")
        self.clear_button = QPushButton("全消去")
        self.clear_button.setObjectName("danger")
        self.clear_button.setProperty("armed", False)
        self.clear_button.setToolTip("固定していない履歴をすべて消します（もう一度押して確定）")
        self.take_button = QPushButton("取り出し")
        self.take_button.setObjectName("primary")
        self.take_button.setToolTip("Enter：クリップボードへ載せて窓を閉じる。Ctrl+Enter：載せるだけ")
        for button in (self.pin_button, self.delete_button, self.clear_button, self.take_button):
            button.setFocusPolicy(Qt.NoFocus)
            bottom.addWidget(button)
        self.pin_button.clicked.connect(self._toggle_pin)
        self.delete_button.clicked.connect(self._delete_selected)
        self.clear_button.clicked.connect(self._on_clear_clicked)
        self.take_button.clicked.connect(lambda: self._pick(self.paste_check.isChecked()))
        root.addLayout(bottom)

        hint = QLabel(HINT)
        hint.setObjectName("hint")
        hint.setFont(QFont("Meiryo", 8))
        root.addWidget(hint)

        from PySide6.QtCore import QTimer
        self._clear_timer = QTimer(self)
        self._clear_timer.setSingleShot(True)
        self._clear_timer.timeout.connect(self._disarm_clear)

        self._c.history_changed.connect(self.refresh)
        self._c.fifo_changed.connect(self._sync_fifo_ui)
        self._sync_fifo_ui()
        self.refresh()
        self._move_to_cursor_screen()

    # ---------------- 表示 ----------------
    def entry_at(self, row: int):
        if 0 <= row < len(self._rows):
            return self._rows[row]
        return None

    def selected_entry(self):
        return self.entry_at(self.list.currentRow())

    def thumb_pixmap(self, entry):
        pixmap = self._thumbs.get(entry.id)
        if pixmap is None:
            pixmap = QPixmap()
            pixmap.loadFromData(entry.thumb or entry.image, "PNG")
            self._thumbs[entry.id] = pixmap
        return pixmap

    def refresh(self, reset: bool = False) -> None:
        """履歴と検索語から一覧を作り直す。選択は、同じ項目が残っていればそのまま。
        reset=True(検索語を打ち替えたとき)は先頭を選ぶ。"""
        try:
            previous = None if reset else self.selected_entry()
            previous_id = previous.id if previous is not None else None
            previous_row = self.list.currentRow()
            self._rows = self._c.history.entries(self.search.text())
            live = {e.id for e in self._rows}
            for stale in [k for k in self._thumbs if k not in live]:
                del self._thumbs[stale]
            self.list.blockSignals(True)
            self.list.clear()
            for _ in self._rows:
                self.list.addItem(QListWidgetItem())
            self.list.blockSignals(False)
            row = 0
            if previous_id is not None:
                for index, entry in enumerate(self._rows):
                    if entry.id == previous_id:
                        row = index
                        break
                else:
                    row = min(max(previous_row, 0), max(len(self._rows) - 1, 0))
            if self._rows:
                self.list.setCurrentRow(row)
            self._on_row_changed(self.list.currentRow())
            self.list.viewport().update()
        except Exception as e:  # noqa: BLE001  スロットから例外を投げ切るとプロセスごと落ちる
            import sys
            print(f"[tray-tools] 履歴窓の更新に失敗: {e}", file=sys.stderr)

    def _on_row_changed(self, row: int) -> None:
        entry = self.entry_at(row)
        has = entry is not None
        for button in (self.pin_button, self.delete_button, self.take_button):
            button.setEnabled(has)
        if not has:
            self.meta_line.setText("履歴がありません" if not self.search.text().strip() else "一致する項目がありません")
            self.text_view.setPlainText("")
            self.stack.setCurrentWidget(self.text_view)
            self.pin_button.setText("固定")
            return
        self.pin_button.setText("固定を解除" if entry.pinned else "固定")
        stamp = datetime.datetime.fromtimestamp(entry.time).strftime("%Y/%m/%d %H:%M:%S") if entry.time else ""
        if entry.kind == ch.KIND_IMAGE:
            self.meta_line.setText(f"画像 {entry.width}×{entry.height}　{stamp}")
            pixmap = QPixmap()
            pixmap.loadFromData(entry.image, "PNG")
            self._preview_pixmap = pixmap
            self._fit_image()
            self.stack.setCurrentWidget(self.image_label)
        else:
            rich = "　書式つき" if entry.html else ""
            self.meta_line.setText(f"{len(entry.text)}文字{rich}　{stamp}")
            text = entry.text
            if len(text) > PREVIEW_CHAR_LIMIT:
                text = text[:PREVIEW_CHAR_LIMIT] + f"\n…（以下 {len(entry.text) - PREVIEW_CHAR_LIMIT} 文字は省略。取り出すと全文が載ります）"
            self.text_view.setPlainText(text)
            self.stack.setCurrentWidget(self.text_view)

    def _fit_image(self) -> None:
        if self._preview_pixmap is None or self._preview_pixmap.isNull():
            self.image_label.clear()
            return
        size = self.stack.size() - QSize(12, 12)
        scaled = self._preview_pixmap.scaled(size, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        self.image_label.setPixmap(scaled)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if self.stack.currentWidget() is self.image_label:
            self._fit_image()

    def _sync_fifo_ui(self) -> None:
        try:
            active = self._c.fifo_active
            self.fifo_button.blockSignals(True)
            self.fifo_button.setChecked(active)
            self.fifo_button.setText("FIFOを終える" if active else "FIFOを始める")
            self.fifo_button.blockSignals(False)
            self.fifo_bar.setVisible(active)
            if active:
                self.fifo_label.setText(self._c.fifo.status_text(24))
        except Exception as e:  # noqa: BLE001
            import sys
            print(f"[tray-tools] 履歴窓の FIFO 表示: {e}", file=sys.stderr)

    def _move_to_cursor_screen(self) -> None:
        screen = QGuiApplication.screenAt(QCursor.pos()) or QGuiApplication.primaryScreen()
        if screen is None:
            return
        area = screen.availableGeometry()
        x = area.center().x() - self.width() // 2
        y = area.center().y() - self.height() // 2 + VERTICAL_OFFSET
        x = max(area.left(), min(x, area.right() - self.width()))
        y = max(area.top(), min(y, area.bottom() - self.height()))
        self.move(x, y)

    # ---------------- 操作 ----------------
    def focus_search(self) -> None:
        self.search.setFocus()
        self.search.selectAll()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        # picker.py と同じ流儀: ホットキーから開くとフォーカスが来ないことがあるので、
        # 入力欄まで明示的に渡す(他のアプリへ前面化の API を叩く処理は書かない)。
        self.raise_()
        self.activateWindow()
        self.search.setFocus()
        from PySide6.QtCore import QTimer
        QTimer.singleShot(0, self._ensure_foreground)

    def _ensure_foreground(self) -> None:
        """前面が自分でなければ取りにいく(picker.py と同じ)。取れなければ黙って諦める。"""
        try:
            import ctypes
            hwnd = int(self.winId())
            user32 = ctypes.WinDLL("user32", use_last_error=True)
            user32.GetForegroundWindow.restype = ctypes.c_void_p
            if user32.GetForegroundWindow() == hwnd:
                return
            user32.SetForegroundWindow.argtypes = [ctypes.c_void_p]
            user32.SetForegroundWindow.restype = ctypes.c_bool
            if user32.SetForegroundWindow(ctypes.c_void_p(hwnd)):
                self.activateWindow()
                self.search.setFocus()
        except Exception:  # noqa: BLE001  フォーカスのために窓を落とさない
            pass

    def closeEvent(self, event) -> None:
        super().closeEvent(event)
        if not self._closed_emitted:
            self._closed_emitted = True
            self.closed.emit()

    def _pick(self, paste: bool) -> None:
        entry = self.selected_entry()
        if entry is not None:
            self._c.pick(entry.id, paste)

    def _pick_row(self, row: int, paste: bool = None) -> bool:
        if not (0 <= row < len(self._rows)):
            return False
        self.list.setCurrentRow(row)
        self._pick(self.paste_check.isChecked() if paste is None else paste)
        return True

    def _toggle_pin(self) -> None:
        entry = self.selected_entry()
        if entry is not None:
            self._c.toggle_pin(entry.id)

    def _delete_selected(self) -> None:
        entry = self.selected_entry()
        if entry is not None:
            row = self.list.currentRow()
            self._c.delete(entry.id)
            self.list.setCurrentRow(min(row, self.list.count() - 1))

    def _on_clear_clicked(self) -> None:
        # 取り消せない操作なので2段階にする(モーダルを出すと、この窓が前面を持ったまま
        # 別の窓が割り込んで操作を失いやすい)。1回目で赤くなり、3秒以内にもう一度押すと実行。
        if not self._clear_armed:
            self._clear_armed = True
            self.clear_button.setText("もう一度押すと消去")
            self.clear_button.setProperty("armed", True)
            self.clear_button.style().unpolish(self.clear_button)
            self.clear_button.style().polish(self.clear_button)
            self._clear_timer.start(CLEAR_ARM_MS)
            return
        self._disarm_clear()
        self._c.clear_all()

    def _disarm_clear(self) -> None:
        self._clear_armed = False
        self._clear_timer.stop()
        self.clear_button.setText("全消去")
        self.clear_button.setProperty("armed", False)
        self.clear_button.style().unpolish(self.clear_button)
        self.clear_button.style().polish(self.clear_button)

    def _move(self, step: int) -> None:
        count = self.list.count()
        if not count:
            return
        row = self.list.currentRow()
        self.list.setCurrentRow(max(0, min(count - 1, row + step)))

    def _handle_key(self, event) -> bool:
        """キーを処理したら True。検索ボックスの eventFilter から呼ばれる。"""
        key = event.key()
        mods = event.modifiers()
        ctrl = bool(mods & Qt.ControlModifier)
        alt = bool(mods & Qt.AltModifier)
        if key == Qt.Key_Escape:
            self.close()
            return True
        if key in (Qt.Key_Up, Qt.Key_Down):
            self._move(-1 if key == Qt.Key_Up else 1)
            return True
        if key in (Qt.Key_PageUp, Qt.Key_PageDown):
            self._move(-8 if key == Qt.Key_PageUp else 8)
            return True
        if key in (Qt.Key_Return, Qt.Key_Enter):
            self._pick(False if ctrl else self.paste_check.isChecked())
            return True
        if ctrl and key == Qt.Key_P:
            self._toggle_pin()
            return True
        if key == Qt.Key_Delete and not ctrl:
            # 文字の削除と取り合わない: 末尾にカーソルがあって選択も無いときだけ項目の削除
            at_end = (self.search.cursorPosition() == len(self.search.text())
                      and not self.search.hasSelectedText())
            if at_end:
                self._delete_selected()
                return True
            return False
        if Qt.Key_1 <= key <= Qt.Key_9 and not ctrl:
            number = key - Qt.Key_1
            if alt or (not self.search.text() and not (mods & (Qt.ShiftModifier | Qt.MetaModifier))):
                return self._pick_row(number)
        return False

    def eventFilter(self, obj, event):
        try:
            if obj is self.search and event.type() == QEvent.KeyPress:
                if self._handle_key(event):
                    return True
        except Exception as e:  # noqa: BLE001
            import sys
            print(f"[tray-tools] 履歴窓のキー処理に失敗: {e}", file=sys.stderr)
        return super().eventFilter(obj, event)

    def keyPressEvent(self, event) -> None:
        # 検索欄以外にフォーカスが移っても Esc などは効かせる
        if not self._handle_key(event):
            super().keyPressEvent(event)
