# tests/test_capture_overlay_snap.py
# FrozenSelectionOverlay のエッジ吸着の結合テスト。合成した凍結画像を外から渡し、
# 画面には出さず(show しない)、マウス/キーのイベントをウィジェットへ直接送って確かめる。
# 実際のマウス・キー入力は送らない。
#
#   $env:PYTHONUTF8=1; & "$env:USERPROFILE\.venvs\tray-tools\Scripts\python.exe" tests\test_capture_overlay_snap.py
#
# 環境変数 SNAP_GRAB_DIR を渡すと、見た目の確認用に描画結果の PNG をそこへ書く。
# 固まったときのために faulthandler で120秒後に強制終了する。
import faulthandler
import os
import sys
from pathlib import Path

faulthandler.dump_traceback_later(120, exit=True)
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

from PySide6.QtCore import QEvent, QPointF, QRect, Qt  # noqa: E402
from PySide6.QtGui import QColor, QImage, QKeyEvent, QMouseEvent, QPainter  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

import capture_overlay  # noqa: E402
import capture_snap  # noqa: E402
from capture_grab import virtual_geometry  # noqa: E402

app = QApplication.instance() or QApplication(sys.argv)
capture_snap.prewarm()

BOX = (100, 60, 180, 140)  # 黒い1px枠の矩形 [x0,x1)×[y0,y1)


def make_image(dpr=1.0) -> QImage:
    geometry = virtual_geometry()
    w, h = int(geometry.width() * dpr), int(geometry.height() * dpr)
    image = QImage(w, h, QImage.Format_ARGB32)
    image.fill(QColor("white"))
    painter = QPainter(image)
    painter.setPen(QColor("black"))
    painter.setBrush(Qt.NoBrush)
    painter.drawRect(BOX[0], BOX[1], BOX[2] - BOX[0] - 1, BOX[3] - BOX[1] - 1)
    painter.end()
    image.setDevicePixelRatio(dpr)
    return image


def make_overlay(settings=None, dpr=1.0):
    overlay = capture_overlay.FrozenSelectionOverlay(
        settings, image=make_image(dpr), monitor_rects=[(0, 0, 800, 600)])
    overlay.emitted = []
    overlay.selection_made.connect(overlay.emitted.append)
    return overlay


def mouse(overlay, kind, pos, modifiers=Qt.NoModifier):
    p = QPointF(*pos)
    button = Qt.NoButton if kind == QEvent.MouseMove else Qt.LeftButton
    buttons = Qt.NoButton if kind == QEvent.MouseButtonRelease else Qt.LeftButton
    event = QMouseEvent(kind, p, p, button, buttons, modifiers)
    {QEvent.MouseButtonPress: overlay.mousePressEvent,
     QEvent.MouseMove: overlay.mouseMoveEvent,
     QEvent.MouseButtonRelease: overlay.mouseReleaseEvent}[kind](event)


def drag(overlay, start, end, modifiers=Qt.NoModifier, release=True):
    mouse(overlay, QEvent.MouseButtonPress, start, modifiers)
    mouse(overlay, QEvent.MouseMove, end, modifiers)
    if release:
        mouse(overlay, QEvent.MouseButtonRelease, end, modifiers)


def click(overlay, pos, modifiers=Qt.NoModifier):
    mouse(overlay, QEvent.MouseButtonPress, pos, modifiers)
    mouse(overlay, QEvent.MouseButtonRelease, pos, modifiers)


def dbl(overlay, pos, modifiers=Qt.NoModifier):
    p = QPointF(*pos)
    overlay.mouseDoubleClickEvent(
        QMouseEvent(QEvent.MouseButtonDblClick, p, p, Qt.LeftButton, Qt.LeftButton, modifiers))


def key(overlay, kind, qt_key, modifiers=Qt.NoModifier):
    event = QKeyEvent(kind, qt_key, modifiers)
    (overlay.keyPressEvent if kind == QEvent.KeyPress else overlay.keyReleaseEvent)(event)


def render(overlay) -> QImage:
    out = QImage(overlay.size(), QImage.Format_ARGB32)
    out.fill(0)
    overlay.render(out)
    return out


def has_green(image, x, y0, y1) -> bool:
    for yy in range(y0, y1):
        for xx in (x - 1, x, x + 1):
            c = image.pixelColor(xx, yy)
            if abs(c.red() - 160) < 30 and abs(c.green() - 230) < 30 and abs(c.blue() - 40) < 30:
                return True
    return False


def test_snaps_on_release_and_crop_uses_snapped_rect():
    overlay = make_overlay()
    assert overlay._snap_field is not None
    drag(overlay, (95, 55), (184, 135))
    assert len(overlay.emitted) == 1
    rect = overlay.emitted[0].translated(-overlay._origin)
    assert (rect.left(), rect.top(), rect.width(), rect.height()) == (100, 60, 80, 80), rect
    cropped = overlay.crop(overlay.emitted[0])
    assert (cropped.width(), cropped.height()) == (80, 80)
    # 枠線を含めて切っている(左上の画素が黒)
    assert cropped.pixelColor(0, 0).red() < 50 and cropped.pixelColor(79, 79).red() < 50


