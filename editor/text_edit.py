# editor/text_edit.py
# エディタの本文ウィジェット。QPlainTextEdit に、行番号エリアと
# Ctrl+ホイールでのフォントサイズ変更、矩形選択(rect_edit の共用
# 部品。こちらの矩形は行を足せる)を足したもの。
#
# 行番号エリアは Qt の定番の作り(CodeEditor の例と同じ): エディタの
# 左端に細い帯を置き、viewport の余白で本文をずらす。スクロールと
# 再描画は updateRequest に追随する。
#
# 第3段で足した表示:
#   - 現在行の強調(薄い背景)。矩形のハイライトと同じ extra
#     selections の口に相乗りする(矩形側の差し替えに消されないよう、
#     まとめて出し直す _refresh_extra_selections が唯一の出口)
#   - 不可視文字の表示(タブ・スペース・全角スペース・改行を記号で
#     描く)。描画だけの話で、文書の内容は変えない
#   - 配色(editor/colors.py の組)をパレットと各部の色へ反映する
#   - 編集マーク: 開いて(または保存して)から編集した行の行番号を
#     別の色で描く。マークの追随は改行種別の控えと同じく
#     contentsChange で行い、基準化(開く・保存)は窓が
#     clear_edited_lines で行う
#   - ブックマーク: 印を付けた行の行番号のわきに ● を描く(編集
#     マーク=行番号の文字色 とは別物の記号なので、両方付いた行でも
#     見分けられる)。印の追随も contentsChange。編集マークと違い
#     保存では消えず、文書を開き直す・新規にするときだけ窓が
#     clear_bookmarks で消す(ファイルには保存しない)
#
# キーの通知(窓側がマクロ記録と F4 のために受ける):
#   move_key(命令名, 選択を広げるか) … Home / End / 矢印などの素の
#     移動キー。本文の動き自体は Qt の標準のまま(こちらでは実行
#     しない)。記録側は「起きたこと」として控えるだけ。
#   undo_redo_started / undo_redo_finished … Ctrl+Z / Ctrl+Y の
#     前後。文書の変化を記録から外すために、窓側が印を立てる。
import sys

from PySide6.QtCore import QEvent, QMimeData, QRect, QSize, Qt, Signal
from PySide6.QtGui import (
    QAction,
    QColor,
    QFont,
    QFontMetrics,
    QGuiApplication,
    QInputMethodEvent,
    QKeyEvent,
    QKeySequence,
    QPainter,
    QPalette,
    QTextCharFormat,
    QTextCursor,
)
from PySide6.QtWidgets import QPlainTextEdit, QStyle, QTextEdit, QWidget

import rect_edit
from editor import colors as colormod
from editor import document as docmod
from editor import wordnav
from editor.highlighter import url_spans
from editor.multi_cursor import MultiCursorMixin
from editor.view_parts import Ruler

# 移動キー → 命令名(keymap・マクロと共通の命令層の名前)。
_MOVE_KEYS = {
    Qt.Key.Key_Home: "move_line_start",
    Qt.Key.Key_End: "move_line_end",
    Qt.Key.Key_Up: "move_line_up",
    Qt.Key.Key_Down: "move_line_down",
    Qt.Key.Key_Left: "move_char_left",
    Qt.Key.Key_Right: "move_char_right",
}

# Ctrl と組の移動キー → 命令名。Qt の標準の動き(単語単位・文書の
# 端)は、再生側の QTextCursor の動き(WordLeft / WordRight /
# Start / End)と一致するので、_MOVE_KEYS と同じ作法(控えだけ
# 残して、動きは標準に任せる)が使える。
_CTRL_MOVE_KEYS = {
    Qt.Key.Key_Left: "move_word_left",
    Qt.Key.Key_Right: "move_word_right",
    Qt.Key.Key_Home: "move_document_start",
    Qt.Key.Key_End: "move_document_end",
}

# 修飾キーそのもの。矩形選択が生きている間は、単独の押下で矩形を
# 解かない(Shift+F7 のように、組み合わせの最初の Shift だけで
# 矩形が消えてしまうため。block_key は修飾キー単独でも矩形を
# 解く作りなので、EDDy 側で先に受ける)。
_MODIFIER_KEYS = frozenset({
    Qt.Key.Key_Shift,
    Qt.Key.Key_Control,
    Qt.Key.Key_Alt,
    Qt.Key.Key_Meta,
    Qt.Key.Key_AltGr,
})

# Ctrl+ホイールのフォントの大きさの範囲。設定画面の範囲
# (editor/ext_settings.py の FONT_SIZE_MIN / FONT_SIZE_MAX)と
# 揃える。ホイールで変えた大きさは設定へ書き戻すので、範囲が
# 狭いと設定画面で選んだ大きさ(例: 48pt)が1ノッチで潰れて
# しまう。1ノッチ1pt なので、広げても大きく飛ぶことはない。
# 一致は tests/test_editor_ext_settings.py で見張る。
FONT_SIZE_MIN = 6
FONT_SIZE_MAX = 72
# フォントの大きさが取れないとき(Pixel 指定等)の代わりの起点。
FALLBACK_FONT_SIZE = 10

# IME の変換対象の文節の色(配色によらず読める濃い青地に白)。
PREEDIT_TARGET_BACKGROUND = "#1f5fbf"
PREEDIT_TARGET_FOREGROUND = "#ffffff"

# タブ幅(文字数)の指定が無いときの表示幅。Qt の既定(80 ピクセル)は
# 文字の桁の途中で止まり、矩形や桁合わせがずれるので、秀丸と同じ
# 半角8文字にする。
DEFAULT_TAB_WIDTH = 8

# 行番号エリアの色は配色(editor/colors.py)が持つ。標準の組の値が
# 従来の (242,242,242) / (144,144,144) と同じにしてある。


# 改行の種別 → 行末に描く記号。どれも1文字で、CR と LF を分けて
# 出す(混在した文書でも種類が見分けられること)。CRLF は以前
# 「←↓」の2文字で幅を取って煩わしかったため、エンターキーの
# 印として定番の ↵(U+21B5)に替えた。↓ と ← は MS Gothic に
# ある矢印で、↵ は本文フォントに字形が無い場合、Qt のフォント
# フォールバックで補われる。
NEWLINE_GLYPHS = {"\r\n": "↵", "\n": "↓", "\r": "←"}
# 文書の末尾(最後のブロックの末尾)に出す印。小さい字で描く。
EOF_MARK = "EOF"

# カーソルが動くたびに相手の括弧を探す範囲(文字数)。
BRACKET_SCAN_LIMIT = 20000

# カラーマーカーの色(名前, 背景)。
MARKER_COLORS = (("黄", "#fff27a"), ("緑", "#b5f0a5"), ("水色", "#a5e6f5"),
                 ("桃", "#ffc2dc"), ("橙", "#ffcf96"))

# ブックマークのある行に、行番号のわきへ描く印。
BOOKMARK_GLYPH = "●"


def wrap_right_margin(available_width, char_width, document_margin, column):
    """桁数で折り返すための右余白(ピクセル)を計算する純粋関数。

    QPlainTextEdit には桁数指定の折り返しが無いので、右に余白を
    取って本文の見える幅を狭める。available_width は「余白を変えても
    動かない幅」(窓全体の幅から行番号エリア・スクロールバー・枠を
    引いたもの)を渡すこと。今の viewport の幅を基準にすると、余白を
    変えるたびに基準自体が動き、resizeEvent と行ったり来たりして
    プロセスごと落ちる(スタックオーバーフロー。レビュー
    req-20261113-109 の指摘)。
    目標は「本文の幅 = column × char_width + 文書の余白(両側)」。
    桁数が無い・文字幅が取れない・幅が足りないときは 0。"""
    if not column or column <= 0 or char_width <= 0:
        return 0
    target = column * char_width + 2 * document_margin
    return max(0, int(round(available_width - target)))


class LineNumberArea(QWidget):
    """行番号を描く帯。描画そのものはエディタ側が持つ(本文のブロック
    形状が要るため)。"""

    def __init__(self, edit):
        super().__init__(edit)
        self._edit = edit

    def sizeHint(self):  # noqa: N802  Qt の上書き
        return QSize(self._edit.line_number_area_width(), 0)

    def paintEvent(self, event):  # noqa: N802  Qt の上書き
        self._edit.paint_line_number_area(event)

    def wheelEvent(self, event):  # noqa: N802  Qt の上書き
        # 行番号エリアの上のホイールも、本文と同じスクロールに
        # する。エリアが受けたホイールは、親への伝播だけに任せる
        # と届かないことがあるため、明示的に本文へ回す(件4と同系)。
        self._edit.wheelEvent(event)


# 改行種別の履歴(_TrackingState の kinds_undo_stack)に積む上限。
# 1要素が文書全体の種別の並びを2つ持つので、際限なく積むと大きな
# 文書でメモリを食う。上限を越えた古い分は捨て、捨てた分の undo は
# 追随の計算(従来の動き)に倒れる。
_KINDS_HISTORY_LIMIT = 200


