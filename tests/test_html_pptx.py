# test_html_pptx.py
# HTML → PowerPoint(html_pptx.py)のテスト。最後の1つだけ、画面に出さない窓で本当に HTML を表示する。
#
#   %USERPROFILE%\.venvs\tray-tools\Scripts\python.exe tests\test_html_pptx.py
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import html_pptx as hp  # noqa: E402

A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
RUN = {"c": [10, 20, 30, 1], "size": 20, "b": True, "i": False, "u": False, "s": False, "font": "Meiryo, sans-serif",
       "sp": 0, "tf": "none", "href": "", "va": "baseline", "ws": "normal"}


def text(s, x=10, y=10, w=300, h=30, **more):
    return {"t": "text", "x": x, "y": y, "w": w, "h": h, "lines": 1, "lh": h, "align": "left", "head": 0, "inkw": w, "inkx": x,
            "paras": [{"runs": [RUN | {"text": s}]}], "z": [], "own": 1} | more


def box(x=0, y=0, w=400, h=100, **more):
    return {"t": "box", "x": x, "y": y, "w": w, "h": h, "fill": [200, 220, 240, 1], "grad": None, "opacity": 1,
            "radius": [8] * 4, "shadow": None, "line": None, "z": [], "own": 1} | more


def page(items, doc=False, h=720):
    return {"doc": doc, "w": 1280, "h": h, "bg": None, "items": items, "label": ""}


class InputTest(unittest.TestCase):
    def test_pick_html(self):
        whole = "<!DOCTYPE html>\n<html><body><p>a</p></body></html>"
        self.assertEqual(hp.pick_html(f"はい、作りました。\n```html\n{whole}\n```\n以上です。"), whole)
        self.assertEqual(hp.pick_html(f"説明\n{whole}\n使い方の説明"), whole)
        self.assertEqual(hp.pick_html("<div>断片</div>"), "<div>断片</div>")
        for other in ("", "ただの文章 a < b > c", "```python\nprint(1)\n```"):
            self.assertEqual(hp.pick_html(other), "")

    def test_free_path_never_overwrites(self):
        with tempfile.TemporaryDirectory() as d:
            first = hp.free_path(Path(d), "週報: 12/24")
            first.write_text("x")
            second = hp.free_path(Path(d), "週報: 12/24")
            self.assertNotEqual(first, second)
            self.assertFalse(second.exists())

    def test_fonts(self):
        fonts = hp.Fonts(["Meiryo", "Segoe UI"])
        self.assertEqual(fonts.pick('"Nai Font", "Segoe UI", sans-serif'), "Segoe UI")
        self.assertEqual(fonts.pick("system-ui, Meiryo"), hp.FALLBACK_FONT)
        self.assertEqual(fonts.pick("monospace"), "Consolas")


class ClipboardTest(unittest.TestCase):
    def read(self, setup):
        from PySide6.QtCore import QMimeData
        mime = QMimeData()
        setup(mime)

        class Clipboard:
            def mimeData(self):  # noqa: N802
                return mime
        return hp.read_clipboard(Clipboard())

    def test_sources(self):
        from PySide6.QtCore import QUrl
        self.assertEqual(self.read(lambda m: m.setUrls([QUrl.fromLocalFile("C:/x/a.HTML")])), ("file", Path("C:/x/a.HTML")))
        self.assertIsNone(self.read(lambda m: m.setText("ただの文章")))
        kind, html = self.read(lambda m: (m.setText("<h1>a</h1>"), m.setHtml("<pre>色つきのコード</pre>")))
        self.assertIn("<h1>a</h1>", html)                       # コードをコピーしたときは、見た目ではなく文字の方
        kind, html = self.read(lambda m: (m.setText("a b"), m.setHtml("<!--StartFragment--><table><tr><td>a</td></tr></table><!--EndFragment-->")))
        self.assertIn("<table>", html)


