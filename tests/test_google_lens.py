# test_google_lens.py
# Google レンズ検索のフォームページ(google_lens.py)のテスト。
# 本物の Google へは送らない。生成する HTML と一時ファイルの扱いだけを確かめる
# (ブラウザが実際に送って結果が出るかは、実機でしか確かめられない)。
import base64
import os
import re
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import google_lens as gl  # noqa: E402


def test_form_page_embeds_image_and_posts_to_lens():
    """画像は base64 のまま埋め込まれ、フォームの送り先は lens.google.com の入口。"""
    png = b"\x89PNG\r\n\x1a\n" + bytes(range(256)) * 3
    html = gl.build_form_page(png, language="ja", now_ms=1234567890123)
    # 埋め込んだ base64 を戻すと元のバイト列になる
    encoded = re.search(r'atob\("([A-Za-z0-9+/=]+)"\)', html).group(1)
    assert base64.b64decode(encoded) == png
    # 送り先と、ファイルの欄の名前
    action = re.search(r'action="([^"]+)"', html).group(1).replace("&amp;", "&")
    assert action.startswith("https://lens.google.com/v3/upload?"), action
    assert "hl=ja" in action and "st=1234567890123" in action
    assert 'name="encoded_image"' in html and 'method="POST"' in html
    assert 'enctype="multipart/form-data"' in html
    # 自動送信
    assert '.submit()' in html and "DataTransfer" in html


def test_form_page_rejects_empty_image():
    try:
        gl.build_form_page(b"")
    except ValueError:
        pass
    else:
        raise AssertionError("空の画像は断るはず")


def test_write_form_page_and_cleanup():
    """一時ファイルを書き、古いものだけ掃除する。消し忘れの掃除は自分のファイル名だけ。"""
    with tempfile.TemporaryDirectory() as folder:
        stale = os.path.join(folder, "lens_1.html")
        fresh = os.path.join(folder, "lens_2.html")
        other = os.path.join(folder, "keep.txt")
        for path in (stale, fresh, other):
            Path(path).write_text("x", encoding="utf-8")
        old = time.time() - gl.STALE_SECONDS - 60
        os.utime(stale, (old, old))
        os.utime(other, (old, old))

        path = gl.write_form_page(b"png-bytes", directory=folder, delete_after=0)
        assert os.path.exists(path) and path.startswith(folder)
        assert Path(path).read_text(encoding="utf-8").startswith("<!doctype html>")
        assert not os.path.exists(stale), "古い lens_ の一時ファイルは消える"
        assert os.path.exists(fresh), "新しいものは残る"
        assert os.path.exists(other), "lens_ で始まらないファイルには触らない"


def test_write_form_page_deletes_itself():
    """delete_after 秒後に、画像の入った一時ファイルが消える。"""
    with tempfile.TemporaryDirectory() as folder:
        path = gl.write_form_page(b"png-bytes", directory=folder, delete_after=0.2)
        assert os.path.exists(path)
        deadline = time.time() + 3
        while time.time() < deadline and os.path.exists(path):
            time.sleep(0.05)
        assert not os.path.exists(path)


def main() -> int:
    tests = [(name, fn) for name, fn in sorted(globals().items())
             if name.startswith("test_") and callable(fn)]
    failed = 0
    for name, fn in tests:
        try:
            fn()
            print(f"ok    {name}")
        except Exception as e:  # noqa: BLE001
            failed += 1
            import traceback

            traceback.print_exc()
            print(f"FAIL  {name}: {type(e).__name__}: {e}")
    print(f"\n{len(tests) - failed}/{len(tests)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