def test_ctrl_inverts_and_release_decides():
    overlay = make_overlay()
    drag(overlay, (95, 55), (184, 135), Qt.ControlModifier)  # Ctrl を押したまま離す → 吸わない
    rect = overlay.emitted[0].translated(-overlay._origin)
    assert (rect.left(), rect.top(), rect.width(), rect.height()) == (95, 55, 90, 81), rect
    cropped = overlay.crop(overlay.emitted[0])
    assert (cropped.width(), cropped.height()) == (90, 81)

    # ドラッグ中に Ctrl を押して離す(マウスは動かさない)→ 離した瞬間の状態で確定
    overlay = make_overlay()
    drag(overlay, (95, 55), (184, 135), release=False)
    assert overlay._snap_result is not None
    key(overlay, QEvent.KeyPress, Qt.Key_Control, Qt.ControlModifier)
    assert overlay._snap_result is None
    key(overlay, QEvent.KeyRelease, Qt.Key_Control)
    assert overlay._snap_result is not None
    mouse(overlay, QEvent.MouseButtonRelease, (184, 135))
    rect = overlay.emitted[0].translated(-overlay._origin)
    assert (rect.width(), rect.height()) == (80, 80)


def test_setting_off_and_ctrl_on():
    overlay = make_overlay({"snap_enabled": False})
    drag(overlay, (95, 55), (184, 135))
    assert overlay.emitted[0].width() == 90  # 既定オフなので生
    overlay = make_overlay({"snap_enabled": False})
    drag(overlay, (95, 55), (184, 135), Qt.ControlModifier)  # Ctrl で一時オン
    assert overlay.emitted[0].width() == 80


def test_distance_zero_and_not_ready():
    overlay = make_overlay({"snap_distance_px": 0})
    assert overlay._snap_field is None
    drag(overlay, (95, 55), (184, 135), Qt.ControlModifier)
    drag(overlay, (95, 55), (184, 135))
    assert overlay.emitted[-1].width() == 90
    # numpy が先読みできていない間は吸着しない(例外も出さず普通に選べる)
    saved = capture_snap._np
    capture_snap._np = None
    try:
        overlay = make_overlay()
    finally:
        capture_snap._np = saved
    assert overlay._snap_field is None
    drag(overlay, (95, 55), (184, 135))
    assert overlay.emitted[0].width() == 90
    assert overlay.crop(overlay.emitted[0]).width() == 90


def test_small_click_not_snapped():
    overlay = make_overlay()
    drag(overlay, (98, 58), (100, 60))  # 3x3 → 窓選択の扱い(吸着しない)
    assert overlay._snap_result is None and overlay._final_device is None


def test_monitor_edge_snap():
    overlay = make_overlay()
    w, h = overlay.width(), overlay.height()
    drag(overlay, (300, 300), (w - 4, h - 3))
    rect = overlay.emitted[0].translated(-overlay._origin)
    assert rect.right() + 1 == w and rect.bottom() + 1 == h, rect


def test_hidpi_crop_uses_device_rect():
    overlay = make_overlay(dpr=1.5)
    assert overlay._dpr == 1.5
    # 枠は物理 100..180 × 60..140(論理では 66.7..120 × 40..93.3 で、整数にならない)。
    # 論理座標で枠の近くを選ぶと、物理の枠にぴったり吸って 80x80 で切れる。
    drag(overlay, (66, 41), (122, 92))
    assert len(overlay.emitted) == 1
    cropped = overlay.crop(overlay.emitted[0])
    assert (cropped.width(), cropped.height()) == (80, 80), (cropped.width(), cropped.height())
    assert cropped.pixelColor(0, 0).red() < 100 and cropped.pixelColor(79, 79).red() < 100


def hover(overlay, pos, modifiers=Qt.NoModifier):
    mouse(overlay, QEvent.MouseMove, pos, modifiers)


def test_hover_guides_and_start_snap():
    overlay = make_overlay()
    hover(overlay, (96, 56))
    assert overlay._hover_snap == (100, 60), overlay._hover_snap
    assert "吸着(角)" in overlay._hover_suffix()
    # 押した瞬間の始点がガイドの位置へ移り、そのまま吸着後の矩形で確定する
    mouse(overlay, QEvent.MouseButtonPress, (96, 56))
    assert (overlay._start.x(), overlay._start.y()) == (100, 60)
    mouse(overlay, QEvent.MouseMove, (184, 135))
    mouse(overlay, QEvent.MouseButtonRelease, (184, 135))
    cropped = overlay.crop(overlay.emitted[0])
    assert (cropped.width(), cropped.height()) == (80, 80)


