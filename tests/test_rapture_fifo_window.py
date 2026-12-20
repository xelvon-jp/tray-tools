# tests/test_rapture_fifo_window.py
# 付箋(CaptureWindow / capture_process)側の Rapture FIFO の受け口を、offscreen・イベント直送で確かめる。
#   - 待ち受け名を受け取ると連番の一覧(マニフェスト)を書く・撮る/除外/戻す/閉じるたびに書き直す
#   - メニュー操作(_fifo_toggle)が一覧へ fifo.next / sel_seq を書いて本体へ start / stop を送る(seek は廃止)
#   - 本体からの fifo_progress / fifo_ended でモードに入る・抜ける、帯・サムネ列を描いても落ちない
#   - 段階B: 付箋の表示が正本(表示を変える=次を選ぶ)・通知で表示が進む・撮り足し/除外/撮り直しとの整合・
#     色枠・モード帯が保存/コピーに混ざらない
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


def sid(window):
    return window._session_id()


def progress(window, **kw):
    payload = {"session_id": sid(window), "mode": True, "pasted": [], "next": None,
               "based_on_sel_seq": window._fifo_sel_seq}
    payload.update(kw)
    window.apply_fifo_progress(payload)


def test_menu_actions_send_start_and_stop_to_main():
    window = make_window()
    capture(window, 1)
    capture(window, 2)
    SENT.clear()
    window._fifo_toggle()
    # 付箋が一覧に fifo.next / sel_seq を書いてから start を送る。開始位置は先頭(start_from=first)で、表示も先頭へ
    assert SENT[-1] == ("rapture_fifo", ["start", window._manifest_path, "1", "menu"])
    assert window._fifo == {"next": 1, "pasted": set(), "unreadable": None}
    assert window.session.current_id == 1
    m = manifest_of(window)
    assert m.fifo == {"active": True, "next": 1, "sel_seq": 1, "pasted": [], "restart_seq": 0} and m.order == [1, 2, 3]
    # FIFO の対象のとき、一覧を書き直すと本体へ知らせる(ヒント)
    SENT.clear()
    capture(window, 3)
    assert ("rapture_fifo", ["refresh", window._manifest_path]) in SENT
    # もう一度メニューで止める → stop。付箋は本体の fifo_ended で抜ける
    SENT.clear()
    window._fifo_toggle()
    assert SENT == [("rapture_fifo", ["stop"])] and window._fifo is not None
    window.clear_fifo_marks()
    assert window._fifo is None and manifest_of(window).fifo is None      # fifo 節は一覧から外れる
    window.close()


def test_start_from_current_setting_and_no_seek_command():
    window = make_window()
    capture(window, 1)
    capture(window, 2)
    window._show_frame(2)
    folder = Path(window.capture_settings["save_folder"])
    sp = folder / "settings.json"
    sp.write_text('{"rapture_fifo": {"start_from": "current"}}', encoding="utf-8")
    window.settings_path = str(sp)
    SENT.clear()
    window._fifo_toggle()
    assert window._fifo["next"] == 2 and SENT[-1][1][:3] == ["start", window._manifest_path, "2"]
    # seek は廃止: メニューにも無く、付箋はもう送らない
    assert not any(c == "rapture_fifo" and a[0] == "seek" for c, a in SENT)
    window.close()


def test_main_not_running_is_reported_and_stop_clears_mode():
    window = make_window()
    MAIN_UP[0] = False
    try:
        TOASTS.clear()
        window._fifo_toggle()
        assert any("本体が動いていない" in t for t in TOASTS)
        assert window._fifo is None                              # 始められなかったのでモードの表示を出さない
        assert manifest_of(window).fifo is None
        MAIN_UP[0] = True
        window._fifo_toggle()
        assert window._fifo is not None
        MAIN_UP[0] = False
        window._fifo_toggle()                                    # 止める知らせが届かなくても表示は消す
        assert window._fifo is None
    finally:
        MAIN_UP[0] = True
    window.close()


def test_progress_ignores_other_session_and_garbage():
    window = make_window()
    window.apply_fifo_progress({"session_id": "other.1.2", "pasted": [1], "next": 2})
    assert window._fifo is None
    for bad in (None, 5, "x", [], {"pasted": "x", "next": "y"}):
        window.apply_fifo_progress(bad)
    assert window._fifo is None or window._fifo["pasted"] == set()
    window.clear_fifo_marks()
    # 本体から始めた(トレイ): 本体が決めた next でモードに入り、sel_seq は本体が読んだ値に合わせる
    window.apply_fifo_progress({"session_id": sid(window), "mode": True, "pasted": [1, "a", True],
                                "next": 1, "based_on_sel_seq": 0})
    assert window._fifo["next"] == 1 and window._fifo["pasted"] == {1} and window._fifo_sel_seq == 0
    window.clear_fifo_marks()
    assert window._fifo is None
    window.close()


def test_drawing_with_mode_does_not_crash_and_stays_out_of_exports():
    window = make_window()
    capture(window, 1)
    capture(window, 2)
    window._fifo_toggle()
    progress(window, pasted=[1], next=2)
    window._row_visible = True
    window.grab()                                                # 帯・サムネ列・色枠・モード帯も含めて描く
    from capture_grab import render_annotated
    plain = render_annotated(window.base_image, [])
    assert plain.size() == window.base_image.size()              # 保存・コピーの絵は帯の印と無関係
    window.close()


def test_prepare_for_capture_resets_fifo_state():
    window = make_window()
    capture(window, 1)
    window._fifo_toggle()
    assert window._manifest_path and window._pipe_name and window._fifo is not None
    window.prepare_for_capture(make_image(5), QPoint(0, 0), session_stem="rapture_new", session_index=0)
    assert window._pipe_name is None and window._manifest_path is None and window._fifo is None
    assert window._fifo_sel_seq == 0 and window._mode_band_height_now() == 0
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
    # 段階A: FIFO 貼り付けモード中は「連番を詰める」を禁止する(リネーム途中に本体が読むとコマが飛ぶ)
    window = make_window()
    assert window._compact_blocked_reason() is None
    window.apply_fifo_progress({"session_id": window._session_id(), "mode": True, "pasted": [], "next": 1,
                                "based_on_sel_seq": 0})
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
