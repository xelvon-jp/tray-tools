# mcp_server.py
# 常駐している tray-tools を、Claude Code から道具として呼べるようにする MCP サーバー。
#
# 何をしているのか
# ----------------
# 既にある外部コマンドの口(名前付きパイプ + traytools_send.py)に、説明書を付けて
# 差し出すだけ。新しい口は開けない。**セキュリティ上、できることは増えていない** ——
# 名前付きパイプは今でもこのマシン上の何からでも書ける。増えるのは
#   - Claude が「そういう道具がある」と知っている状態
#   - 道具ごとに承認の粒度を分けられること(status は読むだけ、sleep は要確認)
# の2つ。
#
# 何を載せるか(main.py の _build_command_handlers と同じ線引き)
# -------------------------------------------------------------
# 載せてよいのは「常駐しているこのプロセスでなければできないこと」だけ。
# ファイル操作もアプリ起動も呼ぶ側が直接できるので載せない。口を通る危険だけが増える。
#
# capture がこの線引きの分かりやすい例で、mss のインスタンスを都度作ると COM/GC 衝突で
# 落ちるため(2026-08-28 に8回)、常駐が抱えているものを通すしか安全な手が無い。
#
# 逆に「画像そのものを返す」ことはしない。撮ったファイルのパスを返せば、読む側は普通に
# ファイルを開けばよく、数MBを base64 で流す必要がない。
#
# PySide6 を import しない
# ------------------------
# このサーバーは Claude Code の起動ごとに立つ。Qt の import だけで1秒近くかかるので、
# それがそのまま毎回の起動遅延になる。traytools_send.py と同じ制約を引き継ぐ
# (MCP の SDK も使わない。stdio 上の JSON-RPC は数十行で足りるうえ、venv に依存を
#  増やさずに済む)。
#
# 約束ごと(stdio トランスポート)
# ------------------------------
# - メッセージは JSON-RPC 2.0 を1行1件、改行区切り。**メッセージ内に改行を含めない**
# - **stdout には MCP のメッセージ以外を一切書かない。** 診断は stderr へ
# - UTF-8
#
# 常駐が起きていなければ
# ----------------------
# 起こしには行かず、「起きていない」と返す。traytools_send.send() は未起動なら本体を
# 起動して最大6秒待つが、それはあふｗから呼ぶときの作法で、道具として呼ばれる場面で
# 黙って常駐を起こすのは筋が違う。
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import traytools_send  # noqa: E402  (標準ライブラリだけ)

SERVER_NAME = "tray-tools"
SERVER_VERSION = "1.0.0"

# こちらが話せる版。クライアントが同じものを求めてきたらそれを返し、知らない版なら
# こちらの最新を返す(仕様どおり。相手が対応できなければ相手が切る)。
SUPPORTED_PROTOCOLS = ("2025-06-18", "2025-03-26", "2024-11-05")
LATEST_PROTOCOL = SUPPORTED_PROTOCOLS[0]

# 応答を待つ上限(秒)。pushover だけは外へ HTTP を投げるので長い。
TIMEOUTS = {"pushover": 25.0}
DEFAULT_TIMEOUT = 8.0
SELECT_TIMEOUT = 75.0  # capture の select: 常駐側の選択上限(60秒)より少し長く

INSTRUCTIONS = (
    "常駐している tray-tools を操作します。"
    "長い作業を始める前に keep_awake で PC が寝るのを止め、終わったら必ず解除してください。"
    "作業前に status を見ると、スリープ予約が入っていないかが分かります。"
)


# ---------------------------------------------------------------------------
# 道具の一覧
# ---------------------------------------------------------------------------
# annotations はクライアントが承認の重さを決める材料になる。読むだけのものに
# readOnlyHint を付けておくと、都度確認せずに使える設定にしやすい。
def _tool(name, title, description, properties=None, required=None, **annotations):
    return {
        "name": name,
        "title": title,
        "description": description,
        "inputSchema": {
            "type": "object",
            "properties": properties or {},
            "required": required or [],
            # 知らないキーを黙って受けると、綴りを間違えたまま気づけない。
            "additionalProperties": False,
        },
        "annotations": {"title": title, **annotations},
    }


