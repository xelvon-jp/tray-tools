# tests/test_filer_mac.py
# あっふの Mac 版(filer_shell_mac と filer.py の Mac 分岐)を確かめる。Mac でだけ動き、
# Windows では何もせず終わる(docs/mac-port.md)。
#
#   ~/.venvs/tray-tools-mac/bin/python tests/test_filer_mac.py
#
# 窓は offscreen。触るのは tempfile の一時フォルダだけ。ごみ箱へ送るのは一時フォルダ内の
# 空に近いファイル1件。open / Finder / Terminal は本物を起こさず、差し替えて呼ばれ方だけ見る。
import os
import sys
import tempfile
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

IS_MAC = sys.platform == "darwin"


def test_file_operations():
    import filer_shell_mac as sh
    with tempfile.TemporaryDirectory() as tmp:
        a, b = Path(tmp, "a"), Path(tmp, "b")
        a.mkdir()
        b.mkdir()
        (a / "f1.txt").write_text("one", encoding="utf-8")
        (a / "日本語 ファイル.txt").write_text("jp", encoding="utf-8")
        (a / "sub").mkdir()
        (a / "sub" / "g.txt").write_text("g", encoding="utf-8")
        # コピー(フォルダごと・日本語名)
        assert sh.copy_files([str(a / "f1.txt"), str(a / "sub"), str(a / "日本語 ファイル.txt")],
                             str(b)) == (0, False)
        assert (b / "sub" / "g.txt").read_text() == "g" and (b / "日本語 ファイル.txt").exists()
        # 同名: 指定なしは失敗コード、上書き、「〜 のコピー」
        (a / "f1.txt").write_text("two", encoding="utf-8")
        assert sh.copy_files([str(a / "f1.txt")], str(b))[0] != 0
        assert (b / "f1.txt").read_text() == "one"
        assert sh.copy_files([str(a / "f1.txt")], str(b), extra_flags=sh.FOF_NOCONFIRMATION)[0] == 0
        assert (b / "f1.txt").read_text() == "two"
        assert sh.copy_files([str(a / "f1.txt")], str(b), extra_flags=sh.FOF_RENAMEONCOLLISION)[0] == 0
        assert (b / "f1 のコピー.txt").exists()
        # 名前を変えて複写・移動
        assert sh.copy_files_named([str(a / "f1.txt")], [str(b / "named.txt")])[0] == 0
        assert sh.move_files_named([str(b / "named.txt")], [str(b / "moved.txt")])[0] == 0
        assert not (b / "named.txt").exists() and (b / "moved.txt").exists()
        assert sh.move_files([str(b / "moved.txt")], str(a))[0] == 0 and (a / "moved.txt").exists()
        # ごみ箱・完全削除・存在しない元
        assert sh.delete_files([str(a / "moved.txt")])[0] == 0 and not (a / "moved.txt").exists()
        assert sh.delete_files([str(b / "sub")], permanent=True)[0] == 0 and not (b / "sub").exists()
        assert sh.copy_files([str(a / "nope")], str(b))[0] != 0


def test_drives_and_info():
    import filer_shell_mac as sh
    drives = sh.list_drives()
    assert drives and drives[0][0] == "/"
    total, free = sh.disk_space("/")
    assert total > free > 0
    assert sh.drive_label("/")
    assert sh.file_type_name("x.txt") and sh.file_type_name("d", True)


def test_open_helpers_fail_as_oserror():
    import filer_shell_mac as sh
    for fn in (sh.open_path, sh.reveal_folder, sh.reveal_in_finder):
        try:
            fn("/nonexistent/zzz") if fn is not sh.reveal_in_finder else fn(["/nonexistent/zzz"])
        except OSError:
            continue
        raise AssertionError(f"{fn.__name__} は OSError を出すはず")


def test_everything_via_mdfind():
    import filer_everything as fe
    assert fe.find_es(None) == [fe.MDFIND]
    q = fe.mdfind_query(["abc", "*-d e*", 'x"y'])
    assert q == 'kMDItemFSName == "*abc*"cd && kMDItemFSName == "*d e*"cd && kMDItemFSName == "*x\\"y*"cd', q

    class FakeProc:
        returncode = 0

        def __init__(self, args, **kw):
            FakeProc.args = args

        def communicate(self, timeout=None):
            out = "\0".join(["/r/aria-spec-names.md", "/r/other/spec.txt", "/r/dir/"]).encode() + b"\0"
            return out, b""

    r = fe.run_search([fe.MDFIND], "-spec", root="/r", popen=FakeProc)
    # 先頭が - の語は Spotlight に渡す前に落とし、結果は名前に語全体を含むものだけ
    assert FakeProc.args[:4] == [fe.MDFIND, "-0", "-onlyin", "/r"], FakeProc.args
    assert r.status == "done" and r.paths == ["/r/aria-spec-names.md"], (r.status, r.paths)
    r = fe.run_search([fe.MDFIND], "spec", popen=FakeProc, limit=1)
    assert r.status == "limit" and len(r.paths) == 1


