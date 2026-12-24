# test_setup_code.py
# セットアップの合言葉(setup_code.py)、setup.py --code の流れ、画面の連動。
# pip も通信も走らせない。モデルの取得は一時フォルダと偽の応答で確かめる。
import hashlib
import io
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import setup as setup_module  # noqa: E402
import setup_code as code  # noqa: E402


def _raises(func, *args, **kw):
    try:
        func(*args, **kw)
    except Exception as e:  # noqa: BLE001
        return e
    raise AssertionError("例外にならなかった")


def test_parse_order():
    assert code.parse_order("3CDE") == (3, "CDE")
    assert code.parse_order(" ３ ｅｃ ") == (3, "CDE")      # 全角・小文字・順不同。E は D を連れてくる
    assert code.parse_order("1") == (1, "")
    assert code.parse_order("CB") == (None, "BC")
    for bad in ("", "4A", "3XZ", "3C3"):
        assert isinstance(_raises(code.parse_order, bad), ValueError), bad
    for env, letters in code.PRESETS.items():
        assert code.parse_order(code.make_order(env, letters)) == (env, letters)


def test_result_round_trip():
    ok = {"S": "ok", "C": "ok", "D": "ok", "E": "ok"}
    assert code.make_result(3, ok) == "3CDE"               # 全部うまくいけば注文と同じ
    text = code.make_result(3, {**ok, "E": "4", "S": "3"}, "1224", "314")
    assert text == "3CD-S3-E4-V1224P314", text
    lines = code.read_result(text.lower())
    assert "環境: 3" in lines and "○ 本体" not in lines
    assert any("Parakeet" in x and "プロキシ" in x for x in lines)
    assert "版: 12/24" in lines and "Python: 3.14" in lines
    assert "○ 本体" in code.read_result("3CDE")
    for bad in ("", "hello", "3C-E"):
        assert isinstance(_raises(code.read_result, bad), ValueError), bad
    # 全部の記号と理由の組み合わせが読み戻せる
    for key in "S" + "".join(code.ITEMS):
        for digit in code.REASONS:
            assert code.read_result(code.make_result(2, {key: digit}, "0101", "310"))


def test_classify():
    cases = {
        "5": "SSLError(SSLCertVerificationError(1, '[SSL: CERTIFICATE_VERIFY_FAILED]",
        "4": "ProxyError('Cannot connect to proxy.', OSError('Tunnel connection failed: 407 Proxy",
        "3": "NewConnectionError: getaddrinfo failed\nERROR: No matching distribution found for x",
        "6": "Downloading a.whl (407 kB)\nERROR: No matching distribution found for sherpa-onnx",
        "8": "ERROR: Could not install packages due to an OSError: [WinError 5] アクセスが拒否されました。",
        "9": "something else",
    }
    for digit, text in cases.items():
        assert code.classify(text) == digit, (digit, code.classify(text))
    assert code.classify("URLError: <urlopen error [SSL: UNEXPECTED_EOF_WHILE_READING] "
                         "EOF occurred in violation of protocol (_ssl.c:1028)>") == "4"
    assert code.classify("HTTPError: HTTP Error 403: Forbidden") == "4"


def test_reported():
    states = {"S": "ok", "A": "1", "B": "ok", "C": "1", "D": "ok", "E": "2", "F": "1"}
    shown = code.reported(states, "CDE", {"C": "4", "E": "3", "D": "9"})
    # 頼んでいない A・F は出ない。入っている D は、途中の失敗の記録が残っていても成功
    assert shown == {"S": "ok", "B": "ok", "C": "4", "D": "ok", "E": "3"}, shown
    assert code.reported(states, "", {"S": "3"})["S"] == "3"


def _fake_models(files: dict):
    return {"E": {"folder": "parakeet-ja", "repo": "o/r", "revision": "rev", "files": {
        n: (len(b), hashlib.sha256(b).hexdigest()) for n, b in files.items()}}}


