# tests/test_rapture_fifo.py
# Rapture FIFO 貼り付けの本体側の司令塔(rapture_fifo.py)を、offscreen・偽の部品で確かめる。
#   - 始める(検証・フック・状態表示・付箋への知らせ)・貼る(載せる→注入の印→送る→送れたときだけ進む)
#   - 除外・撮り足し・閉じた付箋の終わり方・見つからない/読めないコマ・巻き戻し/飛ばす/移る
#   - 貼る形(image / image_and_file / path)・自分の変更の印・コマンドの入口の検証
#   - ソースの約束(前面化 API を呼ばない・Ctrl 入りの suppress を足さない・付箋が keyboard を使わない・LF)
# 実キー入力は送らず、本物のクリップボードにも、グローバルフックにも触れない
# (フックは疑似、SendInput は差し替え、クリップボードは偽物を渡す)。
#
#   & "$env:USERPROFILE\.venvs\tray-tools\Scripts\python.exe" tests\test_rapture_fifo.py
import faulthandler
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

from PySide6.QtCore import QMimeData, QObject, Signal  # noqa: E402
from PySide6.QtGui import QColor, QImage  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

import clipboard_fifo  # noqa: E402
import rapture_fifo  # noqa: E402
import rapture_fifo_core as core  # noqa: E402
import rapture_session  # noqa: E402

faulthandler.dump_traceback_later(120, exit=True)

app = QApplication.instance() or QApplication(sys.argv)
TMP = Path(tempfile.mkdtemp(prefix="rapture_fifo_test_"))
SESSIONS = TMP / "sessions"
SESSIONS.mkdir()
PIPE = "traytools.rapture.111.222"


class FakeClipboard(QObject):
    dataChanged = Signal()

    def __init__(self):
        super().__init__()
        self._mime = QMimeData()

    def mimeData(self):
        return self._mime

    def setMimeData(self, mime):
        self._mime = mime


class FakeHook(QObject):
    paste_requested = Signal()

    def __init__(self, can_paste):
        super().__init__()
        self.can_paste = can_paste
        self.installed = False
        self.log = []

    def install(self):
        self.installed = True
        self.log.append("install")
        return True

    def uninstall(self):
        self.installed = False
        self.log.append("uninstall")

    def on_rebind(self):
        pass

    def begin_injection(self):
        self.log.append("begin")

    def cancel_injection(self):
        self.log.append("cancel")

    def finish(self):
        self.log.append("finish")


class Env:
    """1つの試験ぶんの舞台(画像ファイル・マニフェスト・偽の部品)。"""

    def __init__(self, n=3, settings=None, send_ok=True, load_image=None):
        self.folder = TMP / f"f{len(list(TMP.iterdir()))}"
        self.folder.mkdir()
        self.stem = "rapture_20261219_101500"
        self.session = rapture_session.RaptureSession(self.stem)
        for i in range(1, n + 1):
            self.add_frame(i)
        self.manifest = core.manifest_path_for(core.session_id_for(self.stem, PIPE), SESSIONS)
        self.write()
        self.clip = FakeClipboard()
        self.notes = []
        self.sends = []        # SendInput の件数
        self.sticky = []       # 付箋へ送ったもの (パイプ, コマンド, 引数)
        self.own = []          # 自分の変更の印
        self.before = []
        self.send_ok = send_ok
        self.pipes = [PIPE]
        self.seq = 100         # 偽のクリップボード通し番号(別の物をコピーしたら進める)
        # 既存の試験は同期で1枚ずつ貼る前提なので、最小間隔は 0(連打・間隔の試験は test_rapture_fifo_queue.py)
        merged = {"rapture_fifo": {"min_interval_ms": 0, "clip_settle_ms": 0, "log_enabled": False}}
        merged["rapture_fifo"].update((settings or {}).get("rapture_fifo", {}))
        self.ctrl = rapture_fifo.RaptureFifoController(
            merged, lambda t, m: self.notes.append((t, m)), clipboard=self.clip,
            send=self._send, mark_own_change=lambda: self.own.append(1),
            send_to_sticky=lambda pipe, cmd, args: self.sticky.append((pipe, cmd, args)),
            list_pipes=lambda: list(self.pipes), before_start=lambda: self.before.append(1),
            manifest_base=SESSIONS, load_image=load_image, register_rebind=False,
            clip_seq=lambda: self.seq, own_pids=lambda: [])
        # 本物のフックは使わない(疑似に差し替え)。登録も何もしない。
        self.ctrl.hook.paste_requested.disconnect()
        self.ctrl.hook = FakeHook(self.ctrl.can_paste)
        self.ctrl.hook.paste_requested.connect(self.ctrl._on_paste_requested)

    def _send(self, array, count):
        self.sends.append(count)
        return count if self.send_ok else 0

    def add_frame(self, i, make_file=True):
        path = self.folder / f"{self.stem}-{i:03d}.png"
        if make_file:
            image = QImage(40, 30, QImage.Format_RGB32)
            image.fill(QColor.fromHsv((i * 47) % 360, 120, 200))
            assert image.save(str(path))
        self.session.add(str(path), number=i, width=40, height=30, now=1000.0 + i)

    def write(self, closed=False):
        core.write_manifest_atomic(
            self.manifest, core.build_manifest(self.session, PIPE, str(self.folder), closed=closed))

    def paste(self):
        """Ctrl+V を握り潰した後始末(メインスレッド側)を直接呼ぶ。"""
        self.ctrl._on_paste_requested()

    def last_progress(self):
        found = [a for p, c, a in self.sticky if c == "fifo_progress"]
        return found[-1][0] if found else None

    def commands(self):
        return [c for p, c, a in self.sticky]


