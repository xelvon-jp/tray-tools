# dictation_guard.py
# 「キーを押している間だけ録音する」音声入力(Claude アプリの右 Ctrl 長押しなど)が、
# 押したままなのに止まったら音で知らせる。
#
# Claude アプリの音声入力は約2分で自動的に止まるが、音の合図が無い。目をつぶって
# 長く話していると、止まった後の話が丸ごと失われる。
#
# 見るのは2つだけ:
#   - 決めたキーが今押されているか(GetAsyncKeyState でその1つだけを見る。
#     キー入力のフックは使わず、押した内容を記録もしない)
#   - 対象のアプリがマイクを使っているか(録音セッションの状態。音は受け取らない)
# どちらも「押している間」以外は、キーの確認だけで何もしない。
import sys
import time

from PySide6.QtCore import QObject, QTimer, Signal

import beep

POLL_IDLE_MS = 150
POLL_HELD_MS = 400
# キーを単発で押した(Ctrl+C など)だけのときに録音の有無を調べない長さ(秒)。
HOLD_MIN_SECONDS = 0.8
# 録音の切り替わりで一瞬途切れても、止まったとは言わない長さ(秒)。
STOP_CONFIRM_SECONDS = 0.8
REPEAT_SECONDS = 2.5
REPEAT_MAX = 24

KEYS = {"right ctrl": 0xA3, "right alt": 0xA5, "right shift": 0xA1}

DEFAULTS = {
    "enabled": False,
    "key": "right ctrl",
    "process": "claude.exe",
    "limit_seconds": 120,
    "warn_before_seconds": 15,
    "also_device": "",
}


def load_config(settings) -> dict:
    """settings の dictation_guard を整える。型や範囲が違う値は既定に戻す。"""
    raw = (settings or {}).get("dictation_guard")
    raw = raw if isinstance(raw, dict) else {}
    config = dict(DEFAULTS)
    config["enabled"] = raw.get("enabled") is True
    key = str(raw.get("key") or "").strip().lower()
    if key in KEYS:
        config["key"] = key
    process = str(raw.get("process") or "").strip().lower()
    if process:
        config["process"] = process
    config["also_device"] = str(raw.get("also_device") or "").strip()
    for name, low, high in (("limit_seconds", 10, 3600),
                            ("warn_before_seconds", 0, 600)):
        value = raw.get(name)
        if isinstance(value, (int, float)) and not isinstance(value, bool) \
                and low <= value <= high:
            config[name] = value
    return config


class GuardState:
    """押している間の様子から、鳴らす合図を決める(画面にも OS にも触らない)。"""

    def __init__(self, limit_seconds=120, warn_before_seconds=15):
        self.limit = float(limit_seconds)
        self.warn_before = float(warn_before_seconds)
        self.reset()

    def reset(self):
        self.record_from = None     # 録音が始まった時刻
        self.quiet_from = None      # 録音が途切れた時刻
        self.warned = False
        self.stopped = False
        self.last_alarm = None
        self.alarms = 0

    def step(self, now, held, capturing):
        """今の様子を渡すと、合図の種類を返す。無ければ None。

        "warn"    … もうすぐ上限
        "stopped" … 押したままなのに録音が止まった(離すまで繰り返す)"""
        if not held:
            self.reset()
            return None
        if self.stopped:
            if capturing:           # 録り直しが始まった
                self.reset()
                self.record_from = now
                return None
            return self._alarm(now)
        if self.record_from is None:
            if capturing:
                self.record_from = now
            return None             # 録音していない(別の用事でキーを押している)
        if capturing:
            self.quiet_from = None
            if (not self.warned and self.warn_before > 0
                    and now - self.record_from
                    >= self.limit - self.warn_before):
                self.warned = True
                return "warn"
            return None
        if self.quiet_from is None:
            self.quiet_from = now
        if now - self.quiet_from >= STOP_CONFIRM_SECONDS:
            self.stopped = True
            return self._alarm(now)
        return None

    def _alarm(self, now):
        if self.alarms >= REPEAT_MAX:
            return None
        if self.last_alarm is not None \
                and now - self.last_alarm < REPEAT_SECONDS:
            return None
        self.last_alarm = now
        self.alarms += 1
        return "stopped"


