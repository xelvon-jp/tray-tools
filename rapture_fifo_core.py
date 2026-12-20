# rapture_fifo_core.py
# Rapture 連番キャプチャの「FIFO 貼り付け」(撮った順に Ctrl+V で1枚ずつ貼る)の、
# 画面にもキー入力にも依存しない部分。付箋(capture_window)と本体(rapture_fifo)の両方から使う。
# このモジュールは PySide6 を import しない(自動テストの対象にするため)。
#
#   load_config        … settings.json の "rapture_fifo" 節の読み出し(型・範囲違いは既定へ戻す)
#   マニフェスト       … 付箋が書き(唯一の書き手)、本体が読むだけの一覧ファイル
#                         %LOCALAPPDATA%\traytools\rapture_sessions\<セッションID>.json
#   RaptureFifoCursor  … 本体が持つ「最後に貼ったコマ」と、付箋の選択(sel_seq)を読んで
#                         「次に貼るコマ」を決める。**付箋の表示が正本**(段階B)。本体は独自の
#                         位置(pos_id)を持たず、マニフェストの fifo.next / sel_seq / order を読む
#
# 仕様は docs/specs/rapture_sequence_spec.md の第3段階(§3.3 マニフェスト・§4 Rapture FIFO)と
# docs/specs/rapture_fifo_mode_spec.md(付箋が正本の FIFO)。
import json
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path

# 設定 "rapture_fifo" 節の既定値。settings.py の DEFAULT_SETTINGS["rapture_fifo"] と同じ値
# (テストで一致を見張る)。
DEFAULT_CONFIG = {
    "paste_as": "image",
    "start_from": "first",
    "auto_finish": True,
    "session_keep_days": 7,
    # 連打の扱い: 処理中に来た Ctrl+V を捨てずに順番待ちにする最大件数(0 で従来どおり捨てる)と、
    # 1回貼ってから次をクリップボードへ載せるまでの最小間隔(貼り先が追いつけるように)。
    "queue_max": 3,
    "min_interval_ms": 120,
    # クリップボードへ画像を載せてから Ctrl+V を送るまでの待ち(ms)。貼り先が読む前に
    # 別のプロセス(クリップボード履歴など)がクリップボードを掴んでいると取りこぼすため。
    "clip_settle_ms": 150,
    # 診断ログ(rapture_fifo.log)を書くか。
    "log_enabled": True,
    # 貼り付けの300ms・1500ms後に前面窓・クリップボードの様子を diag 行で残す(壊れ画像の切り分け用)。
    "diag": True,
    # 全部貼った後の Ctrl+V: "swallow"=握り潰して何も貼らない(既定。クリップボードが私たちの載せたままのとき) /
    # "pass"=現行どおり通す(最後の画像がもう一度貼られる)
    "done_ctrl_v": "swallow",
    # モード中の付箋の外周の色枠の太さ(論理px。0〜8。0 で枠なし)と、モード中の不透明度の下限。
    "frame_px": 4,
    "min_opacity_in_mode": 0.6,
    # 最後まで貼ったときの確認(付箋プロセスのモーダルダイアログ。§5): "dialog"=出す(既定) / "off"=出さずに
    # 「次なし」のまま / "exit"=出さずに終える。ダイアログは最後の Ctrl+V を送り直してから
    # end_dialog_delay_ms(200〜1500)待って出し、出てから end_dialog_guard_ms(0〜2000)は入力を受け付けない。
    "end_prompt": "dialog",
    "end_dialog_delay_ms": 400,
    "end_dialog_guard_ms": 400,
}
END_PROMPT_CHOICES = ("dialog", "off", "exit")

DONE_CTRL_V_CHOICES = ("swallow", "pass")
PASTE_AS_CHOICES = ("image", "image_and_file", "path")
START_FROM_CHOICES = ("first", "current")