def test_ensure_model():
    files = {"tokens.txt": b"abc", "model.int8.onnx": b"x" * 5000}
    real, code.MODELS = code.MODELS, _fake_models(files)
    quiet = lambda *_: None  # noqa: E731
    asked = []

    def opener(url, timeout):
        asked.append(url)
        return io.BytesIO(files[url.rsplit("/", 1)[-1]])

    def refuse(url, timeout):
        raise OSError("Tunnel connection failed: 407 Proxy Authentication Required")

    try:
        with tempfile.TemporaryDirectory() as td:
            root, bring = Path(td) / "models", Path(td) / "usb"
            (bring / "parakeet-ja").mkdir(parents=True)
            (bring / "parakeet-ja" / "model.int8.onnx").write_bytes(files["model.int8.onnx"])
            (bring / "tokens.txt").write_bytes(b"xyz")      # 大きさは同じだが中身が違う → 使わない
            code.ensure_model("E", [bring], quiet, root, opener)
            assert [u.rsplit("/", 1)[-1] for u in asked] == ["tokens.txt"], asked
            assert "/resolve/rev/" in asked[0]
            assert code.model_ready("E", root)
            code.ensure_model("E", [], quiet, root, refuse)  # 揃っていれば通信しない

            other = Path(td) / "m2"
            assert _raises(code.ensure_model, "E", [], quiet, other, refuse).reason == "4"
            broken = _raises(code.ensure_model, "E", [], quiet, other, lambda u, timeout: io.BytesIO(b"<html>"))
            assert broken.reason == "7"
            assert not list(other.rglob("*.part")) and not code.model_ready("E", other)
    finally:
        code.MODELS = real


def _run_code(text, fake_popen_text="", returncode=0, states=None):
    """setup.run_code を、部品の導入・設定の書き込みを偽物にして走らせる。"""
    calls = []
    keep = {n: getattr(setup_module, n) for n in (
        "ensure_venv", "install_requirements", "install_ai_optional", "install_vector_optional",
        "install_ocr_optional", "install_whisper_optional", "install_parakeet", "setup_settings",
        "setup_shortcut", "setup_startup", "VENV_PYTHON", "WHISPER_VENV_PYTHON", "setup_code")}
    saved = []

    def fail_ocr(_x):
        calls.append("C")
        setup_module._pip_output += "ERROR: ProxyError"

    def fail_parakeet(_s):
        calls.append("E")
        raise code.ModelError("5", "証明書")

    try:
        for name, mark in (("ensure_venv", "venv"), ("install_requirements", "S"), ("install_ai_optional", "A"),
                           ("install_vector_optional", "B"), ("install_whisper_optional", "D"),
                           ("setup_settings", "set"), ("setup_shortcut", "lnk"), ("setup_startup", "F")):
            setattr(setup_module, name, lambda *a, m=mark: calls.append(m))
        setup_module.install_ocr_optional = fail_ocr
        setup_module.install_parakeet = fail_parakeet
        setup_module.VENV_PYTHON = setup_module.WHISPER_VENV_PYTHON = Path(sys.executable)
        fake = SimpleNamespace(**{n: getattr(code, n) for n in dir(code) if not n.startswith("__")})
        fake.current_environment = lambda: None
        fake.ensure_model = lambda *a: calls.append("model")
        fake.save_state = lambda order, failed: saved.append((order, dict(failed)))
        fake.current_result = lambda: ("RESULT", {})
        setup_module.setup_code = fake
        return setup_module.run_code(text), calls, saved
    finally:
        for name, value in keep.items():
            setattr(setup_module, name, value)


def test_run_code_continues_after_failures():
    result, calls, saved = _run_code("3CE")
    assert result == "RESULT"
    assert calls == ["venv", "S", "C", "D", "model", "E", "set", "lnk"], calls   # 頼んでいない A・B・F は触らない
    assert saved == [("CDE", {"C": "4", "E": "5"})], saved
    assert setup_module._pip_output is None                  # 対話の実行へ持ち越さない
    assert "先頭に" in str(_raises(_run_code, "CD"))          # 環境が決まっていない PC


def test_gui_sync():
    """印・環境・合言葉が互いに連動する(窓は出さない)。"""
    import tkinter as tk

    import setup_gui

    root = tk.Tk()
    root.withdraw()
    try:
        w = setup_gui.SetupWindow(root, check=False)
        w.env.set(3)
        w._env_chosen()
        assert w.order.get() == code.make_order(3, code.PRESETS[3])
        w.order.set("1be")
        assert w.env.get() == 1 and w._letters() == "BDE"
        w.marks["D"].set(False)
        w._mark_clicked("D")
        assert w.order.get() == "1B"                         # D を外すと E も外れる
        w.order.set("1Z")
        assert "Z" in w.message.get() and w._letters() == "B"
    finally:
        root.destroy()
    env = setup_gui.child_env("proxy.example:8080")
    assert env["HTTPS_PROXY"] == "http://proxy.example:8080"


def main() -> int:
    failed = 0
    for name, func in sorted(globals().items()):
        if name.startswith("test_") and callable(func):
            try:
                func()
                print(f"  ok {name}")
            except Exception as e:  # noqa: BLE001
                failed += 1
                print(f"  NG {name}: {type(e).__name__}: {e}")
    print("失敗" if failed else "すべて成功", failed)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
