# tests/test_rapture_ext.py
# Rapture 第4段階(拡張)・スマホへ送る(QR)の、画面に依存しない部分(rapture_ext.py)を確かめる。
# 設定の読み出し・環境1の判定・連番を詰める計画と2段階リネーム(衝突・ロールバック)・
# ファイルの置き換え・一時PNGの掃除。実ファイルは一時フォルダだけ。Qt は使わない。
#
#   & "$env:USERPROFILE\.venvs\tray-tools\Scripts\python.exe" tests\test_rapture_ext.py
#
# pytest が無くても動くよう、素の assert と自前の実行器で書いてある。
import faulthandler
import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

import rapture_ext as rx  # noqa: E402

faulthandler.dump_traceback_later(120, exit=True)

TMP = Path(tempfile.mkdtemp(prefix="rapture_ext_test_"))
_counter = [0]


def new_dir() -> Path:
    _counter[0] += 1
    d = TMP / f"d{_counter[0]}"
    d.mkdir()
    return d


def make_files(folder: Path, numbers, stem="rapture_t", ext=".png"):
    frames = []
    for i, n in enumerate(numbers, start=1):
        path = folder / f"{stem}-{n:03d}{ext}"
        path.write_bytes(f"data{n}".encode())
        frames.append(SimpleNamespace(frame_id=i, number=n, path=str(path)))
    return frames


# --------------------------------------------------------------------------
# 設定・環境
# --------------------------------------------------------------------------
def test_load_config_defaults_and_bad_types():
    assert rx.load_config(None) == rx.DEFAULT_CONFIG
    assert rx.load_config({"compact_confirm": False})["compact_confirm"] is False
    assert rx.load_config({"compact_confirm": "no", "phone_send": 1}) == rx.DEFAULT_CONFIG


def test_defaults_match_settings_py():
    import settings
    assert settings.DEFAULT_SETTINGS["rapture_ext"] == rx.DEFAULT_CONFIG


def test_phone_enabled_only_in_environment_1():
    d = new_dir()
    path = d / "settings.json"
    assert rx.phone_enabled(path) is False             # ファイルが無い
    for env, expected in ((None, False), (2, False), (3, False), (1, True), ("1", False), (True, False)):
        data = {} if env is None else {"environment": env}
        path.write_text(json.dumps(data), encoding="utf-8")
        assert rx.phone_enabled(path) is expected, env
    path.write_text(json.dumps({"environment": 1, "rapture_ext": {"phone_send": False}}), encoding="utf-8")
    assert rx.phone_enabled(path) is False
    path.write_text("{broken", encoding="utf-8")
    assert rx.phone_enabled(path) is False
    assert rx.phone_enabled(None) is False
    # 読むだけ: 無いファイルを作らない
    missing = d / "none.json"
    rx.phone_enabled(missing)
    assert not missing.exists()


# --------------------------------------------------------------------------
# 連番を詰める: 計画
# --------------------------------------------------------------------------
def test_plan_no_gaps_means_no_moves():
    frames = make_files(new_dir(), [1, 2, 3])
    plan = rx.plan_compaction(frames)
    assert plan.ok and plan.moves == [] and plan.count == 3


def test_plan_closes_gaps_in_capture_order():
    d = new_dir()
    frames = make_files(d, [1, 2, 4, 7])
    plan = rx.plan_compaction(frames)
    assert plan.ok
    assert [(m.old_number, m.new_number) for m in plan.moves] == [(4, 3), (7, 4)]
    assert Path(plan.moves[0].new_path).name == "rapture_t-003.png"
    assert Path(plan.moves[1].new_path).parent == d
    assert "→" in rx.summarize_plan(plan) and "Ctrl+Z" in rx.summarize_plan(plan)


def test_plan_starts_from_one_when_first_is_missing():
    frames = make_files(new_dir(), [3, 4])
    plan = rx.plan_compaction(frames)
    assert [(m.old_number, m.new_number) for m in plan.moves] == [(3, 1), (4, 2)]


