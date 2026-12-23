# main.py
# tray-tools エントリポイント。QApplication起動・設定読込・Feature登録・ホットキー登録を行う。
#
# Featureの定義(ダックタイピングで十分なので抽象基底クラスは作らない):
#   Feature = トレイアイコンを1つ所有するもの。
#   - コンストラクタ __init__(self, app_settings, settings_path) で QSystemTrayIcon を
#     1つ構築して self.tray_icon に保持する
#   - hotkeys() メソッドで {"設定キー名": 呼び出す関数} の辞書を返す(不要なら空辞書)
#
# 機能を足すときにFeatureを増やすのは「アイコンの見た目を占有する状態」を持つ場合だけに限る。
# 単発の動作はアイコンを増やさず、既存Featureのメニュー項目にする。アイコンを持たない能力は
# 普通のモジュール(color_picker.py / keep_awake.py など)として書き、Featureがそれを呼ぶ。
import ctypes
import faulthandler
import gc
import json
import os
import subprocess
import sys
import threading
import traceback
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QObject, QRect, QTimer, Signal
from PySide6.QtGui import QIcon
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import QApplication

import action_log
import safe_input
import window_list
import beep
import capture_grab
import com_gc_probe
import errlog
import pushover
import remote_capture
import settings as settings_module
from feature_audio import AudioFeature
from feature_screen import ScreenFeature
from hotkeys import init_keyboard, setup_hotkeys
from toast import show_toast
# 窓の出ない実行ファイルの割り出しと、親から切り離して起動するフラグを再起動でも使う。
from traytools_send import (
    CREATE_NEW_PROCESS_GROUP,
    DETACHED_PROCESS,
    pythonw_executable,
)

# トレイアイコンは音声用と画面用の2つだけ。増やさない方針(上のFeatureの定義を参照)。
FEATURE_CLASSES = [AudioFeature, ScreenFeature]

# 多重起動の検出に使うローカルソケット名。スタートアップからの自動起動に加えて
# ショートカットを手動で叩くと二重に立ち上がり、トレイアイコンが2組並ぶうえ
# グローバルホットキーが二重登録されて競合するため防ぐ。
#
# この待ち受けは外部からのコマンド受付も兼ねる(Windowsでは \\.\pipe\<この名前> という
# 名前付きパイプになる)。接続してきた側が {"command": ..., "args": [...]} のUTF-8 JSONを
# 1行書けば、常駐中のこちらがその機能を開く。あふｗから呼ぶ traytools_send.py がその客。
# 何も書かずに切れた場合は従来どおり「二重起動しようとした」とみなす。
SINGLE_INSTANCE_KEY = "traytools.single-instance"

# コマンドの読み取り待ち時間(ms)。相手は接続直後に1行書いて終わる作りなので短くてよい。
# ここで待ちすぎると、ただの二重起動のときにトーストが遅れる。
COMMAND_READ_TIMEOUT_MS = 300

# ---------------------------------------------------------------
# 応答(この口は双方向)
# ---------------------------------------------------------------
# 以前この口は一方向で、送った側は結果を受け取れなかった。予約が入ったのか引数を
# 間違えて無視されたのかが分からず、「エラーが出ていないから多分成功」という確かめ方しか
# できなかった(action_log.py 冒頭を参照)。いまは1接続につき1つ応答を返す。
#
# 【応答の形式】UTF-8 のテキスト。
#   1行目 : "OK" で始まれば成功、"ERR" で始まれば失敗。後ろに1行の要約が付くことがある
#   2行目〜: 本文(status / log のように中身を返すコマンドだけ)
#   最後まで書いたら切断するので、受け取る側はEOFまで読めばよい
#
# 応答を読まずに切る客(この機能を足す前の traytools_send.py、あふｗからの呼び出し)が
# 居ても壊れないこと。QLocalSocket への書き込みは相手が居なくても例外にならず -1 を
# 返すだけなので、こちらは何事もなく次へ進む。
REPLY_ENCODING = "utf-8"
# 応答を書き切るまで待つ上限(ms)。名前付きパイプ相手なので普通は一瞬で終わる。
REPLY_WRITE_TIMEOUT_MS = 1000
# ハンドラが応答を返さないまま放置した接続を回収するまでの時間(ms)。
# Pushover の送信(最長10秒)より長くしておくこと。
REPLY_DEADLINE_MS = 20000
# 応答を書いたあと、切断が完了しなかった場合に後片付けするまでの猶予(ms)。
REPLY_CLOSE_GRACE_MS = 2000

# 応答待ちの接続。ローカル変数だけで持つとGCで消え、応答が返らなくなる。
_pending_replies = set()

# log コマンドが一度に返す行数の上限。ここを無制限にすると、うっかり大きな数を
# 渡したときに応答が数百KBになる(パイプの向こうで詰まる)。
MAX_LOG_LINES = 500
DEFAULT_LOG_LINES = 20

# notify で出すトーストの上限。長い文字列がそのまま来ると画面いっぱいの板になる。
MAX_NOTIFY_CHARS = 300

# 通常起動(TrayTools.lnk)は pythonw.exe なので、コンソールに出した例外は誰も見られない。
# 落ちた理由を後から追えるようにファイルへ残す。
ERROR_LOG_PATH = Path(__file__).resolve().parent / "error.log"
# ctypes/COM の先で落ちた瞬間のスタック。error.log と分けるのは、こちらが
# シグナルハンドラから書かれるため(通常のログと混ざると読みにくい)。
CRASH_LOG_PATH = Path(__file__).resolve().parent / "crash.log"
_crash_log_file = None


def log_exception(where: str) -> str:
    """直前の例外をログに追記し、トースト用の短い1行を返す。

    ログを書けない状況(ディスク不調など)でも、ここで新たな例外を投げないこと。
    そもそも例外処理の途中で呼ばれる関数なので、ここで落ちると元の原因が消える。"""
    text = traceback.format_exc()
    try:
        with open(ERROR_LOG_PATH, "a", encoding="utf-8") as f:
            f.write(f"\n===== {datetime.now():%Y-%m-%d %H:%M:%S} {where} =====\n{text}")
    except OSError:
        pass
    print(text, file=sys.stderr)
    exc_type, exc_value = sys.exc_info()[:2]
    return f"{exc_type.__name__}: {exc_value}" if exc_type else "unknown error"


# 先着を決める名前付きミューテックス。Local\\ 配下はログオンセッションごとに分かれるので、
# 別ユーザーが同時に使っても互いを弾かない。
SINGLE_INSTANCE_MUTEX = r"Local\traytools.single-instance"
ERROR_ALREADY_EXISTS = 183

# 握っているハンドル。プロセスが終わればOSが必ず手放すので、後始末を書き忘れても
# ロックが残り続けることはない(前回クラッシュ後に起動できなくなる、が起きない)。
_instance_mutex = None


def _acquire_single_instance() -> bool:
    """先着なら True。すでに誰か居るなら False。

    【なぜ QLocalServer で判定しないのか】
    元は「待ち受けに接続できるか調べる → 誰も居なければ自分が listen する」だった。
    これには2つ穴がある。

    1. **検査と確保の間に隙間がある。** 同時に起動した2つが両方「誰も居ない」と
       判断して、両方とも起動してしまう。実際 17ms 差で2つ立ち上がっていた
       (トレイの再起動と、待ち受けが消えている隙に traytools_send が本体を
        起こす経路が重なると起きる)。
    2. **Windows では listen が排他にならない。** 名前付きパイプは同じ名前で
       複数のサーバインスタンスを作れる。実測でも、別プロセスが待ち受けている
       名前に対して listen() が True を返した。つまり「立てられたから自分が
       先着」という判定自体が成り立たない。

    CreateMutexW は作成と「既にあったか」の判定が1回のシステムコールで済むので、
    隙間が無い。判定に使えるのはこちら。"""
    global _instance_mutex
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_bool, ctypes.c_wchar_p]
        kernel32.CreateMutexW.restype = ctypes.c_void_p
        handle = kernel32.CreateMutexW(None, False, SINGLE_INSTANCE_MUTEX)
        already = ctypes.get_last_error() == ERROR_ALREADY_EXISTS
    except OSError:
        # 判定できないなら起動を通す。ロック機構の不調でアプリが使えなくなる方が困る。
        return True
    if not handle:
        return True
    if already:
        kernel32.CloseHandle(ctypes.c_void_p(handle))
        return False
    _instance_mutex = handle
    return True


