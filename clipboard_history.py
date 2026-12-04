# clipboard_history.py
# クリップボード履歴と FIFO キューの「中身」。Qt にも Win32 にも触れない純粋なロジックだけを
# 置く(窓は clipboard_history_window.py、Ctrl+V の横取りと浮かぶ表示は clipboard_fifo.py、
# Qt のクリップボードとの橋渡しは clipboard_capture.py)。tests/test_clipboard_history.py が
# このファイルを直接見る。
#
# 持っているもの
#   - Entry / ClipboardHistory … 新しい順の履歴。重複は先頭へ移動・上限件数・ピン留め・検索
#   - FifoQueue               … FIFO 貼り付けのキュー(積む / 貼る / 巻き戻し / スキップ / リセット)
#   - is_excluded()           … 「履歴に含めない」指定のクリップボード内容を弾く判定
#   - SelfChangeGuard         … 自分でクリップボードに載せた変更を、履歴/FIFO に取り込まない印
#   - 自動保存(テキストのみ)  … %LOCALAPPDATA%\traytools\ 配下。リポジトリの外
import dataclasses
import hashlib
import json
import os
import sys
import time
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

KIND_TEXT = "text"
KIND_IMAGE = "image"

# ---------------------------------------------------------------
# 設定
# ---------------------------------------------------------------
DEFAULT_LIMIT = 200
MAX_LIMIT = 2000
DEFAULT_MAX_TEXT_BYTES = 1024 * 1024  # テキスト1件(UTF-8)の上限 1MB
DEFAULT_MAX_IMAGE_BYTES = 8 * 1024 * 1024  # 画像1件(PNG化した元データ)の上限
DEFAULT_MAX_TOTAL_IMAGE_BYTES = 64 * 1024 * 1024  # 履歴全体の画像データの上限
DEFAULT_MAX_HTML_BYTES = 1024 * 1024  # 書式つき(HTML)の保持上限。超えたらテキストだけ残す

THEMES = ("auto", "dark", "light")

CONFIG_DEFAULTS = {
    "enabled": True,
    "limit": DEFAULT_LIMIT,
    "max_text_kb": DEFAULT_MAX_TEXT_BYTES // 1024,
    "max_image_mb": DEFAULT_MAX_IMAGE_BYTES // (1024 * 1024),
    "max_total_image_mb": DEFAULT_MAX_TOTAL_IMAGE_BYTES // (1024 * 1024),
    "autosave": False,
    "paste_on_pick": True,
    "fifo_auto_finish": True,
    "theme": "auto",
}


def _int_in(value, default, low, high):
    """整数として読めて範囲内ならその値、そうでなければ既定。bool は整数と見なさない
    (settings.json に true を書き損じても上限 1 件になったりしないように)。"""
    if isinstance(value, bool):
        return default
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return number if low <= number <= high else default


def _bool(value, default):
    return value if isinstance(value, bool) else default


def load_config(app_settings) -> dict:
    """settings.json の clipboard_history 節を、検証済みの辞書にして返す。

    手で編集されうる値なので、型や範囲が違うものは黙って既定に戻す(1つ壊れても
    履歴機能ごと止めない)。"""
    section = (app_settings or {}).get("clipboard_history")
    if not isinstance(section, dict):
        section = {}
    d = CONFIG_DEFAULTS
    theme = section.get("theme")
    return {
        "enabled": _bool(section.get("enabled"), d["enabled"]),
        "limit": _int_in(section.get("limit"), d["limit"], 1, MAX_LIMIT),
        "max_text_bytes": _int_in(section.get("max_text_kb"), d["max_text_kb"], 1, 64 * 1024) * 1024,
        "max_image_bytes": _int_in(section.get("max_image_mb"), d["max_image_mb"], 1, 256) * 1024 * 1024,
        "max_total_image_bytes":
            _int_in(section.get("max_total_image_mb"), d["max_total_image_mb"], 1, 2048) * 1024 * 1024,
        "autosave": _bool(section.get("autosave"), d["autosave"]),
        "paste_on_pick": _bool(section.get("paste_on_pick"), d["paste_on_pick"]),
        "fifo_auto_finish": _bool(section.get("fifo_auto_finish"), d["fifo_auto_finish"]),
        "theme": theme if theme in THEMES else d["theme"],
    }


