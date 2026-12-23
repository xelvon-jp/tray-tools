# eddy_launch.py
# タスクバーに固定した EDDy のボタンから呼ばれる起動係。
#
#   pythonw eddy_launch.py
#
# EDDy の窓は独立したプロセスではなく、tray-tools 本体・あっふ・スクリプトランナーの
# どれかの中で開く。そのため「開いているか」はプロセスやミューテックスでは分からない。
# 窓に付けたアプリID(editor/window.py の TASKBAR_APP_ID)で探す。
#
#   - 開いていれば、いちばん手前にある EDDy を前に出す(最小化されていれば戻す)
#   - 無ければ、本体に「EDDy を開いて」と頼む(本体が居なければ起こしてから頼む)
#
# クリックのたびに起きるので、Qt は読み込まない(読むだけで1秒近くかかる)。
import ctypes
import sys
from ctypes import wintypes

# editor/window.py の TASKBAR_APP_ID と同じ値。あちらを import すると Qt ごと読み込むので
# 書き写してある(ずれたら tests/test_eddy_launch.py が落ちる)。
APP_ID = "traytools.eddy"
SW_RESTORE = 9


def find_windows() -> list:
    """開いている EDDy の窓を、手前から順に返す。"""
    import filer_shell

    ctypes.WinDLL("ole32").CoInitialize(None)
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    found = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def each(hwnd, _param):
        if user32.IsWindowVisible(hwnd) and filer_shell.window_app_id(hwnd) == APP_ID:
            found.append(hwnd)
        return True

    user32.EnumWindows.argtypes = [type(each), wintypes.LPARAM]
    user32.EnumWindows(each, 0)
    return found


def bring_to_front(hwnd) -> bool:
    """窓を前に出す。人のクリックで起こされたプロセスなので、前面を取る権利がある。"""
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    for func in (user32.IsIconic, user32.SetForegroundWindow):
        func.argtypes = [wintypes.HWND]
        func.restype = wintypes.BOOL
    user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, SW_RESTORE)
    return bool(user32.SetForegroundWindow(hwnd))


def main() -> int:
    windows = find_windows()
    if windows:
        bring_to_front(windows[0])
        return 0
    import traytools_send
    return traytools_send.send("eddy", [])


if __name__ == "__main__":
    sys.exit(main())