def _release_single_instance() -> None:
    """先着の権利を手放す。再起動で自分の後継を起こす直前に呼ぶ。"""
    global _instance_mutex
    if _instance_mutex:
        try:
            ctypes.windll.kernel32.CloseHandle(ctypes.c_void_p(_instance_mutex))
        except OSError:
            pass
        _instance_mutex = None


def _start_command_listener():
    """外部コマンドを受ける待ち受けを立てる。戻り値は呼び出し側で参照を保持すること。

    **これは単一起動の判定には使わない**(上の理由で判定にならない)。あふｗ・フック・
    MCP から来るコマンドを受けるためだけの口。listen に失敗しても起動は止めない
    (外部コマンドが使えなくなるだけで、常駐そのものは使えるため)。"""
    # 前回クラッシュで終わるとソケットが残ることがある(Unix系)。先着なのは
    # ミューテックスで確認済みなので、残骸は消してから立ててよい。
    QLocalServer.removeServer(SINGLE_INSTANCE_KEY)
    server = QLocalServer()
    server.listen(SINGLE_INSTANCE_KEY)
    return server


def _read_command(socket):
    """接続してきた相手が書いた1行のJSONを (command, args) で返す。読めなければ (None, [])。

    素の名前付きパイプから書かれるため、行の途中で届くことも複数行来ることもありうる。
    最初の1行だけを見て、残りは捨てる(コマンドは1接続1つと決めている)。"""
    if not socket.waitForReadyRead(COMMAND_READ_TIMEOUT_MS):
        return None, []
    raw = bytes(socket.readAll().data())
    try:
        payload = json.loads(raw.decode("utf-8").splitlines()[0])
        command = payload["command"]
    except (UnicodeDecodeError, ValueError, IndexError, TypeError, KeyError) as e:
        print(f"[tray-tools] コマンドを解釈できません: {e}", file=sys.stderr)
        return None, []
    args = payload.get("args") or []
    return command, args if isinstance(args, list) else []


class _Reply(QObject):
    """1接続ぶんの応答を書いて切る係。1回だけ書けて、2回目以降は黙って捨てる。

    呼び出しはシグナルを経由する。Pushover の送信のようにネットワークを待つ処理は
    別スレッドで走らせる(Qtのメインスレッドを塞ぐと常駐全体が固まる)ので、応答を
    出すのが別スレッドになりうる。ソケットに触ってよいのは作ったスレッドだけなので、
    ここで必ずメインスレッドへ渡し直す(この QObject はメインスレッドで作られるため、
    別スレッドからの emit はキュー接続になる)。"""

    ready = Signal(str)

    def __init__(self, socket):
        super().__init__()
        self._socket = socket
        self._finished = False
        self._sent = False
        self.ready.connect(self._write)
        # ハンドラが応答を返さないまま忘れても、接続を開いたままにしない。
        self._deadline = QTimer(self)
        self._deadline.setSingleShot(True)
        self._deadline.timeout.connect(self._on_deadline)
        self._deadline.start(REPLY_DEADLINE_MS)
        _pending_replies.add(self)

    def __call__(self, text: str) -> None:
        """応答を出す。別スレッドから呼んでよい唯一の入口。"""
        self.ready.emit(text)

    def extend_deadline(self, ms: int) -> None:
        """応答期限を ms に延ばす(人の操作を待つ口用)。メインスレッドから呼ぶこと。"""
        if not self._sent:
            self._deadline.start(ms)

    def _on_deadline(self) -> None:
        self._write("ERR 応答が返りませんでした（タイムアウト）")

    def _write(self, text: str) -> None:
        if self._sent:
            return  # 1接続1応答。重ねて呼ばれても最初の1つだけ
        self._sent = True
        self._deadline.stop()
        try:
            data = ((text or "OK").rstrip("\r\n") + "\n").encode(REPLY_ENCODING, "replace")
            # 応答を読まずに切る客が居る。相手が既に居なくても write は例外を投げず
            # -1 を返すだけなので、戻り値は見ずにそのまま切断へ進む。
            self._socket.write(data)
            self._socket.flush()
            self._socket.waitForBytesWritten(REPLY_WRITE_TIMEOUT_MS)
            self._socket.disconnectFromServer()
        except Exception:
            log_exception("応答の書き込み")
        if self._socket.state() == QLocalSocket.UnconnectedState:
            self._finish()
        else:
            # 書き終わるまで待ってから切れる(disconnectFromServer の作法)。
            # それでも切れないときのために猶予付きで後片付けする。
            self._socket.disconnected.connect(self._finish)
            QTimer.singleShot(REPLY_CLOSE_GRACE_MS, self._finish)

    def _finish(self) -> None:
        if self._finished:
            return
        self._finished = True
        try:
            self._socket.close()
        except Exception:
            pass
        _pending_replies.discard(self)
        self.deleteLater()


def _handle_connection(server, command_handlers):
    socket = server.nextPendingConnection()
    if socket is None:
        return
    # ソケットはここでは閉じない。応答を書いてから切るのは _Reply の仕事で、
    # ハンドラが別スレッドを使う場合はこの関数を抜けたあとに書かれる。
    reply = _Reply(socket)
    try:
        command, args = _read_command(socket)
    except Exception:
        summary = log_exception("コマンドの読み取り")
        reply(f"ERR {summary}")
        return

    if command is None:
        # 何も書かずに切れた＝コマンドではなく二重起動。2つ目の起動は黙って終わるだけ
        # なので、「クリックしたのに何も起きない」と見えないようこちらから知らせる。
        show_toast("tray-tools\nすでに起動しています")
        reply("ERR コマンドが書かれませんでした（二重起動として扱いました）")
        return

    handler = command_handlers.get(command)
    if handler is None:
        show_toast(f"tray-tools\n知らないコマンドです\n{command}")
        reply(f"ERR 知らないコマンドです: {command}\n使えるのは: "
              + " / ".join(sorted(command_handlers)))
        return

    # ここは外部(あふｗ等)から叩かれる入口。Qtのスロット内で例外を投げ切ると
    # 常駐アプリごと落ちるため、必ず受け止める。pythonw起動では標準エラーが
    # どこにも出ないので、内容はトーストと error.log の両方に残す。
    try:
        handler(args, reply)
    except Exception:
        summary = log_exception(f"command={command} args={args}")
        show_toast(f"tray-tools\nコマンドの実行に失敗しました\n{summary}")
        reply(f"ERR {summary}")