def is_capturing(process_name: str) -> bool:
    """そのアプリが、いまマイクを使っているか。確かめられなければ False。

    ポインタの型は QueryInterface で変える(mic_control.py の注意と同じ理由)。"""
    import comtypes
    import psutil
    from pycaw.api.audiopolicy import (IAudioSessionControl2,
                                       IAudioSessionManager2)
    from pycaw.utils import AudioUtilities

    capture, active = 1, 1
    wanted = process_name.lower()
    try:
        devices = AudioUtilities.GetDeviceEnumerator().EnumAudioEndpoints(
            capture, active)
        for i in range(devices.GetCount()):
            manager = devices.Item(i).Activate(
                IAudioSessionManager2._iid_, comtypes.CLSCTX_ALL,
                None).QueryInterface(IAudioSessionManager2)
            sessions = manager.GetSessionEnumerator()
            for j in range(sessions.GetCount()):
                control = sessions.GetSession(j).QueryInterface(
                    IAudioSessionControl2)
                if control.GetState() != active:
                    continue
                try:
                    name = psutil.Process(control.GetProcessId()).name()
                except psutil.Error:
                    continue
                if name.lower() == wanted:
                    return True
    except (OSError, comtypes.COMError):
        return False
    return False


def key_held(vk: int) -> bool:
    import hotkeys
    if hotkeys._GetAsyncKeyState is None:
        return False
    return bool(hotkeys._GetAsyncKeyState(vk) & 0x8000)


class DictationGuard(QObject):
    """メインスレッドのタイマーで様子を見て、音を鳴らす。"""

    alarm = Signal(str)

    def __init__(self, config, parent=None, *, held=None, capturing=None,
                 clock=time.monotonic, play=beep.play):
        super().__init__(parent)
        self._vk = KEYS[config["key"]]
        self._process = config["process"]
        self._held = held or (lambda: key_held(self._vk))
        self._capturing = capturing or (lambda: is_capturing(self._process))
        self._clock = clock
        self._play = play
        self._also_device = config.get("also_device") or ""
        self._state = GuardState(config["limit_seconds"],
                                 config["warn_before_seconds"])
        self._down_from = None
        self._timer = QTimer(self)
        self._timer.setInterval(POLL_IDLE_MS)
        self._timer.timeout.connect(self._tick)

    def start(self):
        self._timer.start()

    def stop(self):
        self._timer.stop()
        self._timer.setInterval(POLL_IDLE_MS)
        self._down_from = None
        self._state.reset()

    def active(self) -> bool:
        return self._timer.isActive()

    def _tick(self):
        # スロットから例外を出すと常駐ごと落ちるので、必ず受けて止める。
        try:
            self.check()
        except Exception as e:  # noqa: BLE001
            self.stop()
            print(f"[tray-tools] 音声入力の見張りを止めました: {e}",
                  file=sys.stderr)

    def check(self):
        now = self._clock()
        if not self._held():
            if self._down_from is not None:
                self._down_from = None
                self._state.reset()
                self._timer.setInterval(POLL_IDLE_MS)
            return
        if self._down_from is None:
            self._down_from = now
            return
        if now - self._down_from < HOLD_MIN_SECONDS:
            return
        if self._timer.interval() != POLL_HELD_MS:
            self._timer.setInterval(POLL_HELD_MS)
        event = self._state.step(now, True, self._capturing())
        if event is None:
            return
        kind = "ask" if event == "warn" else "error"
        self._play(kind)
        if self._also_device:
            beep.play_also_on(kind, self._also_device)
        self.alarm.emit(event)