# click / key / type 共通の focus / restore の説明
FOCUS_DESC = (
    "既定(false)は前面化しない。focus=true にすると、対象が前面でなくても次を**すべて**満たすときだけ"
    "対象窓を前面化してから送る: 最小化・管理者権限でない / ユーザーが直近3秒以上操作していない / "
    "対象が前面化の許可リスト(settings.json の input.focus_allow。既定は msedge.exe の「Muse」窓のみ)に入っている。"
    "前面化後に本当に対象が前面になったと確かめられなければ、入力は1件も送らず「前面化に失敗」と返す。"
    "送って撮影したあと、元の前面窓へ戻す(restore=false で戻さない)。窓の移動・サイズ変更・最小化・起動はしない。"
    "dry=true と併用すると、前面化せず「前面化すれば送れるか」だけ返す"
)
FOCUS_PROP = {"type": "boolean", "description": "true で、条件を満たすときだけ前面化してから送る(既定 false)"}
RESTORE_PROP = {"type": "boolean", "description": "focus=true で前面化したとき、送信後に元の前面窓へ戻すか(既定 true)"}

TOOLS = [
    _tool(
        "status",
        "tray-tools の状態を見る",
        "スリープ抑止・スリープ予約・画面ミラー・付箋の枚数・マウスジグラーの状態を返す。"
        "長い作業を始める前に、寝る予約が入っていないかを確かめるのに使う。",
        readOnlyHint=True,
    ),
    _tool(
        "keep_awake",
        "スリープ抑止の入切",
        "PC が寝るのを止める／止めるのをやめる。長い作業を始める前に on にして、"
        "終わったら必ず off にすること。分を指定すればその時間で自動的に切れる。",
        {
            "state": {
                "type": "string",
                "enum": ["on", "off"],
                "description": "on で抑止を掛ける、off で解除する",
            },
            "minutes": {
                "type": "integer",
                "minimum": 1,
                "description": "on のときだけ有効。省略すると無期限",
            },
        },
        ["state"],
        idempotentHint=True,
    ),
    _tool(
        "sleep_pc",
        "スリープ／休止の予約",
        "指定した秒数のあとに PC を寝かせる。cancel で予約を取り消す。"
        "予約の時刻になってもすぐには寝ず、声を掛けてから少し待つ。"
        "**作業中に寝られると困るので、頼まれていないのに呼ばないこと。**",
        {
            "action": {
                "type": "string",
                "enum": ["sleep", "hibernate", "cancel"],
                "description": "sleep=スリープ / hibernate=休止状態 / cancel=予約の取り消し",
            },
            "seconds": {
                "type": "integer",
                "minimum": 0,
                "description": "何秒後に寝るか。省略すると猶予のあとすぐ",
            },
        },
        ["action"],
        destructiveHint=True,
    ),
    _tool(
        "notify",
        "トーストを出す",
        "画面にトーストを1枚出す。長い処理の節目を知らせる用。音は鳴らない。",
        {"message": {"type": "string", "description": "出す本文"}},
        ["message"],
    ),
    _tool(
        "beep",
        "音を鳴らす",
        "音を1つ鳴らす。トーストより強い合図で、画面を見ていなくても気づける。"
        "OS のサウンド設定に従うので、消していれば鳴らない。",
        {
            "kind": {
                "type": "string",
                "enum": ["ok", "done", "warn", "error", "ask"],
                "description": "ok=区切り / done=完了 / warn=警告 / error=失敗 / ask=確認待ち",
            }
        },
    ),
    _tool(
        "pushover",
        "スマホへ通知を送る",
        "Pushover でスマホへプッシュ通知を送る。席を外していても届く。"
        "トークンが登録されていなければ失敗する。",
        {
            "message": {"type": "string", "description": "本文"},
            "title": {"type": "string", "description": "見出し"},
            "priority": {
                "type": "integer",
                "minimum": -2,
                "maximum": 2,
                "description": "-2〜2。1 で高優先度、2 は確認するまで鳴り続ける",
            },
            "sound": {"type": "string", "description": "通知音の名前"},
        },
        ["message"],
        openWorldHint=True,
    ),
    _tool(
        "read_log",
        "操作ログを読む",
        "tray-tools の操作ログの末尾を読む。いつ何が実行されたかが分かる。",
        {
            "lines": {
                "type": "integer",
                "minimum": 1,
                "description": "読む行数。省略すると20行",
            }
        },
        readOnlyHint=True,
    ),
    _tool(
        "capture",
        "画面を撮る",
        "画面を1枚撮って保存し、そのパスを返す。返ってきたパスをファイルとして読めば"
        "中身を見られる。画面に出ているエラーや、いまの表示を確かめたいときに使う。",
        {
            "screen": {
                "type": "integer",
                "minimum": 1,
                "description": "撮る画面の番号(1始まり)。省略すると全画面をまとめて1枚",
            },
            "x": {"type": "integer", "description": "region 指定: 左上のX(仮想デスクトップの論理座標)"},
            "y": {"type": "integer", "description": "region 指定: 左上のY(仮想デスクトップの論理座標)"},
            "width": {"type": "integer", "minimum": 1, "description": "region 指定: 幅"},
            "height": {"type": "integer", "minimum": 1, "description": "region 指定: 高さ"},
            "window": {
                "type": "string",
                "description": "窓を指定して、その窓の矩形だけを撮る。exe名(例: chrome.exe)か hwnd(windows で分かる)。"
                "窓は動かさない・前面化しない。最小化なら撮れずエラー。他の窓が重なっていれば"
                "応答に「重なり: …」の警告が付く(画面から切り出すので重なりも写る)。"
                "同じexeの窓が複数なら一覧を返すので hwnd で指定し直す。screen/x/y/select とは同時に使えない",
            },
            "select": {
                "type": "boolean",
                "description": "true なら範囲選択のオーバーレイを画面に出し、ユーザーがドラッグ"
                "(またはクリックでウィンドウ単位)で選んだ範囲を撮る。キャンセル時は撮らずにその旨を返す。"
                "**画面に出て人の操作を待つので、頼まれていないのに使わないこと。**"
                "x/y/width/height・screen とは同時に使えない",
            },
        },
    ),
    _tool(
        "windows",
        "窓の一覧を見る",
        "可視の最上位窓を1窓1行で返す(hwnd・exe名・PID・タイトル・クラス・矩形・モニタ番号・"
        "最小化/TOPMOST/管理者権限/前面の別)。矩形は capture と同じ論理座標。"
        "どの窓がどこにあるかを知ってから capture の window= や範囲指定をするのに使う。"
        "既定は最小化・ツール窓・タイトル空を除く。読むだけで、窓の移動・前面化・入力はしない。",
        {
            "exe": {"type": "string", "description": "exe名の部分一致で絞る(大文字小文字は無視)"},
            "title": {"type": "string", "description": "タイトルの部分一致で絞る"},
            "all": {"type": "boolean", "description": "true で最小化・ツール窓・タイトル空の窓も含める"},
        },
        readOnlyHint=True,
    ),
    _tool(
        "click",
        "窓を崩さずクリックする",
        "computer-use の代わりに、対象窓へマウスクリックを送る(SendInput)。**前面にある対象窓にだけ送る。"
        "窓は動かさない**(移動・サイズ変更・最小化・アプリ起動をしない。既定は前面化もしない)。"
        "対象が前面でない・座標の一番上が別の窓・管理者権限の窓・最小化・座標が窓の外、のどれかなら"
        "送らずに理由と次の手を返す(承認は不要。確認は自動)。成功すると実行後の窓の画像パスを返す。"
        "座標は windows / capture と同じ論理座標。送信後カーソルは元の位置へ戻す。"
        "dry=true なら確認だけして送らない。**入力を送るので readOnly ではない。** " + FOCUS_DESC,
        {
            "window": {"type": "string", "description": "対象窓。exe名(例: chrome.exe)か hwnd(windows で分かる)。"
                       "同じexeが複数なら一覧つきのエラーになるので hwnd で指定し直す"},
            "x": {"type": "integer", "description": "クリックするX(論理座標)"},
            "y": {"type": "integer", "description": "クリックするY(論理座標)"},
            "button": {"type": "string", "enum": ["left", "right"], "description": "既定 left"},
            "double": {"type": "boolean", "description": "true でダブルクリック"},
            "dry": {"type": "boolean", "description": "true なら確認だけして送らない"},
            "focus": FOCUS_PROP,
            "restore": RESTORE_PROP,
        },
        ["window", "x", "y"],
        readOnlyHint=False, destructiveHint=False, openWorldHint=False,
    ),
    _tool(
        "key",
        "窓を崩さずキーを押す",
        "computer-use の代わりに、対象窓へキー入力を1つ送る(SendInput)。**前面にある対象窓にだけ送る。"
        "窓は動かさない**。違えば送らずに理由を返す(確認は自動)。"
        "keys は \"ctrl+r\" \"enter\" \"alt+left\" \"f5\" \"ctrl+shift+t\" の形式(修飾は ctrl/shift/alt)。"
        "Win キー系と ctrl+alt+del は拒否。成功すると実行後の窓の画像パスを返す。"
        "dry=true なら確認だけして送らない。**入力を送るので readOnly ではない。** " + FOCUS_DESC,
        {
            "window": {"type": "string", "description": "対象窓。exe名か hwnd(windows で分かる)"},
            "keys": {"type": "string", "description": "例: ctrl+r / enter / alt+left / f5 / ctrl+shift+t"},
            "dry": {"type": "boolean", "description": "true なら確認だけして送らない"},
            "focus": FOCUS_PROP,
            "restore": RESTORE_PROP,
        },
        ["window", "keys"],
        readOnlyHint=False, destructiveHint=False, openWorldHint=False,
    ),
    _tool(
        "type",
        "窓を崩さず文字を入力する",
        "computer-use の代わりに、対象窓へ文字列を入力する(KEYEVENTF_UNICODE)。**前面にある対象窓にだけ"
        "送る。窓は動かさない**。違えば送らずに理由を返す(確認は自動)。上限1000文字。"
        "改行は Enter キーとして送る。成功すると実行後の窓の画像パスを返す(本文は操作ログに残さず文字数だけ)。"
        "dry=true なら確認だけして送らない。**入力を送るので readOnly ではない。** " + FOCUS_DESC,
        {
            "window": {"type": "string", "description": "対象窓。exe名か hwnd(windows で分かる)"},
            "text": {"type": "string", "description": "入力する本文(最大1000文字)"},
            "dry": {"type": "boolean", "description": "true なら確認だけして送らない"},
            "focus": FOCUS_PROP,
            "restore": RESTORE_PROP,
        },
        ["window", "text"],
        readOnlyHint=False, destructiveHint=False, openWorldHint=False,
    ),
    _tool(
        "bookmark",
        "フォルダブックマークを開く",
        "フォルダブックマークのピッカーを画面に出す。パスを渡すと、その場で登録できる。"
        "**画面に窓が出るので、頼まれていないのに呼ばないこと。**",
        {"path": {"type": "string", "description": "登録したいフォルダのパス"}},
    ),
    _tool(
        "agent_loop",
        "疑似エージェントループを操作する",
        "Copilot アプリを相手にした疑似エージェントループの起動・状態・停止。"
        "action=start は非同期で常駐スレッドに投げる(すぐに戻る)。既定は dry-run で、"
        "Copilot が返したコードを実行せずログに残して止まる。--auto を付けたときだけ"
        "PowerShell に流す。危険パターン(Remove-Item / 外部通信など)を検出したら"
        "実行せずに停止する。"
        "**Copilot に投稿する副作用がある。頼まれていないのに呼ばないこと。**",
        {
            "action": {
                "type": "string",
                "enum": ["status", "start", "cancel"],
                "description": "status=状態確認 / start=開始 / cancel=停止要求",
            },
            "prompt_file": {
                "type": "string",
                "description": "action=start のときの1周目プロンプトのファイルパス(watch のときは不要)",
            },
            "watch": {
                "type": "boolean",
                "description": "監視モード。人が Copilot に投稿した直後から引き取って回す。prompt_file は不要",
            },
            "auto": {
                "type": "boolean",
                "description": "true で PowerShell を自動実行。既定は false(dry-run)",
            },
            "max_rounds": {
                "type": "integer",
                "minimum": 1,
                "description": "上限周回。既定10",
            },
            "finish_word": {
                "type": "string",
                "description": "応答に含まれたら完了とみなす語(例: <DONE>)",
            },
        },
        ["action"],
        destructiveHint=True,
    ),
]

