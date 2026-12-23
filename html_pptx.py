# html_pptx.py
# HTML(Copilot などが作った資料)を、文字・図形・表を編集できる PowerPoint(.pptx)にする。
#
#   pythonw html_pptx.py --clipboard          コピーした HTML から作り、できたら開く
#   python  html_pptx.py 資料.html [-o 出力.pptx] [--no-open]
#
# 仕組み
#   1. HTML を画面に出さない窓(QtWebEngine)で表示し、html_pptx.js で位置・色・文字を読み取る
#   2. python-pptx で、同じ位置に図形・文字枠・表・グラフを置く
#   3. 図形に直せないもの(画像・SVG・複雑な飾り)だけ、その部分を透明つきの画像にして置く
#
# ブラウザ(Edge など)は起こさない。PowerPoint 本体も要らない。HTML の中の https の部品(グラフや
# 書体)は、ブラウザで開いたときと同じように読みに行く。HTML の中身をどこかへ送ることはない。
from __future__ import annotations

import argparse
import io
import json
import math
import os
import re
import statistics
import sys
import tempfile
import time
from pathlib import Path
from xml.sax.saxutils import quoteattr

HERE = Path(__file__).resolve().parent
VIEW_W, VIEW_H = 1280, 720          # 読み取るときの画面の大きさ(CSS px)
SHARP = 2                           # 画像にする部分の細かさ(倍)
LOAD_TIMEOUT = 30.0                 # 表示が終わらない(外部の部品が来ないなど)ときに、待つのをやめる秒数
SLIDE_W = 12192000                  # 13.333 インチ(EMU)
NO_STYLE_TABLE = "{2D5ABB26-0587-4C30-8999-92F81FD0307C}"
TITLE_ONLY = 5                      # python-pptx の標準テンプレートの「タイトルのみ」
FALLBACK_FONT = "Yu Gothic UI"
GENERIC = {"sans-serif", "serif", "monospace", "system-ui", "ui-sans-serif", "ui-serif", "ui-monospace", "cursive",
           "fantasy", "-apple-system", "blinkmacsystemfont", "emoji", "math", "ui-rounded", "inherit", "initial"}


class ConvertError(Exception):
    """そのまま見せられる日本語の説明。"""


# ---------------------------------------------------------------- 入力(Qt にも PowerPoint にも依存しない)
_TAGS = re.compile(r"<(?:!doctype|html|head|body|div|section|article|main|table|svg|style|h[1-6]|ul|ol|p|span)\b[^>]*>", re.I)


def pick_html(text: str) -> str:
    """コピーした文章から HTML を取り出す。前後の説明や ``` は捨てる。HTML が無ければ空。"""
    text = (text or "").replace("\r\n", "\n")
    fenced = [b for b in re.findall(r"```[\w-]*\n(.*?)(?:\n```|\Z)", text, re.S) if _TAGS.search(b)]
    if fenced:
        text = max(fenced, key=len)
    if not _TAGS.search(text):
        return ""
    whole = re.search(r"(?:<!doctype[^>]*>\s*)?<html\b.*</html\s*>", text, re.I | re.S)
    if whole:
        return whole.group()
    start = re.search(r"<!doctype|<html\b", text, re.I)
    return text[start.start():] if start else text


def wrap_html(html: str) -> str:
    """断片なら、読みやすい書体と余白を付けて1ページにする。"""
    if re.search(r"<html\b|<!doctype", html, re.I):
        return html
    return ("<!doctype html><html lang='ja'><head><meta charset='utf-8'><style>body{font-family:'Yu Gothic UI',sans-serif;"
            f"margin:40px 56px;font-size:18px;line-height:1.6}}</style></head><body>{html}</body></html>")


def free_path(folder: Path, stem: str) -> Path:
    """まだ無いファイル名。既存のファイルは上書きしない。"""
    stem = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', " ", stem).strip(" .")[:60] or "HTMLから作成"
    for i in range(1, 1000):
        path = folder / (f"{stem}.pptx" if i == 1 else f"{stem} ({i}).pptx")
        if not path.exists():
            return path
    raise ConvertError("保存するファイル名を決められませんでした")


