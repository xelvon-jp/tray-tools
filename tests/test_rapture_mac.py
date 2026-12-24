# test_rapture_mac.py
# Rapture の Mac 用の差し替え(pipe_mac / capture_mac / window_tools_mac / ocr_mac)のテスト。
# Mac でだけ動く。Windows では何もせず終わる。
import os
import sys
from pathlib import Path

if sys.platform != "darwin":
    print("Mac 専用のテストなので省略")
    sys.exit(0)

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PySide6.QtCore import QBuffer, QEvent, QIODevice, QPoint, QPointF, QRect, Qt  # noqa: E402
from PySide6.QtGui import QFont, QImage, QKeyEvent, QPainter, QWheelEvent  # noqa: E402
from PySide6.QtNetwork import QLocalServer  # noqa: E402
from PySide6.QtWidgets import QApplication, QWidget  # noqa: E402

import capture_grab  # noqa: E402
import capture_mac  # noqa: E402
import capture_process  # noqa: E402
import ocr_win  # noqa: E402
import pipe_mac  # noqa: E402

app = QApplication([])
capture_mac.setup_app(app)


def test_pipe_list_and_write():
    name = capture_process.pipe_basename(1, os.getpid())
    QLocalServer.removeServer(name)
    server = QLocalServer()
    assert server.listen(name)
    assert name in capture_process.list_sticky_pipes()
    assert name not in capture_process.list_warm_pipes()
    capture_process.send(name, "ping", ["あ"])
    assert server.waitForNewConnection(1000)
    assert capture_process._read_command(server.nextPendingConnection()) == ("ping", ["あ"])
    server.close()
    assert name not in capture_process.list_sticky_pipes()


def test_dead_sticky_is_dropped():
    name = capture_process.pipe_basename(1, 99999999)  # 居ない pid
    Path(pipe_mac.path_of(name)).touch()
    assert name not in capture_process.list_sticky_pipes()
    assert not os.path.exists(pipe_mac.path_of(name))
    try:
        capture_process.send(name, "ping")
    except FileNotFoundError:
        return
    raise AssertionError("FileNotFoundError にならない")


def test_bounds_are_logical():
    assert capture_grab.device_bounds_to_logical((10, 20, 110, 70)) == QRect(10, 20, 100, 50)


class _Probe(QWidget):
    def __init__(self):
        super().__init__()
        self.seen = []

    def keyPressEvent(self, event):
        self.seen.append((event.key(), event.modifiers()))

    def wheelEvent(self, event):
        self.seen.append((event.angleDelta().y(), event.modifiers()))


def test_control_key_is_ctrl():
    w = _Probe()
    app.sendEvent(w, QKeyEvent(QEvent.KeyPress, Qt.Key_S, Qt.MetaModifier, ""))
    app.sendEvent(w, QKeyEvent(QEvent.KeyPress, Qt.Key_Meta, Qt.NoModifier, ""))
    assert w.seen == [(Qt.Key_S, Qt.ControlModifier), (Qt.Key_Control, Qt.NoModifier)]


def test_trackpad_wheel_becomes_notches():
    w = _Probe()
    for _ in range(25):  # 10 × 25 = 250 → 2目盛り
        app.sendEvent(w, QWheelEvent(QPointF(1, 1), QPointF(1, 1), QPoint(0, 5), QPoint(0, 10),
                                     Qt.NoButton, Qt.MetaModifier, Qt.ScrollUpdate, False))
    assert w.seen == [(120, Qt.ControlModifier)] * 2, w.seen


def test_ocr_reads_text():
    if not ocr_win.available():
        return
    image = QImage(700, 200, QImage.Format_RGB32)
    image.fill(Qt.white)
    painter = QPainter(image)
    painter.setFont(QFont("Hiragino Sans", 32))
    painter.drawText(20, 70, "東京タワー")
    painter.drawText(20, 150, "Hello 123")
    painter.end()
    buffer = QBuffer()
    buffer.open(QIODevice.WriteOnly)
    image.save(buffer, "PNG")
    text = ocr_win.recognize_png(bytes(buffer.data()))
    assert "東京タワー" in text and "Hello 123" in text, text


if __name__ == "__main__":
    failed = 0
    tests = [(n, f) for n, f in list(globals().items()) if n.startswith("test_")]
    for n, f in tests:
        try:
            f()
        except Exception as e:  # noqa: BLE001
            failed += 1
            print(f"FAIL {n}: {type(e).__name__}: {e}")
    print(f"{len(tests) - failed}/{len(tests)} passed")
    sys.stdout.flush()
    os._exit(1 if failed else 0)