MANIFEST_VERSION = 1
# マニフェストは索引だけなので数十KB。これを超えるものは読まない(壊れた/すり替えられたファイル対策)。
MANIFEST_MAX_BYTES = 8 * 1024 * 1024
# 扱う画像の拡張子(外から叩ける口なので、マニフェストに書かれたパスも絞る)。
IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg")
PIPE_PREFIX = "traytools.rapture."


def load_config(section) -> dict:
    """settings.json の "rapture_fifo" 節(dict)から、検証済みの設定を作る。
    型や範囲が違う値は黙って既定へ戻す。None や dict 以外でも既定を返す。"""
    raw = section if isinstance(section, dict) else {}
    cfg = dict(DEFAULT_CONFIG)
    if raw.get("paste_as") in PASTE_AS_CHOICES:
        cfg["paste_as"] = raw["paste_as"]
    if raw.get("start_from") in START_FROM_CHOICES:
        cfg["start_from"] = raw["start_from"]
    if isinstance(raw.get("auto_finish"), bool):
        cfg["auto_finish"] = raw["auto_finish"]
    days = raw.get("session_keep_days")
    # bool は int のサブクラスなので、True/False が日数として通らないよう先に弾く。
    if not isinstance(days, bool) and isinstance(days, int) and 1 <= days <= 365:
        cfg["session_keep_days"] = days
    queue_max = raw.get("queue_max")
    if not isinstance(queue_max, bool) and isinstance(queue_max, int) and 0 <= queue_max <= 10:
        cfg["queue_max"] = queue_max
    interval = raw.get("min_interval_ms")
    if not isinstance(interval, bool) and isinstance(interval, int) and 0 <= interval <= 2000:
        cfg["min_interval_ms"] = interval
    settle = raw.get("clip_settle_ms")
    if not isinstance(settle, bool) and isinstance(settle, int) and 0 <= settle <= 1000:
        cfg["clip_settle_ms"] = settle
    if isinstance(raw.get("log_enabled"), bool):
        cfg["log_enabled"] = raw["log_enabled"]
    if isinstance(raw.get("diag"), bool):
        cfg["diag"] = raw["diag"]
    if raw.get("done_ctrl_v") in DONE_CTRL_V_CHOICES:
        cfg["done_ctrl_v"] = raw["done_ctrl_v"]
    frame_px = raw.get("frame_px")
    if not isinstance(frame_px, bool) and isinstance(frame_px, int) and 0 <= frame_px <= 8:
        cfg["frame_px"] = frame_px
    min_op = raw.get("min_opacity_in_mode")
    if not isinstance(min_op, bool) and isinstance(min_op, (int, float)) and 0.2 <= float(min_op) <= 1.0:
        cfg["min_opacity_in_mode"] = float(min_op)
    if raw.get("end_prompt") in END_PROMPT_CHOICES:
        cfg["end_prompt"] = raw["end_prompt"]
    delay = raw.get("end_dialog_delay_ms")
    if not isinstance(delay, bool) and isinstance(delay, int) and 200 <= delay <= 1500:
        cfg["end_dialog_delay_ms"] = delay
    guard = raw.get("end_dialog_guard_ms")
    if not isinstance(guard, bool) and isinstance(guard, int) and 0 <= guard <= 2000:
        cfg["end_dialog_guard_ms"] = guard
    return cfg


def read_config(settings_path) -> dict:
    """settings.json のパスから "rapture_fifo" 節を読んで検証済みの設定にする。読めなければ既定。"""
    try:
        with open(settings_path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError, TypeError, UnicodeDecodeError):
        data = {}
    return load_config(data.get("rapture_fifo") if isinstance(data, dict) else None)


# ---------------------------------------------------------------
# マニフェスト
# ---------------------------------------------------------------
def manifest_dir() -> Path:
    """マニフェストの置き場(%LOCALAPPDATA%\\traytools\\rapture_sessions)。
    保存先フォルダには置かない(手順書のフォルダへ余計なファイルを混ぜない)。"""
    base = os.environ.get("LOCALAPPDATA") or str(Path.home())
    return Path(base) / "traytools" / "rapture_sessions"


