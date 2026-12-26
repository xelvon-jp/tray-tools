# filer_look.py
# あっふの見た目の部品。filer.py から使う。
#   - テーマ(settings.json の filer.theme)。既定の "classic" はあふｗに寄せた今までの見た目で、
#     何も変えない。"modern_dark" / "modern_light" は行間・種類の絵・角丸の選択行が付く
#   - 種類の絵(Windows に入っている絵文字フォントを使う。無い環境では何も描かない)
#   - Ctrl+Enter のメニューの描画(PanelMenu の中身)
import functools
import os

from PySide6.QtCore import QRect, QRectF, QSize, Qt
from PySide6.QtGui import (
    QColor, QFont, QFontDatabase, QFontMetrics, QImageReader, QPainter, QPen, QPixmap,
)
from PySide6.QtWidgets import QHBoxLayout, QLabel, QVBoxLayout, QWidget

CLASSIC = "classic"
THEME_LABELS = (
    (CLASSIC, "あふｗ風（今までどおり）"),
    ("modern_dark", "モダン（暗い）"),
    ("modern_light", "モダン（明るい）"),
)

_DARK = {
    "background": "#1b1d23", "text": "#e6e8ee", "directory": "#8ab4ff", "system": "#7d8290",
    "hidden": "#686d7a", "readonly": "#ff7aa8", "cursor": "#5b9dff", "cursor_inactive": "#454a57",
    "mark": "#4a3d18", "mark_end": "#4a3d18", "dialog_cursor": "#2c4a80", "dialog_border": "#3b3f4b",
    "header_active": "#2a3a5c", "header_active_text": "#ffffff",
    "header_inactive": "#23262e", "header_inactive_text": "#9aa0ae",
    "footer_text": "#969cab", "isearch": "#ffcf5c",
    "log_background": "#16181d", "log_text": "#c3c7d1", "stash_background": "#1d3527",
    "status_background": "#23262e", "status_text": "#c3c7d1",
    "fkey_background": "#262932", "fkey_text": "#c3c7d1", "fkey_border": "#353945",
}
_LIGHT = {
    "background": "#fbfbfd", "text": "#1d2027", "directory": "#1a56c4", "system": "#747986",
    "hidden": "#8a8f9b", "readonly": "#c2185b", "cursor": "#2f6fe4", "cursor_inactive": "#c3c8d4",
    "mark": "#ffeeb8", "mark_end": "#ffeeb8", "dialog_cursor": "#cfe0ff", "dialog_border": "#c9cdd8",
    "header_active": "#d7e4ff", "header_active_text": "#12305f",
    "header_inactive": "#eceef3", "header_inactive_text": "#5d6371",
    "footer_text": "#646a78", "isearch": "#8a5a00",
    "log_background": "#f3f4f8", "log_text": "#343843", "stash_background": "#e2f4e6",
    "status_background": "#eceef3", "status_text": "#343843",
    "fkey_background": "#ffffff", "fkey_text": "#343843", "fkey_border": "#d3d7e0",
    "rating_5": "#8a1f6d", "rating_5_bg": "#fbdcf1", "rating_4": "#174a94", "rating_4_bg": "#d9e7ff",
    "rating_3": "#7a5200", "rating_3_bg": "#ffebbd", "rating_reject": "#a32020",
    "rating_reject_bg": "#ffdcdc", "rating_other": "#555b68", "rating_other_bg": "#e4e6ec",
    "rating_done": "#1d8a3c", "rating_accent": "#d99a00",
}
THEMES = {CLASSIC: {}, "modern_dark": _DARK, "modern_light": _LIGHT}
MODERN_FONTS = ["Yu Gothic UI", "Segoe UI", "Hiragino Sans"]


def theme_of(section) -> str:
    name = section.get("theme") if isinstance(section, dict) else None
    return name if name in THEMES else CLASSIC


def is_modern(theme: str) -> bool:
    return theme != CLASSIC


def row_padding(theme: str, font_height: int) -> int:
    """行の高さに足す余白(px)。あふｗ風は 0(行間を空けない)。"""
    return max(4, round(font_height * 0.12)) if is_modern(theme) else 0


def _luminance(color: QColor) -> float:
    def channel(v):
        return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4
    return (0.2126 * channel(color.redF()) + 0.7152 * channel(color.greenF())
            + 0.0722 * channel(color.blueF()))


def contrast(a: str, b: str) -> float:
    high, low = sorted((_luminance(QColor(a)), _luminance(QColor(b))), reverse=True)
    return (high + 0.05) / (low + 0.05)


