# tests/test_rapture_fifo_diag.py
# Rapture FIFO の貼り付け後診断(diag 行)のテスト。Win32 は偽物に差し替える。キー入力は送らない。
#   & "$env:USERPROFILE\.venvs\tray-tools\Scripts\python.exe" tests\test_rapture_fifo_diag.py
import os
import re
import shutil
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_rapture_fifo_queue as q  # noqa: E402  (QApplication・Rig・TMP を共有)

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import rapture_fifo_core as core  # noqa: E402
import rapture_fifo_diag  # noqa: E402


class FakeWin:
    def __init__(self, **kw):
        self.seq = 100
        self.fail = set(kw.pop("fail", ()))
        self.opener = kw.pop("opener", 0)
        self.calls = 0

    def _chk(self, name):
        self.calls += 1
        if name in self.fail:
            raise OSError(name)

    def foreground(self):
        self._chk("fg"); return 11

    def exe(self, hwnd):
        self._chk("exe"); return {11: "EXCEL.EXE", 22: "ditto.exe", 33: "tray.exe"}.get(hwnd, "")

    def title(self, hwnd):
        self._chk("title"); return 'Book1 - "Excel" ' + "x" * 50

    def is_hung(self, hwnd):
        self._chk("hung"); return False

    def clip_seq(self):
        self._chk("seq"); return self.seq

    def clipboard_open_window(self):
        self._chk("open"); return self.opener

    def clipboard_owner(self):
        self._chk("owner"); return 33

    def has_format(self, fmt):
        self._chk("fmt"); return fmt in (8, 17, "PNG")


def rig(frames=4, **kw):
    r = q.Rig(frames=frames, **kw)
    r.fake = FakeWin()
    r.ctrl._diag_win = r.fake
    return r


def paste_one(r):
    r.press()
    r.serve()


def fire(r, ms):
    due = [(m, f) for m, f in r.later if m == ms]
    r.later[:] = [(m, f) for m, f in r.later if m != ms]
    for _, f in due:
        f()


def diag_lines(r):
    return [l for l in r.log_text().splitlines() if " diag " in l]


def test_two_lines_per_paste():
    r = rig()
    paste_one(r)
    assert sorted(m for m, _ in r.later) == [300, 1500]   # 待たずにタイマーへ回すだけ
    assert diag_lines(r) == []                            # 貼った時点では何も書かない
    r.fake.seq = 101                                      # 載せた後に1回書き換えられた
    r.clock.t += 0.31
    fire(r, 300)
    r.clock.t += 1.2
    fire(r, 1500)
    ls = diag_lines(r)
    assert len(ls) == 2, ls
    assert " diag no=1 t=300 main_lag_ms=10 " in ls[0] and " diag no=1 t=1500 main_lag_ms=" in ls[1]
    for l in ls:
        assert "fg_exe=EXCEL.EXE" in l and "fg_hung=0" in l and "clip_seq_delta=1" in l
        assert "clip_open_by=- " in l and "clip_owner=tray.exe" in l and "fmts=DIB+DIBV5+PNG" in l
        assert "superseded" not in l
    title = re.search(r'fg_title="([^"]*)"', ls[0]).group(1)
    assert len(title) <= 30
    print(ls[0])
    r.ctrl.stop()


def test_diag_false_adds_nothing():
    r = q.Rig(frames=2)
    r.ctrl.config["diag"] = False
    r.fake = FakeWin()
    r.ctrl._diag_win = r.fake
    paste_one(r)
    assert r.later == [] and r.fake.calls == 0 and diag_lines(r) == []
    assert " paste no=1" in r.log_text()
    r.ctrl.stop()


def test_win32_exceptions_do_not_stop_paste():
    r = rig()
    r.fake.fail = {"fg", "exe", "title", "hung", "seq", "open", "owner", "fmt"}
    paste_one(r)
    assert r.pasted() == [1]
    fire(r, 300)
    fire(r, 1500)
    ls = diag_lines(r)
    assert len(ls) == 2 and all("err=" in l for l in ls), ls
    paste_one_more = r.ctrl.cursor.pasted_count
    assert paste_one_more == 1
    r.ctrl.stop()


def test_superseded_after_next_paste():
    r = rig()
    paste_one(r)
    r.injected()
    r.fake.seq = 105                       # 次の載せ替えで番号が大きく進んだ
    paste_one(r)
    assert r.pasted() == [1, 2]
    # 1枚目の 1500ms は、2枚目を載せた後に走る
    r.later.sort(key=lambda t: t[0])
    first_1500 = [f for m, f in r.later if m == 1500][0]
    first_1500()
    l = diag_lines(r)[-1]
    assert " diag no=1 t=1500 " in l and "superseded=1" in l and "clip_seq_delta=-" in l, l
    second_1500 = [f for m, f in r.later if m == 1500][1]
    second_1500()
    assert "superseded" not in diag_lines(r)[-1]
    r.ctrl.stop()


def test_open_by_and_log_disabled():
    r = rig()
    r.fake.opener = 22
    paste_one(r)
    fire(r, 300)
    assert "clip_open_by=ditto.exe" in diag_lines(r)[0]
    r.ctrl.stop()
    z = q.Rig(frames=2, log=False)
    z.fake = FakeWin()
    z.ctrl._diag_win = z.fake
    paste_one(z)
    assert z.later == [] and z.fake.calls == 0
    z.ctrl.stop()


def test_not_blocking_main_thread():
    r = rig()
    t0 = time.perf_counter()
    paste_one(r)
    elapsed = time.perf_counter() - t0
    assert elapsed < 1.0 and r.later and all(m in (300, 1500) for m, _ in r.later)
    r.ctrl.stop()


def test_config_and_settings():
    assert core.DEFAULT_CONFIG["diag"] is True
    assert core.load_config({"diag": False})["diag"] is False
    assert core.load_config({"diag": 0})["diag"] is True
    import settings
    assert settings.DEFAULT_SETTINGS["rapture_fifo"]["diag"] is True
    assert settings.DEFAULT_SETTINGS["rapture_fifo"] == core.DEFAULT_CONFIG


def test_real_win32_smoke():
    if sys.platform != "win32":
        return
    seq = rapture_fifo_diag.clip_seq()
    assert seq >= 0
    t0 = time.perf_counter()
    f = rapture_fifo_diag.snapshot(seq)
    ms = (time.perf_counter() - t0) * 1000
    assert "err" not in f, f
    assert str(f["clip_seq_delta"]).isdigit() and ms < 200, (f, ms)
    print("real:", {k: v for k, v in f.items()}, f"{ms:.1f}ms")


def main():
    tests = [(n, fn) for n, fn in globals().items() if n.startswith("test_") and callable(fn)]
    failed = 0
    for name, fn in tests:
        try:
            fn(); print(f"ok   {name}")
        except Exception as e:  # noqa: BLE001
            failed += 1
            import traceback; traceback.print_exc(); print(f"FAIL {name}: {e}")
    print(f"{len(tests) - failed}/{len(tests)} passed")
    sys.stdout.flush()
    shutil.rmtree(q.TMP, ignore_errors=True)
    os._exit(1 if failed else 0)


if __name__ == "__main__":
    main()
