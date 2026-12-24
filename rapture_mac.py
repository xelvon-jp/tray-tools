# rapture_mac.py
# Rapture の Mac 用の常駐。Windows では main.py + feature_screen.ScreenFeature が受け持つ
# 「入口」(メニューバー・ホットキー・待機役の世話・付箋からのコマンドの受け口)だけをここに置く。
# 範囲選択(capture_overlay)と付箋(capture_process / capture_window)は Windows と同じもの。
#
# feature_screen.py を Mac で読まないのは、タスクバー・音声・keyboard など Windows 専用の機能と
# 同じクラスに入っているため。撮ってから付箋を開くまでの流れ(_on_selection_made /
# _open_capture_window)はあちらに合わせてあるので、流れを変えるときは両方を直すこと。
import json
import sys
from pathlib import Path

from PySide6.QtCore import QTimer
from PySide6.QtNetwork import QLocalServer
from PySide6.QtWidgets import QApplication
from Quartz import CGPreflightScreenCaptureAccess

import capture_mac
import capture_process
import capture_snap
import mac_native
import pipe_mac
import rapture_timing
import settings as settings_module
from capture_grab import new_session_stem, save_image
from capture_overlay import CountdownOverlay, FrozenSelectionOverlay
from toast import show_toast

HERE = Path(__file__).resolve().parent
# settings.json の hotkeys は Windows と共用の既定で、Mac では他のアプリと重なる
# (Ctrl+Alt+R は Rectangle)。Mac だけ変えたいキーは hotkeys_mac に書く。
MAC_HOTKEYS = {"capture_now": "ctrl+alt+shift+r", "capture_sequence": "ctrl+alt+s"}
PREWARM_DELAY_MS = 1500