def test_hover_single_axis_and_none():
    overlay = make_overlay()
    hover(overlay, (97, 100))
    assert overlay._hover_snap == (100, None)
    assert "縦線" in overlay._hover_suffix()
    hover(overlay, (300, 400))
    assert overlay._hover_snap == (None, None)
    assert "吸着先なし" in overlay._hover_suffix()
    mouse(overlay, QEvent.MouseButtonPress, (300, 400))  # 吸わない所では始点はそのまま
    assert (overlay._start.x(), overlay._start.y()) == (300, 400)


def test_hover_ctrl_inverts():
    overlay = make_overlay()
    hover(overlay, (96, 56), Qt.ControlModifier)
    assert overlay._hover_snap == (None, None)
    assert "吸着オフ" in overlay._hover_suffix()
    mouse(overlay, QEvent.MouseButtonPress, (96, 56), Qt.ControlModifier)
    assert (overlay._start.x(), overlay._start.y()) == (96, 56)
    # マウスを動かさず Ctrl だけ離すと、ガイドが出る
    overlay = make_overlay()
    hover(overlay, (96, 56), Qt.ControlModifier)
    key(overlay, QEvent.KeyRelease, Qt.Key_Control)
    assert overlay._hover_snap == (100, 60)


def greenish(c):
    return abs(c.red() - 160) < 30 and abs(c.green() - 230) < 30 and abs(c.blue() - 40) < 30


def orangish(c):
    return c.red() > 200 and 90 < c.green() < 190 and c.blue() < 100


def loupe_plan(overlay):
    specs, avoid = overlay._loupe_specs()
    return specs, avoid, overlay._loupe_plan(specs, avoid)


def loupe_rects(overlay):
    """いま描かれるルーペの配置 [(x, y, w, h)]。"""
    specs, avoid, plan = loupe_plan(overlay)
    return specs, [(x, y, sp["cells"] * sp["zoom"], sp["cells"] * sp["zoom"] + 20) for sp, _m, (x, y) in plan]


def overlaps(a, b):
    return a[0] < b[0] + b[2] and b[0] < a[0] + a[2] and a[1] < b[1] + b[3] and b[1] < a[1] + a[3]


def pointer_box(overlay, pos):
    return (pos[0] - 24, pos[1] - 24, 48, 48)


def assert_layout_ok(overlay, pos, extra_avoid=()):
    """ルーペが、画面内・ポインタ(24px余白)・印・選択範囲・互いのどれにも重ならない。"""
    specs, avoid, plan = loupe_plan(overlay)
    rects = [(x, y, sp["cells"] * sp["zoom"], sp["cells"] * sp["zoom"] + 20) for sp, _m, (x, y) in plan]
    marks = [m for _s, m, _p in plan if m is not None]
    for r in rects:
        assert 0 <= r[0] and r[0] + r[2] <= overlay.width() and 0 <= r[1] and r[1] + r[3] <= overlay.height(), r
        for blocked in [pointer_box(overlay, pos)] + marks + list(extra_avoid):
            assert not overlaps(r, blocked), (r, blocked)
    for a in range(len(rects)):
        for b in range(a + 1, len(rects)):
            assert not overlaps(rects[a], rects[b])
    return specs, plan, rects, marks


def test_corner_gets_one_wide_loupe():
    overlay = make_overlay()
    hover(overlay, (96, 56))  # 縦(x=100)も横(y=60)も吸う → 角: ルーペは1つ(取り込み範囲は広め)
    specs, plan, rects, marks = assert_layout_ok(overlay, (96, 56))
    assert len(specs) == 1
    sp = specs[0]
    assert sp["kind"] == "corner" and sp["center"] == (100, 60) and sp["cells"] == 31
    assert sp["text"] == "角 x+4 y+4"
    assert sp["zoom"] == capture_snap.corner_zoom(8, 31) == 6
    assert marks == [capture_snap.mark_rect((100, 60), 31, 1.0)] and marks[0] == (85, 45, 31, 31)
    # 表示の大きさは通常(168)と同程度か少し大きい
    assert 168 <= sp["cells"] * sp["zoom"] <= 200
    image = render(overlay)
    assert greenish(image.pixelColor(100, 400)) and greenish(image.pixelColor(500, 60))
    x, y, w, h = rects[0]
    assert image.pixelColor(x + 3, y + h - 3).red() < 60  # ルーペの帯の下地
    assert greenish(image.pixelColor(85, 45)), image.pixelColor(85, 45).name()  # 印の枠(角の左上)
    # ルーペ内: 縦線と横線の両方(中心の画素の左端・上端=15セル目)、生カーソル(96,56)=セル(11,11)の白い枠
    assert greenish(image.pixelColor(x + 15 * 6, y + 5)), image.pixelColor(x + 90, y + 5).name()
    assert greenish(image.pixelColor(x + 5, y + 15 * 6)), image.pixelColor(x + 5, y + 90).name()
    c = image.pixelColor(x + 11 * 6, y + 11 * 6)
    assert c.red() > 240 and c.green() > 240 and c.blue() > 240, c.name()
    out_dir = os.environ.get("SNAP_GRAB_DIR")
    if out_dir:
        Path(out_dir).mkdir(parents=True, exist_ok=True)
        image.save(str(Path(out_dir) / "hover_loupe.png"))
    # 設定で取り込み範囲を変えられる(偶数は奇数へ、範囲外は丸める)
    wide = make_overlay({"snap_loupe_corner_cells": 41})
    hover(wide, (96, 56))
    assert wide._loupe_specs()[0][0]["cells"] == 41


