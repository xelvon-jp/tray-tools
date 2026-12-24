# setup_code.py
# セットアップの「合言葉」(数文字の英数字)と、今の状態の調べ方。setup.py と setup_gui.py が使う。
#
# 注文: 環境の数字 + 入れたいものの記号。例 "3CDE" = 環境3 で、OCR・音声入力・Parakeet を入れる。
#       本体は必ず入るので記号は無い。
# 結果: 注文と同じ形。全部うまくいけば注文と同じ文字になり、問題があるものだけ
#       「-記号+理由の数字」が付く。最後に版(コミット日の月日)と Python の版が付く。
#         3CDE-V1224P314      問題なし
#         3CD-E4-V1224P314    Parakeet だけ、会社のネットワークに断られて入らなかった
#       個人名・パス・PC 名は含まないので、そのまま人に見せてよい。
#
# venv を作る前のシステムの Python でも動くよう、標準ライブラリだけで書く。
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import unicodedata
import urllib.request
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent
STATE_PATH = PROJECT_DIR / "setup_state.json"
TRAY_PYTHON = Path.home() / ".venvs" / "tray-tools" / "Scripts" / "python.exe"
VOICE_PYTHON = Path.home() / ".venvs" / "kabeuchi-stt" / "Scripts" / "python.exe"
CREATE_NO_WINDOW = 0x08000000

BASE = "S"          # 本体。注文には書かない(必ず入る)。結果に出るのは問題があるときだけ
ITEMS = {
    "A": ("背景を AI で抜く", "約400 MB"),
    "B": ("抜いた絵を図形にする", "数 MB"),
    "C": ("画像の文字を読む（OCR）", "数 MB"),
    "D": ("音声入力・文字起こし", "約1 GB"),
    "E": ("音声入力を速くする（Parakeet）", "約700 MB"),
    "F": ("サインイン時に自動で起動", ""),
}
ENVIRONMENTS = {
    1: "自分の PC（スマホへの QR 送信あり）",
    2: "QR 送信なし",
    3: "QR 送信なし",
}
# 環境のボタンを押したときに付く印。あとから自由に変えられる。
PRESETS = {1: "ABCDEF", 2: "CDE", 3: "CDE"}

REASONS = {
    "0": "入っているのに動かない",
    "1": "入っていない",
    "2": "認識用のファイルが足りない",
    "3": "インターネットにつながらない",
    "4": "会社のネットワーク（プロキシ）に断られた",
    "5": "証明書のエラー",
    "6": "この Python に合う部品が無い",
    "7": "ファイルが壊れている",
    "8": "書き込めない（使用中、または空き容量不足）",
    "9": "そのほかの失敗",
}

# 認識用のファイル。revision を固定し、大きさと sha256 で中身を確かめる。
_HF = "https://huggingface.co/{repo}/resolve/{revision}/{name}"
MODELS = {
    "D": {
        "folder": "small",
        "repo": "Systran/faster-whisper-small",
        "revision": "536b0662742c02347bc0e980a01041f333bce120",
        "files": {
            "config.json": (2370, "b55496ac7940a7ae47d2c01eab40edfd8701feec1229d9cce3b40014383fb828"),
            "tokenizer.json": (2203239, "fb7b63191e9bb045082c79fd742a3106a12c99513ab30df4a0d47fa6cb6fd0ab"),
            "vocabulary.txt": (459861, "34ce3fe1c5041027b3f8d42912270993f986dbc4bb34cf27f951e34a1e453913"),
            "model.bin": (483546902, "3e305921506d8872816023e4c273e75d2419fb89b24da97b4fe7bce14170d671"),
        },
    },
    "E": {
        "folder": "parakeet-ja",
        "repo": "csukuangfj/sherpa-onnx-nemo-parakeet-tdt_ctc-0.6b-ja-35000-int8",
        "revision": "bef18eb066808c90bd0f5df5be685767b0732de8",
        "files": {
            "tokens.txt": (28557, "732f64c53909f2620c713f4106b487d92e6f54a6915b3cd3d1dbd32f9f4f392a"),
            "model.int8.onnx": (655542604, "3addd00ef5bd1742078389e540b77394e4a508bdf2f4c9ad1b4a76d93e76598e"),
        },
    },
}


