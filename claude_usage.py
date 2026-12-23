# claude_usage.py
# Claude の利用枠(5時間・週間)をどれだけ使ったかを、進捗パネルに出すための読み取り側。
#
# 材料は Claude Code の会話の記録(~/.claude/projects/**/*.jsonl)だけ。認証情報は読まず、
# 通信もしない。
#   1. 応答ごとの usage(トークン数)とモデル名 … 増え方とモデルの内訳
#   2. どこかのセッションが利用枠を確認したときの結果(percentUsed と resetsAt) … 正しい値
# 2 が基準で、そのあとの増えた分を 1 から足して推定する。1 の重みは料金比を使った目安
# なので、基準が古いほどずれる。画面では「約」を付けて区別する。
# この PC の Claude Code の分しか見えない(別の PC・ブラウザの分は、次に 2 が来たときに合う)。
#
# Qt に依存しない。計算は純関数(build)にしてあり tests/test_claude_usage.py で確かめる。
import json
import threading
import time
from datetime import datetime
from pathlib import Path

PROJECTS_DIR = Path.home() / ".claude" / "projects"

FIVE_HOURS = 5 * 3600
WEEK = 7 * 86400
KEEP_SEC = 8 * 86400        # これより古い記録は持たない
READ_INTERVAL = 20          # 読み直す間隔(秒)
FRESH_SEC = 300             # 確認からこの時間以内なら「約」を付けない
RATE_SEC = 3600             # 上限の予測に使う、直近のペースの長さ
BIN_SEC = 300               # グラフの1区間

# 100万トークンあたりの (入力, 出力) の重み。絶対額でなく比だけに意味がある。
WEIGHTS = {"fable": (10, 50), "opus": (5, 25), "sonnet": (3, 15), "haiku": (1, 5)}
OTHER = "other"
# 重み1あたりの%。基準の値があれば calibrate で実績に合わせ直す。
DEFAULT_K5 = 1.0
DEFAULT_KW = 0.17

GRAY, EASY, ON_PACE, OVER, NEAR = "gray", "easy", "on_pace", "over", "near"
LABELS = {GRAY: "まだ判定なし", EASY: "余裕あり", ON_PACE: "ほぼ予定どおり",
          OVER: "使いすぎ", NEAR: "上限間近"}
EASY_BELOW, OVER_FROM, NEAR_FROM = 0.9, 1.2, 90
WEEKDAYS = "月火水木金土日"


def family(model) -> str:
    text = str(model or "").lower()
    return next((name for name in WEIGHTS if name in text), OTHER)


def weight(model, usage) -> float:
    """1応答の重み。キャッシュの書き込みは入力の1.25倍、読み込みは0.1倍で数える。"""
    w_in, w_out = WEIGHTS.get(family(model), WEIGHTS["sonnet"])

    def n(key):
        value = usage.get(key)
        return value if isinstance(value, (int, float)) else 0
    return (n("input_tokens") * w_in + n("cache_creation_input_tokens") * w_in * 1.25
            + n("cache_read_input_tokens") * w_in * 0.1 + n("output_tokens") * w_out) / 1e6


