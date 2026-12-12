# test_mac_unlock.py
# Mac 解除サーバー(mac_unlock.py)のテスト。本物の unlock_server.py は使わず、
# 一時フォルダに置いたダミー(ポートを開いて待つだけ)で起動と停止を確かめる。
import socket
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import mac_unlock  # noqa: E402
import settings as settings_module  # noqa: E402

DUMMY = """\
import argparse, socket, sys, time
ap = argparse.ArgumentParser(); ap.add_argument("--port", type=int, default=8790)
args = ap.parse_args()
s = socket.socket(); s.bind(("127.0.0.1", args.port)); s.listen(5)
print("dummy up", file=sys.stderr, flush=True)
time.sleep(60)
"""


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _wait(pred, timeout=10.0) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(0.1)
    return False


def test_settings_default_is_off():
    cfg = settings_module.DEFAULT_SETTINGS["mac_unlock"]
    assert cfg["viewer_dir"] == "" and cfg["enabled"] is False
    assert not mac_unlock.should_show_menu(cfg)


def test_should_show_menu():
    assert not mac_unlock.should_show_menu({})
    assert not mac_unlock.should_show_menu(None)
    assert not mac_unlock.should_show_menu({"viewer_dir": ""})
    assert not mac_unlock.should_show_menu({"viewer_dir": "   "})
    with tempfile.TemporaryDirectory() as td:
        assert not mac_unlock.should_show_menu({"viewer_dir": td})  # スクリプト無し
        (Path(td) / "unlock_server.py").write_text("", encoding="utf-8")
        assert mac_unlock.should_show_menu({"viewer_dir": td})
        assert not mac_unlock.should_show_menu({"viewer_dir": str(Path(td) / "nothing")})


def test_classify_ips_order_and_filter():
    got = mac_unlock.classify_ips([
        "100.101.102.103", "127.0.0.1", "169.254.1.2", "8.8.8.8",
        "192.168.1.5", "fe80::1", "garbage", "10.0.0.7", "172.20.1.1",
        "172.32.0.1", "192.168.1.5", "100.128.0.1",
    ])
    assert got == ["192.168.1.5", "10.0.0.7", "172.20.1.1", "100.101.102.103"]


def test_server_urls_format():
    assert mac_unlock.server_urls(8790, ["100.64.0.1", "192.168.0.2"]) == [
        "http://192.168.0.2:8790/", "http://100.64.0.1:8790/"]
    assert mac_unlock.server_urls(8790, ["8.8.8.8"]) == []


def test_start_stop_with_dummy_server():
    port = _free_port()
    with tempfile.TemporaryDirectory() as td:
        (Path(td) / "unlock_server.py").write_text(DUMMY, encoding="utf-8")
        srv = mac_unlock.MacUnlockServer(td, python=sys.executable, port=port)
        assert srv.state() == "stopped" and not srv.is_running()
        try:
            ok, _ = srv.start()
            assert ok and srv.is_running()
            assert _wait(lambda: mac_unlock.port_in_use(port))
            assert srv.state() == "running"
            ok2, _ = srv.start()          # 二重起動しない
            assert not ok2
            assert srv.stop() is True
            assert not srv.is_running()
            assert _wait(lambda: not mac_unlock.port_in_use(port))
            assert "dummy up" in srv.log_path.read_text(encoding="utf-8")
            assert srv.stop() is False    # 止めたものをもう一度止めても何も起きない
        finally:
            srv.stop()


def test_adopt_after_restart():
    """tray-tools を再起動したつもりで、別のインスタンスが動いているサーバーを引き継いで止められる。"""
    port = _free_port()
    with tempfile.TemporaryDirectory() as td:
        (Path(td) / "unlock_server.py").write_text(DUMMY, encoding="utf-8")
        first = mac_unlock.MacUnlockServer(td, python=sys.executable, port=port)
        second = None
        try:
            ok, _ = first.start()
            assert ok and _wait(lambda: mac_unlock.port_in_use(port))
            second = mac_unlock.MacUnlockServer(td, python=sys.executable, port=port)
            assert second.is_running() and second.state() == "running"
            ok2, _ = second.start()       # 引き継いだものがあるので起動しない
            assert not ok2
            assert second.stop() is True
            assert _wait(lambda: not mac_unlock.port_in_use(port))
            assert not first.is_running()
        finally:
            first.stop()
            if second is not None:
                second.stop()


def test_viewer_available():
    with tempfile.TemporaryDirectory() as td:
        cfg = {"viewer_dir": td}
        assert not mac_unlock.viewer_available(cfg)          # どちらも無い
        (Path(td) / "unlock_server.py").write_text("", encoding="utf-8")
        assert not mac_unlock.viewer_available(cfg)          # main.py が無い
        (Path(td) / "main.py").write_text("", encoding="utf-8")
        assert mac_unlock.viewer_available(cfg)
    assert not mac_unlock.viewer_available({"viewer_dir": ""})
    assert not mac_unlock.viewer_available({})


def test_launch_viewer_refuses_without_script():
    ok, _ = mac_unlock.launch_viewer("", "pythonw")
    assert not ok
    with tempfile.TemporaryDirectory() as td:
        ok, _ = mac_unlock.launch_viewer(td, "pythonw")
        assert not ok


def test_start_refuses_when_port_busy():
    with socket.socket() as busy:
        busy.bind(("127.0.0.1", 0))
        busy.listen(16)
        port = busy.getsockname()[1]
        with tempfile.TemporaryDirectory() as td:
            (Path(td) / "unlock_server.py").write_text(DUMMY, encoding="utf-8")
            srv = mac_unlock.MacUnlockServer(td, python=sys.executable, port=port)
            ok, detail = srv.start()
            assert not ok and "使用中" in detail
            assert not srv.is_running() and srv.state() == "port_busy"
            assert srv.stop() is False    # 自分が起動していないものは止めない
            assert mac_unlock.port_in_use(port)


def test_start_without_script():
    with tempfile.TemporaryDirectory() as td:
        srv = mac_unlock.MacUnlockServer(td, python=sys.executable, port=_free_port())
        ok, detail = srv.start()
        assert not ok and "見つかりません" in detail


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
