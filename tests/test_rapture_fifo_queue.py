# tests/test_rapture_fifo_queue.py
# Rapture FIFO の「連打の取りこぼし対策」と診断ログのテスト。
#   - 処理中に来た Ctrl+V は捨てずに順番待ちにして、1つずつ貼る(上限あり・超えた分は捨てる)
#   - 押しっぱなし(up を挟まない down)は積まない
#   - 1回貼ってから次を載せるまでの最小間隔(待ち時間はタイマーに回す)
#   - 止める・位置を動かす・失敗したときは待ちを破棄する
#   - rapture_fifo.log の行・止められること・世代ローテーション・書けなくても落ちないこと
#   - 既定の FifoPasteHook(クリップボード FIFO)は従来どおり処理中の連打を捨てる
# フックは本物の FifoPasteHook に偽の keyboard とクロックを渡して直接叩く(実キー入力は送らない)。
#
#   & "$env:USERPROFILE\.venvs\tray-tools\Scripts\python.exe" tests\test_rapture_fifo_queue.py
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

from PySide6.QtWidgets import QApplication  # noqa: E402

import clipboard_fifo  # noqa: E402
import rapture_fifo  # noqa: E402
import rapture_fifo_log  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_rapture_fifo as base  # noqa: E402

faulthandler.dump_traceback_later(120, exit=True)
app = QApplication.instance() or QApplication(sys.argv)
TMP = Path(tempfile.mkdtemp(prefix="rapture_fifo_queue_test_"))


class Ev:
    def __init__(self, kind):
        self.event_type = kind


class FakeKb:
    def hook_key(self, key, handler, suppress=False):
        return lambda: None


class Clock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


class Rig:
    """本物の FifoPasteHook(偽 keyboard・偽クロック)+ 司令塔。貼り付けの要求は自分で処理する(処理中を作るため)。"""

    def __init__(self, frames=9, queue_max=3, min_interval=0, log=True, send_ok=True, settle=0, diag=False):
        self.clock = Clock()
        self.env = base.Env(frames, {"rapture_fifo": {"queue_max": queue_max, "min_interval_ms": min_interval,
                                                      "clip_settle_ms": settle, "log_enabled": log,
                                                      "diag": diag}})
        env = self.env
        self.log_path = TMP / f"fifo{len(list(TMP.iterdir()))}.log"
        self.later = []         # (待ち ms, 関数)
        self.requests = 0
        old = env.ctrl
        cfg = old.config
        self.hook = clipboard_fifo.FifoPasteHook(
            lambda: old.can_paste(), keyboard_module=FakeKb(), clock=self.clock,
            mods=lambda: (True, False, False, False), queue_limit=cfg["queue_max"],
            on_event=old._on_hook_event)
        self.hook.paste_requested.connect(lambda: setattr(self, "requests", self.requests + 1))
        old.hook = self.hook
        old._clock = self.clock
        old._later = lambda ms, fn: self.later.append((ms, fn))
        old._log_path = self.log_path
        env.send_ok = send_ok
        self.ctrl = old
        old.start(str(env.manifest))

    def press(self, advance=0.0, up=True):
        self.clock.t += advance
        blocked = self.hook._handler(Ev("down")) is False
        if up:
            self.hook._handler(Ev("up"))
        return blocked

    def serve(self):
        """握り潰した最初の要求を、本体のメインスレッドが処理する。"""
        assert self.requests == 1, self.requests
        self.requests = 0
        self.ctrl._on_paste_requested()

    def injected(self):
        """送り直した Ctrl+V の V が、フックに戻ってきて1回だけ通る(実機ではこうなる)。"""
        assert self.hook._handler(Ev("down")) is True
        assert self.hook._handler(Ev("up")) is True

    def log_text(self):
        return self.log_path.read_text(encoding="utf-8") if self.log_path.exists() else ""

    def pasted(self):
        return sorted(self.ctrl.cursor.pasted) if self.ctrl.cursor else None


def test_burst_while_busy_is_queued_up_to_limit():
    r = Rig(frames=9)
    assert r.press(up=True)                       # 1回目の要求(握り潰す)
    for _ in range(4):                            # 処理が終わる前にさらに4回押す
        assert r.press(0.05)
    assert r.hook.pending == 3                    # 上限(3)まで積み、あふれた1回は捨てる
    r.serve()
    assert r.pasted() == [1, 2, 3, 4]             # 1 + 3 = 4枚。捨てた分は貼られない
    assert r.hook.pending == 0 and r.hook._busy_since is None     # 終われば横取りを解く
    text = r.log_text()
    assert text.count(" key_queued ") == 3 and "key_drop reason=full" in text
    assert text.count(" paste no=") == 4 and "chip=4/9" in text
    r.ctrl.stop()


