# tests/test_rapture_long.py
# 縦長キャプチャの画面側(rapture_long)と、付箋(CaptureWindow)への組み込みを、offscreen で確かめる。
# 画面にウインドウを出さず、実画面の撮影もしない(作り物のページから切り出した絵を渡す)。
#
#   & "$env:USERPROFILE\.venvs\tray-tools\Scripts\python.exe" tests\test_rapture_long.py
import os
import sys
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import numpy as np  # noqa: E402
import test_capture_strip as base  # noqa: E402  QApplication・トースト記録・ごみ箱の差し替えも入る
from PySide6.QtCore import QEvent, QPoint, QPointF, QRect, QRectF, QSize, Qt  # noqa: E402
from PySide6.QtGui import QImage  # noqa: E402
from test_rapture_stitch import make_page  # noqa: E402

import capture_grab  # noqa: E402
import capture_window  # noqa: E402
import rapture_long  # noqa: E402

PAGE = make_page(rows=6000, seed=21, width=600)
H = 400


class Screen:
    """スクロールできる作り物の画面。at の場所を撮ると、ページの y 行目からが写る。"""

    def __init__(self, at=(0, 0)):
        self.y, self.at = 0, at

    def grab(self, left, top, width, height):
        if (left, top) != self.at:
            return np.full((height, width, 4), 90, np.uint8)
        return PAGE[self.y:self.y + height, :width].copy()


def make_sticky(screen):
    folder = base.new_folder()
    settings = {"save_folder": str(folder), "save_format": "png"}
    image = rapture_long.array_to_image(PAGE[:H])
    path = capture_grab.save_image(image, settings, stem="t", index=1)
    window = capture_window.CaptureWindow(image, QPoint(*screen.at), settings, session_stem="t",
                                          session_index=1, first_path=str(path), capture_hotkey="ctrl+alt+s")
    window.show = lambda: None
    window._folder = folder
    capture_grab.grab_bgra = screen.grab
    return window


def begin(window):
    window._begin_long_capture()
    window._start_long_capture()
    session = window._long
    session._timer.stop()        # 時計では動かさず、テストから1枚ずつ渡す
    session._animation.stop()
    return session


def scroll(session, screen, *places):
    for y in places:
        screen.y = y
        session._step(session._shoot())
        session.panel.advance(0.016)
        session.frame.advance(0.016)


def pixels(image):
    return rapture_long.image_to_array(image)


def finished_sticky(end=3000):
    screen = Screen()
    window = make_sticky(screen)
    session = begin(window)
    scroll(session, screen, *range(0, end + 1, 150))
    window.capture_and_save()          # 撮っている最中の Ctrl+Alt+S は「完了」
    return window, end


def test_whole_flow_saves_and_shows():
    window, end = finished_sticky()
    assert window._long is None and not window._capturing
    assert np.array_equal(pixels(window.base_image), PAGE[:end + H])
    names = sorted(p.name for p in window._folder.iterdir())
    assert names == ["t-001.png", "t-002.png"], names
    assert np.array_equal(pixels(QImage(str(window._folder / "t-002.png"))), PAGE[:end + H])
    assert np.array_equal(pixels(QImage(str(window._folder / "t-001.png"))), PAGE[:H]), "1枚目は残す"
    assert window.height() < end, "画面からはみ出す高さの窓になった"


def test_scrolling_view_maps_coordinates():
    window, end = finished_sticky()
    assert window._to_image_coords(QPointF(10, 20)) == QPointF(10, 20)
    base.wheel(window, (100, 100), -120)
    assert window._long_target == capture_window.LONG_WHEEL_STEP
    window._long_scroll_to(500, smooth=False)
    assert window._to_image_coords(QPointF(10, 20)) == QPointF(10, 520)
    shown = pixels(window.grab().toImage())
    area = window._image_area_height()
    assert np.array_equal(shown[60:area - 5, :580], PAGE[560:500 + area - 5, :580])
    window._apply_zoom(0.5)
    window._long_scroll_to(99999, smooth=False)
    assert abs(window._long_offset() + window._image_area_height() / 0.5 - (end + H)) <= 2
    window.grab()
    opacity = window.windowOpacity()
    p = QPointF(100, 100)
    from PySide6.QtGui import QWheelEvent
    window.wheelEvent(QWheelEvent(p, p, QPoint(0, 0), QPoint(0, -120), Qt.NoButton, Qt.ShiftModifier,
                                  Qt.NoScrollPhase, False))
    assert window.windowOpacity() < opacity, "Shift+ホイールは不透明度"


