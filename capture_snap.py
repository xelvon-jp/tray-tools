# capture_snap.py
# Rapture 範囲選択の「エッジ吸着」の計算だけを持つモジュール(仕様: docs/specs/rapture_snap_spec.md)。
#
# Qt を import しない純関数の集まり。依存は numpy だけで、その numpy も import は遅らせる
# (常駐の本体プロセスは numpy を読んでいない。初回 import が約220msかかるので、起動後の暇なときに
# prewarm_async() で先読みする。間に合っていない間は is_ready() が False で、呼ぶ側は吸着しない)。
#
# 座標はすべて凍結画像の物理ピクセルで、矩形は半開区間 (x0, y0, x1, y1) = [x0,x1)×[y0,y1)。
# 「境界 c」は「列 c-1 と列 c の間」を指す。左辺を c にすれば列 c から含み、右辺を c にすれば
# 列 c-1 まで含む。だから辺の位置と境界の番号はそのまま比べられる。
#
# 検出は全面を前計算せず、辺の周りの細い帯だけをその場で計算する(帯なら色ごとの差でも1〜2ms)。
# 仕様のタイル+キャッシュ案は、帯の計算が十分速いので採らなかった。
import threading
from dataclasses import dataclass

_np = None
_import_lock = threading.Lock()
_import_started = False

# 既定値。settings.py の DEFAULT_SETTINGS["capture"]["snap_*"] と同じ値(設定が欠けたときの保険)。
DEFAULTS = {
    "snap_enabled": True,
    "snap_distance_px": 8,
    "snap_threshold": 10,
    "snap_min_coverage": 0.6,
    "snap_include_border": True,
    "snap_window_edges": True,
    "snap_debug": False,
    "snap_loupe": True,
    "snap_loupe_zoom": 8,
    "snap_loupe_corner_cells": 31,
}

HYSTERESIS_LOGICAL_PX = 4     # 一度吸った線を放す距離は 吸着距離 + これ
MIN_SIDE_DEVICE_PX = 12       # これより短い辺は吸着しない(文字などへの誤吸着対策)
MIN_SELECTION_LOGICAL_PX = 4  # 吸着後にこれ未満へつぶれる軸は吸着しない
END_TRIM_RATIO = 0.10         # 辺の両端を数えない割合(角の丸み・隣の部品の影響を避ける)
BASELINE_MARGIN = 0.30        # 帯全体の「ざわつき」より被覆率がこれだけ高い境界だけを候補にする
BUDGET_MS = 8.0               # 1回の計算の目安。超えたら呼ぶ側が次の1回を飛ばす


# ---------------------------------------------------------------------------
# numpy の遅延 import
# ---------------------------------------------------------------------------
def _load_numpy() -> None:
    global _np
    with _import_lock:
        if _np is None:
            import numpy
            _np = numpy


def prewarm() -> None:
    """numpy を import しておく(呼んだスレッドで完了まで待つ)。失敗しても致命ではない。"""
    try:
        _load_numpy()
    except Exception:  # noqa: BLE001
        pass


def prewarm_async() -> None:
    """numpy の import を別スレッドで始める。メインスレッドを220ms止めないため。
    何度呼んでも始めるのは1回だけ。"""
    global _import_started
    if _np is not None or _import_started:
        return
    _import_started = True
    threading.Thread(target=prewarm, name="capture-snap-prewarm", daemon=True).start()


def is_ready() -> bool:
    """numpy が使える状態か。False の間は吸着しない(待たせない)。"""
    return _np is not None


# ---------------------------------------------------------------------------
# 設定
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class SnapParams:
    enabled: bool = True          # False なら既定オフ(Ctrl 押下中だけ吸う)
    distance: int = 16            # 吸着距離(物理px)。0 以下なら完全に無効
    hysteresis: int = 8           # 放す距離に足す分(物理px)
    threshold: int = 10           # 隣り合う画素の色差(0-255)がこれ以上を「境界」とみなす
    min_coverage: float = 0.6
    include_border: bool = True
    window_edges: bool = True
    debug: bool = False
    dpr: float = 1.0
    min_side: int = MIN_SIDE_DEVICE_PX
    merge: int = 2                # 間隔がこれ以下の境界の組は1本の線とみなす(物理px)
    min_size: int = MIN_SELECTION_LOGICAL_PX
    loupe: bool = True            # カーソル付近の拡大表示(ルーペ)
    loupe_zoom: int = 8           # ルーペの倍率(元画像の1画素を何pxで描くか)
    loupe_corner_cells: int = 31  # 角(縦横の両方を検出)のとき取り込む範囲(物理px四方、奇数)