def _build_command_handlers(features) -> dict:
    """外部から叩けるコマンドの表を作る。値は (args, reply) を受け取る関数。

    reply は1接続につき1回だけ呼べる応答の口(_Reply)。同期で済むコマンドはその場で
    呼び、Pushover のように待ちの入るものは別スレッドの終わりに呼ぶ。

    【この表を増やすときの線引き】
    ここは外から叩ける口で、増やすほど誤操作の被害が広がる。足してよいのは
    「常駐しているこのプロセスでなければできないこと」だけ。アプリの起動・ファイル操作の
    たぐいは足さない——呼ぶ側が直接できるので、わざわざ常駐を経由させる利点が無く、
    口を通る危険だけが増える。

    ウインドウの参照は main() ではなく ScreenFeature に持たせている。同じピッカーを
    トレイメニューとホットキーからも開けるので、「開いていたら前面に呼び戻す」判定も
    含めて開閉の管理は1か所(ScreenFeature)に置きたい。main() 側にリストを持つと
    同じ窓を二重に開けてしまう。"""
    screen = next((f for f in features if isinstance(f, ScreenFeature)), None)
    if screen is None:
        return {}
    return {
        # あふｗから $P(カレントパス)を渡して呼ぶ。パスが無ければ登録なしで一覧だけ出す。
        "bookmark": lambda args, reply: _bookmark_command(screen, args, reply),
        # あふｗの統合ピッカー(! モード)から、機能の実行だけを常駐に頼む。
        # 機能は常駐のプロセスでしか実行できないので、この口に載せる
        # (「常駐でなければできないこと」の線引きどおり)。引数は項目キー1つ。
        #
        #   traytools_send.py feature calculator
        "feature": lambda args, reply: reply(_feature_command(screen, args)),
        # タスクバーに固定した EDDy のボタン(eddy_launch.py)から。EDDy の窓は常駐の中で
        # 開くので、この口に載せる。ファイルは受け取らない(開くだけ)。
        "eddy": lambda args, reply: reply(_eddy_command(screen)),
        # スリープ抑止の入切。長い処理を外から回すとき、始める前に掛けて終わったら
        # 外す、という使い方ができる(席を外している間に寝られると処理が止まるため)。
        #
        #   traytools_send.py keep-awake on        無期限
        #   traytools_send.py keep-awake on 90     90分だけ
        #   traytools_send.py keep-awake off       解除
        "keep-awake": lambda args, reply: reply(_keep_awake_command(screen, args)),
        # PCをスリープさせる。長い処理を回し終えたあとに寝かせる用。
        #
        #   traytools_send.py sleep                    すぐ(猶予のあと)
        #   traytools_send.py sleep 1800               30分後
        #   traytools_send.py sleep 1800 hibernate     30分後に休止状態
        #   traytools_send.py sleep cancel             予約を取り消す
        #
        # 予約の時刻になってもすぐには寝ず、声を掛けてから少し待つ。予約を忘れて
        # 作業している最中に落ちると、開いているものが道連れになるため。
        "sleep": lambda args, reply: reply(_sleep_command(screen, args)),
        # いま何が起きているかを返す。抑止・予約・ミラー・付箋の枚数。
        #
        #   traytools_send.py status
        "status": lambda args, reply: reply("OK\n" + screen.status_text()),
        # 明日の自分へメモの書く窓を開く。PC を落とすスクリプトから呼ぶ想定で、
        # 既定では窓が閉じるまで応答を返さない(スクリプトは応答が返ってから
        # シャットダウンを続けられる)。nowait を付けると開いてすぐ返す。
        # 窓を出すのは常駐のプロセスでなければできないので、この口に載せる。
        #
        #   traytools_send.py tomorrow-memo           窓を開き、閉じるまで待つ
        #   traytools_send.py tomorrow-memo nowait    窓を開いてすぐ返す
        "tomorrow-memo": lambda args, reply: _tomorrow_memo_command(screen, args, reply),
        # スクリプト実行パネルを開く。窓自体は別プロセスだが、起こすのは
        # 常駐の作法(script_runner_launch)にそろえるため、この口に載せる。
        #
        #   traytools_send.py script-runner
        "script-runner": lambda args, reply: reply(_script_runner_command(screen)),
        # スクリプト実行パネルを、新しいコードで開き直してもらう。更新で
        # ディスクのコードが新しくなっても、開いているパネルは古いコード
        # のままなので、乗り換える口が要る。パネル側が寝かせ役を置いて
        # 閉じ、後継が新しいコードで上がる(script_runner_launch)。
        #
        #   traytools_send.py script-runner-restart
        "script-runner-restart": lambda args, reply: reply(_script_runner_restart_command(screen)),
        # 操作ログの末尾を読む。既定20行、引数で行数を指定できる。
        #
        #   traytools_send.py log 50
        "log": lambda args, reply: reply(_log_command(args)),
        # 可視の最上位窓を1窓1行で返す(読み取り専用。移動・前面化・入力はしない)。
        #
        #   traytools_send.py windows [exe=名前] [title=文字列] [--all]
        #
        # 矩形は capture と同じ論理座標なので、そのまま --region や --window の判断に使える。
        # 論理座標への変換に Qt の画面情報が要るので、常駐に載せている。
        "windows": lambda args, reply: reply(_windows_command(args)),
        # 窓を崩さない入力(computer-use の代わり)。対象窓(exe名 or hwnd)が前面にあるときだけ
        # SendInput で送る。前面化・移動・サイズ変更はしない。違えば送らず理由を返す。
        #
        #   traytools_send.py click --window=chrome 100 200 [--right] [--double] [--dry]
        #   traytools_send.py key --window=chrome ctrl+r [--dry]
        #   traytools_send.py type --window=chrome "本文" [--dry]
        "click": lambda args, reply: _input_dispatch(screen, "click", args, reply),
        "key": lambda args, reply: _input_dispatch(screen, "key", args, reply),
        "type": lambda args, reply: _input_dispatch(screen, "type", args, reply),
        # トーストを1枚出す。長い処理の節目を知らせる用。
        #
        #   traytools_send.py notify "変換が終わりました"
        "notify": lambda args, reply: reply(_notify_command(args)),
        # 音を1つ鳴らす。トーストより強い合図(画面を見ていなくても気づける)。
        #
        #   traytools_send.py beep done
        "beep": lambda args, reply: reply(_beep_command(args)),
        # スマホへプッシュ通知。席を外していても届く。
        #
        #   traytools_send.py pushover "変換が終わりました" --title 変換 --priority 1
        "pushover": lambda args, reply: _pushover_command(args, reply),
        # 画面を1枚撮ってファイルに保存し、そのパスを返す。
        #
        #   traytools_send.py capture        画面全体(仮想デスクトップ)
        #   traytools_send.py capture 2      2番目の画面だけ
        #
        # 「常駐でなければできないこと」に当たるので載せている。mss のインスタンスを
        # 都度作ると COM/GC 衝突で落ちるため(2026-08-28 に8回)、必ず常駐が抱えている
        # capture_grab._sct() を通す必要がある。呼ぶ側が自前で撮る道は無い。
        #
        # 画像そのものは返さない。この口の応答は1行のテキストで、画像を載せるなら
        # base64 で数MBを流すことになる。保存してパスを返せば、読む側は普通に
        # ファイルを開けばよい(保存先は capture.save_folder と同じ)。
        #
        # 範囲を指定して撮る口(後方互換。引数なし・画面番号だけの呼び方は従来どおり)。
        #   traytools_send.py capture --region=x,y,w,h   仮想デスクトップの論理座標の矩形だけ
        #   traytools_send.py capture --select           ドラッグで範囲を選んでもらい、その範囲を撮る
        #   traytools_send.py capture --window=chrome    その窓(exe名 or hwnd)の矩形だけ。窓は動かさない・前面化しない
        #     最小化ならERR。重なる窓があれば応答に「重なり: …」を付ける。同じexeが複数なら一覧を返す
        # --select は人の操作を待つので応答が遅れる(キャンセル・無操作60秒で撮らずに返る)。
        "capture": lambda args, reply: _capture_dispatch(screen, args, reply),
        # Copilot アプリを相手にした疑似エージェントループ。
        #
        #   traytools_send.py agent-loop start <お題ファイル> [--auto] [--max N]
        #   traytools_send.py agent-loop status
        #   traytools_send.py agent-loop cancel
        #   traytools_send.py agent-loop stop-if-cancelled  （内部用）
        #
        # 【なぜ常駐に載せるのか】
        # - 1周ぶん十数秒 × 数周 = 数分の非同期処理を持ち回るのに、外の呼び出し側で
        #   待つ形にすると使い勝手が悪い。常駐に投げっぱなしにできると便利。
        # - status で「回っているか」を人にもエージェントにも見せられる。
        # - cancel は「置きっぱなしのフラグ」だけで済むので、実行スレッドの応答性に
        #   関係なく効く(実行スレッドが PowerShell の完了待ちで詰まっていても、
        #   次の周の頭で拾って止まる)。
        # 常駐を起動し直す。**巻き添えが出る状態なら断る**(付箋・画面ミラー・
        # エージェントループ・スリープ予約が生きていたら ERR で返す)。
        # トレイの 🔄 は本人が押すので巻き添えを承知で押せるが、この口を叩くのは
        # たいてい人ではない。判断材料を持たない側に、黙って落とす力を渡さない。
        #
        #   traytools_send.py restart          安全なときだけ再起動
        #   traytools_send.py restart --check  落としてよいかだけ答える
        "restart": lambda args, reply: reply(_restart_command(screen, args)),
        # 状態監視バーの入切。入切がトレイのメニューにしか無く、再起動のたびに人が
        # 押す必要があった。起動時は必ず OFF の決まりは変えず、押す手段だけ増やす。
        #
        #   traytools_send.py copilot-bar on / off / status
        "copilot-bar": lambda args, reply: reply(screen.copilot_bar_command(args)),
        # screen を渡すのを忘れていて、この口からの start は **一度も動いていなかった**
        # (NameError で落ちる)。トレイメニューからの開始は別経路(ScreenFeature)を
        # 通るので、そちらでは表に出ていなかった。状態監視バーの右クリックが初めて
        # ここを通って発覚した。他のコマンドと同じく引数で渡す。
        "agent-loop": lambda args, reply: _agent_loop_command(screen, args, reply),
        # 付箋(別プロセス)から Rapture FIFO(撮った連番を Ctrl+V で順に貼る)の入切・進め方を頼む。
        #
        #   start <一覧のパス> [コマ id] [menu|explicit] / seek <一覧のパス> <コマ id> / stop / refresh [一覧のパス]
        #
        # 「常駐でなければできないこと」に当たるので載せている: Ctrl+V の横取り(V キーを止める
        # keyboard のフック)は、COM と GC の衝突で落ちるため付箋(別プロセス)では使えない。
        # 外から叩ける口なので、読むファイルは専用フォルダ(%LOCALAPPDATA%\traytools\rapture_sessions)
        # 直下の *.json に限る(rapture_fifo_core.is_manifest_path)。MCP には載せない(入力を送る操作)。
        "rapture_fifo": lambda args, reply: reply(screen.rapture_fifo_command(args)),
    }


