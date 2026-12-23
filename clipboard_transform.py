# clipboard_transform.py
# クリップボードの文字を、貼る前に整える変換。純粋な関数だけ(Qt にも Win32 にも触れない)。
# 小窓(clipboard_popup.py)が TRANSFORMS の順に並べて見せる。
#
# 改行は内部では "\n" にそろえて扱い、載せるときの種別は transform() の戻り値の newline で渡す
# (Qt はクリップボードへ載せるとき必ず "\r\n" に直すので、LF のまま載せるには別の口が要る)。
import re
import unicodedata

CLOSERS = "」』）)】〕］\\]”’\"'"


def normalize(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _break_after(text: str, marks: str) -> str:
    """marks のどれか(続けて並べば全部)と、直後の閉じ括弧の後ろで改行する。
    もう行末なら足さない。改行した先の頭の空白は落とす。"""
    return re.sub(rf"([{marks}]+[{CLOSERS}]*)[ 　]*(?=[^\n{marks}])", r"\1\n", text)


def break_sentences(text: str) -> str:
    return _break_after(text, "。！？")


def break_clauses(text: str) -> str:
    return _break_after(text, "、。！？")


_ITEM = re.compile(r"^\s*([-*+・●■□◆◇○※>#|]|\d+[.)．）]|[（(]\d+[)）])")


def join_lines(text: str) -> str:
    """段落の途中の改行を取り除く(PDF やメールからのコピー用)。空行は段落の区切りとして
    残し、箇条書き・見出し・引用らしい行の前でもつながない。英単語どうしは空白でつなぐ。"""
    out = []
    for line in text.split("\n"):
        body = line.strip(" \t　")
        if (not body or not out or not out[-1] or _ITEM.match(line)):
            out.append(line.rstrip(" \t　") if body else "")
            continue
        prev = out[-1]
        space = " " if (prev[-1] < "\u0100" and body[0] < "\u0100") else ""
        out[-1] = prev + space + body
    return "\n".join(out)


def drop_blank_lines(text: str) -> str:
    return "\n".join(line for line in text.split("\n") if line.strip(" \t　"))


def trim_lines(text: str) -> str:
    return "\n".join(line.strip(" \t　") for line in text.split("\n")).strip("\n")


def ascii_half(text: str) -> str:
    """全角の英数・記号と全角スペースを半角へ(カナや漢字は変えない)。"""
    return "".join(" " if c == "　" else chr(ord(c) - 0xFEE0) if "！" <= c <= "～" else c
                   for c in text)


def kana_full(text: str) -> str:
    """半角カナを全角へ(濁点・半濁点は1文字にまとめる)。"""
    return re.sub(r"[｡-ﾟ]+", lambda m: unicodedata.normalize("NFKC", m.group()), text)


def quote(text: str) -> str:
    return "\n".join(f"> {line}" if line else ">" for line in text.split("\n"))


def _same(text: str) -> str:
    return text


# (id, 見出し, 補足, 関数, 改行の種別)。並びは使う頻度の順
TRANSFORMS = (
    ("sentences", "「。」で改行", "文ごとに1行", break_sentences, "\r\n"),
    ("clauses", "「、」と「。」で改行", "読点でも区切る", break_clauses, "\r\n"),
    ("join", "途中の改行をつなぐ", "空行と箇条書きは残す", join_lines, "\r\n"),
    ("noblank", "空行を消す", "", drop_blank_lines, "\r\n"),
    ("trim", "行の前後の空白を消す", "", trim_lines, "\r\n"),
    ("crlf", "改行を CRLF にする", "Windows の形式", _same, "\r\n"),
    ("lf", "改行を LF にする", "Linux / Mac の形式", _same, "\n"),
    ("ascii", "全角の英数を半角に", "記号と空白も", ascii_half, "\r\n"),
    ("kana", "半角カナを全角に", "", kana_full, "\r\n"),
    ("quote", "引用の「> 」を付ける", "", quote, "\r\n"),
)


def transform(name: str, text: str) -> tuple:
    """(変換した文字, 改行の種別)。文字の中の改行は "\\n"。"""
    for key, _title, _note, func, newline in TRANSFORMS:
        if key == name:
            return func(normalize(text)), newline
    raise KeyError(name)
