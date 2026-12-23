# -*- coding: utf-8 -*-
"""いま文字を入れられる場所にいるかを調べる（ptt.py 用）。

UI Automation は相手のアプリが固まると返ってこないことがあるので、別プロセスで調べる。comtypes の入った python
（AI対話モードのワーカーと同じもの）で動かし、標準入力の1行ごとに、結果を JSON 1行で返す。読むだけで、操作はしない。
"""
from __future__ import annotations

import json
import queue
import subprocess
import sys
import threading
import time
from pathlib import Path

EDIT, DATA_ITEM, PANE = 50004, 50029, 50033
# UI Automation では入力できるか分からないが、文字を受け取る窓（ターミナル・Word の本文・Excel のシート）
TEXT_CLASSES = {"termcontrol", "consolewindowclass", "_wwg", "excel7"}


def can_type(info: dict) -> bool:
    """調べた結果から、文字を送ってよいかを決める。はっきりしないときは False（付箋に出す）。"""
    if not info or info.get("password"):
        return False
    if str(info.get("class", "")).lower() in TEXT_CLASSES:
        return True
    kind, readonly = info.get("type"), info.get("readonly")     # readonly: True / False / None（分からない）
    if readonly is True:
        return False
    if info.get("caret"):                                       # 文字の縦棒が出ている（秀丸など）
        return True
    if kind == DATA_ITEM:
        return info.get("process") == "excel.exe"
    if kind == EDIT:
        return True
    return readonly is False and bool(info.get("text"))         # Web の書き込める欄など


# ---------------------------------------------------------------- 調べる側（別プロセス）
def _serve() -> None:
    import ctypes
    import os
    from ctypes import wintypes

    import comtypes
    import comtypes.client
    comtypes.client.GetModule("UIAutomationCore.dll")
    import comtypes.gen.UIAutomationClient as UIA

    class GUITHREADINFO(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("flags", wintypes.DWORD)] + [
            (n, wintypes.HWND) for n in ("active", "focus", "capture", "menu", "movesize", "caret")] + [
            ("rect", wintypes.RECT)]

    user32, kernel32 = ctypes.WinDLL("user32"), ctypes.WinDLL("kernel32")
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.c_void_p]
    user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.c_void_p]
    auto = comtypes.client.CreateObject(UIA.CUIAutomation, interface=UIA.IUIAutomation)

    def probe() -> dict:
        info: dict = {}
        hwnd = user32.GetForegroundWindow()
        pid = wintypes.DWORD()
        thread = user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        gui = GUITHREADINFO(cbSize=ctypes.sizeof(GUITHREADINFO))
        if user32.GetGUIThreadInfo(thread, ctypes.byref(gui)):
            info["caret"] = bool(gui.caret)
            name = ctypes.create_unicode_buffer(128)
            user32.GetClassNameW(gui.focus or hwnd, name, 128)
            info["class"] = name.value
        handle = kernel32.OpenProcess(0x1000, False, pid.value)
        if handle:
            size, path = wintypes.DWORD(1024), ctypes.create_unicode_buffer(1024)
            if kernel32.QueryFullProcessImageNameW(handle, 0, path, ctypes.byref(size)):
                info["process"] = os.path.basename(path.value).lower()
            kernel32.CloseHandle(handle)
        try:
            el = auto.GetFocusedElement()
            info["type"] = el.CurrentControlType
            info["password"] = bool(el.CurrentIsPassword)
            if str(el.CurrentClassName).lower() in TEXT_CLASSES:
                info["class"] = el.CurrentClassName
            pattern = el.GetCurrentPattern(UIA.UIA_ValuePatternId)
            if pattern:
                info["readonly"] = bool(pattern.QueryInterface(UIA.IUIAutomationValuePattern).CurrentIsReadOnly)
            info["text"] = bool(el.GetCurrentPattern(UIA.UIA_TextPatternId))
        except Exception as e:  # 調べられなかった分は「分からない」のまま
            info["error"] = type(e).__name__
        return info

    print("{}", flush=True)                                      # 準備ができた合図
    for _line in sys.stdin:
        print(json.dumps(probe()), flush=True)


# ---------------------------------------------------------------- 頼む側（ptt.py）
class FocusProbe:
    def __init__(self, python: str, timeout: float = 1.5):
        self.python, self.timeout = python, timeout
        self._proc = None
        self._out: queue.Queue = queue.Queue()

    def start(self) -> None:
        self.close()
        proc = subprocess.Popen([self.python, "-X", "utf8", str(Path(__file__).resolve())], stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, encoding="utf-8",
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        out: queue.Queue = queue.Queue()

        def read():
            for line in proc.stdout:
                out.put(line)
            out.put(None)

        threading.Thread(target=read, name="ptt-focus", daemon=True).start()
        self._proc, self._out = proc, out
        if out.get(timeout=15) is None:                          # 準備の合図
            raise RuntimeError("入力欄を調べる部品を起動できません")

    def ask(self) -> dict:
        """いまの様子。時間切れや失敗なら {}（次のために起動し直す）。"""
        for _ in range(2):
            try:
                if self._proc is None or self._proc.poll() is not None:
                    self.start()
                self._proc.stdin.write("?\n")
                self._proc.stdin.flush()
                line = self._out.get(timeout=self.timeout)
                if line:
                    return json.loads(line)
            except queue.Empty:                                  # 相手が固まっている。待たせない
                self.close()
                return {}
            except (OSError, ValueError, RuntimeError):
                pass
            self.close()
        return {}

    def typable(self, tries: int = 4, wait: float = 0.15) -> bool:
        """いま文字を入れられるか。Chrome 系のアプリは、最初の問い合わせでは中身を見せない（枠だけが返る）ことが
        あるので、そのときだけ少し待って聞き直す。"""
        for i in range(tries):
            info = self.ask()
            if can_type(info):
                return True
            if info.get("type") != PANE or not str(info.get("class", "")).startswith("Chrome_"):
                return False
            if i < tries - 1:
                time.sleep(wait)
        return False

    def close(self) -> None:
        proc, self._proc = self._proc, None
        if proc is not None:
            proc.kill()


if __name__ == "__main__":
    _serve()
