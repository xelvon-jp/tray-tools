# test_ripple.py
# Ripple(ripple.py)のテスト。子プロセスも制御コマンドも本物は動かさず、偽物に差し替えて
# 起動・終了コード 3/2 の扱い・起動し直し・終了の順序・設定未設定の無効化を確かめる。
# 実際の Ripple(mac_viewer)には触らない。
import json
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import ripple  # noqa: E402
import settings as settings_module  # noqa: E402


class FakeProc:
    def __init__(self, code=None):
        self.code = code            # None = 動いている
        self.killed = False

    def poll(self):
        return self.code

    def kill(self):
        self.killed = True
        self.code = 1


class Env:
    """偽の Popen / run / ミューテックス / 時計。app_dir は本物の一時フォルダ(スクリプトの有無だけ見られる)。"""

    def __init__(self, td, cfg=None, scripts=True, mutex=False):
        self.dir = Path(td)
        if scripts:
            (self.dir / "edge_only.pyw").write_text("", encoding="utf-8")
            (self.dir / "main.py").write_text("", encoding="utf-8")
        self.procs, self.popen_calls, self.run_calls, self.logs = [], [], [], []
        self.mutex, self.now = mutex, 1000.0
        self.status_reply = None            # dict なら --edge-only-status がそれを返す
        self.quit_exits = True              # --edge-only-quit で子が終わる
        self.quit_rc = 0
        cfg = {"app_dir": str(self.dir)} if cfg is None else cfg
        self.mgr = ripple.RippleManager(
            cfg, "pythonw", popen=self.popen, run=self.run, mutex_exists=lambda: self.mutex,
            clock=lambda: self.now, sleep=self.sleep, log=self.logs.append)

    def popen(self, argv, **kw):
        self.popen_calls.append((argv, kw))
        p = FakeProc()
        self.procs.append(p)
        return p

    def run(self, argv, **kw):
        flags = argv[2:]
        self.run_calls.append(flags)
        if flags == ["--edge-only-quit"]:
            if self.quit_exits and self.procs:
                self.procs[-1].code = 0
            return subprocess.CompletedProcess(argv, self.quit_rc, "", "")
        if flags == ["--edge-only-status"]:
            if self.status_reply is None:
                return subprocess.CompletedProcess(argv, 4, '{"running": false}\n', "")
            return subprocess.CompletedProcess(argv, 0, json.dumps(self.status_reply) + "\n", "")
        return subprocess.CompletedProcess(argv, 0, "", "")

    def sleep(self, s):
        self.now += s


def test_settings_default():
    cfg = settings_module.DEFAULT_SETTINGS["ripple"]
    assert cfg["app_dir"] == "" and cfg["enabled"] is True and cfg["python"] == ""


def test_unconfigured_is_disabled():
    assert ripple.RippleManager(None).state == ripple.UNCONFIGURED
    for cfg in ({}, {"app_dir": ""}, {"app_dir": "  "}):
        with tempfile.TemporaryDirectory() as td:
            e = Env(td, cfg=cfg)
            assert e.mgr.state == ripple.UNCONFIGURED and not e.mgr.available
            assert not e.mgr.start() and e.popen_calls == []
            assert "未設定" in e.mgr.status_text()
            assert not e.mgr.adjust() and e.run_calls == []
            e.mgr.request_quit()
            e.mgr.shutdown()
            assert e.run_calls == []


def test_missing_scripts():
    with tempfile.TemporaryDirectory() as td:
        e = Env(td, scripts=False)
        assert e.mgr.state == ripple.MISSING and not e.mgr.start() and e.popen_calls == []
        assert "edge_only.pyw" in e.mgr.status_text()


def test_start_launches_pythonw_script_in_app_dir():
    with tempfile.TemporaryDirectory() as td:
        e = Env(td)
        assert e.mgr.start()
        argv, kw = e.popen_calls[0]
        assert Path(argv[1]) == e.dir / "edge_only.pyw"
        assert kw["cwd"] == str(e.dir)
        assert kw["stdout"] == subprocess.DEVNULL
        assert e.mgr.state == ripple.RUNNING
        assert not e.mgr.start()                      # 動いているので二重に起動しない
        assert len(e.popen_calls) == 1


def test_disabled_does_not_start():
    with tempfile.TemporaryDirectory() as td:
        e = Env(td, cfg={"app_dir": td, "enabled": False})
        assert not e.mgr.start() and e.popen_calls == []
        assert e.mgr.state == ripple.OFF


def test_python_fallback_order():
    m = ripple.RippleManager({"app_dir": "x", "python": "A"}, "B")
    assert m.python == "A"
    m = ripple.RippleManager({"app_dir": "x"}, "B")
    assert m.python == "B"
    m = ripple.RippleManager({"app_dir": "x"}, "")
    assert m.python == "pythonw"


def test_console_python_sibling():
    with tempfile.TemporaryDirectory() as td:
        (Path(td) / "pythonw.exe").write_text("")
        (Path(td) / "python.exe").write_text("")
        assert ripple.console_python(str(Path(td) / "pythonw.exe")) == str(Path(td) / "python.exe")


