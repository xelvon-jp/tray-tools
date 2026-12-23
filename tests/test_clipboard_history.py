# tests/test_clipboard_history.py
# クリップボード履歴・FIFO 貼り付けのテスト。
#   - 純ロジック: 重複・上限・ピン留め・検索・除外形式・FIFO の状態遷移・自己変更の無視・保存/復元・設定
#   - SendInput をモックした貼り付け送出 / Ctrl+V フックの注入フラグ(偽の keyboard モジュール)
#   - Qt(offscreen): 偽のクリップボードを使った司令塔の流れ、履歴窓とチップの描画(PNG に落とす)
# 実際のキー入力は送らない。本物のクリップボードにも触れない(偽物を渡す)。
#
#   & "$env:USERPROFILE\.venvs\tray-tools\Scripts\python.exe" tests\test_clipboard_history.py
import os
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

import clipboard_history as ch  # noqa: E402

PNG_DIR = Path(os.environ.get("CLIP_TEST_PNG_DIR", tempfile.gettempdir())) / "clipboard_history_png"

passed = 0
failed = []


def check(name, cond, detail=""):
    global passed
    if cond:
        passed += 1
    else:
        failed.append(name)
        print(f"FAIL: {name} {detail}")


def text(s, **kw):
    return ch.Entry(kind=ch.KIND_TEXT, text=s, **kw)


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        self.t += 1.0
        return self.t


# ---------------------------------------------------------------
# 履歴: 重複・上限・ピン留め・検索
# ---------------------------------------------------------------
def test_history():
    h = ch.ClipboardHistory(limit=3, clock=Clock())
    a = h.add(text("a"))
    b = h.add(text("b"))
    check("新しい順", [e.text for e in h.entries()] == ["b", "a"])
    again = h.add(text("a", html="<b>a</b>"))
    check("重複は同じ項目を先頭へ", again is a and [e.text for e in h.entries()] == ["a", "b"] and len(h) == 2)
    check("重複で書式の原形が付く", a.html == "<b>a</b>")
    h.add(text("a"))
    check("html は空の再取り込みで消えない", a.html == "<b>a</b>")
    check("空白だけは取り込まない", h.add(text("   \n")) is None and len(h) == 2)

    # 上限
    h.add(text("c"))
    h.add(text("d"))
    check("上限を超えたら古いものから", [e.text for e in h.entries()] == ["d", "c", "a"] and len(h) == 3,
          str([e.text for e in h.entries()]))

    # ピン留め: 上に固定・上限で押し出されない・全消去の対象外
    old = h.entries()[-1]
    check("ピン留めできる", h.set_pinned(old.id, True))
    for s in "efgh":
        h.add(text(s))
    ordered = [e.text for e in h.entries()]
    check("ピン留めは先頭に固定され押し出されない", ordered[0] == "a" and "a" in ordered, str(ordered))
    check("ピン留め以外は limit 件", len([e for e in h.entries() if not e.pinned]) == 3)
    check("toggle", h.toggle_pinned(old.id) is False and h.toggle_pinned(old.id) is True)
    removed = h.clear(keep_pinned=True)
    check("全消去はピン留めを残す", [e.text for e in h.entries()] == ["a"] and removed == 3)
    check("ピン留めも消す全消去", h.clear(keep_pinned=False) == 1 and len(h) == 0)

    # 1件の削除 / touch / get
    h = ch.ClipboardHistory(clock=Clock())
    x = h.add(text("x"))
    y = h.add(text("y"))
    h.touch(x.id)
    check("touch で先頭へ", h.entries()[0] is x)
    check("delete", h.delete(y.id) and not h.delete(y.id) and h.get(y.id) is None)

    # サイズ上限
    h = ch.ClipboardHistory(max_text_bytes=10, max_image_bytes=100, max_total_image_bytes=250, clock=Clock())
    check("テキストの大きさ上限", h.add(text("a" * 11)) is None and h.add(text("a" * 10)) is not None)
    check("全角はバイト数で数える", h.add(text("あ" * 4)) is None)  # 12 bytes
    img = lambda n, seed: ch.Entry(kind=ch.KIND_IMAGE, image=bytes([seed]) * n, width=1, height=1)
    check("画像1件の上限", h.add(img(101, 1)) is None)
    i1 = h.add(img(100, 1))
    i2 = h.add(img(100, 2))
    h.add(img(100, 3))
    check("画像の合計上限で古い画像から落ちる", h.get(i1.id) is None and h.get(i2.id) is not None,
          str([(e.kind, e.id) for e in h.entries()]))
    check("画像の重複は先頭へ", h.add(img(100, 3)) is not None and len(h) == 3)

    # 重複した html の肥大化は落とす
    h = ch.ClipboardHistory(clock=Clock())
    big = h.add(text("t", html="x" * (ch.DEFAULT_MAX_HTML_BYTES + 1)))
    check("巨大な html は捨てて本文だけ残す", big is not None and big.html == "")


def test_search():
    h = ch.ClipboardHistory(clock=Clock())
    h.add(text("Hello World"))
    h.add(text("ＡＢＣ　テスト"))
    h.add(text("あいう"))
    h.add(ch.Entry(kind=ch.KIND_IMAGE, image=b"x", width=640, height=480))

    def q(s):
        return [e.text or e.kind for e in h.entries(s)]
    check("大文字小文字を区別しない", q("hello") == ["Hello World"])
    check("全角半角を区別しない", q("abc") == ["ＡＢＣ　テスト"])
    check("空白区切りは AND", q("world hello") == ["Hello World"] and q("hello テスト") == [])
    check("日本語", q("いう") == ["あいう"])
    check("画像は「画像」で当たる", q("画像") == ["image"] and q("640x480") == ["image"])
    check("空の検索は全件", len(h.entries("")) == 4 and len(h.entries("   ")) == 4)
    check("検索はピン留めを先頭のまま保つ",
          (h.set_pinned(h.entries()[-1].id, True), h.entries()[0].pinned)[1])


