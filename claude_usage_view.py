# claude_usage_view.py
# 進捗パネルの「利用枠」の行の絵。中身は claude_usage.build の結果をそのまま受け取る。
#   広げた姿: 5時間枠の折れ線(線の色は主に使ったモデル。点線は上限までの予測) +
#             モデルの内訳 + 週間枠のバー(白い縦線は今日までの目安)
#   たたんだ姿: 「5時間 約52%・03:27ごろ上限」の1行
from PySide6.QtCore import QPointF, QRect, QRectF, Qt
from PySide6.QtGui import QColor, QFontMetrics, QPainter, QPen, QPolygonF

import claude_usage as cu

HEIGHT = 128
COLLAPSED_HEIGHT = 24
GRAPH_TOP, GRAPH_H = 25, 44
TOGGLE = 12

TEXT = QColor(241, 239, 232)
SUBTEXT = QColor(180, 178, 169)
TRACK = QColor(68, 68, 65)
LINE = QColor(107, 107, 103)
LIMIT = QColor(226, 75, 74)
IDLE = QColor(135, 135, 135)
STATE_COLORS = {cu.GRAY: QColor(150, 150, 145), cu.EASY: QColor(130, 185, 70),
                cu.ON_PACE: QColor(90, 165, 235), cu.OVER: QColor(239, 160, 60),
                cu.NEAR: QColor(240, 90, 90)}
MODEL_COLORS = {"opus": QColor(152, 135, 239), "sonnet": QColor(0, 184, 148),
                "haiku": QColor(238, 127, 172), "fable": QColor(242, 200, 60),
                cu.OTHER: IDLE}
MODEL_NAMES = {"opus": "Opus", "sonnet": "Sonnet", "haiku": "Haiku", "fable": "Fable",
               cu.OTHER: "その他"}


def height(collapsed) -> int:
    return COLLAPSED_HEIGHT if collapsed else HEIGHT


def toggle_rect(rect) -> QRect:
    """たたむ／ひろげるの印。ほかの行の ✕ と同じ右端に置く。"""
    return QRect(rect.right() - 6 - TOGGLE + 1, rect.top() + 6, TOGGLE, TOGGLE)


def _alpha(color, value):
    out = QColor(color)
    out.setAlpha(value)
    return out


def _paint_toggle(p, rect, collapsed, hover):
    box = QRectF(toggle_rect(rect))
    pen = QPen(TEXT if hover else SUBTEXT, 1.4)
    pen.setCapStyle(Qt.RoundCap)
    p.setPen(pen)
    x, y = box.center().x(), box.center().y()
    d = 1.8 if collapsed else -1.8   # たたんでいれば上向き(上へ広がる)、広げていれば下向き
    p.drawLine(QPointF(x - 3.5, y + d), QPointF(x, y - d))
    p.drawLine(QPointF(x, y - d), QPointF(x + 3.5, y + d))


def paint(p, rect, snapshot, collapsed, hover, name_font, sub_font):
    left, right = rect.left() + 6, rect.right() - 6
    five = snapshot["five"]
    color = STATE_COLORS[five["state"]]
    p.setFont(name_font)
    fm = QFontMetrics(name_font)
    _paint_toggle(p, rect, collapsed, hover)
    inner = right - TOGGLE - 6
    if collapsed:
        p.setPen(Qt.NoPen)
        p.setBrush(color)
        p.drawEllipse(QRectF(left, rect.center().y() - 3, 7, 7))
        p.setPen(TEXT)
        p.drawText(QRect(left + 13, rect.top(), inner - left - 13, rect.height()),
                   Qt.AlignVCenter | Qt.AlignLeft,
                   fm.elidedText(cu.one_line(snapshot), Qt.ElideRight, inner - left - 13))
        return
    head = QRect(left, rect.top() + 3, inner - left, fm.height())
    p.setPen(TEXT)
    p.drawText(head, Qt.AlignVCenter | Qt.AlignLeft, "5時間 " + cu.percent_text(five))
    p.setPen(color)
    p.drawText(head, Qt.AlignVCenter | Qt.AlignRight, cu.LABELS[five["state"]])
    _paint_graph(p, QRectF(left, rect.top() + GRAPH_TOP, right - left, GRAPH_H),
                 five, snapshot["at"], sub_font)
    _paint_shares(p, QRect(left, rect.top() + 90, right - left, 15), five, sub_font)
    _paint_week(p, QRect(left, rect.top() + 108, right - left, 17), snapshot["week"],
                name_font, sub_font)


