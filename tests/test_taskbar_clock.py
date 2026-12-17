# test_taskbar_clock.py
# タスクバーの時計の位置の読み取りと、時計が覆われているかの判定(taskbar_clock.py)、
# それを使うタスクバーウィジェット(taskbar_widget.py)の「時計に重ねる・読めなければ出さない・
# 覆われたら隠す」のテスト。UIA の実機読み取りは扱わない(実機で確かめる)。
import os
import sys
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import taskbar_clock as tc  # noqa: E402

PRIMARY = "Shell_TrayWnd"
SECONDARY = "Shell_SecondaryTrayWnd"


def _qapp():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


def test_pick_clock():
    """名前が「時計」「Clock」で始まるものを選ぶ。名前で決まらず1つだけならそれ。"""
    a = ("ボリューム 80%", (1, 1, 2, 2))
    b = ("時計 8:13 2026/12/18", (10, 0, 79, 48))
    assert tc._pick_clock([a, b]) == (10, 0, 79, 48)
    assert tc._pick_clock([("Clock 8:13", (5, 5, 6, 6))]) == (5, 5, 6, 6)
    assert tc._pick_clock([("???", (3, 3, 4, 4))]) == (3, 3, 4, 4)  # 1つだけ
    assert tc._pick_clock([("???", (3, 3, 4, 4)), ("!!!", (5, 5, 6, 6))]) is None  # 決められない
    assert tc._pick_clock([]) is None


def test_clock_is_covered_z_order():
    """時計の中心を含む最前面の窓がタスクバーなら見えている。他の窓なら覆われている。"""
    clock = (2475, 1392, 2544, 1440)  # 中心 (2509, 1416)
    bar = (1, "", (0, 1392, 2560, 1440), PRIMARY, False, 0)
    fullscreen = (2, "video", (0, 0, 2560, 1440), "Chrome_WidgetWin_1", False, 0)
    elsewhere = (3, "other", (0, 0, 1000, 1000), "Notepad", False, 0)
    mine = (4, "widget", (2481, 1401, 2544, 1432), "Qt6111QWindowToolSaveBits", True, 0)
    overlay = (5, "ov", (0, 0, 2560, 1440), "Overlay", False, tc.WS_EX_TRANSPARENT)

    assert tc.clock_is_covered(clock, [bar]) is False
    # 自分の窓(ウィジェット)が上に乗っているのは前提。覆われたとは見ない
    assert tc.clock_is_covered(clock, [mine, bar]) is False
    # 全画面アプリが前面(Z順で先)ならタスクバーは覆われている
    assert tc.clock_is_covered(clock, [fullscreen, bar]) is True
    # 時計の位置を含まない窓は関係ない
    assert tc.clock_is_covered(clock, [elsewhere, bar]) is False
    # クリックを通すだけのオーバーレイは飛ばす
    assert tc.clock_is_covered(clock, [overlay, bar]) is False
    # セカンダリのタスクバーも同じ扱い
    sec = (6, "", (0, -48, 2560, 0), SECONDARY, False, 0)
    assert tc.clock_is_covered((2483, -48, 2552, 0), [sec]) is False
    # 何も含まない(窓が1つも無い)なら、見えていない扱い
    assert tc.clock_is_covered(clock, []) is True


def test_locator_publishes_and_survives_errors():
    """読み取り関数の結果を共有し、例外が出ても止まらず空(=出さない)にする。"""
    results = [[(1, 2, 3, 4)], RuntimeError("boom"), [(5, 6, 7, 8)]]

    def poller():
        r = results.pop(0) if len(results) > 1 else results[0]
        if isinstance(r, Exception):
            raise r
        return r

    saved = tc.POLL_INTERVAL_SECONDS
    tc.POLL_INTERVAL_SECONDS = 0.05
    loc = tc.ClockLocator(poll_poller=poller)
    try:
        loc.start()
        assert loc.latest(wait=True) == [(1, 2, 3, 4)]
        seen_error = False
        deadline = time.time() + 3
        while time.time() < deadline:
            if loc.latest() == [] and loc.last_error:
                seen_error = True
                break
            time.sleep(0.02)
        assert seen_error, "例外のとき空になり last_error が残る"
        deadline = time.time() + 3
        while time.time() < deadline and loc.latest() != [(5, 6, 7, 8)]:
            time.sleep(0.02)
        assert loc.latest() == [(5, 6, 7, 8)], "例外のあとも読み取りを続ける"
    finally:
        loc.stop()
        tc.POLL_INTERVAL_SECONDS = saved


class _FakeLocator:
    def __init__(self, clocks):
        self.clocks = clocks

    def latest(self, wait=False):
        return list(self.clocks)

    def start(self):
        pass


def _make_widget(clocks, taskbar):
    """UIA の代わりに偽の ClockLocator を差した TaskbarWidget を作る。"""
    from unittest import mock

    import taskbar_widget as tw
    from PySide6.QtCore import QRect

    _qapp()
    fake = _FakeLocator(clocks)
    # _find_clock は呼ぶたびに get_locator() を引くので、差し替えは widget が生きている間
    # 続ける(呼び出し側で _restore() を呼んで戻す)。
    original = tc.get_locator
    tc.get_locator = lambda: fake
    _RESTORE.append(lambda: setattr(tc, "get_locator", original))
    features = mock.MagicMock()
    widget = tw.TaskbarWidget(
        {"taskbar_widget": {"launcher_enabled": False, "background_color": "#202020",
                            "height": 31, "width": 59}},
        None, features, features, QRect(*taskbar), "SCREEN-A")
    return widget, fake


