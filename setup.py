# setup.py
# 別のPCへ tray-tools を展開するためのセットアップ。何度実行しても壊れない(冪等)。
#
# PowerShell スクリプト(.ps1)ではなく Python で書いてあるのは、企業PCでは実行ポリシーが
# GPO で固定されていて .ps1 の実行自体が禁止されていることがあるため。ショートカット作成だけは
# WScript.Shell が要るので powershell -Command のインライン実行に頼る(実行ポリシーが規制するのは
# スクリプトファイルの実行なので、-Command なら通ることが多い)。
#
# 管理者権限が要る操作はしない。venv もスタートアップ登録もユーザープロファイル配下で完結する。
import argparse
import json
import os
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import setup_code

PROJECT_DIR = Path(__file__).resolve().parent
VENV_DIR = Path.home() / ".venvs" / "tray-tools"
VENV_PYTHON = VENV_DIR / "Scripts" / "python.exe"
VENV_PYTHONW = VENV_DIR / "Scripts" / "pythonw.exe"
REQUIREMENTS = PROJECT_DIR / "requirements.txt"
SETTINGS_PATH = PROJECT_DIR / "settings.json"
SHORTCUT_PATH = PROJECT_DIR / "TrayTools.lnk"
ICON_PATH = PROJECT_DIR / "icons" / "rapture.ico"
# 壁打ち文字起こし(kabeuchi_stt)専用の venv。faster-whisper が重い(CPU を使い切る)ので、
# tray-tools 本体の venv とは分ける。kabeuchi_launch.default_python と同じ場所。
WHISPER_VENV_DIR = Path.home() / ".venvs" / "kabeuchi-stt"
WHISPER_VENV_PYTHON = WHISPER_VENV_DIR / "Scripts" / "python.exe"
WHISPER_REQUIREMENTS = PROJECT_DIR / "requirements-whisper.txt"

MIN_PYTHON = (3, 10)

# デバイスに順番に振る色。足りなくなったら先頭へ戻る。
# feature_audio._ICON_COLORS と同じ並び。両方を触るときは揃えること。
_ICON_COLORS = ["#2563eb", "#ea580c", "#16a34a", "#9333ea", "#0891b2"]
_HEADPHONE_HINTS = ["ヘッドホン", "ヘッドセット", "イヤホン", "headphone", "headset", "earphone"]

# EndpointFormFactor → アイコンの図柄。feature_audio._FORM_FACTOR_SHAPES と同じ対応。
# ここに写しがあるのは、setup.py がシステムの python で動いて feature_audio を
# import できない(PySide6 も pycaw も venv 側にしかない)ため。片方を変えたら
# 両方を揃えること。
_FORM_FACTOR_ICONS = {0: "speaker", 1: "speaker", 2: "speaker", 3: "headphone",
                      5: "headphone", 8: "speaker", 9: "monitor"}

# venv 側の python で走らせて、有効な出力デバイスを JSON で返させる。
# setup.py 自体はシステムの python で動くので pycaw を import できない。
# form_factor は Windows がエンドポイントに持たせている機器の種類
# (PKEY_AudioEndpoint_FormFactor)。名前から推測するより確実なので、アイコンの
# 図柄はこれで決める。プロパティは列挙の時点で読み終わっているので追加のコストは無い。
_DETECT_CODE = """
import json
from pycaw.constants import AudioDeviceState, EDataFlow
from pycaw.utils import AudioUtilities

FORM_FACTOR_KEY = "{1DA5D803-D492-4EDD-8C23-E0C0FFEE7F0E} 0"
found = []
for device in AudioUtilities.GetAllDevices():
    if device.state != AudioDeviceState.Active:
        continue
    try:
        if AudioUtilities.GetEndpointDataFlow(device.id, 1) != EDataFlow.eRender.value:
            continue
    except Exception:
        continue
    found.append({"label": str(device.FriendlyName), "id": device.id,
                  "form_factor": device.properties.get(FORM_FACTOR_KEY)})
print(json.dumps(found, ensure_ascii=False))
"""


def _step(number: int, title: str) -> None:
    print()
    print(f"[{number}/6] {title}")


def _ask_yes_no(question: str, default: bool = False) -> bool:
    suffix = "[Y/n]" if default else "[y/N]"
    try:
        answer = input(f"{question} {suffix}: ").strip().lower()
    except EOFError:
        # 対話できない環境(パイプ経由など)では既定に倒す
        return default
    if not answer:
        return default
    return answer in ("y", "yes")


def _resolve_environment(current, flag):
    """この PC の「環境」(1/2/3)を決めて返す。

    今のところ環境で変わるのは、あっふ の「スマホへ送る(QR)」を有効にするか
    どうかだけ(有効なのは環境1のみ。無効な環境ではメニューにも出ない)。
    --env の指定が最優先、次に settings.json に既にある値(再実行で勝手に
    変えない=冪等)、どちらも無ければ対話で聞く(対話できなければ 1)。"""
    if flag in (1, 2, 3):
        return flag
    if current in (1, 2, 3):
        return current
    print("  この PC の環境を選んでください:")
    print("    環境1: あっふ の「スマホへ送る(QR)」が使えます")
    print("    環境2 / 環境3: スマホ送信は使えません(メニューにも出ません)")
    print("    (あとから setup.py --env 2 のように指定して変えられます)")
    for _ in range(3):
        try:
            answer = input("  環境番号 [1/2/3] (既定: 1): ").strip()
        except EOFError:
            return 1
        if not answer:
            return 1
        if answer in ("1", "2", "3"):
            return int(answer)
        print("    1, 2, 3 のどれかを入力してください")
    return 1