def _odd_clamp(value: int, lo: int, hi: int) -> int:
    """lo〜hi に収めた奇数(偶数なら1つ上げる。上限の外なら上限)。"""
    value = min(max(int(value), lo), hi)
    return value if value % 2 == 1 else min(value + 1, hi if hi % 2 == 1 else hi - 1)


def params_from_settings(capture_settings, dpr: float) -> SnapParams:
    """settings の capture 節(辞書。None や欠けは既定値)と DPR から SnapParams を作る。"""
    settings = dict(DEFAULTS)
    if isinstance(capture_settings, dict):
        settings.update({k: v for k, v in capture_settings.items() if k in DEFAULTS})
    dpr = float(dpr or 1.0)

    def num(key, cast):
        try:
            return cast(settings[key])
        except (TypeError, ValueError):
            return cast(DEFAULTS[key])

    distance = max(int(round(num("snap_distance_px", float) * dpr)), 0)
    return SnapParams(
        enabled=bool(settings["snap_enabled"]),
        distance=distance,
        hysteresis=int(round(HYSTERESIS_LOGICAL_PX * dpr)),
        threshold=max(num("snap_threshold", int), 1),
        min_coverage=min(max(num("snap_min_coverage", float), 0.05), 1.0),
        include_border=bool(settings["snap_include_border"]),
        window_edges=bool(settings["snap_window_edges"]),
        debug=bool(settings["snap_debug"]),
        dpr=dpr,
        merge=max(int(round(2 * dpr)), 2),
        min_size=max(int(round(MIN_SELECTION_LOGICAL_PX * dpr)), 1),
        loupe=bool(settings["snap_loupe"]),
        loupe_zoom=min(max(num("snap_loupe_zoom", int), 2), 16),
        loupe_corner_cells=_odd_clamp(num("snap_loupe_corner_cells", int), 21, 51),
    )


# ---------------------------------------------------------------------------
# 画像 → 配列
# ---------------------------------------------------------------------------
class EdgeField:
    """凍結画像を numpy の (高さ, 幅, チャネル) で参照するだけの入れ物。コピーしない。
    チャネルは先頭3つ(B,G,R または R,G,B)を色差に使う。順序は問わない(最大値を取るため)。"""

    def __init__(self, array):
        if _np is None:
            _load_numpy()
        self.array = array
        self.height, self.width = array.shape[0], array.shape[1]
        self.by_x = array                       # [行, 列]。縦の辺(列方向の境界)用
        self.by_y = array.transpose(1, 0, 2)    # [列, 行]。横の辺(行方向の境界)用


def field_from_buffer(buffer, width: int, height: int, bytes_per_line: int, channels: int = 4) -> EdgeField:
    """QImage.constBits() のような生バイト列から、コピー無しで EdgeField を作る。"""
    if _np is None:
        _load_numpy()
    raw = _np.frombuffer(buffer, dtype=_np.uint8, count=bytes_per_line * height)
    rows = raw.reshape(height, bytes_per_line)[:, : width * channels]
    return EdgeField(rows.reshape(height, width, channels))