def test_labels():
    check("先頭行", ch.first_line("\n\n  hello   world \nsecond") == "hello world")
    check("長い文は省略", ch.first_line("x" * 100, 10) == "x" * 9 + "…")
    check("空", ch.first_line("  \n ") == "")
    check("丸数字", ch.circled(1) == "①" and ch.circled(20) == "⑳" and ch.circled(21) == "(21)")
    e = ch.Entry(kind=ch.KIND_IMAGE, image=b"x", width=3, height=2)
    check("画像の表記", e.title() == "画像 3×2" and e.meta() == "画像 3×2")
    check("文字数の表記", text("あいう").meta() == "3文字" and text("a", html="<p>a</p>").meta() == "1文字 書式")


# ---------------------------------------------------------------
# 「履歴に含めない」指定
# ---------------------------------------------------------------
def test_exclusion():
    def make(present):
        def has(name):
            return name in present

        def read(name):
            return present.get(name)
        return has, read

    check("印なしは取り込む", ch.is_excluded(*make({})) is False)
    check("Exclude…は存在だけで除外",
          ch.is_excluded(*make({ch.FORMAT_EXCLUDE_MONITOR: b""})) is True)
    check("Exclude…は値が 0 でも除外",
          ch.is_excluded(*make({ch.FORMAT_EXCLUDE_MONITOR: b"\x00\x00\x00\x00"})) is True)
    check("CanIncludeInClipboardHistory=0 は除外",
          ch.is_excluded(*make({ch.FORMAT_CAN_INCLUDE_HISTORY: b"\x00\x00\x00\x00"})) is True)
    check("CanIncludeInClipboardHistory=1 は取り込む",
          ch.is_excluded(*make({ch.FORMAT_CAN_INCLUDE_HISTORY: b"\x01\x00\x00\x00"})) is False)
    check("CanUploadToCloudClipboard=0 は除外",
          ch.is_excluded(*make({ch.FORMAT_CAN_UPLOAD_CLOUD: b"\x00\x00\x00\x00"})) is True)
    check("CanUploadToCloudClipboard=1 は取り込む",
          ch.is_excluded(*make({ch.FORMAT_CAN_UPLOAD_CLOUD: b"\x01\x00\x00\x00"})) is False)
    check("印があるのに値が読めなければ除外(安全側)",
          ch.is_excluded(*make({ch.FORMAT_CAN_INCLUDE_HISTORY: b""})) is True)

    def boom(_name):
        raise RuntimeError("x")
    check("判定中の例外は除外(安全側)", ch.is_excluded(boom, boom) is True)


# ---------------------------------------------------------------
# 自分の変更の印
# ---------------------------------------------------------------
def test_guard():
    seq = [10]
    now = [0.0]
    g = ch.SelfChangeGuard(lambda: seq[0], clock=lambda: now[0])
    check("印を付ける前は自分ではない", g.is_self("t:x") is False)
    g.mark("t:x")
    check("番号が同じ間は自分の変更", g.is_self("t:other") is True)
    seq[0] = 11
    check("番号が進んだ別内容は外部のコピー", g.is_self("t:other") is False)
    check("番号が進んでも猶予内の同じ内容は自分", g.is_self("t:x") is True)
    now[0] = 5.0
    check("猶予を過ぎた同じ内容は外部のコピー", g.is_self("t:x") is False)

    def bad():
        raise OSError
    g2 = ch.SelfChangeGuard(bad)
    g2.mark("t:y")
    check("番号が取れなくても落ちない", g2.is_self("t:y") is True and g2.is_self("t:z") is False)


# ---------------------------------------------------------------
# FIFO の状態遷移
# ---------------------------------------------------------------
def test_fifo():
    t = [0.0]
    q = ch.FifoQueue(clock=lambda: t[0])
    check("開始前は積まれない", q.push(text("a")) is None and q.total == 0)
    q.start()
    check("空のキューから始まる", q.active and q.total == 0 and q.current() is None and not q.done)
    check("空の状態表示", "空" in q.status_text())
    t[0] = 1.0
    check("積む", q.push(text("one")) == 0 and q.push(text("two")) == 1 and q.push(text("three")) == 2)
    check("先頭が次", q.current().text == "one" and q.pasted == 0 and q.has_next())
    check("状態表示", q.status_text() == "FIFO　0/3 貼付け済　次は ①「one」", q.status_text())
    check("貼る→進む", q.mark_pasted() and q.current().text == "two" and q.pasted == 1)
    check("状態表示2", "1/3" in q.status_text() and "②" in q.status_text())
    # 同一内容が一瞬で2回届いたら1回に畳む / 時間が空けば積む
    t[0] = 2.0
    q.push(text("four"))
    check("一瞬の二重通知は畳む", q.push(text("four")) is None and q.total == 4)
    t[0] = 5.0
    check("時間が空けば同じ内容も積む", q.push(text("four")) == 4 and q.total == 5)
    # スキップ
    check("スキップ", q.skip() and q.current().text == "three" and q.pasted == 2)
    # 巻き戻し
    q.rewind()
    check("巻き戻しで先頭へ(積んだものは残る)", q.pos == 0 and q.total == 5 and q.current().text == "one")
    # 全部貼る
    for _ in range(5):
        check("貼れる", q.mark_pasted())
    check("全部貼ったら done", q.done and q.finished and q.current() is None and not q.has_next())
    check("貼るものが無いと進まない", q.mark_pasted() is False and q.skip() is False)
    check("全部貼付け済の表示", "全部貼付け済" in q.status_text())
    t[0] = 9.0
    q.push(text("six"))
    check("貼り終えた後に積めば続きがある", q.current().text == "six" and not q.finished)
    q.mark_pasted()
    # リセット
    q.reset()
    check("リセットは空にして FIFO は続ける", q.active and q.total == 0 and q.pos == 0)
    q.stop()
    check("停止", not q.active and q.total == 0 and q.current() is None)
    q.start()
    check("再開は空から", q.total == 0)
    # 積んだ項目はコピー(元の項目を変えても影響しない)
    src = text("src", pinned=True)
    t[0] = 20.0
    q.push(src)
    src.text = "changed"
    check("積んだ項目は独立したコピー", q.items[0].text == "src" and q.items[0].pinned is False)


