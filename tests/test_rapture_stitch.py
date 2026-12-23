# tests/test_rapture_stitch.py
# 縦長キャプチャの「つなぐ」部分(rapture_stitch)を、作り物のページをスクロールした絵で確かめる。
# 正解のページがあるので、つないだ結果を画素で突き合わせられる。画面も Qt も使わない。
#
#   & "$env:USERPROFILE\.venvs\tray-tools\Scripts\python.exe" tests\test_rapture_stitch.py
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import cv2  # noqa: E402
import numpy as np  # noqa: E402

import rapture_stitch as rs  # noqa: E402

W, H = 700, 500


def make_page(rows=4000, seed=1, width=W):
    """文字らしい行・余白・図のあるページ(BGRA)。"""
    rng = np.random.default_rng(seed)
    page = np.full((rows, width, 4), 255, np.uint8)
    y = 20
    while y < rows - 60:
        kind = rng.random()
        if kind < 0.12:
            y += int(rng.integers(30, 90))
        elif kind < 0.2:
            h = int(rng.integers(50, 110))
            color = [int(c) for c in rng.integers(60, 230, 3)] + [255]
            cv2.rectangle(page, (40, y), (width - 90, min(rows - 5, y + h)), color, -1)
            y += h + 16
        else:
            text = "".join(chr(int(c)) for c in rng.integers(65, 122, int(rng.integers(4, 40))))
            cv2.putText(page, text, (30, y + 14), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (30, 30, 30, 255), 1,
                        cv2.LINE_AA)
            y += 24
    page[..., 3] = 255
    return page


