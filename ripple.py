# ripple.py
# 「Ripple」(別プロジェクト mac_viewer の端専用モード)を子プロセスとして預かる部品。
#
# Ripple は Windows の画面の端へマウスを押しつけると Mac を操作できる機能。mac_viewer の
# edge_only.pyw が窓もトレイアイコンも持たずに常駐する。mac_unlock.py と同じく、mac_viewer は
# tray-tools と名前のぶつかるモジュール(settings / version など)を持つので import せず、
# 必ず別プロセスで起動する(cwd をそのフォルダにして)。
#
# このモジュールはトレイアイコンを持たない(アイコンを持つのは Feature だけ。アイコンは2つ固定)。
# メニューは feature_screen.py が組む。Qt も読まない(テストで子プロセスを偽物に差し替えられる)。
#
# 設定(settings.json の ripple 節。settings.json は .gitignore 対象のPCごとのファイル):
#   app_dir … mac_viewer のフォルダ(edge_only.pyw と main.py がある場所)。空ならこのPCでは使わない
#   enabled … 既定 true。tray-tools の起動時に Ripple を起動する(メニューのオン/オフと連動して保存)
#   python  … 起動に使う pythonw。空なら mac_unlock.python、それも空なら "pythonw"
#
# 【終了のしかた】
# Ripple は Mac を操作中にキーを押したまま・カーソルを隠したまま止められると、Mac 側にキーが
# 押されたまま残る。だから TerminateProcess は最後の手段。まず `main.py --edge-only-quit` で
# 正常終了(leave → フック解除 → オーバーレイ停止)を頼み、QUIT_TIMEOUT 秒待って終わらないときだけ
# 強制終了してログに警告を残す。
#
# 【起動のしかた】
# 子の終了コード: 0 正常 / 2 保存パスワード無し / 3 すでに起動中(手動で動かしている) / 4 -
#   3 → 二重起動せず「別に起動中」。状態は --edge-only-status で見る。その Ripple が消えたら
#       (再起動で新旧が入れ替わった場合など)次の周期で自分の子として起動し直す
#   2 → 起動し直さずメニューに理由を出す
#   それ以外で落ちた → RETRY_DELAY 秒あけて最大 MAX_RETRIES 回まで起動し直す
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

APP_SCRIPT = "edge_only.pyw"        # 起動する(窓なし)
CONTROL_SCRIPT = "main.py"          # --edge-only-quit / -status / -adjust を受ける
MUTEX_NAME = "Local\\MacViewerEdgeOnly"     # 端専用モードが動いている間だけ在る(mac_viewer/edge_only.py と同じ名前)

EXIT_OK, EXIT_NO_CREDENTIALS, EXIT_ALREADY_RUNNING, EXIT_NOT_RUNNING = 0, 2, 3, 4
QUIT_TIMEOUT = 5.0      # 正常終了を待つ秒数。過ぎたら強制終了
RETRY_DELAY = 30.0      # 落ちたあと起動し直すまでの秒数
MAX_RETRIES = 3         # 起動し直す最大回数
STABLE_SECONDS = 120.0  # これ以上動いてから落ちたなら、起動し直しの回数を数え直す
CONTROL_TIMEOUT = 5.0   # 制御コマンド(quit / status / adjust)の実行を待つ秒数

# 状態(RippleManager.state)
UNCONFIGURED = "unconfigured"   # app_dir が空
MISSING = "missing"             # app_dir はあるが edge_only.pyw / main.py が無い
OFF = "off"                     # オフ(設定で無効、または止めた)
RUNNING = "running"             # 自分の子として動いている
EXTERNAL = "external"           # 別に(手動で)起動している
NO_PASSWORD = "no_password"     # 保存パスワードが無くて起動できない
RETRY_WAIT = "retry_wait"       # 落ちたので起動し直し待ち
GAVE_UP = "gave_up"             # 起動し直しを諦めた
STOPPED = "stopped"             # 子が正常終了した(外から --edge-only-quit など)。勝手に起動し直さない
ERROR = "error"                 # 起動できなかった


def configured(cfg) -> bool:
    return isinstance(cfg, dict) and bool(str(cfg.get("app_dir") or "").strip())


def scripts_present(app_dir) -> bool:
    d = Path(str(app_dir or "").strip() or ".")
    return (d / APP_SCRIPT).is_file() and (d / CONTROL_SCRIPT).is_file()