# ---------------------------------------------------------------
# 合言葉
# ---------------------------------------------------------------
def parse_order(text) -> tuple:
    """注文 → (環境 or None, "CDE")。小文字・全角・空白は許す。読めなければ ValueError(日本語)。"""
    raw = unicodedata.normalize("NFKC", str(text or "")).upper()
    raw = re.sub(r"\s", "", raw)
    if not raw:
        raise ValueError("合言葉が空です")
    env = None
    if raw[0].isdigit():
        if raw[0] not in "123":
            raise ValueError("先頭の数字は、環境の 1・2・3 のどれかです")
        env, raw = int(raw[0]), raw[1:]
    unknown = sorted(set(raw) - set(ITEMS))
    if unknown:
        raise ValueError(f"使えない文字があります: {' '.join(unknown)}")
    letters = set(raw)
    if "E" in letters:
        letters.add("D")            # Parakeet は音声入力の部品の上で動く
    return env, "".join(sorted(letters))


def make_order(env, letters) -> str:
    return f"{env or ''}{''.join(sorted(letters))}"


def make_result(env, states: dict, version: str = "", python: str = "") -> str:
    """states は {記号: "ok" / 理由の数字}。載っていない記号は「頼んでいない・入っていない」。"""
    good = [k for k in ITEMS if states.get(k) == "ok"]
    bad = [f"-{k}{v}" for k, v in sorted(states.items(), key=lambda kv: (kv[0] != BASE, kv[0]))
           if v != "ok"]
    tail = (f"V{version}" if version else "") + (f"P{python}" if python else "")
    return make_order(env, good) + "".join(bad) + (f"-{tail}" if tail else "")


def read_result(text) -> list:
    """結果の合言葉 → 日本語の行のリスト。読めなければ ValueError。"""
    raw = re.sub(r"\s", "", unicodedata.normalize("NFKC", str(text or "")).upper())
    m = re.fullmatch(r"([123]?)([A-F]*)((?:-[SA-F]\d)*)(?:-(?:V(\d{4}))?(?:P(\d{2,3}))?)?", raw)
    if not raw or not m:
        raise ValueError("結果の合言葉として読めません")
    env, good, bad, version, python = m.groups()
    problems = re.findall(r"-([SA-F])(\d)", bad)
    lines = [f"環境: {env or '未設定'}"]
    if BASE not in [k for k, _ in problems]:
        lines.append("○ 本体")
    lines += [f"○ {ITEMS[k][0]}" for k in good]
    for key, digit in problems:
        name = "本体" if key == BASE else ITEMS[key][0]
        lines.append(f"× {name}: {REASONS[digit]}")
    if version:
        lines.append(f"版: {version[:2]}/{version[2:]}")
    if python:
        lines.append(f"Python: {python[0]}.{python[1:]}")
    return lines


def classify(output: str) -> str:
    """pip などの出力から理由の数字を決める。"""
    text = (output or "").lower()
    rules = (
        # 暗号化のやり取りの途中で切られた。証明書ではなく、プロキシを通さずに出ようとしたときの形
        # (環境2。pip は通るのに huggingface.co だけがこうなり、プロキシの指定で直った。2026-12-24)
        ("4", ("unexpected_eof_while_reading", "eof occurred in violation of protocol")),
        ("5", ("certificate_verify_failed", "sslerror", "ssl: ", "certificate verify")),
        ("4", ("407 proxy", "error 407", "407 client error", "proxyerror", "cannot connect to proxy", "403 forbidden", "error 403",
               "403 client error", "tunnel connection failed")),
        ("3", ("newconnectionerror", "getaddrinfo failed", "connection broken", "timed out",
               "connecttimeout", "readtimeout", "connection refused", "winerror 10",
               "nameresolutionerror", "urlopen error", "remotedisconnected", "connection aborted")),
        ("8", ("winerror 5]", "winerror 32]", "errno 13]", "errno 28]", "winerror 112]",
               "permission denied", "access is denied", "アクセスが拒否")),
        ("6", ("no matching distribution", "requires-python", "failed building wheel",
               "microsoft visual c++")),
    )
    for digit, words in rules:
        if any(w in text for w in words):
            return digit
    return "9"


# ---------------------------------------------------------------
# 今の状態
# ---------------------------------------------------------------
def _read_json(path: Path) -> dict:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def read_settings() -> dict:
    return _read_json(PROJECT_DIR / "settings.json")


def current_environment():
    value = read_settings().get("environment")
    return value if value in (1, 2, 3) else None


def load_state() -> dict:
    """前回の注文と失敗の理由 {"order": "CDE", "failed": {"E": "4"}}。"""
    data = _read_json(STATE_PATH)
    order, failed = data.get("order"), data.get("failed")
    return {"order": order if isinstance(order, str) else "",
            "failed": {k: v for k, v in failed.items() if v in REASONS}
            if isinstance(failed, dict) else {}}


