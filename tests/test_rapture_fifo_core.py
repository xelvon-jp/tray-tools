# tests/test_rapture_fifo_core.py
# Rapture FIFO 貼り付けの、画面に依存しない部分(rapture_fifo_core.py)のテスト。Qt 不要。
#   - 設定の読み出し(型・範囲違いは既定へ戻る)・settings.py の既定値との一致
#   - マニフェスト: 作る→書く→読むの往復・原子的な書き込み・壊れたものの扱い・
#     専用フォルダ以外のパスを拒む・古いものの掃除・待ち受け名から探す
#   - 段階B(付箋が正本): マニフェストの order / fifo(next・sel_seq)の往復と検証・next_after・
#     付箋の選択(sel_seq)が新しいときだけ採用する貼る対象の決め方・行き違いのルール
#   - RaptureFifoCursor: 撮った順・除外/あとから足されたコマ/見つからないコマ・巻き戻し/飛ばす・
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


def test_cursor_missing_skip_rewind():
    # 段階B: 本体は独自の位置(pos_id)・seek を持たない。最後に貼った(飛ばした)コマの並びの次が次。
    session = make_session(4)
    cur = core.RaptureFifoCursor(frames_of(session))
    assert not hasattr(cur, "seek") and not hasattr(cur, "pos_id")
    cur.mark_missing(cur.peek())
    assert cur.peek().frame_id == 2 and cur.pasted == set() and cur.missing == {1}
    assert cur.skip() and cur.peek().frame_id == 3
    cur.mark_pasted(cur.peek())
    assert cur.pasted == {3}
    cur.rewind()
    assert cur.peek().frame_id == 1 and cur.pasted == set() and cur.missing == set()
    while cur.has_next():
        cur.skip()
    assert not cur.skip()                            # もう飛ばすものが無い


def test_cursor_start_at_and_finish_rules():
    session = make_session(3)
    cur = core.RaptureFifoCursor(frames_of(session))
    assert cur.start_at(2) and cur.peek().frame_id == 2 and cur.remaining == 2   # 古い付箋の「このコマから」
    assert cur.start_at(1) and cur.peek().frame_id == 1
    assert not cur.start_at(99)
    cur.start_at(2)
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
    assert cur.progress_payload("sid") == {
        "session_id": "sid", "mode": True, "last": 1, "pasted": [1], "skipped": [], "next": 2,
        "based_on_sel_seq": 0}
    cur.mark_pasted(cur.peek())
    cur.mark_pasted(cur.peek())
    assert "次の1枚を撮ると続けて貼れます" in cur.status_text()
    assert cur.progress_payload("sid")["next"] is None
    cur.closed = True
    assert cur.status_text().endswith("全部貼付け済")
    assert "まだ1枚もありません" in core.RaptureFifoCursor([]).status_text()


# --- 段階B: 付箋が正本(order / fifo / sel_seq) ----------------------------------
def fifo_manifest(session, next_id, sel_seq, order=None, active=True):
    data = core.build_manifest(session, "traytools.rapture.123.45", "C:/x",
                               fifo=core.build_fifo_section(active, next_id, sel_seq, [1]))
    if order is not None:
        data["order"] = order
    return core.parse_manifest(data)


def test_manifest_order_and_fifo_roundtrip_and_defaults():
    session = make_session(4)
    session.exclude(2)
    data = core.build_manifest(session, "traytools.rapture.1.2", "C:/x",
                               fifo=core.build_fifo_section(True, 3, 7, {4, 1}))
    assert data["order"] == [1, 3, 4]                                  # 有効なコマの id(撮った順)
    assert data["fifo"] == {"active": True, "next": 3, "sel_seq": 7, "pasted": [1, 4], "restart_seq": 0}
    path = core.manifest_path_for("o.1.2", TMP)
    core.write_manifest_atomic(path, data)
    m = core.read_manifest(path)
    assert m.order == [1, 3, 4] and m.fifo == {"active": True, "next": 3, "sel_seq": 7, "pasted": [1, 4], "restart_seq": 0}
    # 付箋がモード中でなければ fifo 節は無い。order が無い(古い付箋)ときは id 順の有効なコマ
    plain = core.build_manifest(session, "traytools.rapture.1.2", "C:/x")
    assert "fifo" not in plain
    old = dict(plain)
    del old["order"]
    assert core.parse_manifest(old).order == [1, 3, 4] and core.parse_manifest(old).fifo is None
    # order の検証: 無い id・除外済み・重複・型違いは落とす。並びは付箋の指定に従う(id の大小に頼らない)
    weird = dict(plain)
    weird["order"] = [4, 2, 99, 4, "x", True, 1, 3]
    assert core.parse_manifest(weird).order == [4, 1, 3]
    weird["order"] = "x"
    assert core.parse_manifest(weird).order == [1, 3, 4]
    # fifo 節の検証
    for bad in ("x", [], 5, None):
        broken = dict(plain)
        broken["fifo"] = bad
        assert core.parse_manifest(broken).fifo is None
    broken = dict(plain)
    broken["fifo"] = {"active": 1, "next": "3", "sel_seq": -4, "pasted": "x"}
    assert core.parse_manifest(broken).fifo == {"active": True, "next": None, "sel_seq": 0, "pasted": [], "restart_seq": 0}


