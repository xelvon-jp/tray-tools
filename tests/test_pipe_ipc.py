# tests/test_pipe_ipc.py
# 本体⇄付箋のパイプ送信が GUI/メインスレッドを待たせないことの試験(2026-12-20 のデッドロック再現)。
#   (a) 読み手のいない本物の名前付きパイプへ送っても、呼び出しが即座に戻る
#   (b) 本体役と付箋役の2プロセスが同時に相手へ書き合っても詰まらない
#       --sync を付けると修正前と同じ「同期書き込み」で同じ試験をする(ハングすることの確認用)
#   (c) 順序が保たれる  (d) progress は最新だけ送られる  (e) 宛先が居なければ捨てて詰まらない
# 実プロセスは試験用のパイプ名(常駐の本体・付箋とは別)で動かし、終わったら必ず殺す。
#
#   & "$env:USERPROFILE\.venvs\tray-tools\Scripts\python.exe" tests\test_pipe_ipc.py [--sync]
import faulthandler
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

PIPE_DIR = "\\\\.\\pipe"
N = 150  # 1役あたりの送信数(キュー上限 200 未満。上限の挙動は単体試験で見る)


# ---------------------------------------------------------------
# 役(別プロセス)
# ---------------------------------------------------------------
def _role(kind: str, me: str, peer: str, sync: bool) -> int:
    faulthandler.dump_traceback_later(60, exit=True)
    from PySide6.QtCore import QTimer
    from PySide6.QtNetwork import QLocalServer
    from PySide6.QtWidgets import QApplication
    app = QApplication(sys.argv)
    got = {"n": 0}
    server = QLocalServer()
    QLocalServer.removeServer(me)
    if not server.listen(me):
        print("listen 失敗", server.errorString())
        return 2

    def on_conn():
        while server.hasPendingConnections():
            sock = server.nextPendingConnection()
            # 本物(main.py / capture_process.py)と同じ: 来たその場で読み取りを待って1行受ける
            if sock.bytesAvailable() or sock.waitForReadyRead(1000):
                data = bytes(sock.readAll()).decode("utf-8", "replace")
                got["n"] += len([ln for ln in data.splitlines() if ln.strip()])
            sock.disconnectFromServer()
            sock.deleteLater()
    server.newConnection.connect(on_conn)

    if kind == "mute":  # 待ち受けだけ作って、読み取りには一切応じない(イベントループを回さない)
        print("READY", flush=True)
        time.sleep(40)
        return 0

    import capture_process
    import rapture_ipc
    if kind == "sticky":
        rapture_ipc.MAIN_PIPE_NAME = peer

    def sync_write(pipe, command, args):
        payload = json.dumps({"command": command, "args": args}, ensure_ascii=False)
        with open(f"{PIPE_DIR}\\{pipe}", "wb") as p:
            p.write((payload + "\n").encode("utf-8"))

    sent = {"n": 0}

    def send_one():
        i = sent["n"]
        try:
            if kind == "main":   # 本体役: メインスレッドから付箋へ進捗を書く
                if sync:
                    sync_write(peer, "fifo_progress", [i])
                else:
                    capture_process.post(peer, "fifo_progress", [i])  # key 無し=全部届ける
            else:                # 付箋役: GUI スレッドから本体へコマンドを書く
                if sync:
                    sync_write(peer, "rapture_fifo", ["seek", str(i)])
                else:
                    rapture_ipc.send_to_main("rapture_fifo", ["seek", str(i)])
        except OSError:
            pass
        sent["n"] += 1

    t0 = time.time()
    while peer not in os.listdir(PIPE_DIR) and time.time() - t0 < 20:
        app.processEvents()
        time.sleep(0.05)
    print("READY", flush=True)
    sys.stdin.readline()  # 親の「開始」合図(両方が揃ってから同時に書き始める)

    state = {"done_at": None, "last": 0.0}

    def tick():
        if time.time() - state["last"] > 3:
            state["last"] = time.time()
            print(f"PROG {kind} sent={sent['n']} recv={got['n']}", flush=True)
        for _ in range(10):
            if sent["n"] < N:
                send_one()
        if sent["n"] >= N and got["n"] >= N and state["done_at"] is None:
            state["done_at"] = time.time()
            print(f"DONE sent={sent['n']} recv={got['n']}", flush=True)
        if state["done_at"] and time.time() - state["done_at"] > 1.0:
            app.quit()   # 相手の書き込みが残っていれば受けきってから終わる
    timer = QTimer()
    timer.timeout.connect(tick)
    timer.start(0)
    app.exec()
    return 0


# ---------------------------------------------------------------
# 親
# ---------------------------------------------------------------
def _spawn(kind, me, peer, sync):
    args = [sys.executable, str(Path(__file__).resolve()), "--role", kind, me, peer]
    if sync:
        args.append("--sync")
    return subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace")


def _wait_ready(p, timeout=30):
    t0 = time.time()
    while time.time() - t0 < timeout:
        line = p.stdout.readline()
        if line.strip() == "READY":
            return True
        if not line and p.poll() is not None:
            return False
    return False


def _kill(*procs):
    for p in procs:
        try:
            if p.poll() is None:
                p.kill()
        except OSError:
            pass


failures = []


def check(name, cond, detail=""):
    print(("OK   " if cond else "NG   ") + name + (f"  {detail}" if detail else ""))
    if not cond:
        failures.append(name)


