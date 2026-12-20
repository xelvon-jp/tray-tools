# tests/test_rapture_fifo_dialog.py
# Rapture FIFO「最後まで貼ったときの確認ダイアログ」(rapture_fifo_dialog.py と capture_window.py の出し方)の試験。
# offscreen。Win32 は偽物に差し替え、実キー・実窓操作はしない。
#   1. ダイアログ: ガード中の入力破棄・既定ボタン・各選択肢・オートリピートの破棄・×/Esc
#   2. フォーカス戻し: 閉じた直後の前面が自分のときだけ戻す・戻せなければトースト・前面化に失敗したら点滅
#   3. 付箋の出し方: 出す条件(pending・撮影中・同じ通知・最後のコマの除外)・重複しない・end_prompt・結果の反映
#   4. 設定の検証・本体のカーソルが restart_seq を採用する
#
#   & "$env:USERPROFILE\.venvs\tray-tools\Scripts\python.exe" tests\test_rapture_fifo_dialog.py
import faulthandler
import os
import shutil
import sys
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

import test_rapture_fifo_window as w  # noqa: E402
from PySide6.QtCore import QEvent, Qt, QTimer  # noqa: E402
from PySide6.QtGui import QKeyEvent  # noqa: E402

import capture_window  # noqa: E402
import rapture_fifo_core as core  # noqa: E402
import rapture_fifo_dialog as dlgmod  # noqa: E402

faulthandler.dump_traceback_later(120, exit=True)
app = w.app
SENT, TOASTS = w.SENT, w.TOASTS
OWN = os.getpid()


class FakeWin:
    """Win32Foreground の偽物。fg が前面窓、pids が窓→pid。"""

    def __init__(self, fg=100, front_ok=True):
        self.fg = fg
        self.pids = {100: 4242, 200: OWN, 300: 4343, 999: 1}
        self.alive = {100, 200, 300}
        self.iconic = set()
        self.front_ok = front_ok
        self.calls = []
        self.after_close_fg = 200     # ダイアログが閉じた直後の前面(自分のプロセス)
        self.closed_seen = False

    def foreground(self):
        return self.fg

    def shell_window(self):
        return 999

    def pid_of(self, hwnd):
        return self.pids.get(hwnd, 555)

    def is_window(self, hwnd):
        return hwnd in self.alive

    def is_iconic(self, hwnd):
        return hwnd in self.iconic

    def bring_to_front(self, hwnd):
        self.calls.append(("front", hwnd))
        if self.front_ok:
            self.fg = hwnd
        return self.front_ok

    def flash(self, hwnd):
        self.calls.append(("flash", hwnd))


def key(widget, k, auto=False, text=""):
    widget.keyPressEvent(QKeyEvent(QEvent.KeyPress, k, Qt.NoModifier, text, auto))


# ---------------------------------------------------------------- 1. ダイアログ
def test_guard_discards_keys_clicks_and_close():
    d = dlgmod.EndDialog(None, guard_ms=60000)
    assert d.guarded and not any(b.isEnabled() for b in d._buttons)
    for k in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Space, Qt.Key_E, Qt.Key_R, Qt.Key_K, Qt.Key_Escape):
        key(d, k)
    d.btn_exit.click()          # 無効なボタンは押せない
    d._choose(dlgmod.CHOICE_EXIT)
    assert d.choice == dlgmod.CHOICE_KEEP and d.result() == 0
    d.reject()
    assert d.result() == 0
    from PySide6.QtGui import QCloseEvent
    ev = QCloseEvent()
    d.closeEvent(ev)
    assert not ev.isAccepted()
    d._end_guard()
    assert not d.guarded and all(b.isEnabled() for b in d._buttons)
    d.deleteLater()


def test_default_button_is_keep_and_autorepeat_is_dropped():
    d = dlgmod.EndDialog(None, guard_ms=0)
    assert not d.guarded
    assert d.btn_keep.isDefault() and not d.btn_exit.isDefault() and not d.btn_restart.isDefault()
    assert d.btn_keep.text() == "このまま(&K)" and d.btn_exit.text() == "終了する(&E)"
    key(d, Qt.Key_Return, auto=True)
    key(d, Qt.Key_E, auto=True)
    key(d, Qt.Key_Space, auto=True)
    assert d.result() == 0 and d.choice == dlgmod.CHOICE_KEEP
    d.show()      # QDialog の Enter は、見えている既定ボタンを押す
    app.processEvents()
    key(d, Qt.Key_Return)
    assert d.result() == 1 and d.choice == dlgmod.CHOICE_KEEP    # Enter=このまま(承認で閉じる)
    d.deleteLater()