def test_plan_keeps_extension_and_width():
    frames = make_files(new_dir(), [2], ext=".jpg")
    plan = rx.plan_compaction(frames)
    assert Path(plan.moves[0].new_path).name == "rapture_t-001.jpg"


def test_plan_refuses_unexpected_name_or_number_mismatch():
    d = new_dir()
    frames = make_files(d, [1, 3])
    frames[1].path = str(d / "other.png")
    plan = rx.plan_compaction(frames)
    assert not plan.ok and plan.moves == []
    frames = make_files(new_dir(), [1, 3])
    frames[1].number = 5     # 名前の番号(003)と食い違う
    assert not rx.plan_compaction(frames).ok


def test_plan_refuses_missing_file_and_foreign_clash():
    d = new_dir()
    frames = make_files(d, [1, 3])
    os.remove(frames[1].path)
    plan = rx.plan_compaction(frames)
    assert not plan.ok and "見つからない" in plan.reason
    # 除外してファイルを残している(session モード)など、動かす以外の同名がある
    d = new_dir()
    frames = make_files(d, [1, 3])
    (d / "rapture_t-002.png").write_bytes(b"leftover")
    plan = rx.plan_compaction(frames)
    assert not plan.ok and "既にある" in plan.reason and plan.moves == []


def test_plan_refuses_non_monotonic_numbers():
    frames = make_files(new_dir(), [1, 2, 3])
    frames[2].number = 2
    assert not rx.plan_compaction(frames).ok


def test_plan_dup_suffix_name_is_handled():
    d = new_dir()
    path = d / "rapture_t-004_2.png"
    path.write_bytes(b"x")
    frames = [SimpleNamespace(frame_id=1, number=4, path=str(path))]
    plan = rx.plan_compaction(frames)
    assert plan.ok and Path(plan.moves[0].new_path).name == "rapture_t-001.png"


# --------------------------------------------------------------------------
# 連番を詰める: 2段階リネームとロールバック
# --------------------------------------------------------------------------
def listing(d: Path):
    return {p.name: p.read_bytes() for p in sorted(d.iterdir())}


def test_apply_renames_chain_does_not_clobber():
    d = new_dir()
    frames = make_files(d, [1, 2, 4, 5])      # 4→3, 5→4 (5→4 の先は動かす 4 の今の名前)
    plan = rx.plan_compaction(frames)
    result = rx.apply_renames([(m.old_path, m.new_path) for m in plan.moves])
    assert result.ok and not result.stranded
    assert listing(d) == {"rapture_t-001.png": b"data1", "rapture_t-002.png": b"data2",
                          "rapture_t-003.png": b"data4", "rapture_t-004.png": b"data5"}


def test_apply_renames_swap_cycle():
    d = new_dir()
    (d / "a.png").write_bytes(b"A")
    (d / "b.png").write_bytes(b"B")
    result = rx.apply_renames([(str(d / "a.png"), str(d / "b.png")), (str(d / "b.png"), str(d / "a.png"))])
    assert result.ok
    assert listing(d) == {"a.png": b"B", "b.png": b"A"}


def test_apply_renames_rolls_back_on_failure_in_phase1_and_phase2():
    for fail_at in range(1, 7):        # 6回の rename(1段階目3 + 2段階目3)のどこで失敗しても全部戻る
        d = new_dir()
        frames = make_files(d, [2, 3, 5])
        before = listing(d)
        plan = rx.plan_compaction(frames)
        calls = [0]

        def flaky(src, dst, _calls=calls, _fail=fail_at):
            _calls[0] += 1
            if _calls[0] == _fail:
                raise PermissionError("使用中")
            os.rename(src, dst)

        result = rx.apply_renames([(m.old_path, m.new_path) for m in plan.moves], rename=flaky)
        assert not result.ok and "使用中" in result.error, fail_at
        assert not result.stranded, fail_at
        assert listing(d) == before, fail_at


