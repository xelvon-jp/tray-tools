# 秀丸に寄せた EDDy の操作(単語の区切り・括弧・字下げ・変換など)の確認。
# 画面は出さない(offscreen)。
#
#   & "$env:USERPROFILE\.venvs\tray-tools\Scripts\python.exe" tests\test_editor_hidemaru.py
import os
import sys
import tempfile
import time
import traceback
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtGui import QTextCursor  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

import editor  # noqa: E402
from editor import convert, hmregex, rxfind, wordnav  # noqa: E402

APP = QApplication.instance() or QApplication([])
KEY = Qt.Key
CTRL = Qt.KeyboardModifier.ControlModifier
SHIFT = Qt.KeyboardModifier.ShiftModifier
_TMP = tempfile.TemporaryDirectory()
_count = 0


def make(text="", settings=None):
    global _count
    _count += 1
    window = editor.create_window(
        None, session_path=Path(_TMP.name) / f"s{_count}.json",
        editor_settings=settings or {})
    window.resize(700, 500)
    window.show()
    window._edit.setPlainText(text)
    window._edit.forget_last_edit()
    window.activateWindow()
    window._edit.setFocus()
    APP.processEvents()
    return window


def put(window, position, anchor=None):
    cursor = window._edit.textCursor()
    cursor.setPosition(position if anchor is None else anchor)
    if anchor is not None:
        cursor.setPosition(position, QTextCursor.MoveMode.KeepAnchor)
    window._edit.setTextCursor(cursor)


def pos(window):
    return window._edit.textCursor().position()


def press(window, key, mods=Qt.KeyboardModifier.NoModifier):
    QTest.keyClick(window._edit, key, mods)


def test_word_boundaries_match_hidemaru():
    # 秀丸の「単語右」を実際に動かして測った区切り。
    for expected in (
            "今日/は/Python/で/テスト/を/書/きます/。",
            "foo  /bar./baz(/qux)  /end",
            "東京/タワー/へ/行/った",
            "ABC/１２３/abc /あいう",
            "データ/の/読/み/込/みと/ｶﾅ/処理",
            "a_b-/c+/d #/x",
            "「/引用/」/、/です/…",
            "人々/の/サーバー/1/台目",
            "  /字下/げ/　/全角空白/　/後",
            "email@/example./com /と /https:///a./b//c?/d=/1"):
        # 区切りの / と、元の文にある / を分けるため、位置で比べる。
        text = {"email@/": "email@example.com と https://a.b/c?d=1"}.get(
            expected[:7], expected.replace("/", ""))
        starts = wordnav.word_starts(text)
        got = "/".join(text[a:b] for a, b in
                       zip(starts, starts[1:] + [len(text)]))
        assert got == expected, (got, expected)


def test_ctrl_arrows_and_word_delete():
    window = make("今日はPythonで\n次の行")
    put(window, 0)
    seen = []
    for _ in range(6):
        press(window, KEY.Key_Right, CTRL)
        seen.append(pos(window))
    assert seen == [2, 3, 9, 10, 11, 12], seen     # 行末 → 次の行の頭
    press(window, KEY.Key_Left, CTRL)
    press(window, KEY.Key_Left, CTRL)
    assert pos(window) == 10 - 0 or pos(window) == 9
    put(window, 3)
    press(window, KEY.Key_Right, CTRL | SHIFT)
    assert window._edit.textCursor().selectedText() == "Python"
    put(window, 9)
    press(window, KEY.Key_Backspace, CTRL)
    assert window.text().startswith("今日はで")
    press(window, KEY.Key_Z, CTRL)
    assert window.text().startswith("今日はPythonで")
    put(window, 0)
    press(window, KEY.Key_Delete, CTRL)
    assert window.text().startswith("はPython")


def test_word_with_emoji():
    window = make("😀絵文字 x")
    put(window, 0)
    press(window, KEY.Key_Right, CTRL)
    assert pos(window) == 2
    assert window._word_at_cursor() == "絵文字"


