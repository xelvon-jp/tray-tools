# editor/hmregex.py
# 秀丸(HmJre)流の正規表現を、Python の re で使える形に直す。
#
# 検索は別プロセスでも走り(rxfind.py)、そちらはこのファイルだけを
# 読み込む。そのため標準ライブラリ以外は import しない。
#
# 直すもの(re に無い、または意味が違う書き方):
#   \f            区切り。検索文字列を \f で切った順に、置換で \0 \1 \2 …
#                 として使える(秀丸独自のタグ付き正規表現)
#   (?\n)         n 番目の ( ) の部分だけをヒットした扱いにする
#   \< \>         英単語の始まり・終わり(半角の英字と _)
#   \y \Y         数字も含む単語の境目・それ以外
#   \c \C \i \I   英数字と _ ・それ以外、英字と _ ・それ以外
#   \Q … \E       間を文字どおりに扱う
#   \g{n} \g{-n}  n 番目・手前から n 番目の ( ) と同じ文字列
#   \u{XXXXX}     Unicode の番号
#   置換の \0     ヒットした全体
#
# \w \d \s は re の意味のまま(秀丸の \w は「英字と _ が続く1語」で違う
# が、マクロや他で書いた正規表現が動かなくなるほうが困るため)。
import re
import unicodedata

_ALPHA = "A-Za-z_"
_ALNUM = "A-Za-z0-9_"
_WORD_EDGE = (f"(?:(?<![{_ALNUM}])(?=[{_ALNUM}])"
              f"|(?<=[{_ALNUM}])(?![{_ALNUM}]))")
_ESCAPES = {
    "<": f"(?<![{_ALPHA}])(?=[{_ALPHA}])",
    ">": f"(?<=[{_ALPHA}])(?![{_ALPHA}])",
    "y": _WORD_EDGE,
    "Y": f"(?!{_WORD_EDGE})",
    "c": f"[{_ALNUM}]", "C": f"[^{_ALNUM}]",
    "i": f"[{_ALPHA}]", "I": f"[^{_ALPHA}]",
}
_CLASS_ESCAPES = {"c": _ALNUM, "i": _ALPHA}
_TARGET_RX = re.compile(r"\(\?\\(\d+)\)")
_BACKREF_RX = re.compile(r"\\g\{(-?\d+)\}")
_CODE_RX = re.compile(r"\\u\{([0-9A-Fa-f]+)\}")


def _class_end(pattern, start):
    """[ から始まる文字クラスの、] の次の位置。閉じていなければ None。"""
    index = start + 1
    if pattern[index:index + 1] == "^":
        index += 1
    if pattern[index:index + 1] == "]":
        index += 1
    while index < len(pattern):
        if pattern[index] == "\\":
            index += 2
            continue
        if pattern[index] == "]":
            return index + 1
        index += 1
    return None


def tokens(pattern):
    """(種類, 文字列) の並び。種類は literal / class / escape / other。"""
    index = 0
    quoted = False
    while index < len(pattern):
        ch = pattern[index]
        if quoted:
            if pattern.startswith("\\E", index):
                quoted = False
                index += 2
                continue
            yield "quoted", ch
            index += 1
            continue
        if ch == "\\":
            if pattern.startswith("\\Q", index):
                quoted = True
                index += 2
                continue
            for rx in (_BACKREF_RX, _CODE_RX):
                match = rx.match(pattern, index)
                if match:
                    yield "escape", match.group()
                    index = match.end()
                    break
            else:
                yield "escape", pattern[index:index + 2]
                index += 2
            continue
        if ch == "[":
            end = _class_end(pattern, index)
            if end is not None:
                yield "class", pattern[index:end]
                index = end
                continue
        if ch == "(" and pattern[index + 1:index + 2] == "?":
            # (?…) の印は1つの塊。中身の字を普通の文字と取り違えない。
            match = (_TARGET_RX.match(pattern, index)
                     or re.compile(r"\(\?#[^)]*\)|\(\?P?<\w+>|\(\?P=\w+\)"
                                   r"|\(\?<?[=!]|\(\?>|\(\?[a-zA-Z-]*[:)]"
                                   ).match(pattern, index))
            if match:
                yield ("target" if _TARGET_RX.fullmatch(match.group())
                       else "mark"), match.group()
                index = match.end()
                continue
        if ch == "{":
            match = re.compile(r"\{\d*,?\d*\}").match(pattern, index)
            if match:
                yield "mark", match.group()
                index = match.end()
                continue
        yield ("mark" if ch in ".^$*+?()|" else "literal"), ch
        index += 1


