# -*- coding: utf-8 -*-
"""押している間だけ音声入力（試作）。

右 Shift を押している間だけ録音し、画面の下の細い帯に、話した内容を区切りごとに出す。離すと、残りを仕上げて
カーソルの所へ文字を入れる。文字を入れられる場所が無ければ、付箋に出す。もう一度起動すると終わる（トレイアイコンは増やさない）。

    pythonw ptt.py            始める／動いていれば終わる
    python  ptt.py --wav x.wav [--from 秒] [--sec 秒]   録音で試す（マイクもキーも使わない）

- キーは押されているかを見るだけ。横取り（suppress）もフックもしないので、キーが固まることはない。
  使うキーは settings.json の ptt_key（"right shift" / "right ctrl" / "right alt"）。
- 押している間にほかのキーやマウスのボタンを押したら、ショートカットとみなして取りやめる。
- 文字は一度に貼り付け、クリップボードは元の中身に戻す（ptt_paste.py）。離したあとに手前の窓が変わったときや、入力欄にいると分からないとき
  （ptt_focus.py）は送らず、付箋に出す。文字キーで操作する窓に送ると、誤操作になるため。
- 録音はメモリの上だけで、ファイルにも履歴にも残さない。
"""
from __future__ import annotations

import ctypes
import os
import queue
import re
import sys
import threading
import time
from ctypes import wintypes
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

KEYS = {"right shift": (0xA1, 0x10, "右 Shift"), "right ctrl": (0xA3, 0x11, "右 Ctrl"),
        "right alt": (0xA5, 0x12, "右 Alt")}       # (右のキー, 左右共通のキー, 表示名)
SERVER = "kabeuchi_stt_ptt"
ENGINE_FILE = Path(__file__).resolve().with_name("ptt_engine.txt")   # 動いている認識の名前（tray-tools のメニューが読む）
HOLD_SEC = 0.3           # これより短い押下では何もしない
TAIL_SEC = 0.25          # 離したあとも、語尾が切れないように録る長さ
WAVE_BARS = 32           # 帯の左に出す波の本数（幅は変わらないので、文字の場所を取らない）
MAX_SEC = 300            # 押しっぱなしの上限


# ---------------------------------------------------------------- 判定と文章（Windows・Qt に依存しない）
class HoldKey:
    """キーの状態から start / stop / cancel を決める。"""

    def __init__(self, hold_sec=HOLD_SEC, max_sec=MAX_SEC):
        self.hold_sec, self.max_sec = hold_sec, max_sec
        self.since = None        # 押し始めの時刻
        self.active = False      # start を出したか
        self.dead = False        # この押下はもう使わない（離すまで）
        self.base = frozenset()

    def tick(self, down, others, now, blocked=lambda: False):
        """others は、ほかに押されているキーの集合。戻り値は出来事か None。"""
        if not down:
            was, self.since, self.active, self.dead = self.active, None, False, False
            return "stop" if was else None
        if self.since is None:
            self.since, self.base = now, frozenset(others)
        if self.dead:
            return None
        # 押し始めから押されたままのものは数えない（IME のキーは押されたままに見えることがある）
        if set(others) - self.base:
            was, self.active, self.dead = self.active, False, True
            return "cancel" if was else None
        if self.active:
            if now - self.since >= self.max_sec:
                self.active, self.dead = False, True
                return "stop"
            return None
        if now - self.since >= self.hold_sec:
            if blocked():
                self.dead = True
                return None
            self.active = True
            return "start"
        return None


def join_parts(parts):
    """区切りごとの認識結果をつなぐ。句読点なしで切れた所には「、」を入れる。"""
    out = ""
    for part in parts:
        part = " ".join(part.split())
        part = re.sub(r"(?<=[^\x00-\x7f]) | (?=[^\x00-\x7f])", "", part)      # 日本語の前後の空白は要らない（英単語どうしの間は残す）
        if part:
            if out and out[-1] not in "。、？！?!,.…」』）)":
                out += "、"
            out += part
    return out