# メモを書く窓が閉じるのを待つ上限(ms)。就業前に書く想定なので1時間あれば
# 十分に足りる。超えたら窓は開いたまま、応答だけを打ち切って返す(スクリプトが
# シャットダウンを止め続けないため)。
TOMORROW_MEMO_WAIT_MS = 60 * 60 * 1000


def _script_runner_command(screen) -> str:
    """script-runner の入口。パネル(別プロセス)を起こすか、開いていれば
    前に出してもらう。"""
    try:
        screen.start_script_runner()
    except Exception as e:  # noqa: BLE001
        return f"ERR スクリプト実行パネルを開けませんでした ({e})"
    return "OK スクリプト実行パネルを開きました"


def _script_runner_restart_command(screen) -> str:
    """script-runner-restart の入口。開いているパネルに、新しいコードへの
    再開を頼む。開いていなければ普通に開いたことになる。"""
    try:
        result = screen.restart_script_runner()
    except Exception as e:  # noqa: BLE001
        return f"ERR スクリプト実行パネルを再開できませんでした ({e})"
    if result == "sent":
        return "OK スクリプト実行パネルの再開を頼みました"
    if result == "spawned":
        return "OK スクリプト実行パネルを開きました"
    return "ERR スクリプト実行パネルを再開できませんでした"


def _tomorrow_memo_command(screen, args, reply) -> None:
    """tomorrow-memo の入口。既定は窓が閉じるまで応答を遅らせ、nowait の
    ときだけ開いてすぐ返す(capture --select と同じ作法)。"""
    nowait = any(str(a).strip().lower() == "nowait" for a in args)
    if nowait:
        if screen.open_tomorrow_memo():
            reply("OK 明日の自分へメモを開きました")
        else:
            reply("ERR メモの窓を開けませんでした")
        return
    # 人が書く間、既定の応答期限(20秒)で切られないよう、待ちの上限まで延ばす。
    reply.extend_deadline(TOMORROW_MEMO_WAIT_MS + 10000)

    def done():
        reply("OK メモの窓が閉じられました")

    if not screen.open_tomorrow_memo_for_call(done):
        reply("ERR メモの窓を開けませんでした")


def _bookmark_command(screen, args, reply) -> None:
    screen.start_launcher(args[0] if args else None)
    reply("OK フォルダブックマークを開きました")


def _feature_command(screen, args) -> str:
    """外から来た feature の引数を解いて、機能を1つ実行する。

    想定外は「何もしない」に倒し、成否は応答の1行で返す(keep-awake と同じ作法)。
    項目キーの実在と実行可否は ScreenFeature.run_feature_item が判断する。"""
    key = (args[0] if args else "").strip()
    if not key:
        return "ERR 項目キーがありません（何もしませんでした）"
    if screen.run_feature_item(key):
        return f"OK 機能を実行しました: {key}"
    return f"ERR 機能を実行できませんでした: {key}"


def _eddy_command(screen) -> str:
    """EDDy を開く。開いていれば前に出す。"""
    screen.start_text_editor()
    return "OK EDDy を開きました"


def _sleep_command(screen, args) -> str:
    """外から来た sleep の引数を解いて呼び分ける。想定外は「何もしない」に倒す。

    戻り値は応答の1行。「無視された」のか「効いた」のかを送った側が区別できるよう、
    何もしなかったときは ERR で返す(動作は従来どおり何もしない)。"""
    first = (args[0] if args else "").strip().lower()
    if first in ("cancel", "off", "stop", "abort"):
        screen.cancel_sleep(source="external")
        return "OK " + screen.sleep_status()
    # 2つめに hibernate と書けば休止状態。書かなければスリープ。
    hibernate = any(str(a).strip().lower() in ("hibernate", "hiber") for a in args[1:])
    seconds = 0
    if first and first not in ("hibernate", "hiber"):
        try:
            seconds = max(0, int(first))
        except (TypeError, ValueError):
            return f"ERR 秒数を解釈できません: {first}（何もしませんでした）"
    elif first in ("hibernate", "hiber"):
        hibernate = True
    screen.schedule_sleep(seconds, hibernate, source="external")
    return "OK " + screen.sleep_status()


def _keep_awake_command(screen, args) -> str:
    """外から来た keep-awake の引数を解いて呼び分ける。

    引数を間違えても落とさない。外から叩かれる口なので、想定外が来ても
    「何もしない」に倒すほうがよい。戻り値は応答の1行で、掛け終わった実際の状態を返す
    (頼んだとおりになったかは、送った側がこれで確かめられる)。"""
    mode = (args[0] if args else "on").strip().lower()
    if mode in ("off", "0", "false", "stop", "disable"):
        screen.disable_keep_awake(source="external")
        return "OK " + screen.keep_awake_status()
    minutes = None
    if len(args) > 1:
        try:
            minutes = max(1, int(args[1]))
        except (TypeError, ValueError):
            minutes = None
    screen.enable_keep_awake(minutes, source="external")
    return "OK " + screen.keep_awake_status()


CAPTURE_SELECT_TIMEOUT_MS = 60000  # --select で人が選ぶのを待つ上限。超えたら撮らずに戻す


def _parse_capture_args(args):
    """capture の引数を (画面番号の文字列 or None, 矩形 or None, select か, エラー文 or None,
    window の指定文字列 or None) にする。

    従来の `capture [画面番号]` はそのまま通る(先頭の `--` で始まらない引数が画面番号)。
    新しい口は `--region=x,y,w,h` と `--select` と `--window=<exe名 or hwnd>`。どれか1つだけ。"""
    positional = []
    region = None
    select = False
    window = None
    for raw in args:
        text = str(raw).strip()
        if text.startswith("--region="):
            try:
                parts = [int(v) for v in text[len("--region="):].split(",")]
            except ValueError:
                return None, None, False, f"--region を解釈できません: {text}（x,y,width,height の整数）", None
            if len(parts) != 4:
                return None, None, False, f"--region は x,y,width,height の4つです: {text}", None
            if parts[2] <= 0 or parts[3] <= 0:
                return None, None, False, "--region の width と height は 1 以上です", None
            region = QRect(parts[0], parts[1], parts[2], parts[3])
        elif text.startswith("--window="):
            window = text[len("--window="):].strip()
            if not window_list.parse_window_spec(window):
                return None, None, False, "--window には exe名 か hwnd を指定してください", None
        elif text == "--select":
            select = True
        elif text.startswith("--"):
            return None, None, False, f"知らないオプションです: {text}", None
        else:
            positional.append(text)
    modes = sum([region is not None, select, window is not None])
    if modes > 1:
        return None, None, False, "--region / --select / --window は同時に指定できません", None
    if positional and modes:
        return None, None, False, "画面番号と --region/--select/--window は同時に指定できません", None
    return (positional[0] if positional else None), region, select, None, window


