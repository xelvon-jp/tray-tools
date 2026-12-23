"""iPhone から届いた画像を PC の画面右下に小さな窓で見せる（別プロセスで起動）。

サムネイルを押して選び、「付箋にする」（Rapture の付箋として画面に出す）か
「文字を読み取る」（Windows 標準の OCR。結果は text_popup の窓に出る）を選べる。
キーボードの入力先は奪わない。マウスを乗せていなければ、しばらくすると自分で閉じる。

    python -m landrop.photo_popup '{"paths": ["C:\\\\...\\\\a.jpg"]}'
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from pathlib import Path
from typing import Callable

from .config import PROJECT_ROOT

SHOWN_MAX = 12        # 並べる枚数
SELECT_ALL_MAX = 4    # この枚数までは、最初から全部選んでおく
CLOSE_MS = 30_000


def open_popup(paths: list[Path], launcher: Callable[[list[str]], object] | None = None) -> None:
    """常駐側から呼ぶ。待たずに戻る。"""
    payload = json.dumps({"paths": [str(Path(p).resolve()) for p in paths]}, ensure_ascii=False)
    cmd = [sys.executable, "-m", "landrop.photo_popup", payload]
    if launcher:
        launcher(cmd)
        return
    subprocess.Popen(
        cmd, cwd=PROJECT_ROOT, creationflags=subprocess.CREATE_NO_WINDOW,
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True,
    )


def read_image(path, max_side: int = 0):
    """画像を、撮った向きに直して読む。max_side があれば、長辺をそこまで縮める。"""
    from PySide6.QtCore import QSize, Qt
    from PySide6.QtGui import QImageReader

    reader = QImageReader(str(path))
    reader.setAutoTransform(True)
    size = reader.size()
    if max_side and size.isValid() and max(size.width(), size.height()) > max_side:
        reader.setScaledSize(size.scaled(QSize(max_side, max_side), Qt.AspectRatioMode.KeepAspectRatio))
    return reader.read()


def ocr_png(image) -> bytes:
    """OCR が読みやすい大きさ・明るさにした PNG。"""
    from PySide6.QtCore import QBuffer, QIODevice, Qt
    from PySide6.QtGui import QImage

    import ocr_win

    image = image.convertToFormat(QImage.Format.Format_RGB32)
    thumb = image.scaled(8, 8, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation)
    mean = sum(thumb.pixelColor(x, y).lightness() for x in range(8) for y in range(8)) / 64
    if ocr_win.needs_invert(mean):
        image.invertPixels()
    scale = ocr_win.ocr_scale(image.width(), image.height())
    if scale != 1.0:
        image = image.scaled(round(image.width() * scale), round(image.height() * scale),
                             Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
    buffer = QBuffer()
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    image.save(buffer, "PNG")
    return bytes(buffer.data())


def read_text(paths) -> str:
    """画像の文字を読む。複数枚なら、ファイル名の見出しを付けてつなぐ。"""
    import ocr_win

    texts = []
    for path in paths:
        text = ocr_win.recognize_png(ocr_png(read_image(path))).strip()
        if text:
            texts.append(f"[{Path(path).name}]\n{text}" if len(paths) > 1 else text)
    return "\n\n".join(texts)


def make_stickies(paths, center, max_side: int) -> int:
    """画像を付箋として出す。写真は画面より大きいので、収まる大きさに縮める。"""
    from PySide6.QtCore import QPoint

    import capture_process
    from settings import SETTINGS_PATH

    count = 0
    for path in paths:
        image = read_image(path, max_side)
        if image.isNull():
            continue
        corner = center - QPoint(image.width() // 2, image.height() // 2) + QPoint(28, 28) * count
        capture_process.spawn(image, corner, SETTINGS_PATH)
        count += 1
    return count


def build(paths, stick=make_stickies, read=read_text, show_text=None):
    """窓を作って返す（まだ出さない）。stick / read / show_text はテストで差し替える。"""
    from PySide6.QtCore import QObject, QSize, Qt, QTimer, Signal
    from PySide6.QtGui import QCursor, QGuiApplication, QIcon, QPixmap
    from PySide6.QtWidgets import QGridLayout, QHBoxLayout, QLabel, QPushButton, QToolButton, QVBoxLayout, QWidget

    import ocr_win

    if show_text is None:
        from .text_popup import open_popup as show_text

    class Bridge(QObject):
        done = Signal(str, str)     # 読めた文字, エラー

    class Popup(QWidget):
        def __init__(self) -> None:
            super().__init__(None, Qt.WindowType.Tool | Qt.WindowType.WindowStaysOnTopHint)
            self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
            self.setWindowTitle("LAN Drop：写真を受信")
            self.bridge = Bridge()
            self.bridge.done.connect(self._read_done)
            self.tiles: list[tuple[QToolButton, Path]] = []
            outer = QVBoxLayout(self)
            more = f"（{SHOWN_MAX} 枚まで表示）" if len(paths) > SHOWN_MAX else ""
            outer.addWidget(QLabel(f"iPhone から {len(paths)} 枚届きました{more}"))
            grid = QGridLayout()
            outer.addLayout(grid)
            for i, path in enumerate(paths[:SHOWN_MAX]):
                tile = QToolButton()
                tile.setCheckable(True)
                tile.setChecked(len(paths) <= SELECT_ALL_MAX)
                tile.setIcon(QIcon(QPixmap.fromImage(read_image(path, 192))))
                tile.setIconSize(QSize(96, 96))
                tile.setToolTip(Path(path).name)
                tile.setStyleSheet("QToolButton{border:3px solid transparent;border-radius:6px}"
                                   "QToolButton:checked{border-color:#1f6feb}")
                tile.toggled.connect(self._refresh)
                grid.addWidget(tile, i // 4, i % 4)
                self.tiles.append((tile, Path(path)))
            self.status = QLabel()
            outer.addWidget(self.status)
            row = QHBoxLayout()
            outer.addLayout(row)
            self.stick_button = self._button(row, "付箋にする", self._stick)
            self.read_button = self._button(row, "文字を読み取る", self._read)
            self.read_button.setVisible(ocr_win.available())
            self._button(row, "フォルダを開く", self._open_folder)
            self._button(row, "閉じる", self.close)
            self.busy = False
            self._refresh()
            self.timer = QTimer(self, singleShot=True)
            self.timer.timeout.connect(self._timeout)
            self.timer.start(CLOSE_MS)

        def _button(self, row, label, slot):
            button = QPushButton(label)
            button.clicked.connect(lambda: slot())
            row.addWidget(button)
            return button

        def selected(self) -> list[Path]:
            return [path for tile, path in self.tiles if tile.isChecked()]

        def _refresh(self) -> None:
            count = len(self.selected())
            for button in (self.stick_button, self.read_button):
                button.setEnabled(count > 0 and not self.busy)
            self.status.setText(f"{count} 枚を選択中" if count else "写真を押して選んでください")

        def _timeout(self) -> None:
            if self.busy or self.underMouse():
                self.timer.start(CLOSE_MS // 3)
            else:
                self.close()

        def _stick(self) -> None:
            area = self.screen().availableGeometry()
            try:
                stick(self.selected(), area.center(), int(min(area.width(), area.height()) * 0.7))
            except Exception as e:  # noqa: BLE001  スロットから例外を出すと、理由が見えないまま落ちる
                self.status.setText(f"付箋にできませんでした: {e}")
                return
            self.close()

        def _read(self) -> None:
            chosen = self.selected()
            self.busy = True
            self._refresh()
            self.status.setText("読み取っています…")

            def work() -> None:
                try:
                    self.bridge.done.emit(read(chosen), "")
                except Exception as e:  # noqa: BLE001
                    self.bridge.done.emit("", str(e) or type(e).__name__)

            threading.Thread(target=work, daemon=True).start()

        def _read_done(self, text: str, error: str) -> None:
            self.busy = False
            self._refresh()
            if error or not text:
                self.status.setText(f"読み取れませんでした: {error}" if error else "文字が見つかりませんでした")
                return
            show_text(text)
            self.close()

        def _open_folder(self) -> None:
            os.startfile(self.tiles[-1][1].parent)
            self.close()

        def place(self) -> None:
            """カーソルのある画面の右下へ。"""
            screen = QGuiApplication.screenAt(QCursor.pos()) or QGuiApplication.primaryScreen()
            area = screen.availableGeometry()
            size = self.sizeHint()
            self.move(area.right() - size.width() - 24, area.bottom() - size.height() - 48)

    return Popup()


def main(argv: list[str]) -> int:
    from PySide6.QtWidgets import QApplication

    paths = [Path(p) for p in json.loads(argv[1])["paths"] if Path(p).exists()]
    if not paths:
        return 0
    app = QApplication(argv[:1])
    popup = build(paths)
    popup.place()
    popup.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main(sys.argv))
