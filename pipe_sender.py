# pipe_sender.py
# 名前付きパイプへの「1行 JSON」送信を、呼び出しスレッド(GUI)から切り離す共通の送り口。
# Qt にも keyboard にも依存しない。
#
# なぜ非同期か(2026-12-20 の実機デッドロック):
#   Windows の名前付きパイプ(QLocalServer の待ち受け)は書き込みが読み手の読み取りと
#   ほぼ同期する。本体は「付箋への進捗」を本体のメインスレッドで、付箋は「本体へのコマンド」を
#   付箋の GUI スレッドで、それぞれ同期して書いていたため、同時に書き合うと双方とも
#   相手が読んでくれず永久に止まった(本体も付箋も応答なし)。
#   open()/write() にはタイムアウトを付けられないので、書く側を専用のデーモンスレッドへ
#   逃がし、GUI/メインスレッドは「キューに積んで即戻る」だけにする。
#
# 仕様:
#   - 宛先(パイプ名)ごとに1本のワーカーがキューを順番に書く(宛先内の順序は保つ)。
#     1つの宛先が詰まっても、他の宛先と呼び出し側は進む。
#   - coalesce_key を付けたものは「最新だけで足りる」通知(progress / refresh)。まだ書かれて
#     いない同じ key の古いものは捨て、新しいものを末尾に積む(stop/seek/start 等は落とさない)。
#   - キューが上限を超えたら、古い coalesce 可能なものから、無ければ最古のものから捨てる。
#   - 宛先が無い(FileNotFoundError)なら、その宛先の待ちをすべて捨てる。取り込み中の
#     OSError(取り込み中)は 0.05 秒おきに最大約2秒出し直す。
#   - ワーカーは daemon。キューが空になれば終わり、次の送信で起き直す。プロセス終了を妨げない。
import sys
import threading
import time
from collections import deque

PIPE_DIR = "\\\\.\\pipe"
BUSY_RETRY_SECONDS = 0.05
BUSY_RETRIES = 40   # 取り込み中は 0.05 秒おきに最大 約2秒(専用スレッドなので待ってよい)
MAX_QUEUED = 200


def _default_writer(pipe_name: str, payload: str) -> None:
    if sys.platform == "darwin":
        import pipe_mac
        pipe_mac.write(pipe_name, (payload + "\n").encode("utf-8"))
        return
    with open(f"{PIPE_DIR}\\{pipe_name}", "wb") as pipe:
        pipe.write((payload + "\n").encode("utf-8"))


class PipeSender:
    def __init__(self, writer=None, max_queued: int = MAX_QUEUED):
        self._writer = writer or _default_writer
        self._max = max_queued
        self._lock = threading.Lock()
        self._queues = {}      # パイプ名 -> deque[(coalesce_key, payload)]
        self._running = set()  # ワーカーが動いているパイプ名
        self.dropped = 0       # 上限・coalesce で捨てた数(診断用)

    def submit(self, pipe_name: str, payload: str, coalesce_key=None) -> None:
        """payload(1行の JSON 文字列)を pipe_name へ送る予約をして、すぐ戻る。"""
        with self._lock:
            q = self._queues.setdefault(pipe_name, deque())
            if coalesce_key is not None:
                kept = deque(item for item in q if item[0] != coalesce_key)
                self.dropped += len(q) - len(kept)
                q.clear()
                q.extend(kept)
            q.append((coalesce_key, payload))
            while len(q) > self._max:
                victim = next((i for i, item in enumerate(q) if item[0] is not None), 0)
                del q[victim]
                self.dropped += 1
            if pipe_name in self._running:
                return
            self._running.add(pipe_name)
        threading.Thread(target=self._work, args=(pipe_name,), daemon=True,
                         name=f"pipe-sender:{pipe_name}").start()

    def pending(self, pipe_name: str = None) -> int:
        with self._lock:
            if pipe_name is not None:
                return len(self._queues.get(pipe_name, ()))
            return sum(len(q) for q in self._queues.values())

    def _work(self, pipe_name: str) -> None:
        while True:
            with self._lock:
                q = self._queues.get(pipe_name)
                if not q:
                    self._queues.pop(pipe_name, None)
                    self._running.discard(pipe_name)
                    return
                _key, payload = q.popleft()
            try:
                self._write_once(pipe_name, payload)
            except FileNotFoundError:
                with self._lock:  # 宛先が居ない。残りも届かないので捨てる
                    self._queues.pop(pipe_name, None)
            except Exception:  # noqa: BLE001  1通の失敗でワーカーを止めない
                pass

    def _write_once(self, pipe_name: str, payload: str) -> None:
        for attempt in range(BUSY_RETRIES + 1):
            try:
                self._writer(pipe_name, payload)
                return
            except FileNotFoundError:
                raise
            except OSError:
                if attempt >= BUSY_RETRIES:
                    return  # 取り込み中のまま届かない。この1通は諦める
                time.sleep(BUSY_RETRY_SECONDS)


default_sender = PipeSender()


def post(pipe_name: str, payload: str, coalesce_key=None) -> None:
    default_sender.submit(pipe_name, payload, coalesce_key)
