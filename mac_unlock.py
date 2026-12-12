# mac_unlock.py
# 「Mac 解除サーバー」(別プロジェクトの unlock_server.py)を子プロセスとして預かる部品。
#
# unlock_server.py は iPhone の Safari から Mac のロックを解除するための小さな Web
# サーバー(0.0.0.0:8790)。別のプロジェクト(mac_viewer)にあり、mac_ctl / settings /
# version など tray-tools と名前がぶつかるモジュールを使う。だから import せず、
# 必ず別プロセスで起動する(cwd をそのプロジェクトのフォルダにして)。
#
# このモジュールはトレイアイコンを持たない(アイコンを持つのは Feature だけ)。
# メニューは feature_screen.py が組む。
#
# 設定(settings.json の mac_unlock 節。既定は viewer_dir 空 = 何もしない・メニューも出さない):
#   viewer_dir … unlock_server.py があるフォルダ。空ならこのPCでは使わない
#   enabled    … true なら tray-tools の起動時にサーバーを起動する
#   python     … 起動に使う Python。既定 "pythonw"(コンソール窓を出さない)
#
# 【起動のしかた】
# stdout/stderr は <viewer_dir>/logs/unlock_server.log への追記で渡す。サーバー側には
# 「出力先が無いとき(pythonw)だけ同じファイルへ書く」処理があるが、tray-tools を
# python(コンソール付き)で起動したときは出力先を親から継承してしまい、その処理が
# 効かない。こちらで同じファイルを渡せば、どの起動のしかたでもログの場所が揃う。
# (パスワードはサーバーがログに出さない作りなので、ここでも扱わない)
import ipaddress
import os
import shutil
import socket
import subprocess
import sys
from pathlib import Path

SERVER_SCRIPT = "unlock_server.py"
LOG_RELPATH = Path("logs") / "unlock_server.log"
DEFAULT_PORT = 8790

_LAN_NETS = [ipaddress.ip_network(n) for n in ("192.168.0.0/16", "10.0.0.0/8", "172.16.0.0/12")]
_TAILSCALE_NET = ipaddress.ip_network("100.64.0.0/10")


def should_show_menu(cfg) -> bool:
    """このPCでメニューを出すか。viewer_dir が設定済みで、unlock_server.py が実在するときだけ。"""
    try:
        if not isinstance(cfg, dict):
            return False
        viewer_dir = str(cfg.get("viewer_dir") or "").strip()
        if not viewer_dir:
            return False
        return (Path(viewer_dir) / SERVER_SCRIPT).is_file()
    except Exception:  # noqa: BLE001
        return False


def classify_ips(addresses) -> list:
    """アドレスの並びから、案内する順(家のLAN → Tailscale)に並べ直す。

    それ以外(ループバック・リンクローカル・グローバル・IPv6・不正な文字列)は捨てる。
    重複も捨てる。サーバー側の許可範囲(unlock_server.ALLOWED_NETS)に合わせてある。"""
    lan, tail = [], []
    seen = set()
    for addr in addresses:
        try:
            ip = ipaddress.ip_address(str(addr).strip())
        except ValueError:
            continue
        if ip.version != 4 or str(ip) in seen:
            continue
        if any(ip in n for n in _LAN_NETS):
            lan.append(str(ip))
        elif ip in _TAILSCALE_NET:
            tail.append(str(ip))
        else:
            continue
        seen.add(str(ip))
    return lan + tail


def local_ipv4_addresses() -> list:
    """この PC の IPv4 アドレスを集める(分類前)。psutil があれば全NIC、無ければ名前解決から。"""
    found = []
    try:
        import psutil  # type: ignore

        for infos in psutil.net_if_addrs().values():
            for info in infos:
                if info.family == socket.AF_INET:
                    found.append(info.address)
    except Exception:  # noqa: BLE001
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            found.append(info[4][0])
    except OSError:
        pass
    return found


def server_urls(port: int = DEFAULT_PORT, addresses=None) -> list:
    """iPhone で開く URL を、案内する順に返す。"""
    if addresses is None:
        addresses = local_ipv4_addresses()
    return [f"http://{ip}:{port}/" for ip in classify_ips(addresses)]


def port_in_use(port: int = DEFAULT_PORT) -> bool:
    """このPC上でそのポートに接続できるか(=誰かが待ち受けているか)。"""
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.5):
            return True
    except OSError:
        return False


def _resolve_python(python: str) -> str:
    """"pythonw" などの名前を実行ファイルに解決する。PATH に無ければ今の Python の隣を探す。"""
    python = (python or "pythonw").strip() or "pythonw"
    found = shutil.which(python)
    if found:
        return found
    sibling = Path(sys.executable).with_name(
        "pythonw.exe" if python.lower().startswith("pythonw") else "python.exe"
    )
    return str(sibling) if sibling.exists() else python


VIEWER_SCRIPT = "main.py"


