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
import sys
import pipe_sender

PIPE_DIR = "\\\\.\\pipe"
# 本体の待ち受け(main.SINGLE_INSTANCE_KEY)。capture_process.MAIN_PIPE_NAME と同じ値。
MAIN_PIPE_NAME = "traytools.single-instance"


def send_to_main(command: str, args=None) -> bool:
    """本体へコマンドを1つ送る予約をして、すぐ戻る(GUI スレッドを待たせない)。

    戻り値は「本体が居て、送りに出せたか」。居なければ False。実際の書き込みは
    pipe_sender のワーカーが行う(本体が付箋へ同時に書いていても詰まらない)。
    応答は読まない(一方通行)。例外は投げない。
    進捗の再読込(rapture_fifo の refresh)は最新だけ送れば足りるので、溜まったら古いものを捨てる。"""
    if not main_is_running():
        return False
    try:
        key = None
        if command == "rapture_fifo" and args and str(args[0]) == "refresh":
            key = ("refresh", tuple(str(a) for a in args[1:]))
        payload = json.dumps({"command": command, "args": [str(a) for a in (args or [])]},
                             ensure_ascii=False)
        pipe_sender.post(MAIN_PIPE_NAME, payload, key)
        return True
    except Exception:  # noqa: BLE001
        return False


def main_is_running() -> bool:
    if sys.platform == "darwin":
        import pipe_mac
        return pipe_mac.is_listening(MAIN_PIPE_NAME)
    try:
        return MAIN_PIPE_NAME in os.listdir(PIPE_DIR)
    except OSError:
        return False
