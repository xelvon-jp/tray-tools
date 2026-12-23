# tests/test_capture_ext.py
# 付箋(CaptureWindow)の第4段階(この1枚を撮り直す・連番を詰める)と「スマホへ送る(QR)」を、
# offscreen・イベント直送で確かめる。画面にウインドウを出さず、実画面の撮影も、実際のスマホ送信
# (QR の画面・サーバ)もしない(show_share_dialog は差し替え、ShareServer は 127.0.0.1 の疑似クライアントで)。
#   - 撮り直し: 同じ名前・同じ番号のまま中身が替わる/変化なしは見送る/Ctrl+Z で中身と描き込みが戻る
#   - 連番を詰める: 除外のあとに詰められる・確認で断れる・失敗で元へ戻る・Ctrl+Z で戻り、除外の取り消しも整合する
#   - スマホへ送る: 環境1だけ出る・描き込み込みの PNG を渡す・終わったら一時ファイルが消える
#
#   & "$env:USERPROFILE\.venvs\tray-tools\Scripts\python.exe" tests\test_capture_ext.py
#
# pytest が無くても動くよう、素の assert と自前の実行器で書いてある。ごみ箱は差し替え(本物は使わない)。
import faulthandler
import json
import os
import shutil
import sys
import urllib.request
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

# test_capture_strip の部品(付箋の作り方・撮る真似・キー送り)を借りる。import で offscreen の
# QApplication・トースト記録・ごみ箱の差し替え(fake_trash)も入る。
import test_capture_strip as base  # noqa: E402
from PySide6.QtCore import QPoint, QPointF, Qt  # noqa: E402
from PySide6.QtGui import QColor, QImage  # noqa: E402
from PySide6.QtWidgets import QMenu  # noqa: E402

import capture_window  # noqa: E402
import rapture_ext  # noqa: E402
import rapture_session  # noqa: E402
from capture_grab import render_annotated  # noqa: E402

faulthandler.dump_traceback_later(120, exit=True)

TOASTS = base.TOASTS
TMP = base.TMP


def names(folder: Path):
    return sorted(p.name for p in folder.iterdir())


def set_settings(window, **data):
    path = window._folder / "settings.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    window.settings_path = str(path)


def menu_texts(window, strip=False):
    menu = QMenu()
    actions = window._add_ext_menu_items(menu, strip=strip)
    return {a.text(): a for a in actions}, menu   # menu を手放すと QAction も消える


def make_with_frames(count):
    """-001 から count 枚(絵はコマごとに違う)の付箋。"""
    window = base.make_window()
    for i in range(1, count):
        base.capture(window, i)
    return window


def file_bytes(window, number):
    frame = [f for f in window.session.frames if f.number == number][0]
    return Path(frame.path).read_bytes()


# --------------------------------------------------------------------------
# メニュー
# --------------------------------------------------------------------------
def test_menu_items_by_environment():
    window = make_with_frames(2)
    by_text, _ = menu_texts(window)
    assert "この1枚を撮り直す（差し替え）" in by_text and "連番を詰める" in by_text
    assert "スマホへ送る（QR）" not in by_text                 # 設定ファイル無し = 無効
    set_settings(window, environment=2)
    assert "スマホへ送る（QR）" not in menu_texts(window)[0]
    set_settings(window, environment=1)
    assert "スマホへ送る（QR）" in menu_texts(window)[0]
    set_settings(window, environment=1, rapture_ext={"phone_send": False})
    assert "スマホへ送る（QR）" not in menu_texts(window)[0]
    by_text, _ = menu_texts(window, strip=True)                # 帯のメニューは連番全体の操作だけ
    assert list(by_text) == ["PowerPoint に書き出す（2枚）", "連番を詰める"]
    window.close()


