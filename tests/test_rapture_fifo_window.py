# tests/test_rapture_fifo_window.py
# 付箋(CaptureWindow / capture_process)側の Rapture FIFO の受け口を、offscreen・イベント直送で確かめる。
#   - 待ち受け名を受け取ると連番の一覧(マニフェスト)を書く・撮る/除外/戻す/閉じるたびに書き直す
#   - メニュー操作(_fifo_toggle)が本体へ start / seek / stop を送る(本体へ送る口は差し替え)
#   - 本体からの fifo_progress / fifo_ended で貼った分の印が付き、帯・サムネ列を描いても落ちない
#   - 待機役の使い回し(prepare_for_capture)で前の1枚の FIFO の状態が残らない
#   - capture_process の _dispatch が fifo_progress / fifo_ended を付箋へ渡す
#
#   & "$env:USERPROFILE\.venvs\tray-tools\Scripts\python.exe" tests\test_rapture_fifo_window.py
# 画面にウインドウを出さず、実画面の撮影もせず、本体のパイプへも書かない(send_to_main を差し替え)。
import faulthandler
import os
import shutil
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

TMP = Path(tempfile.mkdtemp(prefix="rapture_fifo_window_test_"))
# マニフェストの置き場を試験用に向ける(本物の %LOCALAPPDATA% を汚さない)。import より前に。
os.environ["LOCALAPPDATA"] = str(TMP / "localappdata")

from PySide6.QtCore import QPoint  # noqa: E402
from PySide6.QtGui import QColor, QImage  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

import capture_window  # noqa: E402
import rapture_fifo_core as core  # noqa: E402
import rapture_ipc  # noqa: E402
import rapture_session  # noqa: E402
from capture_grab import save_image  # noqa: E402

faulthandler.dump_traceback_later(120, exit=True)

app = QApplication.instance() or QApplication(sys.argv)

TOASTS = []
capture_window.show_toast = lambda text, *a, **k: TOASTS.append(text)
rapture_session.send_to_trash = lambda path: (os.remove(path) or True, "")

SENT = []          # 本体へ送ったもの (command, args)
MAIN_UP = [True]


def fake_send_to_main(command, args=None):
    SENT.append((command, list(args or [])))
    return MAIN_UP[0]


rapture_ipc.send_to_main = fake_send_to_main

PIPE = "traytools.rapture.111.222"
DPR = 1.0


def make_image(index):
    image = QImage(200, 120, QImage.Format_RGB32)
    image.fill(QColor.fromHsv((index * 47) % 360, 120, 200))
    return image


def make_window(pipe=PIPE):
    folder = TMP / f"f{len(list(TMP.iterdir()))}"
    folder.mkdir()
    settings = {"save_folder": str(folder), "save_format": "png"}
    first = make_image(0)
    saved = save_image(first, settings, stem="rapture_20261219_101500", index=1)
    window = capture_window.CaptureWindow(
        first, QPoint(0, 0), settings, session_stem="rapture_20261219_101500", session_index=1,
        first_path=str(saved), capture_hotkey="ctrl+alt+s")
    window.show = lambda: None
    window.hide = lambda: None
    if pipe:
        window.set_pipe_name(pipe)
        app.processEvents()      # 一覧の書き出しは次のイベントループ
    return window


def capture(window, index):
    window._grab_self_region = lambda: make_image(index)
    window._perform_capture_and_save()


def manifest_of(window):
    return core.read_manifest(core.manifest_path_for(core.session_id_for(window.session_stem, PIPE)))


def test_pipe_name_writes_manifest_after_event_loop():
    SENT.clear()
    window = make_window()
    assert Path(window._manifest_path).name == "rapture_20261219_101500.111.222.json"
    assert core.is_manifest_path(window._manifest_path)         # 本体の口が受け付ける場所にある
    m = manifest_of(window)
    assert m.pipe == PIPE and m.closed is False and [f.number for f in m.frames] == [1]
    assert SENT == []                                           # FIFO の対象でなければ本体へは何も送らない
    window.close()


def test_no_manifest_without_pipe_or_frames():
    window = make_window(pipe=None)
    assert window._manifest_path is None                         # 待ち受け名が無いうちは書かない
    window.close()
    empty = capture_window.CaptureWindow(
        make_image(0), QPoint(0, 0), {"save_folder": str(TMP)}, session_stem="rapture_x", session_index=0)
    empty.show = lambda: None
    empty.set_pipe_name("traytools.rapture.5.6")
    app.processEvents()
    assert empty._manifest_path is None                         # コマが1つも無ければ書かない
    empty.close()


def test_capture_exclude_restore_and_close_rewrite_manifest():
    window = make_window()
    capture(window, 1)
    capture(window, 2)
    m = manifest_of(window)
    assert [f.number for f in m.frames] == [1, 2, 3] and not any(f.excluded for f in m.frames)
    assert all(Path(f.path).exists() for f in m.frames)
    window._exclude_current()                                    # 3 を除外
    assert [f.excluded for f in manifest_of(window).frames] == [False, False, True]
    window.undo()                                                # 戻す
    assert [f.excluded for f in manifest_of(window).frames] == [False, False, False]
    window.close()
    assert manifest_of(window).closed is True                    # 閉じたことが一覧に残る(ファイルは消えない)


