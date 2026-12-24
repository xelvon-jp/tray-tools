# rapture_session.py
# Rapture 連番キャプチャの「コマ送り帯」と「除外」の、画面に依存しない部分。
#
# 付箋(capture_window.py)が持つ状態と判断のうち、Qt にも Win32 にも触らずに書けるものを
# ここへ切り出してある(自動テストの対象にするため)。このモジュールは PySide6 を import しない。
#   - RaptureSession   … 撮ったコマの一覧(撮った順)・表示中のコマ・次に撮る番号・除外と復元
#   - UndoLog          … 描き込みと除外を1本にまとめた取り消しの履歴
#   - ByteStash        … 除外したファイルのバイト列の控え(上限つき)
#   - LruCache         … 読み直したフル画像の小さな置き場
#   - strip_*/thumb_row_layout … 帯とサムネ列の寸法の計算(論理px)
#   - send_to_trash / restore_bytes … 除外のファイル操作(ごみ箱へ送る・書き戻す)
#   - load_config      … settings.json の rapture 節の読み出し(型・範囲違いは既定へ戻す)
#
# 仕様は docs/specs/rapture_sequence_spec.md(第1段階=帯と見返し、第2段階=除外)。
import os
import sys
import time
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path

# 設定 rapture 節の既定値。settings.py の DEFAULT_SETTINGS["rapture"] と同じ値(テストで一致を見張る)。
DEFAULT_CONFIG = {
    "strip": True,
    "strip_height": 8,
    "thumb_height": 48,
    "exclude_mode": "trash",
    "undo_keep": 20,
    "image_cache": 3,
}

EXCLUDE_MODES = ("trash", "session")

# 描き込みの取り消し先が「まだ保存していない絵(再キャプで撮り直しただけの絵)」であることを示す印。
UNSAVED = 0


def _int_in(value, low, high, default):
    # bool は int のサブクラスなので、True/False が数として通らないよう先に弾く。
    if isinstance(value, bool) or not isinstance(value, int):
        return default
    return value if low <= value <= high else default


def load_config(settings) -> dict:
    """settings.json の rapture 節(dict)から、検証済みの設定を作る。

    型や範囲が違う値は黙って既定へ戻す(手で書き間違えても付箋が動かなくならない)。
    渡すのは rapture 節そのもの。None や dict 以外でも既定を返す。"""
    raw = settings if isinstance(settings, dict) else {}
    cfg = dict(DEFAULT_CONFIG)
    if isinstance(raw.get("strip"), bool):
        cfg["strip"] = raw["strip"]
    cfg["strip_height"] = _int_in(raw.get("strip_height"), 4, 24, cfg["strip_height"])
    cfg["thumb_height"] = _int_in(raw.get("thumb_height"), 24, 160, cfg["thumb_height"])
    if raw.get("exclude_mode") in EXCLUDE_MODES:
        cfg["exclude_mode"] = raw["exclude_mode"]
    cfg["undo_keep"] = _int_in(raw.get("undo_keep"), 0, 200, cfg["undo_keep"])
    cfg["image_cache"] = _int_in(raw.get("image_cache"), 1, 16, cfg["image_cache"])
    return cfg


# ---------------------------------------------------------------
# セッション
# ---------------------------------------------------------------
@dataclass
class Frame:
    frame_id: int          # セッション内で一意(撮った順に 1, 2, 3...)
    number: int            # ファイル名の連番(-001 の 1)。除外しても再利用しない
    path: str              # 実際に保存したパス(save_image の戻り値。_2 で逃げた名前もそのまま)
    captured_at: float
    width: int             # 画素
    height: int
    dpr: float = 1.0
    excluded: bool = False
    missing: bool = False  # ファイルが読めなかった印(表示用。セッションからは外さない)


