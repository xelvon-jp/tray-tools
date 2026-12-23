# dictation_guard.py(音声入力が止まったら音で知らせる)の確認。
# 実際のキーもマイクも使わない。時刻と様子は作り物を渡す。
import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtCore import QCoreApplication  # noqa: E402

import dictation_guard as dg  # noqa: E402

APP = QCoreApplication.instance() or QCoreApplication([])


def run(held_until, record, until, limit=120, warn=15):
    """0.4秒ごとに進めて、鳴った (時刻, 種類) を返す。"""
    now = [0.0]
    played = []
    guard = dg.DictationGuard(
        dict(dg.DEFAULTS, limit_seconds=limit, warn_before_seconds=warn),
        held=lambda: now[0] < held_until,
        capturing=lambda: record[0] <= now[0] < record[1],
        clock=lambda: now[0], play=lambda kind: played.append(kind))
    events = []
    guard.alarm.connect(lambda kind: events.append((round(now[0], 1), kind)))
    while now[0] < until:
        guard.check()
        now[0] = round(now[0] + 0.4, 3)
    assert len(played) == len(events)
    return events


def test_stops_while_held():
    events = run(held_until=135, record=(0.4, 120.4), until=140)
    assert events[0][1] == "warn" and 105 <= events[0][0] <= 107
    stops = [t for t, kind in events if kind == "stopped"]
    assert 121 <= stops[0] <= 122.5
    assert len(stops) >= 4 and stops[-1] < 135


def test_quiet_when_released_normally():
    assert run(held_until=30, record=(0.4, 30), until=40) == []


def test_silence_stop_before_limit():
    events = run(held_until=60, record=(0.4, 25), until=61)
    assert events and all(kind == "stopped" for _t, kind in events)
    assert 25 < events[0][0] < 27.5


def test_key_used_for_other_things():
    assert run(held_until=200, record=(999, 999), until=200) == []


def test_short_gap_is_ignored():
    state = dg.GuardState()
    assert state.step(0, True, True) is None
    assert state.step(5, True, False) is None
    assert state.step(5.4, True, True) is None
    assert state.step(6.3, True, True) is None


def test_alarm_ends():
    stops = run(held_until=900, record=(0.4, 20), until=900)
    assert len(stops) == dg.REPEAT_MAX


def test_config():
    assert dg.load_config({})["enabled"] is False
    config = dg.load_config({"dictation_guard": {
        "enabled": True, "key": "Right Alt", "limit_seconds": "x",
        "warn_before_seconds": 20}})
    assert config["enabled"] and config["key"] == "right alt"
    assert config["limit_seconds"] == 120
    assert config["warn_before_seconds"] == 20


def test_also_device():
    import beep
    names = ["2 - EX-LDGCQ321HD (AMD)", "ヘッドホン (Loop120 by Shokz)"]
    assert beep.pick_device(names, names[0], "loop120") == 1
    assert beep.pick_device(names, names[1], "loop120") is None   # 二重に鳴らさない
    assert beep.pick_device(names[:1], names[0], "loop120") is None
    assert beep.pick_device(names, names[0], "") is None
    assert max(map(abs, beep.tone_samples("error", 8000))) <= 0.35
    assert dg.load_config({"dictation_guard": {"also_device": " Loop120 "}}
                          )["also_device"] == "Loop120"


def test_real_query_does_not_fail():
    assert dg.is_capturing("no-such-app.exe") is False


if __name__ == "__main__":
    failed = 0
    tests = [(n, f) for n, f in list(globals().items())
             if n.startswith("test_") and callable(f)]
    for name, fn in tests:
        try:
            fn()
            print("ok  ", name)
        except Exception:  # noqa: BLE001
            import traceback
            traceback.print_exc()
            print("FAIL", name)
            failed += 1
    print(f"{len(tests) - failed}/{len(tests)} passed")
    sys.exit(1 if failed else 0)