def test_corner_loupe_direction_prefers_open_side():
    overlay = make_overlay()
    w, h = overlay.width(), overlay.height()
    # 画面の左上寄りの角 → 余白の広い右下
    hover(overlay, (96, 56))
    specs, rects = loupe_rects(overlay)
    mark = capture_snap.mark_rect(specs[0]["center"], 31, 1.0)
    assert rects[0][0] >= mark[0] + mark[2] and rects[0][1] >= mark[1] + mark[3]
    # ドラッグ中: 動かしている角の「選択範囲の外側」(右辺・下辺を動かしているなら右下)
    drag(overlay, (95, 55), (184, 135), release=False)
    specs, plan, rects, marks = assert_layout_ok(overlay, (184, 135),
                                                 [(overlay._selection_rect_local().x(), overlay._selection_rect_local().y(),
                                                   overlay._selection_rect_local().width(), overlay._selection_rect_local().height())])
    assert specs[0]["moving"] == ("r", "b") and specs[0]["kind"] == "corner"
    assert rects[0][0] >= marks[0][0] + marks[0][2] and rects[0][1] >= marks[0][1] + marks[0][3]
    # 左上方向へドラッグ中(左辺・上辺を動かす)なら、左上の外側が優先される(この画面では左上の端で
    # 収まらないので、選択範囲に重ならない別の向きへ回る)
    overlay = make_overlay()
    drag(overlay, (184, 135), (95, 55), release=False)
    sel = overlay._selection_rect_local()
    specs, plan, rects, marks = assert_layout_ok(
        overlay, (95, 55), [(sel.x(), sel.y(), sel.width(), sel.height())])
    assert specs[0]["moving"] == ("l", "t")
    assert capture_snap.preferred_order(marks[0], (0, 0, 800, 600), ("l", "t"))[0] == "lu"


def test_edge_loupe_shows_edge_midpoint_not_cursor():
    overlay = make_overlay()
    hover(overlay, (97, 70))  # 縦エッジ(x=100, y=60..140)だけ検出。カーソル直下(y=70)ではなく中点(y=100)
    specs, plan, rects, marks = assert_layout_ok(overlay, (97, 70))
    assert len(specs) == 1 and specs[0]["kind"] == "v"
    assert specs[0]["center"] == (100, 100) and specs[0]["text"] == "縦 x+3"
    assert marks == [capture_snap.mark_rect((100, 100), 21, 1.0)]
    # ルーペは印から離れ、引き出し線でつながる(右下)
    assert rects[0][0] >= marks[0][0] + 21 + 16 - 1 and rects[0][1] >= marks[0][1] + 21 + 16 - 1
    image = render(overlay)
    assert greenish(image.pixelColor(marks[0][0], marks[0][1]))
    # 横エッジ(下辺 y≈140, x=100..180)だけ検出 → 中点 x=140
    hover(overlay, (120, 143))
    specs, plan, rects, marks = assert_layout_ok(overlay, (120, 143))
    assert specs[0]["kind"] == "h" and specs[0]["center"][0] == 140 and specs[0]["center"][1] in (139, 140)
    assert specs[0]["text"].startswith("横 y")
    # 区間が取れない(画像の端=モニタ端)ときはカーソルの射影点
    hover(overlay, (3, 300))
    specs, avoid, plan = loupe_plan(overlay)
    assert specs[0]["kind"] == "v" and specs[0]["center"] == (0, 300)
    # エッジが無いときは従来どおりカーソルの右下(24px 離す)・印なし
    hover(overlay, (300, 200))
    specs, plan, rects, marks = assert_layout_ok(overlay, (300, 200))
    assert specs[0]["kind"] is None and rects[0][:2] == (324, 224) and marks == []


