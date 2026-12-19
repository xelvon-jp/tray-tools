# tests/test_capture_snap.py
# Rapture 範囲選択のエッジ吸着(capture_snap.py)の純関数テスト。Qt は使わない。
# 合成画像(numpy)で、吸着の決定・枠線の扱い・ヒステリシス・誤吸着の抑止を確かめる。
#
#   $env:PYTHONUTF8=1; & "$env:USERPROFILE\.venvs\tray-tools\Scripts\python.exe" tests\test_capture_snap.py
#
# pytest が無くても動くように、素の assert と自前の小さな実行器で書いてある。
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

import numpy as np  # noqa: E402

import capture_snap  # noqa: E402
from capture_snap import EdgeField, params_from_settings, snap_rect  # noqa: E402

capture_snap.prewarm()

W, H = 400, 300


def blank(color=(255, 255, 255), w=W, h=H):
    img = np.empty((h, w, 4), dtype=np.uint8)
    img[:, :, :3] = color
    img[:, :, 3] = 255
    return img


def frame(img, x0, y0, x1, y1, color, thick=1):
    """[x0,x1)×[y0,y1) の外周に thick px の枠を描く。"""
    img[y0:y0 + thick, x0:x1, :3] = color
    img[y1 - thick:y1, x0:x1, :3] = color
    img[y0:y1, x0:x0 + thick, :3] = color
    img[y0:y1, x1 - thick:x1, :3] = color


def params(dpr=1.0, **settings):
    return params_from_settings(settings, dpr)


def snap(img, raw, p=None, **kw):
    return snap_rect(EdgeField(img), raw, p or params(), **kw)


# 枠線は x=100..179(幅80)、y=60..139(高さ80)の外周1px。左辺の線は列100、右辺の線は列179。
BOX = (100, 60, 180, 140)


def box_image(bg=(255, 255, 255), line=(0, 0, 0), thick=1):
    img = blank(bg)
    frame(img, *BOX, line, thick)
    return img


def test_snaps_to_border_including_line():
    img = box_image()
    result = snap(img, (95, 65, 184, 135))  # 各辺 5px ずれ(右辺・下辺は内側へ)
    assert result.rect == BOX, result.rect
    assert set(result.edges) == {"l", "t", "r", "b"}
    assert result.changed


def test_snaps_inside_line_when_border_excluded():
    img = box_image()
    result = snap(img, (95, 65, 184, 135), params(snap_include_border=False))
    assert result.rect == (101, 61, 179, 139), result.rect


def test_two_px_line_merged_into_one():
    img = box_image(thick=2)  # 線は列100-101、右は178-179
    outer = snap(img, (96, 56, 184, 144))
    assert outer.rect == BOX, outer.rect
    inner = snap(img, (96, 56, 184, 144), params(snap_include_border=False))
    assert inner.rect == (102, 62, 178, 138), inner.rect


def test_far_edges_not_snapped():
    img = box_image()
    result = snap(img, (88, 48, 192, 152))  # 12px 離れている(距離8の外)
    assert result.rect == (88, 48, 192, 152)
    assert not result.edges and not result.changed


def test_dark_mode_threshold():
    img = box_image(bg=(0x1F, 0x1F, 0x1F), line=(0x2B, 0x2B, 0x2B))
    assert snap(img, (96, 56, 184, 144), params(snap_threshold=10)).rect == BOX
    result = snap(img, (96, 56, 184, 144), params(snap_threshold=16))
    assert not result.edges


def test_gradient_not_snapped():
    img = blank()
    ramp = np.linspace(0, 255, W).astype(np.uint8)  # 1画素あたり差 0〜1
    img[:, :, 0] = ramp[None, :]
    img[:, :, 1] = ramp[None, :]
    img[:, :, 2] = ramp[None, :]
    result = snap(img, (100, 60, 180, 140))
    assert not result.edges