@functools.lru_cache(maxsize=512)
def readable(color: str, background: str, minimum: float = 4.0) -> str:
    """background の上で読める濃さに寄せた色。濃紺の地で選んだ拡張子の色を、明るいテーマでも
    色合いを保ったまま読めるようにする。もともと読める色はそのまま。"""
    if contrast(color, background) >= minimum:
        return color
    q = QColor(color)
    hue, sat, light, _a = q.getHslF()
    step = -0.04 if _luminance(QColor(background)) > 0.4 else 0.04
    while 0.0 < light < 1.0 and contrast(q.name(), background) < minimum:
        light = min(1.0, max(0.0, light + step))
        q = QColor.fromHslF(max(hue, 0.0), sat, light)
    return q.name()


# ---------------------------------------------------------------
# 種類の絵
# ---------------------------------------------------------------
_ICON_FONTS = ("Segoe Fluent Icons", "Segoe MDL2 Assets")
_GLYPHS = {
    "folder": "\ue8b7", "up": "\ue74a", "image": "\ue8b9", "video": "\ue8b2", "audio": "\ue8d6",
    "text": "\ue8a5", "code": "\ue943", "archive": "\uf012", "sheet": "\ue80a", "slides": "\ue8a1",
    "pdf": "\uea90", "app": "\ue756", "link": "\ue71b", "file": "\ue7c3",
    "view": "\ue890", "edit": "\ue70f", "open": "\ue8a7", "shell": "\ue756", "info": "\ue946",
    "play": "\ue768", "slideshow": "\ue786", "magic": "\ue790", "undo": "\ue7a7", "locate": "\ue838",
    "tool": "\ue8a7", "settings": "\ue713", "add": "\ue710", "web": "\ue774",
}
_KINDS = {
    "image": "jpg jpeg png gif bmp webp heic heif tif tiff ico svg psd raw cr2 cr3 nef arw dng",
    "video": "mp4 mov mkv avi webm wmv m4v mpg mpeg ts mts",
    "audio": "mp3 m4a wav flac ogg opus aac wma",
    "archive": "zip 7z rar tar gz xz bz2 lzh cab iso",
    "sheet": "xls xlsx xlsm csv tsv ods",
    "slides": "ppt pptx pptm odp",
    "pdf": "pdf",
    "text": "txt md log doc docx rtf ini cfg conf",
    "code": "py js ts jsx tsx html htm css json xml yaml yml toml c h cpp cs java go rs rb php sh "
            "ps1 bat cmd sql vbs ino scad",
    "app": "exe msi com appx dll",
    "link": "lnk url",
}
_KIND_OF_EXT = {ext: kind for kind, exts in _KINDS.items() for ext in exts.split()}
_KIND_HUES = {
    "folder": ("#f2b84b", "#c98a00"), "up": ("#969cab", "#646a78"), "image": ("#5cc8a8", "#0f8a68"),
    "video": ("#b794f6", "#7440cf"), "audio": ("#f48fb1", "#c2356b"), "archive": ("#d9a066", "#94581a"),
    "sheet": ("#66c57f", "#1d7f3b"), "slides": ("#f59a6b", "#bf4d14"), "pdf": ("#f47c7c", "#c62828"),
    "text": ("#a9b4c8", "#56627a"), "code": ("#7cc5e8", "#14749f"), "app": ("#8fa3ff", "#3f54c4"),
    "link": ("#8ab4ff", "#1a56c4"), "file": ("#8b91a0", "#7b8190"),
}


@functools.lru_cache(maxsize=1)
def icon_family() -> str:
    families = set(QFontDatabase.families())
    return next((f for f in _ICON_FONTS if f in families), "")


def icon_font(px: int):
    """絵のフォント。使えなければ None。"""
    family = icon_family()
    if not family:
        return None
    font = QFont(family)
    font.setPixelSize(max(8, px))
    return font


def kind_of(name: str, is_dir: bool = False, is_parent: bool = False) -> str:
    if is_parent:
        return "up"
    if is_dir:
        return "folder"
    return _KIND_OF_EXT.get(os.path.splitext(name)[1][1:].lower(), "file")


def kind_color(kind: str, background: str) -> str:
    return _KIND_HUES[kind][1 if _luminance(QColor(background)) > 0.4 else 0]


def draw_glyph(painter, rect, name: str, color: str, px: int) -> None:
    font = icon_font(px)
    if font is None:
        return
    painter.save()
    painter.setFont(font)
    painter.setPen(QColor(color))
    painter.drawText(rect, Qt.AlignCenter, _GLYPHS.get(name, _GLYPHS["file"]))
    painter.restore()


# ---------------------------------------------------------------
# モダンの行
# ---------------------------------------------------------------
def icon_width(theme: str, font_height: int) -> int:
    return round(font_height * 1.35) if is_modern(theme) and icon_family() else 0


