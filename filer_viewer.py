# filer_viewer.py
# あっふの「簡易テキストビュア」(あふｗの簡易内蔵テキストビュアに寄せたもの)。
#
# 何百 MB のログでも固まらないことをいちばんに作ってある。
#   - 全文を読み込まない。別スレッドでファイルを先頭から読んで「行の始まりの位置」の
#     索引だけを作り、画面には見えている行だけをその都度ファイルから読んで描く
#     (自前の QAbstractScrollArea。QPlainTextEdit は全文を抱えるので使わない)
#   - 索引ができた所までは、作っている最中でもスクロール・表示できる
#   - 検索も別スレッド。Esc で止められる
#   - ファイルは読む人ごとに自分で開く(索引作り・検索・表示がそれぞれ別のハンドル)。
#     1つのハンドルや mmap を取り合わないので、鍵も閉じる順番も要らない
#
# 文字コードは BOM → UTF-8 として正しいか(先頭の数 MB) → cp932 の順に決める。
# 手で切り替えるキーはあふｗと同じ(Shift+O/S/U/I/E/J)。
import os
import sys
import threading
import time
from array import array

from PySide6.QtCore import QEvent, QRect, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QGuiApplication, QPainter
from PySide6.QtWidgets import (
    QAbstractScrollArea,
    QInputDialog,
    QLabel,
    QSizePolicy,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

# ---------------------------------------------------------------
# 文字コード(Qt を使わない部分。tests/test_filer.py で確かめる)
# ---------------------------------------------------------------
# 判定と BOM・改行まわりは text_encoding.py に切り出した(ビュア・プレビュー・
# 差分・エディタで共用)。ここでは従来どおり filer_viewer.detect_encoding の
# 形でも引けるよう、名前をそのまま持ち込む。
from text_encoding import (  # noqa: F401  (再 export が目的)
    ENCODING_KEYS,
    ENCODING_LABELS,
    bom_length,
    decode_line,
    detect_encoding,
    find_in_line,
    newline_of,
)

_CTRL = "Cmd" if sys.platform == "darwin" else "Ctrl"  # 画面に出す修飾キーの名前(Mac は Cmd。docs/mac-port.md)

DETECT_BYTES = 4 * 1024 * 1024   # UTF-8 として正しいかを見る長さ
INDEX_CHUNK = 4 * 1024 * 1024    # 索引作りで一度に読む長さ
MAX_LINE_BYTES = 64 * 1024       # 1行を表示・検索に読む上限(1行が巨大なファイル対策)
READER_IDLE_SECONDS = 0.3        # この間読まなければファイルを手放す(削除・改名を邪魔しない)

# 整形表示できるマークアップ。HTML / Markdown は、ソースを見たい場面が
# ほぼ無いので、ビュアでは整形(レンダリング結果)を既定にする。R で
# ソース表示と切り替える。作りはプレビュー(filer_preview)と同じ。
MARKUP_KINDS = {"html": "html", "htm": "html", "md": "markdown", "markdown": "markdown"}
RENDER_MAX_BYTES = 8 * 1024 * 1024   # これより大きいファイルは整形しない(重さ対策)


def markup_kind(path: str):
    """HTML / Markdown なら "html" | "markdown"、それ以外は None。"""
    ext = os.path.splitext(path)[1].lower().lstrip(".")
    return MARKUP_KINDS.get(ext)


def scan_line_starts(data: bytes, base: int, newline: bytes, align: int, out, size: int) -> None:
    """data(ファイルの base バイト目から)の中の改行を探し、その次の位置(＝次の行の
    始まり)を out に足す。UTF-16 は2バイト単位なので、偶数位置(align)の一致だけを
    数える(文字の途中に見えた一致を取り違えない)。末尾の改行の後ろ(ファイルの終わり)は
    行として足さない。"""
    step = len(newline)
    pos = data.find(newline)
    while pos >= 0:
        if align <= 1 or (base + pos - align_origin(out)) % align == 0:
            start = base + pos + step
            if start < size:
                out.append(start)
            pos = data.find(newline, pos + step)
        else:
            pos = data.find(newline, pos + 1)


def align_origin(out) -> int:
    """UTF-16 の偶奇を数える基準(本文の始まり＝索引の先頭)。"""
    return out[0] if len(out) else 0




# ---------------------------------------------------------------
# 索引
# ---------------------------------------------------------------
class LineIndex:
    """行の始まりのバイト位置の並び。別スレッドで作り、作っている間も読める。

    starts[i] が i 行目の始まり。i 行目の終わりは starts[i+1]、最後の行はファイルの
    終わり。作っている最中は最後の行の終わりが分からないので、数えるのは確定した
    行(len(starts) - 1)まで。"""

    def __init__(self, path: str, encoding: str, data_start: int):
        self.path = path
        self.encoding = encoding
        self.data_start = data_start
        self.size = os.path.getsize(path)
        self.starts = array("Q", [data_start])
        self.done = False
        self.error = None
        self.scanned = data_start
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._build, daemon=True, name="viewer-index")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _build(self) -> None:
        newline = newline_of(self.encoding)
        align = 2 if self.encoding.startswith("utf-16") else 1
        try:
            with open(self.path, "rb") as f:
                f.seek(self.data_start)
                base = self.data_start
                carry = b""
                while not self._stop.is_set():
                    chunk = f.read(INDEX_CHUNK)
                    if not chunk:
                        break
                    data = carry + chunk
                    data_base = base - len(carry)
                    # 全部を探す。境目で割れた改行(UTF-16 の2バイト)は今回は見つからない
                    # ので、最後の (改行の長さ-1) バイトを次へ持ち越して次の回で拾う。
                    # 持ち越した部分で始まる完全な一致は今回あり得ないので、二重にならない。
                    scan_line_starts(data, data_base, newline, align, self.starts, self.size)
                    keep = len(newline) - 1
                    carry = data[len(data) - keep:] if keep else b""
                    base += len(chunk)
                    self.scanned = base
        except OSError as e:
            self.error = str(e)
        self.scanned = self.size
        self.done = True

    def count(self) -> int:
        """表示してよい行数。作っている間は確定した行だけ。"""
        if self.done:
            return 0 if self.size <= self.data_start else len(self.starts)
        return max(len(self.starts) - 1, 0)

    def progress(self) -> float:
        if self.done or self.size <= self.data_start:
            return 1.0
        return min(1.0, (self.scanned - self.data_start) / (self.size - self.data_start))

    def span(self, line: int):
        """line 行目の (始まり, 長さ)。"""
        start = self.starts[line]
        end = self.starts[line + 1] if line + 1 < len(self.starts) else self.size
        return start, min(end - start, MAX_LINE_BYTES)