def test_menu_hidden_for_fullscreen_writer_and_retake_disabled_when_unsaved():
    window = base.make_window(close_on_escape=True)
    assert menu_texts(window)[0] == {}
    window.close()
    window = make_with_frames(2)
    by_text, menu = menu_texts(window)
    assert by_text["この1枚を撮り直す（差し替え）"].isEnabled()
    window._unsaved_view = True
    by_text, menu = menu_texts(window)
    assert not by_text["この1枚を撮り直す（差し替え）"].isEnabled()
    window.close()


# --------------------------------------------------------------------------
# この1枚を撮り直す(差し替え)
# --------------------------------------------------------------------------
def retake(window, index):
    """_retake_current の実処理(撮る所だけ差し替え)。"""
    window._grab_self_region = lambda: base.make_image(index)
    window._retake_current()
    window._perform_retake()    # 150ms の待ちを待たず直接


def test_retake_replaces_same_file_and_number():
    window = make_with_frames(3)
    base.key(window, Qt.Key_Left)                               # -002 を見る
    frame = window.session.current()
    assert frame.number == 2
    path, before = frame.path, file_bytes(window, 2)
    window._push_action({"type": "text", "pos": QPointF(5, 5), "text": "a", "color": QColor("red")})
    n_files = len(window.session.frames)
    retake(window, 9)
    assert frame.path == path and frame.number == 2 and len(window.session.frames) == n_files
    after = file_bytes(window, 2)
    assert after != before
    assert base.pixel_marker(QImage(path)) == base.pixel_marker(base.make_image(9))
    assert window.session.current_id == frame.frame_id
    assert window.actions_history == []                        # 撮り直した絵に前の描き込みは載せない
    assert not window._capturing
    assert any("差し替えました" in t for t in TOASTS)
    assert names(window._folder).count("rapture_t-002.png") == 1
    assert not [n for n in names(window._folder) if "rtmp" in n]   # 一時ファイルが残らない
    # 最新ではないコマの差し替えは「変化なし」の比較相手を変えない
    assert base.pixel_marker(window._last_saved_image) == base.pixel_marker(base.make_image(2))
    window.close()


def test_retake_of_latest_updates_compare_target():
    window = make_with_frames(2)
    retake(window, 5)
    assert base.pixel_marker(window._last_saved_image) == base.pixel_marker(base.make_image(5))
    TOASTS.clear()
    base.capture(window, 5)                                    # 差し替えた絵と同じ → 変化なし
    assert any("変化がない" in t for t in TOASTS) and len(window.session.frames) == 2
    window.close()


def test_retake_without_change_is_skipped():
    window = make_with_frames(2)
    before = file_bytes(window, 2)
    TOASTS.clear()
    retake(window, 1)                                          # -002 は make_image(1) と同じ絵
    assert file_bytes(window, 2) == before and any("変化がない" in t for t in TOASTS)
    assert len(window._undo_log) == 0
    window.close()


def test_undo_retake_restores_bytes_and_annotations():
    window = make_with_frames(2)
    before = file_bytes(window, 2)
    window._push_action({"type": "text", "pos": QPointF(5, 5), "text": "keep", "color": QColor("red")})
    undo_len = len(window._undo_log)
    retake(window, 7)
    assert file_bytes(window, 2) != before
    base.key(window, Qt.Key_Z, Qt.ControlModifier)             # 差し替えを戻す
    assert file_bytes(window, 2) == before
    assert len(window.actions_history) == 1 and window.actions_history[0]["text"] == "keep"
    assert len(window._undo_log) == undo_len                    # 描き込みの取り消しは残っている
    assert base.pixel_marker(window.base_image) == base.pixel_marker(base.make_image(1))
    assert base.pixel_marker(window._last_saved_image) == base.pixel_marker(base.make_image(1))
    base.key(window, Qt.Key_Z, Qt.ControlModifier)             # 次は描き込み
    assert window.actions_history == []
    window.close()