# ---------------------------------------------------------------
# 「履歴に含めない」指定
# ---------------------------------------------------------------
# パスワードマネージャなどが、コピーした内容に付ける印。これが付いた内容は履歴にも
# FIFO にも絶対に取り込まない。
#   ExcludeClipboardContentFromMonitorProcessing … 存在するだけで除外(値は見ない)
#   CanIncludeInClipboardHistory                 … DWORD が 0 なら Windows のクリップボード履歴から除外
#   CanUploadToCloudClipboard                    … DWORD が 0 ならクラウド同期から除外
FORMAT_EXCLUDE_MONITOR = "ExcludeClipboardContentFromMonitorProcessing"
FORMAT_CAN_INCLUDE_HISTORY = "CanIncludeInClipboardHistory"
FORMAT_CAN_UPLOAD_CLOUD = "CanUploadToCloudClipboard"


def is_excluded(has_format, read_format) -> bool:
    """履歴に取り込んではいけない内容なら True。

    has_format(名前) -> bool  … その名前の形式が載っているか
    read_format(名前) -> bytes | None … その形式のデータ(DWORD は4バイト・リトルエンディアン)

    **判定できなかったときは「除外する」側に倒す**(例外・読めない値)。見落として
    パスワードを履歴に残すより、1回取りこぼすほうがずっと安い。"""
    try:
        if has_format(FORMAT_EXCLUDE_MONITOR):
            return True
        for name in (FORMAT_CAN_INCLUDE_HISTORY, FORMAT_CAN_UPLOAD_CLOUD):
            if not has_format(name):
                continue
            data = read_format(name)
            if not data:
                # 形式はあるのに値が読めない。印が付いている以上、安全側で除外。
                return True
            if int.from_bytes(bytes(data)[:4], "little") == 0:
                return True
        return False
    except Exception as e:  # noqa: BLE001  判定不能 = 除外
        print(f"[tray-tools] クリップボードの除外指定を判定できません(除外します): {e}",
              file=sys.stderr)
        return True


# ---------------------------------------------------------------
# 項目
# ---------------------------------------------------------------
CIRCLED = "①②③④⑤⑥⑦⑧⑨⑩⑪⑫⑬⑭⑮⑯⑰⑱⑲⑳"


def circled(number: int) -> str:
    """1〜20 は ①〜⑳。それ以上は (21) の形。"""
    if 1 <= number <= len(CIRCLED):
        return CIRCLED[number - 1]
    return f"({number})"


def first_line(text: str, width: int = 60) -> str:
    """一覧用の1行表記。先頭の空行を飛ばし、空白類を1つに畳み、長ければ省略する。"""
    for line in str(text).splitlines():
        collapsed = " ".join(line.split())
        if collapsed:
            if len(collapsed) > width:
                return collapsed[: max(1, width - 1)] + "…"
            return collapsed
    return ""


@dataclass
class Entry:
    """履歴の1件。text は kind=text のとき本文、html はリッチテキストの原形(あれば)。
    image は PNG のバイト列、thumb は一覧用の小さい PNG(どちらも kind=image)。"""

    kind: str = KIND_TEXT
    text: str = ""
    html: str = ""
    image: bytes = b""
    thumb: bytes = b""
    width: int = 0
    height: int = 0
    pinned: bool = False
    time: float = 0.0
    id: int = 0

    def signature(self) -> str:
        """重複判定の鍵。テキストは本文だけで見る(同じ文字列が書式の有無で別物に
        ならないように)。画像は PNG のバイト列そのものの指紋。"""
        if self.kind == KIND_IMAGE:
            return "i:" + hashlib.sha1(self.image).hexdigest()
        return "t:" + hashlib.sha1(self.text.encode("utf-8", "surrogatepass")).hexdigest()

    def size_bytes(self) -> int:
        if self.kind == KIND_IMAGE:
            return len(self.image) + len(self.thumb)
        return len(self.text.encode("utf-8", "surrogatepass")) + len(self.html.encode("utf-8", "surrogatepass"))

    def title(self, width: int = 60) -> str:
        if self.kind == KIND_IMAGE:
            return f"画像 {self.width}×{self.height}"
        return first_line(self.text, width) or "(空白のみ)"

    def meta(self) -> str:
        """一覧の右側に出す短い説明(文字数/種別)。"""
        if self.kind == KIND_IMAGE:
            return f"画像 {self.width}×{self.height}"
        count = len(self.text)
        return f"{count}文字" + (" 書式" if self.html else "")


def _normalize_for_search(text: str) -> str:
    return unicodedata.normalize("NFKC", str(text)).casefold()


def matches(entry: Entry, query: str) -> bool:
    """検索語(空白区切り・すべて含む・大文字小文字と全半角を区別しない)。
    画像は「画像」「image」「サイズ」で当たる。"""
    terms = _normalize_for_search(query).split()
    if not terms:
        return True
    if entry.kind == KIND_IMAGE:
        haystack = _normalize_for_search(f"画像 image {entry.width}x{entry.height} {entry.width}×{entry.height}")
    else:
        haystack = _normalize_for_search(entry.text)
    return all(term in haystack for term in terms)