_RESTORE = []


def _restore():
    while _RESTORE:
        _RESTORE.pop()()


def test_widget_centers_on_clock_and_hides_without_clock():
    """時計の中心に合わせて置く。時計が読めなければ代わりの位置を使わず、出さない。"""
    from unittest import mock

    import taskbar_widget as tw

    clock = (2475, 1392, 2544, 1440)  # 69x48。中心 (2509.5, 1416)
    widget, fake = _make_widget([clock], (0, 1392, 2560, 48))
    uncovered = mock.patch.object(tc, "clock_is_covered", lambda *_a, **_k: False)
    with uncovered:
        rect = widget._resolve_geometry()
        assert rect is not None
        assert (rect.width(), rect.height()) == (59, 31)
        # 左右・上下とも時計の真ん中(端数は切り捨て)
        assert rect.x() == 2475 + (69 - 59) // 2
        assert rect.y() == 1392 + (48 - 31) // 2
        # 他の画面の時計(この画面のタスクバーに中心が入らない)は使わない
        fake.clocks = [(2483, -48, 2552, 0)]
        assert widget._resolve_geometry() is None
        # 何も読めない
        fake.clocks = []
        assert widget._resolve_geometry() is None
    widget.close()
    _restore()
    assert tw  # import の確認


def test_widget_sync_shows_hides_and_follows():
    """見えている間は時計に付いて回り、覆われたら隠し、戻ったら出す。"""
    from unittest import mock

    clock = (2475, 1392, 2544, 1440)
    widget, fake = _make_widget([clock], (0, 1392, 2560, 48))
    state = {"covered": False}
    patch = mock.patch.object(tc, "clock_is_covered", lambda *_a, **_k: state["covered"])
    patch_colors = mock.patch.object(widget, "_apply_colors", lambda **_k: None)
    with patch, patch_colors:
        assert widget._sync_with_clock() is True and widget.isVisible()
        first = widget.geometry()

        # 時計が動いたら付いて行く(拡大率やタスクバーの高さが変わった場合の代わり)
        fake.clocks = [(2400, 1392, 2469, 1440)]
        assert widget._sync_with_clock() is True
        assert widget.geometry().x() == first.x() - 75

        # 全画面アプリなどに覆われたら隠す
        state["covered"] = True
        assert widget._sync_with_clock() is False and not widget.isVisible()
        # 戻ったら出す
        state["covered"] = False
        assert widget._sync_with_clock() is True and widget.isVisible()

        # 時計が読めなくなったら隠す。出し直しはしない
        fake.clocks = []
        assert widget._sync_with_clock() is False and not widget.isVisible()
        fake.clocks = [clock]
        assert widget._sync_with_clock() is True

        # 画面ミラーが覆っている間は隠す(見張りが動いている間だけ効く。stop 後に出し直さない)
        widget._watch_timer.start()
        widget.set_app_covered(True)
        assert not widget.isVisible()
        widget.set_app_covered(False)
        assert widget._sync_with_clock() is True
    widget.close()
    assert not widget._watch_timer.isActive(), "close で見張りを止める(隠した窓を出し直さない)"
    _restore()


def test_widget_saved_offset_is_relative_to_clock():
    """ドラッグで決めたずれは、時計の中心を基準に保存され、時計が動いても保たれる。"""
    from unittest import mock

    import taskbar_widget as tw

    clock = (2475, 1392, 2544, 1440)
    widget, fake = _make_widget([clock], (0, 1392, 2560, 48))
    saved = {}
    with mock.patch.object(tc, "clock_is_covered", lambda *_a, **_k: False), \
            mock.patch.object(tw, "save_config", lambda app, path, **v: saved.update(v)):
        rect = widget._resolve_geometry()
        widget.setGeometry(rect.translated(-20, 3))  # ドラッグしたつもり
        widget._save_position()
        assert saved["clock_offsets"] == {"SCREEN-A": {"dx": -20, "dy": 3}}, saved
        widget._config["clock_offsets"] = saved["clock_offsets"]
        # 時計が別の位置に動いても、同じずれで付いて行く
        fake.clocks = [(2400, 1392, 2469, 1440)]
        moved = widget._resolve_geometry()
        assert moved.x() == 2400 + (69 - 59) // 2 - 20
        assert moved.y() == 1392 + (48 - 31) // 2 + 3
        # 以前の positions は読まない
        widget._config["clock_offsets"] = {}
        widget._config["positions"] = {"SCREEN-A": {"right": 19, "top": 10}}
        assert widget._saved_offset() == (0, 0)
    widget.close()
    _restore()


def main() -> int:
    tests = [(name, fn) for name, fn in sorted(globals().items())
             if name.startswith("test_") and callable(fn)]
    failed = 0
    for name, fn in tests:
        try:
            fn()
            print(f"ok    {name}")
        except Exception as e:  # noqa: BLE001
            failed += 1
            import traceback

            traceback.print_exc()
            print(f"FAIL  {name}: {type(e).__name__}: {e}")
    print(f"\n{len(tests) - failed}/{len(tests)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