# ---------------------------------------------------------------------------
# 検出
# ---------------------------------------------------------------------------
def _line_candidates(view, pos: int, a0: int, a1: int, reach: int, p: SnapParams, low_side: bool):
    """view[along, across] で、across 方向の境界 pos±reach のうち「辺に沿って続く境界」を
    [(境界の位置, 被覆率)] で返す。a0〜a1 は辺の範囲(along 方向、半開)。
    low_side は、この辺が選択の小さい側(左/上)か。細い線の外側/内側の選び方に使う。"""
    np = _np
    n_along, n_across = view.shape[0], view.shape[1]
    trim = max(2, int((a1 - a0) * END_TRIM_RATIO))
    t0, t1 = max(a0 + trim, 0), min(a1 - trim, n_along)
    if t1 - t0 < p.min_side:
        return []
    lo, hi = max(1, pos - reach), min(n_across - 1, pos + reach)
    if hi < lo:
        return []
    cl, ch = max(0, lo - 2), min(n_across, hi + 2)  # 読む列 [cl, ch)
    if ch - cl < 2:
        return []
    block = view[t0:t1, cl:ch, :3].astype(np.int16)
    # 1段の差。k 番目は境界 cl+1+k(列 cl+k と cl+k+1 の間)
    d1 = np.abs(block[:, 1:] - block[:, :-1]).max(axis=2)
    strong = d1 >= p.threshold
    if p.dpr > 1.01 and block.shape[1] >= 3:
        # HiDPI の縁は2画素にまたがって段差が半分になる。2段の差(列 c の前後)が届き、
        # 隣り合う2つの境界のどちらも1段では届いていないなら、差の大きい側の境界に置く。
        d2 = np.abs(block[:, 2:] - block[:, :-2]).max(axis=2)
        weak = (d2 >= p.threshold) & ~strong[:, :-1] & ~strong[:, 1:]
        right = d1[:, 1:] > d1[:, :-1]
        strong[:, :-1] |= weak & ~right
        strong[:, 1:] |= weak & right

    coverage = strong.mean(axis=0)
    first = cl + 1  # coverage[0] の境界
    window = slice(lo - first, hi - first + 1)
    band = coverage[window]
    if band.size == 0:
        return []
    # 帯全体がざわついている(写真・ノイズ)と、どの境界も被覆率が高くなる。
    # 周りより際立って続いている境界だけを候補にする。
    baseline = float(np.median(band))
    found = [
        (lo + i, float(c))
        for i, c in enumerate(band)
        if c >= p.min_coverage and c - baseline >= BASELINE_MARGIN
    ]
    if not found:
        return []

    # 1〜2px の線は両側に境界が2本並ぶ。近い境界を1本にまとめ、外側(枠線を含める)か
    # 内側(含めない)のどちらかを採る。
    clusters, current = [], [found[0]]
    for item in found[1:]:
        if item[0] - current[-1][0] <= p.merge:
            current.append(item)
        else:
            clusters.append(current)
            current = [item]
    clusters.append(current)
    result = []
    for cluster in clusters:
        positions = [c[0] for c in cluster]
        outer = min(positions) if low_side else max(positions)
        inner = max(positions) if low_side else min(positions)
        result.append((outer if p.include_border else inner, max(c[1] for c in cluster)))
    return result


def _choose(raw: int, candidates, prev, p: SnapParams):
    """候補から吸う先を1つ選ぶ。前回吸った線が放す距離以内ならそれを優先(ヒステリシス)。
    吸わないなら None。"""
    if prev is not None and abs(prev - raw) <= p.distance + p.hysteresis:
        return prev
    best = None
    for pos, cov in candidates:
        d = abs(pos - raw)
        if d > p.distance:
            continue
        key = (d, -cov)
        if best is None or key < best[0]:
            best = (key, pos)
    return None if best is None else best[1]


def _axis_edges(view, size: int, lo_raw: int, hi_raw: int, a0: int, a1: int, p: SnapParams,
                prev_lo, prev_hi, extras):
    """1軸ぶん(小さい側と大きい側の2辺)の吸着先 (新lo, 新hi, 吸ったか(lo), 吸ったか(hi))。
    extras は (位置, 相手軸の始まり, 相手軸の終わり) のリスト。a0〜a1 と重なるものだけ候補にする。"""
    reach = p.distance + p.hysteresis
    fixed = [(0, 1.0), (size, 1.0)]  # 画像の端(=仮想デスクトップの端)
    for pos, e0, e1 in extras:
        if e1 > a0 and e0 < a1:
            fixed.append((pos, 1.0))
    out = []
    for raw, prev, low in ((lo_raw, prev_lo, True), (hi_raw, prev_hi, False)):
        cands = _line_candidates(view, raw, a0, a1, reach, p, low) + fixed
        snapped = _choose(raw, cands, prev, p)
        out.append(raw if snapped is None else snapped)
        out.append(snapped is not None)
    return out[0], out[2], out[1], out[3]


@dataclass
class SnapResult:
    rect: tuple      # 吸着後 (x0, y0, x1, y1)。物理px・半開
    edges: dict      # 吸った辺 {"l": 位置, "t": ..., "r": ..., "b": ...}(吸わなかった辺は無い)
    changed: bool    # 生の矩形と違うか