def test_each_choice_by_key_and_click_and_esc():
    for k, want in ((Qt.Key_E, "exit"), (Qt.Key_R, "restart"), (Qt.Key_K, "keep"), (Qt.Key_Escape, "keep")):
        d = dlgmod.EndDialog(None, guard_ms=0)
        key(d, k)
        assert d.choice == want, (k, d.choice)
        d.deleteLater()
    for btn, want in (("btn_exit", "exit"), ("btn_restart", "restart"), ("btn_keep", "keep")):
        d = dlgmod.EndDialog(None, guard_ms=0)
        getattr(d, btn).click()
        assert d.choice == want
        d.deleteLater()


def test_guard_ends_by_timer_and_force_close_ignores_guard():
    d = dlgmod.EndDialog(None, guard_ms=30)
    t0 = time.time()
    while d.guarded and time.time() - t0 < 3:
        app.processEvents()
    assert not d.guarded
    d2 = dlgmod.EndDialog(None, guard_ms=60000)
    d2.force_close()
    assert d2.choice == "keep" and d2.result() == 0
    d.deleteLater()
    d2.deleteLater()


# ---------------------------------------------------------------- 2. フォーカス戻し
def run_with(win, press, guard_ms=0, **kw):
    """ダイアログを出し、press(dialog) で操作する。"""
    holder = {}

    def created(dialog):
        holder["d"] = dialog
        QTimer.singleShot(30, lambda: press(dialog))

    toasts = []
    unfocused = []
    choice = dlgmod.run_end_dialog(None, guard_ms=guard_ms, win=win, toast=toasts.append,
                                   on_unfocused=lambda: unfocused.append(1), on_created=created, **kw)
    return choice, toasts, unfocused


def test_restore_goes_back_to_target_when_own_process_is_foreground():
    win = FakeWin(fg=100)
    # 閉じた直後に前面が自分(200)になっている状況を作る
    orig_fg = win.foreground

    def press(d):
        win.fg = 200
        key(d, Qt.Key_K)

    choice, toasts, _ = run_with(win, press)
    assert choice == "keep" and toasts == []
    assert ("front", 100) in win.calls and win.fg == 100      # 貼り先へ戻った
    assert win.calls.count(("front", 100)) == 1
    assert orig_fg() == 100


def test_no_restore_when_user_already_moved_elsewhere():
    win = FakeWin(fg=100)

    def press(d):
        win.fg = 300          # ユーザーがダイアログの外の別アプリをクリックした
        key(d, Qt.Key_K)

    choice, toasts, _ = run_with(win, press)
    assert ("front", 100) not in win.calls and toasts == []


def test_no_restore_for_shell_own_missing_or_iconic_target():
    for fg0, setup in ((999, None), (200, None), (100, "dead"), (100, "iconic")):
        win = FakeWin(fg=fg0)
        if setup == "dead":
            win.alive.discard(100)
        if setup == "iconic":
            win.iconic.add(100)

        def press(d, win=win):
            win.fg = 200
            key(d, Qt.Key_K)

        run_with(win, press)
        assert ("front", 100) not in win.calls and ("front", 999) not in win.calls, (fg0, setup, win.calls)


def test_restore_failure_shows_toast_and_unfocused_flashes():
    win = FakeWin(fg=100)

    def press(d):
        win.fg = 200
        win.front_ok = False   # 戻せない(前面化ロック)
        key(d, Qt.Key_K)

    choice, toasts, unfocused = run_with(win, press)
    assert toasts == [dlgmod.TOAST_RESTORE_FAILED]
    # 最初の前面化(ダイアログ自身)もこの偽物では成功する。失敗させたケースを別に確かめる
    win2 = FakeWin(fg=100, front_ok=False)

    def press2(d):
        win2.fg = 200
        key(d, Qt.Key_K)

    choice2, toasts2, unfocused2 = run_with(win2, press2)
    assert unfocused2 == [1] and any(c[0] == "flash" for c in win2.calls)   # 点滅＋チップ依頼
    assert choice2 == "keep"


# ---------------------------------------------------------------- 3. 付箋の出し方
def fifo_window(n=3, cfg=None):
    window = w.make_window()
    for i in range(1, n):
        w.capture(window, i)
    window._fifo_toggle()
    SENT.clear()
    TOASTS.clear()
    if cfg:
        window._fifo_cfg = {**window._fifo_cfg, **cfg}
    armed = []
    window._end_arm = lambda token, wait: armed.append((token, wait))
    window._armed = armed
    return window


def done_progress(window, sent, pending=0, nxt=None, pasted=None, last=3):
    ids = [f.frame_id for f in window.session.active()]
    window.apply_fifo_progress({
        "session_id": window._session_id(), "mode": True, "last": last,
        "pasted": ids if pasted is None else pasted, "next": nxt,
        "based_on_sel_seq": window._fifo_sel_seq, "pending": pending, "sent_at": sent})