def test_loupe_single_edge_and_none():
    overlay = make_overlay()
    hover(overlay, (97, 100))  # 縦だけ → 1つ
    specs, _ = loupe_rects(overlay)
    assert len(specs) == 1 and specs[0]["center"] == (100, 100) and specs[0]["text"] == "縦 x+3"
    hover(overlay, (300, 400))  # エッジ無し → カーソルに1つ(生の位置を映す)
    specs, rects = loupe_rects(overlay)
    assert len(specs) == 1 and specs[0]["center"] == (300, 400) and specs[0]["text"] == "吸着先なし"
    assert specs[0]["point"] == (300.0, 400.0)
    hover(overlay, (97, 100), Qt.ControlModifier)  # 吸着オフ → 1つ・生の位置
    specs, _ = loupe_rects(overlay)
    assert len(specs) == 1 and specs[0]["center"] == (97, 100) and specs[0]["text"] == "吸着オフ"


def test_loupes_in_drag_follow_snapped_moving_edges():
    overlay = make_overlay()
    drag(overlay, (95, 55), (184, 135), release=False)
    sel = overlay._selection_rect_local()
    specs, plan, rects, marks = assert_layout_ok(
        overlay, (184, 135), [(sel.x(), sel.y(), sel.width(), sel.height())])
    # 動かしている角で縦横とも吸着 → 角のルーペ1つ(中心は角の交点)
    assert len(specs) == 1 and specs[0]["kind"] == "corner" and specs[0]["center"] == (180, 140)
    assert specs[0]["text"] == "角 x-5 y+4", specs[0]
    assert marks == [capture_snap.mark_rect((180, 140), 31, 1.0)]
    assert render(overlay) is not None
    # 片軸だけ吸着(下辺のみ): 選択範囲の辺(x=100..151)と検出エッジ(100..180)の重なりの中点
    overlay = make_overlay()
    drag(overlay, (95, 55), (150, 135), release=False)
    specs, _ = loupe_rects(overlay)
    assert len(specs) == 1 and specs[0]["kind"] == "h"
    assert specs[0]["center"] == (125, 140) and specs[0]["text"] == "横 y+4", specs[0]
    # 重なりが取れない(カーソルの射影が区間から遠い)ときは辺の中点
    overlay = make_overlay()
    drag(overlay, (300, 55), (330, 135), release=False)  # 枠の外。吸着しない → ルーペは生のカーソル
    specs, _ = loupe_rects(overlay)
    assert specs[0]["kind"] is None


def test_loupe_disabled():
    overlay = make_overlay({"snap_loupe": False})
    hover(overlay, (96, 56))
    specs, rects = loupe_rects(overlay)
    image = render(overlay)
    for x, y, w, h in rects:
        assert image.pixelColor(x + 3, y + h - 3).red() > 100  # ルーペの下地(濃い灰色)が出ていない


def test_snap_off_keeps_orange_cross():
    overlay = make_overlay()
    hover(overlay, (96, 56), Qt.ControlModifier)
    assert overlay._hover_guide_plan() == ((96, "raw"), (56, "raw"))
    image = render(overlay)
    assert orangish(image.pixelColor(96, 400)), image.pixelColor(96, 400).name()
    assert orangish(image.pixelColor(500, 56)), image.pixelColor(500, 56).name()
    assert not greenish(image.pixelColor(96, 400))
    # 吸着オンで吸う場所なら黄緑、吸わない場所ではガイド無し
    hover(overlay, (96, 56))
    assert overlay._hover_guide_plan() == ((100, "snap"), (60, "snap"))
    hover(overlay, (300, 400))
    assert overlay._hover_guide_plan() == (None, None)
    # 設定で既定オフのときも、(Ctrl を押していなければ)オフの印として橙を出す
    off = make_overlay({"snap_enabled": False})
    hover(off, (300, 400))
    assert off._hover_guide_plan() == ((300, "raw"), (400, "raw"))


def window_overlay():
    overlay = make_overlay()
    overlay._windows = [(QRect(200, 200, 100, 100), "w")]
    return overlay


def test_double_click_captures_window_single_click_does_not():
    overlay = window_overlay()
    click(overlay, (250, 250))  # シングルクリックでは窓を撮らない(始点だけ確定)
    assert overlay.emitted == [] and overlay._pending
    overlay = window_overlay()
    mouse(overlay, QEvent.MouseButtonPress, (250, 250))
    mouse(overlay, QEvent.MouseButtonRelease, (250, 250))
    dbl(overlay, (250, 250))  # ダブルクリック → 窓全体。仮の始点は捨てる
    mouse(overlay, QEvent.MouseButtonRelease, (250, 250))  # 後に来る離しは無視
    assert [(r.x(), r.y(), r.width(), r.height()) for r in overlay.emitted] == [(200, 200, 100, 100)]
    assert not overlay._pending and overlay._start is None and not overlay._dragging
    # 窓の無い所のダブルクリックは何も撮らず、始点も残らない
    overlay = window_overlay()
    click(overlay, (500, 500))
    dbl(overlay, (500, 500))
    mouse(overlay, QEvent.MouseButtonRelease, (500, 500))
    assert overlay.emitted == [] and not overlay._pending
    assert "ダブルクリック" in capture_overlay.FrozenSelectionOverlay.window_frame_hint
    assert capture_overlay.SelectionOverlay.window_frame_hint == ""


