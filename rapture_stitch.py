# rapture_stitch.py
# 縦長キャプチャの「つなぐ」部分。同じ範囲を撮り続けた絵から、縦のずれを求めて1枚に継ぎ足す。
# Qt も画面も使わない(numpy と OpenCV だけ)。画面側は rapture_long.py。
#
# 【考え方】
# 同じ範囲を撮り続けるので、絵の違いは縦の平行移動だけ。拡大縮小や変形はしない(文字がぼけない)。
# 1. 前の絵から変わった所だけを見る。変わらない上端・下端は固定ヘッダー/入力欄とみなせる。
# 2. 横に縮めた「行の特徴」で、ずれの候補をいくつか出す(速い・粗い)。
# 3. 候補を元の画素で1行ずつ確かめる。文字のある行が十分に合ったものだけを採る。
# 4. 決めきれない(同じ模様の繰り返し・重なりなし)ときは継ぎ足さず、そう答える。
#    **間違ってつないだ絵を黙って作らない**ことを、つながる率より優先する。
#
# 【書き込む行】進む側の半分だけを上書きする。下へ送るとき、どの行も最後に書かれるのは画面の
# 中ほどを通るとき。下端に浮いている「最新へ」ボタンや入力欄は、次の絵で自然に消える。
from dataclasses import dataclass

import cv2
import numpy as np

SIG_WIDTH = 32          # 行の特徴の幅(横に縮めた画素数)
PIXEL_DIFF = 24         # これより違えば「違う画素」(文字のにじみの揺れは許す)
INK_DIFF = 20           # 隣の画素とこれ以上違えば「文字や線」
MIN_ROWS = 14           # つなぐ根拠にする、文字のある行の最小数
ACCEPT = 0.5            # 重なりの中の「文字のある行」が、この割合以上合えば採る(動画などが混じってもよい)
ACCEPT_SHORT = 0.8      # 手がかりの行が少ない(SHORT_ROWS 未満)ときは、ほぼ全部が合うことを求める
SHORT_ROWS = 60
STILL = 0.55            # 動いていないとみなす割合(動画などが一部にあっても)
SLIGHT = 0.04           # 「ほぼ合うが少し違う」行の上限。番号や日付だけが違う行の並び(表・ログ)を取り違えないため
MAX_CANDIDATES = 40     # 似た行の並び(表など)では候補が多く出る。まず FIRST_CANDIDATES 個だけ確かめる
FIRST_CANDIDATES = 5
MATCH_WIDTH = 480       # 照合に使う横の画素数の目安。広い絵は列を間引いて比べる(行は間引かない)
EDGE = 40               # 右端のこの幅はスクロールバーがありうるので、照合に使わない

BAR_GAP = 12            # スクロールバーのつまみと右端の間は、広くてもこれくらい
BAR_WIDTH = 24          # つまみの幅の上限

SCAN_STEPS = 1          # はぐれたとき、1回の呼び出しで探す場所の数(画面が固まらないよう、続きは次の呼び出しで)

SAME, MOVED, GREW, LOST, AMBIGUOUS, FULL = (
    "same", "moved", "grew", "lost", "ambiguous", "full")


@dataclass
class Result:
    state: str
    shift: int = 0      # 直前に位置が分かった絵からのずれ(下へ送ると正)
    added: int = 0      # 増えた行数