def test_retake_failure_keeps_original_file():
    window = make_with_frames(2)
    before = file_bytes(window, 2)
    original = rapture_ext.replace_file_atomic
    rapture_ext.replace_file_atomic = lambda path, writer: (False, "ディスクが満杯")
    try:
        TOASTS.clear()
        retake(window, 8)
    finally:
        rapture_ext.replace_file_atomic = original
    assert file_bytes(window, 2) == before and len(window._undo_log) == 0
    assert any("差し替えできませんでした" in t for t in TOASTS)
    assert not window._capturing
    window.close()


def test_retake_keeps_jpg_format():
    window = base.make_window()
    window.capture_settings["save_format"] = "jpg"
    base.capture(window, 1)                                    # -002.jpg
    frame = window.session.current()
    assert frame.path.endswith(".jpg")
    retake(window, 4)
    assert frame.path.endswith(".jpg")
    raw = Path(frame.path).read_bytes()
    assert raw[:2] == b"\xff\xd8"                              # JPEG のまま(拡張子と中身が一致)
    window.close()


def test_retake_refused_in_unsaved_view_and_while_capturing():
    window = make_with_frames(2)
    window._unsaved_view = True
    before = file_bytes(window, 2)
    window._grab_self_region = lambda: base.make_image(6)
    window._retake_current()
    assert not window._capturing and file_bytes(window, 2) == before
    window._unsaved_view = False
    window._capturing = True
    window._retake_current()
    assert window._retake_target is None
    window._capturing = False
    window.close()


# --------------------------------------------------------------------------
# 連番を詰める
# --------------------------------------------------------------------------
def no_confirm(window, answer=True):
    asked = []
    window._confirm_compact = lambda plan: (asked.append(plan), answer)[1]
    return asked


def test_compact_after_exclude_then_undo_chain_is_consistent():
    window = make_with_frames(5)                               # -001..-005
    base.key(window, Qt.Key_Home)
    base.key(window, Qt.Key_Right)                             # -002
    base.key(window, Qt.Key_Delete)                            # -002 除外(ごみ箱へ)
    assert "rapture_t-002.png" not in names(window._folder)
    data = {n: file_bytes(window, n) for n in (1, 3, 4, 5)}
    asked = no_confirm(window)
    window._compact_sequence()
    assert len(asked) == 1 and len(asked[0].moves) == 3
    assert [n for n in names(window._folder) if n.endswith(".png")] == \
        [f"rapture_t-00{i}.png" for i in (1, 2, 3, 4)]
    assert [f.number for f in window.session.active()] == [1, 2, 3, 4]
    assert [file_bytes(window, n) for n in (1, 2, 3, 4)] == [data[1], data[3], data[4], data[5]]
    assert window.session.next_number == 5 and window.session_index == 4
    # Ctrl+Z で詰める前の名前へ戻る
    TOASTS.clear()
    base.key(window, Qt.Key_Z, Qt.ControlModifier)
    assert any("詰める前" in t for t in TOASTS)
    assert [f.number for f in window.session.active()] == [1, 3, 4, 5]
    assert [n for n in names(window._folder) if n.endswith(".png")] == \
        [f"rapture_t-00{i}.png" for i in (1, 3, 4, 5)]
    assert window.session.next_number == 6
    # さらに Ctrl+Z → 除外の取り消し(控えは元の名前で書き戻せる。名前が食い違わない)
    base.key(window, Qt.Key_Z, Qt.ControlModifier)
    assert [n for n in names(window._folder) if n.endswith(".png")] == \
        [f"rapture_t-00{i}.png" for i in (1, 2, 3, 4, 5)]
    assert [f.number for f in window.session.active()] == [1, 2, 3, 4, 5]
    assert [file_bytes(window, n) for n in (1, 3, 4, 5)] == [data[1], data[3], data[4], data[5]]
    window.close()


