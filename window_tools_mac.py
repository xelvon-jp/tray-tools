# window_tools_mac.py
# window_tools.py のうち、範囲選択(capture_overlay)が使う口の Mac 版。
# 矩形は (left, top, right, bottom)、right/bottom は排他。単位はポイントで、Qt の論理座標と同じ。
import os

from Quartz import (
    CGWindowListCopyWindowInfo,
    kCGNullWindowID,
    kCGWindowListExcludeDesktopElements,
    kCGWindowListOptionOnScreenOnly,
)

MIN_WINDOW_EDGE = 40
# 0 = ふつうの窓、3 = 最前面に固定した窓(付箋など)。Dock・メニューバー・通知は対象にしない。
_LAYERS = (0, 3)


def list_windows(exclude_hwnd=None) -> list:
    """見えている窓を前面から順に (番号, タイトル, 矩形) で返す。自分のプロセスの窓は除く。"""
    info = CGWindowListCopyWindowInfo(
        kCGWindowListOptionOnScreenOnly | kCGWindowListExcludeDesktopElements, kCGNullWindowID)
    windows = []
    for w in info or ():
        if w.get("kCGWindowLayer") not in _LAYERS or w.get("kCGWindowOwnerPID") == os.getpid():
            continue
        if not w.get("kCGWindowAlpha", 1):
            continue  # 透明な窓(付箋の待機役など)
        b = w.get("kCGWindowBounds") or {}
        left, top = int(b.get("X", 0)), int(b.get("Y", 0))
        width, height = int(b.get("Width", 0)), int(b.get("Height", 0))
        if width < MIN_WINDOW_EDGE or height < MIN_WINDOW_EDGE:
            continue
        title = str(w.get("kCGWindowName") or w.get("kCGWindowOwnerName") or "")
        windows.append((int(w["kCGWindowNumber"]), title, (left, top, left + width, top + height)))
    return windows
