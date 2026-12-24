# pipe_mac.py
# Mac 用: 名前付きパイプ(\\.\pipe\)の代わり。Qt にも依存しない。
#
# QLocalServer の待ち受けは、Mac では一時フォルダ($TMPDIR)に置かれるソケットファイルになる。
# 名前の付け方と中身(1行の UTF-8 JSON)は Windows と同じで、違うのは「一覧の取り方」と
# 「書き方」だけなので、その2つをここに持つ(capture_process / pipe_sender / rapture_ipc が使う)。
import os
import socket
import tempfile

CONNECT_TIMEOUT = 2.0


def path_of(name: str) -> str:
    return os.path.join(tempfile.gettempdir(), name)


def _pid_alive(pid: int) -> bool:
    try:
        # 自分が起こした子は、終わっても刈り取るまでは「生きている」ように見えるので先に刈り取る
        os.waitpid(pid, os.WNOHANG)
    except OSError:
        pass
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True
    return True


def list_names(prefix: str = "traytools.") -> list:
    """待ち受けの名前の一覧。Windows のパイプと違い、プロセスが落ちるとファイルだけが残る。
    名前の末尾が pid のもの(付箋・待機役)は、生きているものだけを返し、残骸は消す。"""
    found = []
    for name in os.listdir(tempfile.gettempdir()):
        if not name.startswith(prefix):
            continue
        tail = name.rsplit(".", 1)[-1]
        if tail.isdigit() and not _pid_alive(int(tail)):
            try:
                os.unlink(path_of(name))
            except OSError:
                pass
            continue
        found.append(name)
    return found


def is_listening(name: str) -> bool:
    """その名前で実際に待ち受けているか(残骸のファイルでは True にしない)。"""
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(CONNECT_TIMEOUT)
            s.connect(path_of(name))
        return True
    except OSError:
        return False


def write(name: str, data: bytes) -> None:
    """1通書く。相手が居なければ FileNotFoundError(Windows の open() と同じ例外にそろえる)。"""
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.settimeout(CONNECT_TIMEOUT)
        try:
            s.connect(path_of(name))
        except ConnectionRefusedError as e:
            raise FileNotFoundError(name) from e
        s.sendall(data)
