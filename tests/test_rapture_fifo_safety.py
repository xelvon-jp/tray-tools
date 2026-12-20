# tests/test_rapture_fifo_safety.py
# Rapture FIFO「段階A: 安全網」の試験(offscreen・偽の部品。実キー・本物のフック・クリップボードには触れない)。
#   1. 付箋・本体が前面のとき Ctrl+V を横取りしない(フックの may_intercept / 司令塔の pid 判定 / 付箋への一言)
#   2. 停止で「処理中」を必ず解く
#   3. 貼る直前の待ち(clip_settle_ms)の最中に付箋の選択/skip/rewind が来ても、その1枚は貼り切る
#   4. 全部貼った後の Ctrl+V は、クリップボードが私たちの載せたままなら握り潰す(二重貼り防止)
#   (連番を詰める禁止は test_rapture_fifo_window.py、二重貼り防止の serial は test_rapture_fifo_sticky_gone.py)
#
#   & "$env:USERPROFILE\.venvs\tray-tools\Scripts\python.exe" tests\test_rapture_fifo_safety.py
import faulthandler
import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

import clipboard_fifo  # noqa: E402
import capture_process  # noqa: E402
import test_rapture_fifo as base  # noqa: E402
import test_rapture_fifo_queue as q  # noqa: E402

faulthandler.dump_traceback_later(120, exit=True)
app = base.app


def make_hook(may_intercept=None, can_paste=lambda: True):
    clock = q.Clock()
    events = []
    hook = clipboard_fifo.FifoPasteHook(
        can_paste, keyboard_module=q.FakeKb(), clock=clock, mods=lambda: (True, False, False, False),
        queue_limit=3, on_event=lambda kind, **f: events.append(kind), may_intercept=may_intercept)
    requests = []
    hook.paste_requested.connect(lambda: requests.append(1))
    return hook, events, requests, clock


# ---------------- 1. 前面が付箋・本体なら横取りしない ----------------
def test_hook_passes_ctrl_v_when_may_intercept_false():
    own = [True]
    hook, events, requests, clock = make_hook(may_intercept=lambda: not own[0])
    assert hook._handler(q.Ev("down")) is True       # 通す(握り潰さない)
    assert hook._handler(q.Ev("up")) is True
    assert requests == [] and hook._busy_since is None and hook.pending == 0
    assert events == ["pass_own_window"]
    own[0] = False                                   # 貼り先が前面になれば、いつもどおり横取り
    clock.t += 1
    assert hook._handler(q.Ev("down")) is False
    assert requests == [1] and hook._busy_since is not None


def test_hook_default_and_failing_may_intercept_keep_old_behaviour():
    hook, events, requests, _ = make_hook()          # 既定(クリップボード FIFO と同じ): 常に横取り
    assert hook._handler(q.Ev("down")) is False and requests == [1] and "pass_own_window" not in events

    def boom():
        raise RuntimeError("x")
    hook, events, requests, _ = make_hook(may_intercept=boom)   # 判定が壊れたら従来どおり横取り
    assert hook._handler(q.Ev("down")) is False and requests == [1]


def test_hook_passes_even_while_busy_and_plain_v_unchanged():
    hook, events, requests, clock = make_hook(may_intercept=lambda: False)
    assert hook._handler(q.Ev("down")) is True and hook._busy_since is None
    hook._mods = lambda: (False, False, False, False)  # Ctrl 無しの V は元から通る
    assert hook._handler(q.Ev("down")) is True and "pass_own_window" not in events[1:]


def test_controller_pid_decision_and_refresh():
    fg = [0]
    own = [[4242]]
    env = base.Env(3)
    ctrl = rapture_fifo_make(env, fg, own)
    ctrl._refresh_own_pids()
    assert ctrl._may_intercept() is True             # 前面が取れない(0)→従来どおり横取り
    fg[0] = os.getpid()
    assert ctrl._may_intercept() is False            # 本体自身(ダイアログ含む)
    fg[0] = 4242
    assert ctrl._may_intercept() is False            # 付箋
    fg[0] = 999
    assert ctrl._may_intercept() is True             # 貼り先
    own[0] = [4242, 999]                             # 付箋が増えた → 再列挙で追従
    ctrl._refresh_own_pids()
    assert ctrl._may_intercept() is False
    ctrl.stop()


def rapture_fifo_make(env, fg, own):
    ctrl = env.ctrl
    ctrl._foreground_pid = lambda: fg[0]
    ctrl._own_pids_fn = lambda: own[0]
    return ctrl


def test_own_window_hint_goes_to_sticky_once_per_interval():
    env = base.Env(3)
    ctrl = env.ctrl
    clock = q.Clock()
    ctrl._clock = clock
    ctrl.start(str(env.manifest))
    env.sticky.clear()
    ctrl._on_own_window_key()
    ctrl._on_own_window_key()                        # 3秒以内の2回目は出さない
    toasts = [a for p, c, a in env.sticky if c == "toast"]
    assert len(toasts) == 1 and "クリックしてから Ctrl+V" in toasts[0][0]
    assert env.sticky[0][0] == base.PIPE
    clock.t += 3.5
    ctrl._on_own_window_key()
    assert len([1 for p, c, a in env.sticky if c == "toast"]) == 2
    ctrl.stop()
    env.sticky.clear()
    ctrl._on_own_window_key()                        # 止まっていれば何も送らない
    assert env.sticky == []


def test_hook_event_reaches_main_thread_signal():
    env = base.Env(3)
    got = []
    env.ctrl._own_window_key.connect(lambda: got.append(1))
    env.ctrl._on_hook_event("pass_own_window")
    app.processEvents()
    assert got == [1]


