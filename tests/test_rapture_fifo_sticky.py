# tests/test_rapture_fifo_sticky.py
# Rapture FIFO「段階B: 付箋が正本」の付箋側(capture_window.py)の試験。offscreen・イベント直送。
#   1. 表示を変える(←→・Home/End・クリック・帯をなぞって離す)=次に貼るコマを選ぶ。一覧の fifo.next / sel_seq が
#      書き換わる。モード外では何も変わらない・サムネのホバーは選ばない
#   2. 本体の「貼った」通知: sel_seq が同じときだけ表示を次へ進める・古ければ印だけ・描き込み中は待つ・全部貼った状態
#   3. 撮り足し(貼っている途中は次を動かさない・全部貼った後は新コマが次)・除外・除外の取り消し・撮り直し
#   4. 色枠・モード帯・バッジはモード中だけ、画面の描画だけ(保存・コピーの画像に絶対混ざらない)、小さい付箋でも破綻しない
#   5. メニュー(帯の FIFO 2項目が無い・画像のメニューは開始/終了)・不透明度の下限
#
#   & "$env:USERPROFILE\.venvs\tray-tools\Scripts\python.exe" tests\test_rapture_fifo_sticky.py
import faulthandler
import os
import shutil
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

import test_rapture_fifo_window as w  # noqa: E402  (マニフェストの置き場・偽の本体への送り口を共有)
from PySide6.QtCore import QEvent, QPoint, QPointF, Qt  # noqa: E402
from PySide6.QtGui import QContextMenuEvent, QColor, QGuiApplication, QImage, QKeyEvent, QMouseEvent, QWheelEvent  # noqa: E402

import capture_window  # noqa: E402
import rapture_fifo_core as core  # noqa: E402
from capture_grab import render_annotated  # noqa: E402

faulthandler.dump_traceback_later(150, exit=True)
app = w.app
SENT, TOASTS = w.SENT, w.TOASTS


def key(window, k):
    window.keyPressEvent(QKeyEvent(QEvent.KeyPress, k, Qt.NoModifier))


def mouse(window, kind, x, y, button=Qt.LeftButton):
    buttons = button if kind != QEvent.MouseButtonRelease else Qt.NoButton
    ev = QMouseEvent(kind, QPointF(x, y), QPointF(x, y), button, buttons, Qt.NoModifier)
    {QEvent.MouseButtonPress: window.mousePressEvent, QEvent.MouseMove: window.mouseMoveEvent,
     QEvent.MouseButtonRelease: window.mouseReleaseEvent}[kind](ev)


def manifest(window):
    return w.manifest_of(window)


def fifo_window(n=4, start=True):
    """n 枚撮った付箋(1枚目は自動)。start=True ならモードを始めて、本体が居る前提で次=先頭にする。"""
    window = w.make_window()
    for i in range(1, n):
        w.capture(window, i)
    if start:
        window._fifo_toggle()
    SENT.clear()
    TOASTS.clear()
    return window


def progress(window, next_id, pasted=(), based=None, **extra):
    payload = {"session_id": window._session_id(), "mode": True, "pasted": list(pasted), "next": next_id,
               "based_on_sel_seq": window._fifo_sel_seq if based is None else based}
    payload.update(extra)
    window.apply_fifo_progress(payload)


# ---------------------------------------------------------------- 1. 表示を変える=次を選ぶ
def test_arrow_keys_select_next_frame_and_write_manifest():
    window = fifo_window(4)
    assert window._fifo["next"] == 1 and window._fifo_sel_seq == 1 and window.session.current_id == 1
    key(window, Qt.Key_Right)
    assert window.session.current_id == 2 and window._fifo["next"] == 2 and window._fifo_sel_seq == 2
    m = manifest(window)
    assert m.fifo["next"] == 2 and m.fifo["sel_seq"] == 2 and m.fifo["active"] is True
    assert ("rapture_fifo", ["refresh", window._manifest_path]) in SENT     # 本体へのヒント
    key(window, Qt.Key_End)
    assert window._fifo["next"] == 4 and window._fifo_sel_seq == 3
    key(window, Qt.Key_Right)                                               # 端では動かない=選び直しにならない
    assert window._fifo_sel_seq == 3
    key(window, Qt.Key_Home)
    assert window._fifo["next"] == 1 and manifest(window).fifo["sel_seq"] == 4
    key(window, Qt.Key_Left)                                                # 端
    assert window._fifo_sel_seq == 4
    window.close()