def test_capture_after_compact_commits_it_and_keeps_names_unique():
    """詰めたあとに撮ったら、詰めたことは確定する(Ctrl+Z で戻して番号がぶつからない)。"""
    window = make_with_frames(4)
    base.key(window, Qt.Key_Home)
    base.key(window, Qt.Key_Right)
    base.key(window, Qt.Key_Delete)                            # -002 除外 → -001 -003 -004
    no_confirm(window)
    window._compact_sequence()                                 # → -001 -002 -003、次は 4
    base.capture(window, 12)                                   # -004
    assert not [e for e in window._undo_log._items if e[0] in ("compact", "exclude")]
    assert len(window._excluded_bytes) == 0
    before = names(window._folder)
    base.key(window, Qt.Key_Z, Qt.ControlModifier)             # 戻すものが無い。ファイルには触れない
    assert names(window._folder) == before
    numbers = [f.number for f in window.session.active()]
    assert numbers == [1, 2, 3, 4]
    for frame in window.session.active():
        assert Path(frame.path).exists(), frame.path
    # 続けて撮って詰める(欠番が無いので何もしない)
    base.capture(window, 13)
    assert window.session.next_number == 6
    window.close()


def test_compact_declined_changes_nothing():
    window = make_with_frames(3)
    base.key(window, Qt.Key_Home)
    base.key(window, Qt.Key_Right)
    base.key(window, Qt.Key_Delete)
    before = names(window._folder)
    no_confirm(window, answer=False)
    window._compact_sequence()
    assert names(window._folder) == before
    assert [f.number for f in window.session.active()] == [1, 3]
    assert not [e for e in window._undo_log._items if e[0] == "compact"]
    window.close()


def test_compact_confirm_can_be_turned_off_in_settings():
    window = make_with_frames(3)
    base.key(window, Qt.Key_Home)
    base.key(window, Qt.Key_Right)
    base.key(window, Qt.Key_Delete)
    set_settings(window, rapture_ext={"compact_confirm": False})
    asked = no_confirm(window, answer=False)                   # 聞かれたら断る = 聞かれなければ詰まる
    window._compact_sequence()
    assert asked == [] and [f.number for f in window.session.active()] == [1, 2]
    window.close()


def test_compact_with_nothing_to_close_just_tells():
    window = make_with_frames(3)
    TOASTS.clear()
    asked = no_confirm(window)
    window._compact_sequence()
    assert asked == [] and any("欠番はありません" in t for t in TOASTS)
    assert len(window._undo_log) == 0
    window.close()


def test_compact_refuses_when_foreign_file_would_be_overwritten():
    window = make_with_frames(3)
    base.key(window, Qt.Key_Home)
    base.key(window, Qt.Key_Right)
    window._exclude_frame(window.session.current_id)           # -002 をごみ箱へ
    (window._folder / "rapture_t-002.png").write_bytes(b"someone else's")
    before = {n: (window._folder / n).read_bytes() for n in names(window._folder)}
    TOASTS.clear()
    no_confirm(window)
    window._compact_sequence()
    assert any("既にある" in t for t in TOASTS)
    assert {n: (window._folder / n).read_bytes() for n in names(window._folder)} == before
    window.close()


def test_compact_rolls_back_when_rename_fails():
    window = make_with_frames(5)
    base.key(window, Qt.Key_Home)
    base.key(window, Qt.Key_Right)
    base.key(window, Qt.Key_Delete)                            # -002 除外 → 3つ動かす
    before = {n: (window._folder / n).read_bytes() for n in names(window._folder)}
    frames_before = [(f.path, f.number) for f in window.session.frames]
    calls = [0]

    def flaky(src, dst):
        calls[0] += 1
        if calls[0] == 5:                                       # 2段階目の途中で失敗
            raise PermissionError("別のアプリが使用中")
        os.rename(src, dst)

    original = rapture_ext.apply_renames

    def patched(pairs, **kw):
        return original(pairs, rename=flaky, **kw)

    rapture_ext.apply_renames = patched
    try:
        TOASTS.clear()
        no_confirm(window)
        window._compact_sequence()
    finally:
        rapture_ext.apply_renames = original
    assert any("元の名前へ戻しました" in t for t in TOASTS)
    assert {n: (window._folder / n).read_bytes() for n in names(window._folder)} == before
    assert [(f.path, f.number) for f in window.session.frames] == frames_before
    assert not [e for e in window._undo_log._items if e[0] == "compact"]
    window.close()