def _capture_dispatch(screen, args, reply) -> None:
    """capture の入口。--select だけは人の操作を待つので応答を遅らせ、他は同期で返す。"""
    index_text, region, select, error, _window = _parse_capture_args(args)
    if error:
        reply(f"ERR {error}")
        return
    if select:
        _capture_select(screen, reply)
        return
    reply(_capture_command(screen, args))


def _save_capture(screen, image, label: str) -> str:
    """撮った画像を保存して応答文を作る(画面番号・全画面・範囲指定・選択で共通)。"""
    path = capture_grab.save_image(
        image, screen.app_settings.get("capture", {}), stem=capture_grab.new_session_stem()
    )
    if not path:
        return "ERR 保存できませんでした（保存先を確認してください）"
    action_log.record("画面キャプチャ", f"{label} {image.width()}x{image.height()}", "external")
    return f"OK {label} {image.width()}x{image.height()}\n{path}"


def _capture_select(screen, reply) -> None:
    """ドラッグ（またはクリックでウィンドウ単位）で範囲を選んでもらい、その範囲を撮る。

    ホットキー・トレイと同じ FrozenSelectionOverlay を ScreenFeature 経由で出す。
    応答は選択が終わってから返す(確定=撮った結果、キャンセル・時間切れ=撮らなかった旨)。"""
    if not QApplication.screens():
        reply("ERR 画面が見つかりません")
        return
    # 人が選ぶ間、既定の応答期限(20秒)で切られないよう、選択の上限より少し長く取る。
    reply.extend_deadline(CAPTURE_SELECT_TIMEOUT_MS + 10000)

    def done(image, rect):
        try:
            if image is None:
                reply("OK キャンセルされました（撮っていません）")
                return
            reply(_save_capture(screen, image, f"範囲選択({rect.x()},{rect.y()} {rect.width()}x{rect.height()})"))
        except Exception as e:  # noqa: BLE001  外部から叩かれる口。落とさない
            reply(f"ERR 撮影結果を保存できません: {e}")

    if not screen.pick_region_for_capture(done, CAPTURE_SELECT_TIMEOUT_MS):
        reply("ERR 範囲選択をすでに実行中です（撮っていません）")


def _capture_command(screen, args) -> str:
    """画面を1枚撮って保存し、そのパスを返す。

    args[0] があれば画面番号(1始まり)。`--region=x,y,w,h` があれば仮想デスクトップの
    論理座標でその範囲だけを撮る。"""
    screens = QApplication.screens()
    if not screens:
        return "ERR 画面が見つかりません"

    index_text, region, _select, error, window = _parse_capture_args(args)
    if error:
        return f"ERR {error}"

    overlap_note = ""
    if window is not None:
        rect, label, overlap_note, werror = _resolve_capture_window(window)
        if werror:
            return werror
    elif region is not None:
        desktop = capture_grab.virtual_geometry()
        rect = region.intersected(desktop)
        if rect.isEmpty():
            return (f"ERR 指定範囲が画面の外です（仮想デスクトップ: "
                    f"{desktop.x()},{desktop.y()} {desktop.width()}x{desktop.height()}）")
        label = f"範囲({rect.x()},{rect.y()} {rect.width()}x{rect.height()})"
    elif index_text is not None:
        try:
            index = int(index_text)
        except (TypeError, ValueError):
            return f"ERR 画面番号を解釈できません: {index_text}"
        if not 1 <= index <= len(screens):
            return f"ERR 画面番号は 1〜{len(screens)} です（指定: {index}）"
        rect = screens[index - 1].geometry()
        label = f"画面{index}"
    else:
        rect = capture_grab.virtual_geometry()
        label = f"画面全体({len(screens)}面)"

    try:
        # include_layered=True で半透明のウィンドウも写す(通知やメニューを撮りたい)。
        image = capture_grab.grab_region(rect, include_layered=True)
    except Exception as e:  # noqa: BLE001  外部から叩かれる口。落とさない
        return f"ERR 撮影できません: {e}"
    if image.isNull():
        return "ERR 撮影できませんでした（空の画像）"

    reply_text = _save_capture(screen, image, label)
    if overlap_note and reply_text.startswith("OK"):
        reply_text += "\n" + overlap_note
    return reply_text


def _collect_windows():
    """窓の一覧(論理座標)。画面番号は capture と同じ Qt の並び。読み取りだけ。"""
    monitors = []
    for screen in QApplication.screens():
        g = screen.geometry()
        monitors.append((g.x(), g.y(), g.x() + g.width(), g.y() + g.height()))

    def to_logical(bounds):
        r = capture_grab.device_bounds_to_logical(bounds)
        return r.x(), r.y(), r.width(), r.height()

    return window_list.collect_windows(to_logical, monitors)


def _windows_command(args) -> str:
    """可視の最上位窓を1窓1行で返す(読み取り専用。窓には触れない)。
    `windows [exe=名前] [title=文字列] [--all]`"""
    exe, title, show_all, error = window_list.parse_windows_args(args)
    if error:
        return f"ERR {error}"
    try:
        shown = window_list.filter_windows(_collect_windows(), exe, title, show_all)
    except Exception as e:  # noqa: BLE001  外部から叩かれる口。落とさない
        return f"ERR 窓を列挙できません: {e}"
    action_log.record("窓一覧", f"{len(shown)}件", "external")
    if not shown:
        return "OK 該当する窓はありません"
    return f"OK {len(shown)}窓\n" + "\n".join(window_list.format_line(w) for w in shown)


def _resolve_capture_window(spec_text):
    """capture --window= の対象を決める。(矩形, ラベル, 重なり警告, エラー文)。窓には触れない。"""
    spec = window_list.parse_window_spec(spec_text)
    try:
        windows = _collect_windows()
    except Exception as e:  # noqa: BLE001
        return None, "", "", f"ERR 窓を列挙できません: {e}"
    target, candidates, error = window_list.resolve_window(windows, spec)
    if target is None:
        if len(candidates) > 1:
            lines = "\n".join(window_list.format_line(w) for w in candidates)
            return None, "", "", f"ERR {error}\n{lines}"
        return None, "", "", f"ERR {error}"
    if target["minimized"] or not target["rect"]:
        return None, "", "", (f"ERR 窓「{target['title'][:30]}」({target['exe']}) は最小化されています。"
                              "撮れません（窓は動かしません）")
    x, y, w, h = target["rect"]
    desktop = capture_grab.virtual_geometry()
    rect = QRect(x, y, w, h).intersected(desktop)
    if rect.isEmpty():
        return None, "", "", "ERR 窓が画面の外にあります（撮れません）"
    note = window_list.format_overlaps(window_list.find_overlaps(target, windows))
    label = f"窓 {target['exe']} hwnd={target['hwnd']}({rect.x()},{rect.y()} {rect.width()}x{rect.height()})"
    return rect, label, note, None


INPUT_SETTLE_MS = 300  # 入力を送ってから窓を撮るまでの待ち


