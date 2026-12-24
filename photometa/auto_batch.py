# photometa/auto_batch.py
# 自動色補正（方式3＋肌補正）の一括適用を、別プロセスで走らせるための共通部品（Qt に依存しない）。
# あっふ（PySide6）と PhotoCuller（PyQt6）の両方が、同じ手順で呼ぶ。
#
# 実体は auto_color_proto\batch_apply.py（torch などの重いモデルを使う）。本体プロセスには載せず、
# subprocess で起動して標準出力の「1行1JSON」の進捗を読む。使う Python は torch が入っているもの
# （既定は PhotoCuller の起動.vbs と同じ Python 3.14。tray-tools の venv には torch が無い）。
#
# 設定の優先順位（スクリプト・Python とも）:
#   呼び出し側が渡す上書き → 環境変数 AUTO_COLOR_BATCH_SCRIPT / AUTO_COLOR_BATCH_PYTHON
#   → 共通設定 %LOCALAPPDATA%\traytools\auto_color.json（{"script": ..., "python": ...}）→ 既定
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading

from . import config as _config

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)  # Windows 以外は 0(それ以外は Popen が断る)

DEFAULT_SCRIPT = r"C:\Users\yotan\OneDrive\Desktop\claude\auto_color_proto\batch_apply.py"
DEFAULT_PYTHON = r"C:\Users\yotan\AppData\Local\Python\pythoncore-3.14-64\python.exe"
CONFIG_NAME = "auto_color.json"


def _shared_config() -> dict:
    try:
        with open(os.path.join(_config.data_dir(), CONFIG_NAME), encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _pick(override, env, key, default) -> str:
    for v in (override, os.environ.get(env), _shared_config().get(key), default):
        if isinstance(v, str) and v.strip():
            return v.strip()
    return default


def find_script(override: str | None = None) -> str | None:
    """batch_apply.py のパス。見つからなければ None。"""
    path = _pick(override, "AUTO_COLOR_BATCH_SCRIPT", "script", DEFAULT_SCRIPT)
    return path if os.path.isfile(path) else None


def find_python(override: str | None = None) -> str | None:
    """torch の入った python.exe。設定が無ければ既定→いま動いている Python の順で探す。"""
    path = _pick(override, "AUTO_COLOR_BATCH_PYTHON", "python", DEFAULT_PYTHON)
    if os.path.isfile(path):
        return path
    exe = sys.executable or ""
    if exe.lower().endswith("pythonw.exe"):
        exe = exe[:-len("pythonw.exe")] + "python.exe"
    return exe if os.path.isfile(exe) else None


def missing_message(script: str | None, python: str | None) -> str | None:
    """起動できない理由（日本語）。起動できるなら None。"""
    if script is None:
        return ("自動補正の本体（batch_apply.py）が見つかりません。"
                f"既定の場所は {DEFAULT_SCRIPT} です。別の場所にあるときは、環境変数 AUTO_COLOR_BATCH_SCRIPT か "
                f"{os.path.join(_config.data_dir(), CONFIG_NAME)} の script に書いてください。")
    if python is None:
        return "自動補正に使う Python（torch 入り）が見つかりません。AUTO_COLOR_BATCH_PYTHON か auto_color.json の python で指定してください。"
    return None


def write_list_file(paths) -> str:
    """パスを1行1件で書いた一時ファイル（コマンドラインの長さ制限を避ける）。呼び出し側が終わったら消す。"""
    fd, name = tempfile.mkstemp(prefix="auto_color_list_", suffix=".txt")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write("\n".join(os.fspath(p) for p in paths) + "\n")
    return name


def build_apply_command(python: str, script: str, list_file: str, overwrite: bool = False,
                        dry_run: bool = False) -> list[str]:
    cmd = [python, "-u", script, "--json-progress", "--list", list_file]
    if overwrite:
        cmd.append("--overwrite")
    if dry_run:
        cmd.append("--dry-run")
    return cmd


def build_undo_command(python: str, script: str, undo_file: str = "latest") -> list[str]:
    return [python, "-u", script, "--json-progress", "--undo", undo_file]


class BatchJob:
    """batch_apply.py を起動して、進捗の1行1JSONを on_event(辞書) へ渡す（読み取りは別スレッド）。

    on_event / on_exit は読み取りスレッドから呼ばれる（Qt なら signal.emit で本体スレッドへ渡すこと）。
    on_exit(終了コード, 標準エラーの末尾) は必ず1回呼ばれる。cancel() は子プロセスを止める
    （1枚ごとに完結して書き、書く前に取り消し用の控えを残す作りなので、いつ止めても戻せる）。"""

    def __init__(self, cmd: list[str], on_event, on_exit):
        self.cmd, self.on_event, self.on_exit = cmd, on_event, on_exit
        self.cancelled = False
        self._proc: subprocess.Popen | None = None
        self._err = tempfile.TemporaryFile()
        self._thread: threading.Thread | None = None

    def start(self):
        self._proc = subprocess.Popen(self.cmd, stdout=subprocess.PIPE, stderr=self._err, stdin=subprocess.DEVNULL,
                                      creationflags=CREATE_NO_WINDOW)
        self._thread = threading.Thread(target=self._read, daemon=True)
        self._thread.start()

    def _read(self):
        proc = self._proc
        try:
            for raw in proc.stdout:
                line = raw.decode("utf-8", "replace").strip()
                if not line.startswith("{"):
                    continue
                try:
                    ev = json.loads(line)
                except ValueError:
                    continue
                try:
                    self.on_event(ev)
                except Exception:  # noqa: BLE001  表示側の失敗で読み取りを止めない
                    pass
        finally:
            code = proc.wait()
            tail = ""
            try:
                self._err.seek(0)
                tail = self._err.read()[-2000:].decode("utf-8", "replace")
                self._err.close()
            except Exception:  # noqa: BLE001
                pass
            try:
                self.on_exit(code, tail)
            except Exception:  # noqa: BLE001
                pass

    def cancel(self):
        self.cancelled = True
        proc = self._proc
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
            except OSError:
                pass

    def running(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def join(self, timeout: float | None = None):
        if self._thread is not None:
            self._thread.join(timeout)


def summarize(counts: dict) -> str:
    """end イベントの集計を1行の日本語にする。"""
    parts = [f"補正を付けた {counts.get('done', 0)}枚"]
    if counts.get("skipped"):
        parts.append(f"スキップ {counts['skipped']}枚")
    if counts.get("faceless"):
        parts.append(f"顔なし（方式3のみ）{counts['faceless']}枚")
    if counts.get("failed"):
        parts.append(f"失敗 {counts['failed']}枚")
    return "・".join(parts)


# 一括適用の対象にする拡張子（auto_color_proto の IMAGE_EXT と同じ）
IMAGE_EXT = frozenset({".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff", ".heic", ".heif"})
