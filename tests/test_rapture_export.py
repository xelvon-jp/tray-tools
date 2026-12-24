# tests/test_rapture_export.py
# 付箋の連番の書き出し(rapture_export.py と付箋のメニュー)を offscreen で確かめる。
# PowerPoint は使わず、書いた .pptx を python-pptx で読み返す。エクスプローラは開かない。
#
#   & "$env:USERPROFILE\.venvs\tray-tools\Scripts\python.exe" tests\test_rapture_export.py
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_capture_ext as ext  # noqa: E402  付箋の作り方・トースト記録を借りる
import numpy as np  # noqa: E402
from PySide6.QtCore import QPointF  # noqa: E402
from PySide6.QtGui import QColor, QImage  # noqa: E402

import rapture_export as rx  # noqa: E402


def stripes(width=300, lines=60, pitch=30, ink=18):
    """文字の行に見立てた縞。(配列, 各行の (上, 下))。"""
    image = np.full((lines * pitch, width, 3), 255, np.uint8)
    rows = []
    for n in range(lines):
        top = n * pitch + 6
        image[top:top + ink, 10:width - 10:4] = 0
        rows.append((top, top + ink))
    return image, rows


def test_cuts_never_cross_a_line():
    image, rows = stripes()
    pieces = rx.split_rows(image, 400)
    assert pieces[0][0] == 0 and pieces[-1][1] == len(image)
    assert all(a[1] == b[0] for a, b in zip(pieces, pieces[1:]))
    assert max(b - a for a, b in pieces) <= 460
    for _top, cut in pieces[:-1]:
        assert not any(a < cut < b for a, b in rows), cut


def test_cuts_on_busy_image_still_finish():
    noise = np.random.default_rng(1).integers(0, 255, (3000, 200, 3), np.uint8)
    pieces = rx.split_rows(noise, 300)
    assert pieces[-1][1] == 3000 and all(b > a for a, b in pieces)


def test_placement_fits_slide_and_limits_enlarging():
    left, top, w, h = rx.placement(1920, 1080)
    assert left >= rx.MARGIN - 1e-6 and top >= rx.MARGIN - 1e-6
    assert abs(w / h - 1920 / 1080) < 1e-6
    _l, _t, w, _h = rx.placement(96, 96)
    assert abs(w - rx.MAX_ENLARGE) < 1e-6     # 小さい絵は引き伸ばしすぎない


def _long_window():
    """2枚の付箋に、縦長の1枚(縞)を足したもの。"""
    window = ext.make_with_frames(2)
    array, _rows = stripes()
    image = QImage(array.tobytes(), array.shape[1], array.shape[0],
                   array.shape[1] * 3, QImage.Format_RGB888).copy()
    window._adopt_long_images([image])    # 付箋の大きさ(size)は本番と同じくここで決まる
    return window


def _export(window):
    from pptx import Presentation
    opened = []
    window._open_frame_location = lambda frame: opened.append(frame.path)
    window._export_pptx()
    assert opened, ext.TOASTS[-1]
    return [list(s.shapes) for s in Presentation(opened[0]).slides], opened[0]


def test_export_order_annotations_and_unique_name():
    window = ext.make_with_frames(3)
    first = window.session.frames[0]
    window._annotations[first.frame_id].append({
        "type": "text", "pos": QPointF(5, 20), "text": "■■", "color": QColor("#ff0000")})
    slides, path = _export(window)
    assert [s[0].name for s in slides] == [Path(f.path).stem for f in window.session.frames]
    # 描き込みの無いコマは元のファイルのまま、あるコマは焼き込んだ絵
    assert slides[1][0].image.blob == Path(window.session.frames[1].path).read_bytes()
    assert slides[0][0].image.blob != Path(first.path).read_bytes()
    window.session.exclude(window.session.frames[1].frame_id)
    slides, again = _export(window)
    assert len(slides) == 2 and again != path       # 前の書き出しは上書きしない
    window.close()


def test_export_splits_long_capture():
    window = _long_window()
    slides, _path = _export(window)
    count = len(slides)
    assert count > 4
    # 自分で分けたあとは、分けた分だけが入る(元と二重にならない)
    assert "縦長を分けて連番にする（1枚ずつ貼る用）" in ext.menu_texts(window)[0]
    window._split_long()
    frames = window.session.active()
    assert len(frames) == 3 + (count - 2)
    assert window.session.current_id == frames[3].frame_id
    assert sum(f.height for f in frames[3:]) == frames[2].height
    slides, _path = _export(window)
    assert len(slides) == count
    window.close()


def test_missing_file_is_reported():
    window = ext.make_with_frames(3)
    Path(window.session.frames[1].path).unlink()
    slides, _path = _export(window)
    assert len(slides) == 2 and "読めなかった 1 枚" in ext.TOASTS[-1]
    window.close()


def test_long_ocr_reads_all_pieces_in_order():
    import capture_window
    import ocr_win
    window = _long_window()
    seen = []
    original = ocr_win.recognize_png
    ocr_win.recognize_png = lambda png: seen.append(png) or f"part{len(seen)}"
    got = []
    window._ocr_bridge.done.disconnect()
    window._ocr_bridge.done.connect(got.append)
    try:
        window._ocr_long()
        for _ in range(200):
            ext.base.APP.processEvents() if hasattr(ext.base, "APP") else \
                capture_window.QGuiApplication.processEvents()
            if got:
                break
            import time
            time.sleep(0.01)
    finally:
        ocr_win.recognize_png = original
    assert got and got[0].split("\n") == [f"part{n + 1}" for n in range(len(seen))]
    window.close()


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
    code = main()
    ext.shutil.rmtree(ext.TMP, ignore_errors=True)
    raise SystemExit(code)
