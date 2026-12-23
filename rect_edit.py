# rect_edit.py
# 矩形選択(Alt+ドラッグで複数行の同じ桁をまとめて編集)の共通部品。
#
# 元は あっふ の一括改名(filer_renemo.py の RenameEdit)にあった実装を
# 切り出したもの。テキストエディタ(editor/text_edit.py の TextEdit)と
# リネーマーの両方から使う。桁は「文字の位置」ではなく「表示幅」で
# 数える(全角文字は2桁)。日本語の行でも矩形と中身がずれないため。
#
# 桁の数え方(純粋関数の側):
#   - 全角(East Asian Width が W / F)は2桁、それ以外は1桁
#   - タブは次のタブストップ(4桁)まで
#   - 表示桁 → 文字位置の変換で、桁が全角文字の真ん中に落ちたら、
#     左端はその文字の頭、右端はその文字の後ろに丸める(どちらの端でも
#     その文字を含む側)
#
# 行の数を変えるかどうかは部品のパラメータ(fixed_rows):
#   - リネーマーは True(1行が1ファイルなので行は増やせない。矩形への
#     貼り付けで余った行は捨てる)
#   - エディタは False(貼り付けで行が足りなければ行を足す)
#
# 編集の動きは秀丸(BOX選択を複数選択に変換して範囲を置き換える設定)を
# 実際に動かして採った結果に合わせてある:
#   - 文字を打つと範囲を置き換え、そのあとは「行ごとの入力位置」になる。
#     桁で数え直さないので、全角・半角・タブが混ざっていても続きがずれない
#   - Tab は選んだ文字を消さず、範囲の左へ入れる(選択は残る)
#   - 左の桁まで届かない短い行には何もしない(リネーマーは空白で埋める)
# 秀丸と変えた所: 幅0の矩形が全角文字の真ん中に落ちた行で、秀丸はその
# 文字を消すが、こちらは消さずに文字の前へ入れる。行頭の BS で行を
# つなげることもしない。
import bisect
import unicodedata

from PySide6.QtCore import QMimeData, QPoint, QTimer, Qt
from PySide6.QtGui import (
    QColor,
    QPainter,
    QFontInfo,
    QFontMetrics,
    QFontMetricsF,
    QGuiApplication,
    QTextCharFormat,
    QTextCursor,
)
from PySide6.QtWidgets import QTextEdit

TAB_WIDTH = 4
_EPS = 0.05     # 桁の比べ方の遊び(実測の幅は端数が出ることがある)

# 矩形をコピーした印。貼り付け側はこれを見て、選択が無くても矩形の
# まま貼る(秀丸と同じ)。
RECT_MIME = "application/x-traytools-rect"

_ARROWS = (Qt.Key_Left, Qt.Key_Right, Qt.Key_Up, Qt.Key_Down)
_MOVES = _ARROWS + (Qt.Key_Home, Qt.Key_End, Qt.Key_PageUp, Qt.Key_PageDown)


def _u16(text: str) -> int:
    """Qt の位置の数え方(UTF-16)での長さ。絵文字などは2になる。"""
    return len(text.encode("utf-16-le", "surrogatepass")) // 2


def char_width(ch: str) -> int:
    """1文字の表示幅。全角は2、それ以外は1(タブは位置で変わるので、
    ここでは1としておき、桁の計算は display_width 側で扱う)。"""
    if unicodedata.east_asian_width(ch) in ("W", "F"):
        return 2
    return 1


def _span(ch: str, col: int, tab_width: int) -> int:
    """col の位置にある ch が占める桁数。タブは次のストップまで。"""
    if ch == "\t":
        return tab_width - (col % tab_width)
    return char_width(ch)


def display_width(text: str, tab_width: int = TAB_WIDTH) -> int:
    """文字列の表示幅(桁数)。"""
    col = 0
    for ch in text:
        col += _span(ch, col, tab_width)
    return col


def col_of_index(text: str, index: int, tab_width: int = TAB_WIDTH) -> int:
    """文字位置 index の表示桁(その文字の左端の桁)。"""
    return display_width(text[:index], tab_width)


