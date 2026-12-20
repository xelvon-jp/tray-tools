# tests/test_rapture_fifo_core.py
# Rapture FIFO 貼り付けの、画面に依存しない部分(rapture_fifo_core.py)のテスト。Qt 不要。
#   - 設定の読み出し(型・範囲違いは既定へ戻る)・settings.py の既定値との一致
#   - マニフェスト: 作る→書く→読むの往復・原子的な書き込み・壊れたものの扱い・
#     専用フォルダ以外のパスを拒む・古いものの掃除・待ち受け名から探す
#   - RaptureFifoCursor: 撮った順・除外/あとから足されたコマ/見つからないコマ・巻き戻し/飛ばす/移る・
#     終わり方の判定・状態表示・メモリだけで答える can_paste
#
#   & "$env:USERPROFILE\.venvs\tray-tools\Scripts\python.exe" tests\test_rapture_fifo_core.py
import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

import rapture_fifo_core as core  # noqa: E402
import rapture_session  # noqa: E402

TMP = Path(tempfile.mkdtemp(prefix="rapture_fifo_core_test_"))


def make_session(n=3, stem="rapture_20261219_101500"):
    session = rapture_session.RaptureSession(stem)
    for i in range(1, n + 1):
        session.add(str(TMP / f"{stem}-{i:03d}.png"), number=i, width=100, height=50, now=1000.0 + i)
    return session


def frames_of(session):
    return core.parse_manifest(core.build_manifest(session, "traytools.rapture.123.45", "C:/x")).frames


# --------------------------------------------------------------------------
def test_load_config_defaults_and_validation():
    assert core.load_config(None) == core.DEFAULT_CONFIG
    assert core.load_config("x") == core.DEFAULT_CONFIG
    cfg = core.load_config({"paste_as": "path", "start_from": "current", "auto_finish": False,
                            "session_keep_days": 30})
    assert cfg == {**core.DEFAULT_CONFIG, "paste_as": "path", "start_from": "current", "auto_finish": False,
                   "session_keep_days": 30}
    # 連打の扱いとログ
    assert core.DEFAULT_CONFIG["queue_max"] == 3 and core.DEFAULT_CONFIG["min_interval_ms"] == 120
    assert core.DEFAULT_CONFIG["log_enabled"] is True
    assert core.DEFAULT_CONFIG["clip_settle_ms"] == 150
    assert core.load_config({"clip_settle_ms": 0})["clip_settle_ms"] == 0
    assert core.load_config({"clip_settle_ms": 1000})["clip_settle_ms"] == 1000
    for bad in (-1, 1001, True, "x", 1.5):
        assert core.load_config({"clip_settle_ms": bad})["clip_settle_ms"] == 150, bad
    ok = core.load_config({"queue_max": 0, "min_interval_ms": 2000, "log_enabled": False})
    assert (ok["queue_max"], ok["min_interval_ms"], ok["log_enabled"]) == (0, 2000, False)
    for bad_cfg in ({"queue_max": 11}, {"queue_max": True}, {"min_interval_ms": -1},
                    {"min_interval_ms": 2001}, {"min_interval_ms": "x"}, {"log_enabled": 1}):
        assert core.load_config(bad_cfg) == core.DEFAULT_CONFIG, bad_cfg
    bad = core.load_config({"paste_as": "gif", "start_from": 1, "auto_finish": "yes",
                            "session_keep_days": 0})
    assert bad == core.DEFAULT_CONFIG
    assert core.load_config({"session_keep_days": True})["session_keep_days"] == 7   # bool は日数にしない
    assert core.load_config({"session_keep_days": 366})["session_keep_days"] == 7
    assert core.load_config({"session_keep_days": 365})["session_keep_days"] == 365


def test_defaults_match_settings_py():
    import settings
    assert settings.DEFAULT_SETTINGS["rapture_fifo"] == core.DEFAULT_CONFIG