def test_two_click_selection():
    overlay = make_overlay()
    click(overlay, (96, 56))  # 始点クリック(吸着して(100,60)へ)
    assert overlay._pending and overlay.emitted == []
    assert (overlay._start.x(), overlay._start.y()) == (100, 60)
    mouse(overlay, QEvent.MouseMove, (184, 135))  # 動かすとドラッグ中と同じ表示で伸びる
    assert overlay._dragging and overlay._snap_result is not None
    assert "終点をクリック" in overlay._info_suffix()
    assert len(loupe_rects(overlay)[0]) == 1  # 角(縦横とも吸着)→ルーペ1つ
    mouse(overlay, QEvent.MouseButtonPress, (184, 135))  # 押しただけでは確定しない
    assert overlay.emitted == []
    mouse(overlay, QEvent.MouseButtonRelease, (184, 135))
    assert len(overlay.emitted) == 1
    cropped = overlay.crop(overlay.emitted[0])
    assert (cropped.width(), cropped.height()) == (80, 80)
    assert not overlay._pending


def test_two_click_edge_cases():
    # 終点が始点に近すぎるクリックは確定せず待ち続ける
    overlay = make_overlay()
    click(overlay, (300, 300))
    mouse(overlay, QEvent.MouseMove, (301, 301))
    click(overlay, (301, 301))
    assert overlay.emitted == [] and overlay._pending
    # 一方の軸だけ動かしたドラッグ(細すぎる)は捨てる
    overlay = make_overlay()
    drag(overlay, (300, 300), (302, 400))
    assert overlay.emitted == [] and not overlay._pending and overlay._start is None
    # 3px の揺れはクリック扱い
    overlay = make_overlay()
    drag(overlay, (300, 300), (302, 302))
    assert overlay._pending
    # 4px 以上動かして離したドラッグは従来どおり即確定
    overlay = make_overlay()
    drag(overlay, (300, 300), (340, 340))
    assert len(overlay.emitted) == 1 and not overlay._pending


def test_escape_in_two_click():
    overlay = make_overlay()
    canceled = []
    overlay.canceled.connect(lambda: canceled.append(1))
    click(overlay, (300, 300))
    key(overlay, QEvent.KeyPress, Qt.Key_Escape)  # 始点だけ取り消す
    assert not overlay._pending and overlay._start is None and canceled == []
    key(overlay, QEvent.KeyPress, Qt.Key_Escape)  # 次は全体キャンセル
    assert canceled == [1]


def test_enter_commits_end_point():
    # 2クリック方式: 始点クリック→移動→Enter で、クリックでの確定と同じ結果(吸着した物理px矩形)
    for enter_key, mods in ((Qt.Key_Return, Qt.NoModifier), (Qt.Key_Enter, Qt.KeypadModifier)):
        overlay = make_overlay()
        click(overlay, (96, 56))
        mouse(overlay, QEvent.MouseMove, (184, 135))
        assert "終点をクリック / Enter" in overlay._info_suffix()
        key(overlay, QEvent.KeyPress, enter_key, mods)
        assert len(overlay.emitted) == 1 and not overlay._pending and not overlay._dragging
        cropped = overlay.crop(overlay.emitted[0])
        assert (cropped.width(), cropped.height()) == (80, 80)
        key(overlay, QEvent.KeyPress, enter_key, mods)  # 自動リピート・確定済み → 無視
        assert len(overlay.emitted) == 1
    # 矢印キーの微調整込みの終点で確定する
    overlay = make_overlay()
    click(overlay, (96, 56))
    mouse(overlay, QEvent.MouseMove, (184, 135))
    key(overlay, QEvent.KeyPress, Qt.Key_Right)
    key(overlay, QEvent.KeyPress, Qt.Key_Return)
    cropped = overlay.crop(overlay.emitted[0])
    assert (cropped.width(), cropped.height()) == (81, 80)


def test_enter_does_nothing_when_not_applicable():
    # 始点が未確定(押す前)
    overlay = make_overlay()
    hover(overlay, (96, 56))
    key(overlay, QEvent.KeyPress, Qt.Key_Return)
    assert overlay.emitted == [] and not overlay._dragging
    # 範囲が小さすぎる(クリックでも確定しない条件)
    overlay = make_overlay()
    click(overlay, (300, 300))
    mouse(overlay, QEvent.MouseMove, (301, 301))
    key(overlay, QEvent.KeyPress, Qt.Key_Return)
    assert overlay.emitted == [] and overlay._pending
    # 修飾キー付き(Ctrl+Enter)は何もしない
    overlay = make_overlay()
    click(overlay, (96, 56))
    mouse(overlay, QEvent.MouseMove, (184, 135), Qt.ControlModifier)
    key(overlay, QEvent.KeyPress, Qt.Key_Return, Qt.ControlModifier)
    assert overlay.emitted == [] and overlay._pending
    key(overlay, QEvent.KeyPress, Qt.Key_Return, Qt.ShiftModifier)
    assert overlay.emitted == []