# ---------------------------------------------------------------
# あいまい検索(全角と半角を同じとみなす)
# ---------------------------------------------------------------
def _half_forms():
    """全角の字 → 半角の書き方。濁点つきのカナは2文字になる。"""
    table = {chr(code + 0xFEE0): chr(code) for code in range(0x21, 0x7F)}
    table["\u3000"] = " "
    for code in range(0xFF61, 0xFF9E):
        half = chr(code)
        table[unicodedata.normalize("NFKC", half)] = half
        for mark in "\uff9e\uff9f":
            full = unicodedata.normalize("NFKC", half + mark)
            if len(full) == 1:
                table[full] = half + mark
    return table


_FULL_TO_HALF = _half_forms()
_HALF_TO_FULL = {half: full for full, half in _FULL_TO_HALF.items()}


def _join_half_kana(text):
    """半角カナを全角に直す(濁点はまとめて1文字に)。"""
    out = []
    index = 0
    while index < len(text):
        pair = text[index:index + 2]
        if len(pair) == 2 and pair[1] in "\uff9e\uff9f" \
                and pair in _HALF_TO_FULL:
            out.append(_HALF_TO_FULL[pair])
            index += 2
            continue
        ch = text[index]
        out.append(_HALF_TO_FULL[ch] if 0xFF61 <= ord(ch) <= 0xFF9D else ch)
        index += 1
    return "".join(out)


def _fuzzy_char(ch):
    other = _FULL_TO_HALF.get(ch) or _HALF_TO_FULL.get(ch)
    if other is None:
        return re.escape(ch)
    return f"(?:{re.escape(ch)}|{re.escape(other)})"


def _fuzzy_class(body):
    """文字クラスに、全角・半角の相手を足す(1文字で表せるものだけ)。"""
    extra = []
    index = 2 if body.startswith("[^") else 1
    while index < len(body) - 1:
        ch = body[index]
        if ch == "\\":
            index += 2
            continue
        if body[index + 1:index + 2] == "-" and index + 2 < len(body) - 1 \
                and body[index + 2] != "\\":
            low = _FULL_TO_HALF.get(ch) or _HALF_TO_FULL.get(ch) or ""
            high = (_FULL_TO_HALF.get(body[index + 2])
                    or _HALF_TO_FULL.get(body[index + 2]) or "")
            if len(low) == len(high) == 1 and low <= high:
                extra.append(f"{re.escape(low)}-{re.escape(high)}")
            index += 3
            continue
        other = _FULL_TO_HALF.get(ch) or _HALF_TO_FULL.get(ch) or ""
        if len(other) == 1:
            extra.append(re.escape(other))
        index += 1
    return body[:-1] + "".join(extra) + "]"


# ---------------------------------------------------------------
# 単語の検索
# ---------------------------------------------------------------
_KINDS = ("A-Za-z0-9_", "一-龥々", "ぁ-ゖー", "ァ-ヺー", "ｦ-ﾟ", "０-９Ａ-Ｚａ-ｚ")


def _kind_of(ch):
    return next((kind for kind in _KINDS if re.match(f"[{kind}]", ch)), None)


def build(text, *, regex, fuzzy=False, word=False):
    """検索の条件(正規表現か・あいまい・単語だけ)を、1つの正規表現に
    まとめる。返した文字列は compile_pattern にそのまま渡せる。"""
    first, last = (text[:1], text[-1:]) if not regex else ("a", "a")
    if fuzzy:
        text = _join_half_kana(text)
        out = []
        source = tokens(text) if regex else (("quoted", ch) for ch in text)
        for kind, token in source:
            if kind in ("literal", "quoted"):
                out.append(_fuzzy_char(token))
            elif kind == "class":
                out.append(_fuzzy_class(token))
            else:
                out.append(token)
        text = "".join(out)
    elif not regex:
        text = re.escape(text)
    if word:
        before = _kind_of(first) if first else None
        after = _kind_of(last) if last else None
        text = ((f"(?<![{before}])" if before else "") + f"(?:{text})"
                + (f"(?![{after}])" if after else ""))
    return text


