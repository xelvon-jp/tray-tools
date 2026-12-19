# tests/test_capture_strip.py
# 付箋(CaptureWindow)の連番キャプチャの「コマ送り帯」と「除外」を、offscreen・イベント直送で確かめる。
#   - 2枚目で帯が出て窓が伸びる(1枚のときは今と同じ大きさ)
#   - ← → Home End・帯のクリック/ドラッグ/ホイールでコマが変わる。修飾キー付きでは変わらない
#   - Delete で除外(ごみ箱は差し替え)・Ctrl+Z で同じバイト列が同じ名前で戻る
#   - コマごとの描き込み・描き込みと除外が1本の履歴で戻る
#   - 「変化なし」の比較相手がセッションのいちばん新しい有効なコマ
#   - 保存・コピーの絵に帯が入らない・待機役の使い回し(prepare_for_capture)で前の状態が残らない
#
#   & "$env:USERPROFILE\.venvs\tray-tools\Scripts\python.exe" tests\test_capture_strip.py
#
# 画面にウインドウを出さず(show を差し替え)、マウス・キーは widget のイベント処理へ直接渡す。
# 実画面の撮影(mss)もしない(_grab_self_region を差し替え)。QT_QPA_PLATFORM=offscreen は
# 文字が豆腐になるが、ここでは文字の見た目は見ない。
# pytest が無くても動くよう、素の assert と自前の実行器で書いてある。
import faulthandler
import os
import shutil
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

from PySide6.QtCore import QEvent, QPoint, QPointF, Qt  # noqa: E402
from PySide6.QtGui import (  # noqa: E402
    QColor, QImage, QKeyEvent, QMouseEvent, QPainter, QWheelEvent,
)
from PySide6.QtWidgets import QApplication  # noqa: E402

import capture_window  # noqa: E402
import rapture_session  # noqa: E402
from capture_grab import render_annotated, save_image  # noqa: E402

faulthandler.dump_traceback_later(120, exit=True)

app = QApplication.instance() or QApplication(sys.argv)

TOASTS = []
capture_window.show_toast = lambda text, *a, **k: TOASTS.append(text)

DPR = 1.5
W_PX, H_PX = 300, 180          # 論理 200x120
STRIP = 8
TMP = Path(tempfile.mkdtemp(prefix="rapture_strip_test_"))
TRASH = TMP / "_trash"
TRASH.mkdir()


def make_image(index: int) -> QImage:
    """コマごとに地の色と印が違う絵(Format_RGB32, dpr 1.5)。"""
    image = QImage(W_PX, H_PX, QImage.Format_RGB32)
    image.fill(QColor.fromHsv((index * 47) % 360, 120, 200))
    painter = QPainter(image)
    painter.fillRect(index % 200, 10, 12, 12, QColor(0, 0, 0))
    painter.end()
    image.setDevicePixelRatio(DPR)
    return image


def fake_trash(path):
    """ごみ箱の代わり。ファイルを _trash へ移すだけ(本物のごみ箱は使わない)。"""
    try:
        shutil.move(str(path), str(TRASH / (Path(path).name + f".{len(list(TRASH.iterdir()))}")))
    except OSError as e:
        return False, str(e)
    return True, ""


rapture_session.send_to_trash = fake_trash


def new_folder() -> Path:
    folder = TMP / f"f{len(list(TMP.iterdir()))}"
    folder.mkdir()
    return folder


def make_window(cfg=None, close_on_escape=False):
    folder = new_folder()
    settings = {"save_folder": str(folder), "save_format": "png"}
    first = make_image(0)
    saved = save_image(first, settings, stem="rapture_t", index=1)
    window = capture_window.CaptureWindow(
        first, QPoint(0, 0), settings, session_stem="rapture_t", session_index=1,
        first_path=str(saved), rapture_settings=cfg, close_on_escape=close_on_escape,
        capture_hotkey="ctrl+alt+s",
    )
    window.show = lambda: None          # 画面へ出さない
    window._hides = 0
    original_hide = window.hide
    window.hide = lambda: setattr(window, "_hides", window._hides + 1)
    window._folder = folder
    window._settings = settings
    return window


def capture(window, index: int):
    """Ctrl+Alt+S の実処理(撮る所だけ差し替え)。"""
    window._grab_self_region = lambda: make_image(index)
    window._perform_capture_and_save()


