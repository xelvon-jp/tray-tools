# tests/test_auto_batch.py
# 自動補正の一括適用の共通部品（photometa/auto_batch.py）と、あっふの進捗ダイアログ（filer_autocolor.py）を確かめる。
#
#   C:\Users\<名前>\.venvs\tray-tools\Scripts\python.exe tests\test_auto_batch.py
#
# 本物の batch_apply.py（torch・ExifTool が要る）は走らせない。同じ「1行1JSON」を出す偽のスクリプトで確かめる。
# 設定の置き場所は環境変数 TRAYTOOLS_DATA_DIR（一時フォルダ）に向ける。LOCALAPPDATA は差し替えない。
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

_TEST_TEMP = tempfile.mkdtemp(prefix="auto_batch_test_")
os.environ["TRAYTOOLS_DATA_DIR"] = _TEST_TEMP
for _k in ("AUTO_COLOR_BATCH_SCRIPT", "AUTO_COLOR_BATCH_PYTHON"):
    os.environ.pop(_k, None)

from photometa import auto_batch as ab  # noqa: E402

FAKE = '''import json, sys, time
paths = [l.strip() for l in open(sys.argv[sys.argv.index("--list") + 1], encoding="utf-8") if l.strip()]
def out(d):
    print(json.dumps(d), flush=True)
print("ライブラリの雑音（JSONではない行）", flush=True)
out({"event": "start", "total": len(paths), "undo": "U.json"})
for i, p in enumerate(paths, 1):
    out({"event": "item", "index": i, "total": len(paths), "path": p, "status": "done" if i % 2 else "skipped",
         "skin": "skip" if i == 1 else "ok"})
    time.sleep(SLEEP)
out({"event": "end", "done": 1, "skipped": 1, "failed": 0, "dry": 0, "faceless": 1, "total": len(paths)})
'''


def _fake_script(sleep=0.0):
    p = Path(_TEST_TEMP, f"fake_batch_{sleep}.py")
    p.write_text(FAKE.replace("SLEEP", repr(sleep)), encoding="utf-8")
    return str(p)


def _run_job(cmd, cancel_after=None, timeout=20.0):
    events, exits = [], []
    job = ab.BatchJob(cmd, events.append, lambda code, tail: exits.append((code, tail)))
    job.start()
    t0 = time.time()
    while not exits and time.time() - t0 < timeout:
        if cancel_after is not None and len(events) >= cancel_after and not job.cancelled:
            job.cancel()
        time.sleep(0.02)
    job.join(5)
    return job, events, exits


def test_find_script_and_python_order():
    s = Path(_TEST_TEMP, "x_batch.py")
    s.write_text("", encoding="utf-8")
    assert ab.find_script(str(Path(_TEST_TEMP, "none.py"))) is None
    assert ab.find_script(str(s)) == str(s)                     # 呼び出し側の上書きが最優先
    os.environ["AUTO_COLOR_BATCH_SCRIPT"] = str(s)
    try:
        assert ab.find_script("") == str(s)                      # 次に環境変数
    finally:
        os.environ.pop("AUTO_COLOR_BATCH_SCRIPT")
    Path(_TEST_TEMP, ab.CONFIG_NAME).write_text('{"script": "%s"}' % str(s).replace("\\", "\\\\"), encoding="utf-8")
    try:
        assert ab.find_script() == str(s)                        # 共通設定
    finally:
        Path(_TEST_TEMP, ab.CONFIG_NAME).unlink()
    assert ab.find_python(sys.executable) == sys.executable
    assert ab.missing_message(None, sys.executable) and "batch_apply.py" in ab.missing_message(None, "x")
    assert ab.missing_message(str(s), None) and "Python" in ab.missing_message(str(s), None)
    assert ab.missing_message(str(s), sys.executable) is None


def test_build_commands():
    lf = ab.write_list_file(["C:\\写真\\a b.jpg", "C:\\c.jpg"])
    try:
        assert Path(lf).read_text(encoding="utf-8").splitlines() == ["C:\\写真\\a b.jpg", "C:\\c.jpg"]
    finally:
        os.remove(lf)
    c = ab.build_apply_command("py", "s.py", "l.txt", overwrite=True, dry_run=True)
    assert c[:3] == ["py", "-u", "s.py"] and "--json-progress" in c and "--overwrite" in c and "--dry-run" in c
    assert "--overwrite" not in ab.build_apply_command("py", "s.py", "l.txt")
    u = ab.build_undo_command("py", "s.py")
    assert u[-2:] == ["--undo", "latest"] and ab.build_undo_command("py", "s.py", "U.json")[-1] == "U.json"


def test_job_reads_json_lines_and_ignores_noise():
    lf = ab.write_list_file(["a.jpg", "b.jpg", "c.jpg"])
    try:
        job, events, exits = _run_job(ab.build_apply_command(sys.executable, _fake_script(), lf))
    finally:
        os.remove(lf)
    assert exits and exits[0][0] == 0, exits
    assert [e["event"] for e in events] == ["start", "item", "item", "item", "end"], events
    assert events[0]["undo"] == "U.json"
    assert ab.summarize(events[-1]) == "補正を付けた 1枚・スキップ 1枚・顔なし（方式3のみ）1枚"