class _TrackingState:
    """文書の変化に追随する控えの置き場(改行種別・編集マーク・
    ブックマーク)。

    本文ウィジェットではなくこちらに持つのは、分割表示で2つの本文
    が1つの文書(QTextDocument)を見るときに、両方が同じ控えを
    見て描けるようにするため。追随の計算(contentsChange への反応)
    は文書に付いた1枚目の本文だけが行い(adopt_shared_document)、
    2枚目は同じ置き場を読むだけにする。追随を両方が行うと、基準の
    ブロック数を二重に進めてしまい、計算が壊れる。"""

    def __init__(self):
        # 行ごとの改行種別の控え(開いた文書の元の並び。表示専用)。
        self.line_newlines = None
        # 控えが無い・足りない行を描くときの改行(文書の改行設定)。
        self.default_newline = "\r\n"
        # 貼り付けの最中だけ置く、貼るテキストの改行種別の並び
        # (追随が、挿入された改行の種別として拾う)。
        self.paste_kinds = None
        # 改行種別の並びの履歴(undo/redo で種別も元に戻すための
        # 控え)。要素は (変更前の並び, 変更後の並び, 位置, 削除
        # 文字数, 追加文字数)で、種別の並びが変わった編集のたびに
        # undo 側へ積む。undo/redo の判定は _follow_kinds_history
        # が変化の幾何の鏡写しで見る。
        self.kinds_undo_stack = []
        self.kinds_redo_stack = []
        # 編集マーク(ブロック番号の組)と、直前の contentsChange
        # 時点のブロック数(増減の切り分け用)。
        self.edited_lines = set()
        self.edited_base_count = 1
        # 最後に編集した位置(読み込みからまだ編集していなければ None)。
        self.last_edit = None
        # カラーマーカー: (範囲のカーソル, 色の番号) の並び。範囲は文書の
        # カーソルで持つので、編集しても付いてくる。
        self.markers = []
        # ブックマーク(ブロック番号の組)と、同じくブロック数の控え。
        self.bookmarks = set()
        self.bookmarks_base_count = 1