# ---------------------------------------------------------------
# 履歴
# ---------------------------------------------------------------
class ClipboardHistory:
    """新しい順の履歴。_items[0] が最新。

    表示順は「ピン留め(新しい順)→それ以外(新しい順)」。件数の上限はピン留め以外に
    だけ掛かり、ピン留めは押し出されない。"""

    def __init__(self, limit=DEFAULT_LIMIT, max_text_bytes=DEFAULT_MAX_TEXT_BYTES,
                 max_image_bytes=DEFAULT_MAX_IMAGE_BYTES,
                 max_total_image_bytes=DEFAULT_MAX_TOTAL_IMAGE_BYTES, clock=time.time):
        self.limit = max(1, int(limit))
        self.max_text_bytes = int(max_text_bytes)
        self.max_image_bytes = int(max_image_bytes)
        self.max_total_image_bytes = int(max_total_image_bytes)
        self._clock = clock
        self._items = []
        self._next_id = 1

    # ---- 取り込み ----
    def accepts(self, entry: Entry) -> bool:
        """上限に収まるか。空のテキストと、大きすぎる中身は取り込まない。"""
        if entry.kind == KIND_IMAGE:
            return bool(entry.image) and len(entry.image) <= self.max_image_bytes
        if not entry.text.strip():
            return False
        return len(entry.text.encode("utf-8", "surrogatepass")) <= self.max_text_bytes

    def add(self, entry: Entry):
        """取り込んで、履歴に載った項目を返す。取り込まなければ None。

        同じ内容が既にあれば、新しく作らずそれを先頭へ移す(ピン留めは保つ・
        書式つきの原形は新しい側を採る)。"""
        if not self.accepts(entry):
            return None
        if entry.kind == KIND_TEXT and len(entry.html.encode("utf-8", "surrogatepass")) > DEFAULT_MAX_HTML_BYTES:
            entry = dataclasses.replace(entry, html="")
        sig = entry.signature()
        now = self._clock()
        for index, existing in enumerate(self._items):
            if existing.signature() == sig:
                del self._items[index]
                existing.time = now
                if entry.kind == KIND_TEXT:
                    existing.html = entry.html or existing.html
                self._items.insert(0, existing)
                return existing
        stored = dataclasses.replace(entry, id=self._next_id, time=now)
        self._next_id += 1
        self._items.insert(0, stored)
        self._enforce_limits()
        return stored

    def _enforce_limits(self) -> None:
        # 件数: ピン留め以外が limit を超えたら古いものから落とす
        unpinned = [item for item in self._items if not item.pinned]
        excess = len(unpinned) - self.limit
        for item in reversed(unpinned):
            if excess <= 0:
                break
            self._items.remove(item)
            excess -= 1
        # 画像の合計: 超えたら古い(ピン留め以外の)画像から落とす
        total = sum(len(i.image) for i in self._items if i.kind == KIND_IMAGE)
        if total > self.max_total_image_bytes:
            for item in reversed(list(self._items)):
                if total <= self.max_total_image_bytes:
                    break
                if item.kind == KIND_IMAGE and not item.pinned:
                    self._items.remove(item)
                    total -= len(item.image)

    # ---- 参照 ----
    def __len__(self) -> int:
        return len(self._items)

    def get(self, entry_id: int):
        for item in self._items:
            if item.id == entry_id:
                return item
        return None

    def entries(self, query: str = "") -> list:
        """表示順(ピン留め → 新しい順)。query があれば絞り込む。"""
        ordered = ([i for i in self._items if i.pinned]
                   + [i for i in self._items if not i.pinned])
        if query and query.strip():
            ordered = [i for i in ordered if matches(i, query)]
        return ordered

    def newest(self):
        return self._items[0] if self._items else None

    # ---- 変更 ----
    def touch(self, entry_id: int):
        """項目を先頭(最新)へ移す。取り出したものを次に開いたとき上に来るように。"""
        item = self.get(entry_id)
        if item is None:
            return None
        self._items.remove(item)
        item.time = self._clock()
        self._items.insert(0, item)
        return item

    def delete(self, entry_id: int) -> bool:
        item = self.get(entry_id)
        if item is None:
            return False
        self._items.remove(item)
        return True

    def set_pinned(self, entry_id: int, pinned: bool) -> bool:
        item = self.get(entry_id)
        if item is None:
            return False
        item.pinned = bool(pinned)
        return True

    def toggle_pinned(self, entry_id: int):
        """切り替えたあとの状態を返す(項目が無ければ None)。"""
        item = self.get(entry_id)
        if item is None:
            return None
        item.pinned = not item.pinned
        return item.pinned

    def clear(self, keep_pinned: bool = True) -> int:
        """全消去。既定ではピン留めを残す。消した件数を返す。"""
        before = len(self._items)
        self._items = [i for i in self._items if i.pinned] if keep_pinned else []
        return before - len(self._items)

    def set_limit(self, limit: int) -> None:
        self.limit = max(1, int(limit))
        self._enforce_limits()

    # ---- 保存 / 復元(テキストのみ) ----
    def to_json_obj(self) -> dict:
        """保存用。テキストだけ(画像と書式の原形は持たない)。古い順に並べて保存し、
        復元時に1件ずつ add すれば元の新しい順が戻る。"""
        items = [
            {"text": i.text, "pinned": bool(i.pinned), "time": float(i.time)}
            for i in reversed(self._items) if i.kind == KIND_TEXT
        ]
        return {"version": 1, "items": items}

    def load_json_obj(self, obj) -> int:
        """to_json_obj の逆。壊れた要素は黙って飛ばす。取り込んだ件数を返す。"""
        if not isinstance(obj, dict) or not isinstance(obj.get("items"), list):
            return 0
        count = 0
        for raw in obj["items"]:
            if not isinstance(raw, dict) or not isinstance(raw.get("text"), str):
                continue
            stored = self.add(Entry(kind=KIND_TEXT, text=raw["text"]))
            if stored is None:
                continue
            stored.pinned = bool(raw.get("pinned", False))
            try:
                stored.time = float(raw.get("time", stored.time))
            except (TypeError, ValueError):
                pass
            count += 1
        return count


