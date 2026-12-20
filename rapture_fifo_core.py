# rapture_fifo_core.py
# Rapture 連番キャプチャの「FIFO 貼り付け」(撮った順に Ctrl+V で1枚ずつ貼る)の、
# 画面にもキー入力にも依存しない部分。付箋(capture_window)と本体(rapture_fifo)の両方から使う。
# このモジュールは PySide6 を import しない(自動テストの対象にするため)。
#
#   load_config        … settings.json の "rapture_fifo" 節の読み出し(型・範囲違いは既定へ戻す)
#   マニフェスト       … 付箋が書き(唯一の書き手)、本体が読むだけの一覧ファイル
#                         %LOCALAPPDATA%\traytools\rapture_sessions\<セッションID>.json
#   RaptureFifoCursor  … 「次に貼るコマ」を指す位置。除外・あとから足されたコマ・見つからない
#                         コマに追従する(貼る順は撮った順)
#
# 仕様は docs/specs/rapture_sequence_spec.md の第3段階(§3.3 マニフェスト・§4 Rapture FIFO)。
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
}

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
    return cfg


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


def build_manifest(session, pipe_name, save_folder="", closed=False, now=None) -> dict:
    """RaptureSession(frames を持つもの)からマニフェストの dict を作る。除外したコマも残す(excluded=True)。"""
    return {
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
    }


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
    updated = data.get("updated_at")
    return Manifest(
        session_id=str(data.get("session_id") or ""),
        stem=str(data.get("stem") or ""),
        pipe=str(data.get("pipe") or ""),
        closed=bool(data.get("closed")),
        updated_at=float(updated) if isinstance(updated, (int, float)) and not isinstance(updated, bool) else 0.0,
        frames=frames,
    )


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
# 位置(カーソル)
# ---------------------------------------------------------------
class RaptureFifoCursor:
    """「次に貼るコマ」を指す位置。撮った順(frame_id の昇順)に進む。

    位置は frame_id で持つ(pos_id: これ以上のコマが貼る候補)。コマの一覧は貼る途中で
    あとから変わる(撮り足す・除外・除外の取り消し)ので、添字ではなく id で持つと追従できる。
    除外したコマは候補から外れ、除外を取り消して戻ってきたコマは、位置より前なら貼らない
    (既に通り過ぎている)。can_paste に使う has_next はメモリだけで答え、ファイルを触らない
    (キーボードフックのスレッドから呼ばれるため)。"""

    def __init__(self, frames=(), closed=False, start_id=None):
        self.frames = list(frames)
        self.closed = bool(closed)
        self.pos_id = 0 if start_id is None else int(start_id)
        self.pasted = set()    # 貼ったコマの id(帯の「貼った分の印」)
        self.missing = set()   # 見つからなくて飛ばしたコマの id

    # --- 一覧 ---
    def active(self) -> list:
        return [f for f in self.frames if not f.excluded]

    def update(self, frames, closed=None) -> None:
        """マニフェストを読み直した結果を反映する。位置・貼った印は保つ(除外されたコマの印は消える)。"""
        self.frames = list(frames)
        if closed is not None:
            self.closed = bool(closed)
        live = {f.frame_id for f in self.active()}
        self.pasted &= live
        self.missing &= live

    # --- 参照 ---
    def peek(self):
        """次に貼るコマ。無ければ None。"""
        for frame in self.frames:
            if not frame.excluded and frame.frame_id >= self.pos_id:
                return frame
        return None

    def has_next(self) -> bool:
        return self.peek() is not None

    @property
    def total(self) -> int:
        return len(self.active())

    @property
    def pasted_count(self) -> int:
        return len(self.pasted)

    @property
    def remaining(self) -> int:
        return sum(1 for f in self.active() if f.frame_id >= self.pos_id)

    @property
    def done(self) -> bool:
        """1枚以上あって、残りが無い。"""
        return self.total > 0 and self.remaining == 0

    def should_finish(self, auto_finish: bool) -> bool:
        """付箋が閉じていて全部貼り終えたときだけ終える(付箋が開いている間は終えない。撮れば続くため)。"""
        return bool(auto_finish) and self.closed and self.done

    # --- 操作 ---
    def mark_pasted(self, frame) -> None:
        self.pasted.add(frame.frame_id)
        self.missing.discard(frame.frame_id)
        self.pos_id = frame.frame_id + 1

    def mark_missing(self, frame) -> None:
        """ファイルが見つからないコマを飛ばす(貼った印は付けない)。"""
        self.missing.add(frame.frame_id)
        self.pos_id = frame.frame_id + 1

    def skip(self) -> bool:
        """貼らずに1つ飛ばす。飛ばせたら True。"""
        frame = self.peek()
        if frame is None:
            return False
        self.pos_id = frame.frame_id + 1
        return True

    def rewind(self) -> None:
        """先頭へ戻す(貼った印も消す)。"""
        self.pos_id = 0
        self.pasted.clear()
        self.missing.clear()

    def seek(self, frame_id) -> bool:
        """「次はここから貼る」。有効なコマでなければ False。その位置以降の貼った印は消える。"""
        target = next((f for f in self.active() if f.frame_id == frame_id), None)
        if target is None:
            return False
        self.pos_id = target.frame_id
        self.pasted = {i for i in self.pasted if i < target.frame_id}
        self.missing = {i for i in self.missing if i < target.frame_id}
        return True

    # --- 表示 ---
    def progress_payload(self, session_id: str) -> dict:
        """付箋へ送る「貼った分の印」。"""
        nxt = self.peek()
        return {
            "session_id": session_id,
            "pasted": sorted(self.pasted),
            "next": nxt.frame_id if nxt is not None else None,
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
        return f"{head}　次は {_circled(self.pasted_count + 1)} -{nxt.number:03d}"


_CIRCLED = "①②③④⑤⑥⑦⑧⑨⑩⑪⑫⑬⑭⑮⑯⑰⑱⑲⑳"


def _circled(n: int) -> str:
    """1〜20 は ①〜⑳。それ以上は (21) の形(clipboard_history.circled と同じ見た目)。"""
    return _CIRCLED[n - 1] if 1 <= n <= len(_CIRCLED) else f"({n})"