def _paint_graph(p, area, five, now, font):
    length = five["end"] - five["start"]

    def xy(sec, percent):
        return QPointF(area.left() + area.width() * min(sec / length, 1),
                       area.bottom() - area.height() * min(percent, 100) / 100)
    p.setBrush(Qt.NoBrush)
    p.setPen(QPen(LIMIT, 1.4, Qt.DashLine))
    p.drawLine(area.topLeft(), area.topRight())
    p.setPen(QPen(LINE, 1))
    p.drawLine(area.bottomLeft(), area.topRight())
    p.drawLine(area.bottomLeft(), area.bottomRight())
    points = five["points"]
    for (t1, v1, _), (t2, v2, fam) in zip(points, points[1:]):
        a, b = xy(t1, v1), xy(t2, v2)
        color = MODEL_COLORS.get(fam, IDLE)
        if fam:
            p.setRenderHint(QPainter.Antialiasing, False)   # 隣の区間との継ぎ目を出さない
            p.setPen(Qt.NoPen)
            p.setBrush(_alpha(color, 75))
            p.drawPolygon(QPolygonF([QPointF(a.x(), area.bottom()), a, b,
                                     QPointF(b.x(), area.bottom())]))
            p.setBrush(color)
            p.drawRect(QRectF(a.x(), area.bottom() + 2, b.x() - a.x(), 4))
            p.setRenderHint(QPainter.Antialiasing, True)
        pen = QPen(color, 2)
        pen.setCapStyle(Qt.RoundCap)
        p.setPen(pen)
        p.drawLine(a, b)
    here = xy(now - five["start"], five["percent"])
    hit = five["hit"]
    warn = STATE_COLORS[cu.OVER if five["state"] != cu.NEAR else cu.NEAR]
    if hit:
        top = xy(hit - five["start"], 100)
        p.setPen(QPen(warn, 2, Qt.DotLine))
        p.drawLine(here, top)
        p.setPen(QPen(warn, 1))
        p.drawLine(top, QPointF(top.x(), area.bottom()))
    p.setPen(QPen(QColor(44, 44, 42), 2))
    p.setBrush(TEXT)
    p.drawEllipse(here, 4, 4)

    # 時刻。大事な順に置き、重なるものは出さない
    p.setFont(font)
    fm = QFontMetrics(font)
    taken = []

    def label(text, x, color):
        w = fm.horizontalAdvance(text)
        x = min(max(x, area.left()), area.right() - w)
        if any(x < b + 4 and a < x + w + 4 for a, b in taken):
            return
        taken.append((x, x + w))
        p.setPen(color)
        p.drawText(QRectF(x, area.bottom() + 7, w + 2, 14), Qt.AlignVCenter | Qt.AlignLeft, text)
    if hit:
        text = "上限 " + cu.clock(hit)
        x = area.left() + area.width() * (hit - five["start"]) / length
        label(text, x - fm.horizontalAdvance(text) + 12, warn)
    label(cu.clock(five["end"]), area.right(), SUBTEXT)
    label(cu.clock(five["start"]), area.left(), SUBTEXT)
    label("いま", here.x() - fm.horizontalAdvance("いま") / 2, SUBTEXT)


def _paint_shares(p, rect, five, font):
    p.setFont(font)
    fm = QFontMetrics(font)
    x = rect.left()
    for fam, share in five["shares"][:3]:
        if round(share * 100) < 1:
            continue
        text = f"{MODEL_NAMES[fam]} {share * 100:.0f}%"
        p.setPen(Qt.NoPen)
        p.setBrush(MODEL_COLORS[fam])
        p.drawRoundedRect(QRectF(x, rect.center().y() - 3, 8, 8), 2, 2)
        p.setPen(SUBTEXT)
        w = fm.horizontalAdvance(text)
        p.drawText(QRect(x + 12, rect.top(), w + 2, rect.height()),
                   Qt.AlignVCenter | Qt.AlignLeft, text)
        x += w + 22
    if five["state"] == cu.GRAY:
        return   # 始まってすぐのペースは当てにならない
    text = f"1時間に +{five['rate_hour']:.0f}%"
    if rect.right() - fm.horizontalAdvance(text) > x:
        p.setPen(SUBTEXT)
        p.drawText(rect, Qt.AlignVCenter | Qt.AlignRight, text)


def _paint_week(p, rect, week, name_font, sub_font):
    p.setFont(name_font)
    fm = QFontMetrics(name_font)
    p.setPen(TEXT)
    if week is None:
        p.drawText(rect, Qt.AlignVCenter | Qt.AlignLeft, "週間 まだ分かりません")
        return
    name = "週間 " + cu.percent_text(week)
    p.drawText(rect, Qt.AlignVCenter | Qt.AlignLeft, name)
    color = STATE_COLORS[week["state"]]
    text = (cu.day_clock(week["hit"]).split(" ")[0] + "ごろ上限" if week["hit"]
            else cu.LABELS[week["state"]])
    p.setFont(sub_font)
    p.setPen(color)
    p.drawText(rect, Qt.AlignVCenter | Qt.AlignRight, text)
    x1 = rect.left() + fm.horizontalAdvance(name) + 10
    x2 = rect.right() - QFontMetrics(sub_font).horizontalAdvance(text) - 10
    if x2 - x1 < 20:
        return
    y = rect.center().y() - 2
    p.setPen(Qt.NoPen)
    p.setBrush(TRACK)
    p.drawRoundedRect(QRectF(x1, y, x2 - x1, 6), 3, 3)
    p.setBrush(color)
    p.drawRoundedRect(QRectF(x1, y, (x2 - x1) * min(week["percent"], 100) / 100, 6), 3, 3)
    p.setBrush(TEXT)
    p.drawRect(QRectF(x1 + (x2 - x1) * min(week["elapsed"], 1) - 1, y - 3, 2, 12))