class Take:
    """1回分の録音。feed() に音を入れると、区切りごとに認識して on_text(ここまでの文章, 仮の文字) を呼ぶ。

    quick（音 → 文字）があれば、話している途中も速いモデルで仮の文字を出す。仮の文字は表示だけで、入力には使わない。"""

    def __init__(self, recognize, fix, on_text, loud_dbfs=None, quick=None):
        from dialogue_segmenter import UtteranceSegmenter
        self._recognize, self._fix, self._on_text = recognize, fix, on_text
        self._q = queue.Queue()
        self._seg = UtteranceSegmenter(gap_sec=0.6, max_utt_sec=8.0, min_voiced_sec=0.2, min_loud_sec=0.1,
                                       loud_dbfs=loud_dbfs, on_utterance=self._q.put)
        self.parts = []
        self.guess = {}          # 区切りの開始秒 → 仮の文字（正しい文字が出たら消す）
        self.closing = False
        self._done = set()
        self.error = ""
        self.cancelled = False
        self._thread = threading.Thread(target=self._work, name="ptt-recognize", daemon=True)
        self._thread.start()
        if quick is not None:
            threading.Thread(target=self._guess, args=(quick,), name="ptt-quick", daemon=True).start()

    def _tell(self):
        self._on_text(join_parts(self.parts), "".join(t for _, t in sorted(self.guess.items())))

    def _guess(self, quick):
        """話している途中の音を、できるだけ続けて認識し直す。"""
        from dialogue_text import is_noise_text
        last = 0
        while not (self.closing or self.cancelled):
            now = self._seg.current_audio(max_silence_sec=0.3)
            if now is None or len(now[2]) < 8000 or now[1] == last:
                time.sleep(0.05)
                continue
            start, last = now[0], now[1]
            try:
                text = self._fix(quick(now[2]))
            except Exception:
                return                                   # 仮の文字は無くても困らない
            if text and not is_noise_text(text) and start not in self._done and not self.closing:
                self.guess[start] = text
                if start in self._done:                       # 入れ違いで正しい文字が出ていたら、残さない
                    self.guess.pop(start, None)
                self._tell()

    def feed(self, x):
        self._seg.feed(x)

    def cancel(self):
        self.cancelled = True
        self._q.put(None)

    def finish(self):
        """残りも認識して、全文を返す（終わるまで待つ）。"""
        self.closing = True
        self._seg.flush()
        self._q.put(None)
        self._thread.join()
        return join_parts(self.parts)

    def _work(self):
        from dialogue_text import collapse_repeats, is_noise_text
        while True:
            item = self._q.get()
            if item is None or self.cancelled:
                return
            try:
                text = self._recognize(item.audio, join_parts(self.parts))
                text = self._fix(collapse_repeats(text)[0])
            except Exception as e:
                self.error = f"{type(e).__name__}: {e}"
                text = ""
            self._done.add(item.start_sec)
            self.guess.pop(item.start_sec, None)
            if text and not is_noise_text(text) and not self.cancelled:
                self.parts.append(text)
            if not self.cancelled:
                self._tell()


def note_engine(name):
    """今の認識の名前を書く。空なら消す（準備中・終了）。表示のためだけなので、書けなくても続ける。"""
    try:
        if name:
            ENGINE_FILE.write_text(name, encoding="utf-8")
        else:
            ENGINE_FILE.unlink(missing_ok=True)
    except OSError:
        pass


def make_engine(settings):
    """（認識する関数, 置換辞書をかける関数, 仮の文字を出す速い関数か None, 認識の名前）。モデルはここで読み込む。

    settings の ptt_engine: "auto"（Parakeet があれば、Whisper と照らし合わせる。無ければ Whisper だけ）／
    "parakeet"（Parakeet だけ。速いが、まれに文を落とす）／"whisper"（Whisper だけ）。"""
    import numpy as np

    from replacements import Replacer, load_pairs
    from settings import resolve_dir
    choice = str(settings.get("ptt_engine", "auto")).lower()
    fix = Replacer(load_pairs()).apply
    silence = np.zeros(16000, dtype=np.int16)
    quick = None
    if choice != "whisper":
        import ptt_parakeet
        quick = ptt_parakeet.load(resolve_dir(settings.get("model_dir", "models")))
    if quick is not None:
        quick(silence)
        if choice == "parakeet":
            return (lambda audio, _context: quick(audio)), fix, quick, "Parakeet"
    from dialogue_session import make_whisper_recognizer
    from settings import dialogue_config
    whisper = f"Whisper {dialogue_config(settings).get('model') or 'small'}"
    careful = make_whisper_recognizer(settings)
    careful(silence, "")
    if quick is None:
        return careful, fix, make_quick(settings), whisper

    def both(audio, context):
        got = []

        def run():
            try:
                got.append(careful(audio, context))
            except Exception:
                pass                                  # 照らし合わせられなくても、Parakeet の結果は使える

        thread = threading.Thread(target=run, name="ptt-careful", daemon=True)
        thread.start()
        text = quick(audio)
        thread.join()
        return ptt_parakeet.reconcile(text, got[0] if got else "")

    return both, fix, quick, f"Parakeet＋{whisper}"