# ---------------------------------------------------------------
# 保存 / 復元 / 設定
# ---------------------------------------------------------------
def test_store_and_config():
    with tempfile.TemporaryDirectory() as d:
        path = Path(d) / "sub" / "clipboard_history.json"
        h = ch.ClipboardHistory(clock=Clock())
        h.add(text("一", html="<p>一</p>"))
        b = h.add(text("二"))
        h.add(text("三"))
        h.add(ch.Entry(kind=ch.KIND_IMAGE, image=b"png", width=1, height=1))
        h.set_pinned(b.id, True)
        check("保存できる", ch.save_history(h, path) and path.exists())
        raw = path.read_text(encoding="utf-8")
        check("画像と書式は保存しない(テキストのみ)", "png" not in raw and "<p>" not in raw and "三" in raw)
        h2 = ch.ClipboardHistory(clock=Clock())
        check("復元件数", ch.load_history(h2, path) == 3)
        check("復元後も並びとピン留めが戻る",
              [e.text for e in h2.entries()] == ["二", "三", "一"] and h2.entries()[0].pinned,
              str([(e.text, e.pinned) for e in h2.entries()]))
        check("保存ファイルは存在しない場所でも作れる(親フォルダを作る)", path.parent.is_dir())
        path.write_text("{壊れた", encoding="utf-8")
        check("壊れたファイルは 0 件で落ちない", ch.load_history(ch.ClipboardHistory(), path) == 0)
        path.write_text('{"items": [1, {"text": 5}, {"text": "ok"}]}', encoding="utf-8")
        h3 = ch.ClipboardHistory()
        check("壊れた要素は飛ばす", ch.load_history(h3, path) == 1 and h3.entries()[0].text == "ok")
        check("無いファイルは 0 件", ch.load_history(ch.ClipboardHistory(), Path(d) / "none.json") == 0)
        check("保存ファイルを消せる", ch.remove_store(path) and not path.exists() and ch.remove_store(path) is False)

    old = os.environ.get("LOCALAPPDATA")
    os.environ["LOCALAPPDATA"] = r"C:\Fake\Local"
    try:
        p = str(ch.default_store_path())
        check("保存先は LOCALAPPDATA\\traytools 配下", p == str(Path(r"C:\Fake\Local") / "traytools" / "clipboard_history.json"), p)
    finally:
        if old is None:
            os.environ.pop("LOCALAPPDATA", None)
        else:
            os.environ["LOCALAPPDATA"] = old
    repo = Path(__file__).resolve().parent.parent
    check("保存先はリポジトリの外", repo not in ch.default_store_path().parents)

    # 設定
    c = ch.load_config({})
    check("既定値", c["enabled"] is True and c["limit"] == 200 and c["autosave"] is False
          and c["paste_on_pick"] is True and c["fifo_auto_finish"] is True and c["theme"] == "auto"
          and c["max_text_bytes"] == 1024 * 1024)
    c = ch.load_config({"clipboard_history": {"limit": "50", "autosave": True, "theme": "light",
                                                "max_text_kb": 2, "paste_on_pick": False}})
    check("設定の読み取り", c["limit"] == 50 and c["autosave"] is True and c["theme"] == "light"
          and c["max_text_bytes"] == 2048 and c["paste_on_pick"] is False)
    c = ch.load_config({"clipboard_history": {"limit": 0, "autosave": "yes", "theme": "pink",
                                                "enabled": 1, "max_image_mb": -3}})
    check("不正な値は既定に戻る", c["limit"] == 200 and c["autosave"] is False and c["theme"] == "auto"
          and c["enabled"] is True and c["max_image_bytes"] == 8 * 1024 * 1024)
    check("bool は件数と見なさない", ch.load_config({"clipboard_history": {"limit": True}})["limit"] == 200)
    check("節が辞書でなくても落ちない", ch.load_config({"clipboard_history": "x"})["limit"] == 200
          and ch.load_config(None)["limit"] == 200)

    import settings
    d = settings.DEFAULT_SETTINGS
    check("settings の既定に節とホットキーがある",
          "clipboard_history" in d and d["hotkeys"]["clipboard_history"] == "ctrl+alt+x"
          and d["hotkeys"]["clipboard_fifo"] == "ctrl+alt+shift+f")
    check("既定の設定が検証を通る", ch.load_config(d) == ch.load_config({}))
    used = [v for v in d["hotkeys"].values() if v]
    check("ホットキーの既定が重複しない", len(used) == len(set(used)), str(used))


# ---------------------------------------------------------------
# 貼り付けの送出(SendInput をモック)
# ---------------------------------------------------------------
def test_send():
    import clipboard_fifo as cf
    import safe_input as si

    calls = []

    def ok_send(array, n):
        calls.append([(array[i].ki.wVk, bool(array[i].ki.dwFlags & si.KEYEVENTF_KEYUP)) for i in range(n)])
        return n

    check("Ctrl 押下中は V の押し/離しだけを送る(Ctrl には触れない)",
          cf.send_ctrl_v(ok_send, ctrl_held=True) is True
          and calls[-1] == [(0x56, False), (0x56, True)], str(calls))
    check("Ctrl を離していたら Ctrl+V を揃えて送る", cf.send_ctrl_v(ok_send, ctrl_held=False) is True
          and calls[-1] == [(0x11, False), (0x56, False), (0x56, True), (0x11, True)], str(calls))

    check("SendInput が 0 を返したら失敗", cf.send_ctrl_v(lambda a, n: 0, ctrl_held=True) is False)
    calls.clear()

    def partial(array, n):
        calls.append(n)
        return 1 if len(calls) == 1 else n
    check("途中までしか入らなければ失敗+後始末", cf.send_ctrl_v(partial, ctrl_held=False) is False
          and len(calls) == 2, str(calls))

    def boom(array, n):
        raise OSError("x")
    check("例外でも落ちず失敗を返す", cf.send_ctrl_v(boom, ctrl_held=True) is False)