def test_mutual_write(sync: bool, limit=25) -> bool:
    tag = f"traytools.test.ipc.{os.getpid()}"
    a, b = f"{tag}.main", f"{tag}.sticky"
    pa = _spawn("main", a, b, sync)
    pb = _spawn("sticky", b, a, sync)
    try:
        if not (_wait_ready(pa) and _wait_ready(pb)):
            return False
        for p in (pa, pb):
            p.stdin.write("go\n")
            p.stdin.flush()
        results = {}
        last = {}

        def reader(name, p):
            for line in p.stdout:
                if line.startswith("DONE"):
                    results[name] = line.strip()
                    return
                if line.startswith("PROG"):
                    last[name] = line.strip()
        ths = [threading.Thread(target=reader, args=(n, p), daemon=True)
               for n, p in (("main", pa), ("sticky", pb))]
        for t in ths:
            t.start()
        deadline = time.time() + limit
        for t in ths:
            t.join(max(0.1, deadline - time.time()))
        hung = any(t.is_alive() for t in ths)
        print("     結果:", f"時間切れ(ハング) 完了={results} 最後の経過={last}" if hung else results)
        return not hung and len(results) == 2
    finally:
        _kill(pa, pb)


def test_nonblocking_to_mute():
    import capture_process
    import rapture_ipc
    name = f"traytools.test.ipc.mute.{os.getpid()}"
    pm = _spawn("mute", name, "x", False)
    try:
        check("(a)準備: 読み手のいない待ち受けが立った", _wait_ready(pm, 20))
        t0 = time.time()
        for i in range(50):
            capture_process.post(name, "fifo_progress", [i])
        dt = time.time() - t0
        check("(a) 読み手のいないパイプへ50通積んでも即戻る", dt < 0.5, f"{dt*1000:.0f}ms")
        rapture_ipc.MAIN_PIPE_NAME = name
        t0 = time.time()
        r = rapture_ipc.send_to_main("rapture_fifo", ["seek", "x", "1", "menu"])
        dt = time.time() - t0
        check("(a) send_to_main も即戻る(True)", r is True and dt < 0.2, f"{dt*1000:.0f}ms r={r}")
        rapture_ipc.MAIN_PIPE_NAME = "traytools.test.ipc.absent"
        check("(e) 本体が居なければ False で即戻る", rapture_ipc.send_to_main("rapture_fifo", ["stop"]) is False)
    finally:
        _kill(pm)


def test_pipe_sender_unit():
    import pipe_sender
    log, gate = [], threading.Event()

    def writer(pipe, payload):
        gate.wait(5)
        log.append((pipe, payload))
    s = pipe_sender.PipeSender(writer=writer)
    t0 = time.time()
    s.submit("p", "start")
    time.sleep(0.05)  # ワーカーが start を持って詰まる
    for i in range(5):
        s.submit("p", f"progress{i}", coalesce_key="progress")
    s.submit("p", "seek")
    s.submit("p", "progress-last", coalesce_key="progress")
    s.submit("p", "stop")
    s.submit("q", "other")
    check("(a) 詰まっていても submit は即戻る", time.time() - t0 < 0.5)
    gate.set()
    t0 = time.time()
    while s.pending() and time.time() - t0 < 5:
        time.sleep(0.02)
    time.sleep(0.1)
    p_log = [x[1] for x in log if x[0] == "p"]
    check("(c) stop/seek/start は落ちず順序どおり",
          [x for x in p_log if not x.startswith("progress")] == ["start", "seek", "stop"], str(p_log))
    check("(d) progress は最新だけ", [x for x in p_log if x.startswith("progress")] == ["progress-last"], str(p_log))
    check("(c) 全体の順序", p_log == ["start", "seek", "progress-last", "stop"], str(p_log))
    check("(c) 別宛先も届く", ("q", "other") in log)

    gate2, log2 = threading.Event(), []
    s2 = pipe_sender.PipeSender(writer=lambda p, x: (gate2.wait(5), log2.append(x)), max_queued=5)
    s2.submit("p", "first")
    time.sleep(0.05)
    s2.submit("p", "keep1")
    s2.submit("p", "prog", coalesce_key="k")
    for i in range(10):
        s2.submit("p", f"keep{i+2}")
    gate2.set()
    time.sleep(0.5)
    check("上限超過では coalesce 可能なものを先に捨てる", "prog" not in log2 and len(log2) <= 6, str(log2))

    n = []

    def gone(pipe, payload):
        n.append(payload)
        time.sleep(0.05)
        raise FileNotFoundError
    s3 = pipe_sender.PipeSender(writer=gone)
    for i in range(5):
        s3.submit("x", f"m{i}")
    time.sleep(0.4)
    check("(e) 宛先が無ければ待ちを捨てて終わる", s3.pending() == 0 and len(n) <= 2, f"tries={len(n)}")


def main():
    sync = "--sync" in sys.argv
    faulthandler.dump_traceback_later(150, exit=True)
    if sync:
        ok = test_mutual_write(True, limit=20)
        print("修正前(同期書き込み)の相互書き込み:", "完走(再現せず)" if ok else "ハング(デッドロック再現)")
        return 0
    test_pipe_sender_unit()
    test_nonblocking_to_mute()
    check("(b) 本体役と付箋役が同時に書き合っても完走する", test_mutual_write(False))
    print("失敗:", failures if failures else "なし")
    return 1 if failures else 0


if __name__ == "__main__":
    if "--role" in sys.argv:
        i = sys.argv.index("--role")
        sys.exit(_role(sys.argv[i + 1], sys.argv[i + 2], sys.argv[i + 3], "--sync" in sys.argv))
    sys.exit(main())