def _input_dispatch(screen, kind, args, reply) -> None:
    """click / key / type の入口。確認→送信は同期、撮影は約0.3秒待ってから非同期で返す。
    窓の移動・サイズ変更はしない。前面化は focus=true の条件を満たすときだけ(既定はしない)。
    前面化したときは、撮影のあとに元の前面窓へ戻す。トースト・通知は出さない。"""
    params, error = safe_input.parse_input_args(kind, args)
    if error:
        reply(f"ERR {error}")
        return
    try:
        windows = _collect_windows()
    except Exception as e:  # noqa: BLE001  外部から叩かれる口。落とさない
        reply(f"ERR 窓を列挙できません: {e}")
        return
    env = safe_input.Win32Env(dpr_at=capture_grab.dpr_at_device_point)
    focus_cfg = None
    if params.get("focus"):
        try:
            sec = settings_module.load_settings().get("input") or {}
            focus_cfg = {"idle_seconds": float(sec.get("focus_idle_seconds", safe_input.FOCUS_IDLE_SECONDS)),
                         "allow": sec.get("focus_allow", safe_input.DEFAULT_FOCUS_ALLOW)}
        except Exception:  # noqa: BLE001  設定が読めなくても既定(厳しいほう)で続ける
            focus_cfg = None
    result = safe_input.execute(kind, params, windows, env, focus_cfg)
    if params.get("focus") and not params.get("dry"):
        # 前面化を伴う入力は、実行も中止も残す。type の本文は result.log に入っていない
        action_log.record("窓入力(focus)", ("実行 " if result.sent else "中止 ") + (result.log or result.text[:60]),
                          "external")
    if not result.ok:
        reply(f"ERR {result.text}")
        return
    if not result.sent:
        reply(f"OK {result.text}")
        return
    if not params.get("focus"):
        action_log.record("窓入力", result.log, "external")

    def finish():
        try:
            shot = _capture_command(screen, [f"--window={result.hwnd}"])
        except Exception as e:  # noqa: BLE001  Qtのスロットから例外を出さない
            shot = f"{e}"
        # 撮影のあとで元の前面窓へ戻す(先に戻すと、対象が元の窓に覆われて写る)
        try:
            note, log_word = safe_input.finish_restore(env, result)
        except Exception as e:  # noqa: BLE001
            note, log_word = f"（元の窓へ戻す処理で例外: {e}）", f"restore例外({e})"
        if log_word:
            action_log.record("窓入力(focus)", f"{log_word} hwnd={result.hwnd}", "external")
        head = "OK " + result.text + (note and "\n" + note)
        if shot.startswith("OK"):
            # 重なり警告(3行目以降)は付けない
            reply(head + "\n" + "\n".join(shot.splitlines()[:2]))
        else:
            reply(f"{head}\n（実行後の撮影はできませんでした: {shot}）")

    QTimer.singleShot(INPUT_SETTLE_MS, finish)


def _log_command(args) -> str:
    """操作ログの末尾を返す。行数は args[0](省略時20行)。"""
    lines = DEFAULT_LOG_LINES
    if args:
        try:
            lines = int(str(args[0]).strip())
        except (TypeError, ValueError):
            return f"ERR 行数を解釈できません: {args[0]}"
        if lines <= 0:
            return f"ERR 行数は1以上にしてください: {lines}"
        lines = min(lines, MAX_LOG_LINES)
    body = action_log.tail(lines)
    if not body.strip():
        return "OK 操作ログはまだ空です"
    return f"OK 直近{lines}行\n" + body.rstrip("\n")


def _notify_command(args) -> str:
    """トーストを1枚出す。引数は繋いで1つの本文にする。

    引数の中の \\n(円記号とn の2文字)は改行に直す。あふｗやバッチから渡すときに
    本物の改行を通すのは面倒なため。"""
    text = " ".join(str(a) for a in args).strip()
    if not text:
        return "ERR 本文がありません（何も出しませんでした）"
    text = text.replace("\\n", "\n")[:MAX_NOTIFY_CHARS]
    show_toast(text)
    action_log.record("通知", text.splitlines()[0][:40], "external")
    return "OK 通知を出しました"


def _beep_command(args) -> str:
    """音を1つ鳴らす。知らない名前なら鳴らさずに ERR。"""
    kind = (str(args[0]).strip() if args else beep.DEFAULT_KIND)
    if not beep.play(kind):
        return f"ERR 知らない音です: {kind}（{beep.kind_names()} のどれか）"
    return f"OK 鳴らしました: {kind}"


def _parse_pushover_args(args):
    """pushover の引数を (本文, オプション辞書) に解く。解けなければ (None, 理由)。

    --title / --priority / --sound を抜いた残りを繋いで本文にする。位置引数で
    タイトルを受けると「本文の続き」と見分けが付かないため、明示の旗にしている。"""
    options = {"title": None, "priority": None, "sound": None}
    words = []
    rest = list(args)
    while rest:
        word = str(rest.pop(0))
        key = word[2:].lower() if word.startswith("--") else None
        if key in options:
            if not rest:
                return None, f"{word} の値がありません"
            options[key] = str(rest.pop(0))
        elif word.startswith("--"):
            return None, f"知らないオプションです: {word}"
        else:
            words.append(word)
    message = " ".join(words).strip().replace("\\n", "\n")
    if not message:
        return None, "本文がありません"
    return message, options


def _pushover_command(args, reply) -> None:
    """スマホへプッシュ通知を送る。送信は別スレッドで行う。

    ネットワークは数秒かかりうる。Qtのメインスレッドで待つと、その間トレイも付箋も
    ホットキーも全部固まる。応答は送信が終わってから reply() で返す(_Reply が
    メインスレッドへ渡し直してくれるので、ワーカーから呼んで安全)。"""
    message, options = _parse_pushover_args(args)
    if message is None:
        reply(f"ERR {options}（送信しませんでした）")
        return
    if not pushover.is_registered():
        # 未登録のまま送りにいっても弾かれるだけ。通信する前に断る。
        reply("ERR Pushover のトークンが登録されていません"
              "（トレイメニューの「スマホ通知（Pushover）」から登録してください）")
        return

    def work():
        # ここはワーカースレッド。Qtのウィジェットには絶対に触らないこと。
        ok, detail = pushover.send(
            message,
            title=options["title"],
            priority=options["priority"],
            sound=options["sound"],
        )
        reply(("OK " if ok else "ERR ") + detail)

    threading.Thread(target=work, name="pushover-send", daemon=True).start()


# ---------------------------------------------------------------------------
# 疑似エージェントループ(Copilot アプリを相手に回す)
# ---------------------------------------------------------------------------
# 走っている子プロセスを1つだけ持つ。2つ同時に走らせない(Copilot は1つしか無い)。
# 完了・失敗時のサマリはここに載せて status で読める状態にする。
_agent_loop_state = {"proc": None, "started": None, "prompt": None,
                     "auto": False, "watch": False, "summary": None}


def _agent_loop_running() -> bool:
    """走っているか。実体は別プロセスなので、スレッドではなく Popen を見る。"""
    proc = _agent_loop_state.get("proc")
    return proc is not None and proc.poll() is None


def _agent_loop_status_text() -> str:
    if _agent_loop_running():
        started = _agent_loop_state["started"] or ""
        return (f"agent-loop 実行中 (開始 {started}, "
                f"auto={_agent_loop_state['auto']}, "
                f"watch={_agent_loop_state.get('watch', False)}, "
                f"prompt={_agent_loop_state['prompt']})")
    summary = _agent_loop_state.get("summary")
    if summary:
        return (f"直近: 停止理由={summary.get('stopped_by')} "
                f"周回={summary.get('rounds')} "
                f"経過={summary.get('elapsed')}秒 "
                f"詳細={summary.get('detail', '')}")
    return "agent-loop 未実行"


def _restart_command(screen, args) -> str:
    """常駐を起動し直す。--check なら、落としてよいかを答えるだけで何もしない。

    設定やコードを直したあと反映するための口。**危ないから避けているのではなく、
    巻き添えが出るから避けている**ので、巻き添えが無いことを確かめてから落とす。"""
    if any(str(a).strip().lower() in ("--check", "check", "-n") for a in args):
        blockers = screen.restart_blockers()
        if blockers:
            return "OK 再起動は見送るべきです: " + "・".join(blockers)
        return "OK いま再起動して差し支えありません"
    return screen.restart_from_ipc()


