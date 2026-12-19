# google_lens.py
# 画像を Google レンズ(Google 画像検索)で検索する。Rapture の付箋の右クリック
# 「Google で画像検索」から使う(Qt は使わない)。
#
# 公式の API は無い。lens.google.com の画像アップロード口へ multipart で POST すると、
# 検索結果のページへ移る。この POST を **利用者のブラウザ自身にさせる**: 画像を base64 で
# 埋め込んだ小さな HTML を一時フォルダへ書き、ブラウザで開くと、ページの JavaScript が
# ファイル付きのフォームを自動送信する(「画像で検索」の拡張機能と同じ手口)。
#
# この PC のプログラムが直接アップロードして、返ってきた結果の URL をブラウザで開く方式は
# 使わない(2026-12-20 に試して失敗した)。アップロードの時点でブラウザの Cookie や
# 状態が付かないため、結果のページが読み込み中のまま画像も出なかった。ヘッドレスの
# ブラウザからだとロボット確認(reCAPTCHA)が出た。ブラウザ自身が送れば、利用者が
# 普段使っているブラウザの状態でそのまま検索される。
#
# 非公開の入口なので、Google 側の都合で突然動かなくなりうる。ロボット確認を避ける細工は
# しない(出たときは、利用者がブラウザでそのまま答える)。
#
# 画像は Google へ送られる。呼び出し側は、利用者が明示的に選んだときだけ呼ぶこと。
import base64
import os
import tempfile
import threading
import time
import urllib.parse

UPLOAD_URL = "https://lens.google.com/v3/upload"
# 一時の HTML(画像が入っている)を置くフォルダ名。%TEMP% の下に作る。
TEMP_DIR_NAME = "traytools_lens"
# ブラウザが読み込んで送信し終えるまでの猶予(秒)。過ぎたら一時ファイルを消す。
DELETE_AFTER_SECONDS = 120
# 前回までの消し残し(アプリが途中で終わった等)を次の機会に掃除する、古さの目安(秒)。
STALE_SECONDS = 3600


def build_form_page(png: bytes, language: str = "ja", now_ms=None) -> str:
    """画像を埋め込んだ自動送信のフォームページ(HTML の文字列)を返す。"""
    if not png:
        raise ValueError("画像が空です")
    if now_ms is None:
        now_ms = int(time.time() * 1000)
    query = urllib.parse.urlencode({
        "hl": language or "ja",
        "ep": "gsbubb",
        "st": str(int(now_ms)),
    })
    # base64 は英数字と + / = だけなので、JavaScript の文字列にそのまま入れて安全。
    encoded = base64.b64encode(png).decode("ascii")
    action = f"{UPLOAD_URL}?{query}".replace("&", "&amp;")
    return (
        '<!doctype html><html lang="ja"><head><meta charset="utf-8">'
        "<title>Google に画像を送信しています</title></head>"
        '<body style="font:16px sans-serif;margin:2em">'
        "Google に画像を送信しています…"
        f'<form id="f" method="POST" enctype="multipart/form-data" action="{action}">'
        '<input type="file" name="encoded_image" id="i" hidden></form>'
        "<script>"
        f'var bin=atob("{encoded}"),u=new Uint8Array(bin.length);'
        "for(var k=0;k<bin.length;k++){u[k]=bin.charCodeAt(k);}"
        "var dt=new DataTransfer();"
        'dt.items.add(new File([u],"image.png",{type:"image/png"}));'
        'document.getElementById("i").files=dt.files;'
        'document.getElementById("f").submit();'
        "</script></body></html>"
    )


def _temp_dir() -> str:
    path = os.path.join(tempfile.gettempdir(), TEMP_DIR_NAME)
    os.makedirs(path, exist_ok=True)
    return path


def cleanup_stale(directory: str, max_age_seconds: float = STALE_SECONDS, now=None) -> None:
    """古い一時ファイルを消す(消し残しの掃除)。失敗しても何もしない。"""
    now = time.time() if now is None else now
    try:
        names = os.listdir(directory)
    except OSError:
        return
    for name in names:
        path = os.path.join(directory, name)
        try:
            if name.startswith("lens_") and now - os.path.getmtime(path) > max_age_seconds:
                os.remove(path)
        except OSError:
            pass


def write_form_page(png: bytes, language: str = "ja", directory=None,
                    delete_after=DELETE_AFTER_SECONDS) -> str:
    """フォームページを一時ファイルに書き、そのパスを返す。ブラウザで開くのは呼び出し側。

    画像が入っているので、delete_after 秒後に消す(0 以下なら消さない。テスト用)。"""
    directory = directory or _temp_dir()
    os.makedirs(directory, exist_ok=True)
    cleanup_stale(directory)
    path = os.path.join(directory, f"lens_{int(time.time() * 1000)}.html")
    with open(path, "w", encoding="utf-8") as f:
        f.write(build_form_page(png, language))
    if delete_after and delete_after > 0:
        timer = threading.Timer(delete_after, _remove_quietly, args=(path,))
        timer.daemon = True
        timer.start()
    return path


def _remove_quietly(path: str) -> None:
    try:
        os.remove(path)
    except OSError:
        pass