def test_walk_into_subfolders():
    """Mac には st_file_attributes が無い。フォルダをたどる処理(文字列検索・フラット表示)が
    サブフォルダの中へ潜れること(walk_attrs)。"""
    import filer_core as core
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        (base / "sub" / "deep").mkdir(parents=True)
        (base / "a.txt").write_text("Hello\n", encoding="utf-8")
        (base / "sub" / "b.txt").write_text("hello\n", encoding="utf-8")
        (base / "sub" / "deep" / "c.txt").write_text("HELLO\n", encoding="utf-8")
        (base / "link").symlink_to(base / "sub")
        entries, _matches, status = core.grep_files(str(base), "hello")
        assert status == "done"
        assert {e.name for e in entries} == {"a.txt", "sub/b.txt", "sub/deep/c.txt"}, entries
        assert core.walk_attrs(os.stat(base / "sub")) & core.stat.FILE_ATTRIBUTE_DIRECTORY
        assert not core.walk_attrs(os.stat(base / "a.txt")) & core.stat.FILE_ATTRIBUTE_DIRECTORY


def test_winmerge_registry_is_empty_on_mac():
    import filer_core as core
    assert core.registry_winmerge_paths() == []


def test_window_mac_branches():
    import filer
    import filer_shell_mac as sh
    from PySide6.QtWidgets import QApplication, QMenu
    from test_filer import _make_tree, _qapp, _wait
    _qapp()
    calls = []
    with tempfile.TemporaryDirectory() as tmp:
        left, right = _make_tree(tmp)
        settings_path = Path(tmp, "settings.json")
        settings_path.write_text("{}", encoding="utf-8")
        w = filer.FilerWindow({"filer": {"left_path": str(left), "right_path": str(right)}},
                              str(settings_path))
        w.resize(1000, 600)
        w.show()
        w.start()
        _wait(w)
        saved = (sh.open_path, sh.reveal_folder, sh.open_terminal_at, sh.reveal_in_finder,
                 sh.show_info, sh.quick_look, QMenu.popup)
        try:
            sh.open_path = lambda p: calls.append(("open", p))
            sh.reveal_folder = lambda p: calls.append(("reveal_folder", p))
            sh.open_terminal_at = lambda p, app="Terminal": calls.append(("terminal", p))
            sh.reveal_in_finder = lambda ps: calls.append(("finder", list(ps)))
            sh.show_info = lambda ps: calls.append(("info", list(ps)))
            sh.quick_look = lambda ps: calls.append(("ql", list(ps)))
            menus = []
            QMenu.popup = lambda self, *a, **k: menus.append(self)
            # _os_startfile は Mac では open_path へ
            filer._os_startfile("/x/y")
            assert calls[-1] == ("open", "/x/y"), calls
            # F9 / F10 / フォルダを開く
            w._open_shell_at(str(left))
            assert calls[-1] == ("terminal", str(left)), calls
            w.cmd_open_explorer()
            assert calls[-1][0] == "reveal_folder", calls
            # F7: 小さなメニューが出て、項目が各口を呼ぶ
            w.left.set_cursor(w.left._row_of("alpha.txt"))
            w.cmd_context_menu()
            assert len(menus) == 1, menus
            labels = [a.text() for a in menus[0].actions()]
            assert [t for t in labels if t != "このアプリケーションで開く"] == [
                "開く", "Finder で表示", "情報を見る", "クイックルック"], labels
            for action in menus[0].actions():
                if action.menu() is None:
                    action.trigger()
            assert [c[0] for c in calls[-4:]] == ["open", "finder", "info", "ql"], calls
            # プロパティ
            w.spawn_properties([str(left / "alpha.txt")])
            assert calls[-1][0] == "info", calls
        finally:
            (sh.open_path, sh.reveal_folder, sh.open_terminal_at, sh.reveal_in_finder,
             sh.show_info, sh.quick_look, QMenu.popup) = saved
            w.close()
            w.deleteLater()
            QApplication.processEvents()