def _safe_name(text: str) -> str:
    return re.sub(r"[^0-9A-Za-z._-]", "_", str(text))


def pipe_suffix(pipe_name: str) -> str:
    """待ち受け名 traytools.rapture.<ms>.<pid> から "<ms>.<pid>" を取り出す。違う形なら全体を無害化して返す。"""
    name = str(pipe_name or "")
    if name.startswith(PIPE_PREFIX):
        name = name[len(PIPE_PREFIX):]
    return _safe_name(name)


def session_id_for(stem: str, pipe_name: str) -> str:
    """セッションID = ファイル名の頭(stem) + 付箋の待ち受け名の数字。stem だけだと
    同じ秒に作った2枚の付箋がぶつかる。"""
    return f"{_safe_name(stem)}.{pipe_suffix(pipe_name)}"


def manifest_path_for(session_id: str, base=None) -> Path:
    return Path(base or manifest_dir()) / f"{_safe_name(session_id)}.json"


def build_fifo_section(active: bool, next_id, sel_seq: int, pasted=(), restart_seq: int = 0) -> dict:
    """マニフェストの "fifo" 節。付箋がモード中のときだけ書く(本体は next / sel_seq を読む)。"""
    return {
        "active": bool(active),
        "next": next_id if isinstance(next_id, int) and not isinstance(next_id, bool) else None,
        "sel_seq": int(sel_seq),
        "pasted": sorted(int(i) for i in pasted),
        # 「先頭からもう一度」(最後の確認)のたびに +1。本体は新しい値を見たら貼った印・最後に貼ったコマを消す。
        "restart_seq": int(restart_seq),
    }


def build_manifest(session, pipe_name, save_folder="", closed=False, now=None, fifo=None) -> dict:
    """RaptureSession(frames を持つもの)からマニフェストの dict を作る。除外したコマも残す(excluded=True)。
    order は貼る順(有効なコマの id)。fifo は付箋がモード中のときの build_fifo_section の結果。"""
    data = {
        "version": MANIFEST_VERSION,
        "session_id": session_id_for(session.stem, pipe_name),
        "stem": str(session.stem),
        "pipe": str(pipe_name or ""),
        "save_folder": str(save_folder or ""),
        "updated_at": time.time() if now is None else float(now),
        "closed": bool(closed),
        "frames": [
            {
                "id": int(f.frame_id),
                "number": int(f.number),
                "path": str(f.path),
                "w": int(f.width),
                "h": int(f.height),
                "captured_at": float(f.captured_at),
                "excluded": bool(f.excluded),
            }
            for f in session.frames
        ],
        "order": [int(f.frame_id) for f in session.frames if not f.excluded],
    }
    if fifo is not None:
        data["fifo"] = fifo
    return data


def write_manifest_atomic(path, data: dict) -> None:
    """一時ファイルへ書いてから os.replace(読む側が半端な JSON を読まない)。
    書けなければ OSError。失敗しても元のファイルは壊れず、一時ファイルも残さない。"""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + ".tmp")
    try:
        with open(tmp, "w", encoding="utf-8", newline="\n") as f:
            json.dump(data, f, ensure_ascii=False)
        os.replace(tmp, target)
    finally:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass


@dataclass
class FrameInfo:
    frame_id: int
    number: int
    path: str
    excluded: bool = False
    width: int = 0
    height: int = 0


@dataclass
class Manifest:
    session_id: str
    stem: str
    pipe: str
    closed: bool
    updated_at: float
    frames: list = field(default_factory=list)
    order: list = field(default_factory=list)   # 貼る順(有効なコマの id)。マニフェストに無ければ id 順
    fifo: "dict | None" = None                  # {"active","next","sel_seq","pasted"}。付箋がモード中のときだけ