class TextEdit(MultiCursorMixin, rect_edit.RectEditMixin, QPlainTextEdit):
    """エディタの本文。font_size_changed には、Ctrl+ホイールで変わった
    あとの大きさ(pt)が流れる(窓側が設定へ保存する)。move_key には
    移動キーの命令名と「選択を広げるか」が流れる(窓側がマクロ記録の
    材料にする。本文は標準のまま動く)。unrecorded_move は、Ctrl+矢印
    など命令で表せない移動が起きた合図。mouse_pressed はマウスが
    押された合図(どちらも、記録中に起きたら窓側が利用者へ知らせる)。
    focused は、フォーカスが入った合図(分割表示で「現在のペイン」
    を切り替えるために、ビューが受ける)。command_key には、
    命令層で実行すべきキーの命令名と「選択を広げるか」が流れる
    (PageUp / PageDown / Ctrl+A。行数や選択の扱いが命令側にある
    ため、標準には任せず窓が実行する)。"""

    font_size_changed = Signal(int)
    move_key = Signal(str, bool)
    command_key = Signal(str, bool)
    unrecorded_move = Signal()
    mouse_pressed = Signal()
    undo_redo_started = Signal()
    undo_redo_finished = Signal()
    focused = Signal()
    url_activated = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._line_numbers = True
        self.open_urls = False      # ダブルクリックで URL を開くか
        self.auto_indent = False    # 改行で字下げを引き継ぐか(窓が決める)
        self._wrap_column = None
        # タブの表示幅(半角の文字数)。None は既定の8文字
        # 触らない(距離を設定しない)。
        self._tab_width = None
        self._updating_margins = False
        # 追随する控え(改行種別・編集マーク・ブックマーク)は置き場
        # (_TrackingState)に持つ。分割表示の2枚目は、1枚目の置き場
        # を共有する(adopt_shared_document)。
        self._state = _TrackingState()
        self.document().contentsChange.connect(self._track_line_newlines)
        self._state.edited_base_count = self.document().blockCount()
        self.document().contentsChange.connect(self._track_edited_lines)
        self._state.bookmarks_base_count = self.document().blockCount()
        self.document().contentsChange.connect(self._track_bookmarks)
        self._wheel_remainder = 0.0
        self._area = LineNumberArea(self)
        self._ruler = Ruler(self)
        self._ruler.hide()
        self._ruler_on = False
        self._bracket_match = False
        self.sync_base = (0, 0)     # 同時スクロールの基準(窓が使う)
        self.blockCountChanged.connect(self._update_area_width)
        self.updateRequest.connect(self._on_update_request)
        # スクロールバーの出入りで本文の幅が変わったら、桁数折り返し
        # の余白を計算し直す(計算の基準は窓全体の幅なので安定)。
        self.verticalScrollBar().rangeChanged.connect(
            lambda *_args: self._update_area_width())
        self._update_area_width()
        # エディタの矩形は、貼り付けで行が足りなければ足せる。
        self.init_rect_selection(fixed_rows=False, measured=True)
        self._refresh_tab_stop()
        # 表示(第3段)。配色は既定(標準)で始め、窓が設定の組で上書きする。
        self._show_invisibles = False
        self._current_line_enabled = True
        self._scheme = colormod.get_scheme(colormod.DEFAULT_SCHEME)
        self._current_line_color = QColor(self._scheme["current_line"])
        self._invisible_color = QColor(self._scheme["invisible"])
        self._area_background = QColor(
            self._scheme["line_number_background"])
        self._area_foreground = QColor(
            self._scheme["line_number_foreground"])
        self._edited_color = QColor(
            self._scheme["line_number_edited_foreground"])
        self._bookmark_color = QColor(
            self._scheme["line_number_bookmark_foreground"])
        # 検索の一致箇所の色付け(窓が範囲を渡す。現在のヒットは
        # 選択の色で見分けるため、窓側で除いてある)。
        self._match_color = QColor(self._scheme["search_match"])
        self._match_spans = []
        self._match_selections = []
        self.cursorPositionChanged.connect(self._refresh_extra_selections)
        self.cursorPositionChanged.connect(self._ruler.update)
        self.cursorPositionChanged.connect(self._on_current_line_moved)

    def focusInEvent(self, event):  # noqa: N802  Qt の上書き
        super().focusInEvent(event)
        self.focused.emit()

    # ---------------------------------------------------------------
    # 分割表示(1つの文書を2つの本文で見る)
    # ---------------------------------------------------------------
    def tracking_state(self):
        """追随する控えの置き場(_TrackingState)。分割表示の2枚目と
        共有するために渡す。"""
        return self._state

    def adopt_shared_document(self, document, state):
        """別の本文と文書(QTextDocument)と控えの置き場を共有する
        (分割表示の2枚目として使うときに、ビューから呼ばれる)。

        自分の文書は手放して、引数の文書を表示する。追随の計算は
        文書に付いた1枚目が行うので、自分の追随(contentsChange への
        接続)は外す。控えは引数の置き場に差し替えるので、行番号・
        編集マーク・ブックマークの描画は1枚目とそろう。"""
        old = self.document()
        if old is not document:
            for slot in (self._track_line_newlines,
                         self._track_edited_lines,
                         self._track_bookmarks):
                try:
                    old.contentsChange.disconnect(slot)
                except (RuntimeError, TypeError):
                    pass
        self._state = state
        if old is not document:
            self.setDocument(document)

    def refresh_line_number_area(self):
        """行番号エリアを描き直す。

        控えを共有する相手のペインで、文書を変えない操作(保存に
        伴う編集マークの消去、ブックマークの付け外し)が起きたとき、
        こちらの描画も合わせ直すためにビューから呼ばれる。"""
        self._area.update()

    def _on_rect_changed(self) -> None:
        self._refresh_extra_selections()

    def _refresh_extra_selections(self):
        """extra selections の唯一の出口。矩形のハイライトと現在行の
        強調と検索の一致箇所を合わせて出し直す(片方の更新でもう
        片方が消えないよう)。一致箇所は一番上(現在行の背景に
        埋もれないよう、最後)に重ねる。"""
        selections = self._marker_selections()
        selections.extend(self.rect_extra_selections())
        selections.extend(self._match_selections)
        selections.extend(self._bracket_selections())
        selections.extend(self.multi_extra_selections())
        QPlainTextEdit.setExtraSelections(self, selections)

    def _background_selection(self, cursor, color):
        selection = QTextEdit.ExtraSelection()
        selection.format.setBackground(QColor(color))
        selection.cursor = cursor
        return selection

    # ---------------------------------------------------------------
    # 対応する括弧の強調・カラーマーカー
    # ---------------------------------------------------------------
    def set_bracket_match(self, enabled):
        self._bracket_match = bool(enabled)
        self._refresh_extra_selections()

    def _bracket_selections(self):
        cursor = self.textCursor()
        if not self._bracket_match or cursor.hasSelection():
            return []
        pair = wordnav.matching_bracket(
            self.document(), cursor.position(), limit=BRACKET_SCAN_LIMIT)
        selections = []
        for position in pair or ():
            spot = QTextCursor(self.document())
            spot.setPosition(position)
            spot.setPosition(position + 1, QTextCursor.MoveMode.KeepAnchor)
            selections.append(self._background_selection(
                spot, self._scheme["bracket_match"]))
        return selections

    def _marker_selections(self):
        # 中身が消えたマーカーは、ここで捨てる。
        self._state.markers = [
            item for item in self._state.markers if item[0].hasSelection()]
        return [self._background_selection(
                    cursor, MARKER_COLORS[index % len(MARKER_COLORS)][1])
                for cursor, index in self._state.markers]

    def markers(self):
        """カラーマーカーの (開始, 終了, 色の番号)。文書の前から順。"""
        return sorted(
            (cursor.selectionStart(), cursor.selectionEnd(), index)
            for cursor, index in self._state.markers if cursor.hasSelection())

    def add_marker(self, start, end, index):
        self.remove_markers(start, end)
        cursor = QTextCursor(self.document())
        cursor.setPosition(start)
        cursor.setPosition(end, QTextCursor.MoveMode.KeepAnchor)
        self._state.markers.append((cursor, index))
        self._refresh_extra_selections()

    def remove_markers(self, start=None, end=None):
        """範囲に触れるマーカーを外す。範囲が無ければ全部。外した数を返す。"""
        def hit(cursor):
            return start is None or (cursor.selectionStart() <= end
                                     and start <= cursor.selectionEnd()
                                     and (start == end
                                          or cursor.selectionStart() < end
                                          and start < cursor.selectionEnd()))
        kept = [item for item in self._state.markers if not hit(item[0])]
        count = len(self._state.markers) - len(kept)
        self._state.markers = kept
        self._refresh_extra_selections()
        return count

    # ---------------------------------------------------------------
    # ルーラー
    # ---------------------------------------------------------------
    def set_ruler_visible(self, visible):
        self._ruler_on = bool(visible)
        self._ruler.setVisible(self._ruler_on)
        self._update_area_width()
        self._place_side_widgets()

    def ruler_visible(self):
        return self._ruler_on

    def _ruler_height(self):
        return self._ruler.height_hint() if self._ruler_on else 0

    def _place_side_widgets(self):
        contents = self.contentsRect()
        top = self._ruler_height()
        self._ruler.setGeometry(
            contents.left(), contents.top(), contents.width(), top)
        self._area.setGeometry(QRect(
            contents.left(), contents.top() + top,
            self.line_number_area_width(), contents.height() - top))

    # ---------------------------------------------------------------
    # 検索の一致箇所の色付け(範囲の計算は窓が持つ)
    # ---------------------------------------------------------------
    def set_match_highlights(self, spans):
        """一致箇所の範囲 (開始, 終了) の並びを設定する。

        位置は QTextCursor の単位(UTF-16)。幅の無い一致(空マッチ)
        は色を付けられないので落とす。並びが変わらなければ何も
        しない(カーソル移動のたびの出し直しで、作り直しが走ら
        ないように)。"""
        spans = [(int(start), int(end)) for start, end in spans
                 if end > start]
        if spans == self._match_spans:
            return
        self._match_spans = spans
        self._rebuild_match_selections()
        self._refresh_extra_selections()

    def match_highlights(self):
        """いま色を付けている範囲の並び(テスト・確認用)。"""
        return list(self._match_spans)

    def _rebuild_match_selections(self):
        """範囲の並びから ExtraSelection の並びを作り直す。

        カーソル移動のたびに _refresh_extra_selections が呼ばれる
        ため、ここで作ったものを貯めて使い回す。"""
        selections = []
        for start, end in self._match_spans:
            selection = QTextEdit.ExtraSelection()
            selection.format.setBackground(self._match_color)
            cursor = QTextCursor(self.document())
            cursor.setPosition(start)
            cursor.setPosition(end, QTextCursor.MoveMode.KeepAnchor)
            selection.cursor = cursor
            selections.append(selection)
        self._match_selections = selections

    # ---------------------------------------------------------------
    # 配色
    # ---------------------------------------------------------------
    def apply_colors(self, scheme):
        """editor/colors.py の配色の組を、パレットと各部の色へ反映する。"""
        self._scheme = dict(scheme)
        palette = self.palette()
        palette.setColor(QPalette.ColorRole.Base,
                         QColor(scheme["background"]))
        palette.setColor(QPalette.ColorRole.Text,
                         QColor(scheme["foreground"]))
        palette.setColor(QPalette.ColorRole.Highlight,
                         QColor(scheme["selection_background"]))
        palette.setColor(QPalette.ColorRole.HighlightedText,
                         QColor(scheme["foreground"]))
        self.setPalette(palette)
        self._current_line_color = QColor(scheme["current_line"])
        self._match_color = QColor(scheme["search_match"])
        self._rebuild_match_selections()
        self._invisible_color = QColor(scheme["invisible"])
        self._area_background = QColor(scheme["line_number_background"])
        self._area_foreground = QColor(scheme["line_number_foreground"])
        self._edited_color = QColor(
            scheme["line_number_edited_foreground"])
        self._bookmark_color = QColor(
            scheme["line_number_bookmark_foreground"])
        self._refresh_extra_selections()
        self._area.update()
        self.viewport().update()

    def color_scheme(self) -> dict:
        return dict(self._scheme)

    # ---------------------------------------------------------------
    # 現在行の強調
    # ---------------------------------------------------------------
    def current_line_enabled(self) -> bool:
        return self._current_line_enabled

    def set_current_line_enabled(self, enabled):
        enabled = bool(enabled)
        if enabled == self._current_line_enabled:
            return
        self._current_line_enabled = enabled
        self._refresh_extra_selections()
        self._on_current_line_moved()

    # ---------------------------------------------------------------
    # 不可視文字の表示(描画だけ。本文は変えない)
    # ---------------------------------------------------------------
    def show_invisibles(self) -> bool:
        return self._show_invisibles

    def set_show_invisibles(self, visible):
        visible = bool(visible)
        if visible == self._show_invisibles:
            return
        self._show_invisibles = visible
        self.viewport().update()

    def set_line_newlines(self, kinds, default_newline=None):
        """行ごとの改行種別の控えを据える(窓が開く・保存のたびに渡す)。

        kinds はブロック番号と同じ並びで、値は改行そのもの
        ("\\r\\n" / "\\n" / "\\r")か、改行が無い行は None。据えた後の
        編集には _track_line_newlines が追随させる。それでも控えが
        無い行は default_newline(文書の改行設定)で描く。描画だけの
        話で、文書の内容には触らない。"""
        self._state.line_newlines = list(kinds) if kinds is not None else None
        # 基準を作り直したら、種別の履歴は古い文書のものなので捨てる
        # (据え直した並びを起点に、また積み直す)。
        self._state.kinds_undo_stack.clear()
        self._state.kinds_redo_stack.clear()
        if default_newline:
            self._state.default_newline = default_newline
        if self._show_invisibles:
            self.viewport().update()

    def line_newlines(self):
        """行ごとの改行種別の控えの写し。控えが無ければ None。

        編集への追随(_track_line_newlines)を受けた今の並びなので、
        保存のときに「いま混在しているか」の判定と、「混在のまま」
        書くときの材料に使う(窓が保存の直前に読み取る)。"""
        if self._state.line_newlines is None:
            return None
        return list(self._state.line_newlines)

    def _track_line_newlines(self, position, chars_removed, chars_added):
        """文書の変化に、改行種別の控えを追随させる。

        控えはブロック番号と対応する並びなので、行を足す・消す・
        並べ替えると、そのままでは記号がずれる。contentsChange
        (位置・削除文字数・追加文字数)から、変わった範囲のブロック
        だけを作り直す:
          - 挿入された改行で終わる行は、挿入テキスト自身の種別
            (貼り付けのときだけ insertFromMimeData が置き場の
            paste_kinds に控えておく)か、無ければ文書の改行設定で
            描く。キー
            入力で増えた行は文書の改行設定になる
          - 範囲の最後の行は、元の並びで範囲の最後だった行の種別を
            引き継ぐ。範囲より後ろの行の種別は、そのまま後ろへ
            ずれる(削除で行が消えても、残りの行の記号は合う)
        元に戻す・やり直しのときは、この作り直しだけでは戻した行の
        改行種別そのものまでは復元できない(文書側に残っていない)。
        そこで、種別の並びが変わった編集は履歴に控えておき、
        undo/redo と分かる変化では控えた並びをそのまま戻す
        (_follow_kinds_history)。"""
        old = self._state.line_newlines
        if old is None or (chars_removed == 0 and chars_added == 0):
            return
        doc = self.document()
        new_count = doc.blockCount()
        last_pos = max(0, doc.characterCount() - 1)
        first_block = doc.findBlock(min(position, last_pos))
        if not first_block.isValid():
            return
        first = first_block.blockNumber()
        end_block = doc.findBlock(min(position + chars_added, last_pos))
        last = end_block.blockNumber() if end_block.isValid() else first
        if last < first:
            last = first
        span_new = last - first + 1
        span_old = span_new - (new_count - len(old))
        if span_old < 1:
            span_old = 1
        if span_new == 1 and span_old == 1:
            return  # 行の出入りが無い変化。控えはそのまま合っている
        paste = self._state.paste_kinds
        entries = []
        for j in range(span_new):
            if j < span_new - 1:
                # 挿入された改行で終わる行。
                if paste is not None and j < len(paste):
                    entries.append(paste[j])
                else:
                    entries.append(self._state.default_newline)
            else:
                # 範囲の最後の行は、元の範囲の最後の行の種別を引き継ぐ。
                idx = first + span_old - 1
                entries.append(old[idx] if 0 <= idx < len(old) else None)
        new_kinds = old[:first] + entries + old[first + span_old:]
        if len(new_kinds) != new_count:
            # 想定外の変化への保険。長さだけはブロック数に合わせ、
            # 引き当てが壊れないことを優先する。
            if len(new_kinds) < new_count:
                tail = new_kinds[-1:] or [None]
                new_kinds = (
                    new_kinds[:-1]
                    + [self._state.default_newline] * (new_count - len(new_kinds))
                    + tail)
            else:
                new_kinds = new_kinds[:new_count - 1] + [None]
        self._state.line_newlines = self._follow_kinds_history(
            old, new_kinds, new_count,
            position, chars_removed, chars_added)
        if self._show_invisibles:
            self.viewport().update()

    def _follow_kinds_history(self, old, new_kinds, new_count,
                              position, chars_removed, chars_added):
        """改行種別の並びの履歴をたどり、undo/redo なら控えた並びを返す。

        文書(Qt)の undo/redo は、直前の編集と幾何(位置・削除文字数・
        追加文字数)が鏡写しの contentsChange を起こす(実測: 編集
        ブロックでまとめた操作でも、実行と undo でちょうど1回ずつ、
        削除と追加が入れ替わって返る)。だから、変化の幾何が履歴の
        先頭の逆向きと一致すれば元に戻す操作、その再適用と一致
        すればやり直しと分かる。Ctrl+Z・メニュー・右クリックの
        どの経路から undo しても、変化そのもので判定するので
        同じく効く(呼び出し側に印を求めない)。

        一致したときは、控えた並び(変更前 undo では、それに戻る
        並び)をそのまま採用する。ただし長さ(ブロック数)が今の
        文書と合う場合だけ(合わない控えは壊れているとみなし、
        追随で作った並びのままにする)。鏡写しと一致しない通常の
        編集は、変更前の並びを履歴へ積み、やり直しの控えは消す。
        履歴は _KINDS_HISTORY_LIMIT までで、古い分から捨てる。"""
        state = self._state
        undo_top = (state.kinds_undo_stack[-1]
                    if state.kinds_undo_stack else None)
        if (undo_top is not None
                and position == undo_top[2]
                and chars_removed == undo_top[4]
                and chars_added == undo_top[3]
                and len(undo_top[0]) == new_count):
            state.kinds_undo_stack.pop()
            state.kinds_redo_stack.append(undo_top)
            return list(undo_top[0])
        redo_top = (state.kinds_redo_stack[-1]
                    if state.kinds_redo_stack else None)
        if (redo_top is not None
                and position == redo_top[2]
                and chars_removed == redo_top[3]
                and chars_added == redo_top[4]
                and len(redo_top[1]) == new_count):
            state.kinds_redo_stack.pop()
            state.kinds_undo_stack.append(redo_top)
            return list(redo_top[1])
        if new_kinds != old:
            state.kinds_undo_stack.append(
                (list(old), list(new_kinds), position,
                 chars_removed, chars_added))
            if len(state.kinds_undo_stack) > _KINDS_HISTORY_LIMIT:
                del state.kinds_undo_stack[0]
            state.kinds_redo_stack.clear()
        return new_kinds

    def insertFromMimeData(self, source):  # noqa: N802  Qt の上書き
        """貼り付け・ドロップ。貼るテキスト自身の改行種別を、控えの
        追随(_track_line_newlines)が拾えるよう、挿入の前に切り出して
        おく。控え自体が無い(新規文書など)ときは、今ある行はすべて
        文書の改行設定だという前提で控えを作り、追随を始める。"""
        kinds = None
        text = None
        if source is not None and source.hasText():
            text = source.text()
            kinds = docmod.line_endings(text)[:-1]
        if self._state.line_newlines is None:
            count = self.document().blockCount()
            self._state.line_newlines = (
                [self._state.default_newline] * (count - 1) + [None])
        self._state.paste_kinds = kinds
        try:
            if text is not None and "\r" in text:
                # Qt の挿入は "\r\n" を二重の改行として数えてしまう
                # ことがある。本文は "\n" にそろえて入れ、改行の
                # 種別は paste_kinds の側で保つ。
                mime = QMimeData()
                mime.setText(text.replace("\r\n", "\n").replace("\r", "\n"))
                super().insertFromMimeData(mime)
            else:
                super().insertFromMimeData(source)
        finally:
            self._state.paste_kinds = None

    def selection_text_with_newlines(self, cursor=None):
        """選択範囲のテキストを、行ごとの改行種別でつないで返す。

        素の Qt のコピーと QTextCursor.selectedText() は、段落の
        区切りを "\n" にそろえてしまう。CRLF の文書からコピーすると
        LF になり、貼り付け側が「テキスト自身の種別」を拾っても
        LF でしか戻らない。控え (line_newlines) の種別でつなぎ
        直すことで、コピー・貼り付けの往復でも改行が保たれる
        (秀丸の「改行コードを区別する」に当たる動き)。
        """
        cur = cursor if cursor is not None else self.textCursor()
        if not cur.hasSelection():
            return ""
        doc = self.document()
        start = cur.selectionStart()
        end = cur.selectionEnd()
        kinds = self._state.line_newlines
        default = self._state.default_newline
        out = []
        block = doc.findBlock(start)
        while block.isValid():
            bstart = block.position()
            bend = bstart + len(block.text())
            seg_from = max(start, bstart)
            seg_to = min(end, bend)
            if seg_to > seg_from:
                out.append(block.text()[seg_from - bstart:seg_to - bstart])
            if end <= bend:
                break
            number = block.blockNumber()
            kind = (kinds[number]
                    if kinds is not None and 0 <= number < len(kinds)
                    else None)
            out.append(kind if kind in (docmod.CRLF, docmod.LF, docmod.CR)
                       else default)
            block = block.next()
        return "".join(out)

    def createMimeDataFromSelection(self):  # noqa: N802  Qt の上書き
        """コピー・切り取りで出すテキストは、行ごとの改行種別で
        つないだものにする (selection_text_with_newlines)。
        Ctrl+C・Ctrl+X・Ctrl+Insert・右クリックのコピーなど、
        Qt が内部でコピーする経路もこの差し替えを通る (実機で
        確認済み)。返すのは text だけを持つ新しい QMimeData で、
        素の mime を書き換える形にはしない (差し替えが効かない
        ことがあるため)。"""
        mime = QMimeData()
        mime.setText(self.selection_text_with_newlines())
        return mime

    def newline_glyph(self, block_number) -> str:
        """ブロック(行)を終える改行の記号。控えから種別を引き、
        無ければ文書の改行設定で決める。"""
        kind = None
        if (self._state.line_newlines is not None
                and 0 <= block_number < len(self._state.line_newlines)):
            kind = self._state.line_newlines[block_number]
        if kind is None:
            kind = self._state.default_newline
        return NEWLINE_GLYPHS.get(kind, NEWLINE_GLYPHS["\n"])

    def block_end_mark(self, block) -> str:
        """ブロックの末尾に描く印。改行があればその種別の記号、
        文書の最後のブロックなら EOF_MARK。"""
        if block.next().isValid():
            return self.newline_glyph(block.blockNumber())
        return EOF_MARK

    # ---------------------------------------------------------------
    # 編集マーク(開いて・保存してから編集した行)
    # ---------------------------------------------------------------
    def edited_lines(self):
        """編集マークの付いた行のブロック番号(昇順のリスト)。"""
        return sorted(self._state.edited_lines)

    def edited_line_color(self) -> QColor:
        """編集マークの行番号に使う色(配色の組から)。"""
        return QColor(self._edited_color)

    def clear_edited_lines(self):
        """編集マークを全部消し、いまの内容を新しい基準にする。

        窓が、文書を開いた直後と保存した直後に呼ぶ。ブロック数の
        控えもいまの文書に合わせ直す(差し替えの最中の追随で残った
        ずれを、ここで断ち切る)。"""
        self._state.edited_lines = set()
        self._state.edited_base_count = self.document().blockCount()
        self._area.update()

    def last_edit_position(self):
        """最後に編集した位置。まだ編集していなければ None。"""
        if self._state.last_edit is None:
            return None
        return min(self._state.last_edit,
                   max(0, self.document().characterCount() - 1))

    def forget_last_edit(self):
        """読み込みは編集に数えないので、読み込んだ側が忘れさせる。"""
        self._state.last_edit = None

    def indent_for_new_line(self, text):
        """新しい行の頭に入れる字下げ。自動字下げがオフなら空。"""
        if not self.auto_indent:
            return ""
        return text[:len(text) - len(text.lstrip(" \t\u3000"))]

    def _track_edited_lines(self, position, chars_removed, chars_added):
        """文書の変化に、編集マークを追随させる。

        考え方は改行種別の控え(_track_line_newlines)と同じで、
        変わった範囲(スパン)の新しい行にマークを付ける:
          - 範囲より前の行はそのまま、後ろの行は増減ぶんずれる
          - 範囲に含まれた古い行のマークは消え、代わりに新しい
            行に付く(行が消えれば、その行のマークも消える)
        例外を2つだけ置く:
          - 追加がちょうど行の境目で終わり、変化の位置も行の
            先頭だったとき(行の先頭への行ごとの貼り付け等)は、
            境目の先の行は変わっていないので範囲に含めない
          - 削除だけで行が減り、位置が行の先頭に来たとき(行ごとの
            削除)は、位置に残った行そのものは変わっていないので
            新しくは付けない。ただし、その行がもともと範囲の
            最後の行としてマークを持っていたら引き継ぐ(消えた
            行のマークが次の行へ移るのとは別の話)
        元に戻す・やり直しの変化も同じく追随する。開いた時点の
        内容に完全に戻しても、変わった行のマークは残る(保存すれば
        消える)。マークは「基準から一度でも変わった行」の印で、
        内容の比較まではしない、という単純な決め。"""
        if chars_removed == 0 and chars_added == 0:
            return
        doc = self.document()
        self._state.last_edit = position + chars_added
        new_count = doc.blockCount()
        old_count = self._state.edited_base_count
        self._state.edited_base_count = new_count
        last_pos = max(0, doc.characterCount() - 1)
        first_block = doc.findBlock(min(position, last_pos))
        if not first_block.isValid():
            return
        first = first_block.blockNumber()
        end_block = doc.findBlock(min(position + chars_added, last_pos))
        last = end_block.blockNumber() if end_block.isValid() else first
        if chars_added > 0 and end_block.isValid() \
                and position + chars_added == end_block.position() \
                and position == first_block.position():
            # 追加がちょうど行の境目で終わった。境目の先の行は
            # 変化に含まれない(上の例外1)。
            last -= 1
        if last < first:
            last = first
        span_new = last - first + 1
        delta = new_count - old_count
        span_old = span_new - delta
        if span_old < 0:
            span_old = 0
        pure_line_removal = (
            chars_added == 0 and delta < 0
            and position == first_block.position())
        updated = set()
        for line in self._state.edited_lines:
            if line < first:
                updated.add(line)
            elif line >= first + span_old:
                updated.add(line + delta)
        if pure_line_removal:
            # 範囲の最後に残った行のマークだけ引き継ぐ(例外2)。
            if first + span_old - 1 in self._state.edited_lines:
                updated.add(last)
        else:
            updated.update(range(first, last + 1))
        if updated != self._state.edited_lines:
            self._state.edited_lines = updated
            self._area.update()

    # ---------------------------------------------------------------
    # ブックマーク(開いている間だけの行の印)
    # ---------------------------------------------------------------
    def bookmarks(self):
        """ブックマークの付いた行のブロック番号(昇順のリスト)。"""
        return sorted(self._state.bookmarks)

    def bookmark_color(self) -> QColor:
        """ブックマークの印に使う色(配色の組から)。"""
        return QColor(self._bookmark_color)

    def toggle_bookmark(self, block_number) -> bool:
        """行のブックマークを付け外しする。付けたら True、外したら
        False。範囲外の行番号は何もしない(戻り値は今の状態)。"""
        if not 0 <= block_number < self.document().blockCount():
            return block_number in self._state.bookmarks
        if block_number in self._state.bookmarks:
            self._state.bookmarks.discard(block_number)
            marked = False
        else:
            self._state.bookmarks.add(block_number)
            marked = True
        self._area.update()
        return marked

    def clear_bookmarks(self):
        """ブックマークを全部消す。

        窓が、文書を開いた直後と新規にした直後に呼ぶ(保存では
        呼ばない。編集マークと違い、保存しても印は残る)。ブロック数
        の控えもいまの文書に合わせ直す。"""
        self._state.bookmarks = set()
        self._state.bookmarks_base_count = self.document().blockCount()
        self._area.update()

    def _track_bookmarks(self, position, chars_removed, chars_added):
        """文書の変化に、ブックマークを追随させる。

        変わった範囲(スパン)の切り分けは編集マーク
        (_track_edited_lines)と同じで、行の境目で終わる追加の例外も
        同じ。違うのは範囲の中の扱いだけ:
          - 範囲より前の行はそのまま、後ろの行は増減ぶんずれる
          - 範囲の中の行は、範囲の中での順番のまま残る(行の中で
            打った・行を割った等では、印はその行に残る)。新しい
            範囲の行数を超えた分は、行ごと消えたので印も消える
          - 行ごとの削除(削除だけで行が減り、位置が行頭に来た
            とき)は編集マークと同じ例外で、範囲の最後に残った行
            だけが引き継ぐ。消えた行の印が次の行へ移ることはない
        元に戻す・やり直しの変化も同じく追随する。"""
        if chars_removed == 0 and chars_added == 0:
            return
        doc = self.document()
        new_count = doc.blockCount()
        old_count = self._state.bookmarks_base_count
        self._state.bookmarks_base_count = new_count
        last_pos = max(0, doc.characterCount() - 1)
        first_block = doc.findBlock(min(position, last_pos))
        if not first_block.isValid():
            return
        first = first_block.blockNumber()
        end_block = doc.findBlock(min(position + chars_added, last_pos))
        last = end_block.blockNumber() if end_block.isValid() else first
        if chars_added > 0 and end_block.isValid() \
                and position + chars_added == end_block.position() \
                and position == first_block.position():
            # 追加がちょうど行の境目で終わった。境目の先の行は
            # 変化に含まれない(編集マークと同じ例外)。
            last -= 1
        if last < first:
            last = first
        span_new = last - first + 1
        delta = new_count - old_count
        span_old = span_new - delta
        if span_old < 0:
            span_old = 0
        pure_line_removal = (
            chars_added == 0 and delta < 0
            and position == first_block.position())
        updated = set()
        for line in self._state.bookmarks:
            if line < first:
                updated.add(line)
            elif line >= first + span_old:
                updated.add(line + delta)
            elif pure_line_removal:
                # 範囲の最後に残った行だけ引き継ぐ。
                if line == first + span_old - 1:
                    updated.add(last)
            else:
                # 範囲の中の行は、順番のまま残る。新しい行数を
                # 超えた分(行ごと消えた分)は印も消える。
                offset = line - first
                if offset < span_new:
                    updated.add(first + offset)
        if updated != self._state.bookmarks:
            self._state.bookmarks = updated
            self._area.update()

    def _marker_font(self):
        """ブックマークの印用の、本文より小さいフォント(EOF の印と
        同じ割り切り)。"""
        font = QFont(self.font())
        if font.pointSizeF() > 0:
            font.setPointSizeF(max(6.0, font.pointSizeF() * 0.7))
        elif font.pixelSize() > 0:
            font.setPixelSize(max(6, round(font.pixelSize() * 0.7)))
        return font

    def _eof_font(self):
        """EOF の印用の、本文より小さいフォント。"""
        font = QFont(self.font())
        if font.pointSizeF() > 0:
            font.setPointSizeF(max(6.0, font.pointSizeF() * 0.7))
        elif font.pixelSize() > 0:
            font.setPixelSize(max(6, round(font.pixelSize() * 0.7)))
        return font

    def paintEvent(self, event):  # noqa: N802  Qt の上書き
        super().paintEvent(event)
        self.paint_extra_carets()
        if self._show_invisibles:
            self._paint_invisibles()
        if self._current_line_enabled:
            self._paint_current_line_underline()

    def _paint_current_line_underline(self):
        """カーソルのある表示行の下に、窓の幅いっぱいの線を引く。"""
        y = self.cursorRect().bottom()
        painter = QPainter(self.viewport())
        painter.setPen(self._current_line_color)
        painter.drawLine(0, y, self.viewport().width(), y)
        painter.end()

    def _on_current_line_moved(self):
        """カーソルが動いたら、前の行の下線と太字が残らないように
        全体を描き直す。"""
        self.viewport().update()
        self._area.update()

    def _paint_invisibles(self):
        """見えている行のタブ・スペース・改行・末尾を記号で描く。

        タブは →、半角スペースは ␣、全角スペースは □。半角
        スペースの印は、文字の ␣ が日本語フォントでは全角幅に
        なるため、半角の幅の中で線で形を描く。行末には
        改行の種別の記号(LF は ↓、CR は ←、CRLF は ↵)を、文書の
        最後の行には EOF の印を小さい字で描く。すべて配色の
        invisible の色(本文より薄い色)。位置は cursorRect で取る
        (折り返しやスクロールに追随する)。描くのは見えている
        ブロックだけに絞る。"""
        painter = QPainter(self.viewport())
        painter.setPen(self._invisible_color)
        painter.setFont(self.font())
        metrics = self.fontMetrics()
        eof_metrics = QFontMetrics(self._eof_font())
        # 行末の印の最大幅。印を描く前に地を塗り直す範囲の計算に
        # 使う(下の erase_mark 参照)。
        max_mark_width = max(
            [metrics.horizontalAdvance(mark)
             for mark in NEWLINE_GLYPHS.values()]
            + [eof_metrics.horizontalAdvance(EOF_MARK)]) + 4

        def erase_mark(rect, block, position):
            # 行末の印の後ろを、行の背景で塗り直す。印はこちらが
            # 見えている行すべてに描く一方、行の地の塗り直しは
            # Qt が「変わった行」だけに行う。印の種類だけが変わる
            # 編集(末尾の行を消し、それまで改行だった印が EOF に
            # なる等)では行の本文が変わらないため地が塗り直され
            # ず、前の広い印が新しい印の横に残ってしまう(2026-11-14
            # の件1)。描く直前に、印の範囲だけ地を塗り直して消す。
            # 地の色は、その場所を Qt が塗る色に合わせる(選択の
            # 中は選択の背景、現在行は現在行の背景、それ以外は地)。
            strip = QRect(rect.x(), rect.y(),
                          max_mark_width, rect.height())
            cursor = self.textCursor()
            if cursor.hasSelection() and \
                    cursor.selectionStart() <= position \
                    < cursor.selectionEnd():
                color = self.palette().color(
                    QPalette.ColorRole.Highlight)
            else:
                color = self.palette().color(QPalette.ColorRole.Base)
            painter.fillRect(strip, color)

        def draw_mark(rect, mark, mark_metrics):
            # cursorRect の幅はカーソルの幅(1px。太いカーソルでも
            # 3px)しか無く、drawText はその幅で字を切り取って
            # しまう(・も→も幅1pxに潰れて見えなくなる)。記号の
            # 実幅まで広げてから描く。
            width = mark_metrics.horizontalAdvance(mark)
            if rect.width() < width:
                rect.setWidth(width)
            painter.drawText(rect, Qt.AlignmentFlag.AlignLeft
                             | Qt.AlignmentFlag.AlignVCenter, mark)

        def draw_space_mark(rect):
            # 半角スペースの印は、␣ の形を線で描く。文字の ␣
            # (U+2423)は東アジア幅があいまいで、日本語フォント
            # では全角の幅で描かれてしまううえ、フォントに字形が
            # 無いこともあるため、文字では描かない。半角スペース
            # 1桁の枠の中に、下の横線と両端の短い縦線で描けば、
            # どのフォントでも半角に収まる。
            cell = metrics.horizontalAdvance(" ")
            if cell <= 0:
                return
            baseline = rect.y() + metrics.ascent()
            rise = max(3, metrics.ascent() // 3)
            x0 = rect.x()
            x1 = rect.x() + cell - 1
            painter.drawLine(x0, baseline, x1, baseline)
            painter.drawLine(x0, baseline, x0, baseline - rise)
            painter.drawLine(x1, baseline, x1, baseline - rise)

        scratch = QTextCursor(self.document())
        block = self.firstVisibleBlock()
        viewport_height = self.viewport().height()
        while block.isValid():
            geometry = self.blockBoundingGeometry(block).translated(
                self.contentOffset())
            if geometry.top() > viewport_height:
                break
            if block.isVisible():
                text = block.text()
                base = block.position()
                for i, ch in enumerate(text):
                    if ch not in ("\t", " ", "　"):
                        continue
                    scratch.setPosition(base + i)
                    rect = self.cursorRect(scratch)
                    if ch == " ":
                        draw_space_mark(rect)
                    elif ch == "\t":
                        draw_mark(rect, "→", metrics)
                    else:
                        draw_mark(rect, "□", metrics)
                scratch.setPosition(base + len(text))
                rect = self.cursorRect(scratch)
                mark = self.block_end_mark(block)
                erase_mark(rect, block, base + len(text))
                if mark == EOF_MARK:
                    painter.setFont(self._eof_font())
                    draw_mark(rect, mark, eof_metrics)
                    painter.setFont(self.font())
                else:
                    draw_mark(rect, mark, metrics)
            block = block.next()

    def block_text(self):
        """矩形選択の中身(クリップボードへ出すテキスト)。

        RectEditMixin の block_text は、行の切り取りを "\n" で固定
        してつなぐ(ファイラと共用の部品なので、そちらはそのまま)。
        エディタでは通常の選択(selection_text_with_newlines)と
        同じく、行ごとの改行種別でつなぎ直す。矩形の各行の後ろに
        来る改行は、その行自身の改行種別。控え(line_newlines)が
        無い文書(新規など)では、従来どおり "\n" でつないだもの
        をそのまま返す。"""
        text = super().block_text()
        kinds = self._state.line_newlines
        if kinds is None or "\n" not in text:
            return text
        rows = self.block_rows()
        if rows is None:
            return text
        segments = text.split("\n")
        if len(segments) != len(rows):
            return text
        default = self._state.default_newline
        out = [segments[0]]
        for index in range(1, len(segments)):
            kind = kinds[rows[index - 1]] \
                if 0 <= rows[index - 1] < len(kinds) else None
            out.append(kind if kind in (docmod.CRLF, docmod.LF, docmod.CR)
                       else default)
            out.append(segments[index])
        return "".join(out)

    # ---------------------------------------------------------------
    # クリップボード操作(矩形選択のときは矩形として扱う)
    # ---------------------------------------------------------------
    # 窓のアクション(F7 切り取り / F8 コピー / F9 貼り付けと
    # Shift+F7 / F8 の追加系)はこのメソッドを呼ぶ。矩形選択が
    # 生きていれば、Ctrl+C / X / V を矩形で受ける block_key と
    # 同じ扱いにする(レビュー req-20261114-07 の件A: 以前は
    # block_key が矩形を解いただけで、F7 等は空振りしていた)。
    def cut(self):
        if self.has_block_selection():
            self._rect_copy()
            self.block_delete(backward=True)
            return
        if self.has_extra_cursors():
            if self.multi_copy():
                self.multi_insert("")
            return
        # 通常の選択は素の cut に任せる (クリップボードへ出す
        # テキストは createMimeDataFromSelection の差し替えで
        # 改行種別を保つ)。
        super().cut()

    def copy(self):
        if self.has_block_selection():
            self._rect_copy()
            return
        if self.has_extra_cursors():
            self.multi_copy()
            return
        super().copy()

    def paste(self):
        if self.has_block_selection():
            text = QGuiApplication.clipboard().text()
            if text:
                self.block_paste(text)
            return
        if self.has_extra_cursors():
            self.multi_paste()
            return
        mime = QGuiApplication.clipboard().mimeData()
        if (mime is not None and mime.hasFormat(rect_edit.RECT_MIME)
                and not self.textCursor().hasSelection()):
            # 矩形でコピーしたものは、選択が無くても矩形のまま貼る。
            self.paste_rect_at_cursor(mime.text())
            return
        super().paste()

    def copy_append(self) -> bool:
        """追加コピー(Shift+F8)。矩形選択なら矩形の内容をクリップ
        ボードの末尾へ足して True。矩形でなければ False(呼び側が
        通常の選択範囲で処理する)。"""
        if not self.has_block_selection():
            return False
        clipboard = QGuiApplication.clipboard()
        clipboard.setText(clipboard.text() + self.block_text())
        return True

    def cut_append(self) -> bool:
        """追加切り抜き(Shift+F7)。矩形選択なら矩形を切り取って
        クリップボードの末尾へ足して True。矩形でなければ False。"""
        if not self.has_block_selection():
            return False
        clipboard = QGuiApplication.clipboard()
        combined = clipboard.text() + self.block_text()
        self.block_delete(backward=True)
        clipboard.setText(combined)
        return True

    def _block_clipboard_key(self, event) -> bool:
        """矩形選択中のクリップボード系キー。処理したら True。

        F7 等のファンクションキーは block_key が矩形を解いて
        しまうので、こちらで先に受ける。どのキーがどの操作かは、
        本文に登録されたアクションの objectName(キー割り当ての
        命令名)とショートカットで照合する(キーを変えた場合も
        追随する)。Ctrl+C / X / V は、割り当ての対象でなければ
        ここには引っかからず、従来どおり block_key が受ける。"""
        sequence = QKeySequence(
            int(event.key()) | event.modifiers().value)
        ops = {
            "cut": self.cut,
            "copy": self.copy,
            "paste": self.paste,
            "cut_append": lambda: self.cut_append(),
            "copy_append": lambda: self.copy_append(),
        }
        for action in self.actions():
            op = ops.get(action.objectName())
            if op is not None and action.shortcut() == sequence:
                op()
                return True
        return False

    def _fold_mac_control(self, event) -> bool:
        """Mac 用: 実際の Control キー(Qt では Meta)を Ctrl として扱う。

        Qt は Mac で Ctrl と Cmd を入れ替えるので、実 Control は Meta で届き、
        "Ctrl+S" 等のショートカットに合わない。ここは「どのショートカットも
        受けなかったキー」が来る所なので、Meta を Ctrl に読み替えて、窓の
        アクションを探して実行し、無ければ読み替えた押下として改めて処理する。"""
        if sys.platform != "darwin":
            return False
        mods = event.modifiers()
        if (not (mods & Qt.KeyboardModifier.MetaModifier)
                or (mods & Qt.KeyboardModifier.ControlModifier)):
            return False
        folded = ((mods & ~Qt.KeyboardModifier.MetaModifier)
                  | Qt.KeyboardModifier.ControlModifier)
        sequence = QKeySequence(int(event.key()) | folded.value)
        win = self.window()
        candidates = list(self.actions())
        if win is not None:
            candidates += win.findChildren(QAction)
        for action in candidates:
            if not action.isEnabled():
                continue
            if sequence in [action.shortcut(), *action.shortcuts()]:
                action.trigger()
                return True
        self.keyPressEvent(QKeyEvent(event.type(), event.key(), folded, event.text()))
        return True

    def keyPressEvent(self, event):  # noqa: N802  Qt の上書き
        if self._fold_mac_control(event):
            return
        if self.has_extra_cursors() and self.multi_key(event):
            return
        if (event.matches(QKeySequence.StandardKey.Undo)
                or event.matches(QKeySequence.StandardKey.Redo)):
            # 元に戻す・やり直しの最中の文書変化は、記録の材料に
            # しない(窓側が印で受ける)。
            self.undo_redo_started.emit()
            try:
                super().keyPressEvent(event)
            finally:
                self.undo_redo_finished.emit()
            self.restore_rect_after_undo()
            return
        if (self.has_block_selection()
                and event.key() in _MODIFIER_KEYS):
            return
        if (self.has_block_selection()
                and self._block_clipboard_key(event)):
            return
        if self.has_block_selection():
            if self.block_key(event):
                return
        elif self.rect_extend_key(event):
            return
        if event.matches(QKeySequence.StandardKey.Paste):
            self.paste()
            return
        name = _MOVE_KEYS.get(event.key())
        if name is not None:
            mods = event.modifiers()
            # 素の移動か(Shift の選択拡張とキーパッドは素に含める)。
            # 修飾キーを明示的に見る。~ の反転で計算すると、PySide6
            # では Ctrl 等が付いていても素の扱いになってしまう。
            extra = mods & (Qt.KeyboardModifier.ControlModifier
                            | Qt.KeyboardModifier.AltModifier
                            | Qt.KeyboardModifier.MetaModifier)
            if extra:
                ctrl_name = None
                if (mods & Qt.KeyboardModifier.ControlModifier) and not (
                        mods & (Qt.KeyboardModifier.AltModifier
                                | Qt.KeyboardModifier.MetaModifier)):
                    ctrl_name = _CTRL_MOVE_KEYS.get(event.key())
                if ctrl_name in ("move_word_left", "move_word_right"):
                    # 語の区切りは秀丸に合わせた自前のもの(標準は
                    # 日本語の並びを1語と数える)。命令も同じ関数を使う。
                    shift = bool(mods & Qt.KeyboardModifier.ShiftModifier)
                    self.move_key.emit(ctrl_name, shift)
                    cursor = self.textCursor()
                    wordnav.step(cursor, ctrl_name == "move_word_right",
                                 QTextCursor.MoveMode.KeepAnchor if shift
                                 else QTextCursor.MoveMode.MoveAnchor)
                    self.setTextCursor(cursor)
                    return
                if mods & Qt.KeyboardModifier.ControlModifier and not (
                        mods & (Qt.KeyboardModifier.AltModifier
                                | Qt.KeyboardModifier.MetaModifier)) \
                        and event.key() in (Qt.Key.Key_Up, Qt.Key.Key_Down):
                    self.command_key.emit(
                        "move_third_up" if event.key() == Qt.Key.Key_Up
                        else "move_third_down",
                        bool(mods & Qt.KeyboardModifier.ShiftModifier))
                    return
                if ctrl_name is not None:
                    # 単語単位・文書の端への移動は命令で表せる
                    # (控えだけ残し、動きは標準に任せる)。
                    self.move_key.emit(
                        ctrl_name,
                        bool(mods & Qt.KeyboardModifier.ShiftModifier))
                else:
                    # Ctrl+上下など、命令で表せない移動は記録に
                    # 入れず、窓側へ知らせる(黙って1文字・1行の
                    # 移動として記録しない)。
                    self.unrecorded_move.emit()
            else:
                self.move_key.emit(
                    name, bool(mods & Qt.KeyboardModifier.ShiftModifier))
            super().keyPressEvent(event)
            return
        # PageUp / PageDown と Ctrl+A は、動く行数や選択の扱いが
        # 命令層の側にあるので、窓の命令として実行してもらう
        # (標準には任せない)。
        mods = event.modifiers()
        shift = bool(mods & Qt.KeyboardModifier.ShiftModifier)
        if event.key() == Qt.Key.Key_PageUp:
            self.command_key.emit("move_page_up", shift)
            return
        if event.key() == Qt.Key.Key_PageDown:
            self.command_key.emit("move_page_down", shift)
            return
        if (event.key() == Qt.Key.Key_A
                and (mods & Qt.KeyboardModifier.ControlModifier)
                and not (mods & (Qt.KeyboardModifier.AltModifier
                                | Qt.KeyboardModifier.MetaModifier))):
            self.command_key.emit("select_all", False)
            return
        # 標準に任せると、選んだ行がタブ1文字に置き換わり、Shift+Enter
        # は行に数えられない改行(U+2028)が入る。秀丸と同じ動きにする。
        plain = not (mods & (Qt.KeyboardModifier.ControlModifier
                             | Qt.KeyboardModifier.AltModifier
                             | Qt.KeyboardModifier.MetaModifier))
        if plain and event.key() in (Qt.Key.Key_Tab, Qt.Key.Key_Backtab):
            if self._selection_spans_lines():
                back = shift or event.key() == Qt.Key.Key_Backtab
                self.command_key.emit(
                    "unindent_lines" if back else "indent_lines", False)
                return
        if plain and shift and event.key() in (
                Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.command_key.emit("insert_line_above", False)
            return
        if plain and event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            cursor = self.textCursor()
            start = QTextCursor(cursor)
            start.setPosition(cursor.selectionStart())
            indent = self.indent_for_new_line(
                start.block().text()[:start.positionInBlock()])
            if indent:
                cursor.insertText("\n" + indent)
                self.setTextCursor(cursor)
                self.ensureCursorVisible()
                return
        if (mods == Qt.KeyboardModifier.ControlModifier
                and event.key() in (Qt.Key.Key_Backspace,
                                    Qt.Key.Key_Delete)):
            cursor = self.textCursor()
            if not cursor.hasSelection():
                wordnav.step(cursor, event.key() == Qt.Key.Key_Delete,
                             QTextCursor.MoveMode.KeepAnchor)
            cursor.removeSelectedText()
            self.setTextCursor(cursor)
            self.ensureCursorVisible()
            return
        super().keyPressEvent(event)

    def _selection_spans_lines(self) -> bool:
        """選択が改行をまたいでいるか。"""
        cursor = self.textCursor()
        document = self.document()
        return (document.findBlock(cursor.selectionStart())
                != document.findBlock(cursor.selectionEnd()))

    # ---------------------------------------------------------------
    # IME 入力
    # ---------------------------------------------------------------
    def inputMethodEvent(self, event):  # noqa: N802  Qt の上書き
        """変換中の文字の色を読める組に差し替える。矩形選択中は、
        確定した文字列を矩形の全行へ入れる(秀丸の「範囲を置き換え」
        と同じ)。"""
        preedit = event.preeditString()
        attributes = self._readable_preedit_attributes(event.attributes())
        if self.has_extra_cursors() and event.commitString():
            # 確定した文字は、増やしたカーソルの所にも入れる。
            super().inputMethodEvent(QInputMethodEvent("", []))
            self.multi_insert(event.commitString())
            super().inputMethodEvent(QInputMethodEvent(preedit, attributes))
            return
        if not self.has_block_selection():
            shown = QInputMethodEvent(preedit, attributes)
            shown.setCommitString(event.commitString(),
                                  event.replacementStart(),
                                  event.replacementLength())
            super().inputMethodEvent(shown)
            return
        if event.commitString():
            # 先に変換中の表示を消してから、全行へ入れる。
            super().inputMethodEvent(QInputMethodEvent("", []))
            self.block_insert_text(event.commitString())
        if preedit:
            self._move_cursor_to_block()
        super().inputMethodEvent(QInputMethodEvent(preedit, attributes))

    def _move_cursor_to_block(self) -> None:
        """変換中の文字が矩形の位置に出るよう、カーソルを矩形の
        先頭行・左の桁へ寄せる(行が短ければ行末)。"""
        cursor = self.textCursor()
        position = self.rect_first_position()
        if cursor.position() != position or cursor.hasSelection():
            cursor.setPosition(position)
            self.setTextCursor(cursor)

    def _readable_preedit_attributes(self, attributes):
        """IME が付ける書式を差し替える。Qt の Windows 版は変換対象の
        文節をアプリの文字色の地に窓の色の字で塗るため読みにくい。
        変換対象(地の色を持つもの)は青地に白、ほかは本文の字の色に
        下線にする。"""
        result = []
        for attr in attributes:
            if attr.type != QInputMethodEvent.AttributeType.TextFormat:
                result.append(attr)
                continue
            original = attr.value.toCharFormat()
            fmt = QTextCharFormat()
            if original.background().style() != Qt.BrushStyle.NoBrush:
                fmt.setBackground(QColor(PREEDIT_TARGET_BACKGROUND))
                fmt.setForeground(QColor(PREEDIT_TARGET_FOREGROUND))
            else:
                fmt.setForeground(QColor(self._scheme["foreground"]))
                fmt.setUnderlineStyle(
                    QTextCharFormat.UnderlineStyle.SingleUnderline)
            result.append(QInputMethodEvent.Attribute(
                attr.type, attr.start, attr.length, fmt))
        return result

    def mousePressEvent(self, event):  # noqa: N802  Qt の上書き
        # マウスでのカーソル移動はマクロに記録できない。記録中なら
        # 窓側が知らせるために合図する。
        self.mouse_pressed.emit()
        if (event.button() == Qt.MouseButton.LeftButton
                and event.modifiers() == Qt.KeyboardModifier.ControlModifier):
            self.toggle_cursor_at(self.cursorForPosition(
                event.position().toPoint()).position())
            event.accept()
            return
        if event.button() == Qt.MouseButton.LeftButton:
            self.clear_extra_cursors()
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event):  # noqa: N802  Qt の上書き
        """ダブルクリックで1語を選ぶ(区切りは Ctrl+左右と同じ)。"""
        super().mouseDoubleClickEvent(event)
        if event.button() != Qt.MouseButton.LeftButton:
            return
        cursor = self.cursorForPosition(event.position().toPoint())
        base = cursor.block().position()
        url = self.url_at(cursor.position())
        if url and self.open_urls:
            self.url_activated.emit(url)
            return
        span = wordnav.word_at(cursor.block().text(),
                               cursor.position() - base)
        if span is not None:
            cursor.setPosition(base + span[0])
            cursor.setPosition(base + span[1],
                               QTextCursor.MoveMode.KeepAnchor)
            self.setTextCursor(cursor)

    def url_at(self, position):
        """その位置にかかる URL。無ければ空文字列。"""
        block = self.document().findBlock(position)
        text = block.text()
        index = wordnav.from_utf16(text, position - block.position())
        return next((text[start:end] for start, end in url_spans(text)
                     if start <= index <= end), "")

    def page_step_lines(self):
        """PageUp / PageDown で動く行数(見えている範囲の高さぶん)。"""
        height = self.viewport().height()
        line_height = max(1, self.fontMetrics().height())
        return max(1, height // line_height)

    # ---------------------------------------------------------------
    # 行番号
    # ---------------------------------------------------------------
    def line_numbers_visible(self) -> bool:
        return self._line_numbers

    def set_line_numbers_visible(self, visible):
        visible = bool(visible)
        if visible == self._line_numbers:
            return
        self._line_numbers = visible
        self._area.setVisible(visible)
        self._update_area_width()
        self._area.update()

    def line_number_area_width(self) -> int:
        if not self._line_numbers:
            return 0
        digits = len(str(max(1, self.blockCount())))
        return (self.fontMetrics().horizontalAdvance("9") * digits + 10
                + self._bookmark_marker_width())

    def _bookmark_marker_width(self) -> int:
        """ブックマークの印(●)を描く柱の幅。印が1つも無いときも
        幅は確保したままにする(付け外しで本文が左右に動かない)。"""
        return self.fontMetrics().horizontalAdvance(BOOKMARK_GLYPH) + 4

    def _update_area_width(self, *_args):
        # 左は行番号エリア、右は桁数折り返しの余白。両方ここで決める。
        # 入り直しの印と「同じなら呼ばない」で、setViewportMargins が
        # 起こす resizeEvent との往復を断つ(レビュー req-20261113-109)。
        if self._updating_margins:
            return
        left = self.line_number_area_width()
        right = self._wrap_right_margin()
        top = self._ruler_height()
        current = self.viewportMargins()
        if (current.left() == left and current.top() == top
                and current.right() == right and current.bottom() == 0):
            return
        self._updating_margins = True
        try:
            self.setViewportMargins(left, top, right, 0)
        finally:
            self._updating_margins = False

    # ---------------------------------------------------------------
    # 桁数での折り返し(右の余白で見える幅を狭める)
    # ---------------------------------------------------------------
    def set_wrap_column(self, column):
        """桁数で折り返す。column 桁(半角の文字数)で折り返して
        見えるよう、右に余白を取る。None で解除(余白を戻す)。
        折り返しそのものは窓側が WidgetWidth にして行う。"""
        if column is not None:
            try:
                column = int(column)
            except (TypeError, ValueError):
                column = None
            if column is not None and column <= 0:
                column = None
        if column == self._wrap_column:
            if column is not None:
                self._update_area_width()
            return
        self._wrap_column = column
        self._update_area_width()

    def wrap_column(self):
        return self._wrap_column

    # ---------------------------------------------------------------
    # タブの表示幅(半角の文字数で指定する)
    # ---------------------------------------------------------------
    def set_tab_width(self, width):
        """タブの表示幅を、半角の文字数で指定する。None で解除
        (既定の8文字に戻す)。距離の実体は setTabStopDistance で、
        フォントの文字幅から計算するので、フォントが変わったら
        changeEvent 側で計算し直す。"""
        if width is not None:
            try:
                width = int(width)
            except (TypeError, ValueError):
                width = None
            if width is not None and width <= 0:
                width = None
        if width == self._tab_width:
            return
        self._tab_width = width
        self._refresh_tab_stop()

    def tab_width(self):
        return self._tab_width

    def _refresh_tab_stop(self):
        width = self._rect_half()
        if width > 0:
            self.setTabStopDistance(
                width * (self._tab_width or DEFAULT_TAB_WIDTH))

    def _char_width(self) -> float:
        """半角1文字の幅(ピクセル)。取れなければ 0。"""
        metrics = self.fontMetrics()
        width = metrics.averageCharWidth()
        if width <= 0:
            width = metrics.horizontalAdvance("0")
        return width

    def _wrap_right_margin(self) -> int:
        if not self._wrap_column:
            return 0
        # 基準は窓全体の幅から、余白で動かない分(行番号エリア・
        # スクロールバー・枠)を引いた安定した幅にする。今の viewport
        # の幅を基準にすると往復して落ちる(wrap_right_margin の説明)。
        available = (self.width() - self.line_number_area_width()
                     - self._scrollbar_extent() - 2 * self.frameWidth())
        return wrap_right_margin(
            available, self._char_width(),
            self.document().documentMargin(), self._wrap_column)

    def _scrollbar_extent(self) -> int:
        """縦スクロールバーの幅(出ていなくても一定の前提で数える)。"""
        return self.style().pixelMetric(
            QStyle.PixelMetric.PM_ScrollBarExtent)

    def _on_update_request(self, rect, dy):
        if dy:
            self._area.scroll(0, dy)
        else:
            self._area.update(0, rect.y(), self._area.width(), rect.height())
        if self._ruler_on:
            self._ruler.update()
        if rect.contains(self.viewport().rect()):
            self._update_area_width()

    def resizeEvent(self, event):  # noqa: N802  Qt の上書き
        super().resizeEvent(event)
        self._place_side_widgets()
        # 窓の幅が変わったら、桁数折り返しの余白も計算し直す。
        self._update_area_width()

    def changeEvent(self, event):  # noqa: N802  Qt の上書き
        super().changeEvent(event)
        if event.type() == QEvent.Type.FontChange:
            # 字の大きさが変わると番号の桁幅も変わる。
            self._update_area_width()
            self._area.update()
            # タブの表示幅は文字幅から計算するので、フォントが
            # 変わったら距離も計算し直す。
            self._refresh_tab_stop()

    def paint_line_number_area(self, event):
        painter = QPainter(self._area)
        painter.fillRect(event.rect(), self._area_background)
        height = self.fontMetrics().height()
        block = self.firstVisibleBlock()
        number = block.blockNumber()
        current_number = self.textCursor().blockNumber()
        geometry = self.blockBoundingGeometry(block)
        top = geometry.translated(self.contentOffset()).top()
        bottom = top + self.blockBoundingRect(block).height()
        while block.isValid() and top <= event.rect().bottom():
            if block.isVisible() and bottom >= event.rect().top():
                marker_width = self._bookmark_marker_width()
                if number in self._state.bookmarks:
                    # ブックマークの行は、行番号のわきに印を描く
                    # (編集マーク=行番号の文字色 とは別物の記号)。
                    painter.setPen(self._bookmark_color)
                    painter.setFont(self._marker_font())
                    painter.drawText(
                        0, int(top), marker_width, height,
                        Qt.AlignmentFlag.AlignCenter, BOOKMARK_GLYPH)
                    painter.setFont(self.font())
                # 編集マークの行は、行番号の色を変えて描く。
                painter.setPen(
                    self._edited_color if number in self._state.edited_lines
                    else self._area_foreground)
                current = (self._current_line_enabled
                           and number == current_number)
                if current:
                    bold = QFont(self.font())
                    bold.setBold(True)
                    painter.setFont(bold)
                painter.drawText(
                    marker_width, int(top),
                    self._area.width() - marker_width - 4, height,
                    Qt.AlignmentFlag.AlignRight, str(number + 1))
                if current:
                    painter.setFont(self.font())
            block = block.next()
            if not block.isValid():
                break
            top = bottom
            bottom = top + self.blockBoundingRect(block).height()
            number += 1

    # ---------------------------------------------------------------
    # フォントサイズ(Ctrl+ホイール)
    # ---------------------------------------------------------------
    def font_size(self) -> int:
        """今のフォントの大きさ(pt)。取れなければ代わりの値。"""
        size = self.font().pointSizeF()
        if size <= 0:
            return FALLBACK_FONT_SIZE
        return int(round(size))

    def set_font_size(self, size):
        """大きさを範囲内に丸めて設定する。変わったら Signal を出す。"""
        size = max(FONT_SIZE_MIN, min(FONT_SIZE_MAX, int(size)))
        if size == self.font_size():
            return
        font = self.font()
        font.setPointSize(size)
        self.setFont(font)
        self.font_size_changed.emit(size)

    def event(self, event):  # noqa: N802  Qt の上書き
        if event.type() == QEvent.Type.Wheel:
            # ビューポート経由(viewportEvent → wheelEvent)ではなく、
            # このウィジェット自身へ届いたホイールは、土台の
            # QAbstractScrollArea の event が wheelEvent へ回さず、
            # スクロールもしない。桁数折り返しの右の余白や枠の上が
            # その範囲で、ポインタがそこにあるとホイールが無反応に
            # なる(2026-11-14 の件4)。行番号エリアから伝播して来た
            # 分も同じ経路に乗る。ここで受けて、wheelEvent の処理
            # (スクロールと Ctrl+ホイールの拡大)へ流す。
            self.wheelEvent(event)
            return event.isAccepted()
        return super().event(event)

    def wheelEvent(self, event):  # noqa: N802  Qt の上書き
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            delta = event.angleDelta().y()
            if delta:
                # 1ノッチ(120)で1pt。細かい刻みのホイールでも
                # 合計が1ノッチに届いた分だけ動くよう、端数を貯める。
                self._wheel_remainder += delta / 120.0
                steps = int(self._wheel_remainder)
                if steps:
                    self._wheel_remainder -= steps
                    self.set_font_size(self.font_size() + steps)
            event.accept()
            return
        super().wheelEvent(event)