TOOLS_BY_NAME = {tool["name"]: tool for tool in TOOLS}


# ---------------------------------------------------------------------------
# 道具 → 既存コマンドへの翻訳
# ---------------------------------------------------------------------------
def _to_command(name: str, params: dict):
    """(コマンド名, 引数リスト) を返す。引数が不正なら ValueError。"""
    if name == "status":
        return "status", []

    if name == "keep_awake":
        state = params.get("state")
        if state not in ("on", "off"):
            raise ValueError("state は on か off です")
        args = [state]
        minutes = params.get("minutes")
        if minutes is not None:
            if state == "off":
                raise ValueError("off に分は指定できません")
            args.append(str(int(minutes)))
        return "keep-awake", args

    if name == "sleep_pc":
        action = params.get("action")
        if action == "cancel":
            return "sleep", ["cancel"]
        if action not in ("sleep", "hibernate"):
            raise ValueError("action は sleep / hibernate / cancel です")
        seconds = params.get("seconds")
        args = [str(int(seconds))] if seconds is not None else []
        if action == "hibernate":
            # 本体は「秒 → hibernate」の並びで読むが、秒を省いて hibernate だけでも
            # 受け付ける(_sleep_command が先頭の hibernate を見ている)。
            args.append("hibernate")
        return "sleep", args

    if name == "notify":
        message = (params.get("message") or "").strip()
        if not message:
            raise ValueError("message が空です")
        return "notify", [message]

    if name == "beep":
        return "beep", [params.get("kind") or "done"]

    if name == "pushover":
        message = (params.get("message") or "").strip()
        if not message:
            raise ValueError("message が空です")
        args = [message]
        for key, flag in (("title", "--title"), ("priority", "--priority"), ("sound", "--sound")):
            value = params.get(key)
            if value is not None:
                args += [flag, str(value)]
        return "pushover", args

    if name == "read_log":
        lines = params.get("lines")
        return "log", ([str(int(lines))] if lines is not None else [])

    if name == "capture":
        screen = params.get("screen")
        window = (params.get("window") or "").strip() if isinstance(params.get("window"), str) else ""
        if params.get("window") is not None and not window:
            raise ValueError("window が空です")
        region_keys = ("x", "y", "width", "height")
        given = [k for k in region_keys if params.get(k) is not None]
        select = params.get("select") is True
        if window:
            if given or select or screen is not None:
                raise ValueError("window は screen / select / x,y,width,height と同時に使えません")
            return "capture", [f"--window={window}"]
        if given:
            if len(given) != 4:
                raise ValueError("region には x, y, width, height の4つが全部必要です")
            if select or screen is not None:
                raise ValueError("region は screen / select と同時に使えません")
            x, y, w, h = (int(params[k]) for k in region_keys)
            if w <= 0 or h <= 0:
                raise ValueError("width と height は 1 以上です")
            return "capture", [f"--region={x},{y},{w},{h}"]
        if select:
            if screen is not None:
                raise ValueError("select は screen と同時に使えません")
            return "capture", ["--select"]
        return "capture", ([str(int(screen))] if screen is not None else [])

    if name == "windows":
        args = []
        for key in ("exe", "title"):
            value = (params.get(key) or "").strip() if isinstance(params.get(key), str) else ""
            if value:
                args.append(f"{key}={value}")
        if params.get("all") is True:
            args.append("--all")
        return "windows", args

    if name in ("click", "key", "type"):
        window = params.get("window")
        window = window.strip() if isinstance(window, str) else ""
        if not window:
            raise ValueError("window が必要です")
        args = [f"--window={window}"]
        if name == "click":
            for k in ("x", "y"):
                v = params.get(k)
                if isinstance(v, bool) or not isinstance(v, int):
                    raise ValueError(f"{k} は整数です")
            button = params.get("button") or "left"
            if button not in ("left", "right"):
                raise ValueError("button は left / right です")
            args += [f"--button={button}"]
            if params.get("double") is True:
                args.append("--double")
            args += [str(params["x"]), str(params["y"])]
        elif name == "key":
            keys = params.get("keys")
            if not isinstance(keys, str) or not keys.strip():
                raise ValueError("keys が必要です")
            args.append(f"--keys={keys.strip()}")
        else:
            text = params.get("text")
            if not isinstance(text, str) or text == "":
                raise ValueError("text が必要です")
            args.append(f"--text={text}")  # 本文は加工しない(前後の空白・改行も入力のうち)
        if params.get("dry") is True:
            args.append("--dry")
        if params.get("focus") is True:
            args.append("--focus")
            if params.get("restore") is False:
                args.append("--no-restore")
        return name, args

    if name == "bookmark":
        path = (params.get("path") or "").strip()
        return "bookmark", ([path] if path else [])

    if name == "agent_loop":
        action = params.get("action")
        if action not in ("status", "start", "cancel"):
            raise ValueError("action は status / start / cancel です")
        if action != "start":
            return "agent-loop", [action]
        watch = params.get("watch") is True
        prompt_file = (params.get("prompt_file") or "").strip()
        if not watch and not prompt_file:
            raise ValueError("start には prompt_file または watch=true が必要です")
        args = ["start"]
        if prompt_file:
            args.append(prompt_file)
        if watch:
            args.append("--watch")
        if params.get("auto") is True:
            args.append("--auto")
        max_rounds = params.get("max_rounds")
        if max_rounds is not None:
            args.append(f"--max={int(max_rounds)}")
        finish_word = (params.get("finish_word") or "").strip()
        if finish_word:
            args.append(f"--finish-word={finish_word}")
        return "agent-loop", args

    raise ValueError(f"知らない道具です: {name}")