# ---------------------------------------------------------------
# re の形へ
# ---------------------------------------------------------------
def translate(pattern):
    """秀丸流の書き方を re の書き方に直す。

    (re の式, ヒットにする ( ) の番号か None, \\f の区切りの数) を返す。"""
    parts = [[]]
    target = None
    groups = 0
    for kind, token in tokens(pattern):
        out = parts[-1]
        if kind == "target":
            target = int(token[3:-1])
        elif kind == "quoted":
            out.append(re.escape(token))
        elif kind == "class":
            out.append(re.sub(
                r"\\(.)", lambda m: _CLASS_ESCAPES.get(m[1], m[0]), token,
                flags=re.S))
        elif kind == "escape":
            back = _BACKREF_RX.fullmatch(token)
            code = _CODE_RX.fullmatch(token)
            if token == "\\f":
                parts.append([])
            elif back:
                number = int(back[1])
                out.append(f"(?:\\{number if number > 0 else groups + 1 + number})")
            elif code:
                out.append(re.escape(chr(int(code[1], 16))))
            else:
                out.append(_ESCAPES.get(token[1:], token))
        else:
            if token == "(" or token.startswith("(?P<"):
                groups += 1
            out.append(token)
    if len(parts) == 1:
        return "".join(parts[0]), target, 0
    joined = "".join(f"(?P<_f{n}>{''.join(part)})"
                     for n, part in enumerate(parts))
    return joined, None, len(parts)


class _Hit:
    """ヒット1件。範囲と置換の展開を、秀丸の決まりで答える。"""

    def __init__(self, match, target, splits):
        self._match = match
        self._target = target or 0
        self._splits = splits

    def start(self):
        return self._match.start(self._target)

    def end(self):
        return self._match.end(self._target)

    def span(self):
        return self._match.span(self._target)

    def group(self, *numbers):
        return self._match.group(*(numbers or (self._target,)))

    def expand(self, repl):
        if self._splits:
            def part(match):
                number = int(match[1])
                return (f"\\g<_f{number}>" if number < self._splits else "")
        else:
            def part(match):
                return (f"\\g<{self._target}>" if match[1] == "0"
                        else match[0])
        return self._match.expand(_replace_tags(repl, part))


def _replace_tags(repl, func):
    return re.sub(r"\\(\d)|\\.", lambda m: func(m) if m[1] else m[0],
                  repl, flags=re.S)


class _Pattern:
    """ヒットの範囲が re と違う式の入れ物。使う口だけ re に合わせる。"""

    def __init__(self, rx, target, splits):
        self._rx = rx
        self._target = target
        self._splits = splits
        if target is not None and target > rx.groups:
            raise re.error(f"{target} 番目の ( ) がありません")

    def __getattr__(self, name):
        return getattr(self._rx, name)

    def _wrap(self, match):
        if match is None or match.span(self._target or 0)[0] < 0:
            return None
        return _Hit(match, self._target, self._splits)

    def search(self, text, *limits):
        return next(self.finditer(text, *limits), None)

    def finditer(self, text, *limits):
        for match in self._rx.finditer(text, *limits):
            hit = self._wrap(match)
            if hit is not None:
                yield hit


def compile_pattern(pattern, flags=0):
    """秀丸流の正規表現をコンパイルする。不正なら re.error。"""
    source, target, splits = translate(pattern)
    rx = re.compile(source, flags)
    if target is None and not splits:
        return rx
    return _Pattern(rx, target, splits)


def expand(match, repl):
    """置換文字列を展開する(\\0 はヒットした全体)。"""
    if isinstance(match, _Hit):
        return match.expand(repl)
    return match.expand(_replace_tags(
        repl, lambda m: "\\g<0>" if m[1] == "0" else m[0]))


def substitute(rx, func, text, begin=0, stop=None):
    """範囲の中のヒットを func(ヒット) に置き換えた文字列。"""
    out = []
    done = 0
    for match in rx.finditer(
            text, begin, len(text) if stop is None else stop):
        out.append(text[done:match.start()])
        out.append(func(match))
        done = match.end()
    out.append(text[done:])
    return "".join(out)