def test_random_noise_not_snapped():
    rng = np.random.default_rng(1)
    img = blank()
    img[:, :, :3] = rng.integers(0, 256, size=(H, W, 3), dtype=np.uint8)
    result = snap(img, (100, 60, 180, 140))
    # 画像の端(0/W)は遠いので、どの辺も吸わない
    assert not result.edges, result.edges


def test_long_line_in_mild_noise_snaps():
    rng = np.random.default_rng(2)
    img = blank((128, 128, 128))
    noise = rng.integers(-3, 4, size=(H, W, 1))
    img[:, :, :3] = np.clip(128 + noise, 0, 255).astype(np.uint8)
    img[:140, :, :3] = np.clip(img[:140, :, :3].astype(int) + 60, 0, 255).astype(np.uint8)  # 地平線 y=140
    result = snap(img, (50, 100, 300, 144))
    assert result.edges.get("b") == 140, result.edges


def test_color_only_boundary():
    img = blank((0, 0, 0))
    # 明るさ(平均)は同じで色だけが違う赤と緑(BGR 順なので、赤=(0,0,200)、緑=(0,200,0))
    img[:, :200, :3] = (0, 0, 200)
    img[:, 200:, :3] = (0, 200, 0)
    result = snap(img, (150, 60, 196, 140))
    assert result.edges.get("r") == 200, result.edges


def test_short_side_not_snapped():
    img = blank()
    img[:, 100:102, :3] = 0  # 文字の縦画のような線
    result = snap(img, (97, 60, 130, 68))  # 高さ8: 両端を除くと min_side 未満
    assert "l" not in result.edges


def test_hidpi_two_step_edge():
    img = blank((255, 255, 255))
    # 段差が半分ずつ2画素に分かれた縁(1段の差は 8 < 10、2段の差は 16 >= 10)
    img[:, 150, :3] = 247
    img[:, 151:, :3] = 239
    p = params(dpr=1.5)
    assert p.dpr == 1.5
    result = snap(img, (146, 60, 300, 140), p)
    assert result.edges.get("l") in (150, 151), result.edges
    # 同じ画像でも DPR 1 では2段の差を見ないので吸わない
    assert "l" not in snap(img, (146, 60, 300, 140), params(dpr=1.0)).edges


def test_collapse_axis_not_snapped():
    img = blank()
    img[:, 101, :3] = 0  # 1px の線が1本だけ(境界は 101 と 102)
    # 幅 4。左は線の外側 101、右は同じ線の外側 102 へ吸うと幅1につぶれるので、その軸は吸わない
    result = snap(img, (100, 60, 104, 140))
    assert result.rect[0] == 100 and result.rect[2] == 104, result.rect
    assert "l" not in result.edges and "r" not in result.edges


def test_hysteresis():
    img = box_image()
    p = params()
    first = snap(img, (97, 60, 184, 140), p)
    assert first.edges["l"] == 100
    # 吸った線(100)から 10px 離れても放さない(距離8 + 4 = 12)。他の辺は固定して左だけ動かす
    held = snap(img, (90, 60, 184, 140), p, prev=first.edges)
    assert held.edges.get("l") == 100, held.edges
    # 13px 離れると放す(このとき他に候補が無いので生の位置)
    freed = snap(img, (87, 60, 184, 140), p, prev=first.edges)
    assert "l" not in freed.edges and freed.rect[0] == 87
    # 前回が無ければ 10px 離れた生の位置では吸わない
    fresh = snap(img, (90, 60, 184, 140), p)
    assert "l" not in fresh.edges


def test_extra_lines_and_image_edges():
    img = blank()
    # 画像の端(0)へは追加指定なしでも吸う
    assert snap(img, (4, 60, 200, 140)).rect[0] == 0
    assert snap(img, (10, 60, W - 5, 140)).rect[2] == W
    # 追加の候補線(別モニタの辺など)。相手軸の範囲が重なるものだけ
    result = snap(img, (100, 60, 253, 140), extras_x=[(250, 0, 300)])
    assert result.edges.get("r") == 250
    result = snap(img, (100, 60, 253, 140), extras_x=[(250, 200, 300)])  # y 範囲が重ならない
    assert "r" not in result.edges