def save_state(order: str, failed: dict) -> None:
    try:
        STATE_PATH.write_text(json.dumps({"order": order, "failed": failed}), encoding="utf-8")
    except OSError:
        pass                        # 次に開いたとき理由が「入っていない」になるだけ


def models_dir() -> Path:
    """音声入力(ptt.py)がモデルを探す場所。kabeuchi_launch.ptt_script と同じ決め方。"""
    kabeuchi = read_settings().get("kabeuchi")
    script = kabeuchi.get("ptt_script") if isinstance(kabeuchi, dict) else None
    if isinstance(script, str) and script.strip():
        base = Path(os.path.expandvars(os.path.expanduser(script.strip()))).parent
    else:
        base = PROJECT_DIR / "kabeuchi_stt"
    value = _read_json(base / "settings.json").get("model_dir")
    return base / (value if isinstance(value, str) and value.strip() else "models")


def model_ready(key: str, root=None) -> bool:
    """モデルが揃っているか(大きさだけ見る。sha256 は入れるときに確かめる)。"""
    spec = MODELS[key]
    root = Path(root) if root else models_dir()

    def complete(folder: Path) -> bool:
        try:
            return all((folder / n).stat().st_size == size for n, (size, _) in spec["files"].items())
        except OSError:
            return False

    if complete(root / spec["folder"]):
        return True
    # コダマや音声入力が自分で取得したもの(Hugging Face のキャッシュの形)
    snaps = root / ("models--" + spec["repo"].replace("/", "--")) / "snapshots"
    try:
        return any((s / "model.bin").exists() for s in snaps.iterdir())
    except OSError:
        return False


# 実際に import して確かめる(入っていても、会社の PC では DLL の読み込みが止められることがある)。
# rembg は import に数十秒かかるので、在るかどうかだけ見て、重い onnxruntime の方を読み込む。
_PROBES = {
    BASE: (["PySide6.QtWidgets", "mss", "keyboard", "PIL", "numpy", "cv2", "pptx"], []),
    "A": (["onnxruntime"], ["rembg"]),
    "B": (["vtracer"], []),
    "C": (["winrt.windows.media.ocr"], []),
    "D": (["faster_whisper", "sounddevice", "PySide6.QtWidgets"], []),
    "E": (["sherpa_onnx"], []),
}
_PROBE_CODE = """
import importlib, importlib.util, json, sys
def has(name):
    try:
        return importlib.util.find_spec(name) is not None
    except Exception:
        return False
out = {}
for key, (load, find) in json.loads(sys.argv[1]).items():
    if not all(has(n) for n in load + find):
        out[key] = "1"
        continue
    try:
        for n in load:
            importlib.import_module(n)
        out[key] = "ok"
    except BaseException:
        out[key] = "0"
print("PROBE" + json.dumps(out))
"""


def _probe(python: Path, keys: str) -> dict:
    if not python.exists():
        return {k: "1" for k in keys}
    wanted = {k: _PROBES[k] for k in keys}
    try:
        done = subprocess.run([str(python), "-c", _PROBE_CODE, json.dumps(wanted)],
                              capture_output=True, timeout=180, creationflags=CREATE_NO_WINDOW)
        line = [x for x in done.stdout.decode("utf-8", "replace").splitlines() if x.startswith("PROBE")]
        return json.loads(line[-1][5:])
    except (OSError, ValueError, IndexError, subprocess.SubprocessError):
        # import の途中でプロセスごと落ちた。どれかは分からないので、1つずつ試し直す
        if len(keys) > 1:
            return {k: _probe(python, k)[k] for k in keys}
        return {keys: "0"}


def startup_link() -> Path:
    appdata = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
    return Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup" / "TrayTools.lnk"


def probe_all() -> dict:
    """全部の実際の状態 {記号: "ok" / "0" / "1" / "2"}。"""
    states = {**_probe(TRAY_PYTHON, BASE + "ABC"), **_probe(VOICE_PYTHON, "DE")}
    for key in MODELS:
        if states[key] == "ok" and not model_ready(key):
            states[key] = "2"
    states["F"] = "ok" if startup_link().exists() else "1"
    return states


def reported(states: dict, wanted: str = "", failed=None) -> dict:
    """結果に載せるもの: 入っているもの・本体・壊れているもの・頼んだのに入っていないもの。"""
    failed = failed or {}
    out = {}
    for key, value in states.items():
        if value == "1" and key != BASE and key not in wanted:
            continue                # 頼んでいないし、入ってもいない
        # 本体は部品が多く、読み込みを試すのは一部だけ。導入に失敗していたら、動いて見えても載せる
        out[key] = failed.get(key, value) if value in ("1", "2") or key == BASE else value
    return out