def key(window, k, modifiers=Qt.NoModifier):
    window.keyPressEvent(QKeyEvent(QEvent.KeyPress, k, modifiers))


def mouse(window, kind, pos, button=Qt.LeftButton, modifiers=Qt.NoModifier):
    p = QPointF(*pos)
    buttons = button if kind != QEvent.MouseButtonRelease else Qt.NoButton
    event = QMouseEvent(kind, p, p, button, buttons, modifiers)
    {QEvent.MouseButtonPress: window.mousePressEvent,
     QEvent.MouseMove: window.mouseMoveEvent,
     QEvent.MouseButtonRelease: window.mouseReleaseEvent,
     QEvent.MouseButtonDblClick: window.mouseDoubleClickEvent}[kind](event)


def move(window, pos):
    p = QPointF(*pos)
    window.mouseMoveEvent(QMouseEvent(QEvent.MouseMove, p, p, Qt.NoButton, Qt.NoButton,
                                      Qt.NoModifier))


def click(window, pos):
    mouse(window, QEvent.MouseButtonPress, pos)
    mouse(window, QEvent.MouseButtonRelease, pos)


def wheel(window, pos, delta):
    p = QPointF(*pos)
    window.wheelEvent(QWheelEvent(p, p, QPoint(0, 0), QPoint(0, delta), Qt.NoButton,
                                  Qt.NoModifier, Qt.NoScrollPhase, False))


def strip_pos(window, index):
    """帯の中で、有効なコマ index の真ん中あたり。"""
    rect = window._strip_rect()
    n = len(window.session.active())
    return ((index + 0.5) * rect.width() / n, rect.top() + rect.height() / 2)


def current_number(window):
    return window.session.current().number


def pixel_marker(image: QImage):
    """絵の識別用: 左上の地の色。"""
    return image.pixelColor(2, 2).name()


# --------------------------------------------------------------------------
def test_single_frame_looks_like_before():
    window = make_window()
    assert (window.width(), window.height()) == (200, 120)     # 帯なし・大きさは画像のまま
    assert not window._strip_visible()
    assert window._badge_text() == "1"
    assert len(window.session.active()) == 1
    # 帯が無いので、画像の下のクリックなどは何も拾わない
    assert window._strip_hit(QPoint(10, 119)) is None
    # 1枚のときの Delete は効かない
    key(window, Qt.Key_Delete)
    assert Path(window.session.current().path).exists() and not window.session.current().excluded
    window.close()


def test_second_frame_adds_strip_and_jumps_to_latest():
    window = make_window()
    capture(window, 1)
    assert (window.width(), window.height()) == (200, 120 + STRIP)   # 下へ伸びる
    assert window._strip_visible() and window._badge_text() == "2/2"
    assert [f.number for f in window.session.frames] == [1, 2]
    assert window.session.current().number == 2
    assert Path(window.session.frames[1].path).name == "rapture_t-002.png"
    assert window.session_index == 2
    # 撮った絵そのものが表示されている
    assert pixel_marker(window.base_image) == pixel_marker(make_image(1))
    # 撮る範囲は画像の大きさで決まる(帯を足しても変わらない)
    logical = window.base_image.size() / DPR
    assert (logical.width(), logical.height()) == (200, 120)
    window.close()


def test_strip_disabled_by_setting():
    window = make_window({"strip": False})
    capture(window, 1)
    assert not window._strip_visible() and window.height() == 120
    assert window._badge_text() == "2"
    window.close()


def test_close_on_escape_window_has_no_strip():
    window = make_window(close_on_escape=True)
    capture(window, 1)
    assert not window._strip_visible()
    window.close()


def test_arrow_keys_navigate_and_stop_at_edges():
    window = make_window()
    for i in (1, 2, 3):
        capture(window, i)                           # フレーム 1..4
    assert current_number(window) == 4
    key(window, Qt.Key_Left)
    assert current_number(window) == 3
    key(window, Qt.Key_Home)
    assert current_number(window) == 1
    key(window, Qt.Key_Left)
    assert current_number(window) == 1               # 端で止まる(回り込まない)
    key(window, Qt.Key_Right)
    assert current_number(window) == 2
    key(window, Qt.Key_End)
    assert current_number(window) == 4
    key(window, Qt.Key_Right)
    assert current_number(window) == 4
    # 修飾キー付きでは動かない
    key(window, Qt.Key_Left, Qt.ControlModifier)
    key(window, Qt.Key_Home, Qt.ShiftModifier)
    key(window, Qt.Key_Delete, Qt.ControlModifier)
    assert current_number(window) == 4 and len(window.session.active()) == 4
    window._flush_full()
    assert pixel_marker(window.base_image) == pixel_marker(make_image(3))
    window.close()