# ---------------------------------------------------------------- 長いページを、スライドごとに切る
def paginate(page: dict, height: float) -> list[dict]:
    """スライドの区切りが無い長いページを、文字や表の途中で切れない所で分ける。"""
    total = max([i["y"] + i["h"] for i in page["items"]] or [0])
    if total <= height * 1.08:
        return [page]
    solid = [i for i in page["items"] if i["h"] <= height or i["t"] in ("table", "text")]
    tops = sorted({i["y"] for i in page["items"]})
    heads = [i["y"] for i in page["items"] if i["t"] == "text" and i.get("head")]
    pages, y, full, margin = [], 0.0, height, height * 0.06
    while y < total - 1:
        top_gap = margin if pages else 0.0                              # 2枚目からは、上下に余白を足す
        height = full - 2 * top_gap
        if total - y <= height:
            end = total + 1
        else:
            def clean(cut):
                return not any(i["y"] < cut - 0.5 and i["y"] + i["h"] > cut + 0.5 for i in solid if i["y"] + i["h"] > y)

            cuts = [t - 2 for t in tops if y + height * 0.3 < t - 2 <= y + height and clean(t - 2)]
            at_head = [h - 2 for h in heads if h - 2 in cuts and h - 2 > y + height * 0.55]
            if at_head:
                end = max(at_head)
            elif cuts:
                end = max(cuts)
                near = [h - 2 for h in heads if h - 2 in cuts and end - 70 < h - 2 < end]
                end = min(near) if near else end                       # 見出しだけが前のページに残らないように
            else:                                                       # 1つで1ページを超える表など。そのページだけ縮める
                later = [t - 2 for t in tops if t - 2 > y + height and clean(t - 2)]
                end = min(later) if later else total + 1
        items = []
        for i in page["items"]:
            top, bottom = i["y"], i["y"] + i["h"]
            if i["t"] == "box" and bottom - top > height:               # ページをまたぐ下地は、見える分だけ
                top, bottom = max(top, y), min(bottom, end)
                if bottom - top < 1:
                    continue
            elif not y - 1 <= top < end - 0.5:
                continue
            items.append(shifted(i, top_gap - y) | ({"y": top - y + top_gap, "h": bottom - top} if i["t"] == "box" else {}))
        if items:
            pages.append(page | {"items": items, "h": max(full, (end if end <= total else total) - y + 2 * top_gap)})
        y = end
    return pages


def shifted(item: dict, dy: float) -> dict:
    out = item | {"y": item["y"] + dy}
    if item.get("list"):
        out["paras"] = [p | {"y": p["y"] + dy} for p in item["paras"]]
    return out


def in_paint_order(items: list[dict]) -> list[dict]:
    """重なりの順(z-index)。同じなら出てきた順。"""
    return sorted(items, key=lambda i: (-1, []) if any(z < 0 for z in i["z"]) else (0, i["z"]))


# ---------------------------------------------------------------- PowerPoint を作る
class Fonts:
    def __init__(self, installed):
        self.known = {name.lower(): name for name in installed}

    def pick(self, css: str) -> str:
        for name in re.findall(r"\"[^\"]+\"|'[^']+'|[^,]+", css or ""):
            name = name.strip(" \"'")
            low = name.lower()
            if low in ("monospace", "ui-monospace"):
                return "Consolas"
            if low == "serif":
                return "Yu Mincho"
            if low in GENERIC:
                return FALLBACK_FONT
            if low in self.known:
                return self.known[low]
        return FALLBACK_FONT