def test_next_after_rules():
    frames = frames_of(make_session(5))
    assert core.next_after([1, 2, 3], None, frames) == 1
    assert core.next_after([1, 2, 3], 1, frames) == 2
    assert core.next_after([1, 2, 3], 3, frames) is None            # 最後の次は無い
    assert core.next_after([], None, frames) is None
    # 最後に貼ったコマが除外されて order に無いとき: frames 上の位置で、それより後ろの最初のコマ
    assert core.next_after([1, 3, 4, 5], 2, frames) == 3
    assert core.next_after([1, 3], 5, frames) is None
    assert core.next_after([1, 3], 77, frames) is None              # 知らない id は貼り直さない
    # 並びは order に従う(frame_id の大小は使わない)
    assert core.next_after([3, 1, 2], 3, frames) == 1 and core.next_after([3, 1, 2], 1, frames) == 2


def test_cursor_sel_seq_wins_only_when_newer():
    session = make_session(5)
    cur = core.RaptureFifoCursor()
    m = fifo_manifest(session, 1, 1)
    cur.update(m.frames, m.closed, m.order, m.fifo)
    assert cur.peek().frame_id == 1 and cur.source() == "sel" and cur.sel_known == 1
    cur.mark_pasted(cur.peek(), 1)                                   # 貼れた: 選択を採用済みに
    # 付箋が進めた(sel_seq は同じまま next だけ変わった) → 付箋の next ではなく、並びの次
    m = fifo_manifest(session, 3, 1)
    cur.update(m.frames, m.closed, m.order, m.fifo)
    assert cur.peek().frame_id == 2 and cur.source() == "local"
    # 付箋が 4 を選んだ(sel_seq が新しい) → 付箋の選択が勝つ
    m = fifo_manifest(session, 4, 2)
    cur.update(m.frames, m.closed, m.order, m.fifo)
    assert cur.peek().frame_id == 4 and cur.source() == "sel"
    cur.mark_pasted(cur.peek(), 2)
    m = fifo_manifest(session, 4, 2)
    cur.update(m.frames, m.closed, m.order, m.fifo)
    assert cur.peek().frame_id == 5 and cur.source() == "local"      # 並びの次(4,5 と続けて貼れる)
    cur.mark_pasted(cur.peek(), 2)
    assert cur.peek() is None and cur.done                           # 全部貼った
    # 全部貼った後に、付箋が 2 を選び直した → もう一度貼れ、その次は並びの次
    m = fifo_manifest(session, 2, 3)
    cur.update(m.frames, m.closed, m.order, m.fifo)
    assert cur.peek().frame_id == 2 and not cur.done
    cur.mark_pasted(cur.peek(), 3)
    m = fifo_manifest(session, 2, 3)
    cur.update(m.frames, m.closed, m.order, m.fifo)
    assert cur.peek().frame_id == 3