def _script_pids(script_path) -> list:
    """コマンドラインの引数に script_path があるプロセスの pid(psutil が無ければ空)。"""
    try:
        import psutil
    except ImportError:
        return []
    target = os.path.normcase(os.path.abspath(str(script_path)))
    pids = []
    for proc in psutil.process_iter(["pid", "cmdline"]):
        try:
            args = proc.info.get("cmdline") or []
        except (psutil.Error, OSError):
            continue
        for a in args[1:4]:
            try:
                if os.path.normcase(os.path.abspath(a)) == target:
                    pids.append(proc.info["pid"])
                    break
            except (ValueError, OSError):
                continue
    return pids


def viewer_available(cfg) -> bool:
    """Mac Viewer のメニューを出すか。解除サーバーと同じ条件に加えて main.py が実在すること。"""
    if not should_show_menu(cfg):
        return False
    return (Path(cfg["viewer_dir"].strip()) / VIEWER_SCRIPT).is_file()


def launch_viewer(viewer_dir: str, python: str = "pythonw") -> tuple:
    """(起動したか, 説明)。既に動いていれば起動しない。"""
    script = Path(viewer_dir or "") / VIEWER_SCRIPT
    if not viewer_dir or not script.is_file():
        return False, f"{VIEWER_SCRIPT} が見つかりません"
    if _script_pids(script):
        return False, "Mac Viewer はもう開いています(タスクバーから選んでください)"
    try:
        subprocess.Popen(
            [_resolve_python(python), str(script)],
            cwd=str(script.parent),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
            close_fds=True,
        )
    except OSError as e:
        return False, f"起動できませんでした: {e}"
    return True, "起動しました"


class MacUnlockServer:
    """unlock_server.py を1つだけ預かる。

    tray-tools を再起動・終了しても止めない(止めると解除に使った画面共有の接続が切れて、
    Mac がロックし直すため)。起動した tray-tools は、動いているサーバーをプロセスの
    コマンドライン(viewer_dir の unlock_server.py)で見つけて引き継ぐ。止めるのはメニューの
    「動かす」をオフにしたときだけで、止める対象もこの unlock_server.py のプロセスに限る。
    """

    def __init__(self, viewer_dir: str, python: str = "pythonw",
                 port: int = DEFAULT_PORT, script: str = SERVER_SCRIPT):
        self.viewer_dir = Path(viewer_dir)
        self.python = python
        self.port = port
        self.script = script
        self._proc = None

    @property
    def log_path(self) -> Path:
        return self.viewer_dir / LOG_RELPATH

    @property
    def script_path(self) -> Path:
        return self.viewer_dir / self.script

    def server_pids(self) -> list:
        """このサーバー(viewer_dir の unlock_server.py)を動かしているプロセスの pid。"""
        pids = _script_pids(self.script_path)
        if not pids and self._proc is not None and self._proc.poll() is None:
            pids = [self._proc.pid]      # psutil が無いときの受け皿
        return pids

    def is_running(self) -> bool:
        """このサーバーが動いているか(自分が起動したものでも、前の tray-tools が起動したものでも)。"""
        if self._proc is not None and self._proc.poll() is None:
            return True
        return bool(self.server_pids())

    def state(self) -> str:
        """"running" / "stopped" / "port_busy"(このサーバーではないものがポートを使用中)。"""
        if self.is_running():
            return "running"
        if port_in_use(self.port):
            return "port_busy"
        return "stopped"

    def start(self) -> tuple:
        """(起動したか, 説明)。既に動いている/ポートが他で使用中なら起動しない。"""
        if self.is_running():
            return False, "すでに動いています"
        if port_in_use(self.port):
            return False, f"ポート {self.port} を別のプロセスが使用中です"
        if not self.script_path.is_file():
            return False, f"{self.script} が見つかりません"
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        env = dict(os.environ, PYTHONUTF8="1", PYTHONIOENCODING="utf-8")
        base = (getattr(subprocess, "CREATE_NO_WINDOW", 0)
                | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
        breakaway = 0x01000000     # CREATE_BREAKAWAY_FROM_JOB: 親がジョブに入っていても道連れにしない
        last_error = None
        for flags in (base | breakaway, base):          # ジョブが離脱を許さなければ付けずに起動
            try:
                with open(self.log_path, "ab") as log:
                    self._proc = subprocess.Popen(
                        [_resolve_python(self.python), str(self.script_path), "--port", str(self.port)],
                        cwd=str(self.viewer_dir),
                        stdin=subprocess.DEVNULL,
                        stdout=log,
                        stderr=log,
                        env=env,
                        creationflags=flags,
                        close_fds=True,
                    )
                return True, "起動しました"
            except OSError as e:
                last_error = e
                self._proc = None
        return False, f"起動できませんでした: {last_error}"

    def stop(self, timeout: float = 3.0) -> bool:
        """このサーバーのプロセスだけを止める(引き継いだものも含む)。止めたら True。"""
        stopped = False
        proc, self._proc = self._proc, None
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                proc.kill()
            stopped = True
        try:
            import psutil
        except ImportError:
            return stopped
        for pid in self.server_pids():
            try:
                p = psutil.Process(pid)
                p.terminate()
                try:
                    p.wait(timeout=timeout)
                except psutil.TimeoutExpired:
                    p.kill()
                stopped = True
            except psutil.Error:
                continue
        return stopped

    def open_log(self) -> bool:
        if not self.log_path.is_file():
            return False
        os.startfile(str(self.log_path))  # noqa: S606
        return True