# ---------------------------------------------------------------
# Ctrl+V フック(偽の keyboard)
# ---------------------------------------------------------------
class FakeKeyboard:
    def __init__(self):
        self.hotkeys = {}
        self.adds = 0
        self.removed = 0
        self.fail = False

    def add_hotkey(self, combo, cb, suppress=False):
        if self.fail:
            raise RuntimeError("fail")
        self.adds += 1
        self.hotkeys[combo] = (cb, suppress)

        def remove():
            self.removed += 1
            self.hotkeys.pop(combo, None)
        return remove

    def unhook_all(self):
        self.hotkeys.clear()


def test_hook(app):
    import clipboard_fifo as cf
    from PySide6.QtCore import Qt

    class Ev:
        def __init__(self, t):
            self.event_type = t

    DOWN, UP = Ev("down"), Ev("up")

    class FakeKb(FakeKeyboard):
        def hook_key(self, key, cb, suppress=False):
            self.adds += 1
            self.hotkeys[key] = (cb, suppress)

            def remove():
                self.removed += 1
                self.hotkeys.pop(key, None)
            return remove

    kb = FakeKb()
    t = [100.0]
    state = {"can": True, "mods": (True, False, False, False)}
    hook = cf.FifoPasteHook(lambda: state["can"], keyboard_module=kb, clock=lambda: t[0],
                            mods=lambda: state["mods"])
    requested = []
    hook.paste_requested.connect(lambda: requested.append(1), Qt.DirectConnection)

    check("FIFO オフの間はフックを登録しない", kb.adds == 0 and not kb.hotkeys and not hook.installed)
    check("install で V だけを suppress 付きで登録(ctrl+v のホットキーは使わない)",
          hook.install() and kb.hotkeys["v"][1] is True and list(kb.hotkeys) == ["v"] and hook.installed)
    check("二重に install しても登録は1つ", hook.install() and kb.adds == 1)
    h = kb.hotkeys["v"][0]

    def press(mods=(True, False, False, False), can=True):
        state["mods"] = mods
        state["can"] = can
        return h(DOWN)

    check("Ctrl+V の down は止めて知らせる", press() is False and requested == [1])
    check("オートリピートの down は止め、二重に進めない", h(DOWN) is False and h(DOWN) is False and requested == [1])
    check("止めた down の up も止める", h(UP) is False)
    check("up の後に押し直しても、処理中は捨てる(二重に進めない)", h(DOWN) is False and requested == [1])
    h(UP)
    hook.begin_injection()
    check("送り直した V の down は1回だけ通す", h(DOWN) is True and requested == [1])
    check("送り直した V の up も通す", h(UP) is True)
    check("注入の印は使い切り(処理中の次の Ctrl+V は止める)", h(DOWN) is False)
    h(UP)
    hook.finish()
    check("処理が終われば次の Ctrl+V をまた止める", press() is False and len(requested) == 2)
    h(UP)
    hook.finish()
    # 通すもの
    check("Ctrl 無しの V は通す", press((False, False, False, False)) is True and h(UP) is True)
    check("Ctrl+Shift+V は通す", press((True, True, False, False)) is True and h(UP) is True)
    check("Ctrl+Alt+V は通す", press((True, False, True, False)) is True and h(UP) is True)
    check("Ctrl+Win+V は通す", press((True, False, False, True)) is True and h(UP) is True)
    check("貼るものが無ければ通常の Ctrl+V を通す", press(can=False) is True and h(UP) is True)
    check("通したものでは知らせない", len(requested) == 2)
    # 注入を取り消したら本物の V を通さない
    check("貼るものがあれば止める", press() is False)
    h(UP)
    hook.finish()
    hook.begin_injection()
    hook.cancel_injection()
    check("注入を取り消したら本物の Ctrl+V は止める(通さない)", press() is False)
    h(UP)
    hook.finish()
    # 返事が無いまま長すぎたら横取りを解く
    check("止めている", press() is False)
    t[0] += cf.BUSY_TIMEOUT + 0.1
    h(UP)
    check("メインスレッドの返事が無くても V が永久に死なない", press(can=False) is True)
    h(UP)
    hook.finish()
    hook.begin_injection()
    t[0] += cf.INJECT_TIMEOUT + 0.1
    check("古い注入フラグは捨てる(本物の Ctrl+V として扱う)", press() is False)
    h(UP)
    hook.finish()

    # up を取り逃がしても V が効かなくならない
    t[0] += 1
    press()
    t[0] += cf.BUSY_TIMEOUT + 0.5  # up が来ないまま
    hook.finish()
    check("up を取り逃がした後も、期限後は通常の V を通す", press((False, False, False, False)) is True)

    # 例外は飲み込んで「通す」
    def can_raise():
        raise ValueError
    h2 = cf.FifoPasteHook(can_raise, keyboard_module=FakeKb(), clock=lambda: t[0],
                          mods=lambda: (True, False, False, False))
    h2.install()
    check("handler の例外は通す側に倒す", h2._handler(DOWN) is True)
    h3 = cf.FifoPasteHook(lambda: True, keyboard_module=FakeKb(), clock=lambda: t[0], mods=lambda: 1 / 0)
    check("修飾キーを読めなければ通す", h3._handler(DOWN) is True)

    # 張り直し(unhook_all)で消えたら復旧する
    kb.unhook_all()
    check("unhook_all で消える", "v" not in kb.hotkeys)
    hook.on_rebind()
    check("on_rebind で復旧", "v" in kb.hotkeys and kb.adds == 2)
    hook.uninstall()
    check("uninstall で外れて、以後触らない", "v" not in kb.hotkeys and not hook.installed)
    hook.on_rebind()
    check("オフなら張り直しでも登録しない", "v" not in kb.hotkeys)
    kb.fail = True
    kb.hook_key = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("fail"))
    check("登録失敗は False", hook.install() is False)