class LineReader:
    """表示や検索のために行を読む(自分のハンドルを持つ。スレッドごとに1つ作る)。"""

    def __init__(self, index: LineIndex):
        self.index = index
        # 必要になったときに開く(開いたままだと、Windows では一覧から削除・改名
        # できなくなる。埋め込みのプレビューは見せている間ずっとファイルを持つので、
        # 使っていないときは release_if_idle で手放す)。
        self._file = None
        self._last_used = 0.0

    def _handle(self):
        if self._file is None:
            self._file = open(self.index.path, "rb")
        self._last_used = time.monotonic()
        return self._file

    def close(self) -> None:
        f, self._file = self._file, None
        if f is not None:
            try:
                f.close()
            except OSError:
                pass

    def release_if_idle(self, seconds: float) -> None:
        """しばらく読んでいなければハンドルを閉じる(次に読むとき開き直す)。"""
        if self._file is not None and time.monotonic() - self._last_used >= seconds:
            self.close()

    def line(self, number: int) -> str:
        start, length = self.index.span(number)
        f = self._handle()
        f.seek(start)
        return decode_line(f.read(length), self.index.encoding)

    def block(self, begin: int, end: int) -> str:
        """begin 行目から end 行目の手前までをまとめて文字にする(検索用。1行ずつ読むより
        桁違いに速い)。行の区切りの "\\n" は残す。"""
        starts = self.index.starts
        start = starts[begin]
        stop = starts[end] if end < len(starts) else self.index.size
        f = self._handle()
        f.seek(start)
        return f.read(stop - start).decode(self.index.encoding, errors="replace")


SEARCH_BLOCK_LINES = 4000