# --------------------------------------------------------------------------
def test_start_validates_path_and_installs_hook():
    env = Env()
    assert env.ctrl.start(str(TMP / "evil.json")).startswith("ERR")           # 専用フォルダの外
    assert env.ctrl.start(str(SESSIONS / "nothing.json")).startswith("ERR")   # 無い
    assert not env.ctrl.active and env.ctrl.hook.log == []                    # フックは触らない
    assert env.ctrl.start(str(env.manifest)) == "OK Rapture FIFO を始めました"
    assert env.ctrl.active and env.ctrl.hook.installed and env.before == [1]
    assert env.ctrl.can_paste()
    assert "0/3 貼付け済" in env.ctrl.chip.text() and "10:15:00" in env.ctrl.chip.text()
    assert env.last_progress() == {"session_id": core.session_id_for(env.stem, PIPE),
                                   "pasted": [], "next": 1}
    env.ctrl.stop()
    assert not env.ctrl.active and not env.ctrl.hook.installed and "fifo_ended" in env.commands()
    assert not env.ctrl.can_paste()


def test_hook_not_registered_by_constructor_and_only_v_is_suppressed():
    # 本物の FifoPasteHook を、偽の keyboard で使う: 入れるまで何も登録せず、入れたら V だけを止める。
    class FakeKb:
        def __init__(self):
            self.hooked = []
            self.hotkeys = []

        def hook_key(self, key, handler, suppress=False):
            self.hooked.append((key, suppress))
            return lambda: None

        def add_hotkey(self, *a, **k):
            self.hotkeys.append(a)

    kb = FakeKb()
    hook = clipboard_fifo.FifoPasteHook(lambda: True, keyboard_module=kb)
    ctrl = rapture_fifo.RaptureFifoController(
        {}, hook=hook, manifest_base=SESSIONS, register_rebind=False,
        send_to_sticky=lambda *a: None, list_pipes=lambda: [])
    assert kb.hooked == [] and not hook.installed          # コンストラクタでは登録しない
    env = Env()
    ctrl.start(str(env.manifest))
    assert kb.hooked == [("v", True)] and kb.hotkeys == []  # V だけを止める。Ctrl 入りのホットキーは登録しない
    ctrl.stop()
    assert not hook.installed


def test_paste_advances_only_when_sent_and_marks_own_change():
    env = Env(3)
    env.ctrl.start(str(env.manifest))
    env.paste()
    assert len(env.sends) == 1                                           # Ctrl+V を1回送った
    assert env.ctrl.cursor.pasted == {1} and env.ctrl.cursor.peek().frame_id == 2
    img = env.clip.mimeData().imageData()
    assert env.clip.mimeData().hasImage() and not img.isNull() and img.width() == 40
    assert env.own == [1]                                                # 履歴に取り込ませない印
    assert env.ctrl.hook.log[-2:] == ["begin", "finish"]                 # 注入の印 → 送る → 終了を知らせる
    assert env.last_progress()["pasted"] == [1] and env.last_progress()["next"] == 2
    assert "1/3 貼付け済" in env.ctrl.chip.text()
    # 送れなかったら進めない(1つ飛ばさない)
    env.send_ok = False
    env.paste()
    assert env.ctrl.cursor.pasted == {1} and "cancel" in env.ctrl.hook.log
    assert "送れません" in env.notes[-1][1]
    env.send_ok = True
    env.paste()
    env.paste()
    assert env.ctrl.cursor.pasted == {1, 2, 3}
    # 付箋が開いている間は、全部貼っても終えない。クリップボードが私たちの載せたままなら握り潰し(二重貼り防止)、
    # 別の物をコピーしたら止めない(can_paste が False)
    assert env.ctrl.active and env.ctrl.can_paste()
    env.seq += 1
    assert not env.ctrl.can_paste()
    env.seq -= 1
    assert "次の1枚を撮ると続けて貼れます" in env.ctrl.chip.text()
    env.ctrl.stop()


