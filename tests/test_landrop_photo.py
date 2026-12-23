# LAN Drop の写真まわり(届いた写真の窓・受信後の動作)の確認。画面には出さず、
# 付箋も作らない。使い方: python tests/test_landrop_photo.py
import json
import os
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtGui import QColor, QImage  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

import ocr_win  # noqa: E402
from landrop import photo_popup as pp  # noqa: E402
from landrop.hooks import ReceivedFile  # noqa: E402
from landrop.notify import AfterBurst  # noqa: E402

APP = QApplication.instance() or QApplication([])
TMP = Path(tempfile.mkdtemp())


def picture(name, width=800, height=600):
    image = QImage(width, height, QImage.Format.Format_RGB32)
    image.fill(QColor("#203040"))
    path = TMP / name
    assert image.save(str(path))
    return path


def wait(condition):
    limit = time.monotonic() + 20
    while not condition() and time.monotonic() < limit:
        APP.processEvents()
        time.sleep(0.01)
    assert condition()


def test_after_burst_chooses_popup_or_toast():
    shown, toasts = [], []
    settings = SimpleNamespace(single_image_clipboard=False, single_image_open=False,
                               open_folder=False, notify=True, photo_popup=True)
    burst = AfterBurst(settings, set_image=lambda p: None, photo_popup=shown.append,
                       toast=lambda *a, **k: toasts.append(a))
    jpg = ReceivedFile(TMP / "a.jpg", "a.jpg", 1, "x")
    pdf = ReceivedFile(TMP / "b.pdf", "b.pdf", 1, "x")
    burst([jpg, pdf])
    assert shown == [[TMP / "a.jpg"]] and not toasts
    burst([pdf])
    assert len(shown) == 1 and len(toasts) == 1
    settings.photo_popup = False
    burst([jpg])
    assert len(shown) == 1 and len(toasts) == 2


def test_open_popup_passes_paths():
    got = []
    pp.open_popup([TMP / "あ.jpg"], launcher=got.append)
    assert json.loads(got[0][-1])["paths"] == [str((TMP / "あ.jpg").resolve())]


def test_select_and_stick():
    paths = [picture(f"s{i}.png") for i in range(6)]
    calls = []
    popup = pp.build(paths, stick=lambda *a: calls.append(a))
    assert popup.selected() == [] and not popup.stick_button.isEnabled()
    popup.tiles[1][0].click()
    popup.tiles[4][0].click()
    popup.stick_button.click()
    assert calls[0][0] == [paths[1], paths[4]]
    few = pp.build(paths[:2], stick=lambda *a: 1 / 0)
    assert len(few.selected()) == 2
    few.stick_button.click()
    assert "付箋にできませんでした" in few.status.text()


def test_read_result_and_failure():
    path = picture("r.png")
    texts = []
    popup = pp.build([path], read=lambda paths: "読めた", show_text=texts.append)
    popup.read_button.click()
    assert not popup.read_button.isEnabled()
    wait(lambda: texts == ["読めた"])
    popup = pp.build([path], read=lambda paths: 1 / 0, show_text=texts.append)
    popup.read_button.click()
    wait(lambda: "読み取れませんでした" in popup.status.text())
    assert popup.read_button.isEnabled()


def test_shrink_and_sticky_images():
    import capture_process
    path = picture("big.jpg", 4000, 3000)
    assert pp.read_image(path, 700).width() == 700
    made = []
    original = capture_process.spawn
    capture_process.spawn = lambda image, pos, settings: made.append((image.width(), pos))
    try:
        from PySide6.QtCore import QPoint
        assert pp.make_stickies([path, path], QPoint(1000, 800), 700) == 2
    finally:
        capture_process.spawn = original
    assert made[0][0] == 700 and made[1][1] == made[0][1] + QPoint(28, 28)


def test_real_ocr():
    if not ocr_win.available():
        print("  (OCR が入っていないので飛ばす)")
        return
    from PIL import Image, ImageDraw, ImageFont
    font = Path(os.environ["WINDIR"]) / "Fonts" / "meiryo.ttc"
    if not font.exists():
        print("  (日本語のフォントが無いので飛ばす)")
        return
    # 画面なしの Qt は日本語を描けないので、試験用の絵は PIL で描く
    path = TMP / "ocr.png"
    image = Image.new("RGB", (800, 300), "#203040")
    ImageDraw.Draw(image).text((40, 100), "会議は 10:30 から", "white", ImageFont.truetype(str(font), 48))
    image.save(path)
    got = pp.read_text([path]).replace(" ", "")
    print("  OCR:", got)
    assert "10:30" in got


def main():
    failed = 0
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_")]
    for name, func in tests:
        try:
            func()
            print("ok", name)
        except Exception as e:  # noqa: BLE001
            failed += 1
            print(f"FAIL {name}: {type(e).__name__}: {e}")
    print(f"{len(tests) - failed}/{len(tests)} passed")
    return failed


if __name__ == "__main__":
    sys.exit(main())