def test_keys_ignored_while_capturing():
    window = make_window()
    capture(window, 1)
    window._capturing = True
    key(window, Qt.Key_Left)
    key(window, Qt.Key_Delete)
    assert current_number(window) == 2 and len(window.session.active()) == 2
    window._capturing = False
    window.close()


def test_navigation_loads_full_image_after_pause_and_keeps_zoom():
    window = make_window()
    capture(window, 1)
    capture(window, 2)
    window._image_cache.clear()                      # フル画像がメモリに無い状態
    window._apply_zoom(2.0)
    key(window, Qt.Key_Home)
    assert window._pending_full is not None          # まずサムネを引き伸ばして出す
    assert window.zoom_factor == 2.0                 # ズームは保つ
    assert window._full_timer.isActive()
    window._flush_full()                             # 80ms 止まったときの処理
    assert window._pending_full is None
    assert pixel_marker(window.base_image) == pixel_marker(make_image(0))
    assert window.base_image.devicePixelRatio() == DPR
    assert window.size().width() == 400              # 200 * 2.0
    # 撮った瞬間だけズームは 1.0 に戻る
    capture(window, 3)
    assert window.zoom_factor == 1.0
    window.close()


def test_export_flushes_pending_full_image():
    window = make_window()
    capture(window, 1)
    window._image_cache.clear()
    key(window, Qt.Key_Left)
    assert window._pending_full is not None
    copied = []
    capture_window.QGuiApplication.clipboard = staticmethod(
        lambda: type("C", (), {"setImage": lambda self, img: copied.append(img),
                               "setText": lambda self, t: None})())
    window._copy()                                    # コピーは必ずフル画像で
    assert window._pending_full is None
    assert pixel_marker(copied[0]) == pixel_marker(make_image(0))
    window.close()


def test_strip_click_scrub_and_wheel():
    window = make_window()
    for i in (1, 2, 3):
        capture(window, i)
    click(window, strip_pos(window, 1))
    assert current_number(window) == 2
    # 左ドラッグでなぞる。帯の外(左)へ出ても端のコマまで追う
    mouse(window, QEvent.MouseButtonPress, strip_pos(window, 3))
    assert current_number(window) == 4 and window._scrubbing
    move(window, strip_pos(window, 2))
    assert current_number(window) == 3
    window.mouseMoveEvent(QMouseEvent(QEvent.MouseMove, QPointF(-30, 124), QPointF(-30, 124),
                                      Qt.NoButton, Qt.LeftButton, Qt.NoModifier))
    assert current_number(window) == 1
    mouse(window, QEvent.MouseButtonRelease, (-30, 124))
    assert not window._scrubbing
    # ホイールは帯の上だけコマ送り。上=前、下=次
    pos = strip_pos(window, 0)
    wheel(window, pos, 120)
    assert current_number(window) == 1               # 端で止まる
    wheel(window, pos, -120)
    assert current_number(window) == 2
    # 画像の上のホイールは今までどおり不透明度
    opacity = window.windowOpacity()
    wheel(window, (50, 50), -120)
    assert current_number(window) == 2 and window.windowOpacity() < opacity
    window.close()


def test_thumb_row_appears_on_hover_and_click_selects():
    window = make_window()
    for i in (1, 2):
        capture(window, i)
    assert not window._row_visible
    move(window, strip_pos(window, 1))
    assert window._row_visible and window._row_center == 1 and window._hover_index == 1
    assert window._row_enabled()
    # サムネ列の上のクリックで、そのサムネのコマを表示
    items, _, _ = window._thumb_row_items()
    band = window._thumb_row_rect()
    index, x0, x1 = items[0]
    y = band.top() + 10
    assert window._strip_hit(QPoint(int((x0 + x1) / 2), y)) == ("row", index)
    click(window, ((x0 + x1) / 2, y))
    assert window.session.index_of(window.session.current_id) == index
    # 帯から外れたらタイマーで消す
    move(window, (100, 20))
    assert window._hide_row_timer.isActive()
    window._hide_thumb_row()
    assert not window._row_visible
    # 描画してみる(例外が出ない・保存用の絵に混ざらない)
    move(window, strip_pos(window, 0))
    image = QImage(window.size(), QImage.Format_RGB32)
    window.render(image)
    window.close()