class RaptureSession:
    """付箋1枚ぶんの連番セッション。コマは撮った順に並び、除外したものも残す(excluded=True)。"""

    def __init__(self, stem: str = "", next_number: int = 1):
        self.stem = stem
        self.frames = []
        self.current_id = None
        self.next_number = max(1, int(next_number))
        self._next_id = 1

    # --- 追加・参照 ---
    def add(self, path, number=None, width=0, height=0, dpr=1.0, now=None) -> Frame:
        """撮ったコマを足し、表示中のコマにする。番号は省略すると next_number。"""
        if number is None:
            number = self.next_number
        frame = Frame(
            frame_id=self._next_id,
            number=int(number),
            path=str(path),
            captured_at=time.time() if now is None else float(now),
            width=int(width),
            height=int(height),
            dpr=float(dpr or 1.0),
        )
        self._next_id += 1
        self.frames.append(frame)
        # 番号は「使った最大 + 1」。除外しても戻らない(再利用すると、ごみ箱に同名が溜まる・
        # 取り消しで書き戻す先が埋まる、の両方の元になる)。
        self.next_number = max(self.next_number, frame.number + 1)
        self.current_id = frame.frame_id
        return frame

    def get(self, frame_id):
        for frame in self.frames:
            if frame.frame_id == frame_id:
                return frame
        return None

    def active(self) -> list:
        return [f for f in self.frames if not f.excluded]

    def current(self):
        return self.get(self.current_id) if self.current_id is not None else None

    def latest(self):
        """いちばん新しい有効なコマ(「変化なし」の比較相手)。"""
        active = self.active()
        return active[-1] if active else None

    def first(self):
        active = self.active()
        return active[0] if active else None

    def index_of(self, frame_id) -> int:
        """有効なコマの中での位置(0始まり)。除外済み・無いコマは -1。"""
        for i, frame in enumerate(self.active()):
            if frame.frame_id == frame_id:
                return i
        return -1

    def position(self, frame_id=None):
        """バッジ用の (位置1始まり, 有効なコマ数)。表示中のコマが有効でなければ位置は 0。"""
        active = self.active()
        fid = self.current_id if frame_id is None else frame_id
        return self.index_of(fid) + 1, len(active)

    def set_current(self, frame_id) -> bool:
        frame = self.get(frame_id)
        if frame is None or frame.excluded:
            return False
        self.current_id = frame_id
        return True

    def step(self, delta: int, from_id=None):
        """表示中(または from_id)から delta コマ動いた先のコマ。端では止まる(回り込まない)。
        動けない(端・有効なコマが無い)ときは None。current_id は変えない。"""
        active = self.active()
        if not active:
            return None
        fid = self.current_id if from_id is None else from_id
        index = self.index_of(fid)
        if index < 0:
            return None
        target = index + delta
        if target < 0 or target >= len(active) or target == index:
            return None
        return active[target]

    # --- 除外・復元 ---
    def exclude(self, frame_id):
        """コマを除外する。戻り値は除外後に表示すべきコマ(表示中のコマを除外したなら次→無ければ前、
        別のコマを除外したなら表示中のまま)。最後の1枚・無いコマ・除外済みは None(何も変えない)。"""
        frame = self.get(frame_id)
        if frame is None or frame.excluded:
            return None
        active = self.active()
        if len(active) <= 1:
            return None
        index = self.index_of(frame_id)
        frame.excluded = True
        if self.current_id == frame_id:
            remaining = self.active()
            # 除外前の位置に入ってきたもの = 次のコマ。末尾だったなら前のコマ。
            nxt = remaining[min(index, len(remaining) - 1)]
            self.current_id = nxt.frame_id
        return self.current()

    def restore(self, frame_id, path=None):
        """除外を戻す。元の位置(撮った順)に戻る。path を渡すと保存先の名前を直す。"""
        frame = self.get(frame_id)
        if frame is None:
            return None
        frame.excluded = False
        frame.missing = False
        if path is not None:
            frame.path = str(path)
        return frame


# ---------------------------------------------------------------
# 取り消しの履歴・控え・キャッシュ
# ---------------------------------------------------------------
class UndoLog:
    """描き込みと除外を1本にまとめた取り消しの履歴(新しいものが末尾)。
    積むのは ("annotation", frame_id|UNSAVED) と ("exclude", frame_id) の2種類。"""

    def __init__(self):
        self._items = []

    def __len__(self):
        return len(self._items)

    def push(self, kind: str, target) -> None:
        self._items.append((kind, target))

    def pop(self):
        return self._items.pop() if self._items else None

    def peek(self):
        return self._items[-1] if self._items else None

    def discard_if(self, predicate) -> None:
        self._items = [item for item in self._items if not predicate(item)]

    def clear(self) -> None:
        self._items = []


class ByteStash:
    """除外したファイルのバイト列の控え。直近 limit 件だけ持ち、超えた古いものから捨てる
    (捨てたものは「付箋の中では戻せない」。ごみ箱からは戻せる)。"""

    def __init__(self, limit: int):
        self.limit = max(0, int(limit))
        self._data = OrderedDict()

    def __contains__(self, key):
        return key in self._data

    def __len__(self):
        return len(self._data)

    def put(self, key, data: bytes) -> None:
        if self.limit <= 0:
            return
        self._data.pop(key, None)
        self._data[key] = data
        while len(self._data) > self.limit:
            self._data.popitem(last=False)

    def take(self, key):
        return self._data.pop(key, None)

    def clear(self) -> None:
        self._data.clear()


class LruCache:
    """フル画像を読み直さずに済ませるための小さな置き場(最近使った limit 件)。"""

    def __init__(self, limit: int):
        self.limit = max(1, int(limit))
        self._data = OrderedDict()

    def __contains__(self, key):
        return key in self._data

    def __len__(self):
        return len(self._data)

    def get(self, key):
        if key not in self._data:
            return None
        self._data.move_to_end(key)
        return self._data[key]

    def put(self, key, value) -> None:
        self._data.pop(key, None)
        self._data[key] = value
        while len(self._data) > self.limit:
            self._data.popitem(last=False)

    def discard(self, key) -> None:
        self._data.pop(key, None)

    def clear(self) -> None:
        self._data.clear()