# ---------------------------------------------------------------
# 司令塔(偽のクリップボード)
# ---------------------------------------------------------------
def make_fakes():
    from PySide6.QtCore import QMimeData, QObject, Signal

    class FakeClipboard(QObject):
        dataChanged = Signal()

        def __init__(self):
            super().__init__()
            self._mime = QMimeData()
            self.image_value = None

        def mimeData(self):
            return self._mime

        def setMimeData(self, mime):
            self._mime = mime

        def image(self):
            from PySide6.QtGui import QImage
            return self.image_value or QImage()

        def copy(self, mime):
            """外部アプリがコピーしたことにする。"""
            self._mime = mime
            self.dataChanged.emit()

    class FakeHook(QObject):
        paste_requested = Signal()

        def __init__(self, can_paste):
            super().__init__()
            self.can_paste = can_paste
            self.installed = False
            self.log = []

        def install(self):
            self.installed = True
            self.log.append("install")
            return True

        def uninstall(self):
            self.installed = False
            self.log.append("uninstall")

        def on_rebind(self):
            pass

        def begin_injection(self):
            self.log.append("begin")

        def cancel_injection(self):
            self.log.append("cancel")

        def finish(self):
            self.log.append("finish")
    return FakeClipboard, FakeHook


def text_mime(s, html=None, extra=None):
    from PySide6.QtCore import QMimeData
    m = QMimeData()
    m.setText(s)
    if html:
        m.setHtml(html)
    for name, data in (extra or {}).items():
        m.setData(f'application/x-qt-windows-mime;value="{name}"', data)
    return m


def process_events(app, ms=120):
    import time
    end = time.time() + ms / 1000
    while time.time() < end:
        app.processEvents()
        time.sleep(0.005)


def make_controller(app, settings=None, **kw):
    import clipboard_capture as cc
    FakeClipboard, FakeHook = make_fakes()
    clip = FakeClipboard()
    seq = [1]
    sends = []
    notes = []

    def send(array, n):
        sends.append(n)
        return n if not kw.get("send_fail") else 0
    ctrl = cc.ClipboardHistoryController(
        settings or {}, None, lambda t, m: notes.append((t, m)), clipboard=clip,
        send=send, foreground=kw.get("foreground", lambda: 4242), own_pid=1,
        store_path=kw.get("store_path"), hook=None, register_rebind=False)
    ctrl.hook.uninstall()
    ctrl.hook.paste_requested.disconnect()
    ctrl.hook = FakeHook(ctrl.fifo.has_next)
    ctrl.hook.paste_requested.connect(ctrl._on_fifo_paste_requested)
    ctrl._win_available = lambda name: False
    ctrl.guard = ch.SelfChangeGuard(lambda: seq[0])
    return ctrl, clip, seq, sends, notes


def test_controller(app):
    import clipboard_capture as cc
    ctrl, clip, seq, sends, notes = make_controller(app)

    # 取り込み(40ms の束ね)
    seq[0] += 1
    clip.copy(text_mime("hello", html="<b>hello</b>"))
    process_events(app)
    check("コピーが履歴に入る", [e.text for e in ctrl.history.entries()] == ["hello"])
    check("書式つきの原形も持つ", "<b>hello</b>" in ctrl.history.entries()[0].html or "hello" in ctrl.history.entries()[0].html)
    seq[0] += 1
    clip.copy(text_mime("hello"))
    process_events(app)
    check("同じ内容は重複しない", len(ctrl.history) == 1)

    # 履歴に含めない指定
    for name, value in ((ch.FORMAT_EXCLUDE_MONITOR, b"\x01\x00\x00\x00"),
                        (ch.FORMAT_CAN_INCLUDE_HISTORY, b"\x00\x00\x00\x00"),
                        (ch.FORMAT_CAN_UPLOAD_CLOUD, b"\x00\x00\x00\x00")):
        seq[0] += 1
        clip.copy(text_mime("secret-" + name, extra={name: value}))
        process_events(app)
    check("除外指定の付いた内容は履歴に入らない", [e.text for e in ctrl.history.entries()] == ["hello"],
          str([e.text for e in ctrl.history.entries()]))
    seq[0] += 1
    clip.copy(text_mime("allowed", extra={ch.FORMAT_CAN_INCLUDE_HISTORY: b"\x01\x00\x00\x00"}))
    process_events(app)
    check("許可の値(1)なら入る", ctrl.history.entries()[0].text == "allowed")
    seq[0] += 1
    clip.copy(text_mime("won-by-win32"))
    ctrl._win_available = lambda name: name == ch.FORMAT_EXCLUDE_MONITOR
    process_events(app)
    check("Win32 側で除外形式が見えたときも入らない", ctrl.history.entries()[0].text == "allowed")
    ctrl._win_available = lambda name: False

    # 自己変更の無視
    entry = ctrl.history.entries()[-1]  # hello
    n = len(ctrl.history)
    check("取り出しで載る", ctrl.apply_entry(entry) and clip.mimeData().text() == "hello")
    clip.dataChanged.emit()
    process_events(app)
    check("自分が載せた変更は取り込まない(件数も並びも変わらない)",
          len(ctrl.history) == n and ctrl.history.entries()[0].text == "allowed")

    # 画像
    from PySide6.QtGui import QColor, QImage
    from PySide6.QtCore import QMimeData
    img = QImage(64, 48, QImage.Format_RGB32)
    img.fill(QColor("#3b82f6"))
    seq[0] += 1
    m = QMimeData()
    m.setImageData(img)
    clip.image_value = img
    clip.copy(m)
    process_events(app)
    top = ctrl.history.entries()[0]
    check("画像が取り込まれサムネが付く", top.kind == ch.KIND_IMAGE and top.width == 64 and top.height == 48
          and top.thumb and top.image.startswith(b"\x89PNG"))
    check("画像を載せ直せる", ctrl.apply_entry(top))
    clip.image_value = None

    # 無効(enabled=false)
    c2, clip2, seq2, *_ = make_controller(app, {"clipboard_history": {"enabled": False}})
    clip2.copy(text_mime("x"))
    process_events(app)
    check("enabled=false なら取り込まない", len(c2.history) == 0)


