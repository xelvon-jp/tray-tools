# -*- coding: utf-8 -*-
"""手前の窓へ、文章を一度に貼り付ける（ptt.py 用）。

1文字ずつキーとして送ると、日本語入力がオンのときに IME を通り、変換の画面が出て、文字の順が崩れたり抜けたりする
（2026-12-24 に実際に起きた）。そこで、クリップボードに載せて Ctrl+V を送り、元の中身へ戻す。
- 元の中身を戻せない形式（Excel でコピーした直後など）のときは、クリップボードに触らない（"keep" を返す）。
- 載せる文章には「履歴に残さない」印を付ける（tray-tools や Windows の履歴に入らない）。
- 戻す前にほかの誰かがコピーしていたら、そちらを優先して戻さない。
"""
from __future__ import annotations

import ctypes

RESTORE_MS = 800          # 貼り付け先が読み終わるのを待つ時間
_MARKS = (("ExcludeClipboardContentFromMonitorProcessing", b"\0\0\0\0"),
          ("CanIncludeInClipboardHistory", b"\0\0\0\0"), ("CanUploadToCloudClipboard", b"\0\0\0\0"))


class Paster:
    def __init__(self, foreground):
        import dialogue_worker as dw
        self.dw, self.api, self.foreground = dw, dw.Win32(), foreground
        user32 = ctypes.WinDLL("user32")
        user32.RegisterClipboardFormatW.argtypes = [ctypes.c_wchar_p]
        self.marks = [(user32.RegisterClipboardFormatW(name), data) for name, data in _MARKS]
        self.sequence = user32.GetClipboardSequenceNumber
        self.saved = None          # (元の中身, 載せた直後の番号)

    def _put(self, items):
        """印を付けて載せる。"""
        have = {fmt for fmt, _ in items}
        items = list(items) + [m for m in self.marks if m[0] not in have]
        return self.api.clipboard_restore({"restorable": True, "items": items})

    def _ctrl_v(self):
        dw = self.dw
        keys = ((dw.VK_CONTROL, 0), (dw.VK_V, 0), (dw.VK_V, dw.KEYEVENTF_KEYUP), (dw.VK_CONTROL, dw.KEYEVENTF_KEYUP))
        arr = (dw._INPUT * len(keys))()
        for item, (vk, flags) in zip(arr, keys):
            item.type = dw.INPUT_KEYBOARD
            item.ki.wVk, item.ki.dwFlags = vk, flags
        return self.api.SendInput(len(arr), arr, ctypes.sizeof(dw._INPUT)) == len(arr)

    def paste(self, text, hwnd) -> str:
        """"ok" / "keep"（元の中身を戻せないので触らなかった）/ "moved"（窓が変わった）/ "error"。
        "ok" のあと、RESTORE_MS たったら restore() を呼ぶ。"""
        self.restore()
        before = self.api.clipboard_snapshot()
        if before["kind"] == "unavailable":
            return "error"
        if not before["restorable"]:
            return "keep"
        ok = self._put([(13, (text + "\0").encode("utf-16-le"))])
        self.saved = (before, self.sequence())
        if not ok:
            self.restore()
            return "error"
        if self.foreground() != hwnd:
            self.restore()
            return "moved"
        if not self._ctrl_v():
            self.restore()
            return "error"
        return "ok"

    def restore(self):
        if self.saved is None:
            return
        (before, number), self.saved = self.saved, None
        if self.sequence() != number:
            return
        if before["kind"] == "empty":
            self.api.clipboard_restore(before)
        else:
            self._put(before["items"])