def test_modifier_name_on_screen_is_cmd():
    """Mac では Ctrl+○ が Cmd+○ で動くので、画面の案内も Cmd と出す(Windows は Ctrl のまま)。"""
    import filer_preview
    import filer_renemo
    import filer_video
    import filer_viewer
    for mod in (filer_preview, filer_renemo, filer_video, filer_viewer):
        assert mod._CTRL == "Cmd", mod
    assert "Cmd+Enter" in filer_preview.VIEWER_HINT and "Ctrl" not in filer_preview.VIEWER_HINT


def test_real_ctrl_key_acts_as_ctrl():
    """Mac の実 Ctrl(Qt では Meta)も Cmd と同じく Ctrl として効く(MD770 など Windows 配列・CapsLock=Ctrl の使い方用)。"""
    import filer
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from test_filer import _make_tree, _qapp, _wait
    _qapp()
    with tempfile.TemporaryDirectory() as tmp:
        left, right = _make_tree(tmp)
        settings_path = Path(tmp, "settings.json")
        settings_path.write_text("{}", encoding="utf-8")
        w = filer.FilerWindow({"filer": {"left_path": str(left), "right_path": str(right)}},
                              str(settings_path))
        w.resize(1000, 600)
        w.show()
        w.start()
        _wait(w)
        try:
            L = w.left
            names = []
            w.cmd_ext_menu = lambda: names.append("ext_menu")
            for mod in (Qt.ControlModifier, Qt.MetaModifier):   # Cmd と 実 Ctrl のどちらも
                L.set_cursor(L._row_of("alpha.txt"))
                QTest.keyClick(L.view, Qt.Key_G, mod)           # Ctrl+G = 頭文字ジャンプ(gamma へ)
                assert L.cursor_entry().name == "gamma.txt", (mod, L.cursor_entry().name)
                QTest.keyClick(L.view, Qt.Key_Return, mod)      # Ctrl+Enter = 拡張子別メニュー
            assert names == ["ext_menu", "ext_menu"], names
        finally:
            w.close()
            w.deleteLater()


def test_update_restart_pieces_work_on_mac():
    """Shift+F5(更新して再起動)の部品が Mac でも落ちない。以前は subprocess の creationflags が
    Mac で ValueError になり、git の確認も後継の起動もできなかった。"""
    import filer_launch
    import filer_update
    code, out, _err = filer_update.run_git(["rev-parse", "--short", "HEAD"])
    assert code == 0 and out.strip(), (code, out)
    with tempfile.TemporaryDirectory() as tmp:
        mark = Path(tmp, "ran.txt")
        script = Path(tmp, "child.py")
        script.write_text(f"open({str(mark)!r}, 'w').write('ok')", encoding="utf-8")
        saved = filer_launch.SCRIPT_PATH
        filer_launch.SCRIPT_PATH = script
        try:
            pid = filer_launch.spawn()
        finally:
            filer_launch.SCRIPT_PATH = saved
        assert pid > 0
        import time
        for _ in range(50):
            if mark.exists():
                break
            time.sleep(0.1)
        assert mark.read_text() == "ok"


def test_confirm_box_moves_buttons_with_arrow_keys():
    """Mac の確認窓でも ← → でボタンを移せる(Windows と同じ)。移った先が既定になり Enter で押せる。"""
    import filer
    from PySide6.QtCore import Qt, QTimer
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QMessageBox
    from test_filer import _make_tree, _qapp, _wait
    _qapp()
    with tempfile.TemporaryDirectory() as tmp:
        left, right = _make_tree(tmp)
        settings_path = Path(tmp, "settings.json")
        settings_path.write_text("{}", encoding="utf-8")
        w = filer.FilerWindow({"filer": {"left_path": str(left), "right_path": str(right)}},
                              str(settings_path))
        w.resize(1000, 600)
        w.show()
        w.start()
        _wait(w)
        try:
            def press(keys):
                def go():
                    box = QApplication.activeModalWidget()
                    assert isinstance(box, QMessageBox), box
                    for k in keys:
                        QTest.keyClick(box.focusWidget() or box, k)
                QTimer.singleShot(300, go)
            # 既定は「はい」。→ で「いいえ」へ移って Enter → False
            press([Qt.Key_Right, Qt.Key_Return])
            assert w.confirm("t", "x", default_yes=True) is False
            # 既定は「いいえ」。← で「はい」へ移って Enter → True
            press([Qt.Key_Left, Qt.Key_Return])
            assert w.confirm("t", "x", default_yes=False) is True
            # 矢印を押さずに Enter なら既定のまま
            press([Qt.Key_Return])
            assert w.confirm("t", "x", default_yes=True) is True
        finally:
            w.close()
            w.deleteLater()


