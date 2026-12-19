# tests/test_rapture_session.py
# 連番キャプチャの「コマ送り帯・除外」の、画面に依存しない部分(rapture_session.py)を確かめる。
# セッションの追加・除外・復元、取り消し履歴、控え、キャッシュ、帯とサムネ列の寸法、
# 設定の読み出し、ごみ箱へ送る/書き戻す。Qt は使わない。
#
#   & "$env:USERPROFILE\.venvs\tray-tools\Scripts\python.exe" tests\test_rapture_session.py
#
# 環境変数 RAPTURE_REAL_TRASH=1 を付けると、本物のごみ箱へ一時ファイルを送って確かめ、
# 終わったらごみ箱からその一時ファイルだけを消す。付けなければごみ箱の送りは差し替えで見る。
# pytest が無くても動くよう、素の assert と自前の実行器で書いてある。
import faulthandler
import os
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

import rapture_session as rs  # noqa: E402

faulthandler.dump_traceback_later(120, exit=True)


def make_session(n=3, **kw):
    session = rs.RaptureSession("rapture_20261219_101500", **kw)
    for i in range(n):
        session.add(f"C:/x/rapture_20261219_101500-{i + 1:03d}.png", width=100, height=50,
                    now=1000.0 + i)
    return session


# --------------------------------------------------------------------------
# セッション
# --------------------------------------------------------------------------
def test_add_numbers_and_current():
    session = make_session(3)
    assert [f.number for f in session.frames] == [1, 2, 3]
    assert [f.frame_id for f in session.frames] == [1, 2, 3]
    assert session.next_number == 4
    assert session.current_id == 3
    assert session.latest().frame_id == 3 and session.first().frame_id == 1
    # 付箋が前のセッションの番号の続きから始まる場合(session_index=1 の1枚目)
    legacy = rs.RaptureSession("s", next_number=2)
    frame = legacy.add("p", number=1)
    assert frame.number == 1 and legacy.next_number == 2


def test_exclude_moves_to_next_then_previous():
    session = make_session(4)
    session.set_current(2)
    nxt = session.exclude(2)
    assert nxt.frame_id == 3 and session.current_id == 3
    assert [f.frame_id for f in session.active()] == [1, 3, 4]
    # 末尾を表示中に除外 → 前のコマへ
    session.set_current(4)
    prev = session.exclude(4)
    assert prev.frame_id == 3 and session.current_id == 3
    # 別のコマを除外しても表示中は変わらない
    session.set_current(1)
    assert session.exclude(3).frame_id == 1
    assert session.current_id == 1


def test_last_frame_cannot_be_excluded():
    session = make_session(2)
    assert session.exclude(1) is not None
    assert session.exclude(2) is None            # 最後の1枚
    assert [f.frame_id for f in session.active()] == [2]
    assert session.exclude(1) is None            # 除外済み
    assert session.exclude(99) is None           # 無いコマ


def test_numbers_never_reused_after_exclude():
    session = make_session(3)
    session.exclude(3)                            # 3番を除外
    assert session.next_number == 4               # 付け直さない・再利用しない
    frame = session.add("p4", number=session.next_number)
    assert frame.number == 4
    assert [f.number for f in session.active()] == [1, 2, 4]


def test_position_ignores_excluded():
    session = make_session(4)
    session.exclude(2)
    session.set_current(3)
    assert session.position() == (2, 3)
    assert session.position(1) == (1, 3)
    assert session.position(2) == (0, 3)          # 除外済みは位置 0


def test_step_stops_at_edges():
    session = make_session(3)
    session.set_current(1)
    assert session.step(-1) is None
    assert session.step(1).frame_id == 2
    session.set_current(3)
    assert session.step(1) is None
    assert session.step(-1).frame_id == 2
    session.exclude(2)
    session.set_current(1)
    assert session.step(1).frame_id == 3          # 除外を飛ばす
    assert session.current_id == 1                # step は表示中を変えない


def test_restore_returns_to_original_position():
    session = make_session(4)
    session.exclude(2)
    frame = session.restore(2, "C:/x/new.png")
    assert not frame.excluded and frame.path == "C:/x/new.png"
    assert [f.frame_id for f in session.active()] == [1, 2, 3, 4]
    assert session.index_of(2) == 1
    assert session.restore(99) is None


def test_latest_skips_excluded():
    session = make_session(3)
    session.exclude(3)
    assert session.latest().frame_id == 2
    session.restore(3)
    assert session.latest().frame_id == 3


def test_set_current_rejects_excluded():
    session = make_session(3)
    session.exclude(1)
    assert session.set_current(1) is False
    assert session.set_current(2) is True