def snap_rect(field: EdgeField, raw: tuple, p: SnapParams, extras_x=(), extras_y=(), prev=None) -> SnapResult:
    """生の矩形 raw=(x0,y0,x1,y1)(物理px・半開)を、近くの境界へ寄せる。
    extras_x / extras_y: 追加の候補線 [(位置, 相手軸の始まり, 相手軸の終わり)]
    (モニタ矩形など。被覆率の判定は通さない)。prev: 前回の SnapResult.edges(ヒステリシス用)。
    例外は握らない(呼ぶ側が try で包んで生の矩形に戻す)。"""
    x0, y0, x1, y1 = raw
    prev = prev or {}
    new_x0, new_x1, sl, sr = x0, x1, False, False
    new_y0, new_y1, st, sb = y0, y1, False, False
    if p.distance > 0:
        new_x0, new_x1, sl, sr = _axis_edges(
            field.by_x, field.width, x0, x1, y0, y1, p, prev.get("l"), prev.get("r"), extras_x)
        new_y0, new_y1, st, sb = _axis_edges(
            field.by_y, field.height, y0, y1, x0, x1, p, prev.get("t"), prev.get("b"), extras_y)
    # つぶれる・裏返る軸は吸着しない
    if new_x1 - new_x0 < p.min_size:
        new_x0, new_x1, sl, sr = x0, x1, False, False
    if new_y1 - new_y0 < p.min_size:
        new_y0, new_y1, st, sb = y0, y1, False, False
    edges = {}
    for key, flag, pos in (("l", sl, new_x0), ("r", sr, new_x1), ("t", st, new_y0), ("b", sb, new_y1)):
        if flag:
            edges[key] = pos
    rect = (new_x0, new_y0, new_x1, new_y1)
    return SnapResult(rect=rect, edges=edges, changed=rect != tuple(raw))


# ---------------------------------------------------------------------------
# ドラッグ前の始点吸着(カーソル近傍の縦/横の境界)
# ---------------------------------------------------------------------------
POINT_ALONG_REACH = 24  # 始点の前後それぞれ何pxぶんを「辺」として調べるか(物理px)


def snap_point(field: EdgeField, px: int, py: int, p: SnapParams, extras_x=(), extras_y=()):
    """ドラッグ前のカーソル位置(物理px)の近くにある縦の境界 x・横の境界 y を返す (x または None, y または None)。
    境界の番号は「その画素の左/上の線」で、始点の画素をそこに置けば枠の辺がその線に乗る。
    角の近くでは境界が片側にしか続かないので、カーソルの前後それぞれの短い範囲を別々に調べ、
    どちらかで見つかればよい。吸着距離内で一番近いものを採る(同距離なら被覆率が高い方)。"""
    if p.distance <= 0:
        return None, None
    reach = p.distance + p.hysteresis

    def one(view, size, pos, along, extras):
        fixed = [(0, 1.0), (size, 1.0)]
        for epos, e0, e1 in extras:
            if e1 > along - POINT_ALONG_REACH and e0 < along + POINT_ALONG_REACH:
                fixed.append((epos, 1.0))
        cands = list(fixed)
        for a0, a1 in ((along - POINT_ALONG_REACH, along), (along, along + POINT_ALONG_REACH)):
            cands += _line_candidates(view, pos, a0, a1, reach, p, True)
        return _choose(pos, cands, None, p)

    x = one(field.by_x, field.width, px, py, extras_x)
    y = one(field.by_y, field.height, py, px, extras_y)
    return x, y


# ---------------------------------------------------------------------------
# ルーペ(拡大表示)の純粋な計算
# ---------------------------------------------------------------------------
LOUPE_CELLS = 21  # 元画像で見る範囲(物理px四方、奇数)


def loupe_source_rect(cx: int, cy: int, cells: int = LOUPE_CELLS) -> tuple:
    """中心の画素 (cx, cy) を真ん中に置いた、元画像の切り出し範囲 (x, y, w, h)。画像の外にはみ出してよい
    (QImage.copy は外を透明で埋めて同じ大きさを返す)。"""
    half = cells // 2
    return (cx - half, cy - half, cells, cells)


def loupe_line_pos(boundary: int, origin: int, zoom: int, size: int):
    """元画像の境界 boundary が、ルーペ内の何pxの位置に描かれるか。origin は切り出しの左(上)端の画素。
    ルーペの外なら None。"""
    pos = (boundary - origin) * zoom
    return pos if 0 <= pos <= size else None