def test_input_dialog_moves_buttons_with_arrow_keys():
    """入力窓(QInputDialog)でも、ボタンにフォーカスがあるとき ← → で切り替わる。
    文字を打つ欄の中では ← → はカーソル移動のまま。"""
    import filer
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QDialogButtonBox, QInputDialog, QLineEdit
    from test_filer import _qapp
    _qapp()
    filer._mac_arrow_buttons()
    dialog = QInputDialog()
    dialog.setTextValue("abc")
    dialog.show()
    QApplication.processEvents()
    edit = dialog.findChild(QLineEdit)
    box = dialog.findChild(QDialogButtonBox)
    ok, cancel = box.button(QDialogButtonBox.Ok), box.button(QDialogButtonBox.Cancel)
    try:
        edit.setFocus()
        edit.setCursorPosition(1)
        QTest.keyClick(edit, Qt.Key_Right)
        assert edit.cursorPosition() == 2, edit.cursorPosition()   # 欄の中は邪魔しない
        ok.setFocus()
        QTest.keyClick(ok, Qt.Key_Right)
        assert cancel.hasFocus() and cancel.isDefault()
        QTest.keyClick(cancel, Qt.Key_Left)
        assert ok.hasFocus()
    finally:
        dialog.close()


def test_eddy_real_ctrl_acts_as_ctrl():
    """EDDy でも実際の Control キー(Qt では Meta)が Ctrl として働く。"""
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QAction, QKeySequence
    from PySide6.QtTest import QTest
    import test_editor_window as tw
    from test_filer import _qapp
    tw.APP = _qapp()                      # すでにあるアプリを使う(二つは作れない)
    window = tw.make_window()
    try:
        edit = window._edit
        edit.setPlainText("one two")
        edit.setFocus()
        # Ctrl+A(全選択)
        QTest.keyClick(edit, Qt.Key_A, Qt.MetaModifier)
        assert edit.textCursor().selectedText() == "one two", edit.textCursor().selectedText()
        # 窓のアクション(ショートカットが Ctrl+〜 のもの)を、Meta でも起こせる
        target = next(a for a in window.findChildren(QAction)
                      if a.isEnabled() and a.shortcut() == QKeySequence("Ctrl+F"))
        hits = []
        target.triggered.connect(lambda *a: hits.append(1))
        QTest.keyClick(edit, Qt.Key_F, Qt.MetaModifier)
        assert hits, "Meta+F でアクションが動かない"
    finally:
        tw.discard_close(window)


def test_real_ctrl_works_in_viewer_and_dialogs():
    """アプリ全体の読み替え: 実 Control(Meta)が、ビューアなど他の窓にも Ctrl で届く。"""
    import filer
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QKeyEvent
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QWidget
    from test_filer import _qapp
    _qapp()
    filer._mac_ctrl_fold()

    class Probe(QWidget):
        got = []

        def keyPressEvent(self, event):
            self.got.append((event.key(), bool(event.modifiers() & Qt.ControlModifier),
                             bool(event.modifiers() & Qt.MetaModifier)))

    w = Probe()
    w.show()
    w.setFocus()
    QApplication.processEvents()
    try:
        QTest.keyClick(w, Qt.Key_G, Qt.MetaModifier)
        assert Probe.got[-1] == (Qt.Key_G, True, False), Probe.got
        QTest.keyClick(w, Qt.Key_G, Qt.ControlModifier)     # Cmd は今まで通り
        assert Probe.got[-1] == (Qt.Key_G, True, False), Probe.got
        n = len(Probe.got)
        QTest.keyClick(w, Qt.Key_Meta)                       # 修飾キー単独は読み替えない
        assert len(Probe.got) == n + 1 and Probe.got[-1][0] == Qt.Key_Meta, Probe.got
    finally:
        w.close()


def test_row_height_matches_windows():
    """一覧の行の高さは Windows(MS ゴシック: 10pt→13px, 11pt→15px, 14pt→19px)と同じ。"""
    import filer
    import filer_shell_mac
    from test_filer import _make_tree, _qapp, _wait
    _qapp()
    filer_shell_mac.scale_fonts_like_windows()
    with tempfile.TemporaryDirectory() as tmp:
        left, right = _make_tree(tmp)
        settings_path = Path(tmp, "settings.json")
        settings_path.write_text("{}", encoding="utf-8")
        w = filer.FilerWindow({"filer": {"left_path": str(left), "right_path": str(right)}},
                              str(settings_path))
        w.show()
        w.start()
        _wait(w)
        try:
            pane = w.active
            for pt, px in ((10, 13), (11, 15), (14, 19)):
                font = pane.pane_font
                font.setPointSize(pt)
                pane.apply_font(font)
                assert pane.view.verticalHeader().defaultSectionSize() == px, \
                    (pt, pane.view.verticalHeader().defaultSectionSize())
        finally:
            w.close()
            w.deleteLater()