def test_excluded_and_new_frames_are_followed_from_the_manifest():
    env = Env(3)
    env.ctrl.start(str(env.manifest))
    env.paste()                                   # 1 を貼る
    env.session.exclude(2)                        # 貼る前に 2 を除外
    env.write()
    env.paste()                                   # 貼る直前に読み直されて 3 が貼られる
    assert env.ctrl.cursor.pasted == {1, 3}
    assert env.ctrl.can_paste()                   # 全部貼った後: クリップボードが私たちの載せたままなら握り潰す(二重貼り防止)
    env.seq += 1
    assert not env.ctrl.can_paste()               # 別の物をコピーした: 普通の Ctrl+V を通す
    env.seq -= 1
    env.add_frame(4)                              # 撮り足す → 付箋が一覧を書き直して知らせる
    env.write()
    pulses = []
    env.ctrl.chip.pulse = lambda kind: pulses.append(kind)
    env.ctrl.handle_command(["refresh", str(env.manifest)])
    assert pulses == ["queued"]                   # 撮り足されたら青く光る
    assert env.ctrl.can_paste() and "2/3 貼付け済" in env.ctrl.chip.text() and "-004" in env.ctrl.chip.text()
    env.paste()
    assert env.ctrl.cursor.pasted == {1, 3, 4}
    env.ctrl.stop()


def test_auto_finish_only_when_sticky_closed():
    env = Env(2)
    env.ctrl.start(str(env.manifest))
    env.paste()
    env.paste()
    assert env.ctrl.active                         # 付箋が開いている間は続く
    env.write(closed=True)                         # 付箋が閉じられた
    env.ctrl.refresh()
    assert not env.ctrl.active and not env.ctrl.hook.installed
    assert "fifo_ended" in env.commands() and "全部貼付け済" in env.ctrl.chip.text()
    # auto_finish=false なら閉じられても続く
    env2 = Env(1, {"rapture_fifo": {"auto_finish": False}})
    env2.ctrl.start(str(env2.manifest))
    env2.paste()
    env2.write(closed=True)
    env2.ctrl.refresh()
    assert env2.ctrl.active
    env2.ctrl.stop()
    # 閉じた付箋の連番でも、まだ残りがあれば貼れる(付箋を閉じても FIFO は続けられる)
    env3 = Env(2)
    env3.write(closed=True)
    env3.ctrl.start(str(env3.manifest))
    assert env3.ctrl.active and env3.ctrl.can_paste()
    env3.paste()
    assert env3.ctrl.active
    env3.paste()
    assert not env3.ctrl.active


def test_missing_file_is_skipped_and_unreadable_file_stops():
    env = Env(3)
    os.remove(env.session.frames[0].path)          # 1 のファイルが消された
    env.ctrl.start(str(env.manifest))
    env.paste()
    assert env.ctrl.cursor.pasted == {2}           # 飛ばして 2 を貼る(貼った印は 1 に付かない)
    assert env.ctrl.cursor.missing == {1} and "見つからない" in env.notes[-1][1]
    # 読めない(ファイルはあるが壊れている)ときは進めずに止まる
    env.session.frames[2].path = str(env.folder / "broken.png")
    (env.folder / "broken.png").write_bytes(b"not an image")
    env.write()
    env.ctrl.refresh()
    env.paste()
    assert env.ctrl.cursor.pasted == {2} and "読めません" in env.notes[-1][1]
    assert env.ctrl.cursor.peek().frame_id == 3
    assert env.ctrl.skip() and not env.ctrl.cursor.has_next()              # 「1つ飛ばす」で次へ
    env.ctrl.stop()
    # 全部見つからないときは、握り潰した Ctrl+V の代わりに普通の貼り付けを送る
    env2 = Env(2)
    for f in env2.session.frames:
        os.remove(f.path)
    env2.ctrl.start(str(env2.manifest))
    env2.paste()
    assert len(env2.sends) == 1 and env2.ctrl.cursor.pasted == set() and not env2.ctrl.can_paste()
    env2.ctrl.stop()