def _print_environment(value) -> None:
    note = "あっふ のスマホ送信(QR)が有効です" if value == 1 else "あっふ のスマホ送信(QR)は無効です"
    print(f"  環境: {value}({note})")


# ---------------------------------------------------------------
# 1. Python のバージョン
# ---------------------------------------------------------------
def check_python() -> None:
    _step(1, "Python のバージョンを確認します")
    current = sys.version_info
    print(f"  実行中: Python {current.major}.{current.minor}.{current.micro} ({sys.executable})")
    if current < MIN_PYTHON:
        print()
        print(f"  中止: Python {MIN_PYTHON[0]}.{MIN_PYTHON[1]} 以上が必要です。")
        print("  このアプリは PySide6 を使っており、古い Python では対応する版が入りません。")
        print("  https://www.python.org/downloads/windows/ からユーザー領域へインストールし直してください")
        print("  (インストーラの 'Install for all users' は管理者権限が要るので外してください)。")
        sys.exit(1)
    print("  OK")


# ---------------------------------------------------------------
# 2. venv
# ---------------------------------------------------------------
def ensure_venv() -> None:
    _step(2, "仮想環境(venv)を用意します")
    print(f"  場所: {VENV_DIR}")
    if VENV_PYTHON.exists():
        print("  既にあるのでそのまま使います")
        return
    # プロジェクトフォルダの外に作る。OneDrive 等に同期されると、再生成できるだけの
    # 5000ファイル以上が丸ごとクラウドへ上がってしまうため。
    print("  作成中... (数十秒かかります)")
    result = subprocess.run([sys.executable, "-m", "venv", str(VENV_DIR)])
    if result.returncode != 0 or not VENV_PYTHON.exists():
        print()
        print("  中止: venv の作成に失敗しました。")
        print(f"  次を手で実行して、エラー内容を確認してください: {sys.executable} -m venv {VENV_DIR}")
        sys.exit(1)
    print("  作成しました")


# ---------------------------------------------------------------
# 3. 依存パッケージ
# ---------------------------------------------------------------
def _pip_env() -> dict:
    """pip を UTF-8 モードで動かす環境変数。

    古い pip は requirements.txt を Windows の既定の文字コード(日本語版は cp932)で
    読むため、日本語のコメントで UnicodeDecodeError になって止まった(業務PC、
    2026-10-22)。requirements.txt の1行目の文字コード指定と二重の守り。"""
    env = dict(os.environ)
    env["PYTHONUTF8"] = "1"
    return env


# 直近の _run_pip の出力。合言葉での実行(run_code)が、失敗の理由を決めるのに使う。
# None のあいだ(対話の実行)は貯めずに、そのまま画面へ流す。
_pip_output = None