def test_dock_icon_png_is_rounded():
    """Dock のアイコン: PNG が作れ、四隅は透明(角丸・余白)で、中心は不透明。"""
    import filer_shell_mac as sh
    from PySide6.QtGui import QImage
    from test_filer import _qapp
    _qapp()
    data = sh.dock_icon_png(256)
    image = QImage.fromData(data, "PNG")
    assert (image.width(), image.height()) == (256, 256)
    assert image.pixelColor(0, 0).alpha() == 0 and image.pixelColor(255, 255).alpha() == 0
    assert image.pixelColor(128, 128).alpha() == 255


def test_picker_ime_off_and_restore():
    """ピッカーを開くとき入力ソースを英数(ABC)にし、閉じたら元へ戻す(Windows の「IME を切る」に当たる)。"""
    import ctypes
    import filer_shell_mac as sh

    lib = ctypes.CDLL("/System/Library/Frameworks/Carbon.framework/Carbon")
    cf = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
    lib.TISCopyCurrentKeyboardInputSource.restype = ctypes.c_void_p
    lib.TISGetInputSourceProperty.restype = ctypes.c_void_p
    lib.TISGetInputSourceProperty.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    cf.CFStringGetCStringPtr.restype = ctypes.c_char_p
    cf.CFStringGetCStringPtr.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    key = ctypes.c_void_p.in_dll(lib, "kTISPropertyInputSourceID")

    def current():
        src = lib.TISCopyCurrentKeyboardInputSource()
        try:
            return cf.CFStringGetCStringPtr(lib.TISGetInputSourceProperty(src, key), 0x08000100)
        finally:
            cf.CFRelease(ctypes.c_void_p(src))

    before = current()
    try:
        assert sh.ime_off() is True
        assert current() == b"com.apple.keylayout.ABC", current()
        assert sh.ime_off() is True            # 続けて呼んでも、戻し先を ABC で上書きしない
    finally:
        sh.ime_restore()
    assert current() == before, (before, current())
    assert sh.ime_restore() is False           # 覚えていなければ何もしない


def test_filer_window_has_own_empty_menubar():
    """あっふの窓に自前の空のメニューバーがあり(EDDy のメニューが前面で出ない)、
    Cmd+R が頭文字ジャンプの経路(handle_key)へ届く。Windows の窓にはメニューバーを付けない。"""
    from PySide6.QtWidgets import QApplication, QMenuBar
    import filer
    app = QApplication.instance() or QApplication([])
    with tempfile.TemporaryDirectory() as tmp:
        Path(tmp, "readme.txt").write_text("r", encoding="utf-8")
        Path(tmp, "other.txt").write_text("o", encoding="utf-8")
        win = filer.FilerWindow({})
        try:
            bars = win.findChildren(QMenuBar)
            assert len(bars) == 1 and bars[0] is win._mac_menubar
            assert bars[0].actions() == []        # 空: Cmd+R などを横取りする項目が無い
        finally:
            win.close()
    # Mac 以外では何もしない(Windows の窓は変えない)
    saved = filer.sys.platform
    try:
        filer.sys.platform = "win32"
        class Dummy: pass
        d = Dummy()
        filer._mac_own_menubar(d)
        assert not hasattr(d, "_mac_menubar")
    finally:
        filer.sys.platform = saved


def test_folder_overwrite_merges():
    """同名フォルダの上書きは中身を合わせる(送り先だけにあるものを消さない)。"""
    import filer_shell_mac as sh
    for fn, move in ((sh.copy_files, False), (sh.move_files, True)):
        with tempfile.TemporaryDirectory() as tmp:
            a, b = Path(tmp, "a", "F"), Path(tmp, "b", "F")
            (a / "s").mkdir(parents=True)
            b.mkdir(parents=True)
            (a / "x.txt").write_text("new")
            (a / "s" / "y.txt").write_text("y")
            (b / "x.txt").write_text("old")
            (b / "keep.txt").write_text("keep")
            assert fn([str(a)], str(b.parent))[0] != 0 and (b / "x.txt").read_text() == "old"
            assert fn([str(a)], str(b.parent), extra_flags=sh.FOF_NOCONFIRMATION) == (0, False)
            assert (b / "x.txt").read_text() == "new" and (b / "keep.txt").read_text() == "keep"
            assert (b / "s" / "y.txt").exists() and a.exists() != move
            assert sorted(p.name for p in b.iterdir()) == ["keep.txt", "s", "x.txt"]