def test_double_click_on_strip_does_not_hide():
    window = make_window()
    capture(window, 1)
    mouse(window, QEvent.MouseButtonDblClick, strip_pos(window, 0))
    assert window._hides == 0
    mouse(window, QEvent.MouseButtonDblClick, (50, 50))   # 画像の上は今までどおり
    assert window._hides == 1
    window.close()


def test_delete_trashes_file_and_ctrl_z_restores_same_bytes():
    window = make_window()
    for i in (1, 2):
        capture(window, i)
    frames = window.session.frames
    path2 = Path(frames[1].path)
    original = path2.read_bytes()
    key(window, Qt.Key_Left)                          # 2番を表示
    assert current_number(window) == 2
    key(window, Qt.Key_Delete)
    assert not path2.exists()                         # 保存先から消えた(ごみ箱へ)
    assert frames[1].excluded
    assert current_number(window) == 3                # 次のコマへ
    assert [f.number for f in window.session.active()] == [1, 3]
    assert window._badge_text() == "2/2"
    key(window, Qt.Key_Z, Qt.ControlModifier)
    assert path2.exists() and path2.read_bytes() == original   # 同じ名前・同じバイト列
    assert not frames[1].excluded and current_number(window) == 2
    assert len(window.session.active()) == 3
    window.close()


def test_exclude_down_to_one_then_refuse():
    window = make_window()
    capture(window, 1)
    key(window, Qt.Key_Delete)                        # 2番(表示中)を除外
    assert len(window.session.active()) == 1 and current_number(window) == 1
    assert (window.width(), window.height()) == (200, 120)   # 1枚に戻れば帯は消える
    TOASTS.clear()
    key(window, Qt.Key_Delete)                        # 最後の1枚は除外しない
    assert Path(window.session.current().path).exists()
    assert len(window.session.active()) == 1
    key(window, Qt.Key_Z, Qt.ControlModifier)
    assert len(window.session.active()) == 2 and window.height() == 120 + STRIP
    window.close()


def test_numbers_are_not_reused_after_exclude():
    window = make_window()
    capture(window, 1)
    capture(window, 2)                                # -001 -002 -003
    key(window, Qt.Key_Delete)                        # -003 を除外
    capture(window, 3)
    names = [Path(f.path).name for f in window.session.active()]
    assert names == ["rapture_t-001.png", "rapture_t-002.png", "rapture_t-004.png"], names
    window.close()


def test_trash_failure_keeps_everything():
    window = make_window()
    capture(window, 1)
    original = rapture_session.send_to_trash
    rapture_session.send_to_trash = lambda path: (False, "使用中です")
    try:
        TOASTS.clear()
        key(window, Qt.Key_Delete)
    finally:
        rapture_session.send_to_trash = original
    frame = window.session.current()
    assert not frame.excluded and Path(frame.path).exists()
    assert len(window.session.active()) == 2
    assert any("除外できませんでした" in t for t in TOASTS)
    assert len(window._undo_log) == 0                 # 失敗したものは履歴に積まない
    window.close()


def test_session_exclude_mode_keeps_file():
    window = make_window({"exclude_mode": "session"})
    capture(window, 1)
    path = Path(window.session.current().path)
    key(window, Qt.Key_Delete)
    assert path.exists()                              # ファイルは残る
    assert window.session.frames[1].excluded
    key(window, Qt.Key_Z, Qt.ControlModifier)
    assert not window.session.frames[1].excluded and path.exists()
    window.close()


def test_undo_when_stash_evicted_reports_not_restorable():
    window = make_window({"undo_keep": 1})
    for i in (1, 2, 3):
        capture(window, i)
    p4, p3 = Path(window.session.frames[3].path), Path(window.session.frames[2].path)
    key(window, Qt.Key_Delete)                        # 4番
    key(window, Qt.Key_Delete)                        # 3番(4番の控えは追い出される)
    TOASTS.clear()
    key(window, Qt.Key_Z, Qt.ControlModifier)         # 3番は戻る
    assert p3.exists()
    key(window, Qt.Key_Z, Qt.ControlModifier)         # 4番は付箋の中では戻せない
    assert not p4.exists() and any("戻せません" in t for t in TOASTS)
    window.close()