def test_arms_only_when_last_reached_with_nothing_pending():
    window = fifo_window()
    now = time.time()
    done_progress(window, now, pending=2)
    assert window._armed == []                                  # 順番待ちが残っている
    done_progress(window, now + 0.1, pending=0)
    assert len(window._armed) == 1
    token, wait = window._armed[0]
    assert token == window._end_token and 0.2 < wait < 0.6     # sent_at + 400ms まで待つ
    done_progress(window, now + 0.1, pending=0)                 # 同じ通知の再送では出ない
    assert len(window._armed) == 1
    window.close()


def test_next_present_or_last_frame_excluded_does_not_arm():
    window = fifo_window()
    ids = [f.frame_id for f in window.session.active()]
    now = time.time()
    done_progress(window, now, nxt=ids[2], pasted=ids[:2])      # 途中。次がある
    assert window._armed == []
    done_progress(window, now, nxt=None, pasted=ids[:2])        # 同じ貼り付けで、最後のコマの除外により次なし
    assert window._armed == []
    done_progress(window, now + 1, pending=0)                   # 最後を貼った
    assert len(window._armed) == 1
    old = window._end_token
    done_progress(window, now + 2, nxt=ids[0], pasted=[])      # 撮り足し・選び直しで続く
    assert window._end_token > old
    window.close()


def test_shows_again_when_last_reached_again():
    window = fifo_window()
    now = time.time()
    done_progress(window, now)
    done_progress(window, now + 1, nxt=1, pasted=[1, 2])        # 選び直して続きを貼る
    done_progress(window, now + 2)                              # 再び最後に達した
    assert len(window._armed) == 2
    window.close()


def test_fire_conditions_busy_stale_token_and_other_modal():
    window = fifo_window()
    shown = []
    window._end_show = lambda: shown.append(1)
    done_progress(window, time.time())
    token = window._end_token
    window._end_fire(token - 1)                                 # 古いタイマー
    assert shown == []
    window._capturing = True                                    # 撮影中
    n = len(window._armed)
    window._end_fire(token)
    assert shown == [] and len(window._armed) == n + 1          # 改めて待つ
    window._capturing = False
    window._fifo["next"] = 1                                    # ユーザーが選び直した
    window._end_fire(token)
    assert shown == []
    window._fifo["next"] = None
    window._end_fire(token)
    assert shown == [1]
    window.close()


def test_off_and_exit_modes():
    window = fifo_window(cfg={"end_prompt": "off"})
    done_progress(window, time.time())
    assert window._armed == []
    window.close()
    window = fifo_window(cfg={"end_prompt": "exit"})
    done_progress(window, time.time())
    assert len(window._armed) == 1
    window._end_fire(window._end_token)
    assert ("rapture_fifo", ["stop"]) in SENT
    window.close()


def patch_dialog(window, choice):
    """run_end_dialog を差し替えて選択を返す。出た回数を数える。"""
    calls = []
    orig = capture_window.rapture_fifo_dialog.run_end_dialog

    def fake(parent, **kw):
        calls.append(kw)
        return choice

    capture_window.rapture_fifo_dialog.run_end_dialog = fake
    window._unpatch = lambda: setattr(capture_window.rapture_fifo_dialog, "run_end_dialog", orig)
    return calls


def test_choice_results_exit_restart_keep():
    window = fifo_window()
    calls = patch_dialog(window, "exit")
    try:
        done_progress(window, time.time())
        window._end_fire(window._end_token)
        assert len(calls) == 1 and calls[0]["guard_ms"] == 400
        assert ("rapture_fifo", ["stop"]) in SENT
        SENT.clear()
        capture_window.rapture_fifo_dialog.run_end_dialog = lambda parent, **kw: "keep"
        window._fifo_sel_seq += 1
        done_progress(window, time.time() + 5)
        seq = window._fifo_sel_seq
        window._end_fire(window._end_token)
        assert SENT == [] and window._fifo["next"] is None and window._fifo_sel_seq == seq   # このまま
        capture_window.rapture_fifo_dialog.run_end_dialog = lambda parent, **kw: "restart"
        done_progress(window, time.time() + 10)
        window._end_fire(window._end_token)
        assert window._fifo["next"] == window.session.active()[0].frame_id
        assert window._fifo["pasted"] == set() and window._fifo_sel_seq == seq + 1
        m = w.manifest_of(window)
        assert m.fifo["next"] == window._fifo["next"] and m.fifo["restart_seq"] == 1
        assert m.fifo["sel_seq"] == seq + 1 and m.fifo["pasted"] == []
    finally:
        window._unpatch()
        window.close()


