# tests/test_clipboard_popup.py
# クリップボード履歴の小窓(clipboard_popup.py)と変換(clipboard_transform.py)を確かめる。
# 本物のクリップボード・キー送信は使わない(test_clipboard_history の偽物を借りる)。
#
#   & "$env:USERPROFILE\.venvs\tray-tools\Scripts\python.exe" tests\test_clipboard_popup.py
import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_clipboard_history as base  # noqa: E402
from PySide6.QtCore import QPoint, QRect, QSize, Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

import clipboard_history as ch  # noqa: E402
import clipboard_popup as cp  # noqa: E402
import clipboard_transform as ct  # noqa: E402

APP = QApplication.instance() or QApplication([])


def tr(name, text):
    return ct.transform(name, text)[0]


def test_sentence_breaks():
    assert tr("sentences", "今日は晴れ。明日は雨。\n次。") == "今日は晴れ。\n明日は雨。\n次。"
    assert tr("sentences", "「はい。」と言った。本当？！そう。") == "「はい。」\nと言った。\n本当？！\nそう。"
    assert tr("sentences", "値は 3.14 です。Yes.") == "値は 3.14 です。\nYes."
    assert tr("clauses", "赤、青、緑。以上") == "赤、\n青、\n緑。\n以上"
    once = tr("clauses", "赤、青。緑")
    assert tr("clauses", once) == once                  # 二度掛けても増えない


def test_wrap_long_sentences():
    long = ("来週の定例会議では、先月から続けている基地局の評価作業について、各担当から進み具合を報告してもらったうえで、"
            "残っている課題の優先順位を決め、年度末までの予定をご確認いただく流れを考えています。短い文。")
    got = tr("wrap", long).split("\n")
    assert "".join(got) == long and all(len(x) <= 80 for x in got) and got[-1] == "短い文。", got
    assert got[0].endswith("、"), got                                  # 読点が優先
    plain = "この資料は基地局の評価作業の進み具合と残っている課題の一覧をまとめたものを関係する担当の方々へ共有してからご確認いただく" * 2
    got = tr("wrap", plain).split("\n")
    assert "".join(got) == plain and all(8 <= len(x) <= 80 for x in got[:-1]), got
    assert got[0][-1] in "をにはがでともへのてばや", got                  # 読点が無ければ文節の終わり
    assert tr("wrap", "あ" * 80) == "あ" * 80 and len(tr("wrap", "漢" * 200).split("\n")) == 3
    url = "https://example.com/" + "a1/" * 60
    assert url in tr("wrap", "資料はこちらです " + url + " を見てください。").split("\n")
    once = tr("wrap", long + plain)
    assert tr("wrap", once) == once


def test_join_keeps_structure():
    assert tr("join", "長い文が途中で\r\n折り返された。\r\n\r\n次の段落") == "長い文が途中で折り返された。\n\n次の段落"
    assert tr("join", "hello\nworld") == "hello world"
    assert tr("join", "見出し\n・一つ目の\n  続き\n・二つ目\n1. 三つ目") == "見出し\n・一つ目の続き\n・二つ目\n1. 三つ目"


def test_other_transforms():
    assert tr("noblank", "a\n\n　\nb") == "a\nb"
    assert tr("trim", "　a \n b") == "a\nb"
    assert tr("ascii", "ＡＢＣ　１２３カナ、漢字（注）") == "ABC 123カナ、漢字(注)"
    assert tr("kana", "ｶﾞｷﾞ ﾊﾟ abc") == "ガギ パ abc"
    assert tr("quote", "a\n\nb") == "> a\n>\n> b"
    assert ct.transform("lf", "a\r\nb") == ("a\nb", "\n")
    assert ct.transform("crlf", "a\nb") == ("a\nb", "\r\n")


def test_place_stays_on_screen():
    area, size = QRect(0, 0, 1920, 1040), QSize(400, 470)
    for point in (QPoint(10, 10), QPoint(1910, 1030), QPoint(900, 700), QPoint(-50, 2000)):
        assert area.contains(QRect(cp.place(point, size, area), size)), point


def make(*texts):
    ctrl, clip, _seq, sends, notes = base.make_controller(APP)
    raw = []
    ctrl._put_raw = lambda text: raw.append(text) or True
    for text in texts:
        ctrl.history.add(ch.Entry(text=text, html="<b>x</b>" if "書式" in text else ""))
    popup = cp.ClipboardPopup(ctrl, theme="light", anchor=QPoint(100, 100))
    popup.closed.connect(ctrl._on_window_closed)
    ctrl.window = popup
    popup.show()
    return ctrl, clip, popup, sends, raw