def test_cursor_selection_not_adopted_until_pasted_and_newer_selection_kept():
    session = make_session(5)
    cur = core.RaptureFifoCursor()
    m = fifo_manifest(session, 3, 5)
    cur.update(m.frames, m.closed, m.order, m.fifo)
    # 送れなかった(貼れなかった)ので採用しない: 読み直しても同じ選択がまた勝つ
    cur.update(m.frames, m.closed, m.order, m.fifo)
    assert cur.peek().frame_id == 3 and cur.sel_known == 5
    # 貼っている間(3 を決めた時点の sel_seq=5)に、付箋が 2 を選び直した(sel_seq=6)→ 6 は次の Ctrl+V のために残る
    m6 = fifo_manifest(session, 2, 6)
    cur.update(m6.frames, m6.closed, m6.order, m6.fifo)
    cur.mark_pasted(session_frame(m6, 3), 5)
    assert cur.last_id == 3 and cur.peek().frame_id == 2 and cur.source() == "sel" and cur.sel_known == 6
    # 付箋の選択が「次なし」(最後のコマの除外など)
    m7 = fifo_manifest(session, None, 7)
    cur.update(m7.frames, m7.closed, m7.order, m7.fifo)
    assert cur.peek() is None and cur.done
    # 選ばれたコマが除外されていたら、付箋の選択は使わず並びの次へ倒す
    session.exclude(5)
    m8 = fifo_manifest(session, 5, 8)
    cur.update(m8.frames, m8.closed, m8.order, m8.fifo)
    assert cur.source() == "local" and cur.peek().frame_id == 4


def session_frame(manifest, frame_id):
    return next(f for f in manifest.frames if f.frame_id == frame_id)


def test_cursor_first_target_uses_fifo_next_then_order_start_and_rewind():
    session = make_session(4)
    # まだ何も貼っていない & 付箋がモード中(fifo.active): 付箋の next(sel_seq が 0 でも)
    m = fifo_manifest(session, 3, 0)
    cur = core.RaptureFifoCursor(m.frames, m.closed, m.order, m.fifo)
    assert cur.peek().frame_id == 3 and cur.source() == "start"
    # 先頭へ戻された直後は fifo.next ではなく並びの先頭
    cur.rewind()
    assert cur.peek().frame_id == 1
    # 付箋が fifo を持たない(トレイから始めた・古い付箋)ときは並びの先頭
    cur2 = core.RaptureFifoCursor(frames_of(session))
    assert cur2.peek().frame_id == 1
    # 並びを付箋が決めている(frame_id の大小に頼らない)
    m2 = fifo_manifest(session, None, 0, order=[4, 2, 1, 3], active=False)
    cur3 = core.RaptureFifoCursor(m2.frames, m2.closed, m2.order, m2.fifo)
    assert cur3.peek().frame_id == 4
    cur3.mark_pasted(cur3.peek())
    assert cur3.peek().frame_id == 2
    # 貼った後に最後のコマが除外されても、frames 上の位置で次へ進む
    session.exclude(2)
    m3 = core.parse_manifest(core.build_manifest(session, "traytools.rapture.1.2", "C:/x"))
    cur4 = core.RaptureFifoCursor(m3.frames, m3.closed, m3.order)
    cur4.mark_pasted(session_frame(m3, 1))
    cur4.update(m3.frames, m3.closed, m3.order)
    assert cur4.peek().frame_id == 3


def test_new_config_keys():
    assert core.DEFAULT_CONFIG["done_ctrl_v"] == "swallow" and core.DEFAULT_CONFIG["frame_px"] == 4
    assert core.DEFAULT_CONFIG["min_opacity_in_mode"] == 0.6
    assert core.load_config({"done_ctrl_v": "pass"})["done_ctrl_v"] == "pass"
    assert core.load_config({"done_ctrl_v": "x"})["done_ctrl_v"] == "swallow"
    for ok in (0, 8):
        assert core.load_config({"frame_px": ok})["frame_px"] == ok
    for bad in (-1, 9, True, "4", 1.5):
        assert core.load_config({"frame_px": bad})["frame_px"] == 4, bad
    assert core.load_config({"min_opacity_in_mode": 1})["min_opacity_in_mode"] == 1.0
    assert core.load_config({"min_opacity_in_mode": 0.2})["min_opacity_in_mode"] == 0.2
    for bad in (0.1, 1.1, True, "x"):
        assert core.load_config({"min_opacity_in_mode": bad})["min_opacity_in_mode"] == 0.6, bad
    # settings.json からの読み出し(無い・壊れているときは既定)
    p = TMP / "s.json"
    p.write_text(json.dumps({"rapture_fifo": {"frame_px": 2}}), encoding="utf-8")
    assert core.read_config(p)["frame_px"] == 2
    assert core.read_config(TMP / "nope.json") == core.DEFAULT_CONFIG
    p.write_text("{bad", encoding="utf-8")
    assert core.read_config(p) == core.DEFAULT_CONFIG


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