def test_fifo_flow(app):
    ctrl, clip, seq, sends, notes = make_controller(app)

    def copy(s):
        seq[0] += 1
        clip.copy(text_mime(s))
        process_events(app, 80)

    copy("before")  # FIFO 前のコピーはキューに入らない
    check("FIFO オフ: フックなし", ctrl.hook.log == [] and not ctrl.fifo_active)
    ctrl.start_fifo()
    check("開始はフック登録・空のキュー", ctrl.hook.installed and ctrl.fifo.active and ctrl.fifo.total == 0
          and ctrl.chip is not None and "空" in ctrl.chip.text())
    copy("one")
    copy("two")
    copy("three")
    check("コピーが ①②③ と積まれる", [e.text for e in ctrl.fifo.items] == ["one", "two", "three"])
    check("FIFO 中のコピーは通常の履歴にも残る", [e.text for e in ctrl.history.entries()][:3] == ["three", "two", "one"])
    check("状態表示が更新される", "0/3" in ctrl.chip.text() and "①" in ctrl.chip.text(), ctrl.chip.text())

    # Ctrl+V → 次を載せて Ctrl+V を送り直す
    ctrl._on_fifo_paste_requested()
    check("1回目: 先頭を載せて Ctrl+V を1回送る", clip.mimeData().text() == "one" and len(sends) == 1, str(sends))
    check("貼ったら進む", ctrl.fifo.pasted == 1 and ctrl.fifo.current().text == "two")
    check("注入の印を立ててから送り、最後に終了を知らせる", ctrl.hook.log[-2:] == ["begin", "finish"], str(ctrl.hook.log))
    clip.dataChanged.emit()
    process_events(app, 80)
    check("載せ替えは FIFO にも履歴にも再取り込みされない", ctrl.fifo.total == 3 and len(ctrl.history) == 4,
          f"{ctrl.fifo.total} {len(ctrl.history)}")

    # 送れなかったら進めない
    ctrl._send = lambda a, n: 0
    ctrl._on_fifo_paste_requested()
    check("送信に失敗したら進めない(1つ飛ばさない)", ctrl.fifo.pasted == 1 and "cancel" in ctrl.hook.log
          and notes and "送れません" in notes[-1][1], str(notes))
    ctrl._send = lambda a, n: n

    # 巻き戻し / スキップ / リセット
    ctrl.fifo_rewind()
    check("巻き戻し", ctrl.fifo.pasted == 0 and "①" in ctrl.chip.text())
    ctrl.fifo_skip()
    check("1つ飛ばす", ctrl.fifo.pasted == 1)
    ctrl.fifo_reset()
    check("リセット(空・FIFO は続行)", ctrl.fifo.total == 0 and ctrl.fifo_active and ctrl.hook.installed)
    copy("alpha")
    copy("beta")
    ctrl._on_fifo_paste_requested()
    ctrl._on_fifo_paste_requested()
    check("全部貼ると自動で終わる(フックを外す)", not ctrl.fifo_active and not ctrl.hook.installed
          and ctrl.hook.log.count("uninstall") >= 1)
    check("完了の表示が出る", "全部貼付け済" in ctrl.chip.text() and "完了" in ctrl.chip.text(), ctrl.chip.text())
    ctrl.chip.hide_chip()

    # auto finish 無効
    c2, clip2, seq2, sends2, notes2 = make_controller(app, {"clipboard_history": {"fifo_auto_finish": False}})
    c2.start_fifo()
    seq2[0] += 1
    clip2.copy(text_mime("solo"))
    process_events(app, 80)
    c2._on_fifo_paste_requested()
    check("fifo_auto_finish=false なら残る(貼るものが無いので Ctrl+V は通常動作)",
          c2.fifo_active and c2.fifo.done and not c2.hook.can_paste())
    c2.stop_fifo()
    check("停止でフックが外れチップが消える", not c2.hook.installed and not c2.chip.isVisible())

    # 履歴から取り出し(窓)
    c3, clip3, seq3, sends3, notes3 = make_controller(app, foreground=lambda: 4242)
    seq3[0] += 1
    clip3.copy(text_mime("pick-me"))
    process_events(app, 80)
    e = c3.history.entries()[0]
    check("pick(貼り付けなし)", c3.pick(e.id, False) and clip3.mimeData().text() == "pick-me")
    process_events(app, 250)
    check("載せるだけなら Ctrl+V を送らない", sends3 == [])
    check("pick(貼り付けあり)は前面が他アプリなら Ctrl+V を送る", c3.pick(e.id, True))
    process_events(app, 300)
    check("Ctrl+V が送られた", len(sends3) == 1, str(sends3))
    c3.start_fifo()
    c3.pick(e.id, True)
    process_events(app, 300)
    check("FIFO 中の取り出し貼り付けは注入の印を付ける(FIFO を進めない)",
          "begin" in c3.hook.log and c3.fifo.pasted == 0, str(c3.hook.log))
    c3.stop_fifo()

    # 前面が自分のままなら貼らない
    c4, clip4, seq4, sends4, notes4 = make_controller(app, foreground=lambda: 1)
    seq4[0] += 1
    clip4.copy(text_mime("x"))
    process_events(app, 80)
    c4.pick(c4.history.entries()[0].id, True)
    process_events(app, 1000)
    check("前面が自分の窓のままなら貼り付けを送らない", sends4 == [] and notes4 and "見つかりません" in notes4[-1][1],
          str(notes4))
    c5, clip5, seq5, sends5, notes5 = make_controller(app, foreground=lambda: 0)
    seq5[0] += 1
    clip5.copy(text_mime("x"))
    process_events(app, 80)
    c5.pick(c5.history.entries()[0].id, True)
    process_events(app, 1000)
    check("前面が無いときも送らない", sends5 == [])

    # 自動保存
    with tempfile.TemporaryDirectory() as d:
        store = Path(d) / "h.json"
        c6, clip6, seq6, *_ = make_controller(app, store_path=store)
        seq6[0] += 1
        clip6.copy(text_mime("persist-me"))
        process_events(app, 80)
        check("既定は保存しない", not store.exists())
        c6.set_autosave(True)
        check("ON にすると保存される", store.exists() and "persist-me" in store.read_text(encoding="utf-8"))
        c7, *_ = make_controller(app, {"clipboard_history": {"autosave": True}}, store_path=store)
        check("起動時に復元される", [e.text for e in c7.history.entries()] == ["persist-me"])
        c6.set_autosave(False)
        check("OFF にすると保存ファイルを消す", not store.exists())