def test_sticky_toast_command():
    shown = []
    old = capture_process.show_toast
    capture_process.show_toast = lambda text, *a, **k: shown.append(text)
    try:
        capture_process._dispatch("toast", ["Rapture FIFO\n貼り先をクリック"], None)
        capture_process._dispatch("toast", [], None)
        capture_process._dispatch("toast", [123], None)
    finally:
        capture_process.show_toast = old
    assert shown == ["Rapture FIFO\n貼り先をクリック"]


# ---------------- 2. 停止で処理中を解く ----------------
def test_stop_releases_busy_even_with_deferred_paste():
    r = q.Rig(frames=5, settle=150)
    r.press()
    r.serve()                                        # 載せて clip_settle_ms の待ちに入る
    assert len(r.later) == 1 and r.hook._busy_since is not None
    stale = r.later.pop()[1]
    r.ctrl.stop()
    assert r.hook._busy_since is None                # 最大1.5秒の処理中が残らない
    before = len(r.env.sends)
    stale()                                          # 待っていた処理が後から来ても貼らない
    assert len(r.env.sends) == before and r.hook._busy_since is None
    assert "deferred_dropped no=1" in r.log_text()


def test_stale_deferred_after_restart_does_not_clear_new_busy():
    r = q.Rig(frames=5, settle=150)
    r.press()
    r.serve()
    stale = r.later.pop()[1]
    r.ctrl.stop()
    r.ctrl.start(str(r.env.manifest))                # すぐ始め直す
    r.clock.t += 1
    r.press()
    assert r.hook._busy_since is not None            # 新しい貼り付けが処理中
    stale()                                          # 古い待ちは新しい処理中を解かない
    assert r.hook._busy_since is not None
    assert r.pasted() == []
    r.ctrl.stop()


# ---------------- 3. 選び直しで押した Ctrl+V が消えない ----------------
def test_in_flight_paste_survives_skip_rewind_and_selection():
    for action in ("sel", "skip", "rewind"):
        r = q.Rig(frames=9, settle=150)
        r.press()
        r.serve()                                    # 1 を載せて待ち中
        assert len(r.later) == 1
        if action == "sel":
            r.env.write(fifo=(5, 1))                 # 待ち中に付箋が 5 を選んだ(段階B: seek の代わり)
            r.ctrl.refresh()
        else:
            {"skip": r.ctrl.skip, "rewind": r.ctrl.rewind}[action]()
        r.later.pop()[1]()                           # 待ちが明ける
        assert len(r.env.sends) == 1, action         # 押した Ctrl+V は貼り切る(無言で消えない)
        assert r.hook._busy_since is None, action
        assert "paste no=1" in r.log_text(), action
        if action == "sel":                          # 貼り切った1枚には印が付き、次は付箋の選択(5)
            assert r.ctrl.cursor.peek().frame_id == 5 and r.pasted() == [1]
        r.ctrl.stop()


def test_pending_presses_continue_from_new_selection():
    r = q.Rig(frames=9, settle=150)
    r.press()
    r.press(0.01)                                    # 順番待ちに1回
    r.serve()
    r.env.write(fifo=(5, 1))                         # 付箋が 5 を選んだ
    r.ctrl.refresh()
    r.later.pop()[1]()                               # 1 を貼り切る → 続けて順番待ちを処理
    r.later.pop()[1]()                               # 次の待ち明け: 付箋が選んだ 5
    assert len(r.env.sends) == 2 and r.pasted() == [1, 5]
    r.ctrl.stop()


# ---------------- 4. 全部貼った後の Ctrl+V ----------------
def paste_all(env, n):
    for _ in range(n):
        env.paste()


def test_after_all_pasted_ctrl_v_is_swallowed_while_clipboard_is_ours():
    env = base.Env(2)
    env.ctrl.start(str(env.manifest))
    paste_all(env, 2)
    sends = len(env.sends)
    assert env.ctrl.can_paste()                      # モード中は握り潰す(貼るか・何もしないかは paste で決める)
    env.paste()                                      # 握り潰した要求の後始末
    assert len(env.sends) == sends and env.ctrl.cursor.pasted == {1, 2}   # 最後の画像を二重に貼らない
    assert any("全部貼り終えました" in m for t, m in env.notes)
    # 別の物をコピーした(通し番号が進んだ) → 普通の Ctrl+V を通す
    env.seq += 1
    env.paste()                                      # 握り潰した要求は、送り直して普通に貼る
    assert len(env.sends) == sends + 1
    env.ctrl.stop()


def test_clip_seq_resets_on_start_and_stop():
    env = base.Env(1)
    env.ctrl.start(str(env.manifest))
    env.paste()
    assert env.ctrl._put_seq == 100
    env.ctrl.stop()
    assert env.ctrl._put_seq == -1 and not env.ctrl.can_paste()


def test_double_paste_guard_regression_exists():
    # 前回の serial 方式(_finish_deferred)の回帰試験が残っていること
    text = (Path(__file__).resolve().parent / "test_rapture_fifo_sticky_gone.py").read_text(encoding="utf-8")
    assert "deferred_superseded" in text


def main():
    tests = [(name, fn) for name, fn in globals().items() if name.startswith("test_") and callable(fn)]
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
    return 1 if failed else 0


if __name__ == "__main__":
    code = main()
    import shutil
    shutil.rmtree(base.TMP, ignore_errors=True)
    sys.exit(code)