def test_folder_merge_asks_for_each_file():
    """あっふの複写・移動: 同名フォルダは中のファイルごとに聞いて合わせる。"""
    import filer_collision as fc
    import filer_shell_mac as sh
    for move in (False, True):
        with tempfile.TemporaryDirectory() as tmp:
            a, b = Path(tmp, "a", "F"), Path(tmp, "b", "F")
            (a / "s").mkdir(parents=True)
            (b / "s").mkdir(parents=True)
            for name in ("1.txt", "2.txt", "s/3.txt", ".DS_Store"):
                (a / name).write_text("new")
                (b / name).write_text("old")
            (a / "only_a.txt").write_text("a")
            (b / "only_b.txt").write_text("b")
            asked = []

            def ask(info, _suggestion):
                asked.append((info.where + info.name, info.index, info.total))
                return ("N" if info.name == "2.txt" else "F"), None, False
            plan = fc.plan_transfer([str(a)], str(b.parent), ask, merge_folders=True, move=move)
            assert asked == [("F/1.txt", 1, 3), ("F/2.txt", 2, 3), ("F/s/3.txt", 3, 3)], asked
            assert plan.focus == "F" and plan.skipped == 1 and not plan.plain
            func = sh.move_files_named if move else sh.copy_files_named
            assert func([s for s, _ in plan.named], [d for _, d in plan.named],
                        extra_flags=sh.FOF_NOCONFIRMATION) == (0, False)
            if move:
                fc.remove_emptied(plan.merged)
            got = {str(p.relative_to(b)): p.read_text() for p in b.rglob("*.txt")}
            assert got == {"1.txt": "new", "2.txt": "old", "s/3.txt": "new",
                           "only_a.txt": "a", "only_b.txt": "b"}, got
            left = sorted(str(p.relative_to(a)) for p in a.rglob("*")) if a.exists() else None
            assert left == (["2.txt"] if move else [".DS_Store", "1.txt", "2.txt", "only_a.txt",
                                                    "s", "s/3.txt"]), left
            assert fc.plan_transfer([str(a)], str(b.parent), lambda i, s: None,
                                    merge_folders=True).cancelled
    # 自分の中へは下りない
    with tempfile.TemporaryDirectory() as tmp:
        Path(tmp, "F", "F").mkdir(parents=True)
        plan = fc.plan_transfer([tmp + "/F"], tmp + "/F", lambda i, s: None, merge_folders=True)
        assert plan.plain and not plan.merged


def test_menu_keeps_first_item_when_mouse_is_outside():
    """開いた直後に先頭が選ばれたまま。メニューの外のマウスの知らせで外れない(Enter ですぐ実行)。"""
    import filer
    from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
    from PySide6.QtGui import QMouseEvent
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication
    from test_filer import _qapp
    _qapp()
    menu = filer._ChooserMenu()
    first = menu.addAction("&O:反対窓にコピー")
    menu.addAction("&R:別名")
    hits = []
    first.triggered.connect(lambda *a: hits.append(1))
    menu.popup(QPoint(50, 50))
    menu.setActiveAction(first)
    for x in range(8):
        pos = QPointF(-60 - x, -60)
        QApplication.sendEvent(menu, QMouseEvent(QEvent.MouseMove, pos, menu.mapToGlobal(pos),
                                                 Qt.NoButton, Qt.NoButton, Qt.NoModifier))
    assert menu.activeAction() is first
    QTest.keyClick(menu, Qt.Key_Return)
    assert hits == [1]
    menu.close()


