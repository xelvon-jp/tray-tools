# claude_progress.py
# Claude Code の処理中のセッションを、画面右下の小さなパネルに進捗バーで並べる。
# トレイアイコンは持たない部品(開閉と中身の受け渡しは feature_screen が行う)。
#
# 中身は claude_status.list_sessions() の結果をそのまま受け取る(feature_screen が
# 3秒ごとに読んでいるものを渡すだけ。こちらでファイルは読まない)。
# Copilot の手番も相乗りする: feature_screen が copilot_watchdog.read_turn_status()
# の結果を一緒に渡し、先頭に1行だけ出す。Copilot の窓に付くバー(状態監視バー)と
# 違い、背面・最小化でも見えるのが役目。行の作りは Claude の行と同じ
# (名前と状態 / バーと補足の2段組み)。クリック = Copilot の窓を前面へ
# (feature_screen 側の on_open_copilot)、✕ = その手番の間だけ閉じる
# (手番が変わればまた出る。監視は止めない)。
# Muse 見張り(Claude が Muse の画面を見張る役)の行も相乗りする:
# feature_screen が muse_bridge_status.read() の結果を渡し、Copilot の次の行に
# 出す。バーは本物で、確定待ちなら settle の段階、それ以外は次に画面を読む
# までの残り。値の計算は muse_bridge_status.panel_view(純関数)に寄せ、描く
# ときに now で計算し直す。ファイルが無ければ行は出ない。last_poll が90秒
# より古ければ灰色の「監視停止」、6時間で行ごと消える。クリックで開く先は
# 無い(見るだけ)。✕ はその状態の間だけ閉じる。
#   - バーの長さは計画の進み具合(claude_status.plan_fraction)。計画が無いセッションは
#     長さを出せないので、流れる帯で「動いている」ことだけ示す
#   - 色はトレイの輪と同じ(実行中=青・確認待ち=桃)
#   - 完了・失敗したものは数秒だけバーのまま残し、そのあとは1行に折りたたんで残す
#     (少し前にやり取りしていたセッションへ飛びたいことが多いため)。折りたたんだ行は
#     claude_status の DONE_TTL(30分)で消え、何も無くなればパネルごと隠す
#
# 【連携ステージ】Muse 見張りの行は、いまは「連携ステージ」(coop_row / coop_stage.py)で
# 置き換えている: 「いま誰待ちか」のバナー + Muse と Claw'd のドット絵 + カード3枚
# (約200px)。何を出すかは coop_view(純関数)、絵は chara_sprites。ファイルが無い・
# 古すぎる(6時間)ときは行を出さない。✕ はその tone(と kind_since)の間だけ閉じる。
# 旧 muse_row / _paint_muse は使わなくなったが残してある(上の説明は旧仕様)。
# この行の呼び名は「ブリッジ」(2026-11-07 決定)。バナー右のボタンは2つ: たたむ／
# ひろげると、見張りの休止／再開(合図ファイル bridge_control を切り替えるだけ。
# 従うのは見張り側)。全員待機中(Muse も Claude も指示待ち)は枠がゆっくり明滅する。
#
# 利用枠(5時間・週間)の行も相乗りする: claude_usage が記録から計算した結果を
# feature_screen が渡し、いちばん下に出す(絵は claude_usage_view)。クリックで1行に
# たたむ／ひろげる(覚える)。入切はトレイの💬メニュー。いまの5時間枠が無ければ出ない。
#
# 取り次ぎ依頼(req-*)の進捗行も相乗りする: 同じ状態ファイルの requests を
# muse_bridge_status.request_rows(純関数)で整え、ブリッジ行の下に出す。バーは
# 段階(送信→検知→保存→受領→完了)の進み具合。失敗の行は ✕ で消すまで残る
# (消した控えはこのパネルが持つだけで、データ側は消えない)。
#
# 操作: 行をクリック = そのセッションをデスクトップアプリで開く(claude://code/continue)。
#       行の右端の ✕ = その行を消す(状態ファイルを消す。そのセッションが次に動けばまた出る)。
#       Ctrl+ドラッグ = 移動(場所を覚える)。Copilot の状態監視バーと同じ作法で、
#       ただのドラッグでは動かさない(押したつもりで動いてしまう事故を避ける)。
# フォーカスは奪わない(WindowDoesNotAcceptFocus + WA_ShowWithoutActivating)。打っている
# 文字がパネルに取られない。
import json
import os
import time
from pathlib import Path

from PySide6.QtCore import QPoint, QRect, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QFontMetrics, QGuiApplication, QPainter, QPen
from PySide6.QtWidgets import QMenu, QWidget

import bridge_control as bctl
import claude_status as cs
import claude_usage as cu
import claude_usage_view as cuv
import coop_stage
import coop_view as cv
import muse_bridge_status as mbs

PANEL_WIDTH = 300
PAD_X = 12
PAD_Y = 8
ROW_HEIGHT = 48
# 折りたたんだ行(終わったセッション)の高さ。名前と終わった時刻だけ。
COMPACT_HEIGHT = 24
# 折りたたんだ行は新しいものからこの数まで(全部はメニューの「💬 AI状態監視」にある)。
MAX_COMPACT = 5
# Copilot の状態 → (絵文字, 文言, バーの色)。文言と色は状態監視バー
# (copilot_status_process.STATE_STYLES)と同じ。あちらは UIA ごと別プロセスで、
# 常駐からは import できないので、表示に要る分だけをここに写してある。
COPILOT_STATES = {
    "typing": ("✏", "ユーザ入力中", QColor(168, 95, 0)),
    "waiting_ai": ("⏳", "応答待ち", QColor(179, 40, 40)),
    "responding": ("💬", "応答中", QColor(31, 107, 176)),
    "waiting_user": ("🙂", "応答済（入力待ち）", QColor(31, 138, 76)),
}
# Copilot 行の2段目に出す補足。
COPILOT_SUBS = {
    "typing": "入力欄に未送信の文章があります",
    "waiting_ai": "Copilot の応答を待っています",
    "responding": "Copilot が回答を生成しています",
    "waiting_user": "応答が返っています",
}
# 「待たせすぎ」のときの文言の色(バーの点滅に相当する印)。
COPILOT_ALERT_COLOR = QColor(240, 90, 90)
# Muse 見張りの状態 → バーの色。返事待ちは Claude の確認待ちと同じ桃、
# 作業中は実行中の青。止まっているときは状態によらず灰色。
MUSE_STATE_COLORS = {
    "waiting": QColor(212, 83, 126),
    "busy": QColor(55, 138, 221),
    "settling": QColor(214, 156, 32),
    "idle": QColor(99, 153, 34),
    "claude": QColor(38, 148, 160),
}
MUSE_STOPPED_COLOR = QColor(140, 140, 135)
# kind があるときの色は tone で決める(muse_bridge_status.panel_view の tone)。
# calm=落ち着いた灰緑 / active=青 / warn=橙 / alert=赤。
MUSE_TONE_COLORS = {
    "calm": QColor(120, 160, 110),
    "active": QColor(55, 138, 221),
    "warn": QColor(232, 150, 40),
    "alert": QColor(226, 75, 74),
}
TRACK_HEIGHT = 6
SCREEN_MARGIN = 12
# 行の右端の ✕(その行を消す)。邪魔にならないよう小さく薄く、指したときだけ明るくする。
CLOSE_SIZE = 12
CLOSE_GAP = 6
CLOSE_HOVER = QColor(255, 255, 255, 40)
# 完了・失敗をバーのまま残しておく時間(秒)。終わったことが目に入る程度。過ぎたら折りたたむ。
LINGER_SECONDS = 8
# 計画の無いセッションの帯を動かす間隔(ms)。経過時間の表示もこの間隔で進む。
ANIMATION_MS = 80
SLIDE_SECONDS = 1.6
SLIDE_RATIO = 0.35

