# mac_native.py
# Mac 用の常駐(rapture_mac.py)の部品。
# メニューバーのアイコン(左/右/中クリックで挙動を分ける)と、グローバルホットキー。
# Qt の QSystemTrayIcon は Mac で中クリックを区別できないため、NSStatusItem を直接使う。
# ホットキーは Carbon の RegisterEventHotKey (アクセシビリティ権限が要らない)。
import ctypes
import ctypes.util

import objc
from AppKit import (
    NSApp, NSApplicationActivationPolicyAccessory, NSEvent, NSImage, NSMenu,
    NSMenuItem, NSStatusBar, NSVariableStatusItemLength,
)
from Foundation import NSObject

# NSEventType
_LEFT_UP, _RIGHT_UP, _OTHER_UP = 2, 4, 26
_LEFT_DOWN, _RIGHT_DOWN, _OTHER_DOWN = 1, 3, 25
_MASK = (1 << _LEFT_DOWN) | (1 << _RIGHT_DOWN) | (1 << _OTHER_DOWN)


class _Target(NSObject):
    def initWithOwner_(self, owner):
        self = objc.super(_Target, self).init()
        self.owner = owner
        return self

    def clicked_(self, sender):
        ev = NSApp.currentEvent()
        t = ev.type() if ev else _LEFT_DOWN
        if t == _OTHER_DOWN:
            self.owner._on_middle()
        else:  # 左・右はどちらもメニュー
            self.owner._show_menu()

    def menuAction_(self, sender):
        cb = self.owner._actions.get(sender.tag())
        if cb:
            cb()


class StatusItem:
    """menu_items: [(タイトル, callback) | None(区切り)]"""

    def __init__(self, icon_path: str, menu_items, on_middle, tooltip="Rapture"):
        NSApp.setActivationPolicy_(NSApplicationActivationPolicyAccessory)  # Dock に出さない
        self._on_middle_cb = on_middle
        self._actions = {}
        self._target = _Target.alloc().initWithOwner_(self)

        self._menu = NSMenu.alloc().init()
        for i, item in enumerate(menu_items):
            if item is None:
                self._menu.addItem_(NSMenuItem.separatorItem())
                continue
            title, cb = item
            mi = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(title, "menuAction:", "")
            mi.setTarget_(self._target)
            mi.setTag_(i)
            self._actions[i] = cb
            self._menu.addItem_(mi)

        self._item = NSStatusBar.systemStatusBar().statusItemWithLength_(NSVariableStatusItemLength)
        img = NSImage.alloc().initWithContentsOfFile_(icon_path)
        if img is not None:
            img.setSize_((18, 18))
        button = self._item.button()
        if img is not None:
            button.setImage_(img)
        else:
            button.setTitle_("R")
        button.setToolTip_(tooltip)
        button.setTarget_(self._target)
        button.setAction_("clicked:")
        button.sendActionOn_(_MASK)
        # 中クリックは NSStatusBarButton の action に届かないことがあるので、
        # このプロセス内のマウスイベントを直接見る(自分のアイコン上のときだけ反応)。
        def _local(event):
            try:
                if event.window() is not None and event.window() == button.window():
                    self._on_middle_cb()
                    return None
            except Exception as e:  # noqa: BLE001
                print(f"[rapture] 中クリック処理でエラー: {e}")
            return event
        self._monitor = NSEvent.addLocalMonitorForEventsMatchingMask_handler_(1 << _OTHER_DOWN, _local)

    def _on_middle(self):
        self._on_middle_cb()

    def _show_menu(self):
        self._item.popUpStatusItemMenu_(self._menu)

    def activate(self):
        NSApp.activateIgnoringOtherApps_(True)


# ---------------------------------------------------------------
# グローバルホットキー (Carbon)
# ---------------------------------------------------------------
_carbon = ctypes.CDLL(ctypes.util.find_library("Carbon"))