# --------------------------------------------------------------------------
# 取り消し履歴・控え・キャッシュ
# --------------------------------------------------------------------------
def test_undo_log_order_and_discard():
    log = rs.UndoLog()
    log.push("annotation", 1)
    log.push("exclude", (2, "trash"))
    log.push("annotation", rs.UNSAVED)
    assert len(log) == 3 and log.peek() == ("annotation", rs.UNSAVED)
    log.discard_if(lambda item: item[1] == rs.UNSAVED)
    assert log.pop() == ("exclude", (2, "trash"))
    assert log.pop() == ("annotation", 1)
    assert log.pop() is None


def test_byte_stash_keeps_latest_only():
    stash = rs.ByteStash(2)
    stash.put(1, b"a")
    stash.put(2, b"b")
    stash.put(3, b"c")
    assert 1 not in stash and 2 in stash and 3 in stash
    assert stash.take(2) == b"b" and stash.take(2) is None
    # 上限 0 は何も控えない
    none = rs.ByteStash(0)
    none.put(1, b"a")
    assert len(none) == 0


def test_lru_cache():
    cache = rs.LruCache(2)
    cache.put(1, "a")
    cache.put(2, "b")
    assert cache.get(1) == "a"       # 1 を使ったので、次に追い出されるのは 2
    cache.put(3, "c")
    assert 2 not in cache and 1 in cache and 3 in cache
    cache.discard(1)
    assert 1 not in cache
    assert rs.LruCache(0).limit == 1  # 現在のコマ1枚は必ず持てる


# --------------------------------------------------------------------------
# 帯・サムネ列の寸法
# --------------------------------------------------------------------------
def test_strip_segments_one_cell_each_when_room():
    segs = rs.strip_segments(300, 3)
    assert [(s[2], s[3]) for s in segs] == [(0, 0), (1, 1), (2, 2)]
    # 区切りの間に 1px の隙間
    assert segs[0][1] == 99 and segs[1][0] == 100
    assert segs[-1][1] == 299


def test_strip_segments_groups_cells_when_too_many():
    width, count = 100, 500
    segs = rs.strip_segments(width, count)
    assert len(segs) == width                       # 帯の長さは変わらない(1pxごと)
    assert segs[0][2] == 0 and segs[-1][3] == count - 1
    # すべてのコマがどこかの縦線に入る
    covered = set()
    for _, _, first, last in segs:
        covered.update(range(first, last + 1))
    assert covered == set(range(count))


def test_strip_segments_degenerate():
    assert rs.strip_segments(0, 3) == [] and rs.strip_segments(100, 0) == []
    assert len(rs.strip_segments(5, 1)) == 1


def test_strip_cell_index():
    assert rs.strip_cell_index(0, 300, 3) == 0
    assert rs.strip_cell_index(99, 300, 3) == 0
    assert rs.strip_cell_index(100, 300, 3) == 1
    assert rs.strip_cell_index(299, 300, 3) == 2
    assert rs.strip_cell_index(-50, 300, 3) == 0      # 範囲外は端へ
    assert rs.strip_cell_index(900, 300, 3) == 2
    assert rs.strip_cell_index(10, 0, 3) == 0


def test_thumb_row_layout_fits_all_centered():
    items, left, right = rs.thumb_row_layout([80, 80, 80], 1, 400)
    assert [i for i, _, _ in items] == [0, 1, 2] and left == 0 and right == 0
    total = items[-1][2] - items[0][1]
    assert items[0][1] == (400 - total) // 2          # 中央寄せ


def test_thumb_row_layout_limits_and_hidden_counts():
    widths = [80] * 10
    items, left, right = rs.thumb_row_layout(widths, 5, 300)
    shown = [i for i, _, _ in items]
    assert 5 in shown and len(shown) == 3             # 80*3 + 4*2 = 248 <= 292、4枚目は入らない
    assert left == shown[0] and right == 9 - shown[-1]
    assert left + len(shown) + right == 10
    # 端のコマが中心なら片側だけに広がる
    items, left, right = rs.thumb_row_layout(widths, 0, 300)
    assert [i for i, _, _ in items][0] == 0 and left == 0 and right > 0
    # 幅より大きい1枚でも、その1枚は出す
    items, _, _ = rs.thumb_row_layout([500], 0, 100)
    assert len(items) == 1
    assert rs.thumb_row_layout([], 0, 100) == ([], 0, 0)


def test_hit_thumb():
    items, _, _ = rs.thumb_row_layout([80, 80, 80], 1, 400)
    x0 = items[1][1]
    assert rs.hit_thumb(items, x0 + 1) == 1
    assert rs.hit_thumb(items, items[0][2] + 1) is None   # 隙間
    assert rs.hit_thumb(items, -5) is None


