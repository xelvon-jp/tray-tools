# rapture_ext.py
# Rapture 連番キャプチャの「第4段階(拡張)」と「スマホへ送る(QR)」の、画面に依存しない部分。
# このモジュールは PySide6 を import しない(自動テストの対象にするため)。
#   - load_config / read_ext_config … settings.json の rapture_ext 節の読み出し(型違いは既定へ)
#   - phone_enabled                 … 付箋の「スマホへ送る(QR)」を出してよいか(環境1のときだけ)
#   - plan_compaction / apply_renames … 「連番を詰める」の計画と、衝突しない2段階リネーム(失敗時は戻す)
#   - replace_file_atomic / write_bytes_atomic … 「この1枚を撮り直す(差し替え)」のファイル置き換え
#   - write_phone_png / sweep_old_files … スマホへ送る絵の一時PNG(%TEMP% 下の専用フォルダ)
#
# 仕様は docs/specs/rapture_sequence_spec.md の第4段階(U4: 連番を詰める。§5.2: この1枚を撮り直す)。
import json
import os
import re
import secrets
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

# 設定 rapture_ext 節の既定値。settings.py の DEFAULT_SETTINGS["rapture_ext"] と同じ値(テストで一致を見張る)。
DEFAULT_CONFIG = {
    "compact_confirm": True,
    "phone_send": True,
}


def load_config(settings) -> dict:
    """rapture_ext 節(dict)から検証済みの設定を作る。型の違う値は黙って既定へ戻す。"""
    raw = settings if isinstance(settings, dict) else {}
    cfg = dict(DEFAULT_CONFIG)
    for key in cfg:
        if isinstance(raw.get(key), bool):
            cfg[key] = raw[key]
    return cfg