class Deck:
    def __init__(self, fonts, slide_w=SLIDE_W, slide_h=SLIDE_W * 9 // 16):
        from pptx import Presentation
        self.prs = Presentation()
        self.prs.slide_width, self.prs.slide_height = int(slide_w), int(slide_h)
        self.fonts = fonts
        self.k = 1.0                 # 1px が何 EMU か
        self.dx = self.dy = 0

    # ---- 細かい部品
    def emu(self, px):
        return int(round(px * self.k))

    def pt(self, px):
        return px * self.k / 12700

    def place(self, i):
        return (self.emu(i["x"]) + self.dx, self.emu(i["y"]) + self.dy, max(1, self.emu(i["w"])), max(1, self.emu(i["h"])))

    @staticmethod
    def solid(color):
        from pptx.oxml import parse_xml
        alpha = f'<a:alpha val="{int(color[3] * 100000)}"/>' if color[3] < 0.995 else ""
        return parse_xml('<a:solidFill xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
                         f'<a:srgbClr val="{color[0]:02X}{color[1]:02X}{color[2]:02X}">{alpha}</a:srgbClr></a:solidFill>')

    @staticmethod
    def gradient(grad, opacity=1.0):
        from pptx.oxml import parse_xml
        stops = "".join(
            f'<a:gs pos="{int(p * 1000)}"><a:srgbClr val="{c[0]:02X}{c[1]:02X}{c[2]:02X}">'
            f'<a:alpha val="{int(c[3] * opacity * 100000)}"/></a:srgbClr></a:gs>' for p, c in grad["stops"])
        return parse_xml('<a:gradFill rotWithShape="1" xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
                         f'<a:gsLst>{stops}</a:gsLst><a:lin ang="{int(((grad["angle"] - 90) % 360) * 60000)}" scaled="0"/></a:gradFill>')

    def paint(self, sp_pr, fill, grad=None, opacity=1.0, line=None, shadow=None):
        """塗り・線・影。spPr の子は順番が決まっているので、この順で足す。"""
        from pptx.oxml import parse_xml
        ns = 'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"'
        for name in ("noFill", "solidFill", "gradFill", "ln", "effectLst"):
            for e in sp_pr.findall(f"{{http://schemas.openxmlformats.org/drawingml/2006/main}}{name}"):
                sp_pr.remove(e)
        if grad:
            sp_pr.append(self.gradient(grad, opacity))
        elif fill and fill[3] > 0.01:
            sp_pr.append(self.solid(fill))
        else:
            sp_pr.append(parse_xml(f"<a:noFill {ns}/>"))
        ln = parse_xml(f"<a:ln {ns}/>")
        if line:
            ln.set("w", str(max(3175, self.emu(line["width"]))))
            ln.append(self.solid(line["color"]))
            dash = {"dashed": "dash", "dotted": "sysDot"}.get(line.get("style"))
            if dash:
                ln.append(parse_xml(f'<a:prstDash {ns} val="{dash}"/>'))
        else:
            ln.append(parse_xml(f"<a:noFill {ns}/>"))
        sp_pr.append(ln)
        effects = parse_xml(f"<a:effectLst {ns}/>")
        if shadow:
            c = shadow["c"]
            angle = math.degrees(math.atan2(shadow["dy"], shadow["dx"])) % 360
            effects.append(parse_xml(
                f'<a:outerShdw {ns} blurRad="{self.emu(shadow["blur"])}" dist="{self.emu(math.hypot(shadow["dx"], shadow["dy"]))}" '
                f'dir="{int(angle * 60000)}" algn="ctr" rotWithShape="0"><a:srgbClr val="{c[0]:02X}{c[1]:02X}{c[2]:02X}">'
                f'<a:alpha val="{int(c[3] * 100000)}"/></a:srgbClr></a:outerShdw>'))
        sp_pr.append(effects)

    # ---- 文字
    def runs(self, p, runs):
        from pptx.util import Pt
        for r in runs:
            if r.get("br"):
                p.add_line_break()
                continue
            run = p.add_run()
            run.text = r["text"].replace("\u00a0", " ")
            f = run.font
            lifted = r.get("va") in ("super", "sub")
            f.size = Pt(max(1, round(self.pt(r["size"] * (1.2 if lifted else 1)) * 4) / 4))
            f.bold, f.italic = bool(r["b"]), bool(r["i"])
            if r["u"]:
                f.underline = True
            r_pr = run._r.get_or_add_rPr()
            r_pr.set("lang", "ja-JP")
            r_pr.set("altLang", "en-US")
            if r["s"]:
                r_pr.set("strike", "sngStrike")
            if lifted:
                r_pr.set("baseline", "30000" if r["va"] == "super" else "-25000")
            if abs(r["sp"]) > 0.05:
                r_pr.set("spc", str(int(self.pt(r["sp"]) * 100)))
            r_pr.insert(0, self.solid(r["c"]))
            name = self.fonts.pick(r["font"])
            f.name = name
            latin = r_pr.find("{http://schemas.openxmlformats.org/drawingml/2006/main}latin")
            ea = latin.makeelement("{http://schemas.openxmlformats.org/drawingml/2006/main}ea", {"typeface": name})
            latin.addnext(ea)
            if r["href"]:
                run.hyperlink.address = r["href"]

    def paragraph(self, p, align, line_px, before_px=0.0):
        from pptx.enum.text import PP_ALIGN
        from pptx.util import Pt
        p.alignment = {"center": PP_ALIGN.CENTER, "right": PP_ALIGN.RIGHT, "justify": PP_ALIGN.JUSTIFY}.get(align, PP_ALIGN.LEFT)
        p.space_before, p.space_after = Pt(round(self.pt(before_px), 1)), Pt(0)
        if line_px:
            p.line_spacing = Pt(round(self.pt(line_px), 1))

    def fill_text(self, frame, i, insets=(0, 0, 0, 0)):
        from pptx.enum.text import MSO_ANCHOR, MSO_AUTO_SIZE
        single = i["lines"] == 1
        frame.auto_size = MSO_AUTO_SIZE.NONE
        frame.word_wrap = not single
        frame.vertical_anchor = MSO_ANCHOR.MIDDLE if single else MSO_ANCHOR.TOP
        frame.margin_left, frame.margin_top, frame.margin_right, frame.margin_bottom = insets
        for n, para in enumerate(i["paras"]):
            p = frame.paragraphs[0] if n == 0 else frame.add_paragraph()
            if i.get("list"):
                self.paragraph(p, "left", para["lh"], para["before"])
                self.bullet(p, para)
            else:
                self.paragraph(p, i["align"], 0 if single else i["lh"])
            self.runs(p, para["runs"])

    def bullet(self, p, para):
        from pptx.oxml import parse_xml
        ns = 'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"'
        p_pr = p._p.get_or_add_pPr()
        p_pr.set("marL", str(self.emu(para["margin"])))
        p_pr.set("indent", str(-self.emu(para["hang"])))
        if para["level"]:
            p_pr.set("lvl", str(min(8, para["level"])))
        auto = {"decimal": "arabicPeriod", "lower-alpha": "alphaLcPeriod", "upper-alpha": "alphaUcPeriod", "lower-latin": "alphaLcPeriod",
                "upper-latin": "alphaUcPeriod", "lower-roman": "romanLcPeriod", "upper-roman": "romanUcPeriod"}.get(para["bullet"])
        if auto:
            start = f' startAt="{para["start"]}"' if para["start"] > 1 else ""
            p_pr.append(parse_xml(f'<a:buAutoNum {ns} type="{auto}"{start}/>'))
        else:
            p_pr.append(parse_xml(f'<a:buFont {ns} typeface="Arial"/>'))
            char = {"circle": "◦", "square": "▪"}.get(para["bullet"], "•")
            custom = re.fullmatch(r'"(.+?)\s*"', para["bullet"])
            p_pr.append(parse_xml(f'<a:buChar {ns} char={quoteattr(custom.group(1)[:1] if custom else char)}/>'))

    def add_text(self, slide, i, title=None):
        i = dict(i)
        if i["lines"] > 1 or i.get("list"):                  # 書体の幅のわずかな差で折り返しが増えないよう、少し広げる
            more = max(0, i["inkw"] * 1.01 + 2 - i["w"])
            i["x"] -= more / 2 if i["align"] == "center" else more if i["align"] == "right" else 0
            i["w"] += more
        shape = title or slide.shapes.add_textbox(*self.place(i))
        if title is not None:
            title.left, title.top, title.width, title.height = self.place(i)
            slide.shapes._spTree.append(title._element)       # 重なりの順をそろえる
        self.fill_text(shape.text_frame, i)
        return shape

    # ---- 図形・表・画像・グラフ
    def add_box(self, slide, i, text=None):
        from pptx.enum.shapes import MSO_SHAPE
        i = dict(i)
        line = i.get("line")
        r, small = i["radius"], min(i["w"], i["h"])
        x, y, w, h = i["x"], i["y"], i["w"], i["h"]
        if line:                                              # CSS の枠は内側、PowerPoint の線は中央に描かれる
            half = min(line["width"] / 2, small / 2.1)
            i |= {"x": x + half, "y": y + half, "w": w - 2 * half, "h": h - 2 * half}
        kind = MSO_SHAPE.RECTANGLE
        if max(r) > 0.5:
            if min(r) >= small / 2 - 0.6 and abs(w - h) < 1.5:
                kind = MSO_SHAPE.OVAL
            elif r[0] > 0.5 and r[1] > 0.5 and max(r[2:]) < 0.5:
                kind = MSO_SHAPE.ROUND_2_SAME_RECTANGLE
            else:
                kind = MSO_SHAPE.ROUNDED_RECTANGLE
        shape = slide.shapes.add_shape(kind, *self.place(i))
        if kind in (MSO_SHAPE.ROUNDED_RECTANGLE, MSO_SHAPE.ROUND_2_SAME_RECTANGLE):
            shape.adjustments[0] = min(0.5, max(r) / max(small, 1))
        style = shape._element.find("{http://schemas.openxmlformats.org/presentationml/2006/main}style")
        if style is not None:
            shape._element.remove(style)
        self.paint(shape._element.spPr, i.get("fill"), i.get("grad"), i.get("opacity", 1), line, i.get("shadow"))
        if text:
            left, top = text["x"] - i["x"], text["y"] - i["y"]
            right, bottom = i["x"] + i["w"] - text["x"] - text["w"], i["y"] + i["h"] - text["y"] - text["h"]
            if text["lines"] > 1:
                right -= min(max(right, 0), max(0, text["inkw"] * 1.01 + 2 - text["w"]))
            self.fill_text(shape.text_frame, text, tuple(max(0, self.emu(v)) for v in (left, top, right, bottom)))
        return shape

    def add_table(self, slide, i):
        from pptx.enum.text import MSO_ANCHOR
        from pptx.oxml import parse_xml
        x, y, w, h = self.place(i)
        frame = slide.shapes.add_table(len(i["heights"]), len(i["widths"]), x, y, w, h)
        table = frame.table
        tbl_pr = table._tbl.tblPr
        for key in ("firstRow", "bandRow"):
            tbl_pr.set(key, "0")
        tbl_pr.find("{http://schemas.openxmlformats.org/drawingml/2006/main}tableStyleId").text = NO_STYLE_TABLE
        for col, px in zip(table.columns, i["widths"]):
            col.width = max(1, self.emu(px))
        for row, px in zip(table.rows, i["heights"]):
            row.height = max(1, self.emu(px))
        ns = 'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"'
        for c in i["cells"]:
            if c["c"] >= len(i["widths"]):
                continue
            cell = table.cell(c["r"], c["c"])
            if c["rs"] > 1 or c["cs"] > 1:
                cell.merge(table.cell(c["r"] + c["rs"] - 1, min(len(i["widths"]), c["c"] + c["cs"]) - 1))
            top, right, bottom, left = c["pad"]
            cell.margin_top, cell.margin_right = self.emu(max(0, top - 0.5)), self.emu(max(0, right - 1.5))
            cell.margin_bottom, cell.margin_left = self.emu(max(0, bottom - 0.5)), self.emu(left)
            cell.vertical_anchor = {"top": MSO_ANCHOR.TOP, "bottom": MSO_ANCHOR.BOTTOM}.get(c["valign"], MSO_ANCHOR.MIDDLE)
            frame_text = cell.text_frame
            for n, para in enumerate(c["paras"]):
                p = frame_text.paragraphs[0] if n == 0 else frame_text.add_paragraph()
                self.paragraph(p, c["align"], c["lh"])
                self.runs(p, para["runs"])
            if not c["paras"]:                                # 空のセルが、標準の 18pt の高さに広がらないように
                frame_text.paragraphs[0]._p.append(parse_xml(f'<a:endParaRPr {ns} sz="600"/>'))
            tc_pr = cell._tc.get_or_add_tcPr()
            if c["fill"][3] > 0.01:
                tc_pr.append(self.solid(c["fill"]))
            else:
                tc_pr.append(parse_xml(f"<a:noFill {ns}/>"))
            for n, (name, edge) in enumerate((("lnL", c["edges"][3]), ("lnR", c["edges"][1]), ("lnT", c["edges"][0]), ("lnB", c["edges"][2]))):
                if edge["w"] and edge["c"][3] > 0.01:
                    ln = parse_xml(f'<a:{name} {ns} w="{max(3175, self.emu(edge["w"]))}"/>')
                    ln.append(self.solid(edge["c"]))
                else:
                    ln = parse_xml(f'<a:{name} {ns} w="0"><a:noFill/></a:{name}>')
                tc_pr.insert(n, ln)

    def add_picture(self, slide, i):
        if not i.get("png"):
            return
        pic = slide.shapes.add_picture(io.BytesIO(i["png"]), *self.place(i))
        pic._element.nvPicPr.cNvPr.set("descr", i.get("alt") or "")

    def add_chart(self, slide, i):
        from pptx.chart.data import CategoryChartData
        from pptx.enum.chart import XL_CHART_TYPE as T
        from pptx.enum.chart import XL_LEGEND_POSITION
        from pptx.util import Pt
        kind = {"pie": T.PIE, "doughnut": T.DOUGHNUT, "line": T.LINE_MARKERS}.get(i["kind"])
        if kind is None:
            kind = ((T.BAR_STACKED if i["stacked"] else T.BAR_CLUSTERED) if i["horizontal"]
                    else (T.COLUMN_STACKED if i["stacked"] else T.COLUMN_CLUSTERED))
        data = CategoryChartData()
        data.categories = i["labels"]
        size = len(i["labels"])
        for s in i["sets"]:
            data.add_series(s["name"], (s["data"] + [None] * size)[:size])
        chart = slide.shapes.add_chart(kind, *self.place(i), data).chart
        chart.font.size, chart.font.name = Pt(max(8, round(self.pt(12)))), FALLBACK_FONT
        chart.has_title = bool(i["title"])
        if i["title"]:
            chart.chart_title.text_frame.text = i["title"]
        round_ = i["kind"] in ("pie", "doughnut")
        chart.has_legend = i["legend"] and (round_ or any(s["name"] for s in i["sets"]))
        if chart.has_legend:
            chart.legend.position, chart.legend.include_in_layout = XL_LEGEND_POSITION.TOP, False
        if not round_:
            axis = chart.value_axis
            if i["min"] is not None:
                axis.minimum_scale = i["min"]
            if i["max"] is not None:
                axis.maximum_scale = i["max"]
            axis.major_gridlines.format.line.color.rgb = self.rgb([225, 228, 234, 1])
            if i["horizontal"]:
                chart.category_axis.reverse_order = True
        for s, series in zip(i["sets"], chart.plots[0].series):
            colors = [c for c in s["colors"] if c]
            if i["kind"] == "line":
                c = s["line"] or (colors or [[70, 120, 200, 1]])[0]
                series.smooth = False
                series.format.line.color.rgb = self.rgb(c)
                series.marker.format.fill.solid()
                series.marker.format.fill.fore_color.rgb = self.rgb(c)
                series.marker.format.line.color.rgb = self.rgb(c)
            elif len(colors) > 1:
                for n in range(size):
                    fill = series.points[n].format.fill
                    fill.solid()
                    fill.fore_color.rgb = self.rgb(colors[n % len(colors)])
            elif colors:
                series.format.fill.solid()
                series.format.fill.fore_color.rgb = self.rgb(colors[0])

    @staticmethod
    def rgb(c):
        """薄い色(半透明)は、白に重ねた色にする。"""
        from pptx.dml.color import RGBColor
        a = max(0.0, min(1.0, c[3]))
        return RGBColor(*(int(round(v * a + 255 * (1 - a))) for v in c[:3]))

    # ---- 1枚
    def add_slide(self, page):
        sw, sh = self.prs.slide_width, self.prs.slide_height
        self.k = min(sw / page["w"], sh / page["h"])
        if abs(page["h"] * self.k - sh) < sh * 0.02:         # ほぼ同じ比率なら、幅にぴったり合わせる
            self.k = sw / page["w"]
        self.dx = int((sw - page["w"] * self.k) / 2)
        self.dy = max(0, int((sh - page["h"] * self.k) / 2)) if not page["doc"] else 0
        slide = self.prs.slides.add_slide(self.prs.slide_layouts[TITLE_ONLY])
        bg = page.get("bg")
        if bg and (bg["grad"] or bg["fill"][3] > 0.01):
            from pptx.oxml import parse_xml
            node = parse_xml('<p:bg xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
                             'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"><p:bgPr><a:effectLst/></p:bgPr></p:bg>')
            node[0].insert(0, self.gradient(bg["grad"]) if bg["grad"] else self.solid(bg["fill"][:3] + [1]))
            slide._element.cSld.insert(0, node)
        items = in_paint_order(page["items"])
        heads = [i for i in items if i["t"] == "text" and i.get("head") and not i.get("list")]
        title_item = min(heads, key=lambda i: (i["head"], i["y"])) if heads else None
        title, used = slide.shapes.title, False
        n = 0
        while n < len(items):
            i = items[n]
            if i["t"] == "box":
                m = n + 1                                               # 片側だけの線は、箱とは別の図形になっている
                while m < len(items) and items[m].get("side") and items[m]["own"] == i["own"]:
                    m += 1
                after = items[m] if m < len(items) and not i.get("side") else None
                joined = (after and after["t"] == "text" and after.get("solo") and after["own"] == i["own"] and after is not title_item)
                self.add_box(slide, i, after if joined else None)      # 文字だけが入った箱は、文字入りの図形にする
                if joined:
                    items.pop(m)
            elif i["t"] == "text":
                is_title = i is title_item
                self.add_text(slide, i, title if is_title else None)
                used = used or is_title
            else:
                {"table": self.add_table, "img": self.add_picture, "chart": self.add_chart}[i["t"]](slide, i)
            n += 1
        if not used:
            title._element.getparent().remove(title._element)
        return slide


def build(pages: list[dict], path: Path, installed=(), title="") -> dict:
    """読み取った結果 → .pptx。{"slides", "pictures", "texts", "tables", "charts"} を返す。"""
    made = []
    for page in pages:
        made += paginate(page, page["w"] * 9 / 16) if page["doc"] else [page]
    made = [p for p in made if p["items"]]
    if not made:
        raise ConvertError("HTML の中に、スライドにできる内容が見つかりませんでした")
    ratios = [p["w"] / p["h"] for p in made if not p["doc"]]
    ratio = statistics.median(ratios) if ratios else 16 / 9
    if not 0.6 <= ratio <= 2.2 or abs(ratio - 16 / 9) < 0.04:
        ratio = 16 / 9
    deck = Deck(Fonts(installed), SLIDE_W if ratio >= 1 else SLIDE_W * 0.5625, (SLIDE_W if ratio >= 1 else SLIDE_W * 0.5625) / ratio)
    for page in made:
        deck.add_slide(page)
    deck.prs.core_properties.title = title
    deck.prs.core_properties.author = ""
    deck.prs.save(str(path))
    kinds = [i["t"] for p in made for i in p["items"]]
    return {"slides": len(made), "pictures": kinds.count("img"), "texts": kinds.count("text"),
            "tables": kinds.count("table"), "charts": kinds.count("chart")}


# ---------------------------------------------------------------- HTML を表示して読み取る(QtWebEngine)
class Reader:
    def __init__(self):
        from PySide6.QtCore import Qt
        from PySide6.QtWebEngineCore import QWebEnginePage, QWebEngineProfile, QWebEngineSettings
        from PySide6.QtWebEngineWidgets import QWebEngineView

        class Page(QWebEnginePage):
            """資料を読むだけ。ダイアログ・別窓・ほかのページへの移動はさせない。"""
            started = False

            def javaScriptAlert(self, *_a):  # noqa: N802
                pass

            def javaScriptConfirm(self, *_a):  # noqa: N802
                return False

            def javaScriptPrompt(self, *_a):  # noqa: N802
                return False, ""

            def javaScriptConsoleMessage(self, *_a):  # noqa: N802
                pass

            def createWindow(self, _kind):  # noqa: N802
                return None

            def acceptNavigationRequest(self, _url, _kind, main_frame):  # noqa: N802
                if main_frame and self.started:
                    return False
                self.started = self.started or main_frame
                return True

        self.profile = QWebEngineProfile()                    # 名前なし = 履歴も Cookie も残さない
        self.view = QWebEngineView()
        self.page = Page(self.profile, self.view)
        s = self.page.settings()
        s.setAttribute(QWebEngineSettings.WebAttribute.LocalContentCanAccessRemoteUrls, True)
        s.setAttribute(QWebEngineSettings.WebAttribute.LocalContentCanAccessFileUrls, False)
        s.setAttribute(QWebEngineSettings.WebAttribute.ShowScrollBars, False)
        self.view.setPage(self.page)
        self.view.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        self.view.resize(VIEW_W * SHARP, VIEW_H * SHARP)
        self.page.setZoomFactor(SHARP)
        self.view.show()

    @staticmethod
    def pause(seconds):
        from PySide6.QtCore import QEventLoop, QTimer
        loop = QEventLoop()
        QTimer.singleShot(int(seconds * 1000), loop.quit)
        loop.exec()

    def js(self, code, timeout=60.0):
        from PySide6.QtCore import QEventLoop, QTimer
        loop, box = QEventLoop(), []

        def done(value):
            box.append(value)
            loop.quit()

        self.page.runJavaScript(code, 0, done)
        QTimer.singleShot(int(timeout * 1000), loop.quit)
        if not box:
            loop.exec()
        if not box:
            raise ConvertError("HTML の読み取りが時間内に終わりませんでした")
        return box[0]

    def call(self, name, *args):
        """html_pptx.js の関数を呼ぶ。中で落ちたら、理由を持って戻る。"""
        out = self.js(f"(()=>{{try{{return '+'+(__hp.{name}({','.join(json.dumps(a) for a in args)})||'null')}}"
                      "catch(e){return '-'+e+' '+(e.stack||'')}})()")
        if not isinstance(out, str) or out[0] != "+":
            raise ConvertError(f"HTML を読み取れませんでした（{name}: {str(out)[1:300]}）")
        return json.loads(out[1:])

    def load(self, path: Path):
        from PySide6.QtCore import QUrl
        state = []
        self.page.loadFinished.connect(state.append)
        self.page.setUrl(QUrl.fromLocalFile(str(path)))
        t = time.monotonic()
        while not state and time.monotonic() - t < LOAD_TIMEOUT:
            self.pause(0.05)
        self.page.setZoomFactor(SHARP)
        # 書体の読み込みと、グラフの描画・動きが落ち着くのを待つ
        self.pause(0.6)
        for _ in range(40):
            if self.js("document.readyState!=='loading'&&(!document.fonts||document.fonts.status==='loaded')"):
                break
            self.pause(0.1)
        self.pause(0.9)
        self.js((HERE / "html_pptx.js").read_text(encoding="utf-8") + "\n;0")

    def _grab(self):
        import numpy as np
        from PySide6.QtGui import QImage
        img = self.view.grab().toImage().convertToFormat(QImage.Format.Format_RGB888)
        a = np.frombuffer(img.constBits(), np.uint8).reshape(img.height(), img.bytesPerLine())[:, :img.width() * 3]
        return a.reshape(img.height(), img.width(), 3).copy()

    def _tone(self, item, tone, dx, dy):
        """要素だけを、白か黒の地に出して撮る。描き終わるまで待つ。"""
        self.call("shot", item["id"], item["whole"], tone)
        rect = self.call("move", item["id"], dx, dy)
        want = 255 if tone == "w" else 0
        inside = rect["x"] <= 2 and rect["y"] <= 2 and rect["x"] + rect["w"] >= VIEW_W - 2 and rect["y"] + rect["h"] >= VIEW_H - 2
        last = None
        for _ in range(30):
            self.pause(0.03)
            shot = self._grab()
            corners = [shot[0, 0], shot[0, -1], shot[-1, 0], shot[-1, -1]]
            if inside:
                if last is not None and (shot == last).all():
                    break
            elif any((abs(c.astype(int) - want) < 3).all() for c in corners) and last is not None and (shot == last).all():
                break
            last = shot
        return shot, rect

    def picture(self, item) -> bytes:
        """要素を、透明つきの PNG にする。白地と黒地で撮り、差から透け具合を求める。"""
        import numpy as np
        from PIL import Image
        w, h = min(item["w"], 6000), min(item["h"], 6000)
        out = np.zeros((max(1, round(h * SHARP)), max(1, round(w * SHARP)), 4), np.uint8)
        dy = 0.0
        while dy < h - 0.5:
            dx = 0.0
            while dx < w - 0.5:
                white, rect = self._tone(item, "w", dx, dy)
                black, rect2 = self._tone(item, "b", dx, dy)
                # 要素の (0,0) が、撮った画像のどこにあるか
                ox, oy = round(rect["x"] * SHARP), round(rect["y"] * SHARP)
                x0, y0 = max(0, -ox), max(0, -oy)
                x1, y1 = min(out.shape[1], white.shape[1] - ox), min(out.shape[0], white.shape[0] - oy)
                if x1 > x0 and y1 > y0:
                    a = white[y0 + oy:y1 + oy, x0 + ox:x1 + ox].astype(np.float32)
                    b = black[y0 + oy:y1 + oy, x0 + ox:x1 + ox].astype(np.float32)
                    alpha = np.clip(255 - (a - b).mean(axis=2), 0, 255)
                    rgb = np.clip(b * 255 / np.maximum(alpha, 1)[..., None], 0, 255)
                    out[y0:y1, x0:x1] = np.dstack([rgb, alpha]).astype(np.uint8)
                dx += VIEW_W
            dy += VIEW_H
        self.call("shot", 0, False, "")
        if not out[..., 3].any():
            return b""
        buf = io.BytesIO()
        Image.fromarray(out, "RGBA").save(buf, "PNG", optimize=True)
        return buf.getvalue()

    def read(self, path: Path, progress=lambda done, total: None):
        self.load(path)
        info = self.call("prepare")
        total = max(1, info["slides"])
        pages = []
        for n in range(total):
            progress(n, total)
            self.call("show", n)
            self.pause(0.15)
            page = self.call("extract", n)
            for item in page["items"]:
                if item["t"] == "img":
                    item["png"] = self.picture(item)
            page["items"] = [i for i in page["items"] if i["t"] != "img" or i["png"]]
            pages.append(page)
        return pages, info["title"]


def convert(source: Path, out: Path | None = None, folder: Path | None = None, progress=lambda done, total: None):
    """HTML ファイル → .pptx。(保存先, 数えた結果) を返す。QApplication は呼ぶ側が作る。"""
    from PySide6.QtGui import QFontDatabase
    reader = Reader()
    pages, title = reader.read(source, progress)
    label = title or next((p["label"] for p in pages if p.get("label")), "") or "HTMLから作成"
    path = out or free_path(folder or source.parent, label if folder else source.stem)
    try:
        info = build(pages, path, QFontDatabase.families(), title)
    except PermissionError as e:
        raise ConvertError(f"保存できませんでした。同じ名前のファイルを開いていないか確かめてください\n{path}") from e
    reader.view.close()
    return path, info


# ---------------------------------------------------------------- 入口
def read_clipboard(clipboard):
    """("file", パス) / ("html", 文字列) / None。"""
    mime = clipboard.mimeData()
    if mime is None:
        return None
    for url in mime.urls() if mime.hasUrls() else []:
        if url.isLocalFile() and url.toLocalFile().lower().endswith((".html", ".htm", ".xhtml")):
            return "file", Path(url.toLocalFile())
    html = pick_html(mime.text()) if mime.hasText() else ""
    if html:
        return "html", wrap_html(html)
    if mime.hasHtml():                                        # 画面の表示をそのままコピーしたとき(表など)
        body = re.search(r"<!--StartFragment-->(.*?)<!--EndFragment-->", mime.html(), re.S)
        body = body.group(1) if body else mime.html()
        if _TAGS.search(body):
            return "html", wrap_html(body)
    return None


def downloads() -> Path:
    from PySide6.QtCore import QStandardPaths
    path = Path(QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DownloadLocation) or Path.home())
    return path if path.is_dir() else Path.home()