def test_enter_during_drag_then_release_does_not_double_commit():
    overlay = make_overlay()
    drag(overlay, (95, 55), (184, 135), release=False)  # ボタンを押したまま
    key(overlay, QEvent.KeyPress, Qt.Key_Return)
    assert len(overlay.emitted) == 1
    cropped = overlay.crop(overlay.emitted[0])
    assert (cropped.width(), cropped.height()) == (80, 80)
    mouse(overlay, QEvent.MouseButtonRelease, (184, 135))  # 後から来る離しは無視
    assert len(overlay.emitted) == 1
    # 2回目のクリックの押下中(離す前)に Enter → 離しは無視
    overlay = make_overlay()
    click(overlay, (96, 56))
    mouse(overlay, QEvent.MouseMove, (184, 135))
    mouse(overlay, QEvent.MouseButtonPress, (184, 135))
    key(overlay, QEvent.KeyPress, Qt.Key_Return)
    mouse(overlay, QEvent.MouseButtonRelease, (184, 135))
    assert len(overlay.emitted) == 1


def test_enter_in_base_overlay_unchanged():
    base = capture_overlay.SelectionOverlay()
    got = []
    base.selection_made.connect(got.append)
    mouse(base, QEvent.MouseButtonPress, (100, 100))
    mouse(base, QEvent.MouseMove, (200, 200))
    key(base, QEvent.KeyPress, Qt.Key_Return)
    assert got == []  # 基底(定規・ミラー)は Enter で確定しない


def test_snap_start_survives_small_tremor():
    # 吸着で始点が最大8px動いても、押した位置からの小さな手ぶれはクリックのまま
    overlay = make_overlay()
    mouse(overlay, QEvent.MouseButtonPress, (96, 56))
    mouse(overlay, QEvent.MouseMove, (97, 57))
    mouse(overlay, QEvent.MouseButtonRelease, (97, 57))
    assert overlay._pending and overlay.emitted == []


def test_nudge_start_point_and_reset_on_move():
    overlay = make_overlay()
    hover(overlay, (96, 56))
    key(overlay, QEvent.KeyPress, Qt.Key_Right)
    assert overlay._nudge == (1, 0)
    assert overlay._hover_guide_plan() == ((101, "nudge"), (60, "snap"))
    assert "微調整 x+1" in overlay._hover_suffix()
    specs, _ = loupe_rects(overlay)
    # 微調整してもルーペの中心はエッジ上のまま。ずれ文字だけ微調整後の値(角 x+5 y+4)
    assert specs[0]["kind"] == "corner" and specs[0]["center"] == (100, 60)
    assert specs[0]["text"] == "角 x+5 y+4", specs[0]["text"]
    key(overlay, QEvent.KeyPress, Qt.Key_Down, Qt.ShiftModifier)
    assert overlay._nudge == (1, 10)
    mouse(overlay, QEvent.MouseButtonPress, (96, 56))  # 押した瞬間の始点は微調整後の位置
    assert overlay._start_dev == (101, 70) and (overlay._start.x(), overlay._start.y()) == (101, 70)
    assert overlay._nudge == (0, 0)
    # マウスを動かすとリセットされ、その位置に吸着し直す
    overlay = make_overlay()
    hover(overlay, (96, 56))
    key(overlay, QEvent.KeyPress, Qt.Key_Left)
    hover(overlay, (97, 56))
    assert overlay._nudge == (0, 0) and overlay._hover_snap == (100, 60)


def test_nudge_end_point_while_dragging():
    overlay = make_overlay()
    drag(overlay, (95, 55), (184, 135), release=False)
    assert overlay._sel_dev == (100, 60, 180, 140)
    key(overlay, QEvent.KeyPress, Qt.Key_Right)  # 動かしている角(右下)の右辺を +1
    assert overlay._sel_dev == (100, 60, 181, 140), overlay._sel_dev
    assert "微調整 x+1" in overlay._info_suffix()
    assert set(overlay._snap_result.edges) == {"l", "t", "b"}  # 微調整した辺は吸着扱いにしない
    specs, _ = loupe_rects(overlay)
    assert specs[0]["center"] == (180, 140) and specs[0]["text"] == "角 x-4 y+4", specs[0]
    key(overlay, QEvent.KeyPress, Qt.Key_Up, Qt.ShiftModifier)
    assert overlay._sel_dev == (100, 60, 181, 130)
    mouse(overlay, QEvent.MouseButtonRelease, (184, 135))
    cropped = overlay.crop(overlay.emitted[0])
    assert (cropped.width(), cropped.height()) == (81, 70)
    # 動かしている辺が左上側のときは左上辺が動く
    overlay = make_overlay()
    drag(overlay, (184, 135), (95, 55), release=False)
    before = overlay._sel_dev
    key(overlay, QEvent.KeyPress, Qt.Key_Left)
    after = overlay._sel_dev
    assert after[0] == before[0] - 1 and after[1:] == before[1:], (before, after)