class RaptureApp:
    def __init__(self, app):
        self.app = app
        self.settings_path = str(settings_module.SETTINGS_PATH)
        self.overlay = None
        self.countdown = None

        # 付箋・待機役は、この名前が生きているかで「本体が居るか」を見る。二重起動の防止も兼ねる。
        QLocalServer.removeServer(capture_process.MAIN_PIPE_NAME)
        self.server = QLocalServer()
        self.server.newConnection.connect(self._on_connection)
        if not self.server.listen(capture_process.MAIN_PIPE_NAME):
            self._log(f"待ち受けを開けません: {self.server.errorString()}")

        self.status = mac_native.StatusItem(
            str(HERE / "icons" / "rapture.png"),
            [("キャプチャ（今すぐ）", self.start_capture),
             ("3秒後にキャプチャ", lambda: self.start_capture(3)),
             ("5秒後にキャプチャ", lambda: self.start_capture(5)),
             None,
             ("保存フォルダを開く", self._open_folder),
             ("設定ファイルを開く", lambda: capture_mac.open_path(self.settings_path)),
             None,
             ("終了", self.quit)],
            on_middle=self.start_capture,
        )
        keys = {**MAC_HOTKEYS, **(self._settings().get("hotkeys_mac") or {})}
        for name, callback in (("capture_now", self.start_capture),
                               ("capture_sequence", self.capture_sequence)):
            combo = keys.get(name)
            if combo:
                ok = mac_native.register_hotkey(combo, callback)
                self._log(f"hotkey {name} = {combo}: {'ok' if ok else 'FAILED'}")
        self.sequence_key = keys.get("capture_sequence")
        if not CGPreflightScreenCaptureAccess():
            self._log("画面収録の許可がありません(壁紙しか写りません)")
            show_toast("Rapture\n画面収録の許可がありません\n"
                       "システム設定 > プライバシーとセキュリティ > 画面収録", 6000)

        QTimer.singleShot(PREWARM_DELAY_MS, self._ensure_prewarmed)
        QTimer.singleShot(PREWARM_DELAY_MS, capture_snap.prewarm_async)

    @staticmethod
    def _log(message):
        print(f"[rapture] {message}", flush=True)

    def _settings(self) -> dict:
        return settings_module.load_settings(self.settings_path)

    # ---- 撮る ----
    def start_capture(self, delay_seconds: int = 0):
        if self.overlay is not None or self.countdown is not None:
            return
        if delay_seconds > 0:
            self.countdown = CountdownOverlay(delay_seconds)
            self.countdown.finished.connect(self._on_countdown_finished)
            self.countdown.show()
            return
        self._show_overlay()

    def _on_countdown_finished(self):
        self.countdown.close()
        self.countdown.deleteLater()
        self.countdown = None
        QTimer.singleShot(150, self._show_overlay)

    def _show_overlay(self):
        self.overlay = FrozenSelectionOverlay(self._settings().get("capture", {}))
        self.overlay.selection_made.connect(self._on_selection_made)
        self.overlay.canceled.connect(self._close_overlay)
        self.overlay.show()

    def _close_overlay(self):
        overlay, self.overlay = self.overlay, None
        if overlay is not None:
            overlay.close()
            overlay.deleteLater()

    def _on_selection_made(self, rect_global):
        timing = {"t0_ms": rapture_timing.now_ms()}
        image = self.overlay.crop(rect_global)
        self._close_overlay()
        stem = new_session_stem()
        saved = save_image(image, self._settings().get("capture", {}), stem=stem, index=1)
        self._log(f"保存: {saved}")
        self._open_sticky(image, rect_global.topLeft(), stem, saved, timing)

    def _open_sticky(self, image, pos, stem, saved, timing):
        options = dict(settings_path=self.settings_path, session_stem=stem,
                       session_index=1 if saved else 0, capture_hotkey=self.sequence_key,
                       timing=timing, first_path=saved)
        if self._prewarm_enabled():
            used = None
            try:
                used = capture_process.show_via_warm(image, pos, **options)
            except OSError as e:
                self._log(f"待機役へ渡せません: {e}")
            QTimer.singleShot(0, self._ensure_prewarmed)
            if used is not None:
                return
        try:
            capture_process.spawn(image, pos, **options)
        except OSError as e:
            show_toast(f"Rapture\n付箋を開けませんでした(保存は済んでいます)\n{e}")

    def capture_sequence(self):
        try:
            if capture_process.send_to_latest("capture_sequence") is None:
                show_toast("Rapture\n付箋がありません")
        except OSError as e:
            show_toast(f"Rapture\n付箋に届きませんでした\n{e}")

    # ---- 待機役 ----
    def _prewarm_enabled(self) -> bool:
        return bool(self._settings().get("capture", {}).get("prewarm", True))

    def _ensure_prewarmed(self):
        if not self._prewarm_enabled():
            return
        try:
            capture_process.ensure_prewarmed(self.settings_path)
        except OSError as e:
            self._log(f"待機役を起こせません: {e}")

    # ---- 受け口 ----
    def _on_connection(self):
        socket = self.server.nextPendingConnection()
        if socket is None:
            return
        # 「本体が居るか」を確かめるだけの接続は、何も書かずにすぐ切れる。待たずに読む。
        socket.readyRead.connect(lambda: self._read(socket))
        socket.disconnected.connect(socket.deleteLater)
        if socket.bytesAvailable():
            self._read(socket)

    def _read(self, socket):
        command, args = self._parse(bytes(socket.readAll().data()))
        if command is None:
            return
        self._log(f"command {command} {args}")
        if command == "capture" or (command == "feature" and args[:1] == ["capture"]):
            self.start_capture()
        elif command == "capture_sequence":
            self.capture_sequence()
        elif command == "rapture_fifo" and args[:1] not in (["refresh"], ["notice"], ["stop"]):
            show_toast("Rapture\n連番の貼り付け(FIFO)は、Mac ではまだ使えません")

    @staticmethod
    def _parse(raw: bytes):
        try:
            payload = json.loads(raw.decode("utf-8").splitlines()[0])
            args = payload.get("args") or []
            return payload["command"], args if isinstance(args, list) else []
        except (UnicodeDecodeError, ValueError, IndexError, TypeError, KeyError):
            return None, []

    # ---- ほか ----
    def _open_folder(self):
        folder = Path(self._settings()["capture"]["save_folder"]).expanduser()
        folder.mkdir(parents=True, exist_ok=True)
        capture_mac.open_path(folder)

    def quit(self):
        try:
            capture_process.shutdown_warm()
        except OSError:
            pass
        self.app.quit()


def main() -> int:
    if pipe_mac.is_listening(capture_process.MAIN_PIPE_NAME):
        print("[rapture] すでに動いています", flush=True)
        return 0
    app = QApplication([sys.argv[0]])
    app.setQuitOnLastWindowClosed(False)
    capture_mac.setup_app(app)
    holder = RaptureApp(app)  # noqa: F841  参照を捨てると待ち受けごと消える
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