def call_tool(name: str, params: dict) -> dict:
    """道具を1つ実行して、MCP のツール結果を返す。

    失敗はプロトコルのエラーにせず、isError を立てた結果として返す。そのほうが
    Claude 側が読んで対処できる(プロトコルのエラーは会話に載らない)。"""
    try:
        command, args = _to_command(name, params or {})
    except (ValueError, TypeError) as e:
        return _result(f"引数が不正です: {e}", is_error=True)

    timeout = TIMEOUTS.get(command, DEFAULT_TIMEOUT)
    if command == "capture" and "--select" in args:
        timeout = SELECT_TIMEOUT  # 人が範囲を選ぶのを待つ
    try:
        response = traytools_send._exchange(command, args, timeout)
    except FileNotFoundError:
        return _result(
            "tray-tools が起動していません。"
            "トレイに常駐していないので、この道具は使えません。",
            is_error=True,
        )
    except OSError as e:
        return _result(f"tray-tools へ送れませんでした: {e}", is_error=True)

    if response is None:
        # 届いてはいるが返事が来なかった。失敗とは言い切れない。
        return _result("送りましたが、応答がありませんでした。")
    return _result(response, is_error=response.startswith("ERR"))


def _result(text: str, is_error: bool = False) -> dict:
    return {"content": [{"type": "text", "text": text}], "isError": is_error}


