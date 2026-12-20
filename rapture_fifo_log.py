# rapture_fifo_log.py
# Rapture FIFO 貼り付けの動きを、貼るたびに1行で rapture_fifo.log へ残す診断ログ。
#
# 「9枚撮って FIFO したら7枚しか貼れなかった」のような報告で、どこで取りこぼしたか
# (Ctrl+V を捨てた・読めなかった・送れなかった)を後から見分けるためのもの。
# 書くのは本体(フックスレッドとメインスレッドの両方から呼ばれるのでロックで守る)。
# 画像の中身や個人情報は書かない(コマの連番とミリ秒の数字、理由の名前だけ)。
# rapture_timing.log と同じ置き場(アプリのフォルダ)・同じ流儀: 追記だけ、失敗しても何もしない
# (ログのせいで貼り付けが止まっては本末転倒)。Qt に依存しない。
# サイズ上限を超えたら .1 → .2 と世代をずらして新しく始める(.gitignore の *.log に合う名前)。
import os
import threading
from datetime import datetime
from pathlib import Path

LOG_PATH = Path(__file__).resolve().parent / "rapture_fifo.log"
MAX_BYTES = 256 * 1024
GENERATIONS = 2

_lock = threading.Lock()


def _rotate(target: Path, max_bytes: int, generations: int) -> None:
    try:
        if target.stat().st_size <= max_bytes:
            return
    except OSError:
        return
    # 古い世代から順にずらす: .2 を捨て、.1 → .2、本体 → .1
    for n in range(generations, 0, -1):
        older = target.with_name(f"{target.name}.{n}")
        newer = target if n == 1 else target.with_name(f"{target.name}.{n - 1}")
        try:
            if newer.exists():
                os.replace(newer, older)
        except OSError:
            pass


def write(kind: str, fields: dict = None, path=None, max_bytes: int = None, generations: int = None,
          now=None) -> None:
    """1行追記する。kind は事象の名前(start / paste / drop ...)、fields は 名前→値 の並び。例外は投げない。"""
    try:
        target = Path(path) if path is not None else LOG_PATH
        stamp = now if now is not None else datetime.now()
        parts = [f"{stamp:%Y-%m-%d %H:%M:%S}.{stamp.microsecond // 1000:03d}", str(kind)]
        for key, value in (fields or {}).items():
            text = str(value).replace("\n", " ").replace("\r", " ")
            parts.append(f"{key}={text}")
        line = " ".join(parts) + "\n"
        with _lock:
            _rotate(target, MAX_BYTES if max_bytes is None else max_bytes,
                    GENERATIONS if generations is None else generations)
            with open(target, "a", encoding="utf-8", newline="") as f:
                f.write(line)
    except Exception:  # noqa: BLE001  ログの失敗で貼り付けを止めない
        pass