# ---------------------------------------------------------------
# 見た目(offscreen で PNG に落とす)
# ---------------------------------------------------------------
def composite(widget, path, bg="#8a8d93"):
    from PySide6.QtGui import QColor, QImage, QPainter
    pix = widget.grab()
    image = QImage(pix.size(), QImage.Format_ARGB32)
    image.fill(QColor(bg))
    painter = QPainter(image)
    painter.drawPixmap(0, 0, pix)
    painter.end()
    path.parent.mkdir(parents=True, exist_ok=True)
    image.save(str(path))
    return path


def test_render(app):
    import clipboard_fifo as cf
    import clipboard_history_window as chw
    from PySide6.QtGui import QColor, QImage, QPainter
    from PySide6.QtCore import QMimeData
    import clipboard_capture as cc

    outputs = []
    for theme in ("light", "dark"):
        ctrl, clip, seq, sends, notes = make_controller(app, {"clipboard_history": {"theme": theme}})
        samples = [
            "ホットキーで開く履歴窓のテスト。検索すると即絞り込まれる。\n二行目もあるテキスト",
            "https://example.com/a/very/long/url/that/should/be/elided/in/the/list/row/because/it/is/long",
            "SELECT * FROM users WHERE id = 1;\nSELECT 2;",
            "短い",
            "Hello World",
            "ピン留めする項目",
        ]
        for s in samples:
            seq[0] += 1
            clip.copy(text_mime(s, html="<b>x</b>" if s == "Hello World" else None))
            process_events(app, 100)
        img = QImage(320, 200, QImage.Format_RGB32)
        img.fill(QColor("#22a06b"))
        p = QPainter(img)
        p.setPen(QColor("white"))
        p.drawText(20, 40, "image")
        p.fillRect(100, 80, 120, 80, QColor("#f5b942"))
        p.end()
        seq[0] += 1
        m = QMimeData()
        m.setImageData(img)
        clip.image_value = img
        clip.copy(m)
        process_events(app, 100)
        clip.image_value = None
        ctrl.toggle_pin(ctrl.history.entries()[1].id)
        win = chw.ClipboardHistoryWindow(ctrl)
        win.show()
        process_events(app, 100)
        outputs.append(composite(win, PNG_DIR / f"history_{theme}.png"))
        check(f"{theme}: 窓が一覧を作る", win.list.count() == 7 and win.theme == theme)

        # キー操作(検索・選択・ピン・数字)
        from PySide6.QtCore import QEvent, Qt
        from PySide6.QtGui import QKeyEvent

        def key(k, mods=Qt.NoModifier, txt=""):
            win.eventFilter(win.search, QKeyEvent(QEvent.KeyPress, k, mods, txt))
        win.search.setText("hello")
        check(f"{theme}: 検索で即絞り込み", win.list.count() == 1 and win._rows[0].text == "Hello World")
        outputs.append(composite(win, PNG_DIR / f"history_{theme}_search.png"))
        win.search.setText("")
        check(f"{theme}: 先頭が選択されている", win.list.currentRow() == 0)
        key(Qt.Key_Down)
        check(f"{theme}: ↓で選択が動く", win.list.currentRow() == 1)
        key(Qt.Key_Up)
        target = win.selected_entry()
        before = target.pinned
        key(Qt.Key_P, Qt.ControlModifier, "p")
        check(f"{theme}: Ctrl+P でピン留めが切り替わる", ctrl.history.get(target.id).pinned != before)
        n = len(ctrl.history)
        win.search.setText("")
        key(Qt.Key_Delete)
        check(f"{theme}: Delete で1件削除", len(ctrl.history) == n - 1)
        # 数字キー: 検索が空なら取り出す(貼り付けのチェックを外して送出を避ける)
        win.paste_check.setChecked(False)
        ctrl.window = win
        top_text = win._rows[1].text
        key(Qt.Key_2, Qt.NoModifier, "2")
        check(f"{theme}: 数字キーで N 番を取り出す", clip.mimeData().text() == top_text, top_text)
        process_events(app, 100)
        check(f"{theme}: 取り出したら窓が閉じる", not win.isVisible())
        ctrl.window = None
        win.close()

    # 数字キーは検索に文字があれば検索に入る(取り出さない)
    ctrl, clip, seq, *_ = make_controller(app)
    for s in ("a1", "b2", "c3"):
        seq[0] += 1
        clip.copy(text_mime(s))
        process_events(app, 100)
    win = chw.ClipboardHistoryWindow(ctrl, theme="dark")
    from PySide6.QtCore import QEvent, Qt
    from PySide6.QtGui import QKeyEvent
    win.search.setText("a")
    handled = win._handle_key(QKeyEvent(QEvent.KeyPress, Qt.Key_1, Qt.NoModifier, "1"))
    check("検索に文字があれば数字は検索に入る(取り出さない)", handled is False)
    handled = win._handle_key(QKeyEvent(QEvent.KeyPress, Qt.Key_1, Qt.AltModifier, ""))
    check("Alt+数字は検索中でも取り出す", handled is True)
    win.close()
    # 全消去は2段階
    ctrl, clip, seq, *_ = make_controller(app)
    for s in ("p", "q"):
        seq[0] += 1
        clip.copy(text_mime(s))
        process_events(app, 100)
    ctrl.toggle_pin(ctrl.history.entries()[0].id)
    win = chw.ClipboardHistoryWindow(ctrl, theme="light")
    win.clear_button.click()
    check("全消去は1回目では消えない", len(ctrl.history) == 2 and win._clear_armed)
    win.clear_button.click()
    check("2回目で消える(ピン留めは残る)", len(ctrl.history) == 1 and ctrl.history.entries()[0].pinned)
    win.close()

    # FIFO チップ
    chip = cf.FifoChip()
    states = [
        ("fifo_empty", "FIFO　キューは空です　コピーすると積まれます", None),
        ("fifo_queued", "FIFO　0/3 貼付け済　次は ①「SELECT * FROM users WHERE id…」", "queued"),
        ("fifo_pasted", "FIFO　2/5 貼付け済　次は ③「先頭30文字…」", "pasted"),
        ("fifo_done", "FIFO　全部貼付け済（5/5）　完了", None),
    ]
    for name, text_, pulse in states:
        chip.show_status(text_)
        if pulse:
            chip.pulse(pulse)
            chip._anim.pause()
            chip._intensity = 0.8
        else:
            chip._intensity = 0.0
        chip.repaint()
        outputs.append(composite(chip, PNG_DIR / f"{name}.png", bg="#d8dbe0"))
    flags = chip.windowFlags()
    check("チップはフォーカスを奪わず入力を透過する",
          bool(flags & Qt.WindowTransparentForInput) and bool(flags & Qt.WindowDoesNotAcceptFocus)
          and bool(flags & Qt.WindowStaysOnTopHint) and chip.testAttribute(Qt.WA_ShowWithoutActivating)
          and chip.testAttribute(Qt.WA_TransparentForMouseEvents))
    check("チップに定期的な raise_ のタイマーを持たない",
          not [c for c in chip.findChildren(__import__("PySide6.QtCore", fromlist=["QTimer"]).QTimer) if c.isActive() and not c.isSingleShot()])
    chip.hide_chip()
    for o in outputs:
        print("PNG:", o)