def test_distance_zero_disables():
    img = box_image()
    result = snap(img, (97, 57, 183, 143), params(snap_distance_px=0))
    assert not result.changed and not result.edges


def test_edge_in_second_monitor_stack():
    # 上下に並んだ2面を模した縦長画像で、水平線(つなぎ目)をまたぐ範囲でも例外なく動く
    img = blank(w=300, h=600)
    img[300:, :, :3] = 40
    result = snap(img, (20, 280, 280, 304))
    assert result.edges.get("b") is None or result.rect[3] > result.rect[1]
    assert result.rect[1] == 280 or result.edges.get("t") == 300


def test_tile_independence_wide_image():
    # 画像の中のどの位置でも同じ結果(帯計算が位置に依らない)
    for offset in (0, 37, 130):
        img = blank(w=W + 200, h=H + 200)
        frame(img, 100 + offset, 60 + offset, 180 + offset, 140 + offset, (0, 0, 0))
        result = snap(img, (95 + offset, 65 + offset, 184 + offset, 135 + offset))
        assert result.rect == (100 + offset, 60 + offset, 180 + offset, 140 + offset), (offset, result.rect)


def test_performance_loose():
    img = blank(w=2560, h=2520)
    frame(img, 200, 200, 2400, 2300, (0, 0, 0))
    field = EdgeField(img)
    p = params()
    snap_rect(field, (190, 190, 2410, 2310), p)  # 初回(キャッシュは持たない作りだが念のため)
    t = time.perf_counter()
    for _ in range(5):
        result = snap_rect(field, (195, 195, 2405, 2305), p)
    per = (time.perf_counter() - t) / 5 * 1000
    print(f"  4辺の計算 {per:.1f}ms/回 (2560x2520, 辺の長さ約2100)")
    assert result.rect == (200, 200, 2401, 2301) or result.rect == (200, 200, 2400, 2300), result.rect
    assert per < 20, per


def test_snap_point_corner_and_axes():
    img = box_image()
    p = params()
    f = EdgeField(img)
    # 左上の角の少し外 → 縦横の両方(角)
    assert capture_snap.snap_point(f, 96, 56, p) == (100, 60)
    # 辺の途中(縦の辺の近く、横の辺からは遠い) → 縦だけ
    assert capture_snap.snap_point(f, 97, 100, p) == (100, None)
    # 辺の延長線上でも、辺が続いているのは片側だけの角(辺の始まりの外側)で吸う
    assert capture_snap.snap_point(f, 97, 50, p)[0] == 100
    # 遠い → 吸わない
    assert capture_snap.snap_point(f, 60, 20, p) == (None, None)
    # 吸着無効
    assert capture_snap.snap_point(f, 96, 56, params(snap_distance_px=0)) == (None, None)
    # 画像の端
    assert capture_snap.snap_point(f, 3, 200, p)[0] == 0
    # 追加の候補線
    assert capture_snap.snap_point(f, 303, 200, p, extras_x=[(300, 150, 250)])[0] == 300


def test_loupe_pure_functions():
    assert capture_snap.loupe_source_rect(50, 40) == (40, 30, 21, 21)
    assert capture_snap.loupe_source_rect(2, 2) == (-8, -8, 21, 21)  # 画像の外へはみ出してよい
    assert capture_snap.loupe_line_pos(45, 40, 8, 168) == 40
    assert capture_snap.loupe_line_pos(39, 40, 8, 168) is None
    assert capture_snap.loupe_line_pos(62, 40, 8, 168) is None
    assert capture_snap.loupe_line_pos(61, 40, 8, 168) == 168
    assert capture_snap.offset_text(3, -2) == "→ x+3 / y-2"
    assert capture_snap.offset_text(None, 0) == "→ y+0"
    assert capture_snap.offset_text(None, None) == ""


