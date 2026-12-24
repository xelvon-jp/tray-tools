# -*- coding: utf-8 -*-
"""押している間だけ音声入力（ptt.py）の部品テスト。マイク・本物のキー・画面は使わない。"""
import ctypes
import io
import queue
import threading
import time
import unittest

import _common  # noqa: F401
import numpy as np

import ptt
import ptt_focus
import ptt_paste
import ptt_parakeet as pk


def run(steps, blocked=False):
    key = ptt.HoldKey(hold_sec=0.25, max_sec=10)
    return [key.tick(down, others, now, lambda: blocked) for now, down, others in steps]


class HoldKeyTest(unittest.TestCase):
    def test_hold_and_release(self):
        self.assertEqual(run([(0, 1, ()), (.1, 1, ()), (.3, 1, ()), (5, 1, ()), (6, 0, ()), (7, 0, ())]),
                         [None, None, "start", None, "stop", None])

    def test_short_press(self):
        self.assertEqual(run([(0, 1, ()), (.1, 0, ())]), [None, None])

    def test_shortcut_before_and_during(self):
        self.assertEqual(run([(0, 1, ()), (.1, 1, {67}), (.5, 1, ()), (.6, 0, ())]), [None] * 4)
        self.assertEqual(run([(0, 1, ()), (.3, 1, ()), (1, 1, {67}), (2, 1, ()), (3, 0, ())]),
                         [None, "start", "cancel", None, None])

    def test_stuck_key_is_ignored(self):
        self.assertEqual(run([(0, 1, {7}), (.3, 1, {7}), (1, 0, ())]), [None, "start", "stop"])

    def test_blocked_and_limit(self):
        self.assertEqual(run([(0, 1, ()), (.3, 1, ()), (1, 0, ())], blocked=True), [None] * 3)
        self.assertEqual(run([(0, 1, ()), (.3, 1, ()), (11, 1, ()), (12, 1, ()), (13, 0, ())]),
                         [None, "start", "stop", None, None])


class FocusTest(unittest.TestCase):
    def test_can_type(self):
        for expected, info in [
                (False, {}), (False, {"caret": True, "password": True}),
                (True, {"class": "HM32CLIENT", "caret": True}),                       # 秀丸など
                (True, {"type": 50004, "readonly": False}), (True, {"type": 50004}),
                (False, {"type": 50004, "readonly": True, "caret": True}),
                (False, {"type": 50030, "readonly": True, "text": True}),             # Web ページの本文
                (True, {"type": 50026, "readonly": False, "text": True}),             # Web の書き込める欄
                (False, {"type": 50033, "class": "Qt6QWindowIcon"}),                  # あっふなど
                (True, {"type": 50025, "class": "TermControl", "text": True}),
                (True, {"type": 50029, "process": "excel.exe", "readonly": False}),
                (False, {"type": 50029, "process": "explorer.exe", "readonly": False})]:
            self.assertEqual(ptt_focus.can_type(info), expected, info)

    def test_chrome_is_asked_again(self):
        pane = {"type": 50033, "class": "Chrome_WidgetWin_1"}
        edit = {"type": 50004, "class": "Chrome_WidgetWin_1", "readonly": False}
        for answers, expected, left in (([pane, edit], True, 0), ([pane] * 4, False, 0),
                                        ([{"type": 50033, "class": "Qt"}, edit], False, 1)):
            probe = ptt_focus.FocusProbe("x")
            answers = list(answers)
            probe.ask = lambda: answers.pop(0)
            self.assertEqual(probe.typable(wait=0), expected)
            self.assertEqual(len(answers), left)

    def test_probe_survives_hang_and_missing(self):
        probe = ptt_focus.FocusProbe("no-such-python.exe")
        self.assertEqual(probe.ask(), {})
        probe._proc, probe._out = _Stuck(), queue.Queue()
        probe.timeout = 0.05
        self.assertEqual(probe.ask(), {})
        self.assertIsNone(probe._proc)


class _Stuck:
    """返事をしない相手。"""
    stdin = io.StringIO()

    def poll(self):
        return None

    def kill(self):
        pass


class TextTest(unittest.TestCase):
    def test_join(self):
        self.assertEqual(ptt.join_parts(["今日は", " 晴れ。 ", "", "明日も\n晴れ"]), "今日は、晴れ。明日も晴れ")

    def test_take(self):
        shown = []
        rng = np.random.default_rng(0)
        voice = (np.sin(np.arange(16000) * 0.1) * 8000 * rng.uniform(.6, 1, 16000)).astype(np.int16)
        quiet = np.zeros(16000, dtype=np.int16)
        answers = iter(["一つ目", "二つ目。"])
        take = ptt.Take(lambda audio, ctx: next(answers), lambda t: t.replace("一", "1"),
                        lambda text, guess: shown.append(text), quick=None)
        for x in (quiet, voice, quiet, voice):
            take.feed(x)
        self.assertEqual(take.finish(), "1つ目、二つ目。")
        self.assertEqual(shown, ["1つ目", "1つ目、二つ目。"])


class QuickTest(unittest.TestCase):
    def test_guess_is_replaced(self):
        shown, seen = [], threading.Event()
        voice = (np.sin(np.arange(16000) * 0.1) * 8000).astype(np.int16)

        def tell(text, guess):
            shown.append((text, guess))
            seen.set()

        take = ptt.Take(lambda audio, ctx: "正しい。", lambda t: t, tell, quick=lambda audio: "仮")
        take.feed(voice)
        self.assertTrue(seen.wait(5))
        self.assertEqual(shown[0], ("", "仮"))
        self.assertEqual(take.finish(), "正しい。")
        self.assertEqual(shown[-1], ("正しい。", ""))

    def test_quick_failure_is_harmless(self):
        take = ptt.Take(lambda audio, ctx: "正しい。", lambda t: t, lambda *a: None, quick=lambda audio: 1 / 0)
        take.feed((np.sin(np.arange(16000) * 0.1) * 8000).astype(np.int16))
        time.sleep(0.2)
        self.assertEqual(take.finish(), "正しい。")


