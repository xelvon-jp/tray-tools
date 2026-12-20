# tests/test_rapture_fifo_sticky_gone.py
# 付箋が居ない/パイプが壊れている/本体のメインスレッドが長く止まった後でも、Rapture FIFO が
# 同じコマを重複して貼らず、位置を正しく進めること(2026-12-20 の実機: コマ9が4回貼られた)。
#   - 付箋への送信が例外でも貼る位置は進む(to_sticky_failed をログに出すだけ)
#   - 付箋が閉じていても FIFO は続く(README の仕様。auto_finish で全部貼れば終わる)
#   - 待ちが重なって同時に解けても、同じコマは1回だけ貼る(deferred_superseded)
#
#   & "$env:USERPROFILE\.venvs\tray-tools\Scripts\python.exe" tests\test_rapture_fifo_sticky_gone.py
import faulthandler
import os
import shutil
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_rapture_fifo as base  # noqa: E402

faulthandler.dump_traceback_later(120, exit=True)
app = base.app


def _raising(exc):
    def f(pipe, cmd, args):
        raise exc
    return f


def test_sticky_send_errors_do_not_stop_progress():
    for exc in (FileNotFoundError("gone"), BrokenPipeError("broken"), OSError(231, "busy")):
        env = base.Env(4)
        env.ctrl._send_to_sticky = _raising(exc)
        logs = []
        env.ctrl._log = lambda kind, **f: logs.append(kind)
        assert env.ctrl.start(str(env.manifest)).startswith("OK")
        for _ in range(3):
            env.paste()
        assert len(env.sends) == 3, type(exc)
        assert env.ctrl.cursor.pasted_count == 3 and env.ctrl._next_no() == 4, type(exc)
        assert "to_sticky_failed" in logs
        env.ctrl.stop()


def test_default_path_with_missing_pipe_does_not_raise_or_block():
    # send_to_sticky を差さない既定の経路(capture_process.post)。存在しないパイプでも戻る。
    env = base.Env(3)
    env.ctrl._send_to_sticky = None
    env.ctrl.start(str(env.manifest))
    env.ctrl.manifest.pipe = "traytools.test.nonexistent.pipe"
    env.paste()
    env.paste()
    assert len(env.sends) == 2 and env.ctrl._next_no() == 3
    env.ctrl.stop()


def test_fifo_continues_and_finishes_without_sticky():
    env = base.Env(2)
    env.ctrl._send_to_sticky = _raising(FileNotFoundError("gone"))
    env.ctrl.start(str(env.manifest))
    env.write(closed=True)           # 付箋が閉じた
    env.ctrl.refresh()
    env.paste()
    env.paste()
    assert len(env.sends) == 2
    assert not env.ctrl.active       # auto_finish: 全部貼って終わる


def test_overlapping_deferred_pastes_send_once():
    env = base.Env(4, settings={"rapture_fifo": {"clip_settle_ms": 150}})
    later = []
    env.ctrl._later = lambda ms, fn: later.append(fn)
    logs = []
    orig = env.ctrl._log
    env.ctrl._log = lambda kind, **f: (logs.append(kind), orig(kind, **f))[1]
    env.ctrl.start(str(env.manifest))
    for _ in range(4):               # 止まっている間に溜まった4回分の貼り付け要求
        env.ctrl._schedule(env.ctrl._gen)
    assert env.sends == [] and len(later) == 4
    pending = list(later)
    later.clear()
    for fn in pending:               # 止まりが解けて一斉に走る
        fn()
    assert len(env.sends) == 1, env.sends
    assert env.ctrl.cursor.pasted_count == 1 and env.ctrl._next_no() == 2
    assert logs.count("deferred_superseded") == 3


def test_scan_code_reuses_one_windll():
    # Ctrl+V のたびに WinDLL を作ると、ctypes の循環ゴミを GC が拾うときにプロセスが落ちることがあった
    # (tests/test_rapture_fifo.py が GC のタイミング次第で Segmentation fault)。作るのは最大1回。
    import ctypes
    import safe_input
    made = []
    orig = ctypes.WinDLL.__init__

    def counting(self, *a, **k):
        made.append(a)
        orig(self, *a, **k)
    ctypes.WinDLL.__init__ = counting
    try:
        safe_input._scan_user32 = None
        for _ in range(20):
            safe_input._scan_code(0x56)
    finally:
        ctypes.WinDLL.__init__ = orig
    assert len(made) <= 1, made


def main():
    tests = [(n, f) for n, f in globals().items() if n.startswith("test_") and callable(f)]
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
    shutil.rmtree(base.TMP, ignore_errors=True)
    os._exit(1 if failed else 0)


if __name__ == "__main__":
    main()
