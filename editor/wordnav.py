# editor/wordnav.py
# 単語の区切りと、対応する括弧。カーソル移動(Ctrl+左右)、単語のコピー、
# ダブルクリック、単語単位の削除、括弧の強調と移動で使う。
#
# Qt の標準は「日本語の並びを丸ごと1語」のように区切るため、秀丸の区切り
# に合わせて自前で数える(秀丸を裏で動かして測った結果に合わせた。
# 2026-12-25)。字の種類が変わるところで切り、後ろに続く半角の記号と
# 半角スペースは前の語に付ける:
#     今日/は/Python/で/テスト/を/書/きます/。
#     foo  /bar./baz(/qux)  /end
#
# 位置はすべて Qt のカーソルの単位(UTF-16)。絵文字などは2つぶんになる。
from PySide6.QtGui import QTextCursor

_HALF_KANA = range(0xFF66, 0xFFA0)


def char_class(ch):
    """字の種類。同じ種類が続く間が1語。"""
    code = ord(ch)
    if code < 0x80:
        if ch.isalnum() or ch == "_":
            return "ascii"
        return "space" if ch in " \t" else "symbol"
    if ch == "\u3000":
        return "widespace"
    if 0x3041 <= code <= 0x309F:
        return "hiragana"
    if 0x30A1 <= code <= 0x30FA or 0x30FD <= code <= 0x30FF:
        return "katakana"
    if ch == "ー":
        return "long"           # 前の語(ひらがな・カタカナ)に付く
    if code in _HALF_KANA:
        return "halfkana"
    if (0x4E00 <= code <= 0x9FFF or 0x3400 <= code <= 0x4DBF
            or 0xF900 <= code <= 0xFAFF or 0x20000 <= code <= 0x3FFFF
            or ch == "々"):
        return "kanji"
    if 0xFF10 <= code <= 0xFF5A and ch.isalnum():
        return "wide"
    if ch.isalpha() and code < 0x2000:
        return "letter"
    return "other"


def _core_end(text, start):
    """start から始まる語の、後ろの記号・空白を含まない終わり。"""
    kind = char_class(text[start])
    first = text[start]
    index = start + 1
    while index < len(text):
        now = char_class(text[index])
        if kind == "long" and now in ("hiragana", "katakana"):
            kind = now
        elif kind in ("space", "symbol"):
            if now not in ("space", "symbol"):
                break
        elif kind == "other":
            if text[index] != first or first not in "…‥―─":
                break
        elif now != kind and not (
                now == "long" and kind in ("hiragana", "katakana")):
            break
        index += 1
    return index


def word_starts(text):
    """1行の中の、語の先頭の並び(文字数の単位)。"""
    starts = []
    index = 0
    while index < len(text):
        starts.append(index)
        index = _core_end(text, index)
        while index < len(text) and char_class(text[index]) in (
                "space", "symbol"):
            index += 1
    return starts


def to_utf16(text, index):
    """文字数の位置 → Qt の位置。"""
    if text.isascii():
        return index
    return index + sum(1 for ch in text[:index] if ord(ch) > 0xFFFF)


def from_utf16(text, position):
    """Qt の位置 → 文字数の位置。"""
    if text.isascii():
        return min(position, len(text))
    units = 0
    for index, ch in enumerate(text):
        if units >= position:
            return index
        units += 2 if ord(ch) > 0xFFFF else 1
    return len(text)


def word_at(text, position):
    """行の中のその位置の語の (開始, 終了)。Qt の単位。空白・記号の上なら None。

    語のすぐ後ろ(行末や記号の前)なら、その前の語にする。"""
    index = from_utf16(text, position)
    for probe in (index, index - 1):
        if not 0 <= probe < len(text) or char_class(text[probe]) in (
                "space", "symbol", "widespace"):
            continue
        for start in reversed(word_starts(text)):
            if start <= probe:
                end = _core_end(text, start)
                if probe < end:
                    return to_utf16(text, start), to_utf16(text, end)
                break
    return None


def step(cursor, forward, mode=QTextCursor.MoveMode.MoveAnchor):
    """カーソルを次(前)の語の先頭へ動かす。行の端では隣の行へ移る。"""
    block = cursor.block()
    text = block.text()
    index = from_utf16(text, cursor.position() - block.position())
    if forward:
        target = next((s for s in word_starts(text) if s > index),
                      len(text) if index < len(text) else None)
        if target is None:
            block = block.next()
            target = 0
    else:
        target = next((s for s in reversed(word_starts(text)) if s < index),
                      None)
        if target is None:
            block = block.previous()
            target = len(block.text()) if block.isValid() else 0
    if not block.isValid():
        return False
    cursor.setPosition(
        block.position() + to_utf16(block.text(), target), mode)
    return True


# ---------------------------------------------------------------
# 対応する括弧
# ---------------------------------------------------------------
_PAIRS = ("()", "{}", "<>", "[]", "（）", "｛｝", "〈〉", "『』", "〔〕",
          "《》", "［］", "「」", "【】")
_OPEN = {pair[0]: pair[1] for pair in _PAIRS}
_CLOSE = {pair[1]: pair[0] for pair in _PAIRS}


def matching_bracket(document, position, limit=None):
    """カーソルのすぐ後ろ(無ければすぐ前)の括弧と、その相手の位置。

    (括弧の位置, 相手の位置) を返す。括弧の上でない・相手が無いときは
    None。limit は調べる文字数の上限(カーソルが動くたびに呼ぶため)。"""
    block = document.findBlock(position)
    if not block.isValid():
        return None
    text = block.text()
    index = from_utf16(text, position - block.position())
    for probe in (index, index - 1):
        if 0 <= probe < len(text) and (
                text[probe] in _OPEN or text[probe] in _CLOSE):
            break
    else:
        return None
    here = block.position() + to_utf16(text, probe)
    char = text[probe]
    forward = char in _OPEN
    other = _OPEN[char] if forward else _CLOSE[char]
    depth = 0
    seen = 0
    while block.isValid():
        text = block.text()
        if probe is None:
            probe = 0 if forward else len(text) - 1
        indexes = (range(probe, len(text)) if forward
                   else range(probe, -1, -1))
        for index in indexes:
            if text[index] == char:
                depth += 1
            elif text[index] == other:
                depth -= 1
                if depth == 0:
                    return here, block.position() + to_utf16(text, index)
        seen += len(text) + 1
        if limit is not None and seen > limit:
            return None
        block = block.next() if forward else block.previous()
        probe = None
    return None