def test_rewind_skip_seek_and_commands():
    env = Env(4)
    env.ctrl.start(str(env.manifest))
    env.paste()
    env.paste()
    assert env.ctrl.rewind() and env.ctrl.cursor.peek().frame_id == 1 and env.last_progress()["pasted"] == []
    assert env.ctrl.skip() and env.ctrl.cursor.peek().frame_id == 2
    assert env.ctrl.handle_command(["seek", str(env.manifest), "4"]) == "OK"
    assert env.ctrl.cursor.peek().frame_id == 4 and env.last_progress()["next"] == 4
    assert env.ctrl.handle_command(["seek", str(env.manifest), "99"]).startswith("ERR")
    assert env.ctrl.handle_command(["seek", str(env.manifest)]).startswith("ERR")
    assert env.ctrl.handle_command(["bogus"]).startswith("ERR")
    assert env.ctrl.handle_command([]).startswith("ERR")
    assert env.ctrl.handle_command(["start", str(TMP / "x.json")]).startswith("ERR")   # 専用フォルダの外
    # 別の連番の refresh は無視する
    before = len(env.sticky)
    assert env.ctrl.handle_command(["refresh", str(SESSIONS / "other.json")]) == "OK" and len(env.sticky) == before
    assert env.ctrl.handle_command(["stop"]) == "OK" and not env.ctrl.active
    assert not env.ctrl.rewind() and not env.ctrl.skip()                                # オフのとき
    # 止まっているときの seek は、そのコマから始める
    assert env.ctrl.handle_command(["seek", str(env.manifest), "3"]) .startswith("OK")
    assert env.ctrl.active and env.ctrl.cursor.peek().frame_id == 3
    env.ctrl.stop()


def test_start_position_rules():
    env = Env(4)
    # 既定(first): メニューからは先頭から。コマ id を渡されても無視する
    env.ctrl.handle_command(["start", str(env.manifest), "3", "menu"])
    assert env.ctrl.cursor.peek().frame_id == 1
    # 帯から(explicit)は、そのコマから
    env.ctrl.handle_command(["start", str(env.manifest), "3", "explicit"])
    assert env.ctrl.cursor.peek().frame_id == 3
    env.ctrl.stop()
    env2 = Env(4, {"rapture_fifo": {"start_from": "current"}})
    env2.ctrl.handle_command(["start", str(env2.manifest), "2", "menu"])
    assert env2.ctrl.cursor.peek().frame_id == 2
    env2.ctrl.stop()
    # 除外済みのコマを指されたら先頭のまま
    env.session.exclude(2)
    env.write()
    env.ctrl.handle_command(["start", str(env.manifest), "2", "explicit"])
    assert env.ctrl.cursor.peek().frame_id == 1
    env.ctrl.stop()


def test_paste_as_modes():
    env = Env(1, {"rapture_fifo": {"paste_as": "path"}})
    env.ctrl.start(str(env.manifest))
    env.paste()
    mime = env.clip.mimeData()
    assert mime.text() == env.session.frames[0].path and not mime.hasImage()
    env.ctrl.stop()
    env2 = Env(1, {"rapture_fifo": {"paste_as": "image_and_file"}})
    env2.ctrl.start(str(env2.manifest))
    env2.paste()
    mime = env2.clip.mimeData()
    assert mime.hasImage() and len(mime.urls()) == 1
    assert os.path.normcase(os.path.normpath(mime.urls()[0].toLocalFile())) \
        == os.path.normcase(os.path.normpath(env2.session.frames[0].path))
    env2.ctrl.stop()