def test_three_presses_during_processing_paste_three_more():
    r = Rig(frames=9)
    r.press()
    for _ in range(3):
        r.press(0.04)
    r.serve()
    assert r.pasted() == [1, 2, 3, 4] and len(r.env.sends) == 4
    r.ctrl.stop()


def test_queue_disabled_drops_like_before():
    r = Rig(frames=5, queue_max=0)
    r.press()
    assert r.press(0.05) and r.hook.pending == 0
    r.serve()
    assert r.pasted() == [1]
    assert "key_drop reason=busy" in r.log_text()
    r.ctrl.stop()


def test_autorepeat_is_not_queued():
    r = Rig(frames=9)
    r.press(up=False)                             # 押しっぱなし: 最初の down
    for _ in range(6):                            # up を挟まない down(オートリピート)
        assert r.press(0.03, up=False)
    assert r.hook.pending == 0
    r.hook._handler(Ev("up"))
    r.serve()
    assert r.pasted() == [1]
    assert r.log_text().count("key_drop reason=repeat") == 1    # ログも押下1回につき1行
    r.ctrl.stop()


def test_min_interval_defers_next_paste_to_timer():
    r = Rig(frames=5, min_interval=120)
    r.press()
    r.serve()                                     # 最初は待たずに貼る
    assert r.pasted() == [1] and r.later == []
    r.injected()
    r.press(0.05)                                 # 50ms 後の次の要求
    assert r.requests == 1
    r.requests = 0
    r.ctrl._on_paste_requested()
    assert r.pasted() == [1] and len(r.later) == 1
    wait, fn = r.later.pop()
    assert 60 <= wait <= 80                       # 120ms - 50ms
    assert r.press(0.01)                          # 待っている間に押した分は順番待ちへ
    assert r.hook.pending == 1
    r.clock.t += 0.07
    fn()                                          # 待ち時間が済んだ → 2枚目を貼る
    assert r.pasted() == [1, 2]
    # 続けて待ち(1件)を処理する: まだ間隔が足りないので、また待つ
    assert len(r.later) == 1 and r.later[0][0] >= 100
    r.clock.t += 0.13
    r.later.pop()[1]()
    assert r.pasted() == [1, 2, 3] and r.hook.pending == 0 and r.hook._busy_since is None
    text = r.log_text()
    assert " wait ms=" in text and "since_last_ms=" in text
    r.ctrl.stop()


def test_clip_settle_waits_before_sending_and_stop_cancels():
    r = Rig(frames=5, settle=150)
    r.press()
    r.serve()
    assert r.env.sends == [] and r.pasted() == []          # 載せただけ。まだ Ctrl+V は送らない
    assert len(r.later) == 1 and r.later[0][0] == 150
    r.later.pop()[1]()                                     # 待ち時間が済んだ → 送って印を付ける
    assert len(r.env.sends) == 1 and r.pasted() == [1]
    assert "settle_ms=150" in r.log_text() and r.hook._busy_since is None
    r.injected()
    # 待っている間に止めたら、送らない
    r.press(0.5)
    r.requests = 0
    r.ctrl._on_paste_requested()
    stale = r.later.pop()[1]
    r.ctrl.stop()
    before = list(r.env.sends)
    stale()
    assert r.env.sends == before and not r.ctrl.active


def test_clip_settle_queue_runs_each_with_wait():
    r = Rig(frames=9, settle=100)
    r.press()
    r.press(0.01)
    r.press(0.01)
    assert r.hook.pending == 2
    r.serve()
    for expected in (1, 2, 3):
        assert len(r.later) == 1, expected
        r.later.pop()[1]()
        assert r.pasted() == list(range(1, expected + 1))
    assert r.hook.pending == 0 and r.hook._busy_since is None
    r.ctrl.stop()


def test_clip_settle_zero_is_synchronous_and_failure_drops():
    r = Rig(frames=5, settle=0)
    r.press()
    r.serve()
    assert r.pasted() == [1] and r.later == []
    assert "settle_ms=0" in r.log_text()
    r.ctrl.stop()
    r = Rig(frames=5, settle=100, send_ok=False)
    r.press()
    r.press(0.01)
    r.serve()
    r.later.pop()[1]()                                     # 送れない → 進めず、待ちも捨てる
    assert r.pasted() == [] and r.hook.pending == 0 and r.later == []
    r.ctrl.stop()