# ---------------------------------------------------------------
# 自動保存
# ---------------------------------------------------------------
STORE_DIR_NAME = "traytools"
STORE_FILE_NAME = "clipboard_history.json"


def default_store_path() -> Path:
    """%LOCALAPPDATA%\\traytools\\clipboard_history.json。リポジトリの外。"""
    base = os.environ.get("LOCALAPPDATA")
    root = Path(base) if base else Path.home() / "AppData" / "Local"
    return root / STORE_DIR_NAME / STORE_FILE_NAME


def save_history(history: ClipboardHistory, path=None) -> bool:
    """テキストの履歴を JSON で保存する(一時ファイル → 置き換え)。成否を返す。"""
    target = Path(path) if path else default_store_path()
    tmp = target.with_name(target.name + ".tmp")
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        with open(tmp, "w", encoding="utf-8", newline="") as fh:
            json.dump(history.to_json_obj(), fh, ensure_ascii=False)
        os.replace(tmp, target)
        return True
    except (OSError, TypeError, ValueError) as e:
        print(f"[tray-tools] クリップボード履歴を保存できません: {e}", file=sys.stderr)
        try:
            tmp.unlink()
        except OSError:
            pass
        return False


def load_history(history: ClipboardHistory, path=None) -> int:
    """保存済みの履歴を読み込む。無い・壊れているときは 0 件で何もしない。"""
    target = Path(path) if path else default_store_path()
    try:
        with open(target, "r", encoding="utf-8") as fh:
            obj = json.load(fh)
    except FileNotFoundError:
        return 0
    except (OSError, ValueError) as e:
        print(f"[tray-tools] クリップボード履歴を読めません: {e}", file=sys.stderr)
        return 0
    return history.load_json_obj(obj)


def remove_store(path=None) -> bool:
    """保存ファイルを消す(自動保存を OFF にしたとき)。無ければ何もしない。"""
    target = Path(path) if path else default_store_path()
    try:
        target.unlink()
        return True
    except FileNotFoundError:
        return False
    except OSError as e:
        print(f"[tray-tools] 履歴の保存ファイルを消せません: {e}", file=sys.stderr)
        return False