class _View:
    """1枚の絵と、照合に使う下ごしらえ。"""

    __slots__ = ("bgra", "gray", "ink", "right")

    def __init__(self, bgra):
        self.bgra = bgra
        full = cv2.cvtColor(bgra, cv2.COLOR_BGRA2GRAY)
        width = full.shape[1]
        edge = min(width // 8, EDGE)
        self.right = full[:, width - edge:]
        step = max(1, width // MATCH_WIDTH)
        body = np.ascontiguousarray(full[:, :width - edge])
        self.gray = np.ascontiguousarray(body[:, ::step])
        # 文字の縁は間引く前の隣どうしで見る(間引いた後だと、細い線を見落とす)
        ink = np.zeros(self.gray.shape, np.uint8)
        diff = cv2.absdiff(body[:, 1:], body[:, :-1])[:, ::step]
        ink[:, :diff.shape[1]] = cv2.threshold(diff, INK_DIFF, 1, cv2.THRESH_BINARY)[1]
        self.ink = ink


def _row_sum(mask):
    return cv2.reduce(mask, 1, cv2.REDUCE_SUM, dtype=cv2.CV_32S)[:, 0]


def _compare_rows(a: _View, b: _View, ay: int, by: int, count: int, x0: int, x1: int, overlay=None):
    """a の ay 行目からと b の by 行目からを比べ、(合った行, 手がかりになる行, 1画素も違わない行) を返す。

    文字の少ない行は、違う画素の割合だけで見ると何とでも合ってしまう。文字の画素数を基準にする。
    overlay は、動かずに浮いているもの(「最新へ」ボタンなど)の画素。そこは比べない。"""
    diff = cv2.absdiff(a.gray[ay:ay + count, x0:x1], b.gray[by:by + count, x0:x1])
    bad = cv2.threshold(diff, PIXEL_DIFF, 1, cv2.THRESH_BINARY)[1]
    if overlay is not None:
        bad[(overlay[ay:ay + count, x0:x1] | overlay[by:by + count, x0:x1]) > 0] = 0
    wrong = _row_sum(bad)
    ink = np.maximum(_row_sum(a.ink[ay:ay + count, x0:x1]), _row_sum(b.ink[by:by + count, x0:x1]))
    return wrong <= ink * 0.3 + 1, ink >= 3, wrong == 0


def _groups(rows, gap: int = 3) -> int:
    """真の行を、間が gap 行までなら続きとみなして数えた、かたまりの数。"""
    index = np.flatnonzero(rows)
    return 0 if not len(index) else 1 + int((np.diff(index) > gap).sum())


def _find_overlay(a: _View, b: _View, r0: int, r1: int):
    """中身が動いたのに動いていない、地の色でない画素。画面の一部だけのときに限って返す
    (表を行の高さの倍数だけ送ると、よく似た文字がどれも「動いていない」ように見えるため)。"""
    ground = int(cv2.calcHist([b.gray], [0], None, [256], [0, 256]).argmax())
    still = (cv2.absdiff(a.gray, b.gray) <= 4) & (cv2.absdiff(b.gray, np.full_like(b.gray, ground)) > PIXEL_DIFF)
    still[:r0] = False
    still[r1:] = False
    rows = still.sum(axis=1) >= 6
    if not rows.any() or rows.sum() > (r1 - r0) * 0.25:
        return None
    return cv2.dilate(still.astype(np.uint8), np.ones((5, 5), np.uint8))


def _candidates(a: _View, b: _View, r0: int, r1: int, x0: int, x1: int) -> list:
    """ずれの候補(b の y 行目が a の y+d 行目)。点の高い順。"""
    height = r1 - r0
    strip = max(12, min(48, height // 8))
    if height < strip * 2:
        return []
    size = (min(SIG_WIDTH, x1 - x0), height)
    sig_a = cv2.resize(a.gray[r0:r1, x0:x1], size, interpolation=cv2.INTER_AREA).astype(np.float32)
    sig_b = cv2.resize(b.gray[r0:r1, x0:x1], size, interpolation=cv2.INTER_AREA).astype(np.float32)
    votes = np.zeros(height * 2 + 1, np.float32)
    count = max(6, min(12, height // strip))
    for y in np.linspace(0, height - strip, count).astype(int):
        piece = sig_b[y:y + strip]
        if float(piece.std()) < 1.0:
            continue            # 無地。どこにでも合うので手がかりにならない
        cost = cv2.matchTemplate(sig_a, piece, cv2.TM_SQDIFF)[:, 0] / piece.size
        # その切れ端の「ふつうの合わなさ」を基準に、よく合う所だけへ票を入れる
        scale = max(1.0, float(np.median(cost)) * 0.25)
        vote = np.clip(1.0 - cost / scale, 0.0, 1.0)
        votes[height - y:height - y + len(vote)] += vote
    found = []
    work = votes.copy()
    for _ in range(MAX_CANDIDATES):
        index = int(work.argmax())
        if work[index] <= 0.05:
            break
        found.append(index - height)
        work[max(0, index - 2):index + 3] = 0
    return found


class Stitcher:
    """絵を順に渡す(feed)と、つながった1枚を育てる。

    座標は「最初の絵の上端を 0 とした、ページの中の行」。絵の位置 p は、その絵の上端がある行。"""

    def __init__(self, first, max_rows: int = 30000, undo_bytes: int = 160_000_000):
        first = np.ascontiguousarray(first)
        self.height, self.width = first.shape[:2]
        self.max_rows = max(self.height, int(max_rows))
        self.top = 0                    # 固定ヘッダーの行数(分かった範囲で)
        self.bottom = 0                 # 固定の入力欄などの行数
        self.scrollbar = 0              # 右端のスクロールバーの幅
        self.pos = 0                    # 今の絵の位置
        self.direction = 1              # 最後に動いた向き(下=1)
        self.low = 0                    # いちばん上の絵の位置
        self.high = 0                   # いちばん下の絵の位置
        self._origin = self.height      # 行 0 が入っている、バッファの行
        self._buffer = np.zeros((self.height * 3, self.width, 4), np.uint8)
        self._buffer[self._origin:self._origin + self.height] = first
        self._last = _View(first)       # 最後に位置が分かった絵
        self._low_frame = first
        self._high_frame = first
        self._scan = None               # はぐれた絵と、まだ探していない場所の一覧
        self._held = None               # 取り消した直後の絵(同じ絵をすぐ足し直さない)
        self._marks = []
        self._mark_limit = max(2, min(40, undo_bytes // max(1, first.nbytes * 2)))

    # --- 大きさ ---
    @property
    def rows(self) -> int:
        return self.high - self.low + self.height

    @property
    def grown(self) -> bool:
        return self.high > self.low

    # --- 絵を足す ---
    def feed(self, frame) -> Result:
        frame = np.ascontiguousarray(frame)
        if frame.shape != self._last.bgra.shape:
            return Result(LOST)
        if np.array_equal(frame, self._last.bgra):
            return Result(SAME)
        if self._held is not None:
            if np.array_equal(frame, self._held):
                return Result(SAME)
            self._held = None
        if self._scan is not None and np.array_equal(frame, self._scan[0].bgra):
            view = self._scan[0]        # さっきと同じ、はぐれたままの絵。探し残しだけを見る
            state, shift, base = self._search(view)
        else:
            view = _View(frame)
            self._scan = None
            state, shift, base = self._locate(view)
        if state != MOVED:
            return Result(state)
        new_pos = base + shift
        moved = new_pos - self.pos
        if moved == 0:
            # 位置は同じで中身だけ変わった(後から読み込まれた画像など)。新しいほうへ差し替える。
            self._last = view
            self._refresh(frame, new_pos)
            return Result(SAME)
        if max(self.high, new_pos) - min(self.low, new_pos) + self.height > self.max_rows:
            return Result(FULL)
        before = self.rows
        self.direction = 1 if moved > 0 else -1
        self.pos = new_pos
        self._last = view
        self._write(frame, new_pos, self.direction)
        if new_pos > self.high:
            self.high, self._high_frame = new_pos, frame
        elif new_pos < self.low:
            self.low, self._low_frame = new_pos, frame
        added = self.rows - before
        return Result(GREW if added else MOVED, moved, added)

    def mark(self) -> None:
        """「1つ戻す」で戻る地点を覚える(スクロールが止まったところで呼ぶ)。"""
        if self._marks and self._marks[-1][:2] == (self.low, self.high):
            return
        self._marks.append((self.low, self.high, self._low_frame, self._high_frame,
                            self.pos, self._last))
        del self._marks[1:max(1, len(self._marks) - self._mark_limit)]

    @property
    def can_undo(self) -> bool:
        return any(m[:2] != (self.low, self.high) for m in self._marks)

    def undo(self) -> bool:
        """最後に止まった地点より前の範囲へ戻す。"""
        while self._marks and self._marks[-1][:2] == (self.low, self.high):
            self._marks.pop()
        if not self._marks:
            return False
        self._held = self._last.bgra
        self._scan = None
        (self.low, self.high, self._low_frame, self._high_frame,
         self.pos, self._last) = self._marks[-1]
        return True

    # --- 位置を求める ---
    def _locate(self, view):
        state, shift = self._match(self._last, view)
        if state != LOST:
            return state, shift, self.pos
        # 直前の絵とは重ならない。すでに撮った所へ戻ってきたのかもしれないので、両端とも比べる。
        for frame, pos in ((self._high_frame, self.high), (self._low_frame, self.low)):
            if pos == self.pos:
                continue
            other, shift = self._match(_View(frame), view)
            if other == MOVED:
                return MOVED, shift, pos
        # 撮った範囲の途中。今いる所に近い順に探す。
        step = max(1, self.height // 2)
        places = sorted(range(self.low + step, self.high, step), key=lambda p: abs(p - self.pos))
        self._scan = (view, places)
        return LOST, 0, 0               # 続きは次の呼び出しで(1回を長くしない)

    def _search(self, view):
        places = self._scan[1]
        for _ in range(min(SCAN_STEPS, len(places))):
            pos = places.pop(0)
            other, shift = self._match(_View(self._slice(pos, pos + self.height)), view)
            if other == MOVED:
                self._scan = None
                return MOVED, shift, pos
        return LOST, 0, 0

    @property
    def searching(self) -> bool:
        """はぐれた絵の探し残しがあるか(あるうちは、つながらないと決めつけない)。"""
        return self._scan is not None and bool(self._scan[1])

    def _match(self, a: _View, b: _View):
        """b が a からどれだけ動いたか。(MOVED, ずれ) / (LOST, 0) / (AMBIGUOUS, 0)。動いていなければ (MOVED, 0)。"""
        height, width = a.gray.shape
        changed = cv2.threshold(cv2.absdiff(a.gray, b.gray), PIXEL_DIFF, 1, cv2.THRESH_BINARY)[1]
        cols = np.flatnonzero(cv2.reduce(changed, 0, cv2.REDUCE_SUM, dtype=cv2.CV_32S)[0] > 1)
        rows = np.flatnonzero(_row_sum(changed))
        if not len(cols) or not len(rows):
            return MOVED, 0
        x0, x1 = max(0, int(cols[0]) - 2), min(width, int(cols[-1]) + 3)
        r0, r1 = int(rows[0]), int(rows[-1]) + 1
        same0, _, _ = _compare_rows(a, b, 0, 0, height, x0, x1)
        still_ok, still_useful, still_exact = _compare_rows(a, b, 0, 0, height, 0, width)
        still = float(still_ok[still_useful].mean()) if still_useful.any() else 1.0
        # 番号だけがあちこちで違う=動いていないのではなく、よく似た別の行が並んでいる
        lookalike = _groups(still_useful & ~still_exact) > 3
        if r1 - r0 < height * 0.3:
            # 変わったのは一部だけ(カーソル・ボタンの色・小さな枠の中のスクロール)
            return MOVED, 0
        checked = []
        overlay = _find_overlay(a, b, r0, r1)
        for index, d in enumerate(_candidates(a, b, r0, r1, x0, x1)):
            if d == 0:
                continue
            if index >= FIRST_CANDIDATES and checked:
                break
            count = (r1 - r0) - abs(d)
            if count < MIN_ROWS:
                continue
            ay, by = (r0 + d, r0) if d > 0 else (r0, r0 - d)
            ok, useful, exact = _compare_rows(a, b, ay, by, count, x0, x1, overlay)
            total = int(useful.sum())
            good = int((ok & useful).sum())
            # 本当にずれただけなら、文字は1画素も違わない。少しだけ違う行が目立つのは、よく似た別の行。
            if int((ok & useful & ~exact).sum()) > good * SLIGHT:
                continue
            need = ACCEPT_SHORT if total < SHORT_ROWS else ACCEPT
            if good >= MIN_ROWS and good >= total * need:
                # 無地の行も合っているはず。色違いの帯をまたいだ偶然の一致を落とす。
                if float(ok.mean()) >= need:
                    checked.append((good, good / total, d))
        if not checked:
            if still >= STILL and not lookalike:
                return MOVED, 0
            # 動画など、画面の一部だけが大きく変わり続けている。位置は変わっていないとみて、何も更新しない
            return (SAME, 0) if r1 - r0 <= height * 0.5 else (LOST, 0)
        checked.sort(reverse=True)
        good, ratio, d = checked[0]
        for other_good, other_ratio, other in checked[1:]:
            if abs(other - d) <= 2:
                if other_ratio > ratio + 0.05 and other_good > good * 0.9:
                    good, ratio, d = other_good, other_ratio, other
                continue
            if other_good * 1.5 >= good and other_ratio >= ratio - 0.12:
                return AMBIGUOUS, 0
        self._learn_fixed(a, b, d, same0, r0, r1, x0, x1)
        return MOVED, d

    def _learn_fixed(self, a, b, d, same0, r0, r1, x0, x1):
        """動いたのに変わらなかった上端・下端=固定ヘッダー/入力欄。右端=スクロールバー。"""
        height = self.height
        limit = int(height * 0.4)
        # 「動いたとすると合わない」行だけを固定とみなす(無地の余白は、固定でも動いていても同じに
        # 見えるので数えない)。画面の外から来た行・外へ出た行は相手がいないので、b から見た a と
        # a から見た b の両方で確かめる。
        size = abs(d)
        near, far = np.ones(height, bool), np.ones(height, bool)
        ok = _compare_rows(a, b, max(0, d), max(0, -d), height - size, x0, x1)[0]
        near[max(0, -d):max(0, -d) + height - size] = ok     # b の行
        far[max(0, d):max(0, d) + height - size] = ok        # a の行
        fixed = same0 & ~(near & far)
        head = np.flatnonzero(fixed[:min(r0, limit)])
        if len(head) >= 3:
            self.top = max(self.top, int(head[-1]) + 1)
        start = max(r1, height - limit)
        foot = np.flatnonzero(fixed[start:])
        if len(foot) >= 3:
            self.bottom = max(self.bottom, height - (start + int(foot[0])))
        # 右端の細い帯: ページと一緒に動かず、その場でほぼ変わらない列
        reach = b.right.shape[1]
        y0, y1 = r0 + max(0, -d), r1 - max(0, d)
        if reach < 4 or y1 - y0 < 40:
            return
        right_b = b.right[y0:y1]
        at_d = (cv2.absdiff(a.right[y0 + d:y1 + d], right_b) > 10).sum(axis=0)
        at_0 = (cv2.absdiff(a.right[y0:y1], right_b) > 10).sum(axis=0)
        cols = np.flatnonzero((at_d >= 4) & (at_d > at_0 * 1.5))
        # つまみは、右端のすぐ近くにある途切れのない細い帯(2画素しかないものもある)。右端から離れた
        # 帯は、浮いているボタンなどの一部。塗りつぶすと本文を消すので数えない
        if not len(cols) or cols[-1] < reach - BAR_GAP:
            return
        start = len(cols) - 1
        while start and cols[start] - cols[start - 1] <= 2:
            start -= 1
        if cols[-1] - cols[start] < BAR_WIDTH:
            self.scrollbar = max(self.scrollbar, min(reach, reach - int(cols[start]) + 2))

    # --- 書き込む ---
    def _ensure(self, y0: int, y1: int):
        """行 y0〜y1 が入るようにバッファを広げる(倍々で広げ、毎回の写し直しを避ける)。"""
        size = len(self._buffer)
        up = max(0, -(self._origin + y0))
        down = max(0, self._origin + y1 - size)
        if not up and not down:
            return
        up = max(up, size // 2) if up else 0
        down = max(down, size // 2) if down else 0
        bigger = np.zeros((size + up + down, self.width, 4), np.uint8)
        bigger[up:up + size] = self._buffer
        self._buffer = bigger
        self._origin += up

    def _slice(self, y0: int, y1: int):
        return self._buffer[self._origin + y0:self._origin + y1]

    def _write(self, frame, pos: int, direction: int):
        self._ensure(pos, pos + self.height)
        middle = self.height // 2
        guard = max(8, self.height // 8)    # 前の絵の端(浮いたボタンなどがありうる)も描き直す余裕
        if direction > 0:
            start = min(middle, self.high + self.height - self.bottom - guard - pos)
            y0, y1 = max(self.top, start), self.height - self.bottom
            if pos < self.high:
                y1 -= guard             # 撮れている所へ戻っただけ。端に浮いているボタンを書き込まない
        else:
            end = max(middle, self.low + self.top + guard - pos)
            y0, y1 = self.top, min(self.height - self.bottom, end)
            if pos > self.low:
                y0 += guard
        if y1 > y0:
            self._slice(pos + y0, pos + y1)[:] = frame[y0:y1]

    def _refresh(self, frame, pos: int):
        self._write(frame, pos, self.direction)
        if pos == self.high:
            self._high_frame = frame
        if pos == self.low:
            self._low_frame = frame

    # --- 取り出す ---
    def compose(self):
        """つながった1枚(BGRA)。固定ヘッダーは先頭、入力欄は末尾に1回だけ入る。"""
        out = np.array(self._slice(self.low, self.high + self.height))
        if self.top:
            out[:self.top] = self._low_frame[:self.top]
        if self.bottom:
            out[-self.bottom:] = self._high_frame[-self.bottom:]
        if self.scrollbar and self.grown:
            # つまみの切れ端が並んで見えるので、帯の地の色(行ごとの最頻値)で塗りつぶす
            band = out[self.top:len(out) - self.bottom, -self.scrollbar:]
            left = band[:, :1]
            colors, counts = np.unique(left.reshape(-1, 4), axis=0, return_counts=True)
            band[:] = colors[counts.argmax()]
        return out

    def view(self, y0: int, y1: int, step_y: int = 1, step_x: int = 1):
        """プレビュー用に、つながった絵の y0〜y1 行(上端を 0 とする)を間引いて返す。"""
        y0, y1 = max(0, y0), min(self.rows, y1)
        out = np.array(self._slice(self.low + y0, self.low + y1)[::step_y, ::step_x])
        lines = np.arange(y0, y1, step_y)
        head = lines < self.top
        if head.any():
            out[head] = self._low_frame[lines[head], ::step_x]
        foot = lines >= self.rows - self.bottom
        if foot.any():
            out[foot] = self._high_frame[lines[foot] - self.rows + self.height, ::step_x]
        return out