def test_loupe_place():
    size, bounds = (168, 188), (800, 600)
    # 既定は右下
    assert capture_snap.loupe_place((100, 100), size, bounds) == (124, 124)
    # 右下に収まらない → 左下
    assert capture_snap.loupe_place((700, 100), size, bounds) == (700 - 24 - 168, 124)
    # 右にも下にも収まらない → 左上
    assert capture_snap.loupe_place((700, 500), size, bounds) == (700 - 24 - 168, 500 - 24 - 188)
    # 避ける矩形(選択範囲)と重なる位置は飛ばす
    # 選択範囲の左上の角にカーソルがあるとき、範囲の内側(右下)を避けて左下へ
    avoid = [(400, 300, 200, 200)]
    assert capture_snap.loupe_place((400, 300), size, bounds, avoid) == (400 - 24 - 168, 324)
    # どれも収まらない小さな画面では画面内へ寄せる
    x, y = capture_snap.loupe_place((50, 50), size, (150, 150))
    assert x == 0 and y == 0
    # 常にカーソルを覆わない(4つの候補はすべてカーソルから gap 以上離れている)
    for cur in ((10, 10), (790, 590), (400, 300)):
        x, y = capture_snap.loupe_place(cur, size, bounds)
        assert not (x <= cur[0] < x + 168 and y <= cur[1] < y + 188)


def test_loupe_params():
    p = params_from_settings({"snap_loupe": False, "snap_loupe_zoom": 99}, 1.0)
    assert not p.loupe and p.loupe_zoom == 16
    p = params_from_settings(None, 1.0)
    assert p.loupe and p.loupe_zoom == 8


def test_release_action_state_machine():
    ra = capture_snap.release_action
    # 押して放した位置がほぼ同じ → 始点クリック(終点待ち)
    assert ra(False, (100, 100), (100, 100), 1, 1) == "pending"
    assert ra(False, (100, 100), (103, 102), 4, 3) == "pending"
    # 4px 以上動いて放した → ドラッグ確定
    assert ra(False, (100, 100), (140, 150), 41, 51) == "commit"
    # 一方の軸だけ動いた細すぎるドラッグ → 捨てる
    assert ra(False, (100, 100), (102, 200), 3, 101) == "cancel"
    # 2回目のクリック: 十分離れていれば確定、近すぎれば待ち続ける
    assert ra(True, (140, 150), (140, 150), 41, 51) == "commit"
    assert ra(True, (102, 102), (102, 102), 3, 3) == "stay"
    assert ra(True, (300, 100), (300, 100), 3, 200) == "stay"


def test_nudge_functions():
    assert capture_snap.nudge_delta("left") == (-1, 0)
    assert capture_snap.nudge_delta("down", shift=True) == (0, 10)
    assert capture_snap.nudge_delta("up") == (0, -1)
    rect = (100, 60, 180, 140)
    assert capture_snap.apply_nudge(rect, "r", "b", 1, -2) == (100, 60, 181, 138)
    assert capture_snap.apply_nudge(rect, "l", "t", 1, -2) == (101, 58, 180, 140)
    # つぶれる軸・画像の外へ出る軸はずらさない
    assert capture_snap.apply_nudge(rect, "r", "b", -80, 0) == rect
    assert capture_snap.apply_nudge(rect, "l", "t", -101, -61, (400, 300)) == rect
    assert capture_snap.apply_nudge(rect, "r", "b", 221, 0, (400, 300)) == rect
    assert capture_snap.apply_nudge(rect, "r", "b", 220, 160, (400, 300)) == (100, 60, 400, 300)