def _agent_loop_command(screen, args, reply) -> None:
    """外部から agent-loop を操作する。start / status / cancel / log。

    実処理は別プロセスで走らせる。Qtメインスレッドを塞がないためでもあるが、
    それ以上に、常駐の中で UIA を使うと pycaw と衝突して即死するため
    (copilot_watchdog.py 冒頭)。スレッドでは足りない。"""
    action = (args[0].strip().lower() if args else "status")

    if action == "status":
        reply("OK " + _agent_loop_status_text())
        return

    if action == "cancel":
        # ファイルを置くだけ。実行スレッドが次の周の頭で拾って止まる。
        # 実行スレッドが PowerShell で詰まっていても、これは即座に効く。
        try:
            import agent_loop as al
            al.request_cancel()
            reply("OK agent-loop にキャンセルを要求しました（次の周の頭で止まります）")
        except Exception as e:  # noqa: BLE001
            reply(f"ERR キャンセル要求できませんでした: {e}")
        return

    if action == "log":
        # ログ窓を前面に出すだけ。状態監視バーの右クリックから叩く口。
        # 札は別プロセスなので、窓を持っている常駐に頼むしかない。
        show = getattr(screen, "_show_agent_loop_log", None)
        if show is None:
            reply("ERR この構成にはログ窓がありません")
            return
        try:
            show()
            reply("OK ログ窓を出しました")
        except Exception as e:  # noqa: BLE001
            reply(f"ERR ログ窓を出せませんでした: {e}")
        return

    if action != "start":
        reply(f"ERR 不明な agent-loop 指示: {action}"
              "（start / status / cancel / log）")
        return

    if _agent_loop_running():
        reply("ERR agent-loop は既に走っています（先に cancel してください）")
        return

    # --- start の引数解析 ---
    # 通常モード:
    #   traytools_send.py agent-loop start <お題ファイル> [--auto] [--max=N] ...
    # 監視モード(Claude Code が無くても使える):
    #   traytools_send.py agent-loop start --watch [--auto] [--max=N] ...
    #   お題は人が Copilot に直接投稿する。tray-tools はその応答から引き取る。
    opts = {"auto": False, "watch": False, "max_rounds": None,
            "ps_timeout": None, "response_timeout": None,
            "paste_limit": None, "finish_word": "", "loop_timeout": None,
            "take_last": False}

    # 位置引数の1つ目は「--」で始まらなければ prompt_path、始まれば watch 前提
    positional = [t for t in args[1:] if not t.startswith("--")]
    for tok in args[1:]:
        if tok == "--watch":
            opts["watch"] = True
        elif tok == "--auto":
            opts["auto"] = True
        elif tok == "--take-last":
            # 新しい応答を待たず、画面に出ている最後の応答を引き取る。
            # Copilot と一往復してから「その続きから回したい」ときの入口。
            opts["take_last"] = True
        elif tok.startswith("--max=") or tok.startswith("--max-rounds="):
            opts["max_rounds"] = int(tok.split("=", 1)[1])
        elif tok.startswith("--ps-timeout="):
            opts["ps_timeout"] = int(tok.split("=", 1)[1])
        elif tok.startswith("--response-timeout="):
            opts["response_timeout"] = int(tok.split("=", 1)[1])
        elif tok.startswith("--paste-limit="):
            opts["paste_limit"] = int(tok.split("=", 1)[1])
        elif tok.startswith("--finish-word="):
            opts["finish_word"] = tok.split("=", 1)[1]
        elif tok.startswith("--loop-timeout="):
            opts["loop_timeout"] = int(tok.split("=", 1)[1])
        # 未知のオプションは黙って飛ばす(古い呼び出しが将来の版で落ちないため)

    prompt_path = positional[0] if positional else None
    if not opts["watch"]:
        if not prompt_path:
            reply("ERR お題ファイルのパスを指定してください（--watch なら不要）")
            return
        if not os.path.exists(prompt_path):
            reply(f"ERR お題ファイルが見つかりません: {prompt_path}")
            return

    prompt_label = ("<watch モード・直前の回答から>" if opts["watch"] and opts["take_last"]
                    else "<watch モード>" if opts["watch"]
                    else os.path.basename(prompt_path))

    # **常駐の中で run_loop を呼んではいけない。** run_loop は UI Automation を使い、
    # 常駐は音声切替(pycaw)を持っている。UIA と pycaw を同じプロセスに置くと GC の
    # たびに 0xC0000005 で即死する(実測値は copilot_watchdog.py 冒頭)。
    # **スレッドを分けても同じプロセスなら助からない。** 2026-09-05 に、常駐の
    # ワーカースレッドで run_loop を起こした瞬間に落ちた。別プロセスで起こす。
    import agent_loop as al  # 遅延 import。常駐の起動時間を伸ばさないため

    # ScreenFeature がログ窓を持っていれば on_event を繋ぐ。
    # ここは遅延参照(常駐が Feature を持たない構成でも動くように)。
    on_event = getattr(screen, "on_agent_loop_event", None)

    def on_loop_event(payload):
        """子から流れてくる進捗。ログ窓へ渡しつつ、終了だけこちらでも覚える。"""
        if payload.get("event") == "loop_end":
            _agent_loop_state["summary"] = {
                "stopped_by": payload.get("reason"),
                "detail": payload.get("detail", ""),
                "rounds": payload.get("rounds", 0),
                "elapsed": payload.get("elapsed", 0),
            }
            action_log.record(
                "agent-loop 終了",
                f"{payload.get('reason')} 周回{payload.get('rounds')} "
                f"経過{payload.get('elapsed')}秒", "external")
        if on_event is not None:
            on_event(payload)

    _agent_loop_state["summary"] = None
    try:
        proc, _reader = al.spawn(
            prompt_path=None if opts["watch"] else prompt_path,
            watch=opts["watch"], auto=opts["auto"],
            max_rounds=opts["max_rounds"], ps_timeout=opts["ps_timeout"],
            response_timeout=opts["response_timeout"],
            paste_limit=opts["paste_limit"], finish_word=opts["finish_word"],
            loop_timeout=opts["loop_timeout"], on_event=on_loop_event,
            take_last=opts["take_last"], parent_pid=os.getpid(),
        )
    except OSError as e:
        action_log.record("agent-loop 失敗", str(e)[:80], "external")
        reply(f"ERR agent-loop を起こせませんでした: {e}")
        return

    _agent_loop_state["proc"] = proc
    _agent_loop_state["started"] = datetime.now().strftime("%H:%M:%S")
    _agent_loop_state["prompt"] = prompt_label
    _agent_loop_state["auto"] = opts["auto"]
    _agent_loop_state["watch"] = opts["watch"]

    action_log.record("agent-loop 開始",
                      f"{prompt_label} auto={opts['auto']} watch={opts['watch']}",
                      "external")
    reply(f"OK agent-loop を開始しました "
          f"(auto={opts['auto']}, watch={opts['watch']}, prompt={prompt_label})")


def _restart(instance_lock) -> bool:
    """自分を起動し直す。新しい方を起こせたら True(呼んだ側がこのプロセスを終わらせる)。

    先に待ち受けと先着の権利を手放すのは、新しい方が起動直後に「すでに起動しています」と
    判断して引き返してしまうため。逆に、起こすのに失敗したときは張り直して生き残る。
    再起動できないうえ常駐まで消えると、手で起動し直すしかなくなるため。"""
    instance_lock.close()
    QLocalServer.removeServer(SINGLE_INSTANCE_KEY)
    _release_single_instance()
    try:
        subprocess.Popen(
            [pythonw_executable(), str(Path(__file__).resolve())],
            creationflags=DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP,
            close_fds=True,
        )
    except OSError as e:
        print(f"[tray-tools] 再起動できません: {e}", file=sys.stderr)
        _acquire_single_instance()
        instance_lock.listen(SINGLE_INSTANCE_KEY)
        return False
    return True


def _wire_restart(features, instance_lock) -> None:
    """再起動をトレイメニューから呼べるようにする。

    待ち受け(instance_lock)を握っているのは main() なので、Featureのコンストラクタでは
    渡せない。Featureが揃ってからここで渡す(_wire_taskbar_widget と同じ形)。"""
    screen = next((f for f in features if isinstance(f, ScreenFeature)), None)
    if screen is None:
        return
    screen.attach_restart(lambda: _restart(instance_lock))