def test_session_id_and_paths():
    assert core.session_id_for("rapture_20261219_101500", "traytools.rapture.1734570900123.4242") \
        == "rapture_20261219_101500.1734570900123.4242"
    assert core.pipe_suffix("traytools.rapture.1.2") == "1.2"
    # ファイル名に使えない文字は無害化する
    assert core.session_id_for("a b/c", "traytools.rapture.1.2") == "a_b_c.1.2"
    p = core.manifest_path_for("s.1.2", TMP)
    assert p.parent == TMP and p.name == "s.1.2.json"
    assert core.stem_time_label("rapture_20261219_101500") == "10:15:00"
    assert core.stem_time_label("weird") == ""


def test_manifest_roundtrip():
    session = make_session(3)
    session.exclude(2)
    data = core.build_manifest(session, "traytools.rapture.123.45", "C:/x", closed=False, now=5.0)
    assert data["version"] == 1 and data["session_id"] == "rapture_20261219_101500.123.45"
    assert data["pipe"] == "traytools.rapture.123.45" and data["closed"] is False
    assert [f["excluded"] for f in data["frames"]] == [False, True, False]
    path = core.manifest_path_for(data["session_id"], TMP)
    core.write_manifest_atomic(path, data)
    manifest = core.read_manifest(path)
    assert manifest.session_id == data["session_id"] and manifest.pipe == "traytools.rapture.123.45"
    assert [(f.frame_id, f.number, f.excluded) for f in manifest.frames] == [(1, 1, False), (2, 2, True), (3, 3, False)]
    assert manifest.frames[0].path.endswith("-001.png") and manifest.frames[0].width == 100
    assert manifest.updated_at == 5.0
    assert not (TMP / "rapture_20261219_101500.123.45.json.tmp").exists()   # 一時ファイルを残さない


def test_write_atomic_failure_keeps_old_file():
    path = TMP / "keep.json"
    core.write_manifest_atomic(path, {"version": 1, "frames": []})
    before = path.read_bytes()

    class Boom:
        pass   # json.dump できない値 → 書き込みの途中で失敗する

    try:
        core.write_manifest_atomic(path, {"version": 1, "frames": [Boom()]})
        raise AssertionError("失敗するはず")
    except TypeError:
        pass
    assert path.read_bytes() == before                      # 元のファイルは壊れない
    assert not (TMP / "keep.json.tmp").exists()              # 一時ファイルも残さない


def test_read_manifest_rejects_bad_input():
    bad = TMP / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    assert core.read_manifest(bad) is None
    assert core.read_manifest(TMP / "none.json") is None
    for data in ([], {"version": 2, "frames": []}, {"version": 1, "frames": "x"}, {"frames": []}):
        assert core.parse_manifest(data) is None
    # 画像でない拡張子・id の無い/重複するコマ・型違いは落とす(外から叩ける口なので)
    parsed = core.parse_manifest({"version": 1, "frames": [
        {"id": 1, "path": "C:/a.png"}, {"id": 2, "path": "C:/evil.exe"}, {"id": 3, "path": "C:/c.JPG"},
        {"id": True, "path": "C:/d.png"}, {"id": 1, "path": "C:/dup.png"}, "x", {"path": "C:/e.png"},
        {"id": 5, "path": 7},
    ]})
    assert [f.frame_id for f in parsed.frames] == [1, 3]
    huge = TMP / "huge.json"
    huge.write_bytes(b" " * (core.MANIFEST_MAX_BYTES + 1))
    assert core.read_manifest(huge) is None