def make_quick(settings, name="base"):
    """仮の文字を出すための速いモデル。無ければ None（取りに行かない）。"""
    import numpy as np

    from model_cache import find_local_model
    from settings import resolve_dir
    from transcriber import load_model
    if find_local_model(name, resolve_dir(settings.get("model_dir", "models"))) is None:
        return None
    model = load_model(name, settings, cpu_threads=3, log=lambda _m: None)

    def quick(audio):
        segments, _info = model.transcribe(
            audio.astype(np.float32) / 32768.0, language=settings.get("language", "ja"), beam_size=1,
            temperature=0.0, without_timestamps=True, condition_on_previous_text=False,
            max_new_tokens=max(16, int(len(audio) / 16000 * 8) + 8))
        return "".join(s.text for s in segments).strip()

    quick(np.zeros(16000, dtype=np.int16))
    return quick


# ---------------------------------------------------------------- Windows
class Win:
    def __init__(self):
        self.u = ctypes.WinDLL("user32", use_last_error=True)
        self.u.GetForegroundWindow.restype = wintypes.HWND
        self.u.GetAsyncKeyState.restype = ctypes.c_short
        self.u.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]

    def down(self, vk):
        return bool(self.u.GetAsyncKeyState(vk) & 0x8000)

    def others(self, own):
        """own（使っているキー）のほかに押されているキー。0xF0 以降は IME の切り替えなど（押されたままに見える）。"""
        return {vk for vk in range(1, 0xF0) if vk not in own and self.down(vk)}

    def is_own_window(self, hwnd):
        pid = wintypes.DWORD()
        self.u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        return pid.value == os.getpid()

    def filter_keys_shortcut(self):
        """「右 Shift を8秒押すとフィルターキー」が有効か（読むだけ。設定は変えない）。"""
        info = (wintypes.DWORD * 6)(24)
        return bool(self.u.SystemParametersInfoW(0x32, 24, info, 0) and info[1] & 0x4)

    def foreground(self):
        return self.u.GetForegroundWindow() or 0


# ---------------------------------------------------------------- 画面
def make_bar():
    from collections import deque

    from PySide6.QtCore import QRectF, Qt, QTimer
    from PySide6.QtGui import QColor, QCursor, QFont, QGuiApplication, QPainter
    from PySide6.QtWidgets import QWidget

    class Bar(QWidget):
        """画面の下の細い帯。フォーカスは取らない。"""

        def __init__(self):
            super().__init__(None, Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint
                             | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.WindowDoesNotAcceptFocus)
            self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
            self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
            self.setFont(QFont("Yu Gothic UI", 12))
            self.state, self.text, self.guess = "", "", ""
            self.wave = deque([0.0] * WAVE_BARS, maxlen=WAVE_BARS)
            self._hide = QTimer(self, singleShot=True)
            self._hide.timeout.connect(self.hide)

        def present(self, state, text="", hide_ms=0, guess=""):
            if state == "準備中":
                self.wave.extend([0.0] * WAVE_BARS)
            self.state, self.text, self.guess = state, text, guess
            self._hide.stop()
            if not self.isVisible():
                screen = QGuiApplication.screenAt(QCursor.pos()) or QGuiApplication.primaryScreen()
                area = screen.availableGeometry()
                width = min(900, area.width() - 80)
                self.setGeometry(area.center().x() - width // 2, area.bottom() - 62, width, 46)
                self.show()
            self.update()
            if hide_ms:
                self._hide.start(hide_ms)

        def set_level(self, level):
            """いまの音の大きさ（0〜1）。左の波が、右端から流れていく。"""
            self.wave.append(level)
            self.update()

        def paintEvent(self, _event):  # noqa: N802
            p = QPainter(self)
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(28, 30, 38, 240))
            p.drawRoundedRect(QRectF(self.rect()), 12, 12)
            live = self.state == "録音中"
            p.setBrush(QColor("#ff5a5a" if live else "#8a93a8"))
            p.drawEllipse(QRectF(16, 18, 10, 10))
            fm = p.fontMetrics()
            left = 36
            if live:
                for level in self.wave:
                    # 小さい声でも動きが見えるように、-50dB 前後から上を広げて見せる
                    height = 3 + 27 * max(0.0, min(1.0, (level - 0.2) / 0.55))
                    p.setBrush(QColor("#6fd3a0" if height > 6 else "#566074"))
                    p.drawRoundedRect(QRectF(left, 23 - height / 2, 2.4, height), 1.2, 1.2)
                    left += 4
            else:
                p.setPen(QColor("#aab2c5"))
                p.drawText(left, 0, 400, 46, int(Qt.AlignmentFlag.AlignVCenter), self.state)
                left += fm.horizontalAdvance(self.state)
            left += 14
            room = self.width() - left - 16
            # 長くなったら、いま話した所（後ろ）を見せる。仮の文字は薄い色で、決まった文字の後ろに続ける
            guess = fm.elidedText(self.guess, Qt.TextElideMode.ElideLeft, room)
            wide = fm.horizontalAdvance(guess)
            fixed = fm.elidedText(self.text, Qt.TextElideMode.ElideLeft, room - wide) if room - wide > 30 else ""
            p.setPen(QColor("#ffffff"))
            p.drawText(left, 0, room, 46, int(Qt.AlignmentFlag.AlignVCenter), fixed)
            p.setPen(QColor("#9fb4d8"))
            p.drawText(left + fm.horizontalAdvance(fixed), 0, wide + 4, 46, int(Qt.AlignmentFlag.AlignVCenter), guess)

    return Bar()