def search_lines(reader, index, word: str, start: int, backward: bool, cancel) -> tuple:
    """word を start 行目から下(上)へ探す。("hit", (行, 桁, 長さ)) / ("none", word) /
    ("cancel", word)。索引がまだ届いていない所は、届くのを待ちながら進む。

    数千行ずつまとめて読んで小文字にして当たりを付け、当たった行だけ1行で確かめ直す
    (小文字化で文字数が変わる字があっても、桁は1行の方で正しく出す)。"""
    needle = word.lower()
    if backward:
        line = min(start, index.count() - 1)
        while line >= 0:
            if cancel.is_set():
                return ("cancel", word)
            begin = max(0, line - SEARCH_BLOCK_LINES + 1)
            text = reader.block(begin, line + 1).lower()
            pos = text.rfind(needle)
            while pos >= 0:
                hit = begin + text.count("\n", 0, pos)
                col = find_in_line(reader.line(hit), word)
                if col is not None:
                    return ("hit", (hit, col, len(word)))
                line_start = text.rfind("\n", 0, pos)
                if line_start < 0:
                    break
                pos = text.rfind(needle, 0, line_start)
            line = begin - 1
        return ("none", word)
    line = max(start, 0)
    while not cancel.is_set():
        count = index.count()
        if line >= count:
            if index.done:
                return ("none", word)
            time.sleep(0.05)
            continue
        end = min(line + SEARCH_BLOCK_LINES, count)
        text = reader.block(line, end).lower()
        pos = text.find(needle)
        while pos >= 0:
            hit = line + text.count("\n", 0, pos)
            col = find_in_line(reader.line(hit), word)
            if col is not None:
                return ("hit", (hit, col, len(word)))
            next_line = text.find("\n", pos)
            if next_line < 0:
                break
            pos = text.find(needle, next_line + 1)
        line = end
    return ("cancel", word)