def test_exit_3_means_external_and_no_double_start():
    with tempfile.TemporaryDirectory() as td:
        e = Env(td, mutex=True)
        e.mgr.start()
        e.procs[0].code = 3
        e.mgr.poll()
        assert e.mgr.state == ripple.EXTERNAL
        e.now += 100
        e.mgr.poll()
        assert len(e.popen_calls) == 1                # 別の Ripple が居る間は起動し直さない
        e.status_reply = {"running": True, "mode": "mac", "connected": True, "adjusting": False}
        assert "別に起動中" in e.mgr.status_text() and "Mac 操作中" in e.mgr.status_text()
        e.status_reply = None
        assert "状態は取れません" in e.mgr.status_text()   # 旧版の Ripple(状態を公開していない)


def test_external_gone_then_adopt():
    with tempfile.TemporaryDirectory() as td:
        e = Env(td, mutex=True)
        e.mgr.start()
        e.procs[0].code = 3
        e.mgr.poll()
        e.mutex = False                               # 手動の Ripple が終わった(再起動で新旧が入れ替わったとき等)
        e.mgr.poll()
        assert len(e.popen_calls) == 2 and e.mgr.state == ripple.RUNNING


def test_exit_2_shows_reason_and_does_not_retry():
    with tempfile.TemporaryDirectory() as td:
        e = Env(td)
        e.mgr.start()
        e.procs[0].code = 2
        e.mgr.poll()
        assert e.mgr.state == ripple.NO_PASSWORD
        assert "パスワード" in e.mgr.status_text()
        assert any("パスワード" in n for n in e.mgr.take_notices())
        e.now += 1000
        e.mgr.poll()
        assert len(e.popen_calls) == 1


def test_crash_retries_30s_up_to_3_times():
    with tempfile.TemporaryDirectory() as td:
        e = Env(td)
        e.mgr.start()
        for i in range(1, 4):
            e.procs[-1].code = 1
            e.mgr.poll()
            assert e.mgr.state == ripple.RETRY_WAIT
            e.now += 29
            e.mgr.poll()
            assert len(e.popen_calls) == i            # まだ起動し直さない
            e.now += 1
            e.mgr.poll()
            assert len(e.popen_calls) == i + 1 and e.mgr.state == ripple.RUNNING
        e.procs[-1].code = 1                          # 4 回目の落ち → 諦める
        e.mgr.poll()
        assert e.mgr.state == ripple.GAVE_UP
        assert any("諦め" in n for n in e.mgr.take_notices())
        e.now += 1000
        e.mgr.poll()
        assert len(e.popen_calls) == 4
        e.mgr.set_enabled(False)
        e.mgr.set_enabled(True)                       # メニューのオン/オフで再開できる
        assert len(e.popen_calls) == 5


def test_long_run_resets_retry_count():
    with tempfile.TemporaryDirectory() as td:
        e = Env(td)
        e.mgr.start()
        for _ in range(6):
            e.now += ripple.STABLE_SECONDS + 1
            e.procs[-1].code = 1
            e.mgr.poll()
            e.now += ripple.RETRY_DELAY
            e.mgr.poll()
        assert e.mgr.state == ripple.RUNNING and len(e.popen_calls) == 7


def test_self_exit_0_is_not_restarted():
    with tempfile.TemporaryDirectory() as td:
        e = Env(td)
        e.mgr.start()
        e.procs[0].code = 0                           # 外から --edge-only-quit などで終わった
        e.mgr.poll()
        e.now += 1000
        e.mgr.poll()
        assert e.mgr.state == ripple.STOPPED and len(e.popen_calls) == 1


def test_menu_off_requests_quit_then_force_after_5s():
    with tempfile.TemporaryDirectory() as td:
        e = Env(td)
        e.quit_exits = False                          # 合図を送っても終わらない子
        e.mgr.start()
        e.mgr.set_enabled(False)
        assert e.run_calls == [["--edge-only-quit"]]
        e.now += 4.9
        e.mgr.poll()
        assert not e.procs[0].killed
        e.now += 0.2
        e.mgr.poll()
        assert e.procs[0].killed and any("強制終了" in m for m in e.logs)


def test_menu_off_graceful_never_kills():
    with tempfile.TemporaryDirectory() as td:
        e = Env(td)
        e.mgr.start()
        e.mgr.set_enabled(False)
        e.mgr.poll()
        assert not e.procs[0].killed and e.mgr.state == ripple.OFF
        assert len(e.popen_calls) == 1
        e.mgr.set_enabled(True)
        assert len(e.popen_calls) == 2 and e.mgr.state == ripple.RUNNING


def test_shutdown_quit_before_any_kill():
    with tempfile.TemporaryDirectory() as td:
        e = Env(td)
        order = []
        e.mgr.start()
        proc = e.procs[0]
        orig_run, orig_kill = e.run, proc.kill
        e.mgr._run = lambda argv, **kw: (order.append("quit"), orig_run(argv, **kw))[1]
        proc.kill = lambda: (order.append("kill"), orig_kill())[1]
        e.mgr.shutdown()
        assert order == ["quit"] and not proc.killed and proc.code == 0