def make_note():
    from PySide6.QtCore import Qt, QTimer
    from PySide6.QtGui import QCursor, QFont, QGuiApplication, QTextCursor
    from PySide6.QtWidgets import QHBoxLayout, QLabel, QPlainTextEdit, QPushButton, QVBoxLayout, QWidget

    class Note(QWidget):
        """文字を入れられなかったときの付箋。書き直せる。閉じるまで残り、次の分は下に足す。"""

        def __init__(self):
            super().__init__(None, Qt.WindowType.Tool | Qt.WindowType.WindowStaysOnTopHint)
            self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)    # 出すときに、入力先を奪わない
            self.setWindowTitle("音声入力の付箋")
            self.setStyleSheet("QWidget{background:#fff6c8;color:#2b2b2b}"
                               "QPlainTextEdit{border:none}"
                               "QPushButton{background:#f0dc82;border:none;border-radius:6px;padding:6px 14px}"
                               "QPushButton:hover{background:#e6cd5f}")
            self.setFont(QFont("Yu Gothic UI", 11))
            box = QVBoxLayout(self)
            self.label = QLabel()
            self.label.setStyleSheet("color:#7a6a20")
            box.addWidget(self.label)
            self.edit = QPlainTextEdit()
            box.addWidget(self.edit, 1)
            row = QHBoxLayout()
            box.addLayout(row)
            row.addStretch(1)
            for text, slot in (("コピー", self.copy), ("コピーして閉じる", self.copy_and_close), ("閉じる", self.close)):
                button = QPushButton(text)
                button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
                button.clicked.connect(lambda _=False, f=slot: f())
                row.addWidget(button)
            self.resize(460, 230)

        def put(self, text, reason):
            if self.isVisible() and self.edit.toPlainText():
                self.edit.appendPlainText(text)
            else:
                self.edit.setPlainText(text)
            self.edit.moveCursor(QTextCursor.MoveOperation.End)
            self.label.setText(reason)
            if not self.isVisible():
                screen = QGuiApplication.screenAt(QCursor.pos()) or QGuiApplication.primaryScreen()
                area = screen.availableGeometry()
                self.move(area.center().x() - self.width() // 2, area.bottom() - self.height() - 110)
                self.show()

        def copy(self):
            """選んでいればその部分、無ければ全部をコピーする。"""
            text = self.edit.textCursor().selectedText().replace("\u2029", "\n") or self.edit.toPlainText()
            QGuiApplication.clipboard().setText(text)
            self.label.setText("コピーしました")

        def copy_and_close(self):
            self.copy()
            QTimer.singleShot(0, self.close)

    return Note()


def run_app():
    from PySide6.QtCore import QObject, QTimer, Signal
    from PySide6.QtWidgets import QApplication

    from audio_input import AudioInput
    from dialogue_client import resolve_worker_python
    import ptt_paste
    from ptt_focus import FocusProbe
    from settings import dialogue_config, load_settings
    from single_instance import SingleInstance, notify_existing

    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    if notify_existing(SERVER, b"quit"):
        return 0
    settings = load_settings()
    cfg = dialogue_config(settings)
    loud = cfg.get("voice_min_dbfs")
    vk, common, key_label = KEYS.get(str(settings.get("ptt_key", "")).lower(), KEYS["right shift"])
    win, key, bar, note = Win(), HoldKey(), make_bar(), make_note()
    probe = FocusProbe(resolve_worker_python(cfg.get("worker_python", ""))[0])

    class Bridge(QObject):
        ready = Signal(str)               # 準備の結果（空 = 成功）
        opened = Signal(object, str)      # 録音の開始（空 = 成功）
        text = Signal(object, str, str)   # 決まった文字, 仮の文字
        done = Signal(object, str, bool)  # 全文, 文字を入れられる場所にいるか

    bridge = Bridge()
    engine = {}
    state = {"take": None, "hwnd": 0, "busy": False}
    audio = AudioInput(device=settings.get("input_device"))
    jobs = queue.Queue()                  # マイクの開け閉めは、この順番どおりに1本のスレッドで行う

    def worker():
        while True:
            job = jobs.get()
            if job is None:
                audio.close()
                probe.close()
                return
            kind, take = job
            if kind == "load":
                try:
                    engine["use"] = make_engine(settings)
                    probe.ask()                                               # 初回は起動に時間がかかるので、先に起こす
                    bridge.ready.emit("")
                except Exception as e:
                    bridge.ready.emit(str(e).splitlines()[0] if str(e) else type(e).__name__)
            elif kind == "open":
                audio.idle_consumer = take.feed
                try:
                    audio.open()
                    bridge.opened.emit(take, "")
                    probe.ask()              # 話し始めに一度聞いておく（最初だけ中身を見せないアプリがある）
                except Exception as e:
                    bridge.opened.emit(take, str(e) or type(e).__name__)
            elif kind == "close":
                audio.close()
                if take.cancelled:
                    continue
                text = take.finish()
                bridge.done.emit(take, text, bool(text) and probe.typable())

    def start():
        take = Take(*engine["use"][:2], lambda t, g: bridge.text.emit(take, t, g), loud_dbfs=loud,
                    quick=engine["use"][2])
        state.update(take=take, hwnd=win.foreground())
        bar.present("準備中")
        jobs.put(("open", take))

    def on_opened(take, error):
        if take is not state["take"]:
            return
        if error:
            take.cancel()
            state["take"] = None
            key.dead, key.active = True, False
            bar.present("マイクを使えません", error, hide_ms=5000)
        else:
            bar.present("録音中", "話してください。離すと入力します")

    def on_text(take, text, guess):
        if take is state["take"]:
            bar.present("仕上げ中" if state["busy"] else "録音中", text, guess=guess)

    def stop():
        take = state["take"]
        if take is not None:
            state["busy"] = True
            bar.present("仕上げ中", bar.text if take.parts else "", guess=bar.guess)
            QTimer.singleShot(int(TAIL_SEC * 1000), lambda: jobs.put(("close", take)))

    def cancel():
        take, state["take"] = state["take"], None
        if take is not None:
            take.cancel()
            jobs.put(("close", take))
        bar.hide()

    def on_done(take, text, typable):
        state.update(take=None, busy=False)
        if not text:
            bar.present("聞き取れませんでした", take.error, hide_ms=1800)
            return
        insert(text, typable, time.monotonic() + 3)

    paster = ptt_paste.Paster(win.foreground)
    app.aboutToQuit.connect(paster.restore)

    def insert(text, typable, deadline):
        # Shift や Ctrl が押されたままだとショートカットになるので、離れるのを待つ
        if any(win.down(code) for code in (0x10, 0x11, 0x12, 0x5B, 0x5C)) and time.monotonic() < deadline:
            QTimer.singleShot(50, lambda: insert(text, typable, deadline))
            return
        hwnd = win.foreground()
        if note.isVisible() and win.is_own_window(hwnd):          # 付箋に書いている途中なら、その続きに入れる
            note.edit.insertPlainText(text)
            bar.present("入力しました", text, hide_ms=900)
            return
        if hwnd != state["hwnd"]:
            rest, reason = text, "話している間に窓が変わったので、ここに置きました"
        elif not typable:
            rest, reason = text, "文字を入れられる場所が無かったので、ここに置きました"
        elif time.monotonic() >= deadline:
            rest, reason = text, "ほかのキーが押されたままだったので、ここに置きました"
        else:
            result = paster.paste(text, hwnd)
            rest = "" if result == "ok" else text
            reason = {"keep": "コピー中の内容（Excel など）を消さないよう、ここに置きました",
                      "moved": "話している間に窓が変わったので、ここに置きました"}.get(
                          result, "貼り付けられなかったので、ここに置きました")
            if result == "ok":
                QTimer.singleShot(ptt_paste.RESTORE_MS, paster.restore)
        if rest:
            note.put(rest, reason)
            bar.hide()
        else:
            bar.present("入力しました", text, hide_ms=900)

    def poll():
        down = win.down(vk)
        event = key.tick(down, win.others((vk, common)) if down else (), time.monotonic(),
                         lambda: state["busy"] or "use" not in engine)
        if event:
            {"start": start, "stop": stop, "cancel": cancel}[event]()
        if state["take"] is not None and not state["busy"]:
            bar.set_level(audio.level)

    def on_ready(error):
        name = "" if error else engine["use"][3]
        note_engine(name)
        if error:
            engine.pop("use", None)
            bar.present("始められません", error, hide_ms=8000)
            QTimer.singleShot(8000, app.quit)
        elif vk == 0xA1 and win.filter_keys_shortcut():
            bar.present("音声入力を使えます", f"{name}・右 Shift を8秒押すと、Windows のフィルターキーの確認が出る設定です",
                        hide_ms=9000)
        else:
            bar.present("音声入力を使えます", f"{name}・{key_label} を押している間だけ録音します", hide_ms=4000)

    def quit_soon(_message):
        poller.stop()
        cancel()
        bar.present("音声入力を終わります", hide_ms=0)
        QTimer.singleShot(1200, app.quit)

    single = SingleInstance(quit_soon, SERVER)
    single.listen()
    bridge.ready.connect(on_ready)
    bridge.opened.connect(on_opened)
    bridge.text.connect(on_text)
    bridge.done.connect(on_done)
    poller = QTimer()
    poller.timeout.connect(poll)
    poller.start(25)
    note_engine("")                       # 前回の名前を残さない
    bar.present("音声入力を準備しています")
    threading.Thread(target=worker, name="ptt-worker", daemon=True).start()
    jobs.put(("load", None))
    code = app.exec()
    jobs.put(None)
    note_engine("")
    return code


def run_wav(argv):
    """録音で試す。話す速さで音を流し、途中の表示と、離してからの待ち時間を出す。"""
    import argparse

    import numpy as np

    from settings import dialogue_config, load_settings
    from transcriber import load_wav_float
    ap = argparse.ArgumentParser()
    ap.add_argument("--wav", required=True)
    ap.add_argument("--from", dest="start", type=float, default=0)
    ap.add_argument("--sec", type=float, default=20)
    ap.add_argument("--engine", choices=("auto", "parakeet", "whisper"))
    a = ap.parse_args(argv)
    settings = load_settings()
    audio = load_wav_float(Path(a.wav))[int(a.start * 16000):int((a.start + a.sec) * 16000)]
    audio = (audio * 32767).astype(np.int16)
    if a.engine:
        settings["ptt_engine"] = a.engine
    t = time.monotonic()
    recognize, fix, quick, name = make_engine(settings)
    print(f"{name}: モデルの準備 {time.monotonic() - t:.1f} 秒", flush=True)
    t0 = time.monotonic()
    t0 = time.monotonic()
    take = Take(recognize, fix, lambda s, g: print(f"{time.monotonic() - t0:5.1f}秒 {s}［{g}］", flush=True), quick=quick,
                loud_dbfs=dialogue_config(settings).get("voice_min_dbfs"))
    for i in range(0, len(audio), 1600):
        time.sleep(max(0, t0 + i / 16000 - time.monotonic()))
        take.feed(audio[i:i + 1600])
    t = time.monotonic()
    text = take.finish()
    print(f"離してから {time.monotonic() - t:.1f} 秒: {text} {take.error}")
    return 0


if __name__ == "__main__":
    sys.exit(run_wav(sys.argv[1:]) if "--wav" in sys.argv else run_app())