def _read_settings_json(settings_path):
    """settings.json を読むだけ(settings.load_settings は無い設定ファイルを作ったり、壊れたものを
    退避したりするので、付箋のメニューを開くたびには呼ばない)。読めなければ {}。"""
    if not settings_path:
        return {}
    try:
        with open(str(settings_path), "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def read_ext_config(settings_path) -> dict:
    return load_config(_read_settings_json(settings_path).get("rapture_ext"))


def phone_enabled(settings_path, cfg=None) -> bool:
    """「スマホへ送る(QR)」を出してよいか。あっふの C→S と同じく environment == 1 の PC だけ
    (setup.py の環境選択が settings.json に書く。既定は無効)。さらに rapture_ext.phone_send を
    false にすると、環境1でも付箋のメニューには出さない。"""
    data = _read_settings_json(settings_path)
    cfg = cfg or load_config(data.get("rapture_ext"))
    env = data.get("environment")
    # bool は int のサブクラスで True == 1 になるので、先に弾く。
    return (isinstance(env, int) and not isinstance(env, bool) and env == 1
            and bool(cfg.get("phone_send", True)))


# ---------------------------------------------------------------
# 連番を詰める
# ---------------------------------------------------------------
# stem-001.png / stem-004_2.png(同名を避けて _2 へ逃げたもの)
_NAME_RE = re.compile(r"^(?P<stem>.+)-(?P<num>\d{3,})(?P<dup>_\d+)?(?P<ext>\.[^.]+)$")


@dataclass
class Move:
    frame_id: int
    old_path: str
    new_path: str
    old_number: int
    new_number: int


@dataclass
class CompactPlan:
    ok: bool = True
    reason: str = ""
    moves: list = field(default_factory=list)   # 動かすコマだけ(番号が変わらないコマは入れない)
    count: int = 0                               # 有効なコマの数


def _norm(path) -> str:
    return os.path.normcase(os.path.abspath(str(path)))


def plan_compaction(frames, exists=os.path.exists) -> CompactPlan:
    """有効なコマ(撮った順)を 1..N に付け直す計画。frames は frame_id / number / path を持つもの。

    安全側に倒す:
      - 名前が「<stem>-<番号>.<拡張子>」の形で、番号が Frame.number と一致するコマだけを扱う。
        食い違うコマが1つでもあれば、何も動かさない計画(ok=False)にする。
      - 動かすファイルが見つからないとき・付け替え先に「動かすファイル以外の」同名が既にあるとき
        (除外してファイルが残っている、別の付箋の連番など)も、何も動かさない。
      - 番号が撮った順に増えていないときも動かさない(並びを変えない)。"""
    frames = list(frames)
    plan = CompactPlan(count=len(frames))
    last_number = 0
    sources = set()
    for frame in frames:
        if frame.number <= last_number:
            plan.ok, plan.reason = False, "コマの番号が撮った順に並んでいないため詰められません"
            return plan
        last_number = frame.number
    parsed = []
    for frame in frames:
        match = _NAME_RE.match(Path(str(frame.path)).name)
        if match is None or int(match.group("num")) != frame.number:
            plan.ok = False
            plan.reason = f"{Path(str(frame.path)).name} の名前が連番の形と合わないため詰められません"
            return plan
        parsed.append(match)
    for new_number, (frame, match) in enumerate(zip(frames, parsed), start=1):
        if new_number == frame.number:
            continue
        if not exists(str(frame.path)):
            plan.ok = False
            plan.reason = f"{Path(str(frame.path)).name} が見つからないため詰められません"
            return plan
        width = max(3, len(match.group("num")))
        new_name = f"{match.group('stem')}-{new_number:0{width}d}{match.group('ext')}"
        new_path = str(Path(str(frame.path)).with_name(new_name))
        plan.moves.append(Move(frame.frame_id, str(frame.path), new_path, frame.number, new_number))
        sources.add(_norm(frame.path))
    for move in plan.moves:
        if exists(move.new_path) and _norm(move.new_path) not in sources:
            plan.ok = False
            plan.reason = (f"{Path(move.new_path).name} という別のファイルが既にあるため詰められません"
                           "(除外してファイルを残しているときなど)")
            plan.moves = []
            return plan
    return plan


def summarize_plan(plan: CompactPlan, limit: int = 6) -> str:
    """確認ダイアログ用の短い説明(動かす先頭 limit 件を「旧 → 新」で並べる)。"""
    lines = [f"{len(plan.moves)}個のファイル名を付け直します(全{plan.count}枚)。"]
    for move in plan.moves[:limit]:
        lines.append(f"  {Path(move.old_path).name}  →  {Path(move.new_path).name}")
    if len(plan.moves) > limit:
        lines.append(f"  …ほか {len(plan.moves) - limit} 個")
    lines.append("")
    lines.append("すでに貼った絵・他のアプリで開いている絵とは対応が変わります。")
    lines.append("付箋が開いている間は Ctrl+Z で元の名前へ戻せます。")
    return "\n".join(lines)


@dataclass
class RenameResult:
    ok: bool
    error: str = ""
    stranded: list = field(default_factory=list)   # 戻しきれず一時名で残ったもの [(いまの名前, 本来の名前)]


def apply_renames(pairs, token=None, rename=os.rename, exists=os.path.exists) -> RenameResult:
    """[(src, dst)] を、名前がぶつからないよう2段階で付け替える。

    1段階目: すべての src を一時名へ。2段階目: 一時名を dst へ。これなら 4→3, 5→4 のように
    「付け替え先が別のコマの今の名前」でも途中で上書きしない(os.rename は Windows では
    既存の名前へは失敗するので、取り違えた上書きも起きない)。どこかで失敗したら、済んだ分を
    すべて元の名前へ戻す(ロールバック)。戻せなかったものは stranded に入れて返す。"""
    pairs = [(str(s), str(d)) for s, d in pairs]
    token = token or secrets.token_hex(4)
    sources = {_norm(s) for s, _ in pairs}
    dests = [_norm(d) for _, d in pairs]
    if len(set(dests)) != len(dests):
        return RenameResult(False, "付け替え先の名前が重なっています")
    for src, dst in pairs:
        if not exists(src):
            return RenameResult(False, f"{Path(src).name} が見つかりません")
        if exists(dst) and _norm(dst) not in sources:
            return RenameResult(False, f"{Path(dst).name} という別のファイルが既にあります")
    done1 = []   # (src, tmp, dst)
    try:
        for index, (src, dst) in enumerate(pairs):
            tmp = f"{src}.rcmp{token}_{index}"
            rename(src, tmp)
            done1.append((src, tmp, dst))
    except OSError as e:
        stranded = []
        for src, tmp, _dst in reversed(done1):
            try:
                rename(tmp, src)
            except OSError:
                stranded.append((tmp, src))
        return RenameResult(False, str(e), stranded)
    done2 = []
    try:
        for src, tmp, dst in done1:
            if exists(dst):
                raise FileExistsError(f"{Path(dst).name} が既にあります")
            rename(tmp, dst)
            done2.append((src, tmp, dst))
    except OSError as e:
        stranded = []
        for src, _tmp, dst in reversed(done2):
            try:
                rename(dst, src)
            except OSError:
                stranded.append((dst, src))
        for src, tmp, _dst in done1[len(done2):]:
            try:
                rename(tmp, src)
            except OSError:
                stranded.append((tmp, src))
        return RenameResult(False, str(e), stranded)
    return RenameResult(True)


# ---------------------------------------------------------------
# この1枚を撮り直す(差し替え)
# ---------------------------------------------------------------
def replace_file_atomic(path, writer):
    """path を、writer(一時ファイルのパス) が書いた中身で置き換える。戻り値は (成功したか, 失敗の説明)。

    同じフォルダの一時ファイルへ書いてから os.replace するので、書けなかったとき・途中で落ちたときに
    元のファイルは無傷のまま残る。writer は書けたら真を返す。"""
    path = Path(str(path))
    tmp = path.with_name(path.name + f".rtmp{secrets.token_hex(3)}")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        if not writer(str(tmp)):
            return False, "画像を書き出せませんでした"
        os.replace(tmp, path)
        return True, ""
    except OSError as e:
        return False, str(e)
    finally:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass


def write_bytes_atomic(path, data: bytes):
    """控えたバイト列で path を置き換える(replace_file_atomic の bytes 版)。"""
    def writer(tmp_path):
        with open(tmp_path, "wb") as f:
            f.write(data)
        return True
    return replace_file_atomic(path, writer)


# ---------------------------------------------------------------
# スマホへ送る(QR)の一時ファイル
# ---------------------------------------------------------------
PHONE_TEMP_NAME = "traytools-rapture-phone"
# 送信の画面は最長15分で閉じる(photometa.phone.AUTO_CLOSE_SECONDS)。取り残しの掃除はそれよりずっと長く。
PHONE_TEMP_MAX_AGE_S = 24 * 3600


def phone_temp_dir() -> Path:
    return Path(tempfile.gettempdir()) / PHONE_TEMP_NAME


def sweep_old_files(directory, max_age_s: float = PHONE_TEMP_MAX_AGE_S, now=None) -> int:
    """directory 直下の古い一時ファイルを消す(付箋が送信中に強制終了されて取り残したもの)。
    消した件数を返す。フォルダが無い・消せないものがあっても例外にしない。"""
    removed = 0
    now = time.time() if now is None else now
    try:
        entries = list(Path(directory).iterdir())
    except OSError:
        return 0
    for entry in entries:
        try:
            if entry.is_file() and now - entry.stat().st_mtime > max_age_s:
                entry.unlink()
                removed += 1
        except OSError:
            pass
    return removed


def write_phone_png(image, directory=None, now=None):
    """送る絵(QImage 相当。save(path, "PNG") を持つもの)を、専用の一時フォルダへ PNG で書く。
    戻り値は書いたパス。書けなければ None。呼び出し側が送信の後に消す。"""
    directory = Path(directory) if directory else phone_temp_dir()
    try:
        directory.mkdir(parents=True, exist_ok=True)
        sweep_old_files(directory, now=now)
        stamp = time.strftime("%Y%m%d_%H%M%S", time.localtime(time.time() if now is None else now))
        path = directory / f"rapture_{stamp}_{secrets.token_hex(2)}.png"
        if not image.save(str(path), "PNG"):
            return None
        return path
    except OSError:
        return None


def remove_quietly(path) -> None:
    try:
        os.remove(str(path))
    except OSError:
        pass