def test_restore_name_collision_uses_another_name():
    window = make_window()
    capture(window, 1)
    frame = window.session.current()
    path = Path(frame.path)
    key(window, Qt.Key_Delete)
    path.write_bytes(b"someone else")                 # 戻す先が別のファイルで埋まった
    key(window, Qt.Key_Z, Qt.ControlModifier)
    assert path.read_bytes() == b"someone else"       # 上書きしない
    assert frame.path.endswith("rapture_t-002_2.png") and Path(frame.path).exists()
    window.close()


def test_annotations_are_per_frame():
    window = make_window()
    capture(window, 1)
    window._begin_measure_mode("color")
    pos = ((10 + 0.5) / DPR, (10 + 0.5) / DPR)
    mouse(window, QEvent.MouseButtonPress, pos)
    mouse(window, QEvent.MouseButtonRelease, pos)     # 2番に色の描き込み
    assert len(window.actions_history) == 1
    key(window, Qt.Key_Home)
    assert window.actions_history == [] and window._measure_mode is None   # モードは終わる
    key(window, Qt.Key_End)
    assert len(window.actions_history) == 1           # 戻ると描き込みが残っている
    window.close()


def test_single_undo_history_of_annotations_and_exclusions():
    window = make_window()
    capture(window, 1)                                # -001 -002
    window.actions_history.clear()
    window._push_action({"type": "text", "pos": QPointF(5, 5), "text": "a", "color": QColor("red")})
    key(window, Qt.Key_Home)                          # 1番へ
    window._push_action({"type": "text", "pos": QPointF(5, 5), "text": "b", "color": QColor("red")})
    key(window, Qt.Key_End)                           # 2番へ
    key(window, Qt.Key_Delete)                        # 2番を除外 → 1番を表示
    assert current_number(window) == 1
    # 新しい順: 除外 → 1番の描き込み b → 2番の描き込み a
    key(window, Qt.Key_Z, Qt.ControlModifier)
    assert not window.session.frames[1].excluded and current_number(window) == 2
    key(window, Qt.Key_Z, Qt.ControlModifier)         # 1番の描き込み b を戻す(1番へ移ってから)
    assert current_number(window) == 1 and window.actions_history == []
    key(window, Qt.Key_Z, Qt.ControlModifier)         # 2番の描き込み a(2番へ移ってから)
    assert current_number(window) == 2 and window.actions_history == []
    assert len(window._undo_log) == 0
    window.close()


def test_no_actions_history_append_outside_push_action():
    source = Path(capture_window.__file__).read_text(encoding="utf-8")
    assert source.count("actions_history.append(") == 1
    start = source.index("def _push_action")
    assert source.index("actions_history.append(") > start


def test_compare_target_is_latest_active_frame():
    window = make_window()
    capture(window, 1)
    capture(window, 2)                                # -001 -002 -003
    key(window, Qt.Key_Home)                          # 古いコマを見ながら
    TOASTS.clear()
    capture(window, 2)                                # 最新(2)と同じ絵 → 変化なし
    assert len(window.session.frames) == 3 and any("変化がない" in t for t in TOASTS)
    assert current_number(window) == 1                # 見送ったときは表示も変えない
    key(window, Qt.Key_End)
    key(window, Qt.Key_Delete)                        # 最新(-003)を除外 → 比較相手は -002
    assert pixel_marker(window._last_saved_image) == pixel_marker(make_image(1))
    TOASTS.clear()
    capture(window, 1)                                # 新しい最新(1)と同じ → 見送り
    assert len(window.session.frames) == 3 and any("変化がない" in t for t in TOASTS)
    capture(window, 2)                                # 除外した絵と同じでも、最新と違えば保存する
    assert len(window.session.frames) == 4
    window.close()


def test_undo_exclude_resets_compare_target():
    window = make_window()
    capture(window, 1)
    capture(window, 2)
    key(window, Qt.Key_Delete)                        # -003 除外
    key(window, Qt.Key_Z, Qt.ControlModifier)         # 戻す
    assert pixel_marker(window._last_saved_image) == pixel_marker(make_image(2))
    TOASTS.clear()
    capture(window, 2)
    assert any("変化がない" in t for t in TOASTS)
    window.close()