def test_window_copy_merges_folder_and_opens_app():
    """窓から: 同名フォルダの複写で中のファイルごとに聞く。.app の Enter は中へ入らず開く。"""
    import filer
    import filer_shell_mac as sh
    from PySide6.QtWidgets import QApplication
    from test_filer import _make_tree, _qapp, _wait
    _qapp()
    with tempfile.TemporaryDirectory() as tmp:
        left, right = _make_tree(tmp)
        for side, text in ((left, "new"), (right, "old")):
            (side / "同名").mkdir()
            (side / "同名" / "x.txt").write_text(text)
        (right / "同名" / "keep.txt").write_text("keep")
        (left / "T.app" / "Contents").mkdir(parents=True)
        settings_path = Path(tmp, "settings.json")
        settings_path.write_text("{}", encoding="utf-8")
        w = filer.FilerWindow({"filer": {"left_path": str(left), "right_path": str(right)}},
                              str(settings_path))
        saved = sh.open_path
        opened, asked = [], []
        try:
            sh.open_path = opened.append
            w.show()
            w.start()
            _wait(w)
            w.ask_collision = lambda info, s, d: asked.append((info.where, d)) or ("F", None, False)
            w.left.set_cursor(w.left._row_of("同名"))
            w.cmd_copy_direct()
            for _ in range(200):
                QApplication.processEvents()
                time.sleep(0.01)
                if w._op_running is None and not w._op_queue:
                    break
            assert asked == [("同名/", str(right / "同名"))], asked
            assert (right / "同名" / "x.txt").read_text() == "new"
            assert (right / "同名" / "keep.txt").read_text() == "keep"
            _wait(w)
            w.left.set_cursor(w.left._row_of("T.app"))
            w.cmd_enter()
            assert opened == [str(left / "T.app")] and w.left.path == str(left), opened
        finally:
            sh.open_path = saved
            w.close()
            w.deleteLater()
            QApplication.processEvents()


def test_collision_window_turns_ime_off():
    """同名の確認窓の間だけ日本語入力を切り、取り消しでも元へ戻す。"""
    import types
    import filer
    import filer_collision
    import filer_shell_mac as sh
    from PySide6.QtWidgets import QDialog
    calls = []
    saved = sh.ime_off, sh.ime_restore, filer_collision.CollisionDialog
    try:
        sh.ime_off = lambda: calls.append("off")
        sh.ime_restore = lambda: calls.append("restore")
        for code, want in ((QDialog.Accepted, ("F", None, False)), (QDialog.Rejected, None)):
            filer_collision.CollisionDialog = lambda *a, code=code: types.SimpleNamespace(
                exec=lambda: calls.append("exec") or code, action="F", newname=None, apply_all=False)
            assert filer.FilerWindow.ask_collision(None, None, "", "") == want
        assert calls == ["off", "exec", "restore"] * 2, calls
    finally:
        sh.ime_off, sh.ime_restore, filer_collision.CollisionDialog = saved


def test_unsafe_transfers_change_nothing():
    """自分の中へ・ファイルとフォルダの置き換え・元が無い、は断って何も変えない。"""
    import filer_shell_mac as sh
    with tempfile.TemporaryDirectory() as tmp:
        a, b = Path(tmp, "a"), Path(tmp, "b")
        (b / "n").mkdir(parents=True)
        a.mkdir()
        (a / "n").write_text("1")
        force = sh.FOF_NOCONFIRMATION
        assert sh.copy_files([str(a / "n")], str(b), extra_flags=force)[0] != 0 and (b / "n").is_dir()
        assert sh.copy_files([str(a)], str(a), extra_flags=force)[0] != 0
        assert sh.move_files([str(a)], str(a), extra_flags=force)[0] != 0
        assert sh.move_files([str(a / "n")], str(a), extra_flags=force)[0] != 0
        assert sh.copy_files([str(a / "none")], str(b), extra_flags=force)[0] != 0
        assert (a / "n").read_text() == "1" and [p.name for p in a.iterdir()] == ["n"]
        # 大文字小文字だけの改名は通る
        assert sh.move_files_named([str(a / "n")], [str(a / "N")])[0] == 0
        assert [p.name for p in a.iterdir()] == ["N"]


def test_attributes_and_nfd_names():
    import stat
    import unicodedata
    import filer_core as core
    import filer_shell_mac as sh
    with tempfile.TemporaryDirectory() as tmp:
        nfd = unicodedata.normalize("NFD", "がぎぐ.txt")
        Path(tmp, nfd).write_text("x")
        Path(tmp, ".dot").write_text("x")
        path = Path(tmp, "a.txt")
        path.write_text("x")
        flags = core.ATTR_FLAGS
        sh.set_attributes(str(path), flags["hidden"] | flags["readonly"])
        entries = core.read_folder(tmp)[1]
        by = {e.name: e for e in entries}
        assert core.attr_letters(by["a.txt"]) == "RH" and by[".dot"].hidden
        sh.set_attributes(str(path), 0)
        assert not sh.current_attributes(str(path)) & stat.FILE_ATTRIBUTE_HIDDEN
        # 打った字(1文字の形)で、濁点の分かれた名前が見つかる
        name = next(e.name for e in entries if e.name.endswith("ぐ.txt") or e.name == nfd)
        assert core.build_name_matcher("がぎ*", "exact")(name)
        assert core.live_filter_entries(entries, core.parse_live_filter("ぎぐ"))