# ---------------------------------------------------------------
# 自分の変更を取り込まない印
# ---------------------------------------------------------------
class SelfChangeGuard:
    """自分でクリップボードに載せたことを覚えておき、そのあとに届く dataChanged を
    「自分の変更」と見分ける。

    - 載せた直後のシーケンス番号(GetClipboardSequenceNumber)を覚える。次に外部がコピーすれば
      番号が進むので、番号が一致している間は自分の変更。
    - OLE の遅延処理で番号が余計に進むことがあるため、載せた内容の指紋も短い間だけ覚え、
      その間に届いた同じ内容は自分のものと見なす(外部が全く同じ内容をコピーしたときだけ
      取りこぼすが、履歴では「先頭へ移動」が効くだけなので実害は無い)。"""

    GRACE_SECONDS = 0.8

    def __init__(self, seq_fn, clock=time.monotonic):
        self._seq_fn = seq_fn
        self._clock = clock
        self._seq = None
        self._signature = None
        self._until = 0.0

    def mark(self, signature: str = None) -> None:
        """クリップボードへ載せた直後に呼ぶ。"""
        try:
            self._seq = self._seq_fn()
        except Exception:  # noqa: BLE001
            self._seq = None
        self._signature = signature
        self._until = self._clock() + self.GRACE_SECONDS

    def is_self(self, signature: str = None) -> bool:
        try:
            current = self._seq_fn()
        except Exception:  # noqa: BLE001
            current = None
        if self._seq is not None and current is not None and current == self._seq:
            return True
        if (signature is not None and signature == self._signature
                and self._clock() < self._until):
            return True
        return False


# ---------------------------------------------------------------
# FIFO キュー
# ---------------------------------------------------------------
# 同じ内容が一瞬で2回届く(アプリがクリップボードを二度書く)のを1回に畳む間隔(秒)。
FIFO_DUPLICATE_WINDOW = 0.5


class FifoQueue:
    """FIFO 貼り付けのキュー。

    active の間だけ、コピーしたものが ①②③… と積まれる。貼り付けは先頭(pos)から1つずつ。
    pos は「次に貼るもの」の位置で、貼り終えた件数でもある。積んだ項目は履歴とは別の
    コピーを持つ(履歴から消しても、キューの中身は変わらない)。"""

    def __init__(self, clock=time.monotonic):
        self._clock = clock
        self.active = False
        self.items = []
        self.pos = 0
        self.finished = False
        self._last_push_sig = None
        self._last_push_time = 0.0

    # ---- 開始・終了 ----
    def start(self) -> None:
        """空のキューから始める。"""
        self.active = True
        self.finished = False
        self.items = []
        self.pos = 0
        self._last_push_sig = None

    def stop(self) -> None:
        """終える(キューは残さない)。"""
        self.active = False
        self.items = []
        self.pos = 0
        self._last_push_sig = None

    # ---- 積む ----
    def push(self, entry: Entry):
        """コピーされたものを末尾へ積む。積んだ位置(0始まり)を返す。積まなければ None。"""
        if not self.active:
            return None
        sig = entry.signature()
        now = self._clock()
        if sig == self._last_push_sig and now - self._last_push_time < FIFO_DUPLICATE_WINDOW:
            return None
        self._last_push_sig = sig
        self._last_push_time = now
        self.items.append(dataclasses.replace(entry, pinned=False))
        self.finished = False
        return len(self.items) - 1

    # ---- 状態 ----
    @property
    def total(self) -> int:
        return len(self.items)

    @property
    def pasted(self) -> int:
        return min(self.pos, len(self.items))

    def current(self):
        """次に貼る項目。無ければ None。"""
        if self.active and self.pos < len(self.items):
            return self.items[self.pos]
        return None

    def has_next(self) -> bool:
        return self.current() is not None

    @property
    def done(self) -> bool:
        """積んだものを全部貼り終えた(1件以上積んで、残りが無い)。"""
        return bool(self.items) and self.pos >= len(self.items)

    # ---- 操作 ----
    def mark_pasted(self) -> bool:
        """1つ貼り終えた。進めたら True(貼る項目が無ければ False)。"""
        if self.current() is None:
            return False
        self.pos += 1
        if self.pos >= len(self.items):
            self.finished = True
        return True

    def skip(self) -> bool:
        """貼らずに1つ飛ばす。"""
        return self.mark_pasted()

    def rewind(self) -> None:
        """先頭へ戻す(積んだものは残す)。貼り直したいとき。"""
        self.pos = 0
        self.finished = False

    def reset(self) -> None:
        """キューを空にする(FIFO は続ける)。"""
        self.items = []
        self.pos = 0
        self.finished = False
        self._last_push_sig = None

    def status_text(self, width: int = 30) -> str:
        """浮かぶ表示の1行。"""
        if not self.active:
            return "FIFO　オフ"
        if not self.items:
            return "FIFO　キューは空です　コピーすると積まれます"
        head = f"FIFO　{self.pasted}/{self.total} 貼付け済"
        nxt = self.current()
        if nxt is None:
            return f"{head}　全部貼付け済"
        label = nxt.title(width) if nxt.kind == KIND_TEXT else nxt.title()
        return f"{head}　次は {circled(self.pos + 1)}「{label}」"
