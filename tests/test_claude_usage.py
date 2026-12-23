# test_claude_usage.py
# 利用枠の計算(claude_usage)のテスト。記録は一時フォルダに作り、本物は読まない。
import json
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import claude_usage as cu

T0 = 1_800_000_000 // 600 * 600
H = 3600


def _iso(at):
    return datetime.fromtimestamp(at, timezone.utc).isoformat().replace("+00:00", "Z")


def _use(at, key="a", model="claude-opus-5-6", out=1000):
    return json.dumps({"type": "assistant", "timestamp": _iso(at), "requestId": key,
                       "message": {"id": key, "model": model,
                                   "usage": {"input_tokens": 0, "output_tokens": out}}})


def _anchor(at, five, end, week=12, week_end=None, kind="tool_result"):
    text = json.dumps({"plan": {"windows": [
        {"label": "5-hour limit", "percentUsed": five, "resetsAt": _iso(end)},
        {"label": "Weekly · all models", "percentUsed": week,
         "resetsAt": _iso(week_end or T0 + 6 * 86400)}]}}, ensure_ascii=False)
    part = ({"type": "tool_result", "content": [{"type": "text", "text": text}]}
            if kind == "tool_result" else {"type": "text", "text": text})
    return json.dumps({"type": "user", "timestamp": _iso(at), "message": {"content": [part]}},
                      ensure_ascii=False)


def test_parse_line():
    kind, key, at, fam, w = cu.parse_line(_use(T0).encode())
    assert (kind, key, at, fam) == ("use", ("a", "a"), T0, "opus")
    assert abs(w - 0.025) < 1e-9
    got = cu.parse_line(_anchor(T0, 44, T0 + H).encode())
    assert got == ("anchor", T0, (44.0, T0 + H), (12.0, T0 + 6 * 86400))
    # 人が貼った文章・壊れた行・関係ない行は拾わない
    assert cu.parse_line(_anchor(T0, 44, T0 + H, kind="text").encode()) is None
    assert cu.parse_line(b'{"usage": ') is None
    assert cu.parse_line(b'{"type":"user"}') is None


def test_five_window():
    # 基準があれば、そのリセット時刻から決まる
    anchor = (T0, (44, T0 + 3 * H), None)
    assert cu.five_window([], [anchor], T0) == T0 - 2 * H
    # 切れたあとは、次の応答から新しい枠(10分単位に切り下げ)
    assert cu.five_window([], [anchor], T0 + 4 * H) is None
    events = [(T0 + 3.5 * H + 130, "opus", 1)]
    assert cu.five_window(events, [anchor], T0 + 4 * H) == T0 + 3.5 * H
    # 基準が無くても、5時間ごとに区切る
    events = [(T0, "opus", 1), (T0 + 2 * H, "opus", 1), (T0 + 6 * H, "opus", 1)]
    assert cu.five_window(events, [], T0 + 7 * H) == T0 + 6 * H
    assert cu.five_window(events, [], T0 + 12 * H) is None


def test_build_adds_later_use_to_the_anchor():
    events = [(T0 + H, "sonnet", 10), (T0 + 2 * H, "opus", 10), (T0 + 2.4 * H, "opus", 5)]
    anchors = [(T0 + 2.1 * H, (40, T0 + 5 * H), (12, T0 + 6 * 86400))]
    got = cu.build(events, anchors, T0 + 2.5 * H)
    five = got["five"]
    # 基準時点で重み20 = 40% → 1あたり2%。そのあと5増えたので 50%
    assert abs(five["percent"] - 50) < 1e-6 and not five["exact"]
    # 直近1時間で重み15 = 30%/時 → 残り50%は100分後。リセット(2.5時間後)より前
    assert abs(five["hit"] - (T0 + 2.5 * H + 6000)) < 1
    assert five["state"] == cu.OVER
    assert five["points"][-1][:2] == (2.5 * H, five["percent"])
    assert [s[0] for s in five["shares"]] == ["opus", "sonnet"]
    assert "約50%" in cu.one_line(got) and "ごろ上限" in cu.one_line(got)
    assert got["week"]["percent"] > 12


def test_state_rules():
    assert cu.pace_state(95, 0.99, True) == cu.NEAR
    assert cu.pace_state(5, 0.01, False) == cu.GRAY
    assert cu.pace_state(30, 0.5, True) == cu.EASY
    assert cu.pace_state(50, 0.5, True) == cu.ON_PACE
    assert cu.pace_state(80, 0.5, True) == cu.OVER
    # 5時間枠: 前半に使いすぎても、いま止まっていて届かないなら「使いすぎ」にしない
    events = [(T0 + 60, "opus", 60)]
    got = cu.build(events, [(T0 + 120, (60, T0 + 5 * H), None)], T0 + 2 * H)
    assert got["five"]["hit"] is None and got["five"]["state"] == cu.ON_PACE
    # 始まってすぐは判定しない
    got = cu.build(events, [(T0 + 120, (20, T0 + 5 * H), None)], T0 + 600)
    assert got["five"]["state"] == cu.GRAY and got["five"]["hit"] is None


def test_week_rolls_over():
    anchors = [(T0, (10, T0 + H), (80, T0 + 2 * H))]
    now = T0 + 86400
    got = cu.build([(now - 60, "opus", 1)], anchors, now)
    assert got["week"]["end"] == T0 + 2 * H + cu.WEEK
    assert got["week"]["percent"] < 5   # 前の週の80%を引きずらない
    assert cu.build([(T0, "opus", 1)], [], T0 + 60)["week"] is None


def test_reader_reads_only_what_was_added():
    root = Path(tempfile.mkdtemp(prefix="cu_test_"))
    path = root / "p" / "s.jsonl"
    path.parent.mkdir()
    first = _use(T0, "a", out=10) + "\n" + _use(T0 + 1, "a", out=1000) + "\n"
    path.write_bytes((first + _use(T0 + 60, "b")[:40]).encode())
    reader = cu.Reader(root)
    import os
    os.utime(path, (T0, T0))
    reader.refresh(T0 + 120)
    # 同じ応答の重複は1つに。書きかけの行は数えない
    assert len(reader._uses) == 1 and abs(list(reader._uses.values())[0][2] - 0.025) < 1e-9
    path.write_bytes((first + _use(T0 + 60, "b") + "\n" + _anchor(T0 + 61, 30, T0 + H)
                      + "\n").encode())
    os.utime(path, (T0, T0))
    reader.refresh(T0 + 120)
    assert len(reader._uses) == 2
    assert reader.latest()["five"]["percent"] == 30


ALL_TESTS = [test_parse_line, test_five_window, test_build_adds_later_use_to_the_anchor,
             test_state_rules, test_week_rolls_over, test_reader_reads_only_what_was_added]

if __name__ == "__main__":
    for test in ALL_TESTS:
        test()
        print(f"PASS {test.__name__}")