def test_zip_names_from_finder_and_windows():
    """Finder の ZIP(印の無い UTF-8)と、日本の Windows の ZIP(Shift_JIS)の両方が読める。"""
    import subprocess
    import zipfile
    import filer_archive
    with tempfile.TemporaryDirectory() as tmp:
        src = Path(tmp, "資料")
        src.mkdir()
        (src / "がぎぐ.txt").write_text("x", encoding="utf-8")
        mac = str(Path(tmp, "mac.zip"))
        subprocess.run(["/usr/bin/ditto", "-c", "-k", "--keepParent", str(src), mac], check=True)
        assert "資料/がぎぐ.txt" in filer_archive.get_index(mac).members
        win = str(Path(tmp, "win.zip"))
        with zipfile.ZipFile(win, "w") as z:
            z.writestr("ABCDEFGH.txt", "x")
        data = Path(win).read_bytes().replace(b"ABCDEFGH", "表資料能".encode("cp932"))
        Path(win).write_bytes(data)
        index = filer_archive.get_index(win)
        assert list(index.members) == ["表資料能.txt"], list(index.members)
        out = Path(tmp, "out")
        out.mkdir()
        for archive, inner in ((mac, "資料"), (win, "表資料能.txt")):
            index = filer_archive.get_index(archive)
            filer_archive.extract(index, filer_archive.plan_extract(index, "", [inner]), str(out))
        assert (out / "資料" / "がぎぐ.txt").read_text() == "x" and (out / "表資料能.txt").exists()


def test_menus_and_apps_on_mac():
    import filer_extmenu as m
    import filer_shell_mac as sh
    app = sh.find_app("TextEdit")
    assert app and sh.is_app(app) and sh.app_display_name(app)
    assert m.os_argv([app, "/x/y.txt"]) == ["/usr/bin/open", "-a", app, "/x/y.txt"]
    shared, _local = m.find_menus("folder", m.MENU_DIR, tempfile.gettempdir())
    assert not any("explorer" in (l.command or "").lower() for l in shared + m.common_items())
    line = next(l for l in m.common_items() if l.label == "Finder で表示")
    argv, _cwd = m.build_external(line, {"targets": ["/x/a b.txt"], "P": "/x"}, m.Resolver())
    assert argv == ["/usr/bin/open", "-R", "/x/a b.txt"], argv
    assert sh.assoc_apps("txt") and sh.assoc_app_name("a.txt")


def test_launcher_accepts_mac_paths():
    import command_launcher
    import launcher
    with tempfile.TemporaryDirectory() as tmp:
        tmp = os.path.realpath(tmp)
        Path(tmp, "Sub").mkdir()
        assert launcher.resolve_typed_path(tmp), tmp
        assert launcher.resolve_typed_path("~/")[0] == os.path.expanduser("~")
        assert launcher.tab_text("x", (launcher.KIND_JUMP, tmp)) == tmp + "/"
        assert "Sub" in str(launcher.list_subfolders(tmp))
    assert command_launcher._mac_argv("/Applications/X.app --new") == [
        "/usr/bin/open", "-a", "/Applications/X.app", "--args", "--new"]
    assert command_launcher._mac_argv("/bin/echo 'a b'") == ["/bin/echo", "a b"]


def test_eddy_save_keeps_mac_attributes():
    """EDDy の保存で、Finder のタグ・隠し・作成日時・文字コードが残る。"""
    import subprocess
    from editor import document
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp, "あ.txt")
        path.write_bytes("日本語\r\n".encode("cp932"))
        subprocess.run(["/usr/bin/xattr", "-w", "com.test", "v", str(path)], check=True)
        subprocess.run(["/usr/bin/SetFile", "-d", "01/02/2020 03:04:05", str(path)], check=False)
        os.chflags(path, 0x8000)
        born = path.stat().st_birthtime
        document._atomic_write(str(path), "漢字\r\n".encode("cp932"))
        after = path.stat()
        assert path.read_bytes() == "漢字\r\n".encode("cp932")
        assert after.st_flags & 0x8000 and abs(after.st_birthtime - born) < 1
        value = subprocess.run(["/usr/bin/xattr", "-p", "com.test", str(path)],
                               capture_output=True, text=True).stdout.strip()
        assert value == "v", value


def main() -> int:
    if not IS_MAC:
        print("（Mac 専用のテストです。Windows では何もしません）")
        return 0
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_") and callable(f)]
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