def test_compact_blocked_while_capturing_or_phone_open():
    window = make_with_frames(3)
    base.key(window, Qt.Key_Home)
    base.key(window, Qt.Key_Right)
    base.key(window, Qt.Key_Delete)
    asked = no_confirm(window)
    window._capturing = True
    window._compact_sequence()
    window._capturing = False
    window._phone_busy = True
    window._compact_sequence()
    window._phone_busy = False
    assert asked == [] and [f.number for f in window.session.active()] == [1, 3]
    window.close()


# --------------------------------------------------------------------------
# スマホへ送る(QR)
# --------------------------------------------------------------------------
def patch_dialog(handler):
    import filer_phone
    original = filer_phone.show_share_dialog
    filer_phone.show_share_dialog = handler
    return lambda: setattr(filer_phone, "show_share_dialog", original)


def use_phone_tmp():
    folder = TMP / "phone_tmp"
    folder.mkdir(exist_ok=True)
    original = rapture_ext.phone_temp_dir
    rapture_ext.phone_temp_dir = lambda: folder
    return folder, lambda: setattr(rapture_ext, "phone_temp_dir", original)


def test_phone_send_passes_annotated_png_and_cleans_up():
    window = make_with_frames(2)
    set_settings(window, environment=1)
    window._push_action({"type": "text", "pos": QPointF(20, 40), "text": "メモ", "color": QColor("red")})
    expected = render_annotated(window.base_image, window._export_actions())
    folder, restore_tmp = use_phone_tmp()
    seen = {}

    def fake_dialog(parent, paths, app_name="あっふ", with_edits=True):
        seen["parent"], seen["paths"], seen["app"], seen["edits"] = parent, list(paths), app_name, with_edits
        seen["busy"] = window._phone_busy
        path = Path(paths[0])
        seen["exists"] = path.exists()
        seen["image"] = QImage(str(path))
        return 3

    restore = patch_dialog(fake_dialog)
    try:
        TOASTS.clear()
        window._send_to_phone()
    finally:
        restore()
        restore_tmp()
    assert seen["parent"] is window and seen["app"] == "Rapture" and seen["edits"] is False
    assert seen["busy"] is True and seen["exists"] is True
    assert len(seen["paths"]) == 1 and Path(seen["paths"][0]).parent == folder
    assert seen["image"].size() == expected.size()
    assert seen["image"].convertToFormat(QImage.Format_ARGB32) == expected.convertToFormat(QImage.Format_ARGB32)
    assert list(folder.iterdir()) == []                          # 終わったら一時ファイルは消える
    assert window._phone_busy is False and any("3件ダウンロード" in t for t in TOASTS)
    window.close()


def test_phone_send_cleans_up_when_dialog_raises_or_segno_missing():
    window = make_with_frames(2)
    set_settings(window, environment=1)
    folder, restore_tmp = use_phone_tmp()

    def boom(parent, paths, **kw):
        raise RuntimeError("ダイアログが壊れた")

    def no_segno(parent, paths, **kw):
        raise ImportError("segno")

    try:
        for handler, text in ((boom, "送れませんでした"), (no_segno, "segno")):
            restore = patch_dialog(handler)
            try:
                TOASTS.clear()
                window._send_to_phone()
            finally:
                restore()
            assert any(text in t for t in TOASTS), text
            assert list(folder.iterdir()) == [] and window._phone_busy is False
    finally:
        restore_tmp()
    window.close()


def test_phone_send_does_nothing_outside_environment_1():
    window = make_with_frames(2)
    set_settings(window, environment=2)
    called = []
    restore = patch_dialog(lambda *a, **k: called.append(1) or 0)
    try:
        TOASTS.clear()
        window._send_to_phone()
    finally:
        restore()
    assert called == [] and any("使えません" in t for t in TOASTS)
    window.close()