def test_job_cancel_stops_process():
    lf = ab.write_list_file([f"{i}.jpg" for i in range(50)])
    try:
        job, events, exits = _run_job(ab.build_apply_command(sys.executable, _fake_script(0.3), lf), cancel_after=2)
    finally:
        os.remove(lf)
    assert job.cancelled and exits, exits
    assert not any(e["event"] == "end" for e in events)          # 最後まで行かずに止まった
    assert not job.running()


def test_job_failure_reports_exit_code_and_stderr():
    bad = Path(_TEST_TEMP, "bad.py")
    bad.write_text("import sys\nsys.stderr.write('boom\\n')\nsys.exit(3)\n", encoding="utf-8")
    job, events, exits = _run_job([sys.executable, str(bad)])
    assert exits[0][0] == 3 and "boom" in exits[0][1] and events == []


def test_menu_has_autocolor_items():
    import filer_extmenu as m
    lines = m.read_menu_file(m.MENU_DIR / "image.txt")
    cmds = {l.command: l for l in lines if l.command}
    assert "&AUTOCOLOR $MF" in cmds and "&AUTOCOLORUNDO" in cmds
    assert {"AUTOCOLOR", "AUTOCOLORUNDO"} <= m.INTERNAL_COMMANDS
    keys = [l.key for l in lines if l.key]
    assert len(keys) == len(set(keys)), keys                      # 選択キーが重ならない
    resolver = m.Resolver(tools={}, app_path=lambda n: None, which=lambda n: None, exists=lambda p: False)
    assert any(l.command.startswith("&AUTOCOLOR") for l in m.visible_items(lines, None, resolver))
    assert not any(l.command.startswith("&AUTOCOLOR")
                   for l in m.visible_items(lines, None, resolver, in_archive=True))   # 書庫の中では出さない


def test_dialog_runs_and_offers_undo():
    try:
        from PySide6.QtWidgets import QApplication
    except ImportError:
        print("SKIP: PySide6 が無い")
        return
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    import filer_autocolor as fa
    d = fa.AutoColorDialog(None, ["a.jpg", "b.jpg", "c.jpg"], sys.executable, _fake_script())
    assert d.chk_overwrite.isVisibleTo(d) and not d.btn_undo.isVisibleTo(d)
    d.btn_start.click()
    t0 = time.time()
    while not d.finished and time.time() - t0 < 20:
        app.processEvents()
        time.sleep(0.02)
    for _ in range(10):
        app.processEvents()
    assert d.finished and d.changed and d.undo_file == "U.json"
    assert "補正を付けた 1枚" in d.lbl_now.text(), d.lbl_now.text()
    assert d.btn_undo.isVisibleTo(d) and d.btn_close.text() == "閉じる"
    # 一時の対象リストは片付く
    assert d.list_file is None
    d.deleteLater()


def test_filer_start_auto_color_filters_images_and_reports_missing():
    try:
        from PySide6.QtWidgets import QApplication
    except ImportError:
        print("SKIP: PySide6 が無い")
        return
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    QApplication.instance() or QApplication([])
    import filer
    left, right = Path(_TEST_TEMP, "left"), Path(_TEST_TEMP, "right")
    left.mkdir()
    right.mkdir()
    (left / "a.jpg").write_bytes(b"x")
    w = filer.FilerWindow({"filer": {"left_path": str(left), "right_path": str(right), "editor": "x"}}, None)
    try:
        logs, shown = [], []
        w.log = logs.append
        w.exec_dialog = lambda d: shown.append((list(d.paths), d.undo_only, d.python, d.script)) or 0
        # 本体が見つからない → ダイアログを出さずに理由をログへ
        os.environ["AUTO_COLOR_BATCH_SCRIPT"] = str(Path(_TEST_TEMP, "no_such.py"))
        w.start_auto_color([str(left / "a.jpg")])
        assert not shown and logs and "batch_apply.py" in logs[-1], logs
        # 画像以外・フォルダは除く。画像が無ければ出さない
        fake = _fake_script()
        os.environ["AUTO_COLOR_BATCH_SCRIPT"] = fake
        w.start_auto_color([str(left), str(left / "b.txt")])
        assert not shown and "対象の画像がありません" in logs[-1], logs
        w.start_auto_color([str(left / "a.jpg"), str(left / "b.txt"), str(left / "c.PNG")])
        assert shown == [([str(left / "a.jpg"), str(left / "c.PNG")], False, ab.find_python(), fake)], shown
        w.start_auto_color(None, undo=True)
        assert shown[-1][:2] == ([], True)
    finally:
        os.environ.pop("AUTO_COLOR_BATCH_SCRIPT", None)
        w.close()


def main():
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_") and callable(f)]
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
    code = main()
    shutil.rmtree(_TEST_TEMP, ignore_errors=True)
    sys.stdout.flush()
    os._exit(code)