def version_stamp() -> str:
    """版の月日(例 "1224")。取れなければ空。"""
    try:
        import filer_update

        found = re.search(r"\d{4}(\d{4})", filer_update.quick_version()["label"])
        return found.group(1) if found else ""
    except Exception:  # noqa: BLE001  版が出ないだけ
        return ""


def python_stamp() -> str:
    """本体の venv の Python の版(例 "314")。venv が無ければ今の Python。"""
    try:
        text = (TRAY_PYTHON.parent.parent / "pyvenv.cfg").read_text(encoding="utf-8", errors="replace")
        found = re.search(r"^version\S*\s*=\s*(\d+)\.(\d+)", text, re.M)
        if found:
            return found.group(1) + found.group(2)
    except OSError:
        pass
    return f"{sys.version_info[0]}{sys.version_info[1]}"


def current_result() -> tuple:
    """(結果の合言葉, 実際の状態)。前回頼んで失敗したものは、そのときの理由を載せる。"""
    state = load_state()
    states = probe_all()
    shown = reported(states, state["order"], state["failed"])
    return make_result(current_environment(), shown, version_stamp(), python_stamp()), states


# ---------------------------------------------------------------
# モデルを用意する
# ---------------------------------------------------------------
class ModelError(Exception):
    def __init__(self, reason: str, message: str):
        super().__init__(message)
        self.reason = reason


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(1 << 22):
            digest.update(chunk)
    return digest.hexdigest()


def _find_local(name, size, sha, folder_name, sources):
    """手元に持ってきたファイル(選んだフォルダ・ダウンロード)から、中身が一致するものを探す。"""
    for source in sources:
        for candidate in (Path(source) / name, Path(source) / folder_name / name):
            try:
                if candidate.stat().st_size == size and _sha256(candidate) == sha:
                    return candidate
            except OSError:
                continue
    return None


def _download(url: str, part: Path, size: int, log, opener) -> None:
    with opener(url, timeout=60) as response, open(part, "wb") as out:
        done, shown = 0, 0
        while chunk := response.read(1 << 20):
            out.write(chunk)
            done += len(chunk)
            percent = done * 100 // size
            if size > 10_000_000 and percent >= shown + 5:
                shown = percent - percent % 5
                log(f"    {shown}%  ({done // 1_000_000} / {size // 1_000_000} MB)")


def ensure_model(key: str, sources=(), log=print, root=None, opener=urllib.request.urlopen) -> None:
    """足りないファイルを用意する。手元にあればコピー、無ければ取得。だめなら ModelError。"""
    spec = MODELS[key]
    root = Path(root) if root else models_dir()
    if model_ready(key, root):
        log("  認識用のファイルは揃っています")
        return
    folder = root / spec["folder"]
    try:
        folder.mkdir(parents=True, exist_ok=True)
        for name, (size, sha) in spec["files"].items():
            target = folder / name
            if target.exists() and target.stat().st_size == size and _sha256(target) == sha:
                continue
            if shutil.disk_usage(folder).free < size + 200_000_000:
                raise ModelError("8", "空き容量が足りません")
            part = folder / (name + ".part")
            try:
                local = _find_local(name, size, sha, spec["folder"], sources)
                if local:
                    log(f"  {name} をコピーします: {local.parent}")
                    shutil.copyfile(local, part)
                else:
                    log(f"  {name} を取得します ({max(1, size // 1_000_000)} MB)")
                    _download(_HF.format(repo=spec["repo"], revision=spec["revision"], name=name),
                              part, size, log, opener)
                if part.stat().st_size != size or _sha256(part) != sha:
                    raise ModelError("7", f"{name} の中身が正しくありません（途中で切れたか、別の内容が返りました）")
                os.replace(part, target)
            finally:
                part.unlink(missing_ok=True)
    except ModelError:
        raise
    except Exception as e:  # noqa: BLE001  通信・ファイルの失敗を理由の数字にする
        # 接続の失敗は URLError / HTTPError / TimeoutError / ssl.SSLError など。文言で分ける
        raise ModelError(classify(f"{type(e).__name__}: {e}"), f"{type(e).__name__}: {e}") from e


def model_pages(key: str) -> list:
    """ブラウザで取るときの URL(ファイルごと)。"""
    spec = MODELS[key]
    return [_HF.format(repo=spec["repo"], revision=spec["revision"], name=n) for n in spec["files"]]
