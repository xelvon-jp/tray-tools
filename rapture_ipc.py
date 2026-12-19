# rapture_ipc.py
# 付箋プロセス → 本体 への薄い送り口(Qt にも keyboard にも依存しない)。
#
# 付箋(capture_window)から本体のコマンドの口 "rapture_fifo"(main._build_command_handlers)へ
# 1行 JSON を一方通行で書くだけ。capture_process.py に置かないのは、付箋プロセスでは
# capture_process.py 自身が __main__ として動いており、capture_window から import すると
# 同じファイルが2回読み込まれてしまうため。
#
# traytools_send.send() をそのまま使わない: あちらは本体が居なければ起こしに行く(あふｗ向けの作法)。
# 付箋から本体を勝手に起こすのは不意打ちなので、居なければ False を返して終わる。
import json
import os
import time

PIPE_DIR = "\\\\.\\pipe"
# 本体の待ち受け(main.SINGLE_INSTANCE_KEY)。capture_process.MAIN_PIPE_NAME と同じ値。
MAIN_PIPE_NAME = "traytools.single-instance"
BUSY_RETRY_SECONDS = 0.05


def _write(pipe_name: str, command: str, args) -> None:
    payload = json.dumps({"command": command, "args": [str(a) for a in (args or [])]},
                         ensure_ascii=False)
    with open(f"{PIPE_DIR}\\{pipe_name}", "wb") as pipe:
        pipe.write((payload + "\n").encode("utf-8"))


def send_to_main(command: str, args=None) -> bool:
    """本体へコマンドを1つ送る。送れたら True。本体が居ない・取り込み中のまま届かないときは False。
    応答は読まない(一方通行)。例外は投げない。"""
    for attempt in range(2):
        try:
            _write(MAIN_PIPE_NAME, command, args)
            return True
        except FileNotFoundError:
            return False  # 本体が動いていない
        except OSError:
            if attempt == 0:
                time.sleep(BUSY_RETRY_SECONDS)  # 取り込み中。1度だけ出し直す
    return False


def main_is_running() -> bool:
    try:
        return MAIN_PIPE_NAME in os.listdir(PIPE_DIR)
    except OSError:
        return False