# ---------------------------------------------------------------------------
# JSON-RPC
# ---------------------------------------------------------------------------
def _negotiate(requested):
    """相手が求めた版がこちらで話せるならそれを、話せないならこちらの最新を返す。"""
    return requested if requested in SUPPORTED_PROTOCOLS else LATEST_PROTOCOL


def handle(message: dict):
    """1件処理して、返すべき応答(または返さないなら None)を返す。"""
    method = message.get("method")
    message_id = message.get("id")
    # id が無いものは通知。応答してはいけない。
    is_notification = "id" not in message

    if method == "initialize":
        params = message.get("params") or {}
        return _ok(
            message_id,
            {
                "protocolVersion": _negotiate(params.get("protocolVersion")),
                "capabilities": {"tools": {}},
                "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
                "instructions": INSTRUCTIONS,
            },
        )

    if is_notification:
        return None  # notifications/initialized など。黙って受ける

    if method == "ping":
        return _ok(message_id, {})

    if method == "tools/list":
        return _ok(message_id, {"tools": TOOLS})

    if method == "tools/call":
        params = message.get("params") or {}
        name = params.get("name")
        if name not in TOOLS_BY_NAME:
            return _error(message_id, -32602, f"知らない道具です: {name}")
        return _ok(message_id, call_tool(name, params.get("arguments") or {}))

    return _error(message_id, -32601, f"未対応のメソッドです: {method}")