def test_guide_plan():
    gp = capture_snap.guide_plan
    # 吸着オン: 吸う軸だけ黄緑、吸わなければ無し
    assert gp((96, 56), (100, 60), (0, 0), True, True) == ((100, "snap"), (60, "snap"))
    assert gp((97, 100), (100, None), (0, 0), True, True) == ((100, "snap"), None)
    assert gp((300, 400), (None, None), (0, 0), True, True) == (None, None)
    # 吸着オフ(Ctrl): 消さずに生のカーソル位置へ橙
    assert gp((96, 56), (100, 60), (0, 0), False, True) == ((96, "raw"), (56, "raw"))
    # numpy が無い(field_ok でない)ときは、微調整が無ければ出さない
    assert gp((96, 56), (None, None), (0, 0), True, False) == (None, None)
    # 微調整中: その軸は桃、もう一方も出す(吸着中なら吸着先、でなければ生の位置)
    assert gp((96, 56), (100, 60), (1, 0), True, True) == ((101, "nudge"), (60, "snap"))
    assert gp((96, 56), (None, None), (0, -2), True, True) == ((96, "raw"), (54, "nudge"))
    assert gp((96, 56), (100, 60), (-1, 3), False, True) == ((95, "nudge"), (59, "nudge"))


def test_loupe_layout_multiple():
    size, bounds = (168, 188), (800, 600)
    # 2つの点が近くても、ルーペ同士は重ならず、画面内に収まり、避ける矩形(カーソル)も覆わない
    cursor_box = [(86, 46, 20, 20)]
    places = capture_snap.loupe_layout([(100, 56), (96, 60)], size, bounds, cursor_box)
    assert len(places) == 2
    rects = [(x, y, 168, 188) for x, y in places]
    a, b = rects
    assert not (a[0] < b[0] + 168 and b[0] < a[0] + 168 and a[1] < b[1] + 188 and b[1] < a[1] + 188)
    for x, y, w, h in rects:
        assert 0 <= x and x + w <= 800 and 0 <= y and y + h <= 600
        assert not (x < 106 and 86 < x + w and y < 66 and 46 < y + h)
    # 離れた点はそれぞれの右下に寄る
    assert capture_snap.loupe_layout([(100, 100), (400, 300)], size, bounds) == [(124, 124), (424, 324)]
    # 1つ目の位置が2つ目の避ける矩形になる
    p2 = capture_snap.loupe_layout([(100, 100), (100, 100)], size, bounds)
    assert p2[0] == (124, 124) and p2[1] != p2[0]


def _hit(a, b):
    return a[0] < b[0] + b[2] and b[0] < a[0] + a[2] and a[1] < b[1] + b[3] and b[1] < a[1] + a[3]


def test_mark_rect():
    # 印は、ルーペが拡大している元の範囲(21x21 物理px)と一致する。中心の画素が真ん中
    assert capture_snap.mark_rect((100, 56), 21, 1.0) == (90, 46, 21, 21)
    assert capture_snap.mark_rect((150, 90), 21, 1.5) == (93, 53, 14, 14)
    x, y, w, h = capture_snap.mark_rect((3, 2), 21, 1.0)  # 画像の端ではみ出してもよい
    assert (x, y) == (-7, -8)


def test_loupe_place_near_priority_and_avoid():
    size, bounds = (168, 188), (800, 600)
    anchor = (400, 300, 21, 21)
    # 既定は印の右下(すき間16)
    assert capture_snap.loupe_place_near(anchor, size, bounds) == (437, 337)
    # 右下が塞がっていれば 左下 → 右上 → 左上 の順
    block_rb = [(437, 337, 168, 188)]
    assert capture_snap.loupe_place_near(anchor, size, bounds, block_rb) == (400 - 16 - 168, 337)
    block_lb = block_rb + [(400 - 16 - 168, 337, 168, 188)]
    assert capture_snap.loupe_place_near(anchor, size, bounds, block_lb) == (437, 300 - 16 - 188)
    block_ru = block_lb + [(437, 300 - 16 - 188, 168, 188)]
    assert capture_snap.loupe_place_near(anchor, size, bounds, block_ru) == (216, 96)
    # 画面の右下の端では、はみ出さないよう反対側(左上)へ回る
    assert capture_snap.loupe_place_near((700, 500, 21, 21), size, bounds) == (700 - 16 - 168, 500 - 16 - 188)
    # 右の端 → 左下へ
    assert capture_snap.loupe_place_near((700, 100, 21, 21), size, bounds) == (700 - 16 - 168, 137)
    # 四隅がすべて塞がっていても、重ならない位置を探す
    box = [(300, 200, 400, 300)]
    x, y = capture_snap.loupe_place_near(anchor, size, bounds, box)
    assert not _hit((x, y, 168, 188), box[0]) and 0 <= x and x + 168 <= 800 and 0 <= y and y + 188 <= 600