BG = QColor(44, 44, 42, 235)
TEXT = QColor(241, 239, 232)
SUBTEXT = QColor(180, 178, 169)
TRACK = QColor(68, 68, 65)
HOVER = QColor(255, 255, 255, 18)
STATE_COLORS = {
    cs.RUNNING: QColor(55, 138, 221),
    cs.ASK: QColor(212, 83, 126),
    cs.DONE: QColor(99, 153, 34),
    cs.FAIL: QColor(226, 75, 74),
}

# 位置と入切。公開リポジトリの外(%LOCALAPPDATA%\traytools)に置く。
STATE_FILE = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "traytools" / "claude_progress.json"


def load_state(path=None) -> dict:
    try:
        data = json.loads(Path(path or STATE_FILE).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_state(update: dict, path=None) -> None:
    """読み直して該当キーだけ差し替える(settings.json と同じ作法)。書けなくても諦める。"""
    path = Path(path or STATE_FILE)
    data = load_state(path)
    data.update(update)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError:
        pass


# ブリッジの大きさ。large=現状(最大) / medium・small=絵を 1/2・1/4 にして
# カードを落とした背の低い形。ステルス(幅20pxの帯だけを画面の右端に出す形)は
# 大きさとは別の ON/OFF で、広げたときの姿は選んだ大きさになる。
# 描画パラメータは coop_stage.SIZES、保存キーは bridge_size と bridge_stealth(状態ファイル)。
BRIDGE_SIZES = ("large", "medium", "small")
BRIDGE_SIZE_LABELS = {"large": "大", "medium": "中", "small": "小"}
STEALTH_SHOW_SEC = 10       # 状態変化で帯から広げたとき、広げておく秒数
STEALTH_EXPAND_TONES = ("approval", "alert")   # これらになったときだけ自動で広げる
STEALTH_HIDE_DELAY_SEC = 1  # マウスが離れてから帯に戻るまでの秒数


def load_bridge_size(state_path=None) -> str:
    """保存済みのブリッジの大きさ(large/medium/small)。無い・知らない値なら large。
    旧形式の "stealth"(大きさの4つ目だった時代)は large として読む。"""
    size = load_state(state_path).get("bridge_size")
    return size if size in BRIDGE_SIZES else "large"


def load_bridge_stealth(state_path=None) -> bool:
    """ステルスが ON か。bridge_stealth があればそれ、無ければ旧形式
    (bridge_size == "stealth")から引き継ぐ。"""
    state = load_state(state_path)
    if "bridge_stealth" in state:
        return bool(state["bridge_stealth"])
    return state.get("bridge_size") == "stealth"


def save_bridge_settings(size=None, stealth=None, state_path=None) -> None:
    """大きさ・ステルスの保存(片方だけ渡してもよい)。旧形式の "stealth" を
    大きさだけの保存で失わないよう、必ず両方のキーを書く。"""
    if size is None:
        size = load_bridge_size(state_path)
    if stealth is None:
        stealth = load_bridge_stealth(state_path)
    save_state({"bridge_size": size, "bridge_stealth": bool(stealth)}, state_path)


def rows_to_show(entries, now, first_seen_done: dict) -> list:
    """パネルに出す行(entry の写しに "_compact" を付けたもの)。

    処理中(実行中・確認待ち)と、終わって LINGER_SECONDS 以内のものはバーの行。
    それより前に終わったもの(entries に残っている＝DONE_TTL 以内)は折りたたんだ1行で、
    バーの行の下に、終わった新しい順に MAX_COMPACT まで並べる。

    first_seen_done は「終わったのを最初に見た時刻」の控え(セッション ID ごと)。ファイルの
    ended はフックが書いた時刻だが、常駐が読むまでに数秒ずれるので、見えた時刻から数える。"""
    full, compact = [], []
    # 今の一覧に無いセッションの控えは落とす(溜まり続けないように)
    live = {e.get("session_id") or e.get("_path") for e in entries} - {None}
    for stale in [k for k in first_seen_done if k not in live]:
        del first_seen_done[stale]
    for entry in entries:
        state = entry.get("state")
        key = entry.get("session_id") or entry.get("_path")
        if state in (cs.RUNNING, cs.ASK):
            first_seen_done.pop(key, None)
            full.append(dict(entry, _compact=False))
        elif state in (cs.DONE, cs.FAIL):
            # キーが無い entry は控えを作れない(時刻を覚えられない)ので、折りたたんだ行にする
            seen = first_seen_done.setdefault(key, now) if key is not None else now - LINGER_SECONDS
            if now - seen < LINGER_SECONDS:
                full.append(dict(entry, _compact=False))
            else:
                compact.append(dict(entry, _compact=True))
    compact.sort(key=lambda e: -(e.get("ended") or e.get("updated") or 0))
    return full + compact[:MAX_COMPACT]


TOOL_NAME_CHARS = 12


def running_label(entry) -> str:
    """running の行の言い回し。ツール実行中(phase=tool)は「Claude 処理中」、それ以外
    (phase が無い古い状態ファイルを含む)は「Claude 応答中」。"""
    if entry.get("phase") != "tool":
        return "Claude 応答中"
    name = str(entry.get("tool_name") or "").strip()
    if not name:
        return "Claude 処理中"
    if name.startswith("mcp__") and name.count("__") >= 2:
        name = name.split("__")[-1]   # mcp__サーバー__ツール は末尾のツール名だけ見せる
    if len(name) > TOOL_NAME_CHARS:
        name = name[:TOOL_NAME_CHARS] + "…"
    return f"Claude 処理中（{name}）"


def copilot_row(copilot) -> dict | None:
    """Copilot の手番(copilot_watchdog.read_turn_status の戻り)をパネルの行にする。

    形が合わない・状態が未知なら None(行を出さない)。"""
    if not isinstance(copilot, dict):
        return None
    if copilot.get("state") not in COPILOT_STATES:
        return None
    return {"_copilot": True, "state": copilot["state"],
            "app": copilot.get("app") or "",
            "since": copilot.get("since"), "alert": bool(copilot.get("alert"))}


def muse_row(data, now=None) -> dict | None:
    """Muse 見張りの状態(muse_bridge_status.read の戻り)をパネルの行にする。

    出すかどうかの判定だけ panel_view で行い、割合は描くときに計算し直す
    (3秒ごとの受け取りの間もバーと経過が進むように、生のデータを抱える)。"""
    if mbs.panel_view(data, now) is None:
        return None
    kind = data.get("kind") if isinstance(data.get("kind"), str) else None
    kind = kind or None
    return {"_muse": True, "data": data,
            "state": data.get("state"), "since": data.get("since"),
            # ✕で閉じた判定のキー。kind があれば kind 基準、無ければ state 基準
            "key": (kind or data.get("state"),
                    data.get("kind_since") if kind else data.get("since"))}


def coop_row(muse, entries, now=None, events=None) -> dict | None:
    """連携ステージの行(Muse 見張りの行の置き換え)。Muse 見張りの状態が無い・古すぎる
    ときは None(行を出さない)。

    表示内容は描くときに now で計算し直す(3秒ごとの受け取りの間も経過が進むよう、
    生のデータを抱える)。_muse も立てるのは、✕ で閉じる・開く先が無い、という
    Muse 見張りの行の作法をそのまま引き継ぐため。events はやり取りの
    記録(bridge_journal)のレコード列で、実イベントの飛行と履歴テープの材料。"""
    paused = bctl.is_paused()
    view = cv.coop_view(muse, entries, now, paused=paused, events=events,
                        desk=bctl.read_desk_activity())
    if view is None:
        return None
    has_kind = isinstance(muse.get("kind"), str) and bool(muse.get("kind"))
    return {"_coop": True, "_muse": True, "muse": muse, "entries": list(entries or []),
            "events": list(events or []),
            "paused": paused,
            "state": muse.get("state"), "since": muse.get("since"),
            # ✕で閉じた判定のキー: tone と、その状態になった時刻(kind があれば kind_since)
            "key": (view["tone"], muse.get("kind_since") if has_kind else muse.get("since"))}


def req_rows(data, now=None) -> list:
    """取り次ぎ依頼の進捗行。出す行の選別と割合・注意の計算は
    muse_bridge_status.request_rows(純関数)。計算結果をそのまま行に持たせる
    (経過の表示は3秒ごとの受け取りとタイマーで進む)。"""
    return [dict(r, _req=True) for r in mbs.request_rows(data, now)]


def row_height(row) -> int:
    if row.get("_usage"):
        return cuv.height(row.get("_collapsed"))
    if row.get("_coop"):
        return (coop_stage.COOP_COLLAPSED_HEIGHT if row.get("_collapsed")
                else coop_stage.coop_height(row.get("_size") or "large"))
    if row.get("_copilot") or row.get("_muse") or row.get("_req"):
        return ROW_HEIGHT   # Claude の行と同じ2段組み
    return COMPACT_HEIGHT if row.get("_compact") else ROW_HEIGHT


def panel_height(rows) -> int:
    return PAD_Y * 2 + sum(row_height(r) for r in rows)


class ClaudeProgressPanel(QWidget):
    def __init__(self, on_open=None, state_path=None, on_remove=None,
                 on_open_copilot=None):
        super().__init__()
        self.setWindowTitle("進み具合")
        self.setWindowFlags(Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint
                            | Qt.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setMouseTracking(True)
        self._on_open = on_open
        self._on_remove = on_remove
        self._on_open_copilot = on_open_copilot
        self._hover_close = -1
        self._hover_pause = -1   # ブリッジの休止ボタンにマウスが乗っている行
        self._state_path = state_path
        self._entries = []
        self._copilot = None
        self._muse = None
        self._usage = None   # 利用枠(claude_usage.build の結果)
        self._usage_collapsed = bool(load_state(state_path).get("usage_collapsed"))
        self._events = []   # やり取りの記録(bridge_journal)。ステージの飛行とテープ用
        # ✕で閉じた Copilot の手番(状態, 開始時刻)。同じ手番の間は出さない。
        self._copilot_dismissed = None
        # ✕で閉じた Muse 見張りの状態((kind か state, kind_since か since))。同じ状態の間は出さない。
        self._muse_dismissed = None
        # ✕で閉じた取り次ぎ依頼の行のキー(request_rows の "key")の控え。
        # 段階が進んでキーが変わればまた出る。失敗はキーが変わらないので残る。
        self._req_dismissed = set()
        # 連携ステージ行をたたんでいるか(再起動しても保つ。既定は広げた状態)
        self._coop_collapsed = bool(load_state(state_path).get("coop_collapsed"))
        # ブリッジの大きさとステルス(再起動しても保つ)。ステルス ON のときは帯だけの
        # 姿が既定で、マウスオーバーか状態変化(tone の変化)で選んだ大きさに広がる。
        self._bridge_size = load_bridge_size(state_path)
        self._bridge_stealth = load_bridge_stealth(state_path)
        self._stealth_mode = False    # いま帯だけの姿か
        self._stealth_hover = False   # 帯・パネルにマウスが乗っているか
        self._stealth_until = 0.0     # この時刻までは広げておく(epoch 秒)
        self._stealth_tone = None     # 直近に見た tone(変化の検出用)
        self._stealth_view = None     # 帯を描くための直近の view
        self._rows = []
        self._first_seen_done = {}
        self._hover = -1
        self._drag_origin = None
        self._manual_pos = None
        pos = load_state(state_path).get("pos")
        if isinstance(pos, list) and len(pos) == 2:
            try:
                self._manual_pos = QPoint(int(pos[0]), int(pos[1]))
            except (TypeError, ValueError):
                self._manual_pos = None
        self._name_font = QFont("Meiryo", 9)
        self._sub_font = QFont("Meiryo", 8)
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)

    # -- 中身 ------------------------------------------------------------
    def set_entries(self, entries, copilot=None, muse=None, events=None, usage=None) -> None:
        """feature_screen から、読んだばかりの一覧を受け取る。

        copilot は Copilot の手番(read_turn_status の戻り)。あれば先頭に
        1行だけ相乗りさせる(背面・最小化でも見えるようにするのが目的)。
        muse は Muse 見張りの状態(muse_bridge_status.read の戻り)。
        あれば Copilot の次に1行だけ相乗りさせる。events はやり取りの
        記録(bridge_journal)のレコード列(ステージの飛行とテープ用)。
        usage は利用枠(claude_usage.build の結果)。あればいちばん下に出す。"""
        self._usage = usage
        self._entries = list(entries or [])
        self._copilot = copilot
        self._muse = muse
        self._events = list(events or [])
        self._tick()

    def _tick(self):
        try:
            now = time.time()
            head = copilot_row(self._copilot)
            if (head is not None
                    and (head["state"], head.get("since")) == self._copilot_dismissed):
                head = None   # ✕で閉じた手番は、その手番の間は出さない
            # 連携ステージ行は ✕ で閉じられない(たたむだけ)ので、_muse_dismissed は見ない
            muse = coop_row(self._muse, self._entries, now, events=self._events)
            self._stealth_mode = False
            if muse is not None:
                muse["_collapsed"] = self._coop_collapsed
                # ステルスで広げたときの姿も、選んだ大きさ。
                muse["_size"] = self._bridge_size
                view_now = cv.coop_view(self._muse, self._entries, now,
                                        paused=bool(muse.get("paused")),
                                        events=self._events,
                                        desk=bctl.read_desk_activity())
                self._stealth_view = view_now
                tone_now = view_now["tone"] if view_now else None
                if tone_now is not None:
                    if (self._bridge_stealth
                            and self._stealth_tone is not None
                            and tone_now != self._stealth_tone
                            and tone_now in STEALTH_EXPAND_TONES):
                        # 陽太さんの対応が要る状態(承認待ち・異常)になった。しばらく
                        # 広げて知らせる。作業の開始・終了などでは広げない(帯の色・
                        # アイコン・ランプで足りるので、煩わしくしない)。
                        self._stealth_until = max(self._stealth_until,
                                                  now + STEALTH_SHOW_SEC)
                    self._stealth_tone = tone_now
                self._stealth_mode = (
                    self._bridge_stealth
                    and not self._stealth_hover
                    and now >= self._stealth_until)
            # 取り次ぎ依頼の行はブリッジ行の下。✕で閉じたものは、そのキーの間は出さない
            all_reqs = req_rows(self._muse, now)
            self._req_dismissed &= {r["key"] for r in all_reqs}
            reqs = [r for r in all_reqs if r["key"] not in self._req_dismissed]
            rows = (([head] if head else []) + ([muse] if muse else []) + reqs
                    + rows_to_show(self._entries, now, self._first_seen_done)
                    + ([{"_usage": True, "snapshot": self._usage,
                         "_collapsed": self._usage_collapsed}] if self._usage else []))
            if not rows:
                self._rows = []
                self._timer.stop()
                self.hide()
                return
            if self._stealth_mode:
                # 帯だけの姿。他の行も含めて全部隠し、帯だけを右端に出す。
                # 帯の明滅と tone 変化の検出のためにタイマーは回し続ける。
                self._rows = rows
                geom = self._stealth_geometry(rows)
                if (geom is not None and self._drag_origin is None
                        and (self.geometry() != geom or not self.isVisible())):
                    self.setGeometry(geom)
                if not self.isVisible():
                    self.show()
                if not self._timer.isActive():
                    self._timer.start(ANIMATION_MS)
                self.update()
                return
            height = panel_height(rows)
            resize = height != self.height() or self.width() != PANEL_WIDTH
            self._rows = rows
            if resize or not self.isVisible():
                self.resize(PANEL_WIDTH, height)
                self._place()
            if not self.isVisible():
                self.show()
            # 動くもの(経過時間・流れる帯・バーの行が折りたたまれる時刻)があるときだけ回す。
            # 折りたたんだ行だけなら止まった絵なので、3秒ごとの set_entries で足りる。
            # Copilot の行は、帯が流れる応答待ち・応答中だけ回す(他の状態の
            # 経過表示は3秒ごとの受け取りで進めば足りる)。
            # 連携ステージの行は、どの tone でもキャラが動く(寝息・点滅など)ので回す。
            # たたんでいる間は絵が無いので回さない(経過時間は3秒ごとの受け取りで進む)。
            # 取り次ぎ依頼の行は、進行中のものは経過が進むので回す。
            if any((not r.get("_compact") and not r.get("_copilot")
                    and not r.get("_muse") and not r.get("_req")
                    and not r.get("_usage"))
                   or (r.get("_copilot")
                       and r["state"] in ("responding", "waiting_ai"))
                   or (r.get("_coop") and not r.get("_collapsed"))
                   or (r.get("_req") and not r.get("finished"))
                   for r in rows):
                if not self._timer.isActive():
                    self._timer.start(ANIMATION_MS)
            else:
                self._timer.stop()
            self.update()
        except Exception:  # noqa: BLE001  タイマーのスロット。投げ切ると常駐ごと落ちる
            import traceback
            traceback.print_exc()

    def _normal_topleft(self, width, height):
        """通常の姿(幅 width・高さ height)の左上と、その画面の領域。覚えた場所(画面内に
        収める)か、既定はプライマリ画面の右下(下端を基準に上へ伸びる)。取れなければ None。"""
        if self._manual_pos is not None:
            screen = QGuiApplication.screenAt(self._manual_pos + QPoint(10, 10))
            if screen is not None:
                area = screen.availableGeometry()
                x = min(max(self._manual_pos.x(), area.left()), area.right() - width)
                y = min(max(self._manual_pos.y(), area.top()), area.bottom() - height)
                return QPoint(x, y), area
        screen = QGuiApplication.primaryScreen()
        if screen is None:
            return None
        area = screen.availableGeometry()
        return (QPoint(area.right() - width - SCREEN_MARGIN,
                       area.bottom() - height - SCREEN_MARGIN), area)

    def _coop_row_top(self, rows):
        """通常の姿でのブリッジ行の上端(パネルの上から)。ブリッジ行が無ければ None。"""
        top = PAD_Y
        for row in rows:
            if row.get("_coop"):
                return top
            top += row_height(row)
        return None

    def _stealth_geometry(self, rows):
        """ステルスの帯の窓の位置と大きさ。通常のブリッジ行を右へスライドさせた形で、
        高さは通常のブリッジ行のまま、幅だけ STEALTH_W。右端は、通常の姿の置き場所の
        画面の右端に密着させる。ブリッジ行が無い・画面が取れないときは None。

        縦位置は、覚えた位置(無ければ既定の右下)にブリッジ行が単独で載ったときの位置で、
        ほかの行(ブリッジの上下に出入りする Copilot・Claude・依頼の行)の増減では
        動かさない。ステルスではほかの行が見えないので、それで動くと帯が勝手に
        ズレたように見えるため。広げたときのパネルは従来どおり、行に合わせて画面内に収まる。"""
        if self._coop_row_top(rows) is None:
            return None
        found = self._normal_topleft(PANEL_WIDTH, panel_height(rows))
        if found is None:
            return None
        _top_left, area = found
        coop = next(r for r in rows if r.get("_coop"))
        coop_h = row_height(coop)
        if self._manual_pos is not None:
            y = self._manual_pos.y() + PAD_Y
        else:
            y = area.bottom() - SCREEN_MARGIN - PAD_Y - coop_h
        y = min(max(y, area.top()), area.bottom() - coop_h)
        return QRect(area.right() - coop_stage.STEALTH_W + 1, y,
                     coop_stage.STEALTH_W, coop_h)

    def _place(self):
        """通常は覚えた場所か既定の右下へ。ステルスの帯は、通常の縦位置・高さのまま
        画面の右端へ。"""
        if self._stealth_mode:
            geom = self._stealth_geometry(self._rows)
            if geom is not None:
                self.setGeometry(geom)
            return
        found = self._normal_topleft(self.width(), self.height())
        if found is not None:
            self.move(found[0])

    # -- 描画 ------------------------------------------------------------
    def _row_rect(self, index) -> QRect:
        top = PAD_Y
        for row in self._rows[:index]:
            top += row_height(row)
        return QRect(PAD_X // 2, top, self.width() - PAD_X,
                     row_height(self._rows[index]))

    def paintEvent(self, _event):
        # QWidget の setStyleSheet では背景が描かれない(CLAUDE.md の罠)ので自分で描く。
        p = QPainter(self)
        if self._stealth_mode:
            # 帯だけの姿。行は描かず、帯(色で状態を知らせる)だけにする。
            try:
                coop_stage.paint_stealth(p, self.rect(), self._stealth_view,
                                         time.time(), self.devicePixelRatioF())
            except Exception:  # noqa: BLE001  paintEvent で投げ切ると常駐ごと落ちる
                import traceback
                traceback.print_exc()
            p.end()
            return
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setPen(Qt.NoPen)
        p.setBrush(BG)
        p.drawRoundedRect(QRectF(self.rect()), 10, 10)
        now = time.time()
        for index, entry in enumerate(self._rows):
            try:
                self._paint_row(p, entry, self._row_rect(index), now, index == self._hover)
                if not entry.get("_coop") and not entry.get("_usage"):   # 連携ステージ行は ✕ の代わりにたたむボタン(行の中で描く)
                    self._paint_close(p, index)
            except Exception:  # noqa: BLE001  paintEvent で投げ切ると常駐ごと落ちる。その行はその回だけ描かない
                import traceback
                traceback.print_exc()
                p.setOpacity(1.0)   # 途中で例外が出ても、次の行へ状態を持ち越さない
                p.setClipping(False)
        p.end()

    def _close_rect(self, index) -> QRect:
        """その行の ✕ の場所。バーの行は1行目(名前の行)の高さに、折りたたんだ行は真ん中に。"""
        rect = self._row_rect(index)
        if self._rows[index].get("_coop"):
            return coop_stage.toggle_rect(rect)   # ✕ の位置にあるたたむ／ひろげるボタン
        if self._rows[index].get("_usage"):
            return cuv.toggle_rect(rect)

        right = rect.right() - PAD_X // 2
        if self._rows[index].get("_compact"):
            top = rect.center().y() - CLOSE_SIZE // 2 + 1
        else:
            line = QFontMetrics(self._name_font).height()
            top = rect.top() + 4 + (line - CLOSE_SIZE) // 2
        return QRect(right - CLOSE_SIZE + 1, top, CLOSE_SIZE, CLOSE_SIZE)

    def _pause_rect(self, index) -> QRect:
        """ブリッジの休止ボタンの場所(たたむボタンの左隣)。ブリッジ行以外は空の矩形。"""
        if not self._rows[index].get("_coop"):
            return QRect()
        return coop_stage.pause_rect(self._row_rect(index))

    def _paint_close(self, p, index):
        box = QRectF(self._close_rect(index))
        hot = index == self._hover_close
        if hot:
            p.setPen(Qt.NoPen)
            p.setBrush(CLOSE_HOVER)
            p.drawEllipse(box.adjusted(-2, -2, 2, 2))
        pen = QPen(TEXT if hot else SUBTEXT, 1.4)
        pen.setCapStyle(Qt.RoundCap)
        p.setPen(pen)
        inset = 3.0
        p.drawLine(box.left() + inset, box.top() + inset, box.right() - inset, box.bottom() - inset)
        p.drawLine(box.right() - inset, box.top() + inset, box.left() + inset, box.bottom() - inset)

    def _paint_row(self, p, entry, rect, now, hover):
        if entry.get("_usage"):
            cuv.paint(p, rect, entry["snapshot"], entry["_collapsed"], hover,
                      self._name_font, self._sub_font)
            return
        if entry.get("_coop"):
            view = cv.coop_view(entry["muse"], entry["entries"], now,
                                 paused=bool(entry.get("paused")),
                                 events=entry.get("events"),
                                 desk=bctl.read_desk_activity())
            if view is not None:
                coop_stage.paint_coop(
                    p, rect, view, now, self.devicePixelRatioF(), self._sub_font,
                    collapsed=bool(entry.get("_collapsed")),
                    hot=self._rows.index(entry) == self._hover_close,
                    hot_pause=self._rows.index(entry) == self._hover_pause,
                    size=entry.get("_size") or "large")
            return
        if entry.get("_copilot"):
            self._paint_copilot(p, entry, rect, now, hover)
            return
        if entry.get("_muse"):
            self._paint_muse(p, entry, rect, now, hover)
            return
        if entry.get("_req"):
            self._paint_req(p, entry, rect, now, hover)
            return
        if hover and cs.jump_url(entry):
            p.setPen(Qt.NoPen)
            p.setBrush(HOVER)
            p.drawRoundedRect(QRectF(rect), 6, 6)
        state = entry.get("state")
        color = STATE_COLORS.get(state, STATE_COLORS[cs.RUNNING])
        if entry.get("_compact"):
            self._paint_compact(p, entry, rect, color)
            return
        inner = rect.adjusted(PAD_X // 2, 4, -PAD_X // 2, -4)

        # 1行目: 名前(切り詰め)と、右に経過/状態
        # 言い回しは Muse の行に揃える(Claude 承認待ち / 指示待ち / 実行中)。
        # 状態の意味は変えない(承認待ち=ask、指示待ち=done)。
        if state == cs.ASK:
            tail = f"Claude 承認待ち {cs.format_duration(now - (entry.get('asked') or now))}"
        elif state == cs.DONE:
            ended = entry.get("ended") or entry.get("updated")
            tail = "Claude 指示待ち"
            if ended:
                tail += " " + cs.format_duration(now - ended)
            if cs.background_count(entry, now):
                tail += "・裏で作業中"
        elif state == cs.FAIL:
            tail = cs.LABELS.get(state, "")
            ended = entry.get("ended") or entry.get("updated")
            if ended:
                tail += " " + cs.format_duration(now - ended)
        else:
            tail = (running_label(entry) + " "
                    + cs.format_duration(now - (entry.get("started") or now)))
        p.setFont(self._name_font)
        fm = QFontMetrics(self._name_font)
        tail_w = fm.horizontalAdvance(tail)
        head = QRect(inner.left(), inner.top(), inner.width() - CLOSE_SIZE - CLOSE_GAP,
                     fm.height())
        p.setPen(color if state != cs.RUNNING else SUBTEXT)
        p.drawText(head, Qt.AlignRight | Qt.AlignVCenter, tail)
        p.setPen(TEXT)
        name = fm.elidedText(cs.display_name(entry, cs.MENU_TITLE_CHARS), Qt.ElideRight,
                             max(0, head.width() - tail_w - 8))
        p.drawText(head, Qt.AlignLeft | Qt.AlignVCenter, name)

        # バー
        track = QRectF(inner.left(), head.bottom() + 4, inner.width(), TRACK_HEIGHT)
        p.setPen(Qt.NoPen)
        p.setBrush(TRACK)
        p.drawRoundedRect(track, 3, 3)
        fraction = 1.0 if state in (cs.DONE, cs.FAIL) else cs.plan_fraction(entry.get("plan"))
        p.setBrush(color)
        if fraction is None:
            # 計画が無い: 帯を左から右へ流す(長さは意味を持たない)
            phase = (now % SLIDE_SECONDS) / SLIDE_SECONDS
            width = track.width() * SLIDE_RATIO
            left = track.left() - width + (track.width() + width) * phase
            band = QRectF(left, track.top(), width, track.height()).intersected(track)
            if band.width() > 0:
                p.drawRoundedRect(band, 3, 3)
        elif fraction > 0:
            p.drawRoundedRect(QRectF(track.left(), track.top(),
                                     max(track.height(), track.width() * fraction),
                                     track.height()), 3, 3)

        # 2行目: 計画の手順(無ければ何をしているかは分からないと正直に)
        p.setFont(self._sub_font)
        sub_fm = QFontMetrics(self._sub_font)
        plan = cs.plan_text(entry.get("plan"))
        background = cs.background_count(entry, now)
        if state == cs.DONE and background:
            sub = f"応答は終わりました。裏で {background}件 動いています（終わると続きを始めます）"
        elif state == cs.DONE:
            sub = "終わりました"
        elif state == cs.FAIL:
            sub = "止まりました"
        else:
            sub = plan or "計画なし"
        p.setPen(SUBTEXT)
        sub_rect = QRect(inner.left(), int(track.bottom()) + 2, inner.width(), sub_fm.height())
        p.drawText(sub_rect, Qt.AlignLeft | Qt.AlignVCenter,
                   sub_fm.elidedText(sub, Qt.ElideRight, inner.width()))

    def _paint_copilot(self, p, entry, rect, now, hover):
        """Copilot の行: Claude の行と同じ2段組み(名前と状態 / バーと補足)。

        バーは進み具合が分からないので、応答待ち・応答中は流れる帯
        (計画の無い Claude の行と同じ)、応答済は満タン、入力中は空
        (まだ何も始まっていない)。"""
        if hover and self._on_open_copilot is not None:
            p.setPen(Qt.NoPen)
            p.setBrush(HOVER)
            p.drawRoundedRect(QRectF(rect), 6, 6)
        _emoji, label, color = COPILOT_STATES[entry["state"]]
        state = entry["state"]
        inner = rect.adjusted(PAD_X // 2, 4, -PAD_X // 2, -4)

        # 1段目: 名前と、右に状態(入力中以外は経過つき)
        tail = f"{_emoji} {label}"
        if state != "typing" and entry.get("since"):
            tail += " " + cs.format_duration(now - entry["since"])
        p.setFont(self._name_font)
        fm = QFontMetrics(self._name_font)
        tail_w = fm.horizontalAdvance(tail)
        head = QRect(inner.left(), inner.top(), inner.width() - CLOSE_SIZE - CLOSE_GAP,
                     fm.height())
        p.setPen(COPILOT_ALERT_COLOR if entry.get("alert") else SUBTEXT)
        p.drawText(head, Qt.AlignRight | Qt.AlignVCenter, tail)
        p.setPen(TEXT)
        name = fm.elidedText(entry.get("app") or "Copilot", Qt.ElideRight,
                             max(0, head.width() - tail_w - 8))
        p.drawText(head, Qt.AlignLeft | Qt.AlignVCenter, name)

        # バー
        track = QRectF(inner.left(), head.bottom() + 4, inner.width(), TRACK_HEIGHT)
        p.setPen(Qt.NoPen)
        p.setBrush(TRACK)
        p.drawRoundedRect(track, 3, 3)
        p.setBrush(color)
        if state in ("responding", "waiting_ai"):
            # 進み具合は分からない: 帯を左から右へ流す(長さは意味を持たない)
            phase = (now % SLIDE_SECONDS) / SLIDE_SECONDS
            width = track.width() * SLIDE_RATIO
            left = track.left() - width + (track.width() + width) * phase
            band = QRectF(left, track.top(), width, track.height()).intersected(track)
            if band.width() > 0:
                p.drawRoundedRect(band, 3, 3)
        elif state == "waiting_user":
            p.drawRoundedRect(track, 3, 3)

        # 2段目: 補足(待たせすぎは赤字。入力中の文言は札の差し替えに合わせる)
        sub = COPILOT_SUBS[state]
        if entry.get("alert") and state == "typing":
            sub = "送信していません"
        p.setFont(self._sub_font)
        sub_fm = QFontMetrics(self._sub_font)
        p.setPen(COPILOT_ALERT_COLOR if entry.get("alert") else SUBTEXT)
        sub_rect = QRect(inner.left(), int(track.bottom()) + 2, inner.width(),
                         sub_fm.height())
        p.drawText(sub_rect, Qt.AlignLeft | Qt.AlignVCenter,
                   sub_fm.elidedText(sub, Qt.ElideRight, inner.width()))

    def _paint_muse(self, p, entry, rect, now, hover):
        """Muse 見張りの行: Claude の行と同じ2段組み(名前と状態 / バーと補足)。

        バーは本物で、確定待ちなら settle の段階、それ以外は次に画面を読む
        までの残り(満タンから減っていく)。割合は panel_view が now で計算する。
        止まっているときは状態によらず灰色で、バーは空。"""
        view = mbs.panel_view(entry["data"], now)
        if view is None:
            return
        stopped = view["stopped"]
        use_kind = view["kind"] is not None and not stopped
        if stopped:
            color = MUSE_STOPPED_COLOR
        elif use_kind:
            color = MUSE_TONE_COLORS.get(view["tone"], MUSE_TONE_COLORS["calm"])
        else:
            color = MUSE_STATE_COLORS.get(view["state"], SUBTEXT)
        inner = rect.adjusted(PAD_X // 2, 4, -PAD_X // 2, -4)

        p.setFont(self._name_font)
        fm = QFontMetrics(self._name_font)
        head = QRect(inner.left(), inner.top(), inner.width() - CLOSE_SIZE - CLOSE_GAP,
                     fm.height())
        if use_kind:
            # 1段目: 左に kind のラベル(tone の色)、右に kind_since からの経過
            tail = (cs.format_duration(view["kind_elapsed"])
                    if view["kind_elapsed"] is not None else "")
            tail_w = fm.horizontalAdvance(tail)
            p.setPen(SUBTEXT)
            p.drawText(head, Qt.AlignRight | Qt.AlignVCenter, tail)
            p.setPen(color if view["tone"] != "calm" else TEXT)
            name = fm.elidedText(view["kind_label"], Qt.ElideRight,
                                 max(0, head.width() - tail_w - 8))
            p.drawText(head, Qt.AlignLeft | Qt.AlignVCenter, name)
        else:
            # 1段目(従来): 名前と、右に状態＋経過(止まっていれば「監視停止」だけ)
            tail = "監視停止" if stopped else view["label"]
            if not stopped and view["elapsed"] is not None:
                tail += " " + cs.format_duration(view["elapsed"])
            tail_w = fm.horizontalAdvance(tail)
            p.setPen(MUSE_STOPPED_COLOR if stopped else SUBTEXT)
            p.drawText(head, Qt.AlignRight | Qt.AlignVCenter, tail)
            p.setPen(MUSE_STOPPED_COLOR if stopped else TEXT)
            name = fm.elidedText("Muse 見張り", Qt.ElideRight,
                                 max(0, head.width() - tail_w - 8))
            p.drawText(head, Qt.AlignLeft | Qt.AlignVCenter, name)

        # バー
        track = QRectF(inner.left(), head.bottom() + 4, inner.width(), TRACK_HEIGHT)
        p.setPen(Qt.NoPen)
        p.setBrush(TRACK)
        p.drawRoundedRect(track, 3, 3)
        fraction = (view["settle_fraction"] if view["settle_fraction"] is not None
                    else view["poll_fraction"])
        if fraction is not None and fraction > 0:
            p.setBrush(color)
            p.drawRoundedRect(QRectF(track.left(), track.top(),
                                     max(track.height(), track.width() * fraction),
                                     track.height()), 3, 3)

        # 2段目: 補足(返事待ちの総時間・確定の段階・次の読み取り・自動承認)
        # 自己申告と判定が食い違うときは、補足の代わりに注意を出す。
        if view["caution"]:
            sub = "⚠ " + view["caution"]
        elif stopped:
            sub = f"最後の確認は {cs.format_duration(view['stale_sec'])}前"
        else:
            parts = []
            if view["waiting"] is not None:
                parts.append(f"返事待ち {cs.format_duration(view['waiting'])}")
            if view["settle_text"]:
                parts.append(f"確定 {view['settle_text']}")
            if view["poll_next_sec"] is not None:
                parts.append(f"次に読むまで {view['poll_next_sec']}秒")
            if view["approved"]:
                parts.append(f"自動承認 {view['approved']}件")
            if view["self_label"]:
                parts.append(f"自己申告 {view['self_label']}")
            sub = "・".join(parts)
        p.setFont(self._sub_font)
        sub_fm = QFontMetrics(self._sub_font)
        p.setPen(MUSE_TONE_COLORS["warn"] if view["caution"]
                 else MUSE_STOPPED_COLOR if stopped else SUBTEXT)
        sub_rect = QRect(inner.left(), int(track.bottom()) + 2, inner.width(),
                         sub_fm.height())
        p.drawText(sub_rect, Qt.AlignLeft | Qt.AlignVCenter,
                   sub_fm.elidedText(sub, Qt.ElideRight, inner.width()))

    def _paint_req(self, p, entry, rect, now, hover):
        """取り次ぎ依頼の行: Claude の行と同じ2段組み(件名と段階 / バーと補足)。

        バーは段階の進み(検知 2/5 → 完了 5/5。送信は見張りからは見えない)。
        割合・注意・ラベルは muse_bridge_status.request_rows が計算済み
        (描くときに計算し直さない)。色は、完了=緑、畳んだ完了=灰緑、
        失敗と赤信号=赤、注意=橙、質問待ち=橙、取り下げ=灰、それ以外は実行中の青。"""
        if entry["stage"] == "summary":
            color = MUSE_TONE_COLORS["calm"]
        elif entry["stage"] == "canceled":
            color = MUSE_TONE_COLORS["calm"]      # 取り下げは灰色(終わり)
        elif entry["stage"] == "input":
            color = MUSE_TONE_COLORS["warn"]      # 質問待ちは橙(承認待ちと同じ系統)
        elif entry["stage"] == "done":
            color = STATE_COLORS[cs.DONE]
        elif entry["stage"] == "failed" or entry["warn"] == "red":
            color = MUSE_TONE_COLORS["alert"]
        elif entry["warn"] == "warn":
            color = MUSE_TONE_COLORS["warn"]
        else:
            color = STATE_COLORS[cs.RUNNING]
        inner = rect.adjusted(PAD_X // 2, 4, -PAD_X // 2, -4)

        # 1段目: 左に件名(無ければ ID)、右に段階と経過(注意は ⚠ と色で示す)
        tail = entry["label"]
        if entry["warn"] != "none":
            tail = "⚠ " + tail
        p.setFont(self._name_font)
        fm = QFontMetrics(self._name_font)
        tail_w = fm.horizontalAdvance(tail)
        head = QRect(inner.left(), inner.top(), inner.width() - CLOSE_SIZE - CLOSE_GAP,
                     fm.height())
        p.setPen(color if (entry["warn"] != "none" or entry["stage"] == "input")
                 else SUBTEXT)
        p.drawText(head, Qt.AlignRight | Qt.AlignVCenter, tail)
        p.setPen(TEXT)
        name = fm.elidedText(entry["title"] or entry["id"], Qt.ElideRight,
                             max(0, head.width() - tail_w - 8))
        p.drawText(head, Qt.AlignLeft | Qt.AlignVCenter, name)

        # バー
        track = QRectF(inner.left(), head.bottom() + 4, inner.width(), TRACK_HEIGHT)
        p.setPen(Qt.NoPen)
        p.setBrush(TRACK)
        p.drawRoundedRect(track, 3, 3)
        fraction = entry["fraction"]
        if fraction > 0:
            p.setBrush(color)
            p.drawRoundedRect(QRectF(track.left(), track.top(),
                                     max(track.height(), track.width() * fraction),
                                     track.height()), 3, 3)

        # 2段目: ID と、注意の説明・失敗の理由
        # 畳んだ完了(summary)の id は固定文字列なので出さない(件名で足りる)
        sub = "" if entry["stage"] == "summary" else entry["id"]
        if entry["note"]:
            sub = (sub + "・" if sub else "") + entry["note"]
        p.setFont(self._sub_font)
        sub_fm = QFontMetrics(self._sub_font)
        p.setPen(color if (entry["warn"] != "none"
                           or entry["stage"] in ("failed", "input"))
                 else SUBTEXT)
        sub_rect = QRect(inner.left(), int(track.bottom()) + 2, inner.width(),
                         sub_fm.height())
        p.drawText(sub_rect, Qt.AlignLeft | Qt.AlignVCenter,
                   sub_fm.elidedText(sub, Qt.ElideRight, inner.width()))

    def _paint_compact(self, p, entry, rect, color):
        """折りたたんだ行: 状態の色の点・名前・終わった時刻だけ。バーの行より控えめに。"""
        inner = rect.adjusted(PAD_X // 2, 0, -PAD_X // 2, 0)
        p.setPen(Qt.NoPen)
        p.setBrush(color)
        dot = 6
        p.drawEllipse(QRectF(inner.left(), inner.center().y() - dot / 2 + 1, dot, dot))
        p.setFont(self._sub_font)
        fm = QFontMetrics(self._sub_font)
        ended = entry.get("ended") or entry.get("updated") or time.time()
        tail = time.strftime("%H:%M", time.localtime(ended))
        if cs.background_count(entry):
            tail = "裏で作業中 " + tail
        if entry.get("state") == cs.FAIL:
            tail = "失敗 " + tail
        tail_w = fm.horizontalAdvance(tail)
        text_rect = inner.adjusted(dot + 6, 0, -CLOSE_SIZE - CLOSE_GAP, 0)
        p.setPen(SUBTEXT)
        p.drawText(text_rect, Qt.AlignRight | Qt.AlignVCenter, tail)
        p.setPen(TEXT if cs.jump_url(entry) else SUBTEXT)
        name = fm.elidedText(cs.display_name(entry, cs.MENU_TITLE_CHARS), Qt.ElideRight,
                             max(0, text_rect.width() - tail_w - 8))
        p.drawText(text_rect, Qt.AlignLeft | Qt.AlignVCenter, name)

    # -- マウス ----------------------------------------------------------
    def _row_at(self, pos) -> int:
        for index in range(len(self._rows)):
            if self._row_rect(index).contains(pos):
                return index
        return -1

    def mouseMoveEvent(self, event):
        if self._drag_origin is not None:
            target = event.globalPosition().toPoint() - self._drag_origin
            if self._stealth_mode:
                # 帯は右端に密着したまま、縦にだけ動かす(画面の中に収める)
                screen = QGuiApplication.screenAt(self.geometry().center())
                y = target.y()
                if screen is not None:
                    area = screen.availableGeometry()
                    y = min(max(y, area.top()), area.bottom() - self.height())
                self.move(self.x(), y)
                return
            self.move(target)
            return
        pos = event.position().toPoint()
        hover = self._row_at(pos)
        hover_close = hover if hover >= 0 and self._close_rect(hover).adjusted(
            -3, -3, 3, 3).contains(pos) else -1
        hover_pause = hover if hover >= 0 and self._rows[hover].get("_coop") and (
            self._pause_rect(hover).adjusted(-3, -3, 3, 3).contains(pos)) else -1
        if (hover != self._hover or hover_close != self._hover_close
                or hover_pause != self._hover_pause):
            self._hover, self._hover_close = hover, hover_close
            self._hover_pause = hover_pause
            row = self._rows[hover] if 0 <= hover < len(self._rows) else {}
            jumpable = cs.jump_url(row) or row.get("_usage") or (
                row.get("_copilot") and self._on_open_copilot is not None)
            self.setCursor(Qt.PointingHandCursor
                           if jumpable or hover_close >= 0 or hover_pause >= 0
                           else Qt.ArrowCursor)
            if hover_pause >= 0:
                self.setToolTip("見張りを再開する" if row.get("paused")
                                else "見張りを休止する")
            elif hover_close >= 0 and self._rows[hover_close].get("_coop"):
                self.setToolTip("ひろげる" if self._coop_collapsed else "たたむ")
            elif row.get("_usage"):
                self.setToolTip(cu.tooltip(row["snapshot"]))
            else:
                self.setToolTip("")
            self.update()

    def enterEvent(self, _event):
        # 帯にマウスが乗ったら広げる(ステルス時)。広がったあとは通常の行の
        # ホバー処理(mouseMoveEvent)に任せる。
        if self._bridge_stealth and not self._stealth_hover:
            self._stealth_hover = True
            self._tick()

    def leaveEvent(self, _event):
        if self._stealth_hover:
            # 離れたら STEALTH_HIDE_DELAY_SEC 秒で帯に戻る(それまでの自動展開の残りより
            # 優先する。マウスで見終わったのだから、長居はさせない)。その間に承認待ち・
            # 異常になれば _tick 側が広げ直す。
            self._stealth_hover = False
            self._stealth_until = time.time() + STEALTH_HIDE_DELAY_SEC
            self._tick()
        if self._hover != -1 or self._hover_close != -1 or self._hover_pause != -1:
            self._hover = self._hover_close = self._hover_pause = -1
            self.update()

    def contextMenuEvent(self, event):
        """ブリッジの大きさの切り替え(右クリック)。トレイの💬メニューにも
        同じものがある。ブリッジの行が無いときは何もしない。"""
        if not any(r.get("_coop") for r in self._rows):
            return
        menu = QMenu(self)
        header = menu.addAction("ブリッジの大きさ")
        header.setEnabled(False)
        for key in BRIDGE_SIZES:
            action = menu.addAction(BRIDGE_SIZE_LABELS[key])
            action.setCheckable(True)
            action.setChecked(key == self._bridge_size)
            action.triggered.connect(
                lambda _checked=False, k=key: self.set_bridge_size(k))
        menu.addSeparator()
        stealth = menu.addAction("ステルス(普段は細い帯だけ)")
        stealth.setCheckable(True)
        stealth.setChecked(self._bridge_stealth)
        stealth.triggered.connect(
            lambda checked=False: self.set_bridge_stealth(bool(checked)))
        menu.exec(event.globalPos())

    def bridge_size(self) -> str:
        return self._bridge_size

    def bridge_stealth(self) -> bool:
        return self._bridge_stealth

    def set_bridge_size(self, size) -> None:
        """大きさを切り替えて保存する(トレイメニューと右クリックの共通入口)。"""
        if size not in BRIDGE_SIZES or size == self._bridge_size:
            return
        self._bridge_size = size
        save_bridge_settings(size=size, stealth=self._bridge_stealth,
                             state_path=self._state_path)
        self._tick()

    def set_bridge_stealth(self, on) -> None:
        """ステルスの ON/OFF を切り替えて保存する(大きさとは別)。"""
        on = bool(on)
        if on == self._bridge_stealth:
            return
        self._bridge_stealth = on
        save_bridge_settings(size=self._bridge_size, stealth=on,
                             state_path=self._state_path)
        if on:
            # 切り替えた直後は一度広げて見せる(帯だけだと「消えた」ように見える)。
            self._stealth_until = max(self._stealth_until,
                                      time.time() + STEALTH_SHOW_SEC)
        self._tick()

    def mousePressEvent(self, event):
        if self._stealth_mode:
            if (event.button() == Qt.LeftButton
                    and event.modifiers() & Qt.ControlModifier):
                # 帯でも Ctrl+ドラッグで縦位置を動かせる(通常の姿の縦位置と共通)
                self._drag_origin = (event.globalPosition().toPoint()
                                     - self.frameGeometry().topLeft())
                self.setCursor(Qt.SizeVerCursor)
                return
            # 帯のクリックでも広げる(ホバーが効かない環境向けの保険)。
            self._stealth_until = max(self._stealth_until,
                                      time.time() + STEALTH_SHOW_SEC)
            self._tick()
            return
        if event.button() != Qt.LeftButton:
            return
        if event.modifiers() & Qt.ControlModifier:
            self._drag_origin = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            self.setCursor(Qt.SizeAllCursor)
            return
        pos = event.position().toPoint()
        index = self._row_at(pos)
        # ブリッジの休止ボタン(たたむボタンの左隣。当たりは少し広めに取る)
        if 0 <= index < len(self._rows) and self._rows[index].get("_coop") and (
                self._pause_rect(index).adjusted(-3, -3, 3, 3).contains(pos)):
            self._toggle_watch_pause(index)
            return
        if 0 <= index < len(self._rows) and self._rows[index].get("_usage"):
            self.toggle_usage()
            return
        # ✕ は少し広めに当たりを取る(小さいので押し損ねると、その行を開いてしまう)
        if 0 <= index < len(self._rows) and self._close_rect(index).adjusted(
                -3, -3, 3, 3).contains(pos):
            if self._rows[index].get("_coop"):
                self.toggle_coop()   # ✕ ではなくたたむボタン
            else:
                self._remove_row(index)
            return
        if 0 <= index < len(self._rows) and self._rows[index].get("_copilot"):
            if self._on_open_copilot is not None:
                try:
                    self._on_open_copilot(self._rows[index])
                except Exception:  # noqa: BLE001  スロットの中で投げ切らない
                    import traceback
                    traceback.print_exc()
            return
        if 0 <= index < len(self._rows) and self._rows[index].get("_muse"):
            return   # Muse 見張りの行は開く先が無い(見るだけ)
        if 0 <= index < len(self._rows) and self._rows[index].get("_req"):
            return   # 取り次ぎ依頼の行も開く先が無い(見るだけ)
        if 0 <= index < len(self._rows) and self._on_open is not None:
            try:
                self._on_open(self._rows[index])
            except Exception:  # noqa: BLE001  スロットの中で投げ切らない
                import traceback
                traceback.print_exc()

    def _remove_row(self, index):
        """その行を消す。手元の一覧からもすぐ外して描き直す(次の読み込みを待たない)。"""
        entry = self._rows[index]
        if entry.get("_coop"):
            return   # 連携ステージ行は ✕ で閉じられない(たたむボタンだけ)
        if entry.get("_copilot"):
            # Copilot の行の ✕: その手番の間だけ閉じる。手番が変われば
            # (状態か開始時刻が変われば)また出る。監視は止めない。
            self._copilot_dismissed = (entry["state"], entry.get("since"))
            self._copilot = None
            self._hover = self._hover_close = -1
            self._tick()
            return
        if entry.get("_muse"):
            # Muse 見張りの行の ✕: その状態の間だけ閉じる(Copilot と同じ作法)。
            self._muse_dismissed = entry["key"]
            self._muse = None
            self._hover = self._hover_close = -1
            self._tick()
            return
        if entry.get("_req"):
            # 取り次ぎ依頼の行の ✕: その段階の間だけ閉じる。段階が進んで
            # キーが変わればまた出る。失敗はキーが変わらないので、データから
            # 消えるまで閉じたまま(状態ファイルや見張り側は触らない)。
            self._req_dismissed.add(entry["key"])
            self._hover = self._hover_close = -1
            self._tick()
            return
        key = entry.get("session_id") or entry.get("_path")
        try:
            if self._on_remove is not None:
                self._on_remove(entry)
        except Exception:  # noqa: BLE001  スロットの中で投げ切らない
            import traceback
            traceback.print_exc()
        self._entries = [e for e in self._entries
                         if (e.get("session_id") or e.get("_path")) != key]
        self._hover = self._hover_close = -1
        self._tick()

    def toggle_usage(self):
        """利用枠の行をたたむ／ひろげる。"""
        self._usage_collapsed = not self._usage_collapsed
        save_state({"usage_collapsed": self._usage_collapsed}, self._state_path)
        self._hover = self._hover_close = -1
        self._tick()

    def toggle_coop(self):
        """連携ステージ行をたたむ／ひろげる。状態は保存先に覚える(トグルしたときだけ書く)。"""
        self._coop_collapsed = not self._coop_collapsed
        save_state({"coop_collapsed": self._coop_collapsed}, self._state_path)
        self._hover = self._hover_close = self._hover_pause = -1
        self.setToolTip("")
        self._tick()

    def _toggle_watch_pause(self, index):
        """見張りの休止／再開。合図ファイル(bridge_control)を切り替えるだけで、
        従うのは見張り側。表示は次の _tick で合図を読み直して変わる。"""
        try:
            bctl.set_paused(not self._rows[index].get("paused"))
        except Exception:  # noqa: BLE001  スロットの中で投げ切らない
            import traceback
            traceback.print_exc()
        self._hover = self._hover_close = self._hover_pause = -1
        self.setToolTip("")
        self._tick()

    def show_bridge(self):
        """メニューの「ブリッジを開く」: たたんであれば ひろげて、パネルを出す。

        行が無い(見張りが動いていない等)ときは _tick が畳むので何も出ない
        (出すものが無いうちは窓を出さない、という既存の作法どおり)。"""
        if self._bridge_stealth:
            self._stealth_until = max(self._stealth_until,
                                      time.time() + STEALTH_SHOW_SEC)
        if self._coop_collapsed:
            self._coop_collapsed = False
            save_state({"coop_collapsed": False}, self._state_path)
        self._tick()
        if self._rows and not self.isVisible():
            self.show()

    def mouseReleaseEvent(self, _event):
        if self._drag_origin is None:
            return
        self._drag_origin = None
        self.setCursor(Qt.ArrowCursor)
        row_top = self._coop_row_top(self._rows)
        if self._stealth_mode and row_top is not None:
            # 帯を動かした縦位置を、覚える場所(パネルの左上)に戻して保存する。
            # 帯の縦位置はブリッジ行が単独で載ったときの位置(_stealth_geometry)なので、
            # 上の余白 PAD_Y だけ引く。x は、いまの通常の姿の置き場所のまま。
            found = self._normal_topleft(PANEL_WIDTH, panel_height(self._rows))
            x = found[0].x() if found is not None else self.x()
            self._manual_pos = QPoint(x, self.y() - PAD_Y)
        else:
            self._manual_pos = self.pos()
        save_state({"pos": [self._manual_pos.x(), self._manual_pos.y()]}, self._state_path)
        if self._stealth_mode:
            self._tick()

    def reset_position(self):
        self._manual_pos = None
        save_state({"pos": None}, self._state_path)
        if self.isVisible():
            self._place()
            if self._stealth_mode:
                self._tick()