def _epoch(text):
    try:
        return datetime.fromisoformat(str(text).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _texts(content):
    if isinstance(content, str):
        yield content
    elif isinstance(content, list):
        for part in content:
            if isinstance(part, dict):
                yield from _texts(part.get("text") if part.get("type") == "text"
                                  else part.get("content"))


def parse_line(line: bytes):
    """記録の1行 → ("use", キー, 時刻, 種類, 重み) か ("anchor", 時刻, five, week) か None。

    five / week は (%, リセット時刻) か None。"""
    is_use = b'"usage"' in line
    is_anchor = b"percentUsed" in line and b"5-hour" in line
    if not (is_use or is_anchor):
        return None
    try:
        row = json.loads(line)
    except ValueError:
        return None
    if not isinstance(row, dict) or not isinstance(row.get("message"), dict):
        return None
    at, message = _epoch(row.get("timestamp")), row["message"]
    if at is None:
        return None
    if row.get("type") == "assistant" and isinstance(message.get("usage"), dict):
        model = message.get("model")
        if model == "<synthetic>":
            return None
        return ("use", (message.get("id"), row.get("requestId")), at, family(model),
                weight(model, message["usage"]))
    if row.get("type") != "user" or not is_anchor:
        return None
    # 道具の結果だけを見る(人が貼った文章を基準にしない)
    content = message.get("content")
    if not isinstance(content, list):
        return None
    results = [c for c in content if isinstance(c, dict) and c.get("type") == "tool_result"]
    for text in _texts([{"type": "tool_result", "content": r.get("content")} for r in results]):
        try:
            windows = json.loads(text)["plan"]["windows"]
            found = {}
            for w in windows:
                name = {"5-hour limit": "five", "Weekly · all models": "week"}.get(w["label"])
                reset = _epoch(w["resetsAt"])
                if name and reset:
                    found[name] = (float(w["percentUsed"]), reset)
        except (ValueError, KeyError, TypeError):
            continue
        if found:
            return ("anchor", at, found.get("five"), found.get("week"))
    return None


def _total(events, start, end) -> float:
    return sum(e[2] for e in events if start <= e[0] <= end)


def calibrate(events, anchors, index, length, default, least) -> float:
    """重み1あたりの%。基準の値と、その枠の頭からの重みの合計から求める。小さい%は
    丸めの誤差が大きいので使わない。別の場所で使った分が混ざって極端になる値は抑える。"""
    for anchor in reversed(anchors):
        window = anchor[index]
        if window is None or window[0] < least:
            continue
        total = _total(events, window[1] - length, anchor[0])
        if total > 0:
            return min(max(window[0] / total, default / 3), default * 3)
    return default


def five_window(events, anchors, now):
    """いまの5時間枠の始まり。枠は、前の枠が終わったあとの最初の応答で始まる(10分単位に
    切り下げ)。使っていなければ None。"""
    known = [a[1][1] for a in anchors if a[1] is not None and a[0] <= now]
    if known and known[-1] > now:
        return known[-1] - FIVE_HOURS
    end = known[-1] if known else 0
    start = None
    for at, *_rest in events:
        if at < end or at > now:
            continue
        start = at // 600 * 600
        # 前の枠と重ならないように
        start = max(start, end)
        end = start + FIVE_HOURS
    return start if start is not None and now < end else None


def _percent(events, anchors, index, start, end, now, k):
    """枠の現在の% と、最後に確かめた時刻(その枠の基準が無ければ None)。"""
    for anchor in reversed(anchors):
        window = anchor[index]
        if window is not None and start <= anchor[0] <= now and abs(window[1] - end) < 600:
            later = sum(e[2] for e in events if anchor[0] < e[0] <= now)
            return min(window[0] + later * k, 100.0), anchor[0]
    return min(_total(events, start, now) * k, 100.0), None


def pace_state(percent, elapsed_ratio, enough) -> str:
    if percent >= NEAR_FROM:
        return NEAR
    if not enough or elapsed_ratio <= 0:
        return GRAY
    pace = percent / 100 / elapsed_ratio
    return EASY if pace < EASY_BELOW else ON_PACE if pace < OVER_FROM else OVER


def _points(events, start, now, percent):
    """グラフの折れ線 [(経過秒, %, その区間で主に使ったモデル or None)]。最後が percent に
    なるように縮尺を合わせる。"""
    bins = {}
    for at, fam, w in events:
        if start <= at <= now:
            kinds = bins.setdefault(int((at - start) // BIN_SEC), {})
            kinds[fam] = kinds.get(fam, 0) + w
    total = sum(sum(k.values()) for k in bins.values())
    elapsed = now - start
    if total <= 0:
        return [(0, 0.0, None), (elapsed, percent, None)]
    points, done, last = [(0, 0.0, None)], 0.0, 0
    for index in sorted(bins):
        left = index * BIN_SEC
        if left > last:
            points.append((left, done / total * percent, None))
        done += sum(bins[index].values())
        last = min(left + BIN_SEC, elapsed)
        points.append((last, done / total * percent, max(bins[index], key=bins[index].get)))
    if last < elapsed:
        points.append((elapsed, percent, None))
    return points


def build(events, anchors, now) -> dict | None:
    """表示の材料。events は (時刻, 種類, 重み)、anchors は (時刻, five, week) の時刻順。
    いまの5時間枠が無い(しばらく使っていない)ときは None。"""
    start = five_window(events, anchors, now)
    if start is None:
        return None
    end = start + FIVE_HOURS
    k5 = calibrate(events, anchors, 1, FIVE_HOURS, DEFAULT_K5, 10)
    percent, checked = _percent(events, anchors, 1, start, end, now, k5)
    elapsed = now - start
    span = min(max(elapsed, 1), RATE_SEC)
    rate = _total(events, now - span, now) * k5 / span   # %/秒
    hit = now + (100 - percent) / rate if rate > 0 else None
    # 始まってすぐは1回の応答で大きく振れるので、判定も予測もしない
    enough = elapsed >= 1800
    if not enough or (hit is not None and hit >= end):
        hit = None
    state = pace_state(percent, elapsed / FIVE_HOURS, enough)
    if state in (EASY, ON_PACE, OVER):
        # 5時間枠は「リセット前に上限に届きそうか」で決める
        state = OVER if hit is not None else (EASY if state == EASY else ON_PACE)
    shares = {}
    for at, fam, w in events:
        if start <= at <= now:
            shares[fam] = shares.get(fam, 0) + w
    total = sum(shares.values())
    five = {"percent": percent, "start": start, "end": end, "checked": checked,
            "exact": checked is not None and now - checked <= FRESH_SEC,
            "state": state, "hit": hit, "rate_hour": rate * 3600,
            "points": _points(events, start, now, percent),
            "shares": sorted(((f, w / total) for f, w in shares.items()),
                             key=lambda x: -x[1]) if total else []}

    week = None
    known = [a[2][1] for a in anchors if a[2] is not None and a[0] <= now]
    if known:
        week_end = known[-1]
        while week_end <= now:   # 週の区切りは毎週同じ曜日と時刻
            week_end += WEEK
        week_start = week_end - WEEK
        kw = calibrate(events, anchors, 2, WEEK, DEFAULT_KW, 5)
        used, seen = _percent(events, anchors, 2, week_start, week_end, now, kw)
        ratio = (now - week_start) / WEEK
        week = {"percent": used, "start": week_start, "end": week_end, "checked": seen,
                "exact": seen is not None and now - seen <= FRESH_SEC,
                "elapsed": ratio, "hit": None,
                "state": pace_state(used, ratio, now - week_start >= 12 * 3600)}
        if week["state"] in (OVER, NEAR) and used > 0:
            when = week_start + (now - week_start) * 100 / used
            week["hit"] = when if when < week_end else None
    return {"at": now, "five": five, "week": week}


def percent_text(window) -> str:
    return ("" if window["exact"] else "約") + f"{window['percent']:.0f}%"


def clock(at) -> str:
    return time.strftime("%H:%M", time.localtime(at))


def day_clock(at) -> str:
    t = time.localtime(at)
    return f"{t.tm_mon}/{t.tm_mday}({WEEKDAYS[t.tm_wday]}) {t.tm_hour:02d}:{t.tm_min:02d}"


def one_line(snapshot) -> str:
    five = snapshot["five"]
    tail = f"{clock(five['hit'])}ごろ上限" if five["hit"] else LABELS[five["state"]]
    return f"5時間 {percent_text(five)}・{tail}"


def tooltip(snapshot) -> str:
    five, week = snapshot["five"], snapshot["week"]
    lines = [f"5時間枠は {clock(five['end'])} に戻る",
             f"直近のペース: 1時間に約{five['rate_hour']:.0f}%",
             "灰色の斜め線＝ちょうど使い切るペース。線の色は主に使ったモデル"]
    if week:
        lines += [f"週間枠は {day_clock(week['end'])} に戻る",
                  "白い縦線＝今日までの目安。棒が追い越していたら使いすぎ"]
        if week["hit"]:
            lines.append(f"このままだと {day_clock(week['hit'])} ごろ週間の上限")
    checked = five["checked"]
    lines.append(f"「約」は推定（最後に確かめた値: {clock(checked)}）" if checked
                 else "「約」は推定（この枠ではまだ確かめた値なし）")
    lines.append("クリックでたたむ／ひろげる")
    return "\n".join(lines)


class Reader:
    """記録を別スレッドで読み、増えた分だけを足していく。latest() は最後の結果を返すだけ。"""

    def __init__(self, root=None):
        self._root = Path(root or PROJECTS_DIR)
        self._offsets = {}
        self._uses = {}
        self._anchors = {}
        self._latest = None
        self._stop = threading.Event()
        self._thread = None

    def start(self):
        if self._thread is None or not self._thread.is_alive():
            self._stop.clear()
            self._thread = threading.Thread(target=self._run, name="claude-usage", daemon=True)
            self._thread.start()

    def stop(self):
        self._stop.set()

    def latest(self):
        return self._latest

    def _run(self):
        while not self._stop.is_set():
            try:
                self.refresh()
            except Exception:  # noqa: BLE001  読めない回は飛ばして次で読む
                import traceback
                traceback.print_exc()
            self._stop.wait(READ_INTERVAL)

    def refresh(self, now=None):
        now = time.time() if now is None else now
        for path in self._root.rglob("*.jsonl"):
            if self._stop.is_set():
                return
            try:
                info = path.stat()
                if now - info.st_mtime <= KEEP_SEC:
                    self._read(path, info.st_size)
            except OSError:
                continue
        old = now - KEEP_SEC
        self._uses = {k: v for k, v in self._uses.items() if v[0] >= old}
        self._anchors = {k: v for k, v in self._anchors.items() if k >= old}
        self._latest = build(sorted(self._uses.values()),
                             [self._anchors[k] for k in sorted(self._anchors)], now)

    def _read(self, path, size):
        offset = self._offsets.get(path, 0)
        if size < offset:
            offset = 0   # 書き直された
        if size == offset:
            return
        with open(path, "rb") as f:
            f.seek(offset)
            for count, line in enumerate(f, 1):
                if not line.endswith(b"\n"):
                    break   # 書きかけの行は次に読む
                offset += len(line)
                self._add(parse_line(line))
                if count % 500 == 0:
                    time.sleep(0.001)   # 初回は量が多いので、画面のスレッドに譲る
        self._offsets[path] = offset

    def _add(self, item):
        if item is None:
            return
        if item[0] == "anchor":
            self._anchors[item[1]] = item[1:]
            return
        _kind, key, at, fam, w = item
        old = self._uses.get(key)   # 1つの応答が何行にも分かれて書かれる。重い方を採る
        if old is None or w >= old[2]:
            self._uses[key] = (min(at, old[0]) if old else at, fam, w)