def key(popup, code, mods=Qt.NoModifier):
    QTest.keyClick(popup if popup.in_transform() else popup.search, code, mods)


def test_pick_by_enter_and_number():
    ctrl, clip, popup, sends, _raw = make("古い", "中", "新しい")
    key(popup, Qt.Key_Down)
    key(popup, Qt.Key_Return)
    base.process_events(APP, 300)
    assert clip.mimeData().text() == "中" and sends and ctrl.window is None
    ctrl, clip, popup, sends, _raw = make("古い", "中", "新しい")
    key(popup, Qt.Key_3)
    assert clip.mimeData().text() == "古い"
    ctrl, clip, popup, sends, _raw = make("a")
    key(popup, Qt.Key_Return, Qt.ControlModifier)
    base.process_events(APP, 300)
    assert clip.mimeData().text() == "a" and not sends      # 載せるだけ


def test_plain_paste_drops_format():
    _ctrl, clip, popup, _sends, _raw = make("書式つき")
    key(popup, Qt.Key_Return, Qt.ShiftModifier)
    assert clip.mimeData().text() == "書式つき" and not clip.mimeData().hasHtml()


def test_search_then_number_goes_to_search():
    _ctrl, _clip, popup, _sends, _raw = make("abc1", "xyz", "abc2")
    QTest.keyClicks(popup.search, "abc")
    assert popup.list.count() == 2
    key(popup, Qt.Key_1)
    assert popup.search.text() == "abc1" and popup.list.count() == 1
    popup.close()


def test_transform_page():
    ctrl, clip, popup, _sends, raw = make("一つ。二つ。")
    key(popup, Qt.Key_Right)
    assert popup.in_transform() and popup.preview.text() == "一つ。\n二つ。"
    key(popup, Qt.Key_Left)
    assert not popup.in_transform() and popup.preview.text() == "一つ。二つ。"
    assert popup.search.hasFocus() or not popup.isActiveWindow()
    key(popup, Qt.Key_Tab)
    key(popup, Qt.Key_Return)
    assert clip.mimeData().text() == "一つ。\n二つ。" and not raw
    assert [e.text for e in ctrl.history.entries()] == ["一つ。二つ。"]     # 履歴は変わらない
    _ctrl, _clip, popup, _sends, raw = make("a\r\nb")
    key(popup, Qt.Key_Right)
    key(popup, Qt.Key_8)
    assert raw == ["a\nb"]                                  # LF は Qt を通さずに載せる


def test_transforms_are_visible_from_the_start():
    _ctrl, clip, popup, _sends, _raw = make("一つ。二つ。")
    assert not popup.in_transform() and popup.transforms.isVisible() and popup.list.isVisible()
    assert popup.title.text().startswith("→") and popup.transforms.currentRow() == -1
    rect = popup.transforms.visualItemRect(popup.transforms.item(0))       # 右へ移らずに、直接押せる
    QTest.mouseClick(popup.transforms.viewport(), Qt.LeftButton, pos=rect.center())
    assert clip.mimeData().text() == "一つ。\n二つ。"


def test_empty_history_and_image_do_not_break():
    ctrl, _clip, popup, _sends, _raw = make()
    for code in (Qt.Key_Return, Qt.Key_Right, Qt.Key_Down, Qt.Key_Delete, Qt.Key_1):
        key(popup, code)
    assert not popup.in_transform()
    ctrl.history.add(ch.Entry(kind=ch.KIND_IMAGE, image=b"broken", width=3, height=2))
    popup.refresh()
    popup.grab()
    key(popup, Qt.Key_Right)
    assert not popup.in_transform()                         # 画像に変換は無い
    popup.close()


def test_hotkeys_never_suppress_modifiers():
    import hotkeys
    assert not hotkeys.SUPPRESS_NAMES


def main():
    tests = [(n, f) for n, f in globals().items() if n.startswith("test_") and callable(f)]
    failed = 0
    for name, fn in tests:
        try:
            fn()
            print("ok  ", name)
        except Exception as e:  # noqa: BLE001
            import traceback
            traceback.print_exc()
            failed += 1
            print("FAIL", name, type(e).__name__, e)
    print(f"{len(tests) - failed}/{len(tests)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