class MenuTest(unittest.TestCase):
    def test_menu_starts_the_converter(self):
        import feature_screen
        feat = object.__new__(feature_screen.ScreenFeature)
        notes, calls = [], []
        feat._notify = lambda *a: notes.append(a)
        real, subprocess.Popen = subprocess.Popen, lambda argv, **k: calls.append(argv)
        try:
            feat.start_html_pptx()
        finally:
            subprocess.Popen = real
        self.assertTrue(calls[0][1].endswith("html_pptx.py") and calls[0][2] == "--clipboard", (calls, notes))
        self.assertEqual(len(notes), 1)


class OpenTest(unittest.TestCase):
    def test_without_powerpoint_the_folder_is_shown(self):
        opened, shown = [], []
        real = hp.has_app, os.startfile, subprocess.Popen
        os.startfile, subprocess.Popen = opened.append, shown.append
        try:
            hp.has_app = lambda _s: False
            hp.open_result(Path("C:/x/a b.pptx"))
            hp.has_app = lambda _s: True
            hp.open_result(Path("C:/x/c.pptx"))
        finally:
            hp.has_app, os.startfile, subprocess.Popen = real
        self.assertEqual((len(opened), len(shown)), (1, 1))
        self.assertIn('/select,"', shown[0])


class PageTest(unittest.TestCase):
    def test_long_page_is_cut_between_items(self):
        items = [text(str(n), y=n * 50, h=40) for n in range(40)]
        pages = hp.paginate(page(items, True, 2000), 720)
        self.assertEqual([p["paras"][0]["runs"][0]["text"] for q in pages for p in q["items"]], [str(n) for n in range(40)])
        for q in pages:
            self.assertTrue(all(i["y"] >= 0 and i["y"] + i["h"] <= q["h"] + 1 for i in q["items"]))

    def test_taller_than_one_page_is_kept_whole(self):
        pages = hp.paginate(page([text("前"), text("大きい表の代わり", y=100, h=1500), text("後", y=1700)], True, 1800), 720)
        self.assertEqual(sum(len(p["items"]) for p in pages), 3)
        big = next(p for p in pages if any(i["h"] == 1500 for i in p["items"]))
        self.assertGreaterEqual(big["h"], 1500)

    def test_z_order(self):
        items = [box(z=[2]), box(z=[]), box(z=[-1]), box(z=[1])]
        self.assertEqual([i["z"] for i in hp.in_paint_order(items)], [[-1], [], [1], [2]])