def test_switching_sessions_and_mutual_exclusion_wiring():
    env = Env(2)
    env.ctrl.start(str(env.manifest))
    # 別の連番へ乗り換えると、前の付箋の印を消す
    other = Env(2)
    other.ctrl = env.ctrl
    session2 = rapture_session.RaptureSession("rapture_20261219_111111")
    session2.add(str(env.folder / f"{env.stem}-001.png"), number=1, width=40, height=30)
    pipe2 = "traytools.rapture.333.444"
    path2 = core.manifest_path_for(core.session_id_for(session2.stem, pipe2), SESSIONS)
    core.write_manifest_atomic(path2, core.build_manifest(session2, pipe2, str(env.folder)))
    n = len(env.sticky)
    env.ctrl.start(str(path2))
    assert [c for p, c, a in env.sticky[n:]][:1] == ["fifo_ended"] and env.sticky[n][0] == PIPE
    assert env.ctrl.manifest.pipe == pipe2 and len(env.before) == 2
    env.ctrl.stop()
    # トレイからは「いちばん新しい付箋」の一覧で始まる
    env3 = Env(2)
    assert env3.ctrl.start_latest().startswith("OK") and env3.ctrl.manifest_path == str(env3.manifest)
    assert env3.ctrl.blocker_text() == "Rapture FIFO 残り2枚"
    assert env3.ctrl.toggle_latest().startswith("OK") and not env3.ctrl.active
    assert env3.ctrl.blocker_text() is None
    env3.pipes = []
    assert env3.ctrl.start_latest().startswith("ERR") and "付箋がありません" in env3.notes[-1][1]
    env3.pipes = ["traytools.rapture.9.9"]                          # 付箋はあるが一覧がまだ無い
    assert env3.ctrl.start_latest().startswith("ERR")
    # クリップボード FIFO との排他は before_start で止める形(ScreenFeature が配線する)
    state = {"clip_fifo": True}
    env4 = Env(1)
    env4.ctrl._before_start = lambda: state.update(clip_fifo=False)
    env4.ctrl.start(str(env4.manifest))
    assert state["clip_fifo"] is False and env4.ctrl.active
    env4.ctrl.stop()


def test_startup_housekeeping():
    env = Env(1)
    old = SESSIONS / "old.1.2.json"
    core.write_manifest_atomic(old, {"version": 1, "frames": [], "updated_at": time.time() - 30 * 86400})
    env.ctrl.startup_housekeeping()
    assert not old.exists() and env.manifest.exists()
    assert [c for p, c, a in env.sticky] == ["fifo_ended"]        # 生きている付箋の印を消す


def test_source_conventions():
    root = Path(__file__).resolve().parent.parent
    fifo = (root / "rapture_fifo.py").read_text(encoding="utf-8")
    assert "SetForegroundWindow" not in fifo and "keyboard.add_hotkey" not in fifo
    assert "import keyboard" not in fifo
    # フックはコンストラクタで登録しない(install は start の中だけ)
    ctor = fifo[fifo.index("def __init__"):fifo.index("def can_paste")]
    assert ".install(" not in ctor
    # Ctrl 入りのキーを止めない: rapture_fifo は SUPPRESS_NAMES に入っておらず、専用のホットキーも作っていない
    hk = (root / "hotkeys.py").read_text(encoding="utf-8")
    suppress = hk[hk.index("SUPPRESS_NAMES"):hk.index("\n", hk.index("SUPPRESS_NAMES"))]
    assert "rapture_fifo" not in suppress
    import settings
    assert "rapture_fifo" not in settings.DEFAULT_SETTINGS.get("hotkeys", {})
    # 付箋プロセスは keyboard を使わない・本体の口は専用フォルダ検証を通す
    for name in ("capture_process.py", "capture_window.py", "rapture_ipc.py"):
        text = (root / name).read_text(encoding="utf-8")
        assert "import keyboard" not in text and "from keyboard" not in text, name
    main = (root / "main.py").read_text(encoding="utf-8")
    assert '"rapture_fifo": lambda args, reply' in main
    # 全ファイル LF
    for name in ("rapture_fifo.py", "rapture_fifo_core.py", "rapture_ipc.py"):
        assert b"\r" not in (root / name).read_bytes(), name


def main():
    tests = [(name, fn) for name, fn in globals().items()
             if name.startswith("test_") and callable(fn)]
    failed = 0
    for name, fn in tests:
        try:
            fn()
            app.processEvents()
            print(f"ok   {name}")
        except Exception as e:  # noqa: BLE001
            failed += 1
            import traceback
            traceback.print_exc()
            print(f"FAIL {name}: {e}")
    print(f"{len(tests) - failed}/{len(tests)} passed")
    sys.stdout.flush()
    shutil.rmtree(TMP, ignore_errors=True)
    os._exit(1 if failed else 0)


if __name__ == "__main__":
    main()