def mutex_exists() -> bool:
    """Ripple(端専用モード)が動いているか。名前付きミューテックスが在るかどうかだけを見る(同じログオンセッション内)。"""
    if sys.platform != "win32":
        return False
    import ctypes
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.OpenMutexW.restype = ctypes.c_void_p
    k.OpenMutexW.argtypes = [ctypes.c_uint, ctypes.c_int, ctypes.c_wchar_p]
    k.CloseHandle.argtypes = [ctypes.c_void_p]
    h = k.OpenMutexW(0x00100000, False, MUTEX_NAME)      # SYNCHRONIZE
    if not h:
        return False
    k.CloseHandle(h)
    return True


def resolve_python(python: str) -> str:
    """"pythonw" などの名前を実行ファイルに解決する(Mac 解除サーバーと同じ決め方)。"""
    python = (python or "pythonw").strip() or "pythonw"
    found = shutil.which(python)
    if found:
        return found
    sibling = Path(sys.executable).with_name(
        "pythonw.exe" if python.lower().startswith("pythonw") else "python.exe")
    return str(sibling) if sibling.exists() else python


def console_python(pythonw: str) -> str:
    """標準出力を受け取る制御コマンド用の python.exe。pythonw.exe は標準出力が取れないので、隣の python.exe を使う。"""
    p = Path(pythonw)
    if p.name.lower() == "pythonw.exe":
        sibling = p.with_name("python.exe")
        if sibling.exists():
            return str(sibling)
    elif p.name.lower().startswith("python") and p.exists():
        return str(p)
    return shutil.which("python") or str(pythonw)