def test_third_of_page():
    window = make("\n".join(str(n) for n in range(200)))
    put(window, 0)
    third = window._edit.page_step_lines() // 3
    press(window, KEY.Key_Down, CTRL)
    assert window._edit.textCursor().blockNumber() == third
    press(window, KEY.Key_Up, CTRL)
    assert window._edit.textCursor().blockNumber() == 0


def test_goto_last_edit():
    window = make("\n".join("あいう" for _ in range(100)))
    assert window.execute_command("goto_last_edit") is None \
        or pos(window) == 0
    put(window, window._edit.document().findBlockByNumber(80).position())
    QTest.keyClicks(window._edit, "ab")
    edited = pos(window)
    put(window, 0)
    press(window, KEY.Key_L, CTRL)
    APP.processEvents()
    assert pos(window) == edited


def test_matching_bracket():
    text = "a(b[c]\n「d（e）」)z"
    window = make(text)
    put(window, 1)
    window.execute_command("goto_matching_bracket")
    assert pos(window) == text.rindex(")")
    window.execute_command("goto_matching_bracket")
    assert pos(window) == 1
    put(window, 0)
    window.execute_command("goto_matching_bracket")
    assert pos(window) == 0
    document = window._edit.document()
    assert wordnav.matching_bracket(document, 1, limit=3) is None
    window._edit.setPlainText("((")
    assert wordnav.matching_bracket(document, 0) is None


def test_auto_indent():
    window = make("\t　abc")
    put(window, 5)
    press(window, KEY.Key_Return)
    QTest.keyClicks(window._edit, "x")
    assert window.text() == "\t　abc\n\t　x", repr(window.text())
    # 字下げの途中で改行したときは、そこまでの分だけ引き継ぐ。
    put(window, 1)
    press(window, KEY.Key_Return)
    assert window.text().startswith("\t\n\t　abc")
    window._edit.setPlainText("  ab")
    put(window, 3)
    press(window, KEY.Key_Return, SHIFT)
    assert window.text() == "  \n  ab" and pos(window) == 2
    window.set_auto_indent(False)
    window._edit.setPlainText("  ab")
    put(window, 4)
    press(window, KEY.Key_Return)
    assert window.text() == "  ab\n"


def test_duplicate_line():
    window = make("abc\ndef")
    put(window, 2)
    window.execute_command("duplicate_line")
    assert window.text() == "abc\nabc\ndef" and pos(window) == 6
    press(window, KEY.Key_Z, CTRL)
    assert window.text() == "abc\ndef"


def test_conversions():
    source = "ガギ・ｶﾞｷﾞ「あゔ」ＡＢ　abc ー"
    assert convert.ascii_to_half(source) == "ガギ・ｶﾞｷﾞ「あゔ」AB abc ー"
    assert convert.ascii_to_full("a1!ｱ ア") == "ａ１！ｱ　ア"
    assert convert.katakana_to_half(source) \
        == "ｶﾞｷﾞ・ｶﾞｷﾞ「あゔ」ＡＢ　abc ｰ"
    assert convert.katakana_to_full(source) \
        == "ガギ・ガギ「あゔ」ＡＢ　abc ー"
    assert convert.to_katakana("あゔゝｶﾞ漢") == "アヴヽガ漢"
    assert convert.to_hiragana("アヴヽｶﾞー漢") == "あゔゝがー漢"
    assert convert.kana_to_half("がアｱa") == "ｶﾞｱｱa"
    window = make("カナabc")
    put(window, 5, anchor=0)
    window.execute_command("convert_hiragana")
    assert window.text() == "かなabc"


def wait(condition, seconds=8):
    limit = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < limit, "時間切れ"
        APP.processEvents()
        time.sleep(0.01)


def run_rx(pattern, repl, text, **options):
    if options:
        pattern = hmregex.build(pattern, **options)
    return rxfind.run_operation(
        "replace_all", text=text, pattern=pattern, repl=repl)["text"]