class BuildTest(unittest.TestCase):
    def make(self, items):
        from pptx import Presentation
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "a.pptx"
            info = hp.build([page(items)], path, ["Meiryo"])
            return Presentation(str(path)).slides[0], info

    def test_box_and_its_text_become_one_shape(self):
        slide, info = self.make([box(), box(w=6, side=1), text("中の文字", solo=True), text("見出し", y=200, head=1, own=2)])
        shapes = list(slide.shapes)
        self.assertEqual(len(shapes), 3)
        self.assertEqual(shapes[0].text_frame.text, "中の文字")
        self.assertEqual(slide.shapes.title.text_frame.text, "見出し")
        run = shapes[0].text_frame.paragraphs[0].runs[0]
        self.assertEqual((run.font.name, run.font.size.pt, run.font.bold), ("Meiryo", 15.0, True))
        # PowerPoint は子の順番が違うと「修復」を求める
        self.assertEqual([e.tag.replace(A, "") for e in run._r.rPr], ["solidFill", "latin", "ea"])
        self.assertEqual([e.tag.replace(A, "") for e in shapes[0]._element.spPr], ["xfrm", "prstGeom", "solidFill", "ln", "effectLst"])

    def test_list_and_table(self):
        para = {"runs": [RUN | {"text": "項目"}], "level": 0, "lh": 30, "n": 1, "before": 5, "margin": 24, "hang": 20, "bullet": "decimal",
                "start": 3, "y": 0}
        edge = {"w": 1, "c": [0, 0, 0, 1]}
        cell = {"r": 0, "c": 0, "rs": 1, "cs": 2, "fill": [1, 2, 3, 1], "paras": [{"runs": [RUN | {"text": "表"}]}], "align": "center",
                "valign": "middle", "pad": [4, 4, 4, 4], "lh": 24, "edges": [edge] * 4}
        table = {"t": "table", "x": 0, "y": 200, "w": 200, "h": 60, "widths": [100, 100], "heights": [30, 30], "z": [], "own": 9,
                 "cells": [cell, cell | {"r": 1, "cs": 1}, cell | {"r": 1, "c": 1, "cs": 1, "paras": []}]}
        slide, _ = self.make([text("", list=1, lines=2, paras=[para, para | {"bullet": '"<&"'}]), table])
        first, frame = list(slide.shapes)
        p_pr = first.text_frame.paragraphs[0]._p.pPr
        self.assertEqual([e.tag.replace(A, "") for e in p_pr], ["lnSpc", "spcBef", "spcAft", "buAutoNum"])
        self.assertEqual(p_pr.find(A + "buAutoNum").get("startAt"), "3")
        t = frame.table
        self.assertTrue(t.cell(0, 0).is_merge_origin)
        self.assertEqual([e.tag.replace(A, "") for e in t.cell(1, 0)._tc.tcPr], ["lnL", "lnR", "lnT", "lnB", "solidFill"])

    def test_chart_is_editable(self):
        chart = {"t": "chart", "x": 0, "y": 0, "w": 400, "h": 300, "kind": "bar", "horizontal": False, "stacked": False, "labels": ["a", "b"],
                 "sets": [{"name": "s", "type": "bar", "data": [1, None], "colors": [[1, 2, 3, 0.5]], "line": None}], "title": "", "legend": True,
                 "min": 0, "max": None, "z": [], "own": 1}
        slide, info = self.make([chart])
        self.assertEqual(list(slide.shapes[0].chart.plots[0].series[0].values), [1.0, None])
        self.assertEqual(info["charts"], 1)

    def test_nothing_to_convert(self):
        with self.assertRaises(hp.ConvertError):
            hp.build([page([])], Path("x.pptx"))


class RealPageTest(unittest.TestCase):
    def test_hidden_slides_are_read_too(self):
        from pptx import Presentation
        html = """<!doctype html><html><head><meta charset=utf-8><style>*{margin:0}.slide{display:none;width:100vw;height:100vh}
          .slide.active{display:block}.cover{background:#123456}li::before{content:"★"}li{list-style:none}</style></head><body>
          <div class="slide cover active"><h1>表紙</h1></div><div class="slide"><h1>二枚目</h1><ul><li>あ</li></ul>
          <svg width=50 height=50><circle cx=25 cy=25 r=20 fill=red /></svg></div><script>alert(1)</script></body></html>"""
        with tempfile.TemporaryDirectory() as d:
            src, out = Path(d) / "a.html", Path(d) / "a.pptx"
            src.write_text(html, encoding="utf-8")
            code = ("import sys,html_pptx as h;h.tell=print;sys.exit(h.main(sys.argv[1:]))")
            env = {k: v for k, v in os.environ.items() if k != "QT_QPA_PLATFORM"} | {"PYTHONUTF8": "1"}
            done = subprocess.run([sys.executable, "-c", code, str(src), "-o", str(out), "--no-open"], cwd=ROOT, env=env,
                                  capture_output=True, text=True, encoding="utf-8", timeout=60)
            self.assertTrue(out.exists(), done.stdout + done.stderr)
            slides = Presentation(str(out)).slides
            self.assertEqual([s.shapes.title.text_frame.text for s in slides], ["表紙", "二枚目"])
            second = list(slides[1].shapes)
            self.assertIn("★あ", [s.text_frame.text for s in second if s.has_text_frame])
            picture = next(s for s in second if s.shape_type == 13)
            from PIL import Image
            import io
            image = Image.open(io.BytesIO(picture.image.blob))
            self.assertEqual(image.getpixel((1, 1))[3], 0)                                   # 角は透明
            self.assertEqual(image.getpixel((image.width // 2, image.height // 2)), (255, 0, 0, 255))


if __name__ == "__main__":
    unittest.main()