class RippleManager:
    """Ripple(端専用モード)を1つだけ預かる。

    start / poll / request_quit / shutdown は例外を投げない。子プロセスの起動・制御コマンドの実行・
    ミューテックスの確認・時計は引数で差し替えられる(テスト用)。poll() を数秒ごとに呼ぶこと。"""

    def __init__(self, cfg, fallback_python: str = "", *, popen=subprocess.Popen, run=subprocess.run,
                 mutex_exists=mutex_exists, clock=time.monotonic, sleep=time.sleep, log=None):
        cfg = cfg if isinstance(cfg, dict) else {}
        self.app_dir = str(cfg.get("app_dir") or "").strip()
        self.enabled = bool(cfg.get("enabled", True))
        self.python = str(cfg.get("python") or "").strip() or str(fallback_python or "").strip() or "pythonw"
        self._popen, self._run = popen, run
        self._mutex_exists, self._clock, self._sleep = mutex_exists, clock, sleep
        self._log = log or (lambda msg: print(f"[ripple] {msg}", file=sys.stderr))
        self._proc = None
        self._started_at = 0.0
        self._attempts = 0              # 落ちたあとの起動し直しを数えた回数
        self._retry_at = None           # 起動し直す時刻
        self._restarting = False        # 「復旧」: いまの Ripple が終わったら起動し直す
        self._quit_deadline = None      # 正常終了を頼んだあと、強制終了に切り替える時刻
        self._state = OFF
        self.detail = ""                # 状態の補足(終了コードなど)
        self._notices = []              # まだ知らせていない通知(take_notices で取り出す)

    # ---- 設定の見え方 ----

    @property
    def available(self) -> bool:
        return bool(self.app_dir) and scripts_present(self.app_dir)

    @property
    def state(self) -> str:
        if not self.app_dir:
            return UNCONFIGURED
        if not scripts_present(self.app_dir):
            return MISSING
        if not self.enabled and self._proc is None and self._state not in (EXTERNAL,):
            return OFF
        return self._state

    def take_notices(self) -> list:
        n, self._notices = self._notices, []
        return n

    def _notice(self, text: str):
        self._notices.append(text)

    # ---- 起動 ----

    def _spawn(self) -> bool:
        python = resolve_python(self.python)
        base = (getattr(subprocess, "CREATE_NO_WINDOW", 0)
                | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
        breakaway = 0x01000000      # CREATE_BREAKAWAY_FROM_JOB: 親がジョブに入っていても道連れ(強制終了)にしない
        last_error = None
        for flags in (base | breakaway, base):      # ジョブが離脱を許さなければ付けずに起動
            try:
                self._proc = self._popen(
                    [python, str(Path(self.app_dir) / APP_SCRIPT)],
                    cwd=self.app_dir,
                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    creationflags=flags, close_fds=True)
                self._started_at = self._clock()
                return True
            except OSError as e:
                last_error = e
                self._proc = None
        self.detail = f"起動できませんでした: {last_error}"
        return False

    def start(self) -> bool:
        """Ripple を起動する(子として)。使えない・オフ・すでに自分の子が動いているときは何もしない。"""
        if not self.available or not self.enabled:
            return False
        if self._proc is not None and self._proc.poll() is None:
            return False
        self._quit_deadline = None
        self._retry_at = None
        if not self._spawn():
            self._state = ERROR
            self._notice(f"Ripple: {self.detail}")
            return False
        self._state = RUNNING
        self.detail = ""
        return True

    def set_enabled(self, on: bool):
        """オン/オフ。オンなら起動(試行回数も数え直す)、オフなら正常終了を頼む。"""
        self.enabled = bool(on)
        if on:
            self._attempts = 0
            if self._state in (EXTERNAL,) and self._mutex_exists():
                return                      # 別に動いているものがあるので二重に起動しない
            self.start()
        else:
            self._retry_at = None
            self._restarting = False
            self.request_quit()

    def restart(self) -> bool:
        """「復旧(起動し直す)」。どの状態からでも、いまの Ripple を止めて新しく起動する。待たない(続きは poll)。
        固まっていて終了の合図に応えないときは、QUIT_TIMEOUT 秒後の強制終了を経て起動する。
        オフだったときはオンにする。使えない PC では False。"""
        if not self.available:
            return False
        self.enabled = True
        self._attempts = 0
        self._retry_at = None
        if self._proc is not None and self._proc.poll() is None:
            self._restarting = True
            if self._quit_deadline is None:
                self.request_quit()
            return True
        if self._mutex_exists():                # 別に起動中: 終わりを頼み、消えたら poll が起動する
            self._state = EXTERNAL
            self._control("--edge-only-quit")
            return True
        self._proc = None
        return self.start()

    # ---- 周期処理 ----

    def poll(self):
        """子の終了を見て、終了コードに応じて状態を変える。起動し直しの時刻が来ていれば起動し直す。"""
        now = self._clock()
        proc = self._proc
        if proc is not None:
            code = proc.poll()
            if code is None:
                if self._quit_deadline is not None and now >= self._quit_deadline:
                    self._force_kill(proc)
                return
            self._proc = None
            self._on_exit(code, now)
        if self._retry_at is not None and now >= self._retry_at and self.enabled:
            self._retry_at = None
            self.start()
        elif self._state == EXTERNAL and self.enabled and not self._mutex_exists():
            self._log("別に起動していた Ripple が終わったので、自分の子として起動します")
            self._attempts = 0
            self.start()

    def _on_exit(self, code, now):
        was_quitting = self._quit_deadline is not None
        self._quit_deadline = None
        restarting, self._restarting = self._restarting, False
        if restarting and self.enabled:
            self.start()
        elif code == EXIT_ALREADY_RUNNING:
            self._state = EXTERNAL
            self.detail = ""
        elif code == EXIT_NO_CREDENTIALS:
            self._state = NO_PASSWORD
            self.detail = "保存したパスワードがありません"
            self._notice("Ripple: 保存したパスワードがないので起動できません(Mac Viewer の窓で「パスワードを保存」して接続してください)")
        elif code == EXIT_OK or was_quitting:
            self._state = OFF if not self.enabled else STOPPED
            self.detail = ""
        else:
            if now - self._started_at >= STABLE_SECONDS:
                self._attempts = 0
            self.detail = f"終了コード {code}"
            self._attempts += 1
            if self._attempts <= MAX_RETRIES and self.enabled:
                self._retry_at = now + RETRY_DELAY
                self._state = RETRY_WAIT
                self._log(f"Ripple が終了コード {code} で落ちました。{RETRY_DELAY:.0f} 秒後に起動し直します"
                          f"({self._attempts}/{MAX_RETRIES})")
            else:
                self._state = GAVE_UP
                self._notice(f"Ripple: 落ち続けるので起動し直しを諦めました(終了コード {code})。メニューのオン/オフで再開できます")

    # ---- 制御コマンド ----

    def _control(self, *flags):
        """`python main.py <flags>` を実行して CompletedProcess を返す。起動できなければ None。"""
        script = Path(self.app_dir) / CONTROL_SCRIPT
        try:
            return self._run(
                [console_python(resolve_python(self.python)), str(script), *flags],
                cwd=self.app_dir, capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=CONTROL_TIMEOUT, stdin=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except (OSError, subprocess.SubprocessError) as e:
            self._log(f"制御コマンドを実行できませんでした({' '.join(flags)}): {e}")
            return None

    def adjust(self) -> bool:
        """「つながる範囲を調整」。合図を送れたら True(動いていなければ False)。"""
        if not self.available:
            return False
        r = self._control("--edge-only-adjust", "on")
        return r is not None and r.returncode == EXIT_OK

    def query_status(self):
        """`--edge-only-status` の結果(dict)。動いていない・読めないときは None。"""
        if not self.available:
            return None
        r = self._control("--edge-only-status")
        if r is None or r.returncode != EXIT_OK:
            return None
        try:
            data = json.loads((r.stdout or "").strip().splitlines()[-1])
        except (ValueError, IndexError):
            return None
        return data if isinstance(data, dict) and data.get("running") else None

    def status_text(self) -> str:
        """メニューに出す状態の1行。"""
        st = self.state
        if st == UNCONFIGURED:
            return "場所が未設定です"
        if st == MISSING:
            return f"{APP_SCRIPT} が見つかりません"
        if self._restarting:
            return "状態: 起動し直しています"
        if st == OFF:
            return "状態: 停止中(オフ)"
        if st == NO_PASSWORD:
            return "状態: エラー(保存したパスワードがありません)"
        if st == RETRY_WAIT:
            return f"状態: 落ちました({self.detail})。{RETRY_DELAY:.0f} 秒後に起動し直します"
        if st == GAVE_UP:
            return f"状態: エラー(落ち続けたので諦めました: {self.detail})"
        if st == ERROR:
            return f"状態: エラー({self.detail})"
        if st == STOPPED:
            return "状態: 停止中(Ripple が自分で終了しました)"
        status = self.query_status()
        prefix = "別に起動中" if st == EXTERNAL else None
        if status is None:
            return "状態: 別に起動中(状態は取れません)" if st == EXTERNAL else "状態: 起動中(応答を待っています)"
        if status.get("mode") == "mac":
            body = "Mac 操作中"
        else:
            body = "動作中" if status.get("connected") else "動作中(Mac に接続待ち)"
        if status.get("adjusting"):
            body += "・範囲の調整中"
        return f"状態: {prefix}・{body}" if prefix else f"状態: {body}"

    # ---- 終了 ----

    def _force_kill(self, proc):
        self._quit_deadline = None
        self._log(f"警告: 正常終了を {QUIT_TIMEOUT:.0f} 秒待っても終わらないので強制終了します"
                  "(Mac 側にキーが押されたまま残るかもしれません)")
        try:
            proc.kill()
        except OSError as e:
            self._log(f"強制終了に失敗: {e}")

    def request_quit(self):
        """正常終了を頼む(待たない)。自分の子が動いていれば QUIT_TIMEOUT 秒の期限をつける。
        別に起動している Ripple も、頼むのは同じ(メニューのオフはユーザーの意思なので)。"""
        if not self.available:
            return
        mine = self._proc is not None and self._proc.poll() is None
        external = not mine and self._state == EXTERNAL
        if not (mine or external):
            return
        r = self._control("--edge-only-quit")
        if mine:
            self._quit_deadline = self._clock() + QUIT_TIMEOUT
            if r is None or r.returncode != EXIT_OK:
                # 合図が届かない(相手が古い版など)。期限が来れば poll が強制終了へ移る
                self._log("終了の合図を送れませんでした(--edge-only-quit)")
        elif external:
            self._state = OFF if not self.enabled else STOPPED

    def shutdown(self):
        """tray-tools の終了時。自分の子だけを正常終了させ、QUIT_TIMEOUT 秒待つ。終わらなければ強制終了(警告つき)。
        別に起動している(手動の)Ripple には触らない。例外は投げない。"""
        try:
            self._retry_at = None
            self._restarting = False
            proc = self._proc
            if proc is None or proc.poll() is not None:
                return
            self.request_quit()
            deadline = self._clock() + QUIT_TIMEOUT
            while proc.poll() is None and self._clock() < deadline:
                self._sleep(0.1)
            if proc.poll() is None:
                self._force_kill(proc)
            self._proc = None
        except Exception as e:  # noqa: BLE001
            self._log(f"終了処理に失敗: {e}")