def test_is_manifest_path():
    base = TMP / "sessions"
    base.mkdir(exist_ok=True)
    ok = base / "a.1.2.json"
    ok.write_text("{}", encoding="utf-8")
    assert core.is_manifest_path(str(ok), base)
    assert not core.is_manifest_path(str(base / "a.txt"), base)
    assert not core.is_manifest_path(str(base / ".." / "a.json"), base)
    assert not core.is_manifest_path(str(TMP / "a.json"), base)                  # 別フォルダ
    assert not core.is_manifest_path(str(base / "sub" / "a.json"), base)         # 直下ではない
    assert not core.is_manifest_path("", base) and not core.is_manifest_path(None, base)
    assert not core.is_manifest_path(r"C:\Windows\win.ini", base)


def test_find_manifest_for_pipe_and_cleanup():
    base = TMP / "find"
    base.mkdir(exist_ok=True)
    a = base / "rapture_1.111.22.json"
    b = base / "rapture_2.333.44.json"
    for p, ts in ((a, time.time()), (b, time.time())):
        core.write_manifest_atomic(p, {"version": 1, "frames": [], "updated_at": ts})
    assert core.find_manifest_for_pipe("traytools.rapture.333.44", base) == b
    assert core.find_manifest_for_pipe("traytools.rapture.999.1", base) is None
    # 掃除: updated_at が古いものだけ消す
    old = base / "old.1.2.json"
    core.write_manifest_atomic(old, {"version": 1, "frames": [], "updated_at": time.time() - 10 * 86400})
    broken = base / "broken.json"
    broken.write_text("xx", encoding="utf-8")
    os.utime(broken, (time.time() - 10 * 86400,) * 2)    # 読めないものは更新時刻で判断
    removed = core.cleanup_old_manifests(base, keep_days=7)
    assert removed == 2 and a.exists() and b.exists() and not old.exists() and not broken.exists()
    assert core.cleanup_old_manifests(TMP / "nonexistent", 7) == 0


# --- カーソル ---------------------------------------------------------------
def test_cursor_goes_in_capture_order_and_marks_pasted():
    session = make_session(3)
    cur = core.RaptureFifoCursor(frames_of(session))
    assert cur.has_next() and cur.total == 3 and cur.remaining == 3 and cur.pasted_count == 0
    seen = []
    while cur.has_next():
        frame = cur.peek()
        seen.append(frame.frame_id)
        cur.mark_pasted(frame)
    assert seen == [1, 2, 3] and cur.done and cur.pasted == {1, 2, 3}
    assert not cur.has_next() and cur.remaining == 0


def test_cursor_skips_excluded_and_follows_later_changes():
    session = make_session(4)
    cur = core.RaptureFifoCursor(frames_of(session))
    cur.mark_pasted(cur.peek())                      # 1 を貼った
    session.exclude(2)                               # 貼る前に 2 を除外
    cur.update(frames_of(session))
    assert cur.peek().frame_id == 3                  # 除外したコマは飛ばされる
    session.add(str(TMP / "x-005.png"), number=5, width=1, height=1)   # 撮り足し → 後ろに足される
    cur.update(frames_of(session))
    ids = []
    while cur.has_next():
        ids.append(cur.peek().frame_id)
        cur.mark_pasted(cur.peek())
    assert ids == [3, 4, 5]
    # 全部貼ったあとに撮り足すと、続けて貼れる
    session.add(str(TMP / "x-006.png"), number=6, width=1, height=1)
    cur.update(frames_of(session))
    assert cur.has_next() and cur.peek().frame_id == 6 and not cur.done


def test_cursor_excluding_pasted_frame_drops_its_mark():
    session = make_session(3)
    cur = core.RaptureFifoCursor(frames_of(session))
    cur.mark_pasted(cur.peek())
    cur.mark_pasted(cur.peek())                      # 1, 2 を貼った
    session.exclude(1)
    cur.update(frames_of(session))
    assert cur.pasted == {2} and cur.pasted_count == 1 and cur.total == 2