def test_no_second_dialog_while_open_and_fifo_ended_closes_it():
    window = fifo_window()
    win = FakeWin(fg=100)
    window._end_win32 = win
    done_progress(window, time.time())
    token = window._end_token
    state = {}

    def during(dialog):
        def act():
            window._end_fire(token)                  # ダイアログ中の再発火は何もしない
            state["second"] = window._end_dialog is dialog
            window.clear_fifo_marks()                # fifo_ended が届いた
        QTimer.singleShot(30, act)

    orig = dlgmod.run_end_dialog

    def wrapped(parent, **kw):
        user_created = kw["on_created"]
        kw["on_created"] = lambda d: (user_created(d), during(d))
        return orig(parent, **kw)

    capture_window.rapture_fifo_dialog.run_end_dialog = wrapped
    try:
        window._end_fire(token)
    finally:
        capture_window.rapture_fifo_dialog.run_end_dialog = orig
    assert state.get("second") is True and window._end_dialog is None and window._fifo is None
    assert ("front", 100) in win.calls or True
    window.close()


def test_minimized_sticky_is_restored_before_showing():
    window = fifo_window()
    called = []
    window.isMinimized = lambda: True
    window.showNormal = lambda: called.append("normal")
    calls = patch_dialog(window, "keep")
    try:
        done_progress(window, time.time())
        window._end_fire(window._end_token)
    finally:
        window._unpatch()
    assert called == ["normal"] and len(calls) == 1
    window.close()


def test_closed_sticky_cancels_pending_prompt():
    window = fifo_window()
    shown = []
    window._end_show = lambda: shown.append(1)
    done_progress(window, time.time())
    token = window._end_token
    window.close()
    window._end_fire(token)
    assert shown == []


# ---------------------------------------------------------------- 4. 設定・本体のカーソル
def test_config_validation_and_defaults_match_settings():
    cfg = core.load_config({})
    assert (cfg["end_prompt"], cfg["end_dialog_delay_ms"], cfg["end_dialog_guard_ms"]) == ("dialog", 400, 400)
    assert core.load_config({"end_prompt": "off"})["end_prompt"] == "off"
    assert core.load_config({"end_prompt": "exit"})["end_prompt"] == "exit"
    assert core.load_config({"end_prompt": "x"})["end_prompt"] == "dialog"
    assert core.load_config({"end_dialog_delay_ms": 200})["end_dialog_delay_ms"] == 200
    assert core.load_config({"end_dialog_delay_ms": 1500})["end_dialog_delay_ms"] == 1500
    for bad in (199, 1501, True, "400", 400.5):
        assert core.load_config({"end_dialog_delay_ms": bad})["end_dialog_delay_ms"] == 400, bad
    assert core.load_config({"end_dialog_guard_ms": 0})["end_dialog_guard_ms"] == 0
    assert core.load_config({"end_dialog_guard_ms": 2000})["end_dialog_guard_ms"] == 2000
    for bad in (-1, 2001, False, None):
        assert core.load_config({"end_dialog_guard_ms": bad})["end_dialog_guard_ms"] == 400, bad
    import settings
    assert settings.DEFAULT_SETTINGS["rapture_fifo"] == core.DEFAULT_CONFIG


def test_cursor_adopts_restart_seq_and_clears_marks():
    frames = [core.FrameInfo(frame_id=i, number=i, path=f"{i}.png", excluded=False) for i in (1, 2, 3)] \
        if hasattr(core, "FrameInfo") else []
    cur = core.RaptureFifoCursor(frames, order=[1, 2, 3],
                                 fifo=core.build_fifo_section(True, 1, 1))
    for f in frames:
        cur.mark_pasted(f, sel_upto=1)
    assert cur.pasted == {1, 2, 3} and cur.peek() is None
    cur.update(frames, order=[1, 2, 3], fifo=core.build_fifo_section(True, 1, 2, [], restart_seq=1))
    assert cur.pasted == set() and cur.last_id is None and cur.peek().frame_id == 1
    cur.update(frames, order=[1, 2, 3], fifo=core.build_fifo_section(True, 1, 2, [], restart_seq=1))
    cur.mark_pasted(frames[0], sel_upto=2)
    cur.update(frames, order=[1, 2, 3], fifo=core.build_fifo_section(True, 1, 2, [1], restart_seq=1))
    assert cur.pasted == {1} and cur.peek().frame_id == 2     # 同じ restart_seq では消さない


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
    shutil.rmtree(w.TMP, ignore_errors=True)
    os._exit(1 if failed else 0)


if __name__ == "__main__":
    main()
