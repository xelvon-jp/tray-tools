# beep.py
# 音を1つ鳴らすだけの部品。トレイアイコンは持たない(keep_awake.py と同じ立ち位置)。
#
# トーストより強い合図が要る場面がある。画面を見ていない・別のウィンドウを見ている
# ときでも、音なら気づける。長い処理の終わりや失敗を外から知らせる用。
#
# winsound.MessageBeep はシステムの「イベントの音」を鳴らして即座に戻る(非同期)。
# winsound.Beep(周波数, 長さ) は鳴り終わるまで戻らないので使わない——Qt のメインスレッドを
# その間だけ止めてしまう。音の種類はOSのサウンド設定に従うので、ユーザーが消していれば
# 鳴らない(それでよい。こちらで音量やデバイスを勝手に触らない)。
import sys
import winsound

# 外から名前で選べる音。値は user32 の MessageBeep に渡す uType。
# 名前は「何を知らせたいか」で付ける(どのシステム音かではなく)。
KINDS = {
    "ok": winsound.MB_OK,                    # 区切り。いちばん軽い
    "done": winsound.MB_ICONASTERISK,        # 完了(情報音)
    "warn": winsound.MB_ICONEXCLAMATION,     # 警告
    "error": winsound.MB_ICONHAND,           # 失敗
    "ask": winsound.MB_ICONQUESTION,         # 確認待ち
}
DEFAULT_KIND = "done"


def kind_names() -> str:
    """選べる名前を並べた文字列。引数を間違えたときに返す案内用。"""
    return " / ".join(KINDS)


def play(kind: str = DEFAULT_KIND) -> bool:
    """音を1つ鳴らす。知らない名前なら鳴らさずに False。

    外から叩かれる口から呼ばれるので、想定外の引数は「何もしない」に倒す
    (勝手に別の音を鳴らすと、何を知らせたのか分からなくなる)。
    例外は投げない——PySide6 はスロットから例外が抜けると常駐アプリごと終了する。"""
    uType = KINDS.get((kind or DEFAULT_KIND).strip().lower())
    if uType is None:
        return False
    try:
        winsound.MessageBeep(uType)
        return True
    except RuntimeError as e:
        print(f"[tray-tools] 音を鳴らせません: {e}", file=sys.stderr)
        return False


# ---------------------------------------------------------------
# 決めた機器にも鳴らす(既定の出力がモニター等でも、耳元で気づけるように)
# ---------------------------------------------------------------
# (周波数, 長さ秒) の並び。周波数 0 は無音。
_TONES = {
    "error": ((880, 0.14), (0, 0.05), (660, 0.22)),
    "ask": ((880, 0.12), (0, 0.06), (1175, 0.16)),
}
_TONE_DEFAULT = ((880, 0.18),)
_playing = []       # 鳴り終わるまで捨てられないよう持っておく


def tone_samples(kind, rate):
    """合図の音の波形(-1〜1 の並び)。頭と尻は短くならして雑音を防ぐ。"""
    import math
    out = []
    for freq, seconds in _TONES.get(kind, _TONE_DEFAULT):
        count = int(rate * seconds)
        edge = max(1, int(rate * 0.008))
        for i in range(count):
            gain = min(1.0, i / edge, (count - i) / edge)
            out.append(0.35 * gain * math.sin(2 * math.pi * freq * i / rate)
                       if freq else 0.0)
    return out


def pick_device(names, default_name, wanted):
    """追加で鳴らす機器の番号。無い・すでに既定の出力なら None。

    wanted は名前の一部でよい(「Loop120」など)。"""
    wanted = (wanted or "").strip().lower()
    if not wanted or wanted in (default_name or "").lower():
        return None
    return next((i for i, name in enumerate(names)
                 if wanted in name.lower()), None)


def play_also_on(kind, wanted, volume=1.0) -> bool:
    """既定の出力とは別に、名前に wanted を含む機器でも鳴らす。

    Windows の出力先の設定は変えない。鳴らしたら True。つながって
    いないとき・既定の出力がその機器のときは何もしない。"""
    if not wanted:
        return False
    try:
        import array

        from PySide6.QtCore import QBuffer, QByteArray, QIODevice
        from PySide6.QtMultimedia import (QAudio, QAudioFormat, QAudioSink,
                                          QMediaDevices)
        devices = QMediaDevices.audioOutputs()
        index = pick_device(
            [d.description() for d in devices],
            QMediaDevices.defaultAudioOutput().description(), wanted)
        if index is None:
            return False
        fmt = devices[index].preferredFormat()
        fmt.setSampleFormat(QAudioFormat.SampleFormat.Int16)
        channels = fmt.channelCount()
        pcm = array.array("h")
        for value in tone_samples(kind, fmt.sampleRate()):
            pcm.extend([int(value * 32767)] * channels)
        sink = QAudioSink(devices[index], fmt)
        sink.setVolume(volume)
        buffer = QBuffer(sink)
        buffer.setData(QByteArray(pcm.tobytes()))
        buffer.open(QIODevice.OpenModeFlag.ReadOnly)
        entry = (sink, buffer)

        def done(state):
            if state in (QAudio.State.IdleState, QAudio.State.StoppedState) \
                    and entry in _playing:
                _playing.remove(entry)
                sink.stop()
                sink.deleteLater()

        _playing.append(entry)
        sink.stateChanged.connect(done)
        sink.start(buffer)
        return True
    except Exception as e:  # noqa: BLE001  音のために常駐を落とさない
        print(f"[tray-tools] {wanted} で音を鳴らせません: {e}",
              file=sys.stderr)
        return False