def paint_row_back(painter, rect, view_width: int, colors, marked: bool, cursor: bool,
                   active: bool) -> None:
    """選択行・マーク行の地。列ごとに呼ばれるので、行全体の角丸の一部として塗る。"""
    if not (marked or cursor):
        return
    painter.save()
    painter.setClipRect(rect)
    painter.setRenderHint(QPainter.Antialiasing)
    row = QRectF(3, rect.top() + 1, view_width - 6, rect.height() - 2)
    painter.setPen(Qt.NoPen)
    if marked:
        painter.setBrush(QColor(colors["mark"]))
        painter.drawRoundedRect(row, 6, 6)
    if cursor:
        if active and not marked:
            painter.setBrush(QColor(colors["dialog_cursor"]))
            painter.drawRoundedRect(row, 6, 6)
        painter.setBrush(Qt.NoBrush)
        painter.setPen(QPen(QColor(colors["cursor" if active else "cursor_inactive"]), 1.5))
        painter.drawRoundedRect(row.adjusted(0.75, 0.75, -0.75, -0.75), 6, 6)
    painter.restore()


# ---------------------------------------------------------------
# Ctrl+Enter のメニュー
# ---------------------------------------------------------------
_COMMAND_GLYPHS = {
    "EXCD": "folder", "EDIT": "edit", "TEDIT": "edit", "SHELL": "shell", "PROPERTY": "info",
    "VIEW": "view", "OPEN": "open", "PLAY": "play", "SLIDESHOW": "slideshow",
    "SLIDESHOWLIST": "slideshow",
    "AUTOCOLOR": "magic", "AUTOCOLORUNDO": "undo",
}
_VALUE_GLYPHS = {"box_open": "web", "register_launcher": "add", "edit": "settings"}
PANEL_ICON = 38         # 絵の列の幅
PANEL_KEY = 46          # キーの列の幅


def menu_glyph(value) -> str:
    """メニューの項目の絵の名前。value は filer_extmenu.MenuLine か、内蔵の操作の組。"""
    if isinstance(value, tuple):
        return _VALUE_GLYPHS.get(value[0], "tool")
    command = getattr(value, "command", "") or ""
    if command.startswith("&"):
        return _COMMAND_GLYPHS.get(command[1:].split(" ", 1)[0].upper(), "tool")
    return "locate" if command.lower().startswith("explorer") else "tool"


def panel_style(colors, accent: str) -> str:
    c = colors
    return (f"QMenu {{ background-color: {c['background']}; color: {c['text']};"
            f" border: 1px solid {accent}; padding: 0px 0px 4px 0px; font-size: 12pt; }}"
            f"QMenu::item {{ padding: 5px {PANEL_KEY + 8}px 5px {PANEL_ICON}px; }}"
            f"QMenu::separator {{ height: 22px; }}")


def paint_panel(menu, colors, accent: str) -> None:
    """メニュー全体を描く。行の並び・大きさ・選択は QMenu のものをそのまま使う。"""
    painter = QPainter(menu)
    painter.setRenderHint(QPainter.Antialiasing)
    c = colors
    painter.fillRect(menu.rect(), QColor(c["background"]))
    painter.setPen(QPen(QColor(accent), 1))
    painter.drawRect(menu.rect().adjusted(0, 0, -1, -1))
    body = QFont(menu.font())
    body.setPointSize(12)
    small = QFont(body)
    small.setPointSize(9)
    current = menu.activeAction()
    for action in menu.actions():
        rect = menu.actionGeometry(action)
        if not rect.isValid() or action.property("filer_panel_widget"):
            continue
        if action.isSeparator():
            title = action.property("filer_heading") or ""
            painter.setFont(small)
            left = rect.left() + 12
            if title:
                painter.setPen(QColor(c["footer_text"]))
                painter.drawText(rect.adjusted(12, 0, 0, 0), Qt.AlignVCenter, title)
                left += QFontMetrics(small).horizontalAdvance(title) + 10
            painter.setPen(QPen(QColor(c["dialog_border"]), 1))
            painter.drawLine(left, rect.center().y(), rect.right() - 12, rect.center().y())
            continue
        if action is current:
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(c["dialog_cursor"]))
            painter.drawRoundedRect(QRectF(rect.adjusted(5, 1, -5, -1)), 6, 6)
        icon = QRect(rect.left() + 8, rect.top(), PANEL_ICON - 8, rect.height())
        color = c["cursor"] if action is current else c["footer_text"]
        draw_glyph(painter, icon, action.property("filer_glyph") or "tool",
                   readable(color, c["dialog_cursor"] if action is current else c["background"], 3.0), 16)
        painter.setFont(body)
        painter.setPen(QColor(c["text"]))
        painter.drawText(rect.adjusted(PANEL_ICON + 4, 0, -PANEL_KEY, 0),
                         Qt.AlignVCenter | Qt.TextSingleLine, action.property("filer_label") or "")
        cap = QRectF(rect.right() - 36, rect.center().y() - 10, 22, 21)
        painter.setPen(QPen(QColor(c["dialog_border"]), 1))
        painter.setBrush(QColor(c["background"]))
        painter.drawRoundedRect(cap, 5, 5)
        painter.setFont(small)
        painter.setPen(QColor(c["text"]))
        painter.drawText(cap, Qt.AlignCenter, action.property("filer_menu_key") or "")
    painter.end()