def _wire_taskbar_widget(features) -> None:
    """各ディスプレイのタスクバーに置くウィジェットを ScreenFeature に組み立てさせる。

    あれは通知領域そのものの代わりなので、画面側と音声側の両方(アイコンの絵・デバイス
    切替・それぞれのメニュー)を呼ぶ。Featureは1つずつ構築されるため、コンストラクタの
    中では相手がまだ居ない。全部そろったここで渡す(_build_command_handlers が features を
    受け取って引き当てているのと同じ形)。

    ウィジェットの参照は main() ではなく ScreenFeature が持つ。表示のON/OFFはトレイ
    メニューからも切り替えるので、開閉の管理は1か所に置きたい。"""
    screen = next((f for f in features if isinstance(f, ScreenFeature)), None)
    audio = next((f for f in features if isinstance(f, AudioFeature)), None)
    if screen is None or audio is None:
        return
    screen.attach_audio_feature(audio)


def _install_crash_log():
    """ctypes/COM の先で落ちたときに、その瞬間のPythonスタックを残す。

    _install_excepthook が拾えるのは Python の例外だけで、ctypes を経由した先の
    アクセス違反(0xC0000005)やコールバック内の致命的例外(0xC000041D)は例外にならず
    プロセスが即死する。実際、Windowsのイベントログには _ctypes.pyd での 0xC0000005 が
    何度も記録されているのに error.log には何も残っていなかった。

    faulthandler はシグナルハンドラの中から直接書き出すので、この状況でもスタックが
    残る。ファイルは開いたまま保持する必要があるので、モジュールに掴んでおく
    (閉じるとハンドラの書き込み先が無くなる)。all_threads=True にするのは、
    keyboard のフックが専用スレッドで動くため。"""
    global _crash_log_file
    try:
        _crash_log_file = open(CRASH_LOG_PATH, "a", encoding="utf-8", buffering=1)
        stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        _crash_log_file.write(os.linesep.join(["", "===== " + stamp + " 起動 =====", ""]))
        faulthandler.enable(file=_crash_log_file, all_threads=True)
    except OSError as e:
        print(f"[tray-tools] クラッシュログを開けません: {e}", file=sys.stderr)


def _install_excepthook():
    """どこにも捕まらなかった例外を error.log に残す。

    PySide6 はスロットから例外が抜けるとプロセスを終わらせるので、これで落ちるのを
    防げるわけではない。落ちた「理由」を後から読めるようにするための保険。
    防ぎたい箇所は個別に try で受け止めること(_handle_connection がその例)。

    sys.excepthook はメインスレッドしか見ない。keyboard のフックは専用スレッドで
    動くので、threading.excepthook も同じ宛先に向けておく(そうしないと、ホットキー
    まわりで落ちたときに何も残らない)。"""
    original = sys.excepthook

    def write(kind: str, text: str) -> None:
        try:
            with open(ERROR_LOG_PATH, "a", encoding="utf-8") as f:
                f.write(f"\n===== {datetime.now():%Y-%m-%d %H:%M:%S} {kind} =====\n{text}")
        except OSError:
            pass

    def formatted(exc_type, exc_value, exc_tb) -> str:
        """例外を文字列にする。整形している間はGCを止める。

        comtypes のCOMオブジェクトは CoInitialize(STA)で作られており、作った
        スレッド以外から解放すると落ちる。PythonのGCは任意のスレッドで走るので、
        たまたま整形の最中に走ると、記録しようとしたこちらがプロセスごと死ぬ。

        実際 crash.log に、traceback.format_exception の途中でGCが動き
        comtypes の __del__ → Release で access violation になった記録が残っている。
        そのとき元の例外が何だったのかは、記録し終える前に死んだので永久に分からない。
        例外は滅多に起きないので、その間だけ止めても実害は無い。"""
        gc.disable()
        try:
            return "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
        finally:
            gc.enable()

    def hook(exc_type, exc_value, exc_tb):
        write("uncaught", formatted(exc_type, exc_value, exc_tb))
        original(exc_type, exc_value, exc_tb)

    def thread_hook(args):
        write(
            f"uncaught in thread {args.thread.name if args.thread else '?'}",
            formatted(args.exc_type, args.exc_value, args.exc_traceback),
        )

    sys.excepthook = hook
    threading.excepthook = thread_hook


def main():
    _install_crash_log()
    _install_excepthook()
    # errlog の通知の宛先をトーストに繋ぐ。各モジュールの _guard は errlog 経由で
    # ここへ来る(通知の間引きは errlog 側が持つ)。
    errlog.notify_hook = lambda title, where: show_toast(
        f"{title}\n{where}に失敗しました")
    # 調査モード(既定は無効)。COM ポインタが作られる前に入れないと作成元を記録できないので、
    # Feature を組み立てるより先に置く。有効にする方法と中身は com_gc_probe.py の冒頭。
    if com_gc_probe.is_requested():
        com_gc_probe.enable()
    # COMを使う機能(音声デバイス)を組み立てる前に済ませる。理由は init_keyboard を参照。
    init_keyboard()

    # このIDを設定しないと、他のPythonツールとタスクバー/通知領域で同一アプリ扱いされ
    # アイコンが混線することがある。QApplication生成前に呼ぶ必要がある。
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("traytools.app.1")
    except (AttributeError, OSError):
        pass

    app = QApplication(sys.argv)
    # 付箋ウインドウを全部閉じても常駐アプリごと終了しないようにする(必須)。
    app.setQuitOnLastWindowClosed(False)

    if not _acquire_single_instance():
        # 常駐中の側が「すでに起動しています」と知らせるので、こちらは黙って終わる。
        return
    instance_lock = _start_command_listener()

    icon_path = Path(__file__).resolve().parent / "icons" / "rapture.ico"
    if icon_path.exists():
        app.setWindowIcon(QIcon(str(icon_path)))

    # 設定ファイルを今の版へ追いつかせる(不足キーと縦ランチャの新項目だけ)。
    # setup.py を手で流さなくても、更新後の再起動だけで済むようにするためのもの。
    # 単一起動の確認が済んだ後・Feature を組み立てる前に置く(書き換えるのはここだけに
    # する)。失敗しても起動は止めない(sync_settings_file 側で握りつぶしてある)。
    _synced = settings_module.sync_settings_file()
    if _synced:
        action_log.record("設定の自動同期", " / ".join(_synced), "startup")

    app_settings = settings_module.load_settings()
    settings_module.cleanup_old_captures(app_settings.get("capture", {}))

    features = [cls(app_settings, settings_module.SETTINGS_PATH) for cls in FEATURE_CLASSES]
    _wire_restart(features, instance_lock)
    _wire_taskbar_widget(features)

    # 二重起動の通知と、外部からのコマンド受付を兼ねる入口。
    command_handlers = _build_command_handlers(features)
    instance_lock.newConnection.connect(
        lambda: _handle_connection(instance_lock, command_handlers)
    )

    handlers = {}
    for feature in features:
        handlers.update(feature.hotkeys())
    # 戻り値のHotkeyBridgeはローカル変数として保持し続ける必要がある
    # (参照が無くなるとQObjectがGCされ、シグナル接続ごと消えてしまう)。
    def on_hotkey_error(where):
        summary = log_exception(where)
        show_toast(f"tray-tools\nホットキーの処理に失敗しました\n{summary}")

    hotkey_bridge = setup_hotkeys(app_settings, handlers, on_error=on_hotkey_error)  # noqa: F841
    # 調査モードのときだけ、メインスレッドで定期的に gc.garbage を調べる(無効なら None)。
    probe_timer = com_gc_probe.start_timer()  # noqa: F841

    # リモート撮影の起動時チェック。合言葉(remote_capture.json の nonce)が
    # 新しければ1回だけ画面を撮る。少し遅らせるのは、再起動直後の画面と
    # 機能の組み立てが落ち着いてから撮るため。失敗しても起動は止めない
    # (remote_capture 側で握りつぶしてある)。
    QTimer.singleShot(8000, lambda: remote_capture.check_and_run(app_settings))

    sys.exit(app.exec())


if __name__ == "__main__":
    main()