def is_image_path(path) -> bool:
    return isinstance(path, str) and bool(path) and Path(path).suffix.lower() in IMAGE_SUFFIXES


def _int(value, default=None):
    if isinstance(value, bool) or not isinstance(value, int):
        return default
    return value


def parse_manifest(data) -> "Manifest | None":
    """dict を検証して Manifest にする。形が違えば None。画像でない拡張子のコマは落とす。"""
    if not isinstance(data, dict) or data.get("version") != MANIFEST_VERSION:
        return None
    frames_raw = data.get("frames")
    if not isinstance(frames_raw, list):
        return None
    frames = []
    seen = set()
    for item in frames_raw:
        if not isinstance(item, dict):
            continue
        fid = _int(item.get("id"))
        path = item.get("path")
        if fid is None or fid in seen or not is_image_path(path):
            continue
        seen.add(fid)
        frames.append(FrameInfo(
            frame_id=fid,
            number=_int(item.get("number"), fid),
            path=path,
            excluded=bool(item.get("excluded")),
            width=_int(item.get("w"), 0),
            height=_int(item.get("h"), 0),
        ))
    frames.sort(key=lambda f: f.frame_id)
    live = [f.frame_id for f in frames if not f.excluded]
    order = live
    order_raw = data.get("order")
    if isinstance(order_raw, list):
        # 付箋が並びを持っているときは、その並びに従う(frame_id の大小に頼らない)。
        # 無いコマ・除外済みのコマ・重複は落とす。
        liveset = set(live)
        picked, seen_ids = [], set()
        for i in order_raw:
            i = _int(i)
            if i is not None and i in liveset and i not in seen_ids:
                seen_ids.add(i)
                picked.append(i)
        order = picked
    fifo = _parse_fifo(data.get("fifo"))
    updated = data.get("updated_at")
    return Manifest(
        session_id=str(data.get("session_id") or ""),
        stem=str(data.get("stem") or ""),
        pipe=str(data.get("pipe") or ""),
        closed=bool(data.get("closed")),
        updated_at=float(updated) if isinstance(updated, (int, float)) and not isinstance(updated, bool) else 0.0,
        frames=frames,
        order=order,
        fifo=fifo,
    )


def _parse_fifo(raw):
    """マニフェストの "fifo" 節を検証して dict にする。形が違えば None(付箋がモード中でない扱い)。"""
    if not isinstance(raw, dict):
        return None
    sel_seq = _int(raw.get("sel_seq"), 0)
    if sel_seq < 0:
        sel_seq = 0
    pasted = [i for i in (raw.get("pasted") or []) if _int(i) is not None] if isinstance(raw.get("pasted"), list) else []
    return {
        "active": bool(raw.get("active")),
        "next": _int(raw.get("next")),
        "sel_seq": sel_seq,
        "pasted": pasted,
        "restart_seq": max(0, _int(raw.get("restart_seq"), 0)),
    }


def read_manifest(path) -> "Manifest | None":
    """マニフェストを読む。読めない・壊れている・大きすぎるときは None(例外は投げない)。"""
    try:
        p = Path(path)
        if p.stat().st_size > MANIFEST_MAX_BYTES:
            return None
        with open(p, "r", encoding="utf-8") as f:
            return parse_manifest(json.load(f))
    except (OSError, ValueError, UnicodeDecodeError):
        return None


def is_manifest_path(path, base=None) -> bool:
    """本体の口が受けたパスが、専用フォルダ直下の *.json かどうか。外から叩ける口なので、
    任意のファイルを読ませない(.. や別フォルダ・別拡張子・シンボリックリンク越えを拒む)。"""
    try:
        if not isinstance(path, str) or not path.strip():
            return False
        root = Path(base or manifest_dir()).resolve()
        target = Path(path).resolve()
        return target.suffix.lower() == ".json" and target.parent == root
    except (OSError, ValueError, RuntimeError):
        return False