class PanelHeader(QWidget):
    """メニューの頭。対象の名前・大きさと日時・画像なら小さな絵。"""

    THUMB = QSize(72, 54)

    def __init__(self, panel, colors, parent=None):
        super().__init__(parent)
        accent = panel["accent"]
        self.setAttribute(Qt.WA_StyledBackground)
        self.setObjectName("panelHeader")
        self.setStyleSheet(f"#panelHeader {{ background-color: {accent}; }}"
                           " QLabel { color: #ffffff; background: transparent; }")
        row = QHBoxLayout(self)
        row.setContentsMargins(10, 8, 12, 8)
        row.setSpacing(10)
        self.picture = QLabel()
        self.picture.setAlignment(Qt.AlignCenter)
        glyph = QPixmap(64, 64)
        glyph.setDevicePixelRatio(2)
        glyph.fill(Qt.transparent)
        painter = QPainter(glyph)
        draw_glyph(painter, QRect(0, 0, 32, 32), panel.get("glyph", "file"), "#ffffff", 24)
        painter.end()
        self.picture.setPixmap(glyph)
        row.addWidget(self.picture)
        text = QVBoxLayout()
        text.setSpacing(1)
        font = QFont(self.font())
        font.setPointSize(11)
        font.setBold(True)
        name = QLabel()
        name.setTextFormat(Qt.PlainText)
        name.setFont(font)
        name.setText(QFontMetrics(font).elidedText(panel["title"], Qt.ElideMiddle, 300))
        text.addWidget(name)
        if panel.get("info"):
            font = QFont(font)
            font.setPointSize(9)
            font.setBold(False)
            info = QLabel(panel["info"])
            info.setTextFormat(Qt.PlainText)
            info.setFont(font)
            text.addWidget(info)
        row.addLayout(text, 1)
        self.has_thumb = False
        if panel.get("image"):
            self.set_image(panel["image"])

    def set_image(self, path: str) -> None:
        image = read_thumb(path, self.THUMB)
        if not image.isNull():
            self.picture.setPixmap(QPixmap.fromImage(image))
            self.has_thumb = True


def read_thumb(path: str, size: QSize):
    """小さく読む。JPEG は縮めながら読めるので、大きな写真でも数十ミリ秒で済む。"""
    reader = QImageReader(path)
    reader.setAutoTransform(True)
    full = reader.size()
    if full.isValid():
        rotated = bool(reader.transformation().value & 4)       # 90度回っている写真
        box = QSize(size.height(), size.width()) if rotated else size
        reader.setScaledSize(full.scaled(box, Qt.KeepAspectRatio))
    return reader.read()


THUMB_EXTS = ("jpg", "jpeg", "png", "gif", "bmp", "webp")
THUMB_MAX_BYTES = 40 * 1024 * 1024


def inside_pane(anchor: QRect, pane: QRect, size: QSize, area: QRect) -> tuple:
    """メニューを出す位置(左上の x, y)。操作している側の窓の中に出す。

    反対側は別のフォルダなので、そちらへは出さない。横は、ファイル名の頭を
    隠しすぎないよう、メニューの左端を窓の左から8分の1の所に置く(幅が足りなければ左へ寄せる)。
    縦はカーソル行のすぐ下。下に入らなければカーソル行の上、それも無理なら
    画面に収まるところへ寄せる。"""
    x = max(pane.left(), min(pane.left() + pane.width() // 8,
                             pane.right() - 12 - size.width()))
    x = max(area.left(), min(x, area.right() - size.width()))
    bottom = min(area.bottom(), pane.bottom())
    y = anchor.bottom() + 3
    if y + size.height() > bottom:
        above = anchor.top() - 2 - size.height()
        y = (above if above >= max(area.top(), pane.top())
             else bottom - size.height())
    y = max(area.top(), min(y, area.bottom() - size.height()))
    return x, y