def test_nudge_without_snap_and_hidpi():
    # Ctrl で吸着オフでも微調整は効く(生の位置に対して)
    overlay = make_overlay()
    hover(overlay, (96, 56), Qt.ControlModifier)
    key(overlay, QEvent.KeyPress, Qt.Key_Down, Qt.ControlModifier)
    key(overlay, QEvent.KeyPress, Qt.Key_Down, Qt.ControlModifier)
    assert overlay._hover_guide_plan() == ((96, "raw"), (58, "nudge"))
    mouse(overlay, QEvent.MouseButtonPress, (96, 56), Qt.ControlModifier)
    assert overlay._start_dev == (96, 58)
    # numpy が未準備でも矢印の微調整は使える
    saved = capture_snap._np
    capture_snap._np = None
    try:
        overlay = make_overlay()
    finally:
        capture_snap._np = saved
    assert overlay._snap_field is None
    hover(overlay, (96, 56))
    key(overlay, QEvent.KeyPress, Qt.Key_Right)
    assert overlay._hover_guide_plan() == ((97, "nudge"), (56, "raw")) or overlay._hover_guide_plan()[0] == (97, "nudge")
    drag(overlay, (96, 56), (150, 120))
    cropped = overlay.crop(overlay.emitted[0])
    assert (cropped.width(), cropped.height()) == (54, 65), (cropped.width(), cropped.height())
    # HiDPI: 1押下=物理1px(論理座標では表せない)
    overlay = make_overlay(dpr=1.5)
    hover(overlay, (66, 41), Qt.ControlModifier)
    key(overlay, QEvent.KeyPress, Qt.Key_Right, Qt.ControlModifier)
    mouse(overlay, QEvent.MouseButtonPress, (66, 41), Qt.ControlModifier)
    assert overlay._start_dev == (100, 61), overlay._start_dev
    mouse(overlay, QEvent.MouseMove, (122, 92), Qt.ControlModifier)
    mouse(overlay, QEvent.MouseButtonRelease, (122, 92), Qt.ControlModifier)
    cropped = overlay.crop(overlay.emitted[0])
    assert (cropped.width(), cropped.height()) == (84, 78), (cropped.width(), cropped.height())


def test_base_selection_overlay_unchanged():
    # 素のオーバーレイ(画面定規・ミラーの親)は従来どおり、クリックでウィンドウを選ぶ
    base = capture_overlay.SelectionOverlay()
    base._windows = [(QRect(200, 200, 100, 100), "w")]
    got = []
    base.selection_made.connect(got.append)
    click(base, (250, 250))
    assert [(r.x(), r.y(), r.width(), r.height()) for r in got] == [(200, 200, 100, 100)]
    assert not hasattr(base, "_pending")


def test_extension_lines_in_drag():
    overlay = make_overlay()
    drag(overlay, (95, 55), (184, 135), release=False)
    image = render(overlay)
    c = image.pixelColor(100, 400)  # 左辺(x=100)の延長線は選択範囲の外(画面の下方)にも薄く引かれる
    assert c.green() > 150 and c.green() > c.blue() + 40, c.name()


def test_render_marks_snapped_edges():
    overlay = make_overlay({"snap_loupe": False})  # ルーペがエッジに重なって隠すので切る
    drag(overlay, (95, 55), (184, 135), release=False)
    assert overlay._snap_result is not None and set(overlay._snap_result.edges) == {"l", "t", "r", "b"}
    image = render(overlay)
    assert has_green(image, 100, 80, 120), "吸った左辺が黄緑で描かれていない"
    assert overlay._info_suffix().strip() == "吸着"
    key(overlay, QEvent.KeyPress, Qt.Key_Control, Qt.ControlModifier)
    assert overlay._info_suffix().strip() == "吸着オフ"
    off = render(overlay)
    assert not has_green(off, 95, 80, 120)
    out_dir = os.environ.get("SNAP_GRAB_DIR")
    if out_dir:
        Path(out_dir).mkdir(parents=True, exist_ok=True)
        image.save(str(Path(out_dir) / "snap_on.png"))
        off.save(str(Path(out_dir) / "snap_off.png"))


def main() -> int:
    tests = [(name, fn) for name, fn in sorted(globals().items())
             if name.startswith("test_") and callable(fn)]
    failed = 0
    for name, fn in tests:
        try:
            fn()
            print(f"PASS {name}")
        except Exception as exc:  # noqa: BLE001
            failed += 1
            import traceback
            print(f"FAIL {name}: {exc!r}")
            traceback.print_exc()
    print(f"{len(tests) - failed}/{len(tests)} passed")
    faulthandler.cancel_dump_traceback_later()
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