def _ok(message_id, result) -> dict:
    return {"jsonrpc": "2.0", "id": message_id, "result": result}


def _error(message_id, code: int, message: str) -> dict:
    return {"jsonrpc": "2.0", "id": message_id, "error": {"code": code, "message": message}}


def _write(out, payload: dict) -> None:
    """1行1件で書き出す。**改行を含めないこと**が仕様なので separators で潰す。"""
    out.write(json.dumps(payload, ensure_ascii=False, separators=(",", ":")))
    out.write("\n")
    out.flush()


def serve(stdin=None, stdout=None) -> int:
    stdin = stdin or sys.stdin
    stdout = stdout or sys.stdout
    for line in stdin:
        line = line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except ValueError as e:
            # id が分からないので null で返すしかない(JSON-RPC の parse error)。
            _write(stdout, _error(None, -32700, f"JSON として読めません: {e}"))
            continue
        if not isinstance(message, dict):
            _write(stdout, _error(None, -32600, "オブジェクトではありません"))
            continue
        try:
            response = handle(message)
        except Exception as e:  # noqa: BLE001  1件の失敗でサーバーごと落とさない
            print(f"[tray-tools mcp] 想定外の失敗: {e}", file=sys.stderr)
            response = _error(message.get("id"), -32603, f"内部エラー: {e}")
        if response is not None:
            _write(stdout, response)
    return 0


def main() -> int:
    # stdout は MCP 専用。日本語を確実に通すため UTF-8 に固定し、改行の変換も止める
    # (Windows の既定では \n が \r\n になり、行の区切りが崩れうる)。
    for stream, encoding in ((sys.stdout, "utf-8"), (sys.stdin, "utf-8"), (sys.stderr, "utf-8")):
        if stream is not None and hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding=encoding, newline="", errors="replace")
            except (OSError, ValueError):
                pass
    return serve()


if __name__ == "__main__":
    sys.exit(main())
