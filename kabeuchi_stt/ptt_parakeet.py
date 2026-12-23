# -*- coding: utf-8 -*-
"""NVIDIA Parakeet（日本語）で認識する（ptt.py 用。無ければ使わない）。

部品 sherpa-onnx（pip）と、model_dir の parakeet-ja フォルダ（model.int8.onnx と tokens.txt）がそろっているときだけ使う。
元のモデルは nvidia/parakeet-tdt_ctc-0.6b-ja（CC-BY-4.0）。

実測（2026-12-24、この PC）: 1区切り約0.5秒で、Whisper small（約2.6秒）より速く、聞き違いも少ない。ただし、話の途中に間があると、
文を黙って落とすことがある（音を長くまとめるほど増える。20秒で半分近く消えた例がある）。そこで、短い区切りで使い、仕上げは
Whisper と照らし合わせて、落とした疑いのある区切りだけ Whisper の結果を使う（reconcile）。
"""
from __future__ import annotations

import difflib
import re
import threading
import unicodedata
from pathlib import Path

FOLDER = "parakeet-ja"
DROPPED = 5       # Whisper にだけ、これ以上の文字が1か所に続けてあれば、落としたとみなす


def find_model(model_dir) -> Path | None:
    folder = Path(model_dir) / FOLDER
    return folder if (folder / "model.int8.onnx").exists() and (folder / "tokens.txt").exists() else None


def tidy(text: str) -> str:
    """Parakeet は英字を小文字で、文の切れ目を「、」で返しやすいので、整える。"""
    text = " ".join((text or "").split()).replace("?", "？").replace("!", "！")
    text = re.sub(r"(?<![A-Za-z])[a-z]{2,3}(?![A-Za-z])", lambda m: m.group().upper(), text)       # ai → AI
    return re.sub(r"(です|ます|でした|ました|ません|ですね|ますね)(、|$)", r"\1。", text)


def _plain(text: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKC", text).lower() if unicodedata.category(c)[0] not in "PSZC")


def reconcile(quick: str, careful: str) -> str:
    """Parakeet（quick）と Whisper（careful）の、どちらを使うか。"""
    a, b = _plain(quick), _plain(careful)
    if not a or not b:
        return quick or careful
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if tag in ("insert", "replace") and (j2 - j1) - (i2 - i1) >= DROPPED:
            return careful
    return quick


def load(model_dir, threads: int = 4):
    """認識する関数（int16 の音 → 文字）。使えなければ None。"""
    folder = find_model(model_dir)
    if folder is None:
        return None
    try:
        import sherpa_onnx
    except ImportError:
        return None
    import numpy as np
    model = sherpa_onnx.OfflineRecognizer.from_nemo_ctc(
        model=str(folder / "model.int8.onnx"), tokens=str(folder / "tokens.txt"), num_threads=threads)
    lock = threading.Lock()
    pad = np.zeros(8000, dtype=np.float32)          # 前後に無音を足すと、端の言葉が欠けにくい

    def recognize(audio) -> str:
        stream = model.create_stream()
        stream.accept_waveform(16000, np.concatenate([pad, audio.astype(np.float32) / 32768.0, pad]))
        with lock:
            model.decode_stream(stream)
        return tidy(stream.result.text)

    return recognize