def test_scrollbar_drag():
    window, _ = finished_sticky()
    x = window.width() - 4
    base.mouse(window, QEvent.MouseButtonPress, (x, window._image_area_height() - 5))
    assert window._long_offset() == window._long_max_offset()
    base.mouse(window, QEvent.MouseMove, (x, 0))
    assert window._long_offset() == 0
    base.mouse(window, QEvent.MouseButtonRelease, (x, 0))
    assert not window._long_dragging and not window.actions_history


def test_next_capture_uses_original_region():
    window, _ = finished_sticky()
    asked = []
    original, capture_window.grab_region = capture_window.grab_region, lambda r: asked.append(r) or base.make_image(3)
    try:
        window._perform_capture_and_save()
    finally:
        capture_window.grab_region = original
    assert asked[0].size() == QSize(600, H), asked
    assert window._long_view() is None and window._can_long_capture()
    window._step_frame(-1)               # 縦長のコマへ戻ると、また送って見られる
    assert window._long_view() is not None and not window._can_retake()
    window._step_frame(-1)
    assert window._long_view() is None and window._image_area_height() == H


def test_moved_sticky_finds_first_place():
    screen = Screen(at=(40, 30))
    window = make_sticky(screen)
    window.move(300, 200)
    session = begin(window)
    assert (session.region.x(), session.region.y()) == (40, 30)
    scroll(session, screen, 100)
    assert session.stitcher.pos == 100
    session.cancel()


def test_cancel_and_no_scroll_keep_first():
    for finish in (False, True):
        screen = Screen()
        window = make_sticky(screen)
        session = begin(window)
        scroll(session, screen, 0)
        session.finish() if finish else session.cancel()
        assert window._long is None and len(window.session.frames) == 1
        assert len(list(window._folder.iterdir())) == 1
        assert np.array_equal(pixels(window.base_image), PAGE[:H])


def test_cancel_asks_once_when_grown():
    screen = Screen()
    window = make_sticky(screen)
    session = begin(window)
    scroll(session, screen, 100, 200)
    session.panel.cancel_button.click()
    assert session.active and session.panel.cancel_button.text() == "破棄する？"
    session.panel.cancel_button.click()
    assert not session.active and window._long is None


def test_lost_warns_then_restart():
    screen = Screen()
    window = make_sticky(screen)
    session = begin(window)
    original, rapture_long.WARN_AFTER_S = rapture_long.WARN_AFTER_S, 0
    try:
        scroll(session, screen, 2500, 2500)
        assert session.panel.state == rapture_long.WARNING
        assert session.panel.undo_button.text() == "ここから撮る"
        session.panel.undo_button.click()
        assert session.panel.state == rapture_long.TRACKING
        scroll(session, screen, 2600)
    finally:
        rapture_long.WARN_AFTER_S = original
    session.finish()
    assert np.array_equal(pixels(window.base_image), PAGE[2500:2600 + H])


def saved(window, number):
    return pixels(QImage(str(window._folder / f"t-{number:03d}.png")))


def test_limit_continues_in_next_image():
    """長さの上限に来たら、自動で次の1枚に移り、間の行が抜けない(上へも下へも)。"""
    for places in (range(0, 2401, 150), range(2400, -1, -150)):
        screen = Screen()
        window = make_sticky(screen)
        screen.y = places[0]
        window.base_image = rapture_long.array_to_image(PAGE[screen.y:screen.y + H])
        session = begin(window)
        session._max_rows = session.stitcher.max_rows = 1000
        scroll(session, screen, *places)
        count = len(session._parts) + 1
        assert count >= 3 and session.panel.parts == count - 1
        assert session.panel.state == rapture_long.TRACKING
        session.finish()
        covered = np.zeros(2400 + H, bool)
        for number in range(2, count + 2):
            part = saved(window, number)
            assert len(part) <= 1000
            top = next(y for y in range(0, 2401, 150) if np.array_equal(PAGE[y:y + len(part)], part))
            covered[top:top + len(part)] = True
        assert covered.all(), "分けた画像の間に抜けがある"
        assert len(window.session.frames) == count + 1
        assert np.array_equal(pixels(window.base_image), saved(window, count + 1)), "最後の1枚を見せる"


def test_split_when_lost_keeps_both():
    """つながらなくなっても、そこまでを残して次の1枚を撮れる。戻す必要はない。"""
    screen = Screen()
    window = make_sticky(screen)
    session = begin(window)
    assert not session.panel.split_button.isEnabled()
    original, rapture_long.WARN_AFTER_S = rapture_long.WARN_AFTER_S, 0
    try:
        scroll(session, screen, 100, 200, 3000, 3000, 3000)
        assert session.panel.state == rapture_long.WARNING and session.panel.split_button.isEnabled()
        assert session.panel.undo_button.text() == "1つ戻す"
        session.panel.split_button.click()
        assert session.panel.state == rapture_long.TRACKING
        scroll(session, screen, 3100)
        assert session.panel.message.startswith("2枚目"), "知らせがすぐ消えた"
        session.panel.grab()
    finally:
        rapture_long.WARN_AFTER_S = original
    session.finish()
    assert np.array_equal(saved(window, 2), PAGE[:200 + H])
    assert np.array_equal(saved(window, 3), PAGE[3000:3100 + H])