def test_source_rules():
    """書き方の規約(AGENTS.md)が守られているか: LF・ctypes の型指定・hook を常時登録しない。"""
    repo = Path(__file__).resolve().parent.parent
    for name in ("clipboard_history.py", "clipboard_popup.py", "clipboard_transform.py", "clipboard_capture.py", "clipboard_fifo.py",
                 "clipboard_history_window.py", "tests/test_clipboard_history.py"):
        data = (repo / name).read_bytes()
        check(f"LF: {name}", b"\r" not in data)
    cap = (repo / "clipboard_capture.py").read_text(encoding="utf-8")
    fifo = (repo / "clipboard_fifo.py").read_text(encoding="utf-8")
    check("ctypes の関数には argtypes/restype を付けている",
          cap.count(".argtypes") >= 4 and cap.count(".restype") >= 4 and fifo.count(".argtypes") >= 2)
    check("前面化 API を呼ばない", "SetForegroundWindow" not in cap + fifo
          and "AttachThreadInput" not in cap + fifo)
    check("チップは raise_ を呼ばない", ".raise_(" not in fifo)
    # FIFO のフックは install() の中でだけ登録する(コンストラクタや import で登録しない)
    init_body = fifo.split("def __init__(self, can_paste", 1)[1].split("# keyboard は import", 1)[0]
    check("FIFO のフックはコンストラクタで登録しない", "hook_key" not in init_body and "add_hotkey" not in init_body)
    check("V キーだけを suppress するフックを使う", "hook_key(HOTKEY_KEY, self._handler, suppress=True)" in fifo)
    # ホットキー表に FIFO 系が入っている / feature_screen がつないでいる
    fs = (repo / "feature_screen.py").read_text(encoding="utf-8")
    for key in ("clipboard_history", "clipboard_fifo", "clipboard_fifo_rewind",
                "clipboard_fifo_skip", "clipboard_fifo_reset"):
        check(f"hotkeys() に {key}", f'"{key}":' in fs)


def main():
    test_history()
    test_search()
    test_labels()
    test_exclusion()
    test_guard()
    test_fifo()
    test_store_and_config()
    test_send()
    test_source_rules()

    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    test_hook(app)
    test_controller(app)
    test_fifo_flow(app)
    test_render(app)

    print(f"{passed} passed, {len(failed)} failed")
    if failed:
        print("failed:", ", ".join(failed))
    # offscreen で QMimeData を扱うと終了時に落ちることがあるため、結果を出したら即終了する
    sys.stdout.flush()
    os._exit(1 if failed else 0)


if __name__ == "__main__":
    main()