def loupe_place(cursor: tuple, size: tuple, bounds: tuple, avoid=(), gap: int = 24) -> tuple:
    """ルーペの左上位置 (x, y)。cursor=(x,y)、size=(w,h)、bounds=(画面の幅,高さ)、avoid=[(x,y,w,h)...]
    (選択範囲など。被らない位置を選ぶ)。右下→左下→右上→左上の順に、画面内に収まり、
    avoid と重ならない最初の位置を返す。全部だめなら右下を画面内へ寄せたもの。"""
    cx, cy = cursor
    w, h = size
    bw, bh = bounds
    spots = [(cx + gap, cy + gap), (cx - gap - w, cy + gap), (cx + gap, cy - gap - h), (cx - gap - w, cy - gap - h)]

    def fits(x, y):
        return x >= 0 and y >= 0 and x + w <= bw and y + h <= bh

    def clear(x, y):
        for ax, ay, aw, ah in avoid:
            if x < ax + aw and ax < x + w and y < ay + ah and ay < y + h:
                return False
        return True

    for x, y in spots:
        if fits(x, y) and clear(x, y):
            return (x, y)
    # 4つの角はどれも塞がっている(別のルーペ・選択範囲が近い)。避ける矩形の脇に寄せた候補から、
    # 画面内で重ならず、寄り添う点にいちばん近いものを選ぶ。
    extra = []
    for ax, ay, aw, ah in avoid:
        for y in (cy + gap, cy - gap - h):
            extra += [(ax + aw + 4, y), (ax - 4 - w, y)]
        for x in (cx + gap, cx - gap - w):
            extra += [(x, ay + ah + 4), (x, ay - 4 - h)]
    best = None
    for x, y in extra:
        if fits(x, y) and clear(x, y):
            dist = (x + w / 2 - cx) ** 2 + (y + h / 2 - cy) ** 2
            if best is None or dist < best[0]:
                best = (dist, x, y)
    if best is not None:
        return (best[1], best[2])
    for x, y in spots:
        if fits(x, y):
            return (x, y)
    x, y = spots[0]
    return (min(max(x, 0), max(bw - w, 0)), min(max(y, 0), max(bh - h, 0)))


def offset_text(dx, dy) -> str:
    """吸着後の位置が生のカーソルからどれだけずれたか。ずれた軸だけ出す。例: "→ x+3 / y-2"。"""
    parts = []
    if dx is not None:
        parts.append(f"x{dx:+d}")
    if dy is not None:
        parts.append(f"y{dy:+d}")
    return "→ " + " / ".join(parts) if parts else ""


# ---------------------------------------------------------------------------
# クリック/ドラッグの状態遷移(2クリック方式)・微調整・ガイド・ルーペの複数配置
# ---------------------------------------------------------------------------
CLICK_THRESHOLD = 4  # 押した位置からこれ未満しか動いていない離しは「クリック」(論理px)
NUDGE_STEP = 1
NUDGE_STEP_SHIFT = 10
_NUDGE_DIRECTIONS = {"left": (-1, 0), "right": (1, 0), "up": (0, -1), "down": (0, 1)}


def release_action(confirming: bool, press_xy, current_xy, width: int, height: int) -> str:
    """マウスを離したときに何をするか。
    confirming: この押下が2クリック方式の2回目(終点のクリック)か。
    press_xy: 押した位置(吸着で動かす前の生の位置)、current_xy: 離す直前のカーソル位置(論理px)。
    width/height: 始点〜現在位置の矩形の大きさ(両端を含む論理px)。
    戻り値:
      "pending": 押して放した位置がほぼ同じ → 始点だけ確定し、終点のクリックを待つ
      "commit":  範囲を確定する(ドラッグで離した/2回目のクリック)
      "stay":    2回目のクリックだが終点が始点に近すぎる → 待ちを続ける
      "cancel":  細すぎるドラッグ(一方の軸だけ動いた等) → 選択を捨てる
    ウィンドウ全体の選択はダブルクリック(mouseDoubleClickEvent)で行うので、ここには出てこない。"""
    small = width < CLICK_THRESHOLD or height < CLICK_THRESHOLD
    if confirming:
        return "stay" if small else "commit"
    moved = max(abs(current_xy[0] - press_xy[0]), abs(current_xy[1] - press_xy[1]))
    if moved < CLICK_THRESHOLD:
        return "pending"
    return "cancel" if small else "commit"


def nudge_delta(direction: str, shift: bool = False) -> tuple:
    """矢印キー1回ぶんの微調整量(物理px)。direction は left/right/up/down。Shift で10px。"""
    step = NUDGE_STEP_SHIFT if shift else NUDGE_STEP
    dx, dy = _NUDGE_DIRECTIONS[direction]
    return dx * step, dy * step