# ---------------------------------------------------------------
# 表示
# ---------------------------------------------------------------
class TextArea(QAbstractScrollArea):
    """見えている行だけを描く。折り返さず、横はスクロール。"""

    def __init__(self, viewer):
        super().__init__(viewer)
        self.viewer = viewer
        self.setFocusPolicy(Qt.StrongFocus)
        self.verticalScrollBar().valueChanged.connect(self.viewport().update)
        self.horizontalScrollBar().valueChanged.connect(self.viewport().update)
        self._max_width = 0

    def line_height(self) -> int:
        return max(QFontMetrics(self.font()).height(), 1)

    def page_lines(self) -> int:
        return max(1, self.viewport().height() // self.line_height())

    def gutter_width(self) -> int:
        if not self.viewer.show_numbers:
            return 4
        digits = len(str(max(self.viewer.line_count(), 1)))
        return QFontMetrics(self.font()).horizontalAdvance("9" * (digits + 1)) + 8

    def update_ranges(self) -> None:
        count = self.viewer.line_count()
        bar = self.verticalScrollBar()
        bar.setRange(0, max(0, count - self.page_lines()))
        bar.setPageStep(self.page_lines())
        hbar = self.horizontalScrollBar()
        hbar.setRange(0, max(0, self._max_width + self.gutter_width() - self.viewport().width()))
        hbar.setPageStep(max(1, self.viewport().width() // 2))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.update_ranges()

    def event(self, event):
        # キーはビュアがまとめて扱う(Tab でフォーカスが動いたりしないように)。
        if event.type() == QEvent.KeyPress:
            try:
                self.viewer.handle_key(event)
            except Exception as e:  # noqa: BLE001  スロットで投げ切ると落ちる
                self.viewer.set_status(f"エラー: {e}")
            return True
        return super().event(event)

    def paintEvent(self, _event):
        viewer = self.viewer
        painter = QPainter(self.viewport())
        try:
            colors = viewer.colors
            painter.fillRect(self.viewport().rect(), QColor(colors["background"]))
            painter.setFont(self.font())
            fm = QFontMetrics(self.font())
            lh = self.line_height()
            top = self.verticalScrollBar().value()
            gutter = self.gutter_width()
            dx = gutter - self.horizontalScrollBar().value()
            count = viewer.line_count()
            width_seen = self._max_width
            for row in range(self.page_lines() + 1):
                number = top + row
                if number >= count:
                    break
                y = row * lh
                text = viewer.display_line(number)
                hit = viewer.highlight
                if hit is not None and hit[0] == number:
                    _line, col, length = hit
                    raw = viewer.raw_line(number)
                    before = raw[:col].expandtabs(viewer.tab_width)
                    word = raw[col:col + length].expandtabs(viewer.tab_width)
                    x0 = dx + fm.horizontalAdvance(before)
                    painter.fillRect(QRect(x0, y, max(fm.horizontalAdvance(word), 2), lh),
                                     QColor(colors["search"]))
                painter.setPen(QColor(colors["text"]))
                painter.drawText(dx, y + fm.ascent(), text)
                width_seen = max(width_seen, fm.horizontalAdvance(text))
                if viewer.show_numbers:
                    painter.fillRect(QRect(0, y, gutter - 4, lh), QColor(colors["gutter"]))
                    painter.setPen(QColor(colors["line_number"]))
                    painter.drawText(QRect(0, y, gutter - 8, lh),
                                     Qt.AlignRight | Qt.AlignVCenter, str(number + 1))
            if width_seen != self._max_width:
                self._max_width = width_seen
                QTimer.singleShot(0, self.update_ranges)
        finally:
            painter.end()


DEFAULT_VIEWER_COLORS = {
    "background": "#00001c",
    "text": "#ffffff",
    "gutter": "#0a0a30",
    "line_number": "#8080a0",
    "search": "#806000",
    "status_background": "#1a3a8a",
    "status_text": "#ffffff",
}


class TextViewer(QWidget):
    """1ファイルぶんのビュア窓。モードレスで、いくつ開いてもよい。"""

    closed = Signal(object)
    # 埋め込み(embedded)のとき、Esc / Enter / BS / Q で出す。窓は閉じず、
    # 呼び出し側がフォーカスをファイル窓へ戻す。
    leave = Signal()
    done = Signal()     # 埋め込みで Esc / BS / Q: 見終わった(Enter で開いたなら呼び出し側が閉じる)
    move = Signal(int)  # 埋め込みで ←→: 前(-1)・次(+1)のファイルへ(一覧のカーソルを動かす)
    edit = Signal()     # 埋め込みで E: 編集へ(呼び出し側が EDDy で開く)
    menu = Signal()     # 埋め込みで Ctrl+Enter: 拡張子別メニュー(呼び出し側が出す)

    def __init__(self, path: str, title_name: str = None, font: QFont = None,
                 colors: dict = None, editor_callback=None, nav_callback=None,
                 geometry=None, parent=None, text_editor_callback=None,
                 embedded: bool = False):
        # embedded=True は、反対窓のプレビューの中に子ウィジェットとして置く使い方
        # (独立した窓ではない)。閉じるキーは leave を出すだけで、読み替えは load() で行う。
        self.embedded = embedded
        if embedded:
            super().__init__(parent)
        else:
            super().__init__(parent, Qt.Window)
            self.setAttribute(Qt.WA_DeleteOnClose, True)
        self.path = path
        self.title_name = title_name or os.path.basename(path)
        self.colors = dict(DEFAULT_VIEWER_COLORS)
        if colors:
            self.colors.update({k: v for k, v in colors.items() if k in self.colors and v})
        self.editor_callback = editor_callback
        # 内蔵テキストエディタで開く callback(Ctrl+E。一覧側の Ctrl+E と
        # 同じ割り当て。E は外のエディタ、Shift+E は文字コードのため)。
        self.text_editor_callback = text_editor_callback
        # ←→ の行き先(前・次のファイル)を返す callback。方向(-1/+1)を受けて
        # (パス, 表示名) か None を返す。ファイラが窓の並びから作る。
        self.nav_callback = nav_callback
        self.show_numbers = False
        self.tab_width = 4
        self.highlight = None          # (行, 桁, 長さ)
        self.search_word = ""
        self._search_thread = None
        self._search_cancel = None
        self._search_result = None     # 検索スレッドから UI へ渡す(タイマーで拾う)
        self._cache = {}

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self.area = TextArea(self)
        if font is not None:
            self.area.setFont(QFont(font))
        layout.addWidget(self.area, 1)
        self.status = QLabel()
        self.status.setTextFormat(Qt.PlainText)
        self.status.setContentsMargins(6, 1, 6, 1)
        # 文字の長さで窓(埋め込みでは反対窓)の最小幅が広がらないようにする
        self.status.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.status.setStyleSheet(f"background-color: {self.colors['status_background']};"
                                  f" color: {self.colors['status_text']};")
        layout.addWidget(self.status)
        self._message = ""

        self.index = None
        self.reader = None
        self.markup = None
        self.rich = None
        self.render_mode = False
        self._load_file(path, title_name)

        if embedded:
            pass                        # 大きさは置かれた場所が決める
        elif geometry:
            self.setGeometry(*geometry)
        else:
            self.resize(900, 650)
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)
        self._timer.start(100)
        self._refresh_title()

    # --- 索引と行 ---
    def _open_index(self, encoding: str, start: int) -> None:
        if self.index is not None:
            self.index.stop()
        if self.reader is not None:
            self.reader.close()
        self._cache.clear()
        self.highlight = None
        self.index = LineIndex(self.path, encoding, start)
        self.reader = LineReader(self.index)
        self.area.update_ranges()
        self.area.viewport().update()

    def _load_file(self, path: str, title_name: str = None) -> None:
        """ファイルを開く(最初の読み込みと、←→ での移動で共通)。

        前のファイルの索引は _open_index が止める。検索は中止し、スクロールは
        先頭へ戻す。整形表示(HTML / Markdown)は今のファイルで作り直す。

        path と題は、開けることが確かになってから引き受ける。先に書き換えて
        しまうと、開けなかったときに表示は前のファイルのまま、パスと題だけ
        新しいファイルになり、エディタで開く等の操作が食い違う
        (2026-11-12、アオのレビュー)。"""
        with open(path, "rb") as f:
            head = f.read(DETECT_BYTES)
        self._cancel_search()
        self.path = path
        self.title_name = title_name or os.path.basename(path)
        self.search_word = ""
        self._search_result = None
        self._head = head
        encoding, start = detect_encoding(self._head)
        self._open_index(encoding, start)
        self.area.verticalScrollBar().setValue(0)
        self.area.horizontalScrollBar().setValue(0)
        if self.rich is not None:
            self.layout().removeWidget(self.rich)
            self.rich.deleteLater()
            self.rich = None
        self.render_mode = False
        self.area.setVisible(True)
        # HTML / Markdown は整形表示を用意し、既定でそちらを見せる
        self.markup = markup_kind(path)
        if self.markup is not None:
            self._setup_rich()
            if self.rich is not None:
                self.set_render_mode(True)
        self._refresh_title()

    # --- 整形表示(HTML / Markdown) ---
    def _setup_rich(self) -> None:
        """整形表示(QTextBrowser)を用意する。読めない・大きすぎる場合は
        用意せず、従来どおりのソース表示だけにする(整形は上乗せ)。"""
        try:
            if os.path.getsize(self.path) > RENDER_MAX_BYTES:
                return
            with open(self.path, "rb") as f:
                data = f.read()
            text = data.decode(self.encoding, errors="replace")
        except OSError:
            return
        rich = QTextBrowser(self)
        rich.setOpenLinks(False)            # プレビューと同じく、リンクは辿らない
        rich.setOpenExternalLinks(False)
        rich.setFont(self.area.font())
        rich.document().setBaseUrl(QUrl.fromLocalFile(
            os.path.dirname(os.path.abspath(self.path)) + os.sep))
        if self.markup == "html":
            rich.setHtml(text)
        else:
            rich.setMarkdown(text)
        rich.installEventFilter(self)
        rich.viewport().installEventFilter(self)
        rich.hide()
        self.layout().insertWidget(1, rich, 1)   # 本文エリアとステータスの間
        self.rich = rich

    def set_render_mode(self, on: bool) -> None:
        """整形表示 ⇔ ソース表示の切り替え。"""
        if self.rich is None:
            return
        self.render_mode = bool(on)
        self.rich.setVisible(self.render_mode)
        self.area.setVisible(not self.render_mode)
        (self.rich if self.render_mode else self.area).setFocus()
        self._refresh_title()

    def eventFilter(self, obj, event):  # noqa: N802 (Qt の上書き)
        # 整形表示のキーも、ソース表示(TextArea.event)と同じくビュアが扱う
        if (self.rich is not None and event.type() == QEvent.KeyPress
                and obj in (self.rich, self.rich.viewport())):
            try:
                self.handle_key(event)
            except Exception as e:  # noqa: BLE001  スロットで投げ切ると落ちる
                self.set_status(f"エラー: {e}")
            return True
        return super().eventFilter(obj, event)

    @property
    def encoding(self) -> str:
        return self.index.encoding

    def set_encoding(self, encoding: str) -> None:
        self._cancel_search()
        top = self.area.verticalScrollBar().value()
        self._open_index(encoding, bom_length(self._head, encoding))
        self.area.verticalScrollBar().setValue(top)
        self._refresh_title()

    def line_count(self) -> int:
        return self.index.count() if self.index is not None else 0

    def raw_line(self, number: int) -> str:
        text = self._cache.get(number)
        if text is None:
            if len(self._cache) > 4000:
                self._cache.clear()
            try:
                text = self.reader.line(number)
            except (OSError, IndexError):
                text = ""
            self._cache[number] = text
        return text

    def display_line(self, number: int) -> str:
        return self.raw_line(number).expandtabs(self.tab_width)

    def _tick(self) -> None:
        """索引作りと検索の進み具合を拾う(別スレッドから Qt を触らないため、こちらから見に行く)。"""
        try:
            if self.reader is not None:
                self.reader.release_if_idle(READER_IDLE_SECONDS)
            if self.index is not None:
                self.area.update_ranges()
                if not self.index.done:
                    self.area.viewport().update()
                self._refresh_title()
            result = self._search_result
            if result is not None:
                self._search_result = None
                self._on_search_result(result)
        except Exception as e:  # noqa: BLE001
            self.set_status(f"エラー: {e}")

    def _refresh_title(self) -> None:
        label = ENCODING_LABELS.get(self.encoding, self.encoding)
        if self.index.done:
            lines = f"{self.line_count():,}行"
        else:
            lines = f"索引作成中 {self.index.progress() * 100:.0f}%（{self.line_count():,}行〜）"
        self.setWindowTitle(f"{self.title_name} - {label} - {lines}")
        top = self.area.verticalScrollBar().value() + 1
        status = f"{label}  {lines}  {top:,}行目  TAB{self.tab_width}"
        if self.embedded:
            status += f"  Enter/Esc: 閉じる  E: 編集  {_CTRL}+Enter: メニュー  Tab: 一覧へ"
        if getattr(self, "rich", None) is not None:
            status += "  整形表示（R: ソース）" if self.render_mode else "  ソース表示（R: 整形）"
        if self.index.error:
            status += f"  読み取りエラー: {self.index.error}"
        if self._message:
            status += f"  {self._message}"
        self.status.setText(status)

    def set_status(self, message: str) -> None:
        self._message = message
        self._refresh_title()

    # --- 移動 ---
    def _move_file(self, step: int) -> None:
        """←→: 前・次のファイルへ移る。行き先は nav_callback に聞く。

        ←→ は PageUp/PageDown と同じ働きだったので、Nagato の指定で
        ファイル間移動に変えた(2026-11-12)。スクロールは PageUp/PageDown、
        先頭・末尾は Ctrl+←→ と Home/End が担う。callback が無い
        (書庫から開いた等)・端のときは何もしない。"""
        if self.embedded:
            self.move.emit(step)    # プレビューの中では、一覧のカーソルを動かして読み替える
            return
        if self.nav_callback is None:
            return
        target = self.nav_callback(step)
        if not target:
            return
        path, title_name = target
        try:
            self._load_file(path, title_name)
        except OSError as e:
            self.set_status(f"開けません: {path}  ({e})")

    def scroll_to(self, line: int) -> None:
        self.area.update_ranges()
        bar = self.area.verticalScrollBar()
        bar.setValue(max(0, min(line, bar.maximum())))
        self._refresh_title()

    def top_line(self) -> int:
        return self.area.verticalScrollBar().value()

    def go_top(self) -> None:
        self.scroll_to(0)

    def go_bottom(self) -> None:
        # 索引を作っている途中なら、いま分かっている末尾まで。
        self.scroll_to(self.line_count())

    def jump_line(self, number: int) -> None:
        """1 始まりの行番号へ(その行を画面の上端に)。"""
        self.scroll_to(max(number - 1, 0))

    # --- 検索 ---
    def start_search(self, word: str, backward: bool) -> None:
        """word を下(上)へ探す。見つかった行へ移り、該当箇所を強調する。

        探すのは別スレッド。索引がまだ届いていない所は、届くのを待ちながら進む。"""
        if not word:
            return
        self._cancel_search()
        self.search_word = word
        if self.highlight is not None:
            start = self.highlight[0] + (-1 if backward else 1)
        else:
            start = self.top_line() + (-1 if backward else 0)
        cancel = threading.Event()
        self._search_cancel = cancel
        index = self.index
        self.set_status(f"検索中: {word}")

        def worker():
            reader = LineReader(index)
            try:
                self._search_result = search_lines(reader, index, word, start, backward, cancel)
            except Exception as e:  # noqa: BLE001
                self._search_result = ("error", str(e))
            finally:
                reader.close()

        self._search_thread = threading.Thread(target=worker, daemon=True, name="viewer-search")
        self._search_thread.start()

    def searching(self) -> bool:
        return self._search_thread is not None and self._search_thread.is_alive()

    def _cancel_search(self) -> None:
        if self._search_cancel is not None:
            self._search_cancel.set()
        self._search_cancel = None

    def _on_search_result(self, result) -> None:
        kind, value = result
        if kind == "hit":
            self.highlight = value
            line = value[0]
            # ヒット行が画面の上の方に来るように(上から3行目あたり)。
            if not (self.top_line() <= line < self.top_line() + self.area.page_lines() - 1):
                self.scroll_to(max(line - 2, 0))
            self.set_status(f"検索: {self.search_word}  {line + 1:,}行目")
            self.area.viewport().update()
        elif kind == "none":
            self.set_status(f"見つかりません: {value}")
        elif kind == "cancel":
            self.set_status("検索を中止しました")
        else:
            self.set_status(f"検索できません: {value}")

    # --- 入力の口(テストではここを差し替える) ---
    def ask_word(self, title: str):
        text, ok = QInputDialog.getText(self, title, "検索する文字列", text=self.search_word)
        return text if ok and text else None

    def ask_line(self):
        number, ok = QInputDialog.getInt(self, "行番号ジャンプ", "行番号",
                                         self.top_line() + 1, 1, max(self.line_count(), 1))
        return number if ok else None

    # --- キー(AFXWKEY.TXT の「簡易内蔵テキストビュア画面」に寄せる) ---
    def handle_key(self, event) -> None:
        key = event.key()
        mods = event.modifiers()
        shift = bool(mods & Qt.ShiftModifier)
        ctrl = bool(mods & Qt.ControlModifier)
        letter = chr(int(key)) if int(Qt.Key_A) <= int(key) <= int(Qt.Key_Z) else ""
        page = self.area.page_lines()

        if key == Qt.Key_Escape:
            # 検索中の Esc は検索の中止(あふｗの「各処理の中止」)。それ以外は閉じる。
            if self.searching():
                self._cancel_search()
            else:
                self.close_or_leave()
            return
        if key in (Qt.Key_Return, Qt.Key_Enter):
            if shift:
                self.open_editor()
            elif ctrl and self.embedded:
                self.menu.emit()    # Ctrl+Enter: 拡張子別メニュー(編集はここから)
            else:
                self.close_or_leave()   # Enter で見終わる(ビュアを抜ける)
            return
        if letter == "E" and self.embedded and not (shift or ctrl):
            self.edit.emit()        # E: EDDy で編集
            return
        if key == Qt.Key_Tab and self.embedded and not (shift or ctrl):
            self.leave.emit()   # 埋め込みでは Tab も一覧へ戻る(入るときと同じキー)
            return
        if key == Qt.Key_Backspace or (letter == "Q" and not shift):
            self.close_or_leave()   # BS はユーザーの AFXW.key で Enter(終了)に置き換え済み
            return
        if shift and not ctrl and letter in ENCODING_KEYS:
            self.set_encoding(ENCODING_KEYS[letter])
            return
        if key in (Qt.Key_Up, Qt.Key_Down) and (shift or ctrl):
            self.change_font(-1 if key == Qt.Key_Up else 1)
            return
        if key in (Qt.Key_Insert, Qt.Key_Delete):
            self.change_font(-1 if key == Qt.Key_Insert else 1)
            return
        if letter == "R" and not shift and not ctrl and self.rich is not None:
            self.set_render_mode(not self.render_mode)   # 整形 ⇔ ソース
            return
        if self.render_mode:
            # 整形表示のスクロールは整形側のスクロールバーで受ける。
            # 検索・行ジャンプなど、それ以外のキーはソース表示に戻して受ける。
            bar = self.rich.verticalScrollBar()
            if key == Qt.Key_Up:
                bar.setValue(bar.value() - 40)
            elif key == Qt.Key_Down:
                bar.setValue(bar.value() + 40)
            elif key in (Qt.Key_PageUp, Qt.Key_Left) and ctrl:
                bar.setValue(bar.minimum())
            elif key in (Qt.Key_PageDown, Qt.Key_Right) and ctrl:
                bar.setValue(bar.maximum())
            elif key == Qt.Key_PageUp:
                bar.setValue(bar.value() - bar.pageStep())
            elif key == Qt.Key_PageDown:
                bar.setValue(bar.value() + bar.pageStep())
            elif key == Qt.Key_Left:
                self._move_file(-1)
            elif key == Qt.Key_Right:
                self._move_file(1)
            elif key in (Qt.Key_Home, Qt.Key_F1):
                bar.setValue(bar.minimum())
            elif key in (Qt.Key_End, Qt.Key_F2):
                bar.setValue(bar.maximum())
            elif letter == "C" and ctrl:
                self.rich.copy()
            else:
                self.set_render_mode(False)
                return self.handle_key(event)
            return
        if key == Qt.Key_Up:
            self.scroll_to(self.top_line() - 1)
        elif key == Qt.Key_Down:
            self.scroll_to(self.top_line() + 1)
        elif key in (Qt.Key_PageUp, Qt.Key_Left) and ctrl:
            self.go_top()
        elif key in (Qt.Key_PageDown, Qt.Key_Right) and ctrl:
            self.go_bottom()
        elif key == Qt.Key_PageUp:
            self.scroll_to(self.top_line() - page)
        elif key == Qt.Key_PageDown:
            self.scroll_to(self.top_line() + page)
        elif key == Qt.Key_Left:
            self._move_file(-1)
        elif key == Qt.Key_Right:
            self._move_file(1)
        elif key in (Qt.Key_Home, Qt.Key_F1):
            self.go_top()
        elif key in (Qt.Key_End, Qt.Key_F2):
            self.go_bottom()
        elif (letter == "J" or key == Qt.Key_F3) and not shift:
            number = self.ask_line()
            if number is not None:
                self.jump_line(number)
        elif (letter == "F" or key == Qt.Key_F4) and not shift:
            self._search_new(backward=False)           # 下方単語検索
        elif ((letter == "F" or key == Qt.Key_F4) and shift) or (letter == "B" and not shift):
            self._search_new(backward=True)            # 上方単語検索
        elif (key in (Qt.Key_Space, Qt.Key_F5) or letter == "L") and shift:
            self.start_search(self.search_word, backward=True)    # 上方次検索
        elif letter == "H" and not shift:
            self.start_search(self.search_word, backward=True)    # 上方次検索
        elif key in (Qt.Key_Space, Qt.Key_F5) or letter == "L":
            self.start_search(self.search_word, backward=False)   # 下方次検索
        elif key in (Qt.Key_2, Qt.Key_4, Qt.Key_8) and not shift:
            self.tab_width = {Qt.Key_2: 2, Qt.Key_4: 4, Qt.Key_8: 8}[key]
            self.area.viewport().update()
            self._refresh_title()
        elif letter == "N" and shift:
            self.show_numbers = not self.show_numbers
            self.area.update_ranges()
            self.area.viewport().update()
        elif letter == "E" and ctrl:
            self.open_text_editor()
        elif letter == "E" and not shift:
            self.open_editor()
        elif letter == "C" and ctrl:
            self.copy_visible()

    def _search_new(self, backward: bool) -> None:
        word = self.ask_word("上方検索" if backward else "下方検索")
        if word:
            self.highlight = None
            self.start_search(word, backward=backward)

    def change_font(self, step: int) -> None:
        font = QFont(self.area.font())
        size = max(8, min(32, font.pointSize() + step))
        font.setPointSize(size)
        self.area.setFont(font)
        self.area.update_ranges()
        self.area.viewport().update()
        if self.rich is not None:
            rich_font = QFont(self.rich.font())
            rich_font.setPointSize(size)
            self.rich.setFont(rich_font)

    def open_editor(self) -> None:
        if self.editor_callback is not None:
            self.editor_callback(self.path)

    def open_text_editor(self) -> None:
        if self.text_editor_callback is not None:
            self.text_editor_callback(self.path)

    def visible_text(self) -> str:
        top = self.top_line()
        last = min(top + self.area.page_lines(), self.line_count())
        return "\r\n".join(self.raw_line(n) for n in range(top, last))

    def copy_visible(self) -> None:
        """Ctrl+C: 画面に見えている行をまとめてクリップボードへ(キャレットや範囲選択は
        持たないので、見えている所を写す)。"""
        QGuiApplication.clipboard().setText(self.visible_text())
        self.set_status("見えている行をコピーしました")

    def close_or_leave(self) -> None:
        """閉じるキー。独立窓なら閉じる。埋め込みなら一覧へ戻るだけ(窓は残す)。"""
        if self.embedded:
            self.done.emit()
        else:
            self.close()

    def load(self, path: str, title_name: str = None) -> None:
        """埋め込みで、別のファイルへ読み替える(OSError はそのまま投げる)。"""
        self._load_file(path, title_name)

    def shutdown(self) -> None:
        """索引作り・検索・タイマーを止めて、ファイルを手放す。"""
        self._cancel_search()
        self._timer.stop()
        if self.index is not None:
            self.index.stop()
        if self.reader is not None:
            self.reader.close()

    def closeEvent(self, event):
        try:
            self.shutdown()
            geometry = self.geometry()
            self.closed.emit([geometry.x(), geometry.y(), geometry.width(), geometry.height()])
        except Exception:  # noqa: BLE001  閉じられなくなるのが最悪
            pass
        super().closeEvent(event)
