# rapture_export.py
# 付箋の連番を、ほかの形で書き出す。
#   - PowerPoint(.pptx): 1枚を1スライドに、撮った順で。PowerPoint が無い PC でも作れる
#     (python-pptx がファイルを直接書く)。縦長の画像は読める大きさで複数のスライドに分ける
#   - 縦長の画像の分割: 文字の行を割らないよう、横一列が静かな(絵の変化が少ない)所で切る
#
# 画面・Qt の部品には触らない(絵の変換に QImage だけ使う)。付箋からは capture_window の
# 右クリックメニューで呼ぶ。
import io

import numpy as np

# スライドは 16:9(PowerPoint の既定。単位はインチ)
SLIDE_W, SLIDE_H = 13.333, 7.5
MARGIN = 0.3
BASE_DPI = 96.0
MAX_ENLARGE = 1.5       # 小さい絵を引き伸ばす上限(これより広げるとぼやける)

# 縦長と見なす比(高さ ÷ 幅)。スマホの画面(約2.2)は分けない。縦長キャプチャで
# 撮ったものは、もっと低くても分ける
LONG_RATIO = 2.5
SCROLLED_RATIO = 1.5
PIECE_RATIO = 0.75      # 分けるときの1枚の高さ(幅に対する比)
CUT_SEARCH = 0.25       # 切る場所を探す範囲(1枚の高さに対する比。手前側へ)


def is_long(width: int, height: int, scrolled: bool = False) -> bool:
    return width > 0 and height > width * (SCROLLED_RATIO if scrolled else LONG_RATIO)


def row_activity(array: np.ndarray) -> np.ndarray:
    """各行の横方向の変化の量。文字や絵の無い行はほぼ 0。"""
    gray = array[:, :, :3].astype(np.int16).sum(axis=2)
    if gray.shape[1] < 2:
        return np.zeros(gray.shape[0])
    return np.abs(np.diff(gray, axis=1)).mean(axis=1)


def cut_rows(activity, piece: int) -> list:
    """切る位置の一覧 [0, ..., 高さ]。

    piece 行ごとを目安に、手前 CUT_SEARCH の範囲でいちばん静かな帯の真ん中で
    切る。静かさが同じなら、目安に近い(下の)方を選ぶ。"""
    height = len(activity)
    piece = max(20, int(piece))
    cuts = [0]
    while height - cuts[-1] > piece * 1.15:     # 少しのはみ出しは最後の1枚に含める
        limit = cuts[-1] + piece
        low = limit - max(4, int(piece * CUT_SEARCH))
        part = np.asarray(activity[low:limit])
        quiet = part <= part.min() + 0.5
        # 静かな行の続き(帯)ごとに分け、いちばん太い帯の真ん中を選ぶ
        edges = np.flatnonzero(np.diff(np.concatenate(([0], quiet.astype(int), [0]))))
        bands = list(zip(edges[::2], edges[1::2]))
        best = max(bands, key=lambda b: (min(b[1] - b[0], 40), b[1]))
        cuts.append(low + (best[0] + best[1]) // 2 + 1)
    cuts.append(height)
    return cuts


def split_rows(array: np.ndarray, piece: int) -> list:
    """縦長の画像の配列を、上から順の (開始行, 終了行) に分ける。"""
    cuts = cut_rows(row_activity(array), piece)
    return list(zip(cuts, cuts[1:]))


def pptx_available() -> bool:
    import importlib.util
    return importlib.util.find_spec("pptx") is not None


def placement(width_px: int, height_px: int, dpr: float = 1.0) -> tuple:
    """スライドの中の (左, 上, 幅, 高さ)。単位はインチ。中央に、余白を残して収める。"""
    natural_w = width_px / (BASE_DPI * max(0.5, dpr))
    natural_h = height_px / (BASE_DPI * max(0.5, dpr))
    scale = min((SLIDE_W - MARGIN * 2) / natural_w,
                (SLIDE_H - MARGIN * 2) / natural_h, MAX_ENLARGE)
    w, h = natural_w * scale, natural_h * scale
    return (SLIDE_W - w) / 2, (SLIDE_H - h) / 2, w, h


def write_pptx(path, slides) -> int:
    """slides = [{"data": 画像のバイト列, "width", "height", "dpr", "name"}] を
    1枚1スライドで path へ書く。戻り値はスライドの数。"""
    from pptx import Presentation
    from pptx.util import Inches

    deck = Presentation()
    deck.slide_width, deck.slide_height = Inches(SLIDE_W), Inches(SLIDE_H)
    blank = deck.slide_layouts[6]
    count = 0
    for item in slides:
        slide = deck.slides.add_slide(blank)
        left, top, w, h = placement(item["width"], item["height"], item.get("dpr") or 1.0)
        picture = slide.shapes.add_picture(
            io.BytesIO(item["data"]), Inches(left), Inches(top), Inches(w), Inches(h))
        picture.name = item.get("name") or f"capture {count + 1}"
        count += 1
    if not count:
        raise ValueError("書き出す画像がありません")
    deck.core_properties.title = ""
    deck.core_properties.author = ""
    deck.save(str(path))
    return count