def apply_nudge(rect: tuple, moving_x: str, moving_y: str, dx: int, dy: int, bounds=None) -> tuple:
    """矩形 (x0,y0,x1,y1)(物理px・半開)の、動かしている側の辺だけを (dx, dy) ずらす。
    moving_x は "l"/"r"、moving_y は "t"/"b"。ずらすと幅や高さが1未満になる軸、
    bounds=(幅,高さ) の外へ出る軸は、その軸だけずらさない。"""
    x0, y0, x1, y1 = rect
    nx0, nx1 = (x0, x1 + dx) if moving_x == "r" else (x0 + dx, x1)
    ny0, ny1 = (y0, y1 + dy) if moving_y == "b" else (y0 + dy, y1)
    if nx1 - nx0 >= 1 and (bounds is None or (nx0 >= 0 and nx1 <= bounds[0])):
        x0, x1 = nx0, nx1
    if ny1 - ny0 >= 1 and (bounds is None or (ny0 >= 0 and ny1 <= bounds[1])):
        y0, y1 = ny0, ny1
    return (x0, y0, x1, y1)


def guide_plan(cursor: tuple, snap: tuple, nudge: tuple, active: bool, field_ok: bool):
    """ドラッグ前に画面いっぱいに引くガイド線の計画 (x のガイド, y のガイド)。
    各ガイドは (物理pxの位置, 種類) か None。種類は "snap"(吸着先・黄緑)、
    "raw"(吸着オフ中の生のカーソル位置・橙)、"nudge"(微調整中・桃)。
    cursor=(x,y) 生のカーソル画素、snap=(sx, sy) 吸う境界(無ければ None)、nudge=(nx, ny)。
    吸着が掛かっていない状況(吸着オフ)でも、ガイドが消えないよう生の位置に出す(field_ok のとき)。"""
    result = []
    nudged_any = bool(nudge[0] or nudge[1])
    for axis in (0, 1):
        snapped = snap[axis] if active else None
        base = snapped if snapped is not None else cursor[axis]
        if nudge[axis]:
            result.append((base + nudge[axis], "nudge"))
        elif snapped is not None:
            result.append((snapped, "snap"))
        elif field_ok and (not active or nudged_any):
            result.append((cursor[axis], "raw"))
        else:
            result.append(None)
    return tuple(result)


def loupe_layout(points, size: tuple, bounds: tuple, avoid=(), gap: int = 24) -> list:
    """複数のルーペの左上位置を順に決める。points は各ルーペが寄り添う点 [(x, y)]。
    先に置いたルーペは後のルーペの avoid に加えるので、互いに重ならない。"""
    placed = []
    blocked = list(avoid)
    for point in points:
        x, y = loupe_place(point, size, bounds, blocked, gap)
        placed.append((x, y))
        blocked.append((x, y, size[0], size[1]))
    return placed


# ---------------------------------------------------------------------------
# エッジ上の「取り込み範囲の印」とルーペ本体を、引き出し線でつなぐ配置
# ---------------------------------------------------------------------------
LEADER_GAP = 16  # 印とルーペの間の最小のすき間(論理px)


def mark_rect(center: tuple, cells: int, dpr: float) -> tuple:
    """ルーペが拡大している元の範囲(中心の画素 center、cells×cells の物理px)を、
    オーバーレイ上の論理座標の矩形 (x, y, w, h) にしたもの。エッジ上に出す印の大きさと位置。"""
    sx0, sy0, _w, _h = loupe_source_rect(center[0], center[1], cells)
    import math
    return (int(math.floor(sx0 / dpr)), int(math.floor(sy0 / dpr)),
            max(int(round(cells / dpr)), 1), max(int(round(cells / dpr)), 1))


DEFAULT_ORDER = ("rb", "lb", "ru", "lu")  # 右下→左下→右上→左上(r/l=右/左、b/u=下/上)