# ---------------------------------------------------------------
# 帯・サムネ列の寸法(論理px。描画と当たり判定の両方がここを使う)
# ---------------------------------------------------------------
def strip_segments(width: int, count: int, gap: int = 1) -> list:
    """帯を count コマに分けた区切り [(x0, x1, 先頭のコマ, 末尾のコマ)](x1 は含まない)。

    コマが十分少なければ1コマ=1区切り(区切りの間に gap の隙間)。多くて1コマが3px 未満に
    なるときは、隙間をやめて1pxの縦線ごとに複数コマを束ねる(数百枚でも帯の長さは変わらない)。"""
    if width <= 0 or count <= 0:
        return []
    if width >= count * 3:
        segments = []
        for i in range(count):
            x0 = i * width // count
            x1 = (i + 1) * width // count - gap
            segments.append((x0, max(x1, x0 + 1), i, i))
        return segments
    return [(x, x + 1, x * count // width, ((x + 1) * count - 1) // width) for x in range(width)]


def strip_cell_index(x: float, width: int, count: int) -> int:
    """帯の x(論理px)が指すコマ(0始まり)。範囲外は端のコマに寄せる。"""
    if width <= 0 or count <= 0:
        return 0
    return max(0, min(count - 1, int(x * count / width)))


def thumb_row_layout(widths: list, center: int, view_width: int, gap: int = 4, margin: int = 4):
    """サムネ列の並べ方。center のコマを中心に、窓の幅に入るだけ左右へ広げる。

    widths は各コマのサムネの幅(論理px)。戻り値は ([(コマ, x0, x1)], 左に隠れた枚数, 右に隠れた枚数)。
    中心のコマ1枚で幅を超えるときも、その1枚は出す(はみ出す)。"""
    count = len(widths)
    if count == 0:
        return [], 0, 0
    center = max(0, min(count - 1, center))
    available = max(0, view_width - margin * 2)
    left = right = center
    used = widths[center]
    while True:
        grown = False
        if left > 0 and used + gap + widths[left - 1] <= available:
            left -= 1
            used += gap + widths[left]
            grown = True
        if right < count - 1 and used + gap + widths[right + 1] <= available:
            right += 1
            used += gap + widths[right]
            grown = True
        if not grown:
            break
    x = (view_width - used) // 2
    items = []
    for i in range(left, right + 1):
        items.append((i, x, x + widths[i]))
        x += widths[i] + gap
    return items, left, count - 1 - right


def hit_thumb(items: list, x: float):
    """thumb_row_layout の items のうち x(論理px)が乗っているコマ。隙間・外は None。"""
    for index, x0, x1 in items:
        if x0 <= x < x1:
            return index
    return None


# ---------------------------------------------------------------
# ファイル操作(除外・取り消し)
# ---------------------------------------------------------------
def send_to_trash(path) -> tuple:
    """ファイルをごみ箱へ送る。戻り値は (成功したか, 失敗の説明)。例外は投げない。

    filer_shell(SHFileOperationW + FOF_ALLOWUNDO。COM は使わない)を、使うときまで import しない
    (付箋の起動を重くしない)。ごみ箱が使えない場所では Windows が完全削除へ切り替える前に
    警告を出す(FOF_WANTNUKEWARNING)ので、断られたら失敗として返す。"""
    try:
        if sys.platform == "darwin":
            import filer_shell_mac as filer_shell
        else:
            import filer_shell
        result, aborted = filer_shell.delete_files(
            [str(path)],
            extra_flags=filer_shell.FOF_SILENT | filer_shell.FOF_NOERRORUI,
        )
    except Exception as e:  # noqa: BLE001  付箋プロセスのスロットから投げ切らない
        return False, str(e)
    if aborted:
        return False, "中断されました"
    if result != 0:
        return False, f"ごみ箱へ送れませんでした(コード {result})"
    if os.path.exists(str(path)):
        return False, "ファイルが残っています"
    return True, ""


def read_file_bytes(path) -> bytes:
    """ファイルをそのまま読む(再エンコードしないので、戻したときに中身が完全に同じ)。"""
    with open(str(path), "rb") as f:
        return f.read()


def unique_path(path) -> Path:
    """path が空いていればそのまま、埋まっていれば stem_2.ext, stem_3.ext... の最初の空き
    (capture_grab._unique_path と同じ命名。付箋プロセスの外のテストでも使えるようここに持つ)。"""
    path = Path(path)
    if not path.exists():
        return path
    n = 2
    while True:
        candidate = path.with_name(f"{path.stem}_{n}{path.suffix}")
        if not candidate.exists():
            return candidate
        n += 1


def restore_bytes(path, data: bytes) -> Path:
    """控えたバイト列を path へ書き戻す。埋まっていれば逃がした名前で書き、実際のパスを返す。
    書けなければ OSError。半端なファイルを残さないよう、一時ファイルへ書いてから置き換える。"""
    target = unique_path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + ".tmp")
    try:
        with open(tmp, "wb") as f:
            f.write(data)
        os.replace(tmp, target)
    finally:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass
    return target