def find_manifest_for_pipe(pipe_name: str, base=None):
    """待ち受け名に対応するマニフェスト(いちばん新しく更新されたもの)。無ければ None。
    トレイから「いちばん新しい付箋」で始めるときに使う。"""
    root = Path(base or manifest_dir())
    suffix = pipe_suffix(pipe_name)
    if not suffix:
        return None
    try:
        candidates = [p for p in root.glob(f"*.{suffix}.json") if p.is_file()]
    except OSError:
        return None
    if not candidates:
        return None
    try:
        return max(candidates, key=lambda p: p.stat().st_mtime)
    except OSError:
        return None


def cleanup_old_manifests(base=None, keep_days=7, now=None) -> int:
    """updated_at が keep_days より古いマニフェストを消す(索引だけなので、消しても画像は失われない)。
    消した件数を返す。読めないファイルは更新時刻で判断する。例外は投げない。"""
    root = Path(base or manifest_dir())
    now = time.time() if now is None else float(now)
    cutoff = now - float(keep_days) * 86400.0
    removed = 0
    try:
        files = list(root.glob("*.json"))
    except OSError:
        return 0
    for p in files:
        try:
            manifest = read_manifest(p)
            stamp = manifest.updated_at if manifest is not None and manifest.updated_at else p.stat().st_mtime
            if stamp < cutoff:
                p.unlink()
                removed += 1
        except OSError:
            continue
    return removed


def stem_time_label(stem: str) -> str:
    """rapture_20261219_101500 → "10:15:00"(チップで対象の付箋を見分ける目印)。読めなければ空。"""
    m = re.search(r"_(\d{2})(\d{2})(\d{2})$", str(stem or ""))
    return f"{m.group(1)}:{m.group(2)}:{m.group(3)}" if m else ""


# ---------------------------------------------------------------
# 貼る対象の決め方(付箋の表示が正本。本体は独自の位置を持たない)
# ---------------------------------------------------------------
def next_after(order, last_id, frames=()):
    """貼る順 order(frame_id のリスト)の中で、last_id の次のコマ id。無ければ None。

    last_id が None(まだ何も貼っていない)なら先頭。last_id が order に無い(除外された)ときは、
    frames(撮った順の FrameInfo)の上での位置より後ろにある、order の最初のコマ。
    frame_id の大小は使わない(将来、付箋が order を並べ替えても本体は変えなくてよい)。"""
    order = list(order)
    if not order:
        return None
    if last_id is None:
        return order[0]
    if last_id in order:
        index = order.index(last_id)
        return order[index + 1] if index + 1 < len(order) else None
    pos = {f.frame_id: i for i, f in enumerate(frames)}
    if last_id not in pos:
        return None
    last_pos = pos[last_id]
    for fid in order:
        if pos.get(fid, -1) > last_pos:
            return fid
    return None