def test_menu_actions_send_start_seek_stop_to_main():
    window = make_window()
    capture(window, 1)
    SENT.clear()
    window._fifo_toggle()
    assert SENT == [("rapture_fifo", ["start", window._manifest_path, str(window.session.current_id), "menu"])]
    assert window._fifo_marks is None                           # 印は本体の知らせで付く(先走らない)
    # 本体が始めて知らせてくる
    window.apply_fifo_progress({"session_id": window._session_id(), "pasted": [1], "next": 2})
    assert window._fifo_marks == {"pasted": {1}, "next": 2}
    # FIFO の対象のとき、一覧を書き直すと本体へ知らせる
    SENT.clear()
    capture(window, 2)
    assert ("rapture_fifo", ["refresh", window._manifest_path]) in SENT
    # 帯から: 「次はここから貼る」は seek
    SENT.clear()
    window._fifo_toggle(2)
    assert SENT[-1] == ("rapture_fifo", ["seek", window._manifest_path, "2", "explicit"])
    # もう一度メニュー(コマ指定なし)で止める
    SENT.clear()
    window._fifo_toggle()
    assert SENT == [("rapture_fifo", ["stop"])]
    window.clear_fifo_marks()
    # 入っていないとき、帯のコマからは explicit で始める
    SENT.clear()
    window._fifo_toggle(1)
    assert SENT[-1][1][0] == "start" and SENT[-1][1][3] == "explicit" and SENT[-1][1][2] == "1"
    window.close()


def test_main_not_running_is_reported_and_stop_clears_marks():
    window = make_window()
    MAIN_UP[0] = False
    try:
        TOASTS.clear()
        window._fifo_toggle()
        assert any("本体が動いていない" in t for t in TOASTS)
        window._fifo_marks = {"pasted": set(), "next": 1}
        window._fifo_toggle()                                    # 止める知らせが届かなくても印は消す
        assert window._fifo_marks is None
    finally:
        MAIN_UP[0] = True
    window.close()


def test_progress_ignores_other_session_and_garbage():
    window = make_window()
    window.apply_fifo_progress({"session_id": "other.1.2", "pasted": [1], "next": 2})
    assert window._fifo_marks is None
    for bad in (None, 5, "x", [], {"pasted": "x", "next": "y"}):
        window.apply_fifo_progress(bad)
    assert window._fifo_marks in (None, {"pasted": set(), "next": None})
    window.apply_fifo_progress({"session_id": window._session_id(), "pasted": [1, "a", True], "next": 2})
    assert window._fifo_marks["next"] == 2 and 1 in window._fifo_marks["pasted"]
    window.clear_fifo_marks()
    assert window._fifo_marks is None
    window.close()


def test_drawing_with_marks_does_not_crash_and_stays_out_of_exports():
    window = make_window()
    capture(window, 1)
    capture(window, 2)
    window.apply_fifo_progress({"session_id": window._session_id(), "pasted": [1], "next": 2})
    window._row_visible = True
    window.grab()                                                # 帯・サムネ列の印も含めて描く
    from capture_grab import render_annotated
    plain = render_annotated(window.base_image, [])
    assert plain.size() == window.base_image.size()              # 保存・コピーの絵は帯の印と無関係
    window.close()


def test_prepare_for_capture_resets_fifo_state():
    window = make_window()
    capture(window, 1)
    window.apply_fifo_progress({"session_id": window._session_id(), "pasted": [1], "next": 2})
    assert window._manifest_path and window._pipe_name and window._fifo_marks is not None
    window.prepare_for_capture(make_image(5), QPoint(0, 0), session_stem="rapture_new", session_index=0)
    assert window._pipe_name is None and window._manifest_path is None and window._fifo_marks is None
    window.close()


def test_dispatch_routes_fifo_commands():
    import capture_process

    class Spy:
        def __init__(self):
            self.log = []

        def apply_fifo_progress(self, payload):
            self.log.append(("progress", payload))

        def clear_fifo_marks(self):
            self.log.append(("ended",))

    spy = Spy()
    capture_process._dispatch("fifo_progress", [{"pasted": [1]}], spy)
    capture_process._dispatch("fifo_progress", [], spy)
    capture_process._dispatch("fifo_ended", [], spy)
    assert spy.log == [("progress", {"pasted": [1]}), ("progress", None), ("ended",)]


def test_sources_lf_and_no_keyboard():
    root = Path(__file__).resolve().parent.parent
    for name in ("capture_window.py", "capture_process.py", "rapture_ipc.py"):
        raw = (root / name).read_bytes()
        assert b"\r" not in raw, name
        text = raw.decode("utf-8")
        assert "import keyboard" not in text and "from keyboard" not in text, name
    assert rapture_ipc.MAIN_PIPE_NAME == __import__("capture_process").MAIN_PIPE_NAME


def test_compact_blocked_while_fifo_mode():
    # 段階A: FIFO 貼り付け中は「連番を詰める」を禁止する(リネーム途中に本体が読むとコマが飛ぶ)
    window = make_window()
    assert window._compact_blocked_reason() is None
    window.apply_fifo_progress({"session_id": window._session_id(), "pasted": [], "next": 1})
    reason = window._compact_blocked_reason()
    assert reason and "FIFO" in reason and not window._compact_available()
    TOASTS.clear()
    window._compact_sequence()
    assert any("FIFO" in t for t in TOASTS)                     # 理由をトーストで出す
    window.clear_fifo_marks()
    assert window._compact_blocked_reason() is None             # 止めれば戻る
    window.close()


def main():
    tests = [(name, fn) for name, fn in globals().items()
             if name.startswith("test_") and callable(fn)]
    failed = 0
    for name, fn in tests:
        try:
            fn()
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