def test_split_without_new_content_adds_nothing():
    screen = Screen()
    window = make_sticky(screen)
    session = begin(window)
    scroll(session, screen, 100, 200, 200)
    session.panel.split_button.click()
    session.panel.split_button.click()       # 続けて押しても、同じ画面だけの画像は作らない
    session.finish()
    assert len(window.session.frames) == 2
    assert np.array_equal(pixels(window.base_image), PAGE[:200 + H])


def test_cancel_after_split_asks():
    screen = Screen()
    window = make_sticky(screen)
    session = begin(window)
    scroll(session, screen, 100, 200)
    session.split()
    session.panel.cancel_button.click()
    assert session.active and session.panel.cancel_button.text() == "2枚とも破棄？"
    session.panel.cancel_button.click()
    assert not session.active and len(window.session.frames) == 1


def test_parts_are_rescued_when_folder_fails():
    screen = Screen()
    window = make_sticky(screen)
    session = begin(window)
    scroll(session, screen, 100, 200)
    session.split()
    scroll(session, screen, 300)
    original, places = capture_window.save_image, []

    def fake(image, settings, **kw):
        if settings["save_folder"] == str(window._folder):
            raise OSError("つながらない")
        places.append((settings["save_folder"], image.height()))
        return Path(settings["save_folder"]) / "x.png"
    capture_window.save_image = fake
    try:
        session.finish()
    finally:
        capture_window.save_image = original
    assert len(places) == 1 and places[0][1] == 200 + H and "rapture_rescue" in places[0][0]
    assert np.array_equal(pixels(window.base_image), PAGE[200:300 + H])


def test_undo_button():
    screen = Screen()
    window = make_sticky(screen)
    session = begin(window)
    scroll(session, screen, 100, 200)
    session.stitcher.mark()
    scroll(session, screen, 400)
    session.panel.undo_button.click()
    assert session.stitcher.rows == 200 + H
    session.cancel()


def test_not_available_while_fifo_and_close_is_safe():
    screen = Screen()
    window = make_sticky(screen)
    window._fifo = {"next": None, "pasted": set(), "unreadable": None}
    assert not window._can_long_capture()
    window._fifo = None
    session = begin(window)
    window.close()
    assert not session.active


def test_save_failure_keeps_image():
    screen = Screen()
    window = make_sticky(screen)
    session = begin(window)
    scroll(session, screen, 100, 200)
    original, capture_window.save_image = capture_window.save_image, lambda *a, **k: None
    try:
        session.finish()
    finally:
        capture_window.save_image = original
    assert np.array_equal(pixels(window.base_image), PAGE[:200 + H])


def test_panel_position():
    area, size = QRect(0, 0, 1920, 1040), QSize(336, 560)
    x, _, outside = rapture_long.panel_position(QRect(300, 100, 600, 500), size, area)
    assert outside and x > 900
    x, _, outside = rapture_long.panel_position(QRect(1200, 100, 700, 500), size, area)
    assert outside and x + 336 <= 1200
    x, y, outside = rapture_long.panel_position(QRect(0, 0, 1920, 1080), size, area)
    assert not outside and x + 336 <= 1920 and y + 560 <= 1040


def test_frame_never_paints_inside():
    frame = rapture_long.FrameOverlay(QRectF(100, 100, 300, 200))
    frame.set_state(rapture_long.WARNING, "案内")
    frame.advance(1)
    grabbed = frame.grab().toImage().convertToFormat(QImage.Format_ARGB32)
    pad = frame.PAD
    inside = np.frombuffer(grabbed.constBits(), np.uint8).reshape(grabbed.height(), grabbed.width(), 4)
    inside = inside[pad:-pad, pad:-pad]
    assert (inside == inside[0, 0]).all()


if __name__ == "__main__":
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_") and callable(f)]
    failed = 0
    for name, func in tests:
        started = time.perf_counter()
        try:
            func()
            print("ok  ", name, f"{time.perf_counter() - started:.1f}s", flush=True)
        except Exception as e:  # noqa: BLE001
            failed += 1
            import traceback
            print("FAIL", name, type(e).__name__, str(e)[:200],
                  "".join(traceback.format_tb(e.__traceback__)[-2:]), flush=True)
    print(f"{len(tests) - failed}/{len(tests)} passed", flush=True)
    os._exit(1 if failed else 0)