def test_stop_discards_pending_and_stale_timers():
    r = Rig(frames=9, min_interval=120)
    r.press()
    r.serve()
    r.injected()
    r.press(0.05)
    r.requests = 0
    r.ctrl._on_paste_requested()
    stale = r.later.pop()[1]
    r.press(0.01)
    r.press(0.01)
    assert r.hook.pending == 2
    r.ctrl.stop()                                 # 止めると待ちは破棄される
    assert r.hook.pending == 0
    before = list(r.env.sends)
    stale()                                       # 待っていた処理が後から来ても何もしない
    assert r.env.sends == before and not r.ctrl.active
    assert "pending_dropped count=2 why=stop" in r.log_text()


def test_skip_rewind_and_selection_keep_pending():
    # 選び直し(skip/rewind、付箋の選択)で、押した Ctrl+V の順番待ちを無言で捨てない(段階A。seek は段階Bで廃止)
    for action in ("skip", "rewind", "sel"):
        r = Rig(frames=9)
        r.press()
        r.press(0.01)
        r.press(0.01)
        assert r.hook.pending == 2
        if action == "sel":
            r.env.write(fifo=(5, 1))
            r.ctrl.refresh()
        else:
            {"skip": r.ctrl.skip, "rewind": r.ctrl.rewind}[action]()
        assert r.hook.pending == 2, action
        assert "pending_dropped" not in r.log_text(), action
        r.ctrl.stop()


def test_failure_drops_queue_instead_of_repeating():
    r = Rig(frames=9, send_ok=False)
    r.press()
    r.press(0.01)
    r.press(0.01)
    r.serve()
    assert len(r.env.sends) == 1                  # 失敗を待ちの分だけ繰り返さない
    assert r.pasted() == [] and r.hook.pending == 0 and r.hook._busy_since is None
    text = r.log_text()
    assert " send_failed no=1" in text and "why=failed" in text
    r.ctrl.stop()


def test_log_lines_and_switch():
    r = Rig(frames=3)
    r.press()
    r.serve()
    r.ctrl.skip()
    r.ctrl.rewind()
    r.ctrl.stop()
    text = r.log_text()
    for needle in (" start frames=3", " key_request gap_ms=-1", " paste no=1", "chip=1/3", " skip next=",
                   " rewind", " stop pasted="):
        assert needle in text, (needle, text)
    # 画像の中身・パスは書かない(コマの連番だけ)
    assert ".png" not in text and str(TMP) not in text
    # log_enabled=false なら書かない
    q = Rig(frames=2, log=False)
    q.press()
    q.serve()
    assert q.pasted() == [1] and not q.log_path.exists()
    q.ctrl.stop()


def test_log_rotation_and_failure_safety():
    path = TMP / "rot.log"
    for i in range(60):
        rapture_fifo_log.write("paste", {"no": i, "pad": "x" * 40}, path=path, max_bytes=800, generations=2)
    assert path.exists() and path.with_name("rot.log.1").exists() and path.with_name("rot.log.2").exists()
    assert not path.with_name("rot.log.3").exists()
    assert path.stat().st_size <= 800 + 200
    # 書けない場所(ディレクトリを指す)でも例外を投げない
    rapture_fifo_log.write("x", {"a": 1}, path=TMP)
    rapture_fifo_log.write("x", {"a": "改行\nあり"}, path=TMP / "nl.log")
    assert (TMP / "nl.log").read_text(encoding="utf-8").count("\n") == 1
    assert Path(rapture_fifo_log.LOG_PATH).name == "rapture_fifo.log"


def test_default_hook_still_drops_busy_presses():
    # クリップボード FIFO が使う既定の FifoPasteHook は、処理中の連打を従来どおり捨てる
    clock = Clock()
    hook = clipboard_fifo.FifoPasteHook(lambda: True, keyboard_module=FakeKb(), clock=clock,
                                        mods=lambda: (True, False, False, False))
    emitted = []
    hook.paste_requested.connect(lambda: emitted.append(1))
    assert hook._handler(Ev("down")) is False and emitted == [1]
    hook._handler(Ev("up"))
    clock.t += 0.05
    assert hook._handler(Ev("down")) is False and emitted == [1] and hook.pending == 0
    hook._handler(Ev("up"))
    hook.finish()
    clock.t += 0.05
    assert hook._handler(Ev("down")) is False and emitted == [1, 1]


def test_sources():
    root = Path(__file__).resolve().parent.parent
    for name in ("rapture_fifo_log.py", "rapture_fifo.py", "clipboard_fifo.py"):
        assert b"\r" not in (root / name).read_bytes(), name
    fifo = (root / "rapture_fifo.py").read_text(encoding="utf-8")
    assert "suppress" not in fifo.replace("suppress は", "")   # Ctrl 入りの suppress を足していない
    assert "rapture_fifo.log" in (root / "rapture_fifo_log.py").read_text(encoding="utf-8")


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
