# editor/multi_cursor.py
# 複数カーソル。Ctrl+クリックや「検索結果をすべて選択」で増やしたカーソルの
# 全部に、同じ編集をする(TextEdit に混ぜて使う部品)。
#
# 本来のカーソル(textCursor)はそのまま使い、増やした分だけを
# _extra_cursors に持つ。編集は1回の undo で戻る。マクロの命令では表せない
# ので、編集の間は記録から外す(undo と同じ合図を使う)。
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QGuiApplication, QPainter, QTextCursor
from PySide6.QtWidgets import QTextEdit

from editor import wordnav

# 検索結果をまとめて選ぶときの上限(多すぎると1打ごとに待たされる)。
MAX_CURSORS = 1000

_MOVE = QTextCursor.MoveOperation
_MOVES = {
    Qt.Key.Key_Left: _MOVE.Left, Qt.Key.Key_Right: _MOVE.Right,
    Qt.Key.Key_Up: _MOVE.Up, Qt.Key.Key_Down: _MOVE.Down,
    Qt.Key.Key_Home: _MOVE.StartOfBlock, Qt.Key.Key_End: _MOVE.EndOfBlock,
}


class MultiCursorMixin:
    _extra_cursors = ()

    def has_extra_cursors(self) -> bool:
        return bool(self._extra_cursors)

    def all_cursors(self):
        """全部のカーソル。文書の前から順。"""
        return sorted([self.textCursor(), *self._extra_cursors],
                      key=lambda c: (c.selectionStart(), c.selectionEnd()))

    def clear_extra_cursors(self):
        if self._extra_cursors:
            self._extra_cursors = ()
            self._multi_changed()

    def set_multi_selection(self, spans):
        """範囲 (開始, 終了) を全部選ぶ。最後の1つが本来のカーソルになる。"""
        cursors = []
        for start, end in spans[:MAX_CURSORS]:
            cursor = QTextCursor(self.document())
            cursor.setPosition(start)
            cursor.setPosition(end, QTextCursor.MoveMode.KeepAnchor)
            cursors.append(cursor)
        if not cursors:
            return
        self.clear_block_selection()
        self._extra_cursors = tuple(cursors[:-1])
        self.setTextCursor(cursors[-1])
        self._multi_changed()

    def toggle_cursor_at(self, position):
        """その位置にカーソルを足す。すでにあれば外す。"""
        kept = [c for c in self._extra_cursors if c.position() != position]
        if len(kept) != len(self._extra_cursors):
            self._extra_cursors = tuple(kept)
            self._multi_changed()
            return
        current = self.textCursor()
        if current.position() == position and not current.hasSelection():
            return
        self.clear_block_selection()
        self._extra_cursors = (*self._extra_cursors, QTextCursor(current))
        added = QTextCursor(self.document())
        added.setPosition(position)
        self.setTextCursor(added)
        self._multi_changed()

    # --- 編集 ---
    def _multi_apply(self, func, edits=True):
        """全部のカーソルに func(カーソル, 何番目か) を行う。"""
        main = self.textCursor()
        cursors = [main, *self._extra_cursors]
        order = sorted(cursors, key=lambda c: c.selectionStart())
        if edits:
            self.undo_redo_started.emit()
            main.beginEditBlock()
        try:
            for index, cursor in enumerate(order):
                func(cursor, index)
        finally:
            if edits:
                main.endEditBlock()
                self.undo_redo_finished.emit()
        # 重なったカーソルは1つにまとめる。
        seen = {(main.position(), main.anchor())}
        extras = []
        for cursor in cursors[1:]:
            key = (cursor.position(), cursor.anchor())
            if key not in seen:
                seen.add(key)
                extras.append(cursor)
        self._extra_cursors = tuple(extras)
        self.setTextCursor(main)
        self.ensureCursorVisible()
        self._multi_changed()
        if edits:
            self.unrecorded_move.emit()

    def multi_insert(self, text):
        self._multi_apply(lambda cursor, _index: cursor.insertText(text))

    def multi_delete(self, backward, word=False):
        def delete(cursor, _index):
            if not cursor.hasSelection():
                if word:
                    wordnav.step(cursor, not backward,
                                 QTextCursor.MoveMode.KeepAnchor)
                else:
                    cursor.movePosition(
                        _MOVE.PreviousCharacter if backward
                        else _MOVE.NextCharacter,
                        QTextCursor.MoveMode.KeepAnchor)
            cursor.removeSelectedText()
        self._multi_apply(delete)

    def multi_copy(self):
        """選んでいる文字を、上から順に1行ずつにしてコピーする。"""
        texts = [c.selectedText().replace("\u2029", "\n")
                 for c in self.all_cursors() if c.hasSelection()]
        if texts:
            QGuiApplication.clipboard().setText("\n".join(texts))
        return bool(texts)

    def multi_paste(self):
        """貼り付け。行数がカーソルの数と同じなら、1行ずつ配る。"""
        text = QGuiApplication.clipboard().text()
        if not text:
            return
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        lines = text.removesuffix("\n").split("\n")
        if len(lines) == len(self._extra_cursors) + 1:
            self._multi_apply(
                lambda cursor, index: cursor.insertText(lines[index]))
        else:
            self.multi_insert(text)

    def _multi_newline(self):
        def newline(cursor, _index):
            start = QTextCursor(cursor)
            start.setPosition(cursor.selectionStart())
            cursor.insertText("\n" + self.indent_for_new_line(
                start.block().text()[:start.positionInBlock()]))
        self._multi_apply(newline)

    def multi_key(self, event) -> bool:
        """複数カーソルの間のキー。処理したら True。知らないキーは
        カーソルを1つに戻してから、ふつうに動かす。"""
        key = event.key()
        # 修飾キーは1つずつ見る(~ で消すと、PySide6 では Ctrl まで消える)。
        mods = event.modifiers()
        shift = bool(mods & Qt.KeyboardModifier.ShiftModifier)
        ctrl = bool(mods & Qt.KeyboardModifier.ControlModifier)
        other = bool(mods & (Qt.KeyboardModifier.AltModifier
                             | Qt.KeyboardModifier.MetaModifier))
        bare = not ctrl and not other
        only_ctrl = ctrl and not other
        if key in (Qt.Key.Key_Shift, Qt.Key.Key_Control, Qt.Key.Key_Alt,
                   Qt.Key.Key_Meta, Qt.Key.Key_AltGr):
            return True
        if key == Qt.Key.Key_Escape:
            self.clear_extra_cursors()
            return True
        mode = (QTextCursor.MoveMode.KeepAnchor if shift
                else QTextCursor.MoveMode.MoveAnchor)
        if key in _MOVES and bare:
            self._multi_apply(
                lambda cursor, _i: cursor.movePosition(_MOVES[key], mode),
                edits=False)
            return True
        if key in (Qt.Key.Key_Left, Qt.Key.Key_Right) and only_ctrl:
            self._multi_apply(
                lambda cursor, _i: wordnav.step(
                    cursor, key == Qt.Key.Key_Right, mode), edits=False)
            return True
        if key in (Qt.Key.Key_Backspace, Qt.Key.Key_Delete) \
                and not other:
            self.multi_delete(key == Qt.Key.Key_Backspace, word=ctrl)
            return True
        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter) \
                and bare and not shift:
            self._multi_newline()
            return True
        if only_ctrl and not shift and key in (Qt.Key.Key_C, Qt.Key.Key_X,
                                    Qt.Key.Key_V):
            {Qt.Key.Key_C: self.copy, Qt.Key.Key_X: self.cut,
             Qt.Key.Key_V: self.paste}[key]()
            return True
        text = event.text()
        if bare and text and all(
                ch.isprintable() or ch in "\t\u3000" for ch in text):
            self.multi_insert(text)
            return True
        self.clear_extra_cursors()
        return False

    # --- 表示 ---
    def _multi_changed(self):
        self._refresh_extra_selections()
        self.viewport().update()

    def multi_extra_selections(self):
        selections = []
        for cursor in self._extra_cursors:
            if cursor.hasSelection():
                item = QTextEdit.ExtraSelection()
                item.format.setBackground(
                    QColor(self._scheme["selection_background"]))
                item.cursor = cursor
                selections.append(item)
        return selections

    def paint_extra_carets(self):
        if not self._extra_cursors:
            return
        painter = QPainter(self.viewport())
        color = QColor("#d04000")
        bottom = self.viewport().height()
        for cursor in self._extra_cursors:
            rect = self.cursorRect(cursor)
            if rect.bottom() >= 0 and rect.top() <= bottom:
                painter.fillRect(rect.x(), rect.top(), 2, rect.height(),
                                 color)
        painter.end()