def test_hidemaru_regex():
    assert run_rx(r".+\fさんは\f.+\fさんの友達です", r"\2さんは\0さんの友達です",
                  "ＡさんはＢさんの友達です") == "ＢさんはＡさんの友達です"
    assert run_rx(r"(?\2)(aaa)(bbb)(ccc)", r"[\0]", "aaabbbccc") \
        == "aaa[bbb]ccc"
    assert run_rx(r"\<T\w+", r"<\0>", "Tab xTab") == "<Tab> xTab"
    assert run_rx(r"\Qa.b\E", "#", "a.b axb") == "# axb"
    assert run_rx(r"(.)\g{1}", "#", "aab") == "#b"
    # ふつうの正規表現はこれまでどおり。
    assert run_rx(r"(\w+)=(\d+)", r"\2=\1", "a=1, b=22") == "1=a, 22=b"
    assert run_rx(r"^", "> ", "a\nb") == "> a\n> b"
    # 同じプロセスで動く側(フォルダ内の置換)も同じ結果になる。
    rx = rxfind.compile_search(r"a\f.\fc")
    assert rxfind.replace_all_text("abc", rx, r"\1") == ("b", 1)
    try:
        rxfind.compile_search(r"(?\3)(a)")
        raise AssertionError("不正な番号が通った")
    except rxfind.RegexFault:
        pass


def test_fuzzy_and_word():
    fuzzy = {"regex": False, "fuzzy": True}
    assert run_rx("バージョン", "#", "ﾊﾞｰｼﾞｮﾝとバージョン", **fuzzy) == "#と#"
    assert run_rx("ﾊﾞｰｼﾞｮﾝ", "#", "バージョン", **fuzzy) == "#"
    assert run_rx("a 1(", "#", "Ａ　１（", **fuzzy) == "#"
    assert run_rx("^[a-c]+ズ$", "#", "ａbｽﾞ", regex=True, fuzzy=True) == "#"
    word = {"regex": False, "word": True}
    assert run_rx("i", "#", "int i; i2 (i)", **word) == "int #; i2 (#)"
    assert run_rx("東京", "#", "東京タワー東京都", **word) == "#タワー東京都"


def selected(window):
    return window._edit.textCursor().selectedText()


def test_find_bar_options():
    window = make("int i; i = 1\nint i;\nend i")
    put(window, 0)
    window.show_find_bar()
    window._find_edit.setText("i")
    window._find_word.setChecked(True)
    used = window.execute_command("find_next")
    wait(lambda: selected(window) == "i")
    assert window._edit.textCursor().selectionStart() == 4
    window.execute_command("find_next")
    wait(lambda: window._edit.textCursor().selectionStart() == 7)
    # 検索を始めた所へ戻る。
    window.return_to_search_start()
    assert pos(window) == 0
    # 2行目だけを置換する。
    window._find_word.setChecked(False)
    text = window.text()
    put(window, text.index("\nend"), anchor=text.index("int i;\nend"))
    window._find_scope_check.setChecked(True)
    window._replace_edit.setText(r"\1")      # 正規表現でないので文字どおり
    window.execute_command("replace_all")
    wait(lambda: r"\1nt \1;" in window.text())
    assert window.text() == "int i; i = 1\n\\1nt \\1;\nend i"
    begin, end = window._scope_range()
    assert window.text()[begin:end] == r"\1nt \1;"
    # 範囲の中だけを巡る。
    window._find_edit.setText("t")
    for _ in range(3):
        window.execute_command("find_next")
        limit = time.monotonic() + 0.4
        while time.monotonic() < limit:
            APP.processEvents()
        start = window._edit.textCursor().selectionStart()
        assert begin <= start < end, start
    window._hide_find_bar()
    assert window._scope_range() is None
    assert used is None or used


def test_scope_needs_selection():
    window = make("abc")
    window.show_find_bar()
    window._find_scope_check.setChecked(True)
    assert not window._find_scope_check.isChecked()


def main():
    failed = 0
    tests = [(n, f) for n, f in list(globals().items())
             if n.startswith("test_") and callable(f)]
    for name, fn in tests:
        try:
            fn()
            print("ok  ", name)
        except Exception:  # noqa: BLE001
            traceback.print_exc()
            print("FAIL", name)
            failed += 1
    print(f"{len(tests) - failed}/{len(tests)} passed")
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(1 if failed else 0)


if __name__ == "__main__":
    main()