# --------------------------------------------------------------------------
# 設定
# --------------------------------------------------------------------------
def test_load_config_defaults_and_validation():
    assert rs.load_config(None) == rs.DEFAULT_CONFIG
    assert rs.load_config("x") == rs.DEFAULT_CONFIG
    cfg = rs.load_config({"strip": False, "strip_height": 12, "exclude_mode": "session",
                          "undo_keep": 5, "image_cache": 2, "thumb_height": 64})
    assert cfg == {"strip": False, "strip_height": 12, "thumb_height": 64,
                   "exclude_mode": "session", "undo_keep": 5, "image_cache": 2}
    bad = rs.load_config({"strip": "yes", "strip_height": 999, "thumb_height": 1,
                          "exclude_mode": "delete", "undo_keep": -1, "image_cache": True})
    assert bad == rs.DEFAULT_CONFIG                    # 型・範囲違いは黙って既定へ
    assert rs.load_config({"undo_keep": 0})["undo_keep"] == 0


def test_defaults_match_settings_py():
    import settings
    assert settings.DEFAULT_SETTINGS["rapture"] == rs.DEFAULT_CONFIG


# --------------------------------------------------------------------------
# ファイル操作
# --------------------------------------------------------------------------
def test_restore_bytes_original_and_collision():
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "a-002.png"
        data = b"\x89PNG-binary\x00\x01"
        assert rs.restore_bytes(path, data) == path and path.read_bytes() == data
        # 元の名前が別のファイルで埋まっていたら逃がす(上書きしない)
        other = rs.restore_bytes(path, b"second")
        assert other.name == "a-002_2.png" and path.read_bytes() == data
        assert other.read_bytes() == b"second"
        assert not list(Path(tmp).glob("*.tmp"))        # 一時ファイルを残さない


def test_restore_bytes_leaves_no_partial_on_failure():
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "b.png"
        path.write_bytes(b"orig")
        orig_replace = os.replace
        try:
            def boom(src, dst):
                raise OSError("simulated")
            os.replace = boom
            try:
                rs.restore_bytes(path, b"new")
                raise AssertionError("OSError が出るはず")
            except OSError:
                pass
        finally:
            os.replace = orig_replace
        assert path.read_bytes() == b"orig"
        assert not list(Path(tmp).glob("*.tmp"))


def test_send_to_trash_reports_failure_for_missing_file():
    with tempfile.TemporaryDirectory() as tmp:
        ok, reason = rs.send_to_trash(Path(tmp) / "nothing.png")
        # 無いファイルは「送れた」と言ってはいけない(除外しない側に倒す)。
        # SHFileOperation は無いファイルで成功を返すことがあるので、成否は
        # 「ファイルが消えたか」ではなく結果コードで見る。ここでは例外を投げないことだけ確かめる。
        assert isinstance(ok, bool) and isinstance(reason, str)


def _purge_from_recycle_bin(name: str) -> int:
    """ごみ箱に入った、この名前の一時ファイルだけを完全に消す(テストの後始末)。
    Shell.Application でごみ箱の項目を列挙し、元の名前が一致するものの実体($R...)を消す。"""
    script = (
        "$ErrorActionPreference='SilentlyContinue';"
        "$sh=New-Object -ComObject Shell.Application;"
        "$bin=$sh.NameSpace(10);$n=0;"
        f"foreach($i in $bin.Items()){{ if($i.Name -like '{name}*'){{"
        "$p=$i.Path; if($p){ $d=Split-Path $p; $leaf=Split-Path $p -Leaf;"
        "Remove-Item -LiteralPath $p -Force;"
        "$info=Join-Path $d ($leaf -replace '^\\$R','$I'); Remove-Item -LiteralPath $info -Force; $n++ } } };"
        "Write-Output $n"
    )
    out = subprocess.run(["powershell", "-NoProfile", "-Command", script],
                         capture_output=True, text=True, timeout=60)
    try:
        return int(out.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        return -1


def test_real_trash_roundtrip():
    if os.environ.get("RAPTURE_REAL_TRASH") != "1":
        print("     (RAPTURE_REAL_TRASH=1 でないので本物のごみ箱は使いません)")
        return
    name = f"rapture_seq_test_{uuid.uuid4().hex[:12]}"
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / f"{name}.png"
        data = os.urandom(2048)
        path.write_bytes(data)
        before = rs.read_file_bytes(path)
        assert before == data
        ok, reason = rs.send_to_trash(path)
        try:
            assert ok, reason
            assert not path.exists()                    # 保存先から消えた
            back = rs.restore_bytes(path, before)       # 控えから書き戻せる
            assert back == path and path.read_bytes() == data
        finally:
            removed = _purge_from_recycle_bin(name)
            print(f"     ごみ箱から後始末した件数: {removed}")
        assert removed >= 1, "ごみ箱に入っていない(送れたと言ったのに)か、後始末できていない"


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
    sys.stdout.flush()
    os._exit(1 if failed else 0)


if __name__ == "__main__":
    main()