def shot(page, y, top=0, bottom=0, bar=False, button=False, thin=False):
    """ページの y 行目が上端に来るようスクロールした画面。top/bottom は固定の帯。"""
    frame = page[y:y + H].copy()
    if top:
        frame[:top] = (240, 225, 210, 255)
        cv2.putText(frame, "Fixed header", (20, top - 14), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 0, 0, 255), 1)
    if bottom:
        frame[-bottom:] = (225, 240, 225, 255)
        cv2.putText(frame, "Type a message", (20, H - bottom + 24), cv2.FONT_HERSHEY_SIMPLEX, 0.5,
                    (90, 90, 90, 255), 1)
    if bar:
        frame[:, -14:] = (241, 241, 241, 255)
        thumb = int(y / len(page) * H)
        frame[thumb:thumb + 60, -12:-2] = (168, 168, 168, 255)
    if thin:
        thumb = int(y / len(page) * H)
        frame[thumb:thumb + 50, -3:-1] = (120, 120, 120, 255)
    if button:
        cv2.circle(frame, (W // 2, H - bottom - 40), 18, (200, 120, 40, 255), -1)
    return frame


def run(page, path, **kw):
    stitcher = rs.Stitcher(shot(page, path[0], **kw))
    states = [stitcher.feed(shot(page, y, **kw)).state for y in path[1:]]
    return stitcher, states


def test_plain_page_is_exact():
    page = make_page()
    path = [100, 130, 260, 420, 700, 1050, 1100, 1500]
    stitcher, states = run(page, path)
    assert set(states) == {rs.GREW}, states
    assert np.array_equal(stitcher.compose(), page[100:1500 + H])


def test_scroll_up_and_back():
    page = make_page(seed=2)
    stitcher, states = run(page, [1500, 1300, 1000, 1200, 800, 1600, 1900])
    assert rs.LOST not in states and rs.AMBIGUOUS not in states, states
    assert (stitcher.low, stitcher.high) == (-700, 400)
    assert np.array_equal(stitcher.compose(), page[800:1900 + H])


def test_fixed_header_footer_scrollbar():
    page = make_page(seed=3)
    for path in ([200, 260, 400, 520, 640, 730, 820, 900], [900, 820, 730, 600, 380, 200]):
        stitcher, states = run(page, path, top=50, bottom=60, bar=True)
        assert set(states) == {rs.GREW}, states
        assert (stitcher.top, stitcher.bottom) == (50, 60), (stitcher.top, stitcher.bottom)
        out = stitcher.compose()
        assert 12 <= stitcher.scrollbar <= 18, stitcher.scrollbar
        assert np.array_equal(out[50:-60, :-20], page[250:900 + H - 60, :-20])
        first, last = shot(page, 200, top=50), shot(page, 900, bottom=60)
        assert np.array_equal(out[:50, :-20], first[:50, :-20])
        assert np.array_equal(out[-60:, :-20], last[-60:, :-20])
        band = out[50:-60, -12:]
        assert (band == band[0, 0]).all(), "スクロールバーの切れ端が残っている"


def test_thin_scrollbar_is_cleaned():
    page = make_page(seed=12)
    for path in (range(0, 1200, 70), range(1200, 0, -70)):
        stitcher, states = run(page, list(path), thin=True)
        assert set(states) == {rs.GREW}, states
        assert (stitcher.compose()[:, -4:, :3] == 255).all()


def test_floating_button_with_back_and_forth():
    page = make_page(seed=12)
    path = [0, 300, 260, 290, 270, 560, 420, 520, 540, 800, 760, 1100, 1000, 1080]
    frames = []
    for y in path:
        frame = shot(page, y)
        frame[H - 60:H - 20, 300:340] = (72, 29, 225, 255)
        frames.append(frame)
    stitcher = rs.Stitcher(frames[0])
    for frame in frames[1:]:
        assert stitcher.feed(frame).state in (rs.GREW, rs.MOVED)
    assert np.array_equal(stitcher.compose()[:-70], page[:1100 + H - 70])


def test_button_near_edge_is_not_scrollbar():
    page = make_page(seed=12)
    for bar in (False, True):
        shots = [shot(page, y, thin=bar) for y in range(0, 1200, 70)]
        for frame in shots:
            cv2.circle(frame, (W - 50, H - 60), 26, (72, 29, 225, 255), -1)   # 右端の照合外の幅に少し掛かる
        stitcher = rs.Stitcher(shots[0])
        for frame in shots[1:]:
            assert stitcher.feed(frame).state == rs.GREW
        assert stitcher.scrollbar == (0 if not bar else stitcher.scrollbar) and stitcher.scrollbar <= 6
        assert np.array_equal(stitcher.compose()[:H, :-6], page[:H, :-6])


def test_preview_has_caps():
    page = make_page(seed=3)
    stitcher, _ = run(page, [200, 260, 400, 520], top=50, bottom=60)
    assert np.array_equal(stitcher.view(0, stitcher.rows), stitcher.compose())
    assert np.array_equal(stitcher.view(30, 700, 7, 3), stitcher.compose()[30:700:7, ::3])


def test_floating_button_disappears():
    page = make_page(seed=4)
    stitcher, states = run(page, list(range(0, 1500, 90)), button=True)
    assert set(states) == {rs.GREW}, states
    out = stitcher.compose()
    end = stitcher.high + H // 2          # 最後の1画面の下半分だけは、実際に見えていたボタンが残る
    assert np.array_equal(out[:end], page[:end])


def test_too_far_is_lost_then_recovers():
    page = make_page(seed=5)
    stitcher, _ = run(page, [0, 200, 400])
    before = stitcher.compose()
    assert stitcher.feed(shot(page, 1400)).state == rs.LOST
    assert np.array_equal(stitcher.compose(), before), "つながらない絵で中身が変わった"
    assert stitcher.feed(shot(page, 700)).state == rs.GREW
    assert stitcher.feed(shot(page, 100)).state == rs.MOVED      # 撮った範囲の途中へ飛んで戻る
    assert np.array_equal(stitcher.compose(), page[:700 + H])


def test_repeating_pattern_is_not_guessed():
    tile = np.full((40, W, 4), 255, np.uint8)
    cv2.putText(tile, "same row", (20, 26), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 0, 0, 255), 1)
    page = np.vstack([tile] * 60)
    stitcher = rs.Stitcher(page[0:H].copy())
    state = stitcher.feed(page[90:90 + H].copy()).state
    assert state == rs.AMBIGUOUS and not stitcher.grown, state


def make_table(rows=5000, width=W):
    """番号と数字だけが違う、よく似た行の並び(表・ログ・同じ文面のチャット)。"""
    page = np.full((rows, width, 4), 255, np.uint8)
    for i in range(rows // 25):
        text = f"{i + 1:04d}  item status OK   value {i * 7 % 10}   done"
        cv2.putText(page, text, (20, i * 25 + 17), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 0, 0, 255), 1, cv2.LINE_AA)
        page[i * 25 + 24, :, :3] = 210
    return page


def test_similar_rows_are_not_confused():
    for width in (W, 1300):
        page = make_table(width=width)
        stitcher = rs.Stitcher(shot(page, 0))
        for y in (60, 200, 333, 480):
            assert stitcher.feed(shot(page, y)).state == rs.GREW, y
            assert stitcher.pos == y
        for y in (1500, 1725, 2600, 3001):          # 重ならないほど飛んだら、似た行につながず断る
            state = stitcher.feed(shot(page, y)).state
            assert state in (rs.LOST, rs.AMBIGUOUS), (width, y, state)
        assert stitcher.feed(shot(page, 700)).state == rs.GREW
        assert np.array_equal(stitcher.compose(), page[:700 + H])


def test_small_changes_are_not_scroll():
    page = make_page(seed=6)
    stitcher = rs.Stitcher(shot(page, 300))
    frame = shot(page, 300)
    frame[100:120, 50:52] = 0                      # カーソル
    assert stitcher.feed(frame).state == rs.SAME
    frame = shot(page, 300)
    rng = np.random.default_rng(0)
    frame[150:320, 100:400, :3] = rng.integers(0, 255, (170, 300, 3))   # 動画
    assert stitcher.feed(frame).state == rs.SAME
    assert not stitcher.grown


def test_video_while_scrolling():
    page = make_page(seed=7)
    rng = np.random.default_rng(1)
    noisy = page.copy()
    stitcher = rs.Stitcher(shot(noisy, 0))
    for y in (120, 240, 360, 480):
        noisy[600:680, 60:400, :3] = rng.integers(0, 255, (80, 340, 3))
        assert stitcher.feed(shot(noisy, y)).state == rs.GREW
    out = stitcher.compose()
    assert np.array_equal(out[:600], page[:600]) and np.array_equal(out[680:], page[680:480 + H])


def test_undo_restores_previous_stop():
    page = make_page(seed=8)
    stitcher = rs.Stitcher(shot(page, 0))
    stitcher.mark()
    for y in (150, 300):
        stitcher.feed(shot(page, y))
    stitcher.mark()
    stitcher.feed(shot(page, 500))
    stitcher.mark()
    assert stitcher.undo()
    assert np.array_equal(stitcher.compose(), page[:300 + H])
    assert stitcher.feed(shot(page, 500)).state == rs.SAME, "戻した直後の同じ画面を足し直した"
    assert stitcher.feed(shot(page, 420)).state == rs.GREW
    assert np.array_equal(stitcher.compose(), page[:420 + H])


def test_long_search_is_split():
    """長い絵の途中へ飛んで戻ったとき、1回で全部を探さず、続きは次の呼び出しで探す。"""
    page = make_page(rows=9000, seed=11)
    stitcher = rs.Stitcher(shot(page, 0))
    for y in range(200, 7800, 200):
        stitcher.feed(shot(page, y))
    target, tries = shot(page, 2900), 0
    while stitcher.feed(target).state == rs.LOST:
        tries += 1
        assert tries < 30
    assert tries >= 1 and stitcher.pos == 2900, (tries, stitcher.pos)
    assert np.array_equal(stitcher.compose(), page[:stitcher.high + H])


def test_limit():
    page = make_page(seed=9)
    stitcher = rs.Stitcher(shot(page, 0), max_rows=H + 200)
    assert stitcher.feed(shot(page, 150)).state == rs.GREW
    assert stitcher.feed(shot(page, 260)).state == rs.FULL
    assert stitcher.rows == H + 150


def test_random_walks_never_wrong():
    """ばらばらに動かしても、つないだものは必ず正しい(つながらないのは許す)。"""
    lost = total = 0
    for seed in range(20):
        rng = np.random.default_rng(100 + seed)
        page = make_page(seed=200 + seed) if seed % 4 else make_table()
        y, path = 1700, [1700]
        for _ in range(25):
            y = int(np.clip(y + rng.integers(-330, 331), 0, len(page) - H))
            path.append(y)
        top, bottom = int(rng.integers(0, 2)) * 44, int(rng.integers(0, 2)) * 56
        stitcher = rs.Stitcher(shot(page, path[0], top=top, bottom=bottom))
        for y in path[1:]:
            result = stitcher.feed(shot(page, y, top=top, bottom=bottom))
            total += 1
            if result.state in (rs.LOST, rs.AMBIGUOUS):
                lost += 1
            else:
                assert stitcher.pos == y - path[0], (seed, stitcher.pos, y - path[0])
        out = stitcher.compose()
        body = page[path[0] + stitcher.low:path[0] + stitcher.high + H]
        assert np.array_equal(out[top:len(out) - bottom], body[top:len(body) - bottom]), seed
    assert lost <= total * 0.05, (lost, total)
    print(f"     つながらなかった {lost}/{total}")


def test_speed():
    page = make_page(rows=6000, seed=10, width=1600)
    height = 1100
    stitcher = rs.Stitcher(page[:height].copy())
    frames = [page[y:y + height].copy() for y in range(60, 3000, 60)]
    start = time.perf_counter()
    for frame in frames:
        assert stitcher.feed(frame).state == rs.GREW
    each = (time.perf_counter() - start) / len(frames) * 1000
    print(f"     1600x1100 で 1枚 {each:.1f}ms")
    assert each < 60, each


if __name__ == "__main__":
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_")]
    failed = 0
    for name, func in tests:
        try:
            func()
            print("ok  ", name)
        except Exception as e:  # noqa: BLE001
            failed += 1
            print("FAIL", name, type(e).__name__, str(e)[:300], e.__traceback__.tb_next.tb_lineno)
    print(f"{len(tests) - failed}/{len(tests)} passed")
    sys.exit(1 if failed else 0)