_MODS = {"cmd": 0x0100, "shift": 0x0200, "alt": 0x0800, "option": 0x0800, "ctrl": 0x1000}
_KEYS = {  # ANSI キーコード
    "a": 0, "s": 1, "d": 2, "f": 3, "h": 4, "g": 5, "z": 6, "x": 7, "c": 8, "v": 9,
    "b": 11, "q": 12, "w": 13, "e": 14, "r": 15, "y": 16, "t": 17, "1": 18, "2": 19,
    "3": 20, "4": 21, "6": 22, "5": 23, "9": 25, "7": 26, "8": 28, "0": 29, "o": 31,
    "u": 32, "i": 34, "p": 35, "l": 37, "j": 38, "k": 40, "n": 45, "m": 46,
}


class _EventTypeSpec(ctypes.Structure):
    _fields_ = [("eventClass", ctypes.c_uint32), ("eventKind", ctypes.c_uint32)]


class _HotKeyID(ctypes.Structure):
    _fields_ = [("signature", ctypes.c_uint32), ("id", ctypes.c_uint32)]


_carbon.GetApplicationEventTarget.restype = ctypes.c_void_p
_carbon.GetApplicationEventTarget.argtypes = []
# 64bit ポインタが int に切り詰められて落ちるので、引数の型を明示する
_carbon.GetEventParameter.restype = ctypes.c_int32
_carbon.GetEventParameter.argtypes = [
    ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p,
    ctypes.c_ulong, ctypes.c_void_p, ctypes.c_void_p]
_carbon.InstallEventHandler.restype = ctypes.c_int32
_carbon.InstallEventHandler.argtypes = [
    ctypes.c_void_p, ctypes.c_void_p, ctypes.c_ulong, ctypes.c_void_p,
    ctypes.c_void_p, ctypes.c_void_p]
_carbon.RegisterEventHotKey.restype = ctypes.c_int32

_HANDLER = ctypes.CFUNCTYPE(ctypes.c_int32, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)
_callbacks = {}
_handler_ref = None  # GC 防止
_installed = False


def _fourcc(s: str) -> int:
    return int.from_bytes(s.encode(), "big")


def _install_handler():
    global _installed, _handler_ref
    if _installed:
        return

    def handler(next_handler, event, user_data):
        hk = _HotKeyID()
        _carbon.GetEventParameter(event, _fourcc("----"), _fourcc("hkid"), None,
                                  ctypes.sizeof(hk), None, ctypes.byref(hk))
        cb = _callbacks.get(hk.id)
        if cb:
            cb()
        return 0

    _handler_ref = _HANDLER(handler)
    spec = _EventTypeSpec(_fourcc("keyb"), 5)  # kEventHotKeyPressed
    _carbon.GetApplicationEventTarget.restype = ctypes.c_void_p
    _carbon.InstallEventHandler(ctypes.c_void_p(_carbon.GetApplicationEventTarget()),
                                _handler_ref, 1, ctypes.byref(spec), None, None)
    _installed = True


_next_id = 1
_refs = []


def register_hotkey(combo: str, callback) -> bool:
    """combo 例: 'ctrl+alt+r' / 'cmd+shift+s'。成功すれば True。"""
    global _next_id
    _install_handler()
    parts = [p.strip().lower() for p in combo.split("+")]
    key = _KEYS.get(parts[-1])
    mods = 0
    for m in parts[:-1]:
        mods |= _MODS[m]
    if key is None:
        return False
    hid = _next_id
    _next_id += 1
    _callbacks[hid] = callback
    ref = ctypes.c_void_p()
    _carbon.GetApplicationEventTarget.restype = ctypes.c_void_p
    status = _carbon.RegisterEventHotKey(
        key, mods, _HotKeyID(_fourcc("rapt"), hid),
        ctypes.c_void_p(_carbon.GetApplicationEventTarget()), 0, ctypes.byref(ref))
    _refs.append(ref)
    return status == 0