def test_loupe_anchor_layout_no_overlaps():
    size, bounds = (168, 188), (800, 600)
    pointer = [(72, 32, 48, 48)]  # ポインタ(96,56)の周り24px
    marks = [(90, 46, 21, 21), (86, 50, 21, 21)]  # 画面の左上の隅で縦用・横用の印が近い
    places = capture_snap.loupe_anchor_layout(marks, size, bounds, pointer)
    rects = [(x, y, 168, 188) for x, y in places]
    for r in rects:
        assert 0 <= r[0] and r[0] + 168 <= 800 and 0 <= r[1] and r[1] + 188 <= 600
        for blocked in pointer + marks:
            assert not _hit(r, blocked), (r, blocked)
    assert not _hit(rects[0], rects[1])
    # 離れた印はそれぞれの右下に寄る
    far = capture_snap.loupe_anchor_layout([(100, 100, 21, 21), (400, 300, 21, 21)], size, bounds)
    assert far == [(137, 137), (437, 337)]
    # 選択範囲(avoid)の中には置かない
    sel = [(100, 60, 300, 200)]
    p = capture_snap.loupe_anchor_layout([(390, 250, 21, 21)], size, bounds, sel)
    assert not _hit((p[0][0], p[0][1], 168, 188), sel[0])


def test_leader_points():
    lp = capture_snap.leader_points
    mark = (100, 100, 21, 21)
    # 右下: 印の右下の角 → ルーペの左上の角
    assert lp(mark, (137, 137, 168, 188)) == ((121, 121), (137, 137))
    # 左上
    assert lp(mark, (100 - 16 - 168, 100 - 16 - 188, 168, 188)) == ((100, 100), (100 - 16, 100 - 16))
    # 左下 / 右上
    assert lp(mark, (100 - 16 - 168, 137, 168, 188)) == ((100, 121), (84, 137))
    assert lp(mark, (137, 100 - 16 - 188, 168, 188)) == ((121, 100), (137, 84))
    # 真下(x が重なる)は、印の中心 x でルーペの上辺へ
    assert lp(mark, (80, 137, 168, 188)) == ((110, 121), (110, 137))


def test_loupe_place_non_tiny_screen_regression():
    assert capture_snap.loupe_place((100, 100), (168, 188), (800, 600)) == (124, 124)


def test_corner_zoom_and_params():
    assert capture_snap.corner_zoom(8, 31) == 6  # 31*6=186 ≈ 通常168の1.1倍
    assert capture_snap.corner_zoom(8, 21) == 9
    assert capture_snap.corner_zoom(2, 51) == 2  # 下限
    cells = lambda v: params_from_settings({"snap_loupe_corner_cells": v}, 1.0).loupe_corner_cells
    assert params_from_settings(None, 1.0).loupe_corner_cells == 31
    assert cells(30) == 31 and cells(99) == 51 and cells(3) == 21 and cells(50) == 51 and cells("x") == 31