class RaptureFifoCursor:
    """本体が持つ「最後に貼ったコマ」と、付箋の選択(マニフェストの fifo.sel_seq)の読み取り。

    **次に貼るコマの決め方**(Ctrl+V のたびにマニフェストを読み直して update する):
      - 付箋の sel_seq が、本体が採用済みの値(sel_seen)より新しければ、付箋が選んだコマ(fifo.next)。
      - そうでなければ「最後に貼ったコマの、並び(order)の次」。まだ何も貼っていなければ fifo.next、
        無ければ並びの先頭。
    付箋の選択は、貼れた(または飛ばした)ときに採用済みにする(送れなかったときは次の Ctrl+V でも
    同じ選択を使う)。has_next / peek はメモリだけで答え、ファイルを触らない。"""

    def __init__(self, frames=(), closed=False, order=None, fifo=None):
        self.frames = []
        self.closed = bool(closed)
        self.order = []
        self.fifo = None
        self.pasted = set()    # 貼ったコマの id(帯の「貼った分の印」)
        self.missing = set()   # 見つからなくて飛ばしたコマの id
        self.last_id = None    # 最後に貼った(または飛ばした)コマ
        self.sel_seen = 0      # 採用済みの付箋の sel_seq
        self.restart_seen = 0  # 採用済みの付箋の restart_seq(「先頭からもう一度」)
        self.rewound = False   # 先頭へ戻された直後(fifo.next ではなく先頭から)
        self._sel = None       # (sel_seq, next) まだ貼って確定していない付箋の選択
        self.update(frames, closed, order, fifo)

    # --- 一覧 ---
    def active(self) -> list:
        return [f for f in self.frames if not f.excluded]

    def update(self, frames, closed=None, order=None, fifo=None) -> None:
        """マニフェストを読み直した結果を反映する。貼った印・最後に貼ったコマは保つ(除外されたコマの印は消える)。"""
        self.frames = list(frames)
        if closed is not None:
            self.closed = bool(closed)
        live = [f.frame_id for f in self.frames if not f.excluded]
        self.order = list(order) if order is not None else live
        self.fifo = fifo if isinstance(fifo, dict) else None
        if self.fifo is not None and self.fifo.get("restart_seq", 0) > self.restart_seen:
            # 付箋が「先頭からもう一度」を選んだ: 貼った印・最後に貼ったコマを消す(next は付箋の選択=先頭)。
            self.restart_seen = self.fifo["restart_seq"]
            self.pasted.clear()
            self.missing.clear()
            self.last_id = None
            self.rewound = False
        liveset = set(live)
        self.pasted &= liveset
        self.missing &= liveset
        if self.fifo is not None and self.fifo.get("sel_seq", 0) > self.sel_seen:
            self._sel = (self.fifo["sel_seq"], self.fifo.get("next"))
        else:
            self._sel = None

    # --- 参照 ---
    def source(self) -> str:
        """次の決め方の理由: "sel"=付箋の選択 / "local"=最後に貼ったコマの並びの次 / "start"=まだ何も貼っていない開始位置。"""
        if self._sel is not None and (self._sel[1] is None or self._sel[1] in self.order):
            return "sel"
        return "start" if self.last_id is None else "local"

    def next_id(self):
        if self._sel is not None:
            nid = self._sel[1]
            if nid is None:
                return None            # 付箋が「次なし」を選んだ(最後のコマの除外など)
            if nid in self.order:
                return nid
        if self.last_id is None:
            if not self.rewound and self.fifo is not None and self.fifo.get("active"):
                nid = self.fifo.get("next")
                return nid if nid in self.order else None
            return self.order[0] if self.order else None
        return next_after(self.order, self.last_id, self.frames)

    def peek(self):
        """次に貼るコマ。無ければ None。"""
        nid = self.next_id()
        if nid is None:
            return None
        return next((f for f in self.frames if f.frame_id == nid and not f.excluded), None)

    def has_next(self) -> bool:
        return self.peek() is not None

    @property
    def sel_known(self) -> int:
        """付箋の sel_seq のうち、本体が読んだ最新の値(通知の based_on_sel_seq)。"""
        return max(self.sel_seen, self._sel[0] if self._sel is not None else 0)

    @property
    def total(self) -> int:
        return len(self.order)

    @property
    def pasted_count(self) -> int:
        return len(self.pasted)

    def position(self) -> int:
        """次のコマの並びの中の位置(1始まり)。次が無ければ 0。"""
        nid = self.next_id()
        return self.order.index(nid) + 1 if nid is not None and nid in self.order else 0

    @property
    def remaining(self) -> int:
        pos = self.position()
        return self.total - pos + 1 if pos else 0

    @property
    def done(self) -> bool:
        """1枚以上あって、残りが無い。"""
        return self.total > 0 and self.remaining == 0

    def should_finish(self, auto_finish: bool) -> bool:
        """付箋が閉じていて全部貼り終えたときだけ終える(付箋が開いている間は終えない。撮れば続くため)。"""
        return bool(auto_finish) and self.closed and self.done

    # --- 操作 ---
    def _commit_sel(self, upto=None) -> None:
        """付箋の選択を採用済みにする。upto があれば、その sel_seq まで(貼っている間にもっと新しい選択が
        読まれていたら、それは次の Ctrl+V のために残す)。"""
        if self._sel is None:
            if upto is not None:
                self.sel_seen = max(self.sel_seen, upto)
            return
        limit = self._sel[0] if upto is None else upto
        self.sel_seen = max(self.sel_seen, limit)
        if self._sel[0] <= limit:
            self._sel = None

    def mark_pasted(self, frame, sel_upto=None) -> None:
        self.pasted.add(frame.frame_id)
        self.missing.discard(frame.frame_id)
        self.last_id = frame.frame_id
        self.rewound = False
        self._commit_sel(sel_upto)

    def mark_missing(self, frame, sel_upto=None) -> None:
        """ファイルが見つからないコマを飛ばす(貼った印は付けない)。"""
        self.missing.add(frame.frame_id)
        self.last_id = frame.frame_id
        self.rewound = False
        self._commit_sel(sel_upto)

    def skip(self) -> bool:
        """貼らずに1つ飛ばす(トレイ・ホットキーから。段階 C で付箋への依頼に置き換わる)。飛ばせたら True。"""
        frame = self.peek()
        if frame is None:
            return False
        self.last_id = frame.frame_id
        self.rewound = False
        self._commit_sel()
        return True

    def rewind(self) -> None:
        """先頭へ戻す(貼った印も消す)。"""
        self.last_id = None
        self.rewound = True
        self.pasted.clear()
        self.missing.clear()
        self._commit_sel()

    def start_at(self, frame_id) -> bool:
        """古い付箋(マニフェストに fifo 節が無い)から「このコマから」と言われたとき用。
        有効なコマでなければ False。"""
        if frame_id not in self.order:
            return False
        index = self.order.index(frame_id)
        self.last_id = self.order[index - 1] if index > 0 else None
        self.rewound = True   # last が無いときは並びの先頭 = 指定のコマ(index==0 のとき)
        if index > 0:
            self.rewound = False
        return True

    # --- 表示 ---
    def progress_payload(self, session_id: str, skipped=()) -> dict:
        """付箋へ送る「貼った」通知(§2.4)。next は本体が手元の計算で「次に貼るつもりのコマ」。
        based_on_sel_seq: この next を決めたとき本体が読んでいた付箋の sel_seq。付箋の sel_seq が
        同じときだけ、付箋は表示を next へ進める(貼っている間に選び直されたら動かさない)。"""
        nxt = self.peek()
        return {
            "session_id": session_id,
            "mode": True,
            "last": self.last_id,
            "pasted": sorted(self.pasted),
            "skipped": [int(i) for i in skipped],
            "next": nxt.frame_id if nxt is not None else None,
            "based_on_sel_seq": self.sel_known,
        }

    def status_text(self, target_label: str = "") -> str:
        tag = f"　[{target_label}]" if target_label else ""
        if self.total == 0:
            return f"Rapture{tag}　まだ1枚もありません　撮ると積まれます"
        head = f"Rapture{tag}　{self.pasted_count}/{self.total} 貼付け済"
        nxt = self.peek()
        if nxt is None:
            if self.closed:
                return f"{head}　全部貼付け済"
            return f"{head}　次の1枚を撮ると続けて貼れます"
        return f"{head}　次は {_circled(self.position())} -{nxt.number:03d}"


_CIRCLED = "①②③④⑤⑥⑦⑧⑨⑩⑪⑫⑬⑭⑮⑯⑰⑱⑲⑳"


def _circled(n: int) -> str:
    """1〜20 は ①〜⑳。それ以上は (21) の形(clipboard_history.circled と同じ見た目)。"""
    return _CIRCLED[n - 1] if 1 <= n <= len(_CIRCLED) else f"({n})"


circled = _circled