def loupe_place_near(anchor: tuple, size: tuple, bounds: tuple, avoid=(), gap: int = LEADER_GAP,
                     order=DEFAULT_ORDER) -> tuple:
    """印(anchor=(x,y,w,h))から離してルーペ(size=(w,h))を置く左上位置 (x, y)。
    印の右下→左下→右上→左上の順に、画面内に収まり avoid のどれとも重ならない最初の位置を返す。
    どこも塞がっているときは、すき間を広げて(2,3,5,8倍)同じ順に試す。それでも無ければ、
    画面内に収まる位置のうち最初のものを、無ければ右下を画面内へ寄せたものを返す。"""
    ax, ay, aw, ah = anchor
    w, h = size
    bw, bh = bounds

    def corners(g):
        spots = {"rb": (ax + aw + g, ay + ah + g), "lb": (ax - g - w, ay + ah + g),
                 "ru": (ax + aw + g, ay - g - h), "lu": (ax - g - w, ay - g - h)}
        return [spots[key] for key in order]

    def fits(x, y):
        return x >= 0 and y >= 0 and x + w <= bw and y + h <= bh

    def clear(x, y):
        for rx, ry, rw, rh in avoid:
            if x < rx + rw and rx < x + w and y < ry + rh and ry < y + h:
                return False
        return True

    first_fit = None
    for factor in (1, 2, 3, 5, 8):
        for x, y in corners(gap * factor):
            if fits(x, y):
                if first_fit is None:
                    first_fit = (x, y)
                if clear(x, y):
                    return (x, y)
    # 四隅の候補がすべて塞がっている(隅で他のルーペが近いなど)。避ける矩形の脇に寄せた候補から、
    # 画面内で重ならず、印にいちばん近いものを選ぶ。
    ys = (ay + ah + gap, ay - gap - h)
    xs = (ax + aw + gap, ax - gap - w)
    extra = []
    for rx, ry, rw, rh in avoid:
        for y in ys:
            extra += [(rx + rw + 4, y), (rx - 4 - w, y)]
        for x in xs:
            extra += [(x, ry + rh + 4), (x, ry - 4 - h)]
    best = None
    for x, y in extra:
        if fits(x, y) and clear(x, y):
            dist = (x + w / 2 - ax - aw / 2) ** 2 + (y + h / 2 - ay - ah / 2) ** 2
            if best is None or dist < best[0]:
                best = (dist, x, y)
    if best is not None:
        return (best[1], best[2])
    if first_fit is not None:
        return first_fit
    x, y = corners(gap)[0]
    return (min(max(x, 0), max(bw - w, 0)), min(max(y, 0), max(bh - h, 0)))


def loupe_anchor_layout(anchors, size, bounds: tuple, avoid=(), gap: int = LEADER_GAP, orders=None) -> list:
    """複数の印(anchors=[(x,y,w,h)])それぞれのルーペの左上位置のリスト。
    size はルーペの大きさ (w,h)(全部同じ)か、印ごとの [(w,h)]。orders は印ごとの置く向きの優先順
    (省略時は右下→左下→右上→左上)。ルーペは、avoid・すべての印・先に置いたルーペのどれにも
    重ならないように置く。"""
    sizes = list(size) if isinstance(size, list) else [size] * len(anchors)
    blocked = list(avoid) + list(anchors)
    placed = []
    for i, anchor in enumerate(anchors):
        order = orders[i] if orders else DEFAULT_ORDER
        x, y = loupe_place_near(anchor, sizes[i], bounds, blocked, gap, order)
        placed.append((x, y))
        blocked.append((x, y, sizes[i][0], sizes[i][1]))
    return placed


def leader_points(anchor: tuple, loupe: tuple) -> tuple:
    """印 anchor=(x,y,w,h) とルーペ loupe=(x,y,w,h) をつなぐ引き出し線の両端 ((印側), (ルーペ側))。
    ルーペのある側の、向かい合う角どうしを結ぶ(右下なら印の右下とルーペの左上)。
    その軸で重なっているとき(真横・真下に置いたとき)は、印の中心とルーペの近い辺を使う。"""
    ax, ay, aw, ah = anchor
    lx, ly, lw, lh = loupe
    if lx >= ax + aw:
        px, qx = ax + aw, lx
    elif lx + lw <= ax:
        px, qx = ax, lx + lw
    else:
        px = qx = ax + aw // 2
    if ly >= ay + ah:
        py, qy = ay + ah, ly
    elif ly + lh <= ay:
        py, qy = ay, ly + lh
    else:
        py = qy = ay + ah // 2
    return (px, py), (qx, qy)


# ---------------------------------------------------------------------------
# 角のルーペ・エッジの中点・置く向き・見出し
# ---------------------------------------------------------------------------
MID_LIMIT = 600   # エッジの中点がカーソルからこれ(物理px)より遠いときは、カーソル側へ寄せる
SPAN_GAP = 3      # エッジの途切れがこの画素数以下なら、続いているとみなす
SPAN_TOL = 24     # カーソルの射影がエッジの区間の外でも、これ以内なら最寄りの区間を採る


def corner_zoom(zoom: int, cells: int) -> int:
    """角のルーペの倍率。取り込み範囲が広い(cells)ぶん倍率を落とし、表示の大きさは
    通常(LOUPE_CELLS×zoom)の1.15倍程度に収める。"""
    target = int(round(LOUPE_CELLS * zoom * 1.15))
    return max(2, int(round(target / cells)))