def test_apply_renames_reports_stranded_when_rollback_also_fails():
    d = new_dir()
    frames = make_files(d, [2, 3])
    plan = rx.plan_compaction(frames)
    calls = [0]

    def very_flaky(src, dst):
        calls[0] += 1
        if calls[0] >= 2:          # 1回目だけ成功、あとは戻しも含めて全部失敗
            raise PermissionError("ロック")
        os.rename(src, dst)

    result = rx.apply_renames([(m.old_path, m.new_path) for m in plan.moves], rename=very_flaky)
    assert not result.ok and result.stranded
    assert ".rcmp" in result.stranded[0][0]


def test_apply_renames_prechecks_leave_files_alone():
    d = new_dir()
    frames = make_files(d, [1, 3])
    (d / "rapture_t-002.png").write_bytes(b"other")
    before = listing(d)
    r = rx.apply_renames([(frames[1].path, str(d / "rapture_t-002.png"))])
    assert not r.ok and listing(d) == before
    r = rx.apply_renames([(str(d / "none.png"), str(d / "x.png"))])
    assert not r.ok
    r = rx.apply_renames([(frames[0].path, str(d / "z.png")), (frames[1].path, str(d / "z.png"))])
    assert not r.ok and listing(d) == before


# --------------------------------------------------------------------------
# 差し替え(ファイルの置き換え)
# --------------------------------------------------------------------------
def test_replace_file_atomic_success_and_failure_keeps_original():
    d = new_dir()
    target = d / "f.png"
    target.write_bytes(b"old")
    ok, err = rx.write_bytes_atomic(target, b"new")
    assert ok and target.read_bytes() == b"new"
    assert sorted(p.name for p in d.iterdir()) == ["f.png"]      # 一時ファイルが残らない
    ok, err = rx.replace_file_atomic(target, lambda tmp: False)
    assert not ok and target.read_bytes() == b"new" and sorted(p.name for p in d.iterdir()) == ["f.png"]

    def boom(tmp):
        Path(tmp).write_bytes(b"half")
        raise OSError("ディスクが満杯")

    ok, err = rx.replace_file_atomic(target, boom)
    assert not ok and "満杯" in err and target.read_bytes() == b"new"
    assert sorted(p.name for p in d.iterdir()) == ["f.png"]


# --------------------------------------------------------------------------
# スマホ送信の一時ファイル
# --------------------------------------------------------------------------
class FakeImage:
    def __init__(self, ok=True):
        self.ok = ok

    def save(self, path, fmt):
        assert fmt == "PNG"
        Path(path).write_bytes(b"\x89PNG fake")
        return self.ok


def test_write_phone_png_and_sweep():
    d = new_dir() / "phone"
    old = d
    old.mkdir()
    stale = old / "rapture_old.png"
    stale.write_bytes(b"x")
    long_ago = time.time() - rx.PHONE_TEMP_MAX_AGE_S - 100
    os.utime(stale, (long_ago, long_ago))
    fresh = old / "rapture_fresh.png"
    fresh.write_bytes(b"x")
    path = rx.write_phone_png(FakeImage(), directory=old)
    assert path is not None and path.exists() and path.parent == old
    assert not stale.exists() and fresh.exists()       # 古いものだけ消える
    rx.remove_quietly(path)
    assert not path.exists()
    rx.remove_quietly(path)                            # 無くても例外にならない
    assert rx.write_phone_png(FakeImage(ok=False), directory=old) is None


def test_phone_temp_dir_is_dedicated_under_temp():
    d = rx.phone_temp_dir()
    assert d.name == rx.PHONE_TEMP_NAME and d.parent == Path(tempfile.gettempdir())


def test_module_has_no_qt_and_lf():
    src = (Path(rx.__file__)).read_bytes()
    assert b"\r\n" not in src
    text = src.decode("utf-8")
    assert "import PySide6" not in text and "from PySide6" not in text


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
    shutil.rmtree(TMP, ignore_errors=True)
    os._exit(1 if failed else 0)


if __name__ == "__main__":
    main()