def test_recapture_is_unsaved_view_and_arrow_returns():
    window = make_window()
    capture(window, 1)
    window._push_action({"type": "text", "pos": QPointF(5, 5), "text": "a", "color": QColor("red")})
    window._grab_self_region = lambda: make_image(9)
    window._perform_recapture()
    assert window._unsaved_view and window._badge_text() == "未保存"
    assert pixel_marker(window.base_image) == pixel_marker(make_image(9))
    assert len(window.session.frames) == 2             # セッションには入らない
    assert window.actions_history == []                # この絵に描き込みは無い
    assert len(window._annotations[2]) == 1            # 2番の描き込みは消えずに残る
    TOASTS.clear()
    key(window, Qt.Key_Delete)                         # 保存していない絵は除外しない
    assert len(window.session.active()) == 2 and any("保存していない" in t for t in TOASTS)
    key(window, Qt.Key_Right)                          # 端でも元のコマへ戻れる
    assert not window._unsaved_view and current_number(window) == 2
    assert len(window.actions_history) == 1
    window.close()


def test_missing_file_is_marked_not_dropped():
    window = make_window()
    capture(window, 1)
    capture(window, 2)
    Path(window.session.frames[0].path).unlink()      # 外で消された
    window._image_cache.clear()
    TOASTS.clear()
    key(window, Qt.Key_Home)
    window._flush_full()
    frame = window.session.frames[0]
    assert frame.missing and not frame.excluded         # セッションからは外さない
    assert any("読めません" in t for t in TOASTS)
    assert window.base_image.size() == make_image(0).size()   # 窓は崩れない
    window.close()


def test_rendered_export_has_no_strip_or_badge():
    window = make_window()
    capture(window, 1)
    rendered = render_annotated(window.base_image, window._export_actions())
    assert rendered.size() == window.base_image.size()  # 帯の高さは入らない
    assert rendered == window.base_image                # 描き込み無しなら画像そのもの
    window.close()


def test_prepare_for_capture_resets_every_sequence_state():
    window = make_window()
    for i in (1, 2, 3):
        capture(window, i)
    window._push_action({"type": "text", "pos": QPointF(5, 5), "text": "a", "color": QColor("red")})
    key(window, Qt.Key_Delete)
    window._row_visible = True
    window._unsaved_view = True
    window._pending_full = 2
    first = make_image(7)
    folder = new_folder()
    saved = save_image(first, {"save_folder": str(folder)}, stem="rapture_u", index=1)
    window.prepare_for_capture(first, QPoint(5, 5), {"save_folder": str(folder)},
                               session_stem="rapture_u", session_index=1,
                               first_path=str(saved), capture_hotkey="ctrl+alt+s")
    assert [f.number for f in window.session.frames] == [1]
    assert window.session.stem == "rapture_u" and window.session.next_number == 2
    assert (window.width(), window.height()) == (200, 120)     # 帯も前の大きさも残らない
    assert len(window._thumbs) == 1 and len(window._annotations) == 1
    assert len(window._undo_log) == 0 and len(window._excluded_bytes) == 0
    assert not window._row_visible and not window._unsaved_view
    assert window._pending_full is None and window.actions_history == []
    assert not window._full_timer.isActive() and not window._hide_row_timer.isActive()
    assert pixel_marker(window._last_saved_image) == pixel_marker(first)
    window.close()


def test_init_and_prepare_share_one_reset_path():
    source = Path(capture_window.__file__).read_text(encoding="utf-8")
    assert source.count("self._reset_sequence_state(") == 2   # __init__ と prepare_for_capture
    init_body = source[source.index("def __init__"):source.index("def prepare_for_capture")]
    prep_body = source[source.index("def prepare_for_capture"):source.index("def _reset_sequence_state")]
    assert "_reset_sequence_state(" in init_body and "_reset_sequence_state(" in prep_body


def test_no_keyboard_import_and_lf():
    for name in ("capture_window.py", "capture_process.py", "rapture_session.py"):
        raw = (Path(capture_window.__file__).parent / name).read_bytes()
        assert b"\r" not in raw, name
        text = raw.decode("utf-8")
        assert "import keyboard" not in text and "from keyboard" not in text, name
    assert "PySide6" not in (Path(capture_window.__file__).parent / "rapture_session.py"
                             ).read_text(encoding="utf-8").replace("PySide6 を import しない", "")


def test_menu_hotkey_label():
    assert capture_window._pretty_hotkey("ctrl+alt+s") == "Ctrl+Alt+S"
    assert capture_window._pretty_hotkey("ctrl+shift+f12") == "Ctrl+Shift+F12"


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