def test_cursor_restored_frame_before_position_is_not_pasted():
    session = make_session(3)
    cur = core.RaptureFifoCursor(frames_of(session))
    cur.mark_pasted(cur.peek())
    cur.mark_pasted(cur.peek())                      # 位置は 3
    session.exclude(1)
    cur.update(frames_of(session))
    session.restore(1)
    cur.update(frames_of(session))
    assert cur.peek().frame_id == 3                  # 通り過ぎた 1 は貼らない(巻き戻しで貼れる)


def test_cursor_missing_skip_rewind_seek():
    session = make_session(4)
    cur = core.RaptureFifoCursor(frames_of(session))
    cur.mark_missing(cur.peek())
    assert cur.peek().frame_id == 2 and cur.pasted == set() and cur.missing == {1}
    assert cur.skip() and cur.peek().frame_id == 3
    cur.mark_pasted(cur.peek())
    assert cur.pasted == {3}
    cur.rewind()
    assert cur.peek().frame_id == 1 and cur.pasted == set() and cur.missing == set()
    assert cur.seek(3) and cur.peek().frame_id == 3
    cur.mark_pasted(cur.peek())
    assert cur.seek(2)                               # 戻ると、その位置以降の印が消える
    assert cur.pasted == set() and cur.peek().frame_id == 2
    session.exclude(4)
    cur.update(frames_of(session))
    assert not cur.seek(4) and not cur.seek(99)      # 除外済み・無いコマには移れない
    while cur.has_next():
        cur.skip()
    assert not cur.skip()                            # もう飛ばすものが無い


def test_cursor_start_id_and_finish_rules():
    session = make_session(3)
    cur = core.RaptureFifoCursor(frames_of(session), start_id=2)
    assert cur.peek().frame_id == 2 and cur.remaining == 2
    cur.mark_pasted(cur.peek())
    cur.mark_pasted(cur.peek())
    assert cur.done
    # 付箋が開いている間は、全部貼っても終えない
    assert not cur.should_finish(True)
    cur.update(frames_of(session), closed=True)
    assert cur.should_finish(True) and not cur.should_finish(False)
    # 閉じていても、残りがあれば終えない
    cur.rewind()
    assert not cur.should_finish(True)
    # 空の連番は「全部貼った」ではない
    assert not core.RaptureFifoCursor([], closed=True).should_finish(True)


def test_cursor_status_text_and_payload():
    session = make_session(3)
    cur = core.RaptureFifoCursor(frames_of(session))
    assert cur.status_text("10:15:00") == "Rapture　[10:15:00]　0/3 貼付け済　次は ① -001"
    cur.mark_pasted(cur.peek())
    assert cur.status_text() == "Rapture　1/3 貼付け済　次は ② -002"
    assert cur.progress_payload("sid") == {"session_id": "sid", "pasted": [1], "next": 2}
    cur.mark_pasted(cur.peek())
    cur.mark_pasted(cur.peek())
    assert "次の1枚を撮ると続けて貼れます" in cur.status_text()
    assert cur.progress_payload("sid")["next"] is None
    cur.closed = True
    assert cur.status_text().endswith("全部貼付け済")
    assert "まだ1枚もありません" in core.RaptureFifoCursor([]).status_text()


def test_can_paste_state_only_does_not_touch_files():
    # has_next / peek はファイルを一切見ない(フックスレッドから呼ばれるため)。存在しないパスでも答えられる。
    cur = core.RaptureFifoCursor([core.FrameInfo(1, 1, "Z:/definitely/not/here.png")])
    assert cur.has_next()


def test_module_sources():
    root = Path(__file__).resolve().parent.parent
    for name in ("rapture_fifo_core.py", "rapture_ipc.py"):
        raw = (root / name).read_bytes()
        assert b"\r" not in raw, name
        text = raw.decode("utf-8")
        assert "PySide6" not in text.replace("PySide6 を import しない", ""), name
        assert "keyboard" not in text.replace("keyboard にも", "").replace("keyboard を", ""), name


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
    shutil.rmtree(TMP, ignore_errors=True)
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