def run_containing(flags, pos: int, gap: int = SPAN_GAP, tol: int = SPAN_TOL):
    """真偽の配列 flags(1次元の numpy 配列)で、True が(gap 以下の途切れを許して)続く区間のうち
    位置 pos を含むものを (始まり, 終わり)(半開)で返す。含む区間が無ければ tol 以内で最寄りの区間。
    無ければ None。"""
    np = _np
    idx = np.flatnonzero(flags)
    if idx.size == 0:
        return None
    breaks = np.flatnonzero(np.diff(idx) > gap + 1)
    starts = np.concatenate(([0], breaks + 1))
    ends = np.concatenate((breaks, [idx.size - 1]))
    best = None
    for s0, e0 in zip(starts, ends):
        a0, a1 = int(idx[s0]), int(idx[e0]) + 1
        dist = 0 if a0 <= pos < a1 else min(abs(pos - a0), abs(pos - (a1 - 1)))
        if dist <= tol and (best is None or dist < best[0]):
            best = (dist, a0, a1)
    return None if best is None else (best[1], best[2])


def edge_span(field: EdgeField, axis: str, boundary: int, along_pos: int, p: SnapParams, clip=None):
    """境界 boundary(axis="x" は縦のエッジ=列の境界、"y" は横のエッジ=行の境界)が、along_pos
    (辺に沿った位置。縦のエッジなら y)を含んで続いている区間 (始まり, 終わり)(半開、物理px)。
    clip=(始まり, 終わり) でモニタの範囲などに切る。境界の差が取れない(画像の端など)・続いていなければ None。"""
    np = _np
    view = field.by_x if axis == "x" else field.by_y
    n_along, n_across = view.shape[0], view.shape[1]
    lo, hi = (0, n_along) if clip is None else (max(clip[0], 0), min(clip[1], n_along))
    if boundary < 1 or boundary >= n_across or hi - lo < 1:
        return None
    a = view[lo:hi, boundary - 1, :3].astype(np.int16)
    b = view[lo:hi, boundary, :3].astype(np.int16)
    flags = np.abs(a - b).max(axis=1) >= p.threshold
    run = run_containing(flags, along_pos - lo)
    return None if run is None else (run[0] + lo, run[1] + lo)


def edge_midpoint(span, cursor_along: int, limit: int = MID_LIMIT):
    """エッジの区間 span=(a0,a1) の中点。中点がカーソルから limit より遠いときは、
    カーソルから limit の所まで寄せる(区間の外には出さない)。span が None なら None。"""
    if span is None:
        return None
    a0, a1 = span
    mid = (a0 + a1) // 2
    if abs(mid - cursor_along) > limit:
        mid = cursor_along + limit if mid > cursor_along else cursor_along - limit
    return min(max(mid, a0), a1 - 1)


def overlap_midpoint(span, side, cursor_along: int, limit: int = MID_LIMIT):
    """エッジの区間 span と選択範囲の辺 side=(s0,s1) の重なりの中点(寄せ込み)。重なりが無ければ None。"""
    if span is None:
        return None
    o0, o1 = max(span[0], side[0]), min(span[1], side[1])
    if o1 <= o0:
        return None
    return edge_midpoint((o0, o1), cursor_along, limit)


def preferred_order(anchor: tuple, region: tuple, moving=None) -> tuple:
    """ルーペを置く向きの優先順(loupe_place_near の order)。
    moving=(mx, my)(ドラッグ中に動かしている辺。"l"/"r"、"t"/"b")があれば、選択範囲の外側
    (右辺を動かしているなら右、下辺なら下)を優先する。無ければ(ドラッグ前)、印のある画面(region=(x,y,w,h))の
    余白が広い側を優先する。"""
    ax, ay, aw, ah = anchor
    if moving is not None:
        horizontal = "r" if moving[0] == "r" else "l"
        vertical = "b" if moving[1] == "b" else "u"
    else:
        rx, ry, rw, rh = region
        right, left = rx + rw - (ax + aw), ax - rx
        below, above = ry + rh - (ay + ah), ay - ry
        horizontal = "r" if right >= left else "l"
        vertical = "b" if below >= above else "u"
    other_h = "l" if horizontal == "r" else "r"
    other_v = "u" if vertical == "b" else "b"
    return (horizontal + vertical, other_h + vertical, horizontal + other_v, other_h + other_v)


def heading_text(kind: str, dx, dy) -> str:
    """ルーペ内のずれ文字。何の数値か分かるよう見出しを付ける: 縦 x+3 / 横 y-2 / 角 x+1 y-3。"""
    if kind == "corner":
        return f"角 x{dx:+d} y{dy:+d}"
    if kind == "v":
        return f"縦 x{dx:+d}"
    if kind == "h":
        return f"横 y{dy:+d}"
    return ""
