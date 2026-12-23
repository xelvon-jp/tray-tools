"""タスクバーに固定した EDDy(eddy_launch.py)。画面には何も出さない。"""
import struct
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import eddy_launch  # noqa: E402
import traytools_send  # noqa: E402


class LaunchTest(unittest.TestCase):
    def run_main(self, windows):
        with mock.patch.object(eddy_launch, "find_windows", return_value=windows), \
                mock.patch.object(eddy_launch, "bring_to_front") as front, \
                mock.patch.object(traytools_send, "send", return_value=0) as send:
            self.assertEqual(eddy_launch.main(), 0)
        return front, send

    def test_open_window_is_brought_to_front(self):
        front, send = self.run_main([11, 22])
        front.assert_called_once_with(11)      # いちばん手前の窓
        send.assert_not_called()

    def test_without_window_the_resident_is_asked(self):
        front, send = self.run_main([])
        front.assert_not_called()
        send.assert_called_once_with("eddy", [])

    def test_resident_knows_the_command_and_may_take_foreground(self):
        self.assertIn("eddy", traytools_send.FOREGROUND_COMMANDS)
        self.assertIn('"eddy": ', (ROOT / "main.py").read_text(encoding="utf-8"))


@unittest.skipUnless(sys.platform == "win32", "Windows のみ")
class IdentityTest(unittest.TestCase):
    def test_window_carries_what_the_pin_needs(self):
        from PySide6.QtWidgets import QApplication, QWidget

        import filer_shell
        from editor import editor_icon
        from editor import window as windowmod

        self.assertEqual(eddy_launch.APP_ID, windowmod.TASKBAR_APP_ID)
        app = QApplication.instance() or QApplication([])
        widget = QWidget()                     # 表示しない
        hwnd = int(widget.winId())
        self.assertEqual(filer_shell.window_app_id(hwnd), "")
        windowmod.EditorWindow._apply_taskbar_identity(widget)
        self.assertEqual(filer_shell.window_app_id(hwnd), windowmod.TASKBAR_APP_ID)
        command = filer_shell._window_property(hwnd, filer_shell._PID_RELAUNCH_COMMAND)
        self.assertIn("eddy_launch.py", command)
        icon = filer_shell._window_property(hwnd, filer_shell._PID_RELAUNCH_ICON)
        path = Path(icon.rsplit(",", 1)[0])
        self.assertEqual(path.name, "eddy.ico")
        self.assertEqual(struct.unpack("<HHH", path.read_bytes()[:6]),
                         (0, 1, len(editor_icon.ICO_SIZES)))
        widget.deleteLater()
        app.processEvents()


if __name__ == "__main__":
    unittest.main()