def _run_pip(argv: list):
    """pip を走らせる。合言葉での実行中は、出力を1行ずつ流しながら貯める。"""
    global _pip_output
    if _pip_output is None:
        return subprocess.run(argv, env=_pip_env())
    # 出力をパイプで受けると進捗バーは出ないので、止まって見えないよう進みを行で出させる
    process = subprocess.Popen(argv + ["--progress-bar", "off", "--disable-pip-version-check"],
                               env=_pip_env(), stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    lines = []
    for raw in process.stdout:
        line = raw.decode("utf-8", "replace").rstrip()
        lines.append(line)
        if not line.startswith("Requirement already satisfied"):
            print("  " + line, flush=True)
    process.wait()
    _pip_output += "\n".join(lines)
    return subprocess.CompletedProcess(argv, process.returncode)


def install_requirements() -> None:
    _step(3, "依存パッケージをインストールします")
    if not REQUIREMENTS.exists():
        print(f"  中止: {REQUIREMENTS} が見つかりません")
        sys.exit(1)
    print("  pip install -r requirements.txt を実行します (数分かかります)")
    result = _run_pip([str(VENV_PYTHON), "-m", "pip", "install", "-r", str(REQUIREMENTS)])
    if result.returncode != 0:
        print()
        print("  中止: pip でのインストールに失敗しました。")
        print("  社内ネットワークではプロキシで外部への接続が弾かれることがあります。")
        print("  プロキシがある環境では、次のように --proxy を付けて実行してください:")
        print()
        print(f'    "{VENV_PYTHON}" -m pip install --proxy http://ユーザー名:パスワード@プロキシ:ポート -r requirements.txt')
        print()
        print("  プロキシのアドレスとポートは、ブラウザの設定か情報システム部門に確認してください。")
        print("  SSL 証明書のエラーが出る場合は、社内の証明書ファイルを pip に渡す必要があります:")
        print(f'    "{VENV_PYTHON}" -m pip install --cert C:\\path\\to\\corp-ca.pem -r requirements.txt')
        print()
        print("  解決したら setup.py をもう一度実行してください(途中まで済んだ分はやり直しません)。")
        sys.exit(1)
    print("  OK")


# 背景透過の「AIで抜く」だけが使う任意の依存。requirements.txt に入れていないのは、
# 付随して入るものが多く(数百MB)、社内ネットワークでは弾かれやすいため。ここで失敗しても
# 他の機能は動くので、セットアップは止めずに警告だけ出す。
AI_PACKAGES = ["rembg", "onnxruntime"]


def _ai_installed() -> bool:
    code = "import importlib.util as u, sys; sys.exit(0 if all(u.find_spec(m) for m in %r) else 1)" % (AI_PACKAGES,)
    return subprocess.run([str(VENV_PYTHON), "-c", code]).returncode == 0


def install_ai_optional(with_ai) -> None:
    print()
    print("  [任意] 背景透過の「AIで抜く」(rembg / onnxruntime)")
    if _ai_installed():
        print("  既に入っているのでそのまま使います")
        return
    if with_ai is None:
        print("  背景が複雑な画像を抜くのに使います。数百MBあり、入れなくても他の機能は動きます。")
        with_ai = _ask_yes_no("  入れますか?", default=False)
    if not with_ai:
        print("  入れません(あとから setup.py --with-ai で入れられます)")
        return
    print("  pip install rembg onnxruntime を実行します (数分かかります)")
    result = _run_pip([str(VENV_PYTHON), "-m", "pip", "install", *AI_PACKAGES])
    if result.returncode != 0:
        print()
        print("  警告: インストールに失敗しました。「AIで抜く」ボタンが押せないだけで、他は使えます。")
        print("  プロキシ等を解決したら、setup.py --with-ai をもう一度実行してください。")
        return
    print("  OK(AIモデルは初回に使ったときに %USERPROFILE%\\.u2net へダウンロードされます)")


# 背景透過の「ベクタ化（図形として貼る）」だけが使う任意の依存。小さい(数MB)が、無くても
# 他は動くので AI と同じく任意にする。失敗してもセットアップは止めない。
VECTOR_PACKAGES = ["vtracer"]


def _vector_installed() -> bool:
    code = "import importlib.util as u, sys; sys.exit(0 if all(u.find_spec(m) for m in %r) else 1)" % (VECTOR_PACKAGES,)
    return subprocess.run([str(VENV_PYTHON), "-c", code]).returncode == 0


def install_vector_optional(with_vector) -> None:
    print()
    print("  [任意] 背景透過の「ベクタ化（図形として貼る）」(vtracer)")
    if _vector_installed():
        print("  既に入っているのでそのまま使います")
        return
    if with_vector is None:
        print("  抜いた絵を PowerPoint などで色や大きさを変えられる図形にします。入れなくても他の機能は動きます。")
        with_vector = _ask_yes_no("  ベクタ化(vtracer)も入れますか?", default=False)
    if not with_vector:
        print("  入れません(あとから setup.py --with-vector で入れられます)")
        return
    print("  pip install vtracer を実行します")
    result = _run_pip([str(VENV_PYTHON), "-m", "pip", "install", *VECTOR_PACKAGES])
    if result.returncode != 0:
        print()
        print("  警告: インストールに失敗しました。「ベクタ化」が押せないだけで、他は使えます。")
        print("  プロキシ等を解決したら、setup.py --with-vector をもう一度実行してください。")
        return
    print("  OK")


# 付箋の「文字を読み取る（OCR）」だけが使う任意の依存。Windows 内蔵 OCR を
# Python から呼ぶための WinRT パッケージ群(小さい)。OCR エンジン自体は
# Windows 標準なのでモデル等のダウンロードは無い。AI と同じく任意にし、
# 失敗してもセットアップは止めない。入っていない環境では入口が出ない。
OCR_PACKAGES = [
    "winrt-runtime",
    "winrt-Windows.Foundation",
    "winrt-Windows.Globalization",
    "winrt-Windows.Graphics.Imaging",
    "winrt-Windows.Media.Ocr",
    "winrt-Windows.Storage.Streams",
]
# 入っているかの判定は、入口の出し分け(ocr_win.available)と揃える。
_OCR_PROBE = ["winrt.windows.media.ocr"]


def _ocr_installed() -> bool:
    # find_spec は、親パッケージ(winrt)自体が無いと None でなく例外を出す。
    # 「入っていない」が正常な初回で traceback を見せないよう、子側で受ける
    # (AI / ベクタ化の探査はトップレベルの名前なので踏まない)。
    code = (
        "import importlib.util as u, sys\n"
        "try:\n"
        "    ok = all(u.find_spec(m) for m in %r)\n"
        "except ModuleNotFoundError:\n"
        "    ok = False\n"
        "sys.exit(0 if ok else 1)\n"
    ) % (_OCR_PROBE,)
    return subprocess.run([str(VENV_PYTHON), "-c", code]).returncode == 0


def install_ocr_optional(with_ocr) -> None:
    print()
    print("  [任意] 付箋の「文字を読み取る（OCR）」(WinRT パッケージ群)")
    if _ocr_installed():
        print("  既に入っているのでそのまま使います")
        return
    if with_ocr is None:
        print("  キャプチャした画像の文字を、Windows 標準の OCR で読み取ってコピーできるようにします。入れなくても他の機能は動きます。")
        with_ocr = _ask_yes_no("  入れますか?", default=False)
    if not with_ocr:
        print("  入れません(あとから setup.py --with-ocr で入れられます)")
        return
    print("  pip install winrt-* を実行します")
    result = _run_pip([str(VENV_PYTHON), "-m", "pip", "install", *OCR_PACKAGES])
    if result.returncode != 0:
        print()
        print("  警告: インストールに失敗しました。「文字を読み取る（OCR）」が出ないだけで、他は使えます。")
        print("  プロキシ等を解決したら、setup.py --with-ocr をもう一度実行してください。")
        return
    print("  OK")


# 壁打ち文字起こし(kabeuchi_stt)の依存。専用の venv(%USERPROFILE%\.venvs\kabeuchi-stt)に
# 入れる。数百MBあり、入れなくても他の機能は動くので、AI と同じく任意にする。失敗しても
# セットアップは止めない。モデル(Whisper)はここでは取得しない(初回の清書で kabeuchi_stt が
# 取得する。外へ出られない職場PCでは kabeuchi_stt\models\ へ手置き)。
WHISPER_MODULES = ["faster_whisper", "sounddevice", "numpy", "PySide6"]


def _whisper_installed() -> bool:
    if not WHISPER_VENV_PYTHON.exists():
        return False
    code = "import importlib.util as u, sys; sys.exit(0 if all(u.find_spec(m) for m in %r) else 1)" % (WHISPER_MODULES,)
    return subprocess.run([str(WHISPER_VENV_PYTHON), "-c", code]).returncode == 0


def install_whisper_optional(with_whisper) -> None:
    print()
    print("  [任意] 壁打ち文字起こし(faster-whisper など。専用の venv に入れます)")
    if _whisper_installed():
        print("  既に入っているのでそのまま使います")
        return
    if with_whisper is None:
        print("  マイクで話した内容を、この PC の中だけで文字起こしします(音声は外へ出ません)。")
        print("  数百MBあり、入れなくても他の機能は動きます。")
        with_whisper = _ask_yes_no("  入れますか?", default=False)
    if not with_whisper:
        print("  入れません(あとから setup.py --with-whisper で入れられます)")
        return
    if not WHISPER_REQUIREMENTS.exists():
        print(f"  警告: {WHISPER_REQUIREMENTS} が見つかりません。壁打ち文字起こしは入れません。")
        return
    print(f"  場所: {WHISPER_VENV_DIR}")
    if not WHISPER_VENV_PYTHON.exists():
        print("  専用の venv を作成中...")
        result = subprocess.run([sys.executable, "-m", "venv", str(WHISPER_VENV_DIR)])
        if result.returncode != 0 or not WHISPER_VENV_PYTHON.exists():
            print()
            print("  警告: venv の作成に失敗しました。壁打ち文字起こしは使えませんが、他は使えます。")
            print(f"  次を手で実行して、エラー内容を確認してください: {sys.executable} -m venv {WHISPER_VENV_DIR}")
            return
    print("  pip install -r requirements-whisper.txt を実行します (数分かかります)")
    result = _run_pip([str(WHISPER_VENV_PYTHON), "-m", "pip", "install", "-r", str(WHISPER_REQUIREMENTS)])
    if result.returncode != 0:
        print()
        print("  警告: インストールに失敗しました。壁打ち文字起こしが開けないだけで、他は使えます。")
        print("  プロキシ等を解決したら、setup.py --with-whisper をもう一度実行してください。")
        return
    print("  OK")
    print("  モデル(Whisper)は、初回の清書のときに kabeuchi_stt が取得します。外部へ接続できない PC では")
    print("  別の PC で取得したモデルを kabeuchi_stt\\models\\ へ置いてください(kabeuchi_stt\\README.md 参照)。")


# ---------------------------------------------------------------
# 4. 音声デバイスと settings.json
# ---------------------------------------------------------------
def detect_devices() -> list:
    """有効な音声出力デバイスの [{label, id}] を返す。取得できなければ空リスト。"""
    result = subprocess.run(
        [str(VENV_PYTHON), "-c", _DETECT_CODE],
        capture_output=True,
        # 日本語のデバイス名が化けないよう、子プロセスの出力を UTF-8 に固定する
        env={**os.environ, "PYTHONIOENCODING": "utf-8"},
    )
    if result.returncode != 0:
        return []
    try:
        return json.loads(result.stdout.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return []


def _guess_icon(label: str, form_factor=None) -> str:
    """アイコンの図柄。FormFactor が取れればそれを信じ、取れないときだけ名前で拾う。
    どちらも駄目なら speaker(少なくとも「何かから鳴る」絵にはなる)。"""
    icon = _FORM_FACTOR_ICONS.get(form_factor)
    if icon:
        return icon
    lowered = label.lower()
    return "headphone" if any(h in lowered for h in _HEADPHONE_HINTS) else "speaker"


def _build_devices(detected: list) -> list:
    devices = []
    for index, item in enumerate(detected):
        devices.append({
            "label": item["label"],
            "id": item["id"],
            "icon": _guess_icon(item["label"], item.get("form_factor")),
            "color": _ICON_COLORS[index % len(_ICON_COLORS)],
        })
    return devices


def _fill_missing(defaults: dict, current: dict, prefix: str = "") -> list:
    """settings.fill_missing への委譲。本体は settings.py にあり、起動時の自動同期
    (settings.sync_settings_file)と共用する(二重管理にしない)。"""
    sys.path.insert(0, str(PROJECT_DIR))
    import settings as settings_module

    return settings_module.fill_missing(defaults, current, prefix)


def _new_launcher_items(default_items, current_items, applied_items) -> list:
    """settings.new_launcher_items への委譲(本体は settings.py、理由は _fill_missing と同じ)。"""
    sys.path.insert(0, str(PROJECT_DIR))
    import settings as settings_module

    return settings_module.new_launcher_items(default_items, current_items, applied_items)


def _backup_settings() -> Path:
    """書き換える前に控えを取る。settings.json.bak* は .gitignore 済み。"""
    backup = SETTINGS_PATH.with_name(
        f"{SETTINGS_PATH.name}.bak_{datetime.now():%Y%m%d_%H%M%S}"
    )
    shutil.copy2(SETTINGS_PATH, backup)
    return backup


def _save_settings(data: dict) -> None:
    """書き込みの作法は settings.save_settings に一本化する(一時ファイル→
    os.replace、.bak 1世代)。settings.py が読めないときだけ、同じ作法で書く。"""
    try:
        sys.path.insert(0, str(PROJECT_DIR))
        import settings as settings_module

        settings_module.save_settings(data, SETTINGS_PATH)
    except Exception:
        tmp = SETTINGS_PATH.with_name(f"{SETTINGS_PATH.name}.tmp-{os.getpid()}")
        with open(tmp, "w", encoding="utf-8", newline="") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.write("\n")
        os.replace(tmp, SETTINGS_PATH)


def _print_devices(title: str, devices: list) -> None:
    print(f"  {title}")
    if not devices:
        print("    (なし)")
        return
    for index, item in enumerate(devices, start=1):
        print(f"    {index}. {item.get('label', '(名称未設定)')}")


def _update_existing_settings(detected: list, redetect, env=None) -> None:
    """既存の settings.json を、値を壊さない範囲で今の版に追いつかせる。"""
    try:
        with open(SETTINGS_PATH, encoding="utf-8") as f:
            current = json.load(f)
    except (OSError, ValueError) as e:
        print(f"  {SETTINGS_PATH.name} を読めませんでした({e})。触らずに残します。")
        return
    if not isinstance(current, dict):
        print(f"  {SETTINGS_PATH.name} の中身が想定と違います。触らずに残します。")
        return

    sys.path.insert(0, str(PROJECT_DIR))
    import settings as settings_module

    before = json.dumps(current, ensure_ascii=False, sort_keys=True)

    # 1. 不足している設定項目を足す(既存の値には触らない)
    added = _fill_missing(settings_module.DEFAULT_SETTINGS, current)
    if added:
        print("  不足していた設定項目を足します:")
        for path, value in added:
            shown = json.dumps(value, ensure_ascii=False)
            if len(shown) > 50:
                shown = shown[:47] + "..."
            print(f"    {path} = {shown}")
    else:
        print("  設定項目は最新の状態です")

    # 1.25. 縦ランチャの項目。既定に増えた分だけを、既存リストの末尾へ足す。
    # 過去に自分で消した項目まで復活させないよう、前回の実行時点の既定を
    # launcher_defaults_applied に記録して「今回の既定 − 前回の既定」を対象にする
    # (この部分は起動時の自動同期 settings.sync_settings_file と同じ動きで、
    # 本体は settings.py 側にある。ここでは setup.py を流したときにも効く)。
    widget_cfg = current.get("taskbar_widget")
    if isinstance(widget_cfg, dict):
        default_items = (
            settings_module.DEFAULT_SETTINGS.get("taskbar_widget", {}).get("launcher_items")
            or []
        )
        current_items = widget_cfg.get("launcher_items")
        if isinstance(current_items, list) and all(
            isinstance(x, str) for x in current_items
        ):
            applied = widget_cfg.get("launcher_defaults_applied")
            if not isinstance(applied, list):
                applied = []
            new_items = _new_launcher_items(default_items, current_items, applied)
            if new_items:
                current_items.extend(new_items)
                print("  縦ランチャに新しい項目を足します:")
                for name in new_items:
                    print(f"    launcher_items += {name}")
            widget_cfg["launcher_defaults_applied"] = list(default_items)

    # 1.5. 環境(1/2/3)。未設定か --env の指定があるときだけ決め直す
    env_value = _resolve_environment(current.get("environment"), env)
    current["environment"] = env_value
    _print_environment(env_value)

    # 2. 音声デバイスの入れ替え(必ず確認してから)
    registered = current.get("audio", {}).get("devices") or []
    if detected:
        registered_ids = {d.get("id") for d in registered if isinstance(d, dict)}
        detected_ids = {d["id"] for d in detected}
        if registered_ids != detected_ids:
            print()
            _print_devices("今の登録:", registered)
            _print_devices("検出した出力デバイス:", detected)
            if redetect is None:
                # 既定は「入れ替えない」。使う機器だけ絞って登録している場合に、
                # 検出した全部で上書きされると設定し直しになるため。
                redetect = _ask_yes_no("  検出した内容で入れ替えますか?", default=False)
            if redetect:
                current.setdefault("audio", {})["devices"] = _build_devices(detected)
                print(f"  音声デバイスを入れ替えました({len(detected)} 件)")
            else:
                print("  音声デバイスはそのままにします")
        else:
            print("  音声デバイスの構成は今の登録と同じです")

    if json.dumps(current, ensure_ascii=False, sort_keys=True) == before:
        print("  変更はありませんでした")
        return

    backup = _backup_settings()
    _save_settings(current)
    print(f"  {SETTINGS_PATH.name} を更新しました(控え: {backup.name})")


def setup_settings(redetect=None, env=None) -> None:
    _step(4, "settings.json を用意します(環境の選択・音声デバイス)")
    detected = detect_devices()
    if detected:
        print("  検出した出力デバイス:")
        for index, item in enumerate(detected, start=1):
            print(f"    {index}. {item['label']}")
            print(f"       {item['id']}")
    else:
        print("  出力デバイスを検出できませんでした(後から手で設定できます)")

    if SETTINGS_PATH.exists():
        print(f"  {SETTINGS_PATH.name} が既にあります")
        _update_existing_settings(detected, redetect, env)
        return

    sys.path.insert(0, str(PROJECT_DIR))
    import settings as settings_module

    new_settings = json.loads(json.dumps(settings_module.DEFAULT_SETTINGS))
    env_value = _resolve_environment(new_settings.get("environment"), env)
    new_settings["environment"] = env_value
    _print_environment(env_value)
    new_settings["audio"]["devices"] = _build_devices(detected)
    _save_settings(new_settings)
    print(f"  {SETTINGS_PATH} を作成しました(デバイス {len(new_settings['audio']['devices'])} 件)")
    print(f"  キャプチャの保存先: {new_settings['capture']['save_folder']}")


# ---------------------------------------------------------------
# 5. ショートカット
# ---------------------------------------------------------------
def _ps_literal(text: str) -> str:
    """PowerShell の単一引用符文字列にする。中の ' は '' に重ねてエスケープする。"""
    return "'" + str(text).replace("'", "''") + "'"


def create_shortcut(lnk_path: Path) -> bool:
    target = VENV_PYTHONW if VENV_PYTHONW.exists() else VENV_PYTHON
    parts = [
        f"$s = (New-Object -ComObject WScript.Shell).CreateShortcut({_ps_literal(lnk_path)})",
        f"$s.TargetPath = {_ps_literal(target)}",
        # コマンド文字列に " を直接書くと powershell へ渡る途中の引数分割で壊れるため、
        # パスを囲む二重引用符は [char]34 で組み立てる(空白入りパス対策)。
        f"$s.Arguments = [char]34 + {_ps_literal(PROJECT_DIR / 'main.py')} + [char]34",
        f"$s.WorkingDirectory = {_ps_literal(PROJECT_DIR)}",
        f"$s.Description = 'tray-tools'",
    ]
    if ICON_PATH.exists():
        parts.append(f"$s.IconLocation = {_ps_literal(ICON_PATH)}")
    parts.append("$s.Save()")

    try:
        result = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", "; ".join(parts)],
            capture_output=True,
        )
    except OSError as e:
        print(f"  ショートカットを作成できませんでした: {e}")
        return False
    if result.returncode != 0 or not lnk_path.exists():
        print("  ショートカットを作成できませんでした。")
        message = result.stderr.decode("utf-8", errors="replace").strip()
        if message:
            print(f"  {message.splitlines()[0]}")
        return False
    return True


def setup_shortcut() -> None:
    _step(5, "起動用ショートカットを作成します")
    if create_shortcut(SHORTCUT_PATH):
        print(f"  {SHORTCUT_PATH} を作成しました")
    else:
        print("  代わりに TrayTools-debug.bat から起動できます(コンソールが出ます)")


# ---------------------------------------------------------------
# 6. スタートアップ登録
# ---------------------------------------------------------------
def startup_dir() -> Path:
    appdata = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
    return Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"


def setup_startup(choice) -> None:
    _step(6, "サインイン時の自動起動を設定します")
    startup_lnk = startup_dir() / "TrayTools.lnk"
    already = startup_lnk.exists()
    if already:
        print("  既にスタートアップに登録されています")

    if choice is None:
        # 仕事用PCでは勝手に常駐させたくないことがあるので、既定は「登録しない」。
        choice = _ask_yes_no("  サインイン時に自動起動しますか?", default=False)

    if not choice:
        print("  自動起動は設定しません")
        if already:
            print(f"  やめる場合は次のファイルを削除してください: {startup_lnk}")
        return

    startup_lnk.parent.mkdir(parents=True, exist_ok=True)
    if create_shortcut(startup_lnk):
        print(f"  登録しました: {startup_lnk}")
    else:
        print(f"  手動で登録する場合は、TrayTools.lnk を次のフォルダへコピーしてください: {startup_lnk.parent}")


# ---------------------------------------------------------------
def print_next_steps() -> None:
    print()
    print("=" * 60)
    print("セットアップが完了しました。")
    print()
    print("起動する:")
    print(f"  {SHORTCUT_PATH}  をダブルクリック (コンソールなし)")
    print(f"  {PROJECT_DIR / 'TrayTools-debug.bat'}  (うまく動かないときの確認用)")
    print()
    print("音声デバイスを設定し直す:")
    print(f'  "{VENV_PYTHON}" list_devices.py   でIDの一覧を表示し、')
    print(f"  {SETTINGS_PATH} の audio.devices に label と id を書く")
    print("  (トレイアイコンの右クリックメニュー「設定」からも同じファイルを開けます)")
    print()
    print("ホットキーを無効にする:")
    print("  settings.json の hotkeys の値を空文字 \"\" にする")
    print("=" * 60)


# ---------------------------------------------------------------
# 合言葉での実行(質問をしない)。画面(setup_gui.py)もこれを子プロセスで呼ぶ
# ---------------------------------------------------------------
def install_parakeet(sources) -> None:
    """音声入力を速くする Parakeet。部品は音声入力の venv へ、認識用のファイルは models へ。"""
    print()
    print("  [E] Parakeet(sherpa-onnx)")
    if setup_code._probe(WHISPER_VENV_PYTHON, "E")["E"] == "1":
        result = _run_pip([str(WHISPER_VENV_PYTHON), "-m", "pip", "install", "sherpa-onnx"])
        if result.returncode != 0:
            return
    setup_code.ensure_model("E", sources)


def _print_model_help(key: str) -> None:
    spec = setup_code.MODELS[key]
    print("  自動で取れないときは、ブラウザで次のファイルを「ダウンロード」に保存して、もう一度実行してください:")
    for url in setup_code.model_pages(key):
        print(f"    {url}")
    print("  （文字がそのまま表示されたら、Ctrl+S で元の名前のまま保存します）")
    print(f"  使えている PC の「{spec['folder']}」フォルダを持ってきて「ファイルのある場所」で選ぶ方法もあります。")


def run_code(text: str, sources=()) -> str:
    """合言葉のとおりに入れて、結果の合言葉を返す。1つ失敗しても残りは続ける。"""
    global _pip_output
    env, letters = setup_code.parse_order(text)
    env = env or setup_code.current_environment()
    if env is None:
        raise ValueError("この PC の環境がまだ決まっていません。先頭に 1・2・3 のどれかを付けてください（例: 3CDE）")
    sources = [Path(s) for s in sources if s] + [Path.home() / "Downloads"]
    failed = {}

    def attempt(key, *steps):
        """失敗しても次の項目へ進む。理由は、出力から推測して控える。"""
        global _pip_output
        _pip_output = ""
        try:
            for step in steps:
                step()
        except setup_code.ModelError as e:
            print(f"  失敗: {e}")
            failed[key] = e.reason
            if e.reason in ("3", "4"):
                print("  会社の PC では、まず「プロキシ」の欄に アドレス:ポート を入れて、もう一度実行してください。")
            _print_model_help(key)
        except SystemExit:
            failed[key] = setup_code.classify(_pip_output)
        except Exception as e:  # noqa: BLE001
            print(f"  失敗: {type(e).__name__}: {e}")
            failed[key] = setup_code.classify(f"{e}")
        else:
            if _pip_output and "error" in _pip_output.lower():
                failed[key] = setup_code.classify(_pip_output)

    check_python()
    attempt(setup_code.BASE, ensure_venv, install_requirements)
    if VENV_PYTHON.exists():
        for key, step in (("A", install_ai_optional), ("B", install_vector_optional),
                          ("C", install_ocr_optional)):
            if key in letters:
                attempt(key, lambda step=step: step(True))
    if "D" in letters:
        attempt("D", lambda: install_whisper_optional(True),
                lambda: WHISPER_VENV_PYTHON.exists() and setup_code.ensure_model("D", sources))
    if "E" in letters:
        if WHISPER_VENV_PYTHON.exists():
            attempt("E", lambda: install_parakeet(sources))
        else:
            failed["E"] = failed.get("D", "9")
    if VENV_PYTHON.exists():
        # 音声デバイスの登録は、初回だけ自動で作り、2回目からは触らない(redetect=False)
        attempt("settings", lambda: setup_settings(False, env))
        attempt("shortcut", setup_shortcut)
        if "F" in letters:
            attempt("F", lambda: setup_startup(True))
    if "settings" in failed:
        failed.setdefault(setup_code.BASE, failed.pop("settings"))
    failed.pop("shortcut", None)            # 起動の別の道があるので、結果には載せない
    _pip_output = None

    print()
    print("入ったかどうかを確かめています...", flush=True)
    # 実際に入っていれば、途中で警告が出ていても成功。入っていないものだけ理由を残す
    setup_code.save_state(letters, failed)
    return setup_code.current_result()[0]


def print_result(result: str) -> None:
    print()
    print("=" * 60)
    for line in setup_code.read_result(result):
        print("  " + line)
    print()
    print(f"結果の合言葉: {result}")
    print("=" * 60, flush=True)


def _open_gui() -> bool:
    try:
        import setup_gui
    except ImportError:                     # tkinter の入っていない Python
        return False
    return setup_gui.main() == 0


def main() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    if len(sys.argv) == 1 and _open_gui():
        return
    parser = argparse.ArgumentParser(description="tray-tools のセットアップ")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--startup", dest="startup", action="store_true", help="自動起動を登録する(確認を省略)")
    group.add_argument("--no-startup", dest="startup", action="store_false", help="自動起動を登録しない(確認を省略)")
    audio = parser.add_mutually_exclusive_group()
    audio.add_argument("--redetect-audio", dest="redetect", action="store_true",
                       help="音声デバイスを検出した内容で入れ替える(確認を省略)")
    audio.add_argument("--keep-audio", dest="redetect", action="store_false",
                       help="音声デバイスの登録をそのままにする(確認を省略)")
    ai = parser.add_mutually_exclusive_group()
    ai.add_argument("--with-ai", dest="with_ai", action="store_true",
                    help="背景透過の「AIで抜く」用の rembg / onnxruntime を入れる(確認を省略)")
    ai.add_argument("--no-ai", dest="with_ai", action="store_false",
                    help="rembg / onnxruntime を入れない(確認を省略)")
    vector = parser.add_mutually_exclusive_group()
    vector.add_argument("--with-vector", dest="with_vector", action="store_true",
                        help="背景透過の「ベクタ化」用の vtracer を入れる(確認を省略)")
    vector.add_argument("--no-vector", dest="with_vector", action="store_false",
                        help="vtracer を入れない(確認を省略)")
    ocr = parser.add_mutually_exclusive_group()
    ocr.add_argument("--with-ocr", dest="with_ocr", action="store_true",
                     help="付箋の OCR 用の WinRT パッケージ群を入れる(確認を省略)")
    ocr.add_argument("--no-ocr", dest="with_ocr", action="store_false",
                     help="WinRT パッケージ群を入れない(確認を省略)")
    whisper = parser.add_mutually_exclusive_group()
    whisper.add_argument("--with-whisper", dest="with_whisper", action="store_true",
                         help="壁打ち文字起こし用の専用 venv(faster-whisper など)を作って入れる(確認を省略)")
    whisper.add_argument("--no-whisper", dest="with_whisper", action="store_false",
                         help="壁打ち文字起こし用の依存を入れない(確認を省略)")
    parser.add_argument("--env", dest="env", type=int, choices=[1, 2, 3], default=None,
                        help="この PC の環境(1/2/3)。あっふ のスマホ送信(QR)が有効なのは環境1だけ(確認を省略)")
    parser.add_argument("--code", metavar="合言葉", help="合言葉のとおりに、質問なしで入れる(例: --code 3CDE)")
    parser.add_argument("--from", dest="source", default="", metavar="フォルダ",
                        help="--code のとき、認識用のファイルをこのフォルダからも探す")
    parser.add_argument("--status", action="store_true", help="今の状態を調べて、結果の合言葉を出す")
    parser.add_argument("--read", metavar="結果", help="結果の合言葉を日本語にする")
    parser.add_argument("--cli", action="store_true", help="画面を開かず、質問に答えながら進める(従来の方法)")
    parser.set_defaults(startup=None, redetect=None, with_ai=None, with_vector=None,
                        with_ocr=None, with_whisper=None)
    args = parser.parse_args()

    try:
        if args.read:
            print("\n".join(setup_code.read_result(args.read)))
            return
        if args.status:
            print_result(setup_code.current_result()[0])
            return
        if args.code:
            print_result(run_code(args.code, [args.source]))
            return
    except ValueError as e:
        print(f"中止: {e}")
        sys.exit(2)

    print("tray-tools セットアップ")
    print(f"  プロジェクト: {PROJECT_DIR}")

    check_python()
    ensure_venv()
    install_requirements()
    install_ai_optional(args.with_ai)
    install_vector_optional(args.with_vector)
    install_ocr_optional(args.with_ocr)
    install_whisper_optional(args.with_whisper)
    setup_settings(args.redetect, args.env)
    setup_shortcut()
    setup_startup(args.startup)
    print_next_steps()


if __name__ == "__main__":
    main()