def test_capture_is_refused_while_phone_dialog_is_open():
    window = make_with_frames(2)
    window._phone_busy = True
    TOASTS.clear()
    window.capture_and_save()
    assert not window._capturing and window._hides == 0
    assert any("閉じてから" in t for t in TOASTS)
    window._recapture()
    assert window._hides == 0
    window._phone_busy = False
    window.close()


def test_share_server_serves_the_png_over_http_on_loopback():
    """ShareServer を 127.0.0.1・HTTP だけで立て、疑似クライアントでダウンロードできるか確かめる
    (実際のスマホ・LAN・HTTPS 証明書は使わない)。"""
    from photometa.phone import ShareServer
    window = make_with_frames(2)
    rendered = render_annotated(window.base_image, window._export_actions())
    folder = TMP / "srv"
    folder.mkdir(exist_ok=True)
    png = rapture_ext.write_phone_png(rendered, directory=folder)
    server = ShareServer([str(png)], use_https=False, host_ip="127.0.0.1", app_name="Rapture")
    server.start()
    try:
        assert server.ip == "127.0.0.1" and server.url.startswith("http://127.0.0.1:")
        page = urllib.request.urlopen(server.url, timeout=5).read().decode("utf-8")
        assert "Rapture" in page and png.name in page
        body = urllib.request.urlopen(server.url + "d/0", timeout=5).read()
        assert body == png.read_bytes()
        assert ("download", png.name) in server.pop_events()
        try:
            urllib.request.urlopen(server.url.replace("/k/", "/k/x"), timeout=5)
            assert False, "合言葉が違うのに開けた"
        except urllib.error.HTTPError as e:
            assert e.code == 404
    finally:
        server.stop()
        rapture_ext.remove_quietly(png)
    window.close()


# --------------------------------------------------------------------------
# 待機役の使い回し・ソースの規約
# --------------------------------------------------------------------------
def test_prepare_for_capture_resets_ext_state():
    window = make_with_frames(3)
    retake(window, 9)
    window._phone_busy = True
    window._retake_target = 2
    first = base.make_image(7)
    folder = base.new_folder()
    saved = base.save_image(first, {"save_folder": str(folder)}, stem="rapture_u", index=1)
    window.prepare_for_capture(first, QPoint(5, 5), {"save_folder": str(folder)},
                               session_stem="rapture_u", session_index=1,
                               first_path=str(saved), capture_hotkey="ctrl+alt+s")
    assert window._phone_busy is False and window._retake_target is None
    assert len(window._replaced_bytes) == 0 and len(window._undo_log) == 0
    window.close()


def test_sources_are_lf_and_menu_has_single_hook():
    for name in ("rapture_ext.py", "capture_window.py", "filer_phone.py", "settings.py",
                 "tests/test_capture_ext.py", "tests/test_rapture_ext.py"):
        raw = (Path(capture_window.__file__).parent / name).read_bytes()
        assert b"\r" not in raw, name
    source = Path(capture_window.__file__).read_text(encoding="utf-8")
    assert source.count("self._add_ext_menu_items(menu") == 2     # 右クリックと帯のメニューの2か所だけ
    assert "import keyboard" not in source


def main():
    tests = [(name, fn) for name, fn in globals().items()
             if name.startswith("test_") and callable(fn)]
    failed = 0
    for name, fn in tests:
        try:
            fn()
            print(f"ok   {name}")
        except Exception as e:  # noqa: BLE001
            failed += 1
            import traceback
            traceback.print_exc()
            print(f"FAIL {name}: {e}")
    print(f"{len(tests) - failed}/{len(tests)} passed")
    sys.stdout.flush()
    shutil.rmtree(TMP, ignore_errors=True)
    os._exit(1 if failed else 0)


if __name__ == "__main__":
    main()