class ParakeetTest(unittest.TestCase):
    def test_reconcile(self):
        full = "まず仕事の話です。基地局の評価作業を考えています。"
        self.assertEqual(pk.reconcile("まず基地局の評価作業を考えています。", full), full)
        good = "今年度はその最初の一歩として一次解析のAI化"
        self.assertEqual(pk.reconcile(good, "この年度はその最初の一方として一次解析のAI化"), good)
        self.assertEqual(pk.reconcile("深掘りするべきかを判断", "そこから脅いするべきかを判断"), "深掘りするべきかを判断")
        self.assertEqual((pk.reconcile("", "あ"), pk.reconcile("あ", "")), ("あ", "あ"))

    def test_tidy(self):
        self.assertEqual(pk.tidy("aiでexcelを使います、次はpcです"), "AIでexcelを使います。次はPCです。")
        self.assertEqual(pk.tidy("そうですが、どこ?"), "そうですが、どこ？")

    def test_falls_back_without_model(self):
        self.assertIsNone(pk.load("no-such-folder"))


class SpaceTest(unittest.TestCase):
    def test_spaces_around_japanese(self):
        self.assertEqual(ptt.join_parts(["話した文章には、 履歴に残さない。", " これを RAG で使う"]), "話した文章には、履歴に残さない。これをRAGで使う")
        self.assertEqual(ptt.join_parts(["Visual Studio Code を開く"]), "Visual Studio Codeを開く")


class PasteTest(unittest.TestCase):
    """本物のクリップボードもキーも使わず、偽の API で確かめる。"""
    OLD = {"kind": "data", "restorable": True, "items": [(13, "前".encode("utf-16-le"))]}

    def make(self, before=None, fg=5, sent=True):
        paster = ptt_paste.Paster(lambda: fg)
        box = {"seq": 10, "now": before or self.OLD, "keys": 0}

        class Api:
            def clipboard_snapshot(self):
                return box["now"]

            def clipboard_restore(self, snap):
                box["seq"] += 1
                box["now"] = snap
                return True

        def keys():
            box["keys"] += 1
            box["pasted"] = box["now"]["items"][0][1].decode("utf-16-le")
            return sent

        paster.api, paster.sequence, paster._ctrl_v = Api(), lambda: box["seq"], keys
        return paster, box

    def test_paste_and_restore(self):
        paster, box = self.make()
        self.assertEqual(paster.paste("こんにちは😀", 5), "ok")
        self.assertEqual(box["pasted"], "こんにちは😀\0")
        self.assertEqual(len(box["now"]["items"]), 4)                       # 文字＋「履歴に残さない」印3つ
        paster.restore()
        self.assertEqual(box["now"]["items"][0], self.OLD["items"][0])

    def test_someone_copied_before_restore(self):
        paster, box = self.make()
        paster.paste("あ", 5)
        box["seq"] += 1
        box["now"] = "新しいコピー"
        paster.restore()
        self.assertEqual(box["now"], "新しいコピー")

    def test_not_restorable_is_untouched(self):
        before = {"kind": "data", "restorable": False, "items": []}
        paster, box = self.make(before)
        self.assertEqual(paster.paste("あ", 5), "keep")
        self.assertEqual((box["now"], box["keys"]), (before, 0))

    def test_window_moved(self):
        paster, box = self.make(fg=6)
        self.assertEqual(paster.paste("あ", 5), "moved")
        self.assertEqual((box["keys"], box["now"]["items"][0]), (0, self.OLD["items"][0]))

    def test_send_failure_restores(self):
        paster, box = self.make(sent=False)
        self.assertEqual(paster.paste("あ", 5), "error")
        self.assertEqual(box["now"]["items"][0], self.OLD["items"][0])


class EngineNameTest(unittest.TestCase):
    def test_name_follows_what_was_loaded(self):
        import dialogue_session
        keep = pk.load, dialogue_session.make_whisper_recognizer, ptt.make_quick
        dialogue_session.make_whisper_recognizer = lambda _s: (lambda _a, _c: "")
        ptt.make_quick = lambda _s: None
        try:
            for present, choice, want in ((True, "auto", "Parakeet＋Whisper small"), (False, "auto", "Whisper small"),
                                          (True, "parakeet", "Parakeet"), (True, "whisper", "Whisper small"),
                                          (False, "parakeet", "Whisper small")):
                pk.load = lambda _d, present=present: (lambda _a: "") if present else None
                self.assertEqual(ptt.make_engine({"ptt_engine": choice})[3], want)
        finally:
            pk.load, dialogue_session.make_whisper_recognizer, ptt.make_quick = keep

    def test_file(self):
        import tempfile
        from pathlib import Path
        keep = ptt.ENGINE_FILE
        with tempfile.TemporaryDirectory() as td:
            ptt.ENGINE_FILE = Path(td) / "ptt_engine.txt"
            try:
                ptt.note_engine("Parakeet")
                self.assertEqual(ptt.ENGINE_FILE.read_text(encoding="utf-8"), "Parakeet")
                ptt.note_engine("")
                ptt.note_engine("")
                self.assertFalse(ptt.ENGINE_FILE.exists())
            finally:
                ptt.ENGINE_FILE = keep


if __name__ == "__main__":
    unittest.main()