def index_at_col(text: str, dcol: int, edge: str = "left",
                 tab_width: int = TAB_WIDTH) -> int:
    """表示桁 dcol に対応する文字位置。

    桁が文字の真ん中に落ちたら、edge="left" ではその文字の頭、
    edge="right" ではその文字の後ろを返す(範囲の端では、その文字を
    含む側に倒れる)。タブの内側はどちらの端でもタブの頭にする(秀丸と
    同じ。タブは全体が範囲に入ったときだけ選ばれる)。行の幅を超えた
    桁は末尾を返す。"""
    return index_in_table(text, col_table(text, tab_width), dcol, edge)


def col_table(text: str, tab_width=TAB_WIDTH, width_of=char_width) -> list:
    """各文字の左端の桁の一覧(最後の要素は行末の桁)。"""
    cols = [0]
    col = 0
    for ch in text:
        if ch == "\t":
            col = (int(col / tab_width + 1e-6) + 1) * tab_width
        else:
            col += width_of(ch)
        cols.append(col)
    return cols


def index_in_table(text: str, cols: list, dcol, edge: str = "left") -> int:
    """桁の一覧 cols の中で、桁 dcol に当たる文字位置(端の丸めは
    index_at_col と同じ)。"""
    if dcol <= _EPS:
        return 0
    i = bisect.bisect_right(cols, dcol + _EPS) - 1
    if i >= len(text):
        return len(text)
    if abs(cols[i] - dcol) <= _EPS or edge == "left" or text[i] == "\t":
        # 幅0の文字(結合文字など)が並ぶときは、その並びの頭
        while i > 0 and abs(cols[i - 1] - dcol) <= _EPS:
            i -= 1
        return i
    return i + 1


def line_range_indices(line: str, d0: int, d1: int):
    """行 line の表示桁の範囲 [d0, d1) を文字位置に直す。

    戻り値は (行, 開始位置, 終了位置)。行が d0 まで届いていなければ、
    空白で埋めて d0 に届かせた行を返す(矩形の編集では、短い行にも
    同じ桁へ書き込むため)。"""
    if display_width(line) < d0:
        line = line + " " * (d0 - display_width(line))
    i0 = index_at_col(line, d0, "left")
    i1 = i0 if d1 <= d0 else index_at_col(line, d1, "right")
    return line, i0, max(i0, i1)