def tell(message: str) -> None:
    """常駐の通知で知らせる。常駐がいなければ標準出力だけ。"""
    if sys.stdout:
        print(message, flush=True)
    try:
        import traytools_send
        traytools_send._exchange("notify", [message], traytools_send.RESPONSE_TIMEOUT)
    except Exception:  # noqa: BLE001  知らせられなくても、変換は終わっている
        pass


def has_app(suffix: str) -> bool:
    """この拡張子を開くアプリがあるか(「アプリを選んでください」の窓は、無いものとして扱う)。"""
    import ctypes
    buf, size = ctypes.create_unicode_buffer(1024), ctypes.c_uint(1024)
    if ctypes.windll.shlwapi.AssocQueryStringW(0, 2, suffix, "open", buf, ctypes.byref(size)) != 0:
        return False
    return bool(buf.value) and "openwith" not in buf.value.lower()


def open_result(path: Path) -> None:
    """できたファイルを開く。PowerPoint などが無い PC では、保存したフォルダを開いて場所を見せる。"""
    try:
        if has_app(path.suffix):
            os.startfile(str(path))
        else:
            import subprocess
            subprocess.Popen(f'explorer.exe /select,"{path}"')
    except OSError:
        pass                                                  # 開けなくても、保存は終わっている(通知に場所が出ている)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="HTML を、編集できる PowerPoint にする")
    ap.add_argument("source", nargs="?", help="HTML ファイル")
    ap.add_argument("--clipboard", action="store_true", help="コピーした HTML(またはHTMLファイル)を使う")
    ap.add_argument("-o", "--output")
    ap.add_argument("--no-open", action="store_true", help="できたファイルを開かない")
    a = ap.parse_args(argv)
    os.environ["QT_ENABLE_HIGHDPI_SCALING"] = "0"             # 画面の拡大率に関係なく、同じ大きさで読む
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication(sys.argv[:1])
    app.setQuitOnLastWindowClosed(False)
    temp = None
    try:
        folder = None
        if a.clipboard:
            got = read_clipboard(app.clipboard())
            if got is None:
                raise ConvertError("コピーした内容に HTML が見つかりません。Copilot の HTML のコードをコピーしてから、もう一度押してください")
            if got[0] == "file":
                source = got[1]
            else:
                handle, name = tempfile.mkstemp(suffix=".html", prefix="traytools-html-")
                temp = source = Path(name)
                with os.fdopen(handle, "w", encoding="utf-8") as f:
                    f.write(got[1])
                folder = downloads()
        elif a.source:
            source = Path(a.source).resolve()
        else:
            ap.error("HTML ファイルか --clipboard を指定してください")
        if not source.is_file():
            raise ConvertError(f"ファイルが見つかりません\n{source}")
        path, info = convert(source, Path(a.output).resolve() if a.output else None, folder)
        note = f"画像にした部分 {info['pictures']} か所" if info["pictures"] else "すべて編集できる形です"
        tell(f"PowerPoint を作りました（{info['slides']}枚・{note}）\n{path}")
        if not a.no_open:
            open_result(path)
        return 0
    except ConvertError as e:
        tell(f"PowerPoint にできませんでした\n{e}")
        return 1
    except Exception as e:  # noqa: BLE001  窓が無いので、黙って消えないよう必ず知らせる
        tell(f"PowerPoint にできませんでした\n{type(e).__name__}: {e}")
        if sys.stderr:
            import traceback
            traceback.print_exc()
        return 1
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)


if __name__ == "__main__":
    code = main()
    if sys.stdout:
        sys.stdout.flush()
    os._exit(code)                                            # WebEngine の後片付けで止まらないように