def test_shutdown_forces_after_timeout_with_warning():
    with tempfile.TemporaryDirectory() as td:
        e = Env(td)
        e.quit_exits = False
        e.mgr.start()
        e.mgr.shutdown()
        assert e.run_calls == [["--edge-only-quit"]]          # まず quit
        assert e.procs[0].killed                              # 5 秒待っても終わらないので強制
        assert e.now - 1000.0 >= ripple.QUIT_TIMEOUT - 0.2
        assert any("警告" in m and "強制終了" in m for m in e.logs)


def test_shutdown_leaves_external_alone():
    with tempfile.TemporaryDirectory() as td:
        e = Env(td, mutex=True)
        e.mgr.start()
        e.procs[0].code = 3
        e.mgr.poll()
        e.run_calls.clear()
        e.mgr.shutdown()
        assert e.run_calls == []                              # 手動の Ripple には quit も送らない


def test_menu_off_quits_external_too():
    with tempfile.TemporaryDirectory() as td:
        e = Env(td, mutex=True)
        e.mgr.start()
        e.procs[0].code = 3
        e.mgr.poll()
        e.mgr.set_enabled(False)
        assert e.run_calls == [["--edge-only-quit"]] and e.mgr.state == ripple.OFF


def test_adjust_and_status_text():
    with tempfile.TemporaryDirectory() as td:
        e = Env(td)
        e.mgr.start()
        assert e.mgr.adjust() and e.run_calls[-1] == ["--edge-only-adjust", "on"]
        assert "応答を待って" in e.mgr.status_text()
        e.status_reply = {"running": True, "mode": "windows", "connected": True, "adjusting": False}
        assert e.mgr.status_text() == "状態: 動作中"
        e.status_reply["mode"] = "mac"
        assert e.mgr.status_text() == "状態: Mac 操作中"
        e.status_reply.update(mode="windows", connected=False)
        assert "接続待ち" in e.mgr.status_text()


def test_spawn_failure_reports_error():
    with tempfile.TemporaryDirectory() as td:
        e = Env(td)

        def boom(argv, **kw):
            raise OSError("nope")
        e.mgr._popen = boom
        assert not e.mgr.start()
        assert e.mgr.state == ripple.ERROR and "nope" in e.mgr.status_text()
        assert e.mgr.take_notices()


def test_restart_running_quits_then_starts():
    with tempfile.TemporaryDirectory() as td:
        e = Env(td)
        e.mgr.start()
        assert e.mgr.restart()
        assert e.run_calls == [["--edge-only-quit"]] and len(e.procs) == 1
        e.mgr.poll()
        assert len(e.procs) == 2 and e.mgr.state == ripple.RUNNING and not e.procs[0].killed


def test_restart_hung_forces_after_timeout_then_starts():
    with tempfile.TemporaryDirectory() as td:
        e = Env(td)
        e.quit_exits = False
        e.mgr.start()
        e.mgr.restart()
        e.mgr.poll()
        assert len(e.procs) == 1 and not e.procs[0].killed
        e.now += ripple.QUIT_TIMEOUT + 1
        e.mgr.poll()
        e.mgr.poll()
        assert e.procs[0].killed and len(e.procs) == 2 and e.mgr.state == ripple.RUNNING


def test_restart_from_off_and_gave_up():
    with tempfile.TemporaryDirectory() as td:
        e = Env(td)
        e.mgr.enabled = False
        assert e.mgr.restart() and e.mgr.enabled and e.mgr.state == ripple.RUNNING
        e.procs[-1].code = 9
        e.mgr.poll()
        assert e.mgr.state == ripple.RETRY_WAIT
        assert e.mgr.restart() and e.mgr.state == ripple.RUNNING and len(e.procs) == 2
        e.now += ripple.RETRY_DELAY + 1
        e.mgr.poll()
        assert len(e.procs) == 2


def test_restart_external_waits_until_gone():
    with tempfile.TemporaryDirectory() as td:
        e = Env(td, mutex=True)
        assert e.mgr.restart() and not e.procs
        e.mgr.poll()
        assert not e.procs
        e.mutex = False
        e.mgr.poll()
        assert len(e.procs) == 1


def test_off_during_restart_stays_off():
    with tempfile.TemporaryDirectory() as td:
        e = Env(td)
        e.mgr.start()
        e.mgr.restart()
        e.mgr.set_enabled(False)
        e.mgr.poll()
        assert len(e.procs) == 1 and e.mgr.state == ripple.OFF


def main() -> int:
    tests = [(name, fn) for name, fn in sorted(globals().items())
             if name.startswith("test_") and callable(fn)]
    failed = 0
    for name, fn in tests:
        try:
            fn()
            print(f"ok    {name}")
        except Exception as e:  # noqa: BLE001
            failed += 1
            import traceback

            traceback.print_exc()
            print(f"FAIL  {name}: {type(e).__name__}: {e}")
    print(f"\n{len(tests) - failed}/{len(tests)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