class RectEditMixin:
    """QPlainTextEdit に矩形選択を足す mixin。

    使い方は、QPlainTextEdit との多重継承 + __init__ で
    init_rect_selection(fixed_rows=...) を呼ぶこと。矩形の状態が
    変わるたびに _on_rect_changed() が呼ばれるので、ハイライトの
    重ね方を持つ側(リネーマーの行ハイライト等)はそこで描き直す。

    矩形の座標は [開始行, 開始桁, 現在行, 現在桁] で、桁は表示幅。
    一度編集すると _multi(行 → (開始, 終了) の文字位置)を持ち、以後は
    そちらを使う。"""

    BLOCK_COLOR = "#b8d8f8"   # 矩形選択の地

    def init_rect_selection(self, fixed_rows: bool = False,
                            measured: bool = False) -> None:
        """measured=True では、文字とタブの桁を実際の字の幅で測る
        (画面の見た目と矩形を一致させる。等幅フォントのときだけ)。"""
        self._rect_fixed_rows = bool(fixed_rows)
        self._rect_measured = bool(measured)
        self._rect_widths = {}
        self._rect_width_key = None
        self._block = None
        self._multi = None
        self._rect_origin = None
        self._block_drag = False
        # 矩形のドラッグが欄の外へ出たら、出た向きへ少しずつ送る
        # (離すまで続ける)。マウスを止めていても送れるよう、移動の
        # イベントではなくタイマーで回す。
        self._drag_pos = None
        self._scroll_timer = QTimer(self)
        self._scroll_timer.setInterval(40)
        self._scroll_timer.timeout.connect(self._auto_scroll)

    # --- 桁の測り方 ---
    def _rect_half(self) -> float:
        """半角1桁の幅(ピクセル)。"""
        return max(1.0, QFontMetricsF(self.font()).horizontalAdvance("0"))

    def _rect_table(self, text: str) -> list:
        """この欄での、各文字の左端の桁の一覧。"""
        if not self._rect_measured:
            return col_table(text)
        font = self.font()
        key = (font.key(), self.tabStopDistance())
        if key != self._rect_width_key:
            half = self._rect_half()
            tab = self.tabStopDistance() / half
            self._rect_width_key = key
            self._rect_widths = {}
            self._rect_metrics = QFontMetricsF(font)
            self._rect_unit = half
            self._rect_tab = max(1.0, self._snap(tab))
            self._rect_fixed_font = QFontInfo(font).fixedPitch()
        width_of = self._measure if self._rect_fixed_font else char_width
        return col_table(text, self._rect_tab, width_of)

    @staticmethod
    def _snap(value: float) -> float:
        near = round(value)
        return near if abs(value - near) <= _EPS else value

    def _measure(self, ch: str) -> float:
        width = self._rect_widths.get(ch)
        if width is None:
            width = self._snap(
                self._rect_metrics.horizontalAdvance(ch) / self._rect_unit)
            self._rect_widths[ch] = width
        return width

    def rect_index_at(self, text: str, col, edge: str = "left") -> int:
        return index_in_table(text, self._rect_table(text), col, edge)

    # --- 状態 ---
    def has_block_selection(self) -> bool:
        return self._block is not None

    def block_range(self):
        """正規化した (先頭行, 末行, 左桁, 右桁)。矩形が無ければ None。
        桁は表示幅。"""
        if self._block is None:
            return None
        ab, ac, cb, cc = self._block
        return min(ab, cb), max(ab, cb), min(ac, cc), max(ac, cc)

    def block_rows(self):
        """矩形が選んでいる行の一覧。無ければ None。"""
        rng = self.block_range()
        if rng is None:
            return None
        return list(range(rng[0], rng[1] + 1))

    def set_block_selection(self, anchor, current) -> None:
        """(行, 表示桁) の組で矩形を作る。マウス操作とテストの入口。"""
        self._multi = None
        self._rect_origin = None
        self._block = [anchor[0], anchor[1], current[0], current[1]]
        self._on_rect_changed()

    def clear_block_selection(self) -> None:
        if self._block is not None:
            self._block = None
            self._multi = None
            self._rect_origin = None
            self._on_rect_changed()

    def restore_rect_after_undo(self) -> None:
        """取り消し・やり直しのあと。行ごとの位置はもう合わないので、
        編集を始める前の矩形に戻す(打ち直せるように)。"""
        if self._multi is None:
            return
        self._block = list(self._rect_origin)
        self._multi = None
        self._rect_origin = None
        self._on_rect_changed()

    def _on_rect_changed(self) -> None:
        """矩形が変わったときの受け皿。ハイライトの描き直しは
        持つ側がここで行う(既定は何もしない)。"""

    def _rect_spans(self) -> list:
        """矩形の各行の (行, 文字列, 開始, 終了, 足りない桁)。

        位置は文字単位。足りない桁は、行が左の桁まで届いていない分
        (届いていれば 0)。"""
        rng = self.block_range()
        if rng is None:
            return []
        first, last, d0, d1 = rng
        doc = self.document()
        spans = []
        for row in range(first, last + 1):
            block = doc.findBlockByNumber(row)
            if not block.isValid():
                break
            text = block.text()
            if self._multi is not None:
                span = self._multi.get(row)
                if span is None:
                    continue
                i0, i1 = (min(i, len(text)) for i in span)
                spans.append((row, text, i0, i1, 0))
                continue
            cols = self._rect_table(text)
            lack = d0 - cols[-1]
            i0 = index_in_table(text, cols, d0, "left")
            i1 = (i0 if d1 - d0 <= _EPS
                  else max(i0, index_in_table(text, cols, d1, "right")))
            spans.append((row, text, i0, i1, lack if lack > _EPS else 0))
        return spans

    def _rect_cursor(self, row: int, text: str, i0: int, i1: int):
        block = self.document().findBlockByNumber(row)
        cursor = QTextCursor(block)
        cursor.setPosition(block.position() + _u16(text[:i0]))
        cursor.setPosition(block.position() + _u16(text[:i1]),
                           QTextCursor.KeepAnchor)
        return cursor

    def rect_first_position(self) -> int:
        """矩形の先頭行の左端の、文書の中の位置。"""
        for row, text, i0, _i1, _lack in self._rect_spans():
            return self._rect_cursor(row, text, i0, i0).position()
        return self.textCursor().position()

    # --- ハイライト ---
    def rect_extra_selections(self) -> list:
        selections = []
        for row, text, i0, i1, _lack in self._rect_spans():
            sel = QTextEdit.ExtraSelection()
            fmt = QTextCharFormat()
            fmt.setBackground(QColor(self.BLOCK_COLOR))
            sel.format = fmt
            sel.cursor = self._rect_cursor(row, text, i0, i1)
            selections.append(sel)
        return selections

    def paintEvent(self, event):  # noqa: N802  Qt の上書き
        super().paintEvent(event)
        self._paint_rect_carets()

    def _paint_rect_carets(self) -> None:
        """幅0の矩形(行頭など、文字を含まない桁)は、背景を塗る範囲が
        無く何も見えない。そこで、矩形の各行の桁に細い縦線を描く
        (行頭へ一括で文字・インデントを入れる操作が、見て分かる
        ように)。幅があるときは背景の塗りで足りるので描かない。
        編集を受けない短い行は、線を薄くする。"""
        rng = self.block_range()
        if rng is None or (self._multi is None and rng[3] - rng[2] > _EPS):
            return
        painter = QPainter(self.viewport())
        half = self._rect_half()
        bottom = self.viewport().height()
        for row, text, i0, i1, lack in self._rect_spans():
            if i0 != i1:
                continue
            rect = self.cursorRect(self._rect_cursor(row, text, i0, i0))
            if rect.bottom() < 0 or rect.top() > bottom:
                continue
            idle = lack and not self._rect_fixed_rows
            painter.setPen(QColor("#b0c4e8" if idle else "#2060d0"))
            x = round(rect.x() + lack * half)
            painter.drawLine(x, rect.top(), x, rect.bottom())
        painter.end()

    # --- 中身の読み書き ---
    def block_text(self) -> str:
        """矩形の中身(行ごとの切り取りを改行でつないだもの)。"""
        rng = self.block_range()
        if rng is None:
            return ""
        parts = {row: text[i0:i1]
                 for row, text, i0, i1, _lack in self._rect_spans()}
        return "\n".join(parts.get(row, "")
                         for row in range(rng[0], rng[1] + 1))

    def _rect_copy(self) -> None:
        """矩形の中身をクリップボードへ。矩形だった印も付ける。"""
        mime = QMimeData()
        mime.setText(self.block_text())
        mime.setData(RECT_MIME, b"1")
        QGuiApplication.clipboard().setMimeData(mime)

    def _rect_edit(self, make) -> None:
        """矩形の各行を make(文字列, 開始, 終了, 足りない桁) の結果
        (消す開始, 消す終了, 入れる文字列, 新しい開始, 新しい終了) で
        編集する。None を返した行は触らない。全行分を1回の取り消しで
        戻せるようにし、以後は行ごとの位置(_multi)で持つ。"""
        spans = self._rect_spans()
        if not spans:
            return
        origin = self._rect_origin or list(self._block)
        multi = {}
        cursor = self.textCursor()
        cursor.beginEditBlock()
        try:
            for row, text, i0, i1, lack in spans:
                result = make(text, i0, i1, lack)
                if result is None:
                    if not lack:
                        multi[row] = (i0, i1)
                    continue
                start, end, new, n0, n1 = result
                if start != end or new:
                    self._rect_cursor(row, text, start, end).insertText(new)
                multi[row] = (n0, n1)
        finally:
            cursor.endEditBlock()
        if not multi:       # どの行も届いていない: 矩形はそのまま
            return
        self._multi = multi
        self._rect_origin = origin
        # 桁(block_range)は、残った先頭の行の位置に合わせておく。
        row = min(multi)
        cols = self._rect_table(self.document().findBlockByNumber(row).text())
        self._block[1], self._block[3] = (cols[i] for i in multi[row])
        self._on_rect_changed()

    def block_insert_text(self, text: str) -> None:
        """矩形の範囲を text で置き換える。置き換えた後は、各行の text の
        直後が入力位置になる(続けて打てる)。左の桁まで届かない行は、
        リネーマーでは空白で埋め、エディタでは触らない。"""
        def make(_line, i0, i1, lack):
            if lack and not self._rect_fixed_rows:
                return None
            new = " " * round(lack) + text
            return i0, i1, new, i0 + len(new), i0 + len(new)
        self._rect_edit(make)

    def block_indent(self) -> None:
        """Tab。選んだ文字は消さず、範囲の左へタブを入れる。幅のある
        選択は残るので、続けて押せばもう1段下がる。"""
        # 幅のある選択では、文字を1つも含まない行(短い行・タブの内側)
        # は触らない(秀丸と同じ)。
        wide = any(i0 != i1 for _r, _t, i0, i1, _l in self._rect_spans())

        def make(_line, i0, i1, lack):
            if lack or (wide and i0 == i1):
                return None
            if wide:
                return i0, i0, "\t", i0, i1 + 1
            return i0, i0, "\t", i0 + 1, i0 + 1
        self._rect_edit(make)

    def block_unindent(self) -> None:
        """Shift+Tab。範囲の左の端にあるタブ1つ(無ければ、タブ1つ分
        までの半角スペース)を消す。"""
        width = max(1, round(getattr(self, "_rect_tab", TAB_WIDTH)))

        def make(line, i0, i1, lack):
            if lack:
                return None
            if line[i0:i0 + 1] in ("\t", " "):
                n = 1
                if line[i0] == " ":
                    while n < width and line[i0 + n:i0 + n + 1] == " ":
                        n += 1
                return i0, i0 + n, "", i0, max(i0, i1 - n)
            if i0 == i1 and line[i0 - 1:i0] == "\t":
                return i0 - 1, i0, "", i0 - 1, i0 - 1
            return None
        self._rect_edit(make)

    def block_delete(self, backward: bool) -> None:
        """矩形の範囲を消す。幅0なら BS/Del として前後1文字を全行で
        消す(行頭・行末を越えて行をつなぐことはしない)。"""
        wide = any(i0 != i1 for _r, _t, i0, i1, _l in self._rect_spans())

        def make(line, i0, i1, lack):
            if lack:
                return None
            if wide:
                return i0, i1, "", i0, i0
            if backward:
                return (i0 - 1, i0, "", i0 - 1, i0 - 1) if i0 else None
            return (i0, i0 + 1, "", i0, i0) if i0 < len(line) else None
        self._rect_edit(make)

    def block_paste(self, text: str) -> None:
        """矩形への貼り付け。1行なら全行へ、複数行なら行ごとに配る
        (短い行は空白で埋めて桁をそろえる)。

        複数行が矩形の行数より多いときは、fixed_rows なら余りを
        捨て、そうでなければ行を足して配る。"""
        rng = self.block_range()
        if rng is None:
            return
        parts = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
        if len(parts) > 1 and parts[-1] == "":
            parts.pop()     # 末尾の改行(行ごとのコピー)は行に数えない
        if len(parts) <= 1:
            self.block_insert_text(parts[0])
            return
        first, last, d0, _d1 = rng
        doc = self.document()
        cursor = self.textCursor()
        cursor.beginEditBlock()
        try:
            for row, line, i0, i1, lack in self._rect_spans():
                i = row - first
                piece = parts[i] if i < len(parts) else ""
                self._rect_cursor(row, line, i0, i1).insertText(
                    " " * round(lack) + piece)
            extra = parts[last - first + 1:]
            if extra and not self._rect_fixed_rows:
                # 行が足りない分は、末尾の行の下へ新しい行を足す。
                # 新しい行は左桁まで空白で埋めて、その桁から配る。
                c = QTextCursor(doc.findBlockByNumber(last))
                c.movePosition(QTextCursor.EndOfBlock)
                for piece in extra:
                    c.insertBlock()
                    c.insertText(" " * round(d0) + piece)
        finally:
            cursor.endEditBlock()
        self.clear_block_selection()

    def paste_rect_at_cursor(self, text: str) -> None:
        """矩形でコピーしたものを、選択なしで貼る。カーソルの桁から
        下の行へ順に入れる(足りない行は足す)。"""
        cursor = self.textCursor()
        block = cursor.block()
        col = self._rect_table(block.text())[self._char_index(cursor)]
        row = block.blockNumber()
        parts = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
        last = min(row + len(parts), self.document().blockCount()) - 1
        self.set_block_selection((row, col), (last, col))
        if len(parts) > 1:
            self.block_paste(text)
        else:
            self.block_insert_text(text)
            self.clear_block_selection()

    @staticmethod
    def _char_index(cursor) -> int:
        """カーソルの行内の位置を、文字単位で。"""
        raw = cursor.block().text().encode("utf-16-le", "surrogatepass")
        return len(raw[:cursor.positionInBlock() * 2]
                   .decode("utf-16-le", "surrogatepass"))

    def _block_newline(self) -> None:
        """Enter。範囲を消して、先頭の行だけ改行する(秀丸と同じ)。"""
        spans = self._rect_spans()
        cursor = self.textCursor()
        cursor.beginEditBlock()
        try:
            for n, (row, text, i0, i1, _lack) in enumerate(reversed(spans)):
                c = self._rect_cursor(row, text, i0, i1)
                c.removeSelectedText()
                if n == len(spans) - 1:
                    c.insertBlock()
                    target = c.position()
        finally:
            cursor.endEditBlock()
        self.clear_block_selection()
        if spans:
            cursor.setPosition(target)
            self.setTextCursor(cursor)

    def _leave_block(self) -> None:
        """矩形を解いて、カーソルを矩形の動かしていた側の角へ置く。"""
        row = self._block[2]
        for r, text, i0, i1, _lack in self._rect_spans():
            if r == row:
                i = (i1 if self._multi is not None
                     or self._block[3] >= self._block[1] else i0)
                cursor = self.textCursor()
                cursor.setPosition(
                    self._rect_cursor(r, text, i, i).position())
                self.setTextCursor(cursor)
        self.clear_block_selection()

    def rect_extend_key(self, event) -> bool:
        """矢印キーで矩形を広げる。Alt+Shift+矢印はカーソルの位置から
        矩形を始め、矩形があれば Shift+矢印でも伸び縮みする。"""
        key = event.key()
        mods = event.modifiers()
        if (key not in _ARROWS or not mods & Qt.ShiftModifier
                or mods & (Qt.ControlModifier | Qt.MetaModifier)
                or self._multi is not None):
            return False
        if self._block is None:
            if not mods & Qt.AltModifier:
                return False
            cursor = self.textCursor()
            col = self._rect_table(
                cursor.block().text())[self._char_index(cursor)]
            self._block = [cursor.blockNumber(), col] * 2
        row, col = self._block[2], self._block[3]
        if key == Qt.Key_Up:
            row = max(0, row - 1)
        elif key == Qt.Key_Down:
            row = min(self.document().blockCount() - 1, row + 1)
        else:
            cols = self._rect_table(
                self.document().findBlockByNumber(row).text())
            if key == Qt.Key_Right:
                col = next((c for c in cols if c > col + _EPS), col + 1)
            else:
                inside = [c for c in cols if c < col - _EPS]
                col = (max(0, col - 1) if col > cols[-1] + 1
                       else inside[-1] if inside else 0)
        self._block[2], self._block[3] = row, col
        block = self.document().findBlockByNumber(row)
        cursor = QTextCursor(block)
        cursor.setPosition(block.position() + _u16(
            block.text()[:self.rect_index_at(block.text(), col)]))
        self.setTextCursor(cursor)      # 見える所まで送る
        self._on_rect_changed()
        return True

    # --- マウス ---
    def mousePressEvent(self, event):  # noqa: N802  Qt の上書き
        if (event.button() == Qt.LeftButton
                and event.modifiers() & Qt.AltModifier):
            cursor = self.cursorForPosition(event.pos())
            anchor = self._rect_point(event.pos())
            self._multi = None
            self._rect_origin = None
            self._block = [anchor[0], anchor[1], anchor[0], anchor[1]]
            self._block_drag = True
            plain = QTextCursor(cursor)
            plain.clearSelection()
            self.setTextCursor(plain)
            self._on_rect_changed()
            event.accept()
            return
        if self._block is not None and not (event.modifiers() & Qt.AltModifier):
            self.clear_block_selection()
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):  # noqa: N802  Qt の上書き
        if self._block_drag:
            self._drag_pos = event.pos()
            self._extend_block(self._drag_pos)
            if self.viewport().rect().contains(self._drag_pos):
                self._scroll_timer.stop()
            elif not self._scroll_timer.isActive():
                self._scroll_timer.start()
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):  # noqa: N802  Qt の上書き
        if self._block_drag:
            self._block_drag = False
            self._scroll_timer.stop()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def _extend_block(self, pos) -> None:
        """矩形の端を pos(欄の座標)の文字へ。欄の外なら欄の縁で測る。"""
        rect = self.viewport().rect()
        inside = QPoint(min(max(pos.x(), rect.left()), rect.right()),
                        min(max(pos.y(), rect.top()), rect.bottom()))
        self._block[2], self._block[3] = self._rect_point(inside)
        self._on_rect_changed()

    def _rect_point(self, pos):
        """欄の座標 → (行, 桁)。行末より右は、文字が無くても桁として
        数える(短い行を通っても矩形の幅が縮まないように)。"""
        cursor = self.cursorForPosition(pos)
        col = self._rect_table(cursor.block().text())[
            self._char_index(cursor)]
        if cursor.atBlockEnd():
            beyond = pos.x() - self.cursorRect(cursor).x()
            if beyond > 0:
                col = round(col + beyond / self._rect_half())
        return cursor.blockNumber(), col

    def _auto_scroll(self) -> None:
        """矩形のドラッグ中にマウスが欄の外にあれば、その向きへ
        送って端を伸ばす。離れているほど速く送る(縦は行、横は
        およそ文字の幅の単位)。"""
        if not self._block_drag or self._drag_pos is None or self._block is None:
            self._scroll_timer.stop()
            return
        rect = self.viewport().rect()
        pos = self._drag_pos
        dy = (pos.y() - rect.bottom() if pos.y() > rect.bottom()
              else pos.y() - rect.top() if pos.y() < rect.top() else 0)
        dx = (pos.x() - rect.right() if pos.x() > rect.right()
              else pos.x() - rect.left() if pos.x() < rect.left() else 0)
        if not dx and not dy:
            self._scroll_timer.stop()
            return
        if dy:
            bar = self.verticalScrollBar()
            bar.setValue(bar.value() + (1 + abs(dy) // 20) * (1 if dy > 0 else -1))
        if dx:
            bar = self.horizontalScrollBar()
            step = QFontMetrics(self.font()).horizontalAdvance("0")
            bar.setValue(bar.value() + step * (1 + abs(dx) // 20) * (1 if dx > 0 else -1))
        self._extend_block(pos)

    # --- キー ---
    def block_key(self, event) -> bool:
        """矩形が生きている間のキー。処理したら True。

        英数の直接入力は全行に行き渡る(IME の入力は通常のカーソル
        位置に入るので、矩形の対象外)。矢印キーなどは矩形を解いて
        通常の動きへ。"""
        key = event.key()
        mods = event.modifiers()
        if key == Qt.Key_Escape:
            self._leave_block()
            return True
        if self.rect_extend_key(event):
            return True
        if key in _MOVES:
            self._leave_block()
            return False
        if key in (Qt.Key_Return, Qt.Key_Enter) and not mods & ~(
                Qt.KeypadModifier | Qt.ShiftModifier):
            if not self._rect_fixed_rows:
                self._block_newline()
            return True
        if key == Qt.Key_Backspace:
            self.block_delete(backward=True)
            return True
        if key == Qt.Key_Delete:
            self.block_delete(backward=False)
            return True
        if mods & Qt.ControlModifier:
            if key == Qt.Key_C:
                self._rect_copy()
                return True
            if key == Qt.Key_X:
                self._rect_copy()
                self.block_delete(backward=True)
                return True
            if key == Qt.Key_V:
                text = QGuiApplication.clipboard().text()
                if text:
                    self.block_paste(text)
                return True
            self.clear_block_selection()
            return False
        if mods & (Qt.AltModifier | Qt.MetaModifier):
            self.clear_block_selection()
            return False
        text = event.text()
        if key == Qt.Key_Backtab or (
                key == Qt.Key_Tab and mods & Qt.ShiftModifier):
            self.block_unindent()
            return True
        if key == Qt.Key_Tab or text == "\t":
            self.block_indent()
            return True
        if text and all(c.isprintable() or c == "\u3000" for c in text):
            self.block_insert_text(text)
            return True
        self.clear_block_selection()
        return False