def test_outside_mode_navigation_changes_nothing_in_manifest():
    window = fifo_window(4, start=False)
    key(window, Qt.Key_Left)
    key(window, Qt.Key_Home)
    assert window._fifo is None and window._fifo_sel_seq == 0
    assert manifest(window).fifo is None and window._mode_band_height_now() == 0
    assert not any(a[0] == "refresh" for c, a in SENT)
    window.close()


def test_strip_click_and_scrub_select_on_release_and_hover_does_not():
    window = fifo_window(5)
    rect = window._strip_rect()
    cell = rect.width() / 5.0

    def x_of(i):
        return int(cell * i + cell / 2)

    y = rect.center().y()
    # ホバーだけ(ボタン無し)では選ばない
    mouse(window, QEvent.MouseMove, x_of(3), y, Qt.NoButton)
    assert window._fifo["next"] == 1 and window._fifo_sel_seq == 1
    # なぞっている途中は表示だけ。離したところが次
    mouse(window, QEvent.MouseButtonPress, x_of(1), y)
    assert window._scrubbing and window.session.current_id == 2 and window._fifo_sel_seq == 1
    mouse(window, QEvent.MouseMove, x_of(3), y)
    assert window.session.current_id == 4 and window._fifo["next"] == 1 and window._fifo_sel_seq == 1
    mouse(window, QEvent.MouseButtonRelease, x_of(3), y)
    assert not window._scrubbing and window._fifo["next"] == 4 and window._fifo_sel_seq == 2
    assert manifest(window).fifo["next"] == 4
    # 表示中のコマをもう一度押しても(次がそのコマなので)選び直しにならない
    mouse(window, QEvent.MouseButtonPress, x_of(3), y)
    mouse(window, QEvent.MouseButtonRelease, x_of(3), y)
    assert window._fifo_sel_seq == 2
    # サムネ列のクリックは、押した時点で選ぶ(なぞらない)
    window._row_visible = True
    window._row_center = 1
    if window._row_enabled():
        row = window._thumb_row_rect()
        items, _, _ = window._thumb_row_items()
        idx, x0, x1 = items[0]
        mouse(window, QEvent.MouseButtonPress, (x0 + x1) // 2, row.top() + 6)
        assert window._fifo["next"] == window.session.active()[idx].frame_id
    window.close()


def test_progress_after_start_by_main_enters_mode_and_wheel_selects():
    window = w.make_window()
    w.capture(window, 1)
    w.capture(window, 2)
    window.apply_fifo_progress({"session_id": window._session_id(), "mode": True, "pasted": [],
                                "next": 1, "based_on_sel_seq": 0})
    assert window._fifo is not None and window._fifo["next"] == 1 and window._fifo_sel_seq == 0
    assert window.session.current_id == 1                                   # 開始は先頭(表示も先頭へ)
    window._step_frame(1)                                                   # 帯のホイールは _step_frame
    assert window._fifo["next"] == 2 and window._fifo_sel_seq == 1
    window.close()


# ---------------------------------------------------------------- 2. 本体の「貼った」通知
def test_progress_advances_display_only_when_sel_seq_matches():
    window = fifo_window(5)
    key(window, Qt.Key_Right)                                               # 2 を選んだ(sel_seq=2)
    SENT.clear()
    # 本体が古い選択(sel_seq=1)のもとで貼って次=4 と言ってきた → 印だけ。表示と次は選び直しを優先
    progress(window, 4, pasted=[1], based=1)
    assert window._fifo["pasted"] == {1} and window._fifo["next"] == 2 and window.session.current_id == 2
    assert not any(a[0] == "refresh" for c, a in SENT)
    # 同じ sel_seq: 表示が次へ進む。sel_seq は上がらない。一覧は next で書き直す
    progress(window, 3, pasted=[1, 2], based=2)
    assert window.session.current_id == 3 and window._fifo["next"] == 3 and window._fifo_sel_seq == 2
    m = manifest(window)
    assert m.fifo["next"] == 3 and m.fifo["sel_seq"] == 2 and m.fifo["pasted"] == [1, 2]
    # 印は通知の内容で置き換わる(先頭へ戻したら消える)
    progress(window, 1, pasted=[], based=2)
    assert window._fifo["pasted"] == set() and window.session.current_id == 1 and window._fifo_sel_seq == 2
    # 通知の next が除外済み・無いコマなら動かさない
    window._fifo["next"] = 2
    progress(window, 99, based=2)
    assert window._fifo["next"] == 2
    window.close()


def test_progress_to_none_is_waiting_and_selection_resumes():
    window = fifo_window(3)
    key(window, Qt.Key_End)
    progress(window, None, pasted=[1, 2, 3], based=window._fifo_sel_seq)
    assert window._fifo["next"] is None and window.session.current_id == 3   # 表示は最後のコマのまま
    assert manifest(window).fifo["next"] is None
    assert window._badge_text() == "済 3/3"
    assert window._fifo_color() == capture_window.FIFO_DONE_COLOR
    seq = window._fifo_sel_seq
    key(window, Qt.Key_Left)                                                # 付箋で選ぶと続く
    assert window._fifo["next"] == 2 and window._fifo_sel_seq == seq + 1
    assert window._fifo_color() == capture_window.FIFO_ACTIVE_COLOR
    # 全部貼った後、いまの表示(最後のコマ)をもう一度押すと、それが次になる
    progress(window, None, pasted=[1, 2, 3], based=window._fifo_sel_seq)
    mouse(window, QEvent.MouseButtonPress, window._strip_rect().width() - 2, window._strip_rect().center().y())
    mouse(window, QEvent.MouseButtonRelease, window._strip_rect().width() - 2, window._strip_rect().center().y())
    assert window._fifo["next"] == 3
    window.close()


def test_progress_waits_while_busy_and_for_unsaved_view():
    window = fifo_window(4)
    window._drawing = True                                                  # 描き込み中: 表示を動かさない
    progress(window, 2, pasted=[1])
    assert window._fifo["next"] == 2 and window.session.current_id == 1 and window._fifo_sync_wanted
    window._drawing = False
    window._fifo_sync_retry()                                               # 終わったら合わせる
    assert window.session.current_id == 2 and not window._fifo_sync_wanted
    # 未保存の撮り直しを見ている間は、次が進んでも表示はそのまま(黄色の帯)。←→で次に貼るコマへ戻る(選び直しではない)
    window._unsaved_view = True
    seq = window._fifo_sel_seq
    progress(window, 3, pasted=[1, 2])
    assert window._fifo["next"] == 3 and window._unsaved_view
    text, color = window._fifo_band_text(300)
    assert "未保存" in text and color == capture_window.FIFO_WARN_TEXT_COLOR
    key(window, Qt.Key_Left)
    assert not window._unsaved_view and window.session.current_id == 3 and window._fifo_sel_seq == seq
    window.close()


def test_unreadable_notice_shows_red_band_until_next_progress():
    window = fifo_window(3)
    progress(window, 1, unreadable=1)
    text, color = window._fifo_band_text(300)
    assert "読めません" in text and color == capture_window.FIFO_ERROR_TEXT_COLOR
    progress(window, 1)
    assert window._fifo["unreadable"] is None
    window.close()


def test_main_gone_during_mode_leaves_mode_with_toast():
    window = fifo_window(3)
    w.MAIN_UP[0] = False
    try:
        key(window, Qt.Key_Right)                                           # 一覧を書いて本体へ知らせようとして、居ないと分かる
    finally:
        w.MAIN_UP[0] = True
    assert window._fifo is None and window._mode_band_height_now() == 0
    assert any("本体が動いていない" in t for t in TOASTS)
    assert manifest(window).fifo is None
    window.close()


def test_fifo_ended_leaves_mode_and_rewrites_manifest():
    window = fifo_window(3)
    assert manifest(window).fifo is not None
    h = window.height()
    window.clear_fifo_marks()
    assert window._fifo is None and manifest(window).fifo is None
    assert window.height() == h - capture_window.FIFO_BAND_HEIGHT
    window.close()


# ---------------------------------------------------------------- 3. 撮り足し・除外・撮り直し
def test_capture_in_active_mode_keeps_next_and_in_waiting_makes_new_frame_next():
    window = fifo_window(3)
    key(window, Qt.Key_Right)                                               # 次=2
    seq = window._fifo_sel_seq
    w.capture(window, 7)
    assert window._fifo["next"] == 2 and window.session.current_id == 2 and window._fifo_sel_seq == seq
    assert any("次に貼るのは" in t and "②" in t for t in TOASTS)
    m = manifest(window)
    assert m.order == [1, 2, 3, 4] and m.fifo["next"] == 2
    # 全部貼った後(次なし)に撮ると、新しいコマが次(表示も新しいコマ)
    progress(window, None, pasted=[1, 2, 3, 4], based=seq)
    w.capture(window, 8)
    assert window._fifo["next"] == 5 and window.session.current_id == 5 and window._fifo_sel_seq == seq + 1
    assert manifest(window).fifo["next"] == 5 and manifest(window).fifo["sel_seq"] == seq + 1
    window.close()


def test_exclude_next_moves_to_following_and_last_frame_means_waiting():
    window = fifo_window(4)
    key(window, Qt.Key_Right)                                               # 次=2
    seq = window._fifo_sel_seq
    key(window, Qt.Key_Delete)                                              # 次(表示中)を除外 → 並びの後ろの 3
    assert window._fifo["next"] == 3 and window.session.current_id == 3 and window._fifo_sel_seq == seq + 1
    assert manifest(window).order == [1, 3, 4] and manifest(window).fifo["next"] == 3
    # 次ではないコマの除外: 次は変わらない
    window._exclude_frame(1)
    assert window._fifo["next"] == 3 and window._fifo_sel_seq == seq + 1 and window.session.current_id == 3
    # 最後のコマが次のときに除外 → 次なし(表示は前のコマ)。問いは出さない
    key(window, Qt.Key_End)
    assert window._fifo["next"] == 4
    key(window, Qt.Key_Delete)
    assert window._fifo["next"] is None and window.session.current_id == 3
    assert manifest(window).fifo["next"] is None
    # 除外の取り消し: 戻したコマが表示=次
    seq = window._fifo_sel_seq
    window.undo()
    assert window._fifo["next"] == 4 and window.session.current_id == 4 and window._fifo_sel_seq == seq + 1
    window.close()


def test_retake_and_unsaved_recapture_do_not_change_next():
    window = fifo_window(3)
    key(window, Qt.Key_Right)
    seq = window._fifo_sel_seq
    window._grab_self_region = lambda: w.make_image(9)
    window._retake_current()                                               # 撮り直し(差し替え)。id は変わらない
    app.processEvents()
    assert window._fifo["next"] == 2 and window._fifo_sel_seq == seq
    assert window.session.current_id == 2
    window.close()


def test_compaction_blocked_in_mode_only():
    window = fifo_window(3, start=False)
    assert window._compact_blocked_reason() is None
    window._fifo_toggle()
    assert "FIFO" in (window._compact_blocked_reason() or "")
    window.close()


# ---------------------------------------------------------------- 4. 見た目(表示だけ)
def pixel(window, x, y):
    return window.grab().toImage().pixelColor(x, y)


def close_color(a: QColor, b: QColor, tol=3) -> bool:
    return abs(a.red() - b.red()) <= tol and abs(a.green() - b.green()) <= tol and abs(a.blue() - b.blue()) <= tol


def test_frame_band_and_badge_only_in_mode_and_never_in_exports():
    window = fifo_window(3, start=False)
    image_h = window._image_area_height()
    h0 = window.height()
    plain = window.grab().toImage()
    assert not close_color(plain.pixelColor(2, 2), capture_window.FIFO_ACTIVE_COLOR)
    window._fifo_toggle()
    assert window.height() == h0 + capture_window.FIFO_BAND_HEIGHT           # 画像の下へ足す。画像の位置は動かない
    assert window._mode_band_rect().top() == image_h and window._strip_rect().top() == image_h + 22
    img = window.grab().toImage()
    assert close_color(img.pixelColor(1, 1), capture_window.FIFO_ACTIVE_COLOR)           # 外周の色枠(内側4px)
    assert close_color(img.pixelColor(window.width() - 2, image_h // 2), capture_window.FIFO_ACTIVE_COLOR)
    assert not close_color(img.pixelColor(window.width() // 2, image_h // 2), capture_window.FIFO_ACTIVE_COLOR)
    assert close_color(img.pixelColor(window.width() - 3, image_h + 11), capture_window.FIFO_ACTIVE_COLOR)  # モード帯
    # 全部貼ったら緑
    progress(window, None, pasted=[1, 2, 3])
    img = window.grab().toImage()
    assert close_color(img.pixelColor(1, 1), capture_window.FIFO_DONE_COLOR)
    assert close_color(img.pixelColor(window.width() - 3, image_h + 11), capture_window.FIFO_DONE_COLOR)
    # 保存・コピー・OCR・スマホ送信・撮り直しの元になる画像(base_image)と、焼き込んだ画像には混ざらない
    base = QImage(window.base_image)
    rendered = render_annotated(window.base_image, window._export_actions())
    assert rendered.size() == base.size()
    for pt in ((0, 0), (1, 1), (base.width() - 1, base.height() // 2), (base.width() // 2, 0)):
        assert not close_color(rendered.pixelColor(*pt), capture_window.FIFO_ACTIVE_COLOR), pt
        assert not close_color(rendered.pixelColor(*pt), capture_window.FIFO_DONE_COLOR), pt
        assert rendered.pixelColor(*pt) == base.pixelColor(*pt), pt
    window._copy()
    copied = QGuiApplication.clipboard().image()
    if not copied.isNull():
        assert copied.size() == base.size() and copied.pixelColor(1, 1) == base.pixelColor(1, 1)
    window._fifo_toggle()
    window.clear_fifo_marks()
    assert window.height() == h0
    assert window.grab().toImage().pixelColor(2, 2) == window.base_image.pixelColor(2, 2)   # 抜けたら元の見た目(枠なし)
    window.close()


def test_frame_px_setting_and_small_sticky_do_not_break():
    window = w.make_window()
    w.capture(window, 1)
    sp = Path(window.capture_settings["save_folder"]) / "settings.json"
    sp.write_text('{"rapture_fifo": {"frame_px": 0}}', encoding="utf-8")
    window.settings_path = str(sp)
    window._fifo_toggle()
    assert not close_color(window.grab().toImage().pixelColor(1, 1), capture_window.FIFO_ACTIVE_COLOR)   # 枠なし
    window.close()
    # 小さな付箋(10x8 の画像)でも描いて落ちない・枠で画像が埋まらない・帯の文面は短くなる
    folder = w.TMP / "small"
    folder.mkdir()
    settings = {"save_folder": str(folder), "save_format": "png"}
    tiny = QImage(10, 8, QImage.Format_RGB32)
    tiny.fill(QColor(200, 10, 10))
    from capture_grab import save_image
    saved = save_image(tiny, settings, stem="rapture_20261219_111111", index=1)
    small = capture_window.CaptureWindow(tiny, QPoint(0, 0), settings, session_stem="rapture_20261219_111111",
                                         session_index=1, first_path=str(saved))
    small.show = lambda: None
    small.set_pipe_name("traytools.rapture.5.6")
    app.processEvents()
    small._fifo_toggle()
    img = small.grab().toImage()
    assert img.width() >= 10
    text, _ = small._fifo_band_text(small.width())
    assert text.startswith("● FIFO 次") and "貼り付け中" not in text
    assert "貼り付け中" in small._fifo_band_text(300)[0]
    small.close()


def test_band_texts_and_badge():
    window = fifo_window(10)
    window._fifo["next"] = 4
    assert window._fifo_band_text(300)[0] == "● FIFO 貼り付け中　次 ④/10　-004"
    assert window._fifo_band_text(150)[0] == "● FIFO 次 ④/10"
    assert window._badge_text() == "次 4/10"
    window._fifo["next"] = None
    window._fifo["pasted"] = set(range(1, 11))
    assert window._fifo_band_text(400)[0] == "● FIFO 全部貼りました（10/10）　撮るか、付箋で選ぶと続きます"
    assert window._fifo_band_text(200)[0] == "● FIFO 全部貼りました（10/10）"
    assert window._badge_text() == "済 10/10"
    window.close()
    single = fifo_window(1)                                                  # 1枚でもモード帯・バッジは出す
    assert single._mode_band_height_now() == capture_window.FIFO_BAND_HEIGHT and single._badge_text() == "次 1/1"
    single.close()


def test_strip_has_no_triangle_and_marks_next_with_top_line():
    window = fifo_window(4)
    progress(window, 2, pasted=[1])
    rect = window._strip_rect()
    img = window.grab().toImage()
    cell = rect.width() / 4.0
    top_of_cell_2 = img.pixelColor(int(cell * 1 + cell / 2), rect.top())
    assert close_color(top_of_cell_2, capture_window.FIFO_NEXT_COLOR)         # 次(=表示中)は上辺に青い太線
    # 貼った(1)は緑のセル
    assert close_color(img.pixelColor(int(cell / 2), rect.top() + 4), capture_window.FIFO_PASTED_COLOR, tol=40)
    window.close()


# ---------------------------------------------------------------- 5. メニュー・不透明度
def popup_items(open_menu):
    """メニューを開く関数を呼び、出ているメニューの項目の文面を集めて閉じる(exec は差し替えず、本物のポップアップを読む)。"""
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication
    got = []

    def read():
        popup = QApplication.activePopupWidget()
        if popup is None:
            QTimer.singleShot(50, read)
            return
        got.append([a.text() for a in popup.actions() if a.text()])
        popup.close()

    QTimer.singleShot(50, read)
    open_menu()
    return got[0] if got else []


def test_menus_have_no_fifo_start_from_here_items():
    window = fifo_window(3, start=False)
    ctx = lambda: window.contextMenuEvent(QContextMenuEvent(QContextMenuEvent.Mouse, QPoint(5, 5), QPoint(5, 5)))
    strip_off = popup_items(lambda: window._strip_context_menu(0, QPoint(0, 0)))
    image_off = popup_items(ctx)
    window._fifo_toggle()
    strip_on = popup_items(lambda: window._strip_context_menu(0, QPoint(0, 0)))
    image_on = popup_items(ctx)
    assert strip_off and image_off and strip_on and image_on
    for items in (strip_off, strip_on):
        assert not any("ここから順に貼る" in t or "次はここから貼る" in t for t in items), items
        assert "連番を詰める" in items
    assert "FIFO 貼り付けモードを開始" in image_off and "FIFO 貼り付けモードを終了" not in image_off
    assert "FIFO 貼り付けモードを終了" in image_on and "FIFO 貼り付けモードを開始" not in image_on
    assert not any("この連番を順に貼る" in t for t in image_off + image_on)
    assert "このコマを次に貼る" in strip_on and "このコマを表示" in strip_off
    window.close()


def test_opacity_floor_in_mode():
    window = fifo_window(2, start=False)
    window.setWindowOpacity(0.3)
    window._fifo_toggle()
    assert window.windowOpacity() >= 0.6 - 1e-6                              # 入ったら下限まで上げる
    ev = QWheelEvent(QPointF(5, 5), QPointF(5, 5), QPoint(0, 0), QPoint(0, -120), Qt.NoButton,
                     Qt.NoModifier, Qt.NoScrollPhase, False)
    for _ in range(10):
        window.wheelEvent(ev)
    assert window.windowOpacity() >= 0.6 - 1e-6                              # ホイールでも下限より下げられない
    window.clear_fifo_marks()
    for _ in range(10):
        window.wheelEvent(ev)
    assert window.windowOpacity() < 0.6                                      # モードを抜ければ下げられる
    window.close()


def test_sources_are_lf():
    root = Path(__file__).resolve().parent.parent
    for name in ("capture_window.py", "rapture_fifo_core.py", "rapture_fifo.py"):
        assert b"\r" not in (root / name).read_bytes(), name
    text = (root / "capture_window.py").read_text(encoding="utf-8")
    assert "self._fifo_marks" not in text and '"seek"' not in text


def main():
    tests = [(name, fn) for name, fn in globals().items()
             if name.startswith("test_") and callable(fn)]
    failed = 0
    for name, fn in tests:
        try:
            fn()
            app.processEvents()
            print(f"ok   {name}")
        except Exception as e:  # noqa: BLE001
            failed += 1
            import traceback
            traceback.print_exc()
            print(f"FAIL {name}: {e}")
    print(f"{len(tests) - failed}/{len(tests)} passed")
    sys.stdout.flush()
    shutil.rmtree(w.TMP, ignore_errors=True)
    os._exit(1 if failed else 0)


if __name__ == "__main__":
    main()