def test_run_containing_and_edge_span():
    rc = capture_snap.run_containing
    flags = np.zeros(100, dtype=bool)
    flags[20:60] = True
    assert rc(flags, 30) == (20, 60)
    flags[40:42] = False  # 2画素の途切れは続いているとみなす
    assert rc(flags, 30) == (20, 60)
    flags[40:46] = False  # 6画素の途切れは別の区間
    assert rc(flags, 30) == (20, 40) and rc(flags, 50) == (46, 60)
    assert rc(flags, 90) is None  # tol(24)より遠い
    assert rc(flags, 70) == (46, 60)  # 外でも tol 以内なら最寄り
    assert rc(np.zeros(10, dtype=bool), 5) is None
    # 画像の縦の線(x=100 の境界、y=60..139)
    img = box_image()
    field = EdgeField(img)
    p = params()
    assert capture_snap.edge_span(field, "x", 100, 70, p) == (60, 140)
    assert capture_snap.edge_span(field, "y", 140, 120, p) == (100, 180)
    # モニタ範囲で切る
    assert capture_snap.edge_span(field, "x", 100, 70, p, clip=(80, 200)) == (80, 140)
    # 差が取れない(画像の端)・差が無い境界は None
    assert capture_snap.edge_span(field, "x", 0, 70, p) is None
    assert capture_snap.edge_span(field, "x", 300, 70, p) is None


def test_edge_midpoint_rules():
    em = capture_snap.edge_midpoint
    assert em((60, 140), 70) == 100  # 区間の中点(カーソル直下ではない)
    assert em(None, 70) is None
    # 中点がカーソルから遠すぎるときはカーソル側へ寄せる(上限600)
    assert em((0, 2000), 100) == 700
    assert em((0, 2000), 1900) == 1300
    assert em((0, 1200), 600) == 600
    # 寄せても区間の外には出さない
    assert em((100, 104), 0) == 102
    # 選択範囲の辺との重なりの中点
    om = capture_snap.overlap_midpoint
    assert om((100, 180), (100, 151), 120) == 125
    assert om((100, 180), (200, 300), 250) is None  # 重ならない
    assert om(None, (0, 10), 5) is None


def test_preferred_order():
    po = capture_snap.preferred_order
    region = (0, 0, 800, 600)
    # ドラッグ前: 余白の広い側。左上寄りなら右下、右下寄りなら左上
    assert po((100, 100, 21, 21), region) == ("rb", "lb", "ru", "lu")
    assert po((700, 500, 21, 21), region) == ("lu", "ru", "lb", "rb")
    assert po((700, 100, 21, 21), region) == ("lb", "rb", "lu", "ru")
    # 別モニタ(領域)の中で判断する
    assert po((1700, 100, 21, 21), (1600, 0, 800, 600))[0] == "rb"
    # ドラッグ中: 動かしている角の選択範囲の外側
    assert po((100, 100, 21, 21), region, ("l", "t"))[0] == "lu"
    assert po((100, 100, 21, 21), region, ("r", "b"))[0] == "rb"
    assert po((100, 100, 21, 21), region, ("r", "t"))[0] == "ru"
    # 優先順は loupe_place_near に効く
    size = (168, 188)
    assert capture_snap.loupe_place_near((400, 300, 21, 21), size, (800, 600), (), order=("lu", "ru", "lb", "rb")) == (216, 96)


def test_heading_text_and_sizes_list():
    assert capture_snap.heading_text("v", 3, 0) == "縦 x+3"
    assert capture_snap.heading_text("h", 0, -2) == "横 y-2"
    assert capture_snap.heading_text("corner", 1, -3) == "角 x+1 y-3"
    assert capture_snap.heading_text(None, 1, 1) == ""
    # ルーペごとに大きさが違っても重ならない(角は広く、縁は通常)
    sizes = [(186, 206), (168, 188)]
    marks = [(85, 45, 31, 31), (300, 300, 21, 21)]
    p = capture_snap.loupe_anchor_layout(marks, sizes, (800, 600), orders=None)
    rects = [(x, y, w, h) for (x, y), (w, h) in zip(p, sizes)]
    assert not _hit(rects[0], rects[1])
    assert p[0] == (132, 92)


def test_params_from_settings():
    p = params_from_settings(None, 1.5)
    assert p.enabled and p.distance == 12 and p.hysteresis == 6 and p.merge == 3 and p.min_size == 6
    p = params_from_settings({"snap_distance_px": "x", "snap_enabled": False}, 1.0)
    assert not p.enabled and p.distance == 8
    p = params_from_settings({"snap_distance_px": 0}, 1.0)
    assert p.distance == 0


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
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
