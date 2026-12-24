# capture_window.py
# キャプチャ結果を表示する「枠なし相当・常に最前面」の付箋ウインドウ。
# 描画(ペン/蛍光ペン/テキスト)、ホイールでの透明度変更、Ctrl+ホイールでのズーム、
# ダブルクリック一時非表示、右クリックメニュー、保存(Ctrl+S)/コピー(Ctrl+C)をここで扱う。
# (rapture-py/capture_window.py から移設。不具合1〜5を修正)
import math
import os
import tempfile
import subprocess
import sys
import threading
import time
import webbrowser
from pathlib import Path
from types import SimpleNamespace

from PySide6.QtCore import (
    QBuffer,
    QIODevice,
    QObject,
    Qt,
    QPoint,
    QPointF,
    QRect,
    QRectF,
    QSize,
    QTimer,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QFont,
    QGuiApplication,
    QImage,
    QPainter,
    QPen,
    QPixmap,
    QPolygon,
    qGray,
)
from PySide6.QtWidgets import (
    QApplication,
    QColorDialog,
    QDialog,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QToolTip,
    QVBoxLayout,
    QWidget,
)

from capture_grab import (
    draw_action,
    grab_region,
    new_session_stem,
    render_annotated,
    save_image,
)
import bg_remove_launch
import google_lens
import ocr_win
import rapture_fifo_core
import rapture_fifo_dialog
import rapture_ipc
import rapture_export
import rapture_ext
import rapture_long
import rapture_session
import sticky_measure
from toast import dismiss, show_toast


class _OcrBridge(QObject):
    """OCR のワーカースレッドから結果を戻す器(bg_remove の _AiBridge と同じ流儀)。
    中身は、成功なら読み取れた文字列、失敗なら例外。"""

    done = Signal(object)


def _open_path(path) -> None:
    """関連付けで開く(フォルダなら Windows はエクスプローラ、Mac は Finder)。"""
    if sys.platform == "darwin":
        import capture_mac
        capture_mac.open_path(path)
    else:
        os.startfile(path)


PEN_WIDTH_CHOICES = [1, 2, 3, 5, 8, 12]
HIGHLIGHTER_WIDTH_MULTIPLIER = 4
HIGHLIGHTER_ALPHA = 90
# 付箋のタスクバーのボタン用のアプリID(中クリックの再起動コマンドを付箋だけに効かせる)
TASKBAR_APP_ID = "traytools.rapture"
MIN_ZOOM = 0.2
MAX_ZOOM = 5.0
ZOOM_STEP = 1.1
MIN_OPACITY = 0.2
OPACITY_STEP = 0.1
# 縦長キャプチャの付箋: ホイール1目盛りで送る量(論理px)と、右端のスクロール位置の印。
LONG_WHEEL_STEP = 110
LONG_BAR_HIT = 16            # 右端のこの幅を押すと、その位置へ飛ぶ(ドラッグで送れる)
LONG_BAR_WIDTH = 6
LONG_SCREEN_MARGIN = 12      # 縦長の付箋を画面の下端からこれだけ離す
# 自分自身が写り込まないよう隠してから撮るまでの待ち。OSの再描画待ち。
RECAPTURE_DELAY_MS = 150
# 「何枚目か」バッジ。キャプチャ内容を隠しすぎないよう控えめな大きさ・不透明度にする。
BADGE_FONT = QFont("Meiryo", 9)
BADGE_MARGIN = 4
BADGE_PADDING_X = 6
BADGE_PADDING_Y = 1
BADGE_RADIUS = 5
BADGE_BG_COLOR = QColor(20, 20, 20, 160)
BADGE_TEXT_COLOR = QColor(255, 255, 255, 225)

# コマ送りの帯(付箋の下端)とサムネ列。ウィジェット座標で描くので、ズームしても大きさは変わらず、
# 保存・コピー(render_annotated)にも入らない。寸法の計算は rapture_session の純関数。
STRIP_BG_COLOR = QColor(24, 24, 24, 240)
STRIP_CELL_COLOR = QColor(160, 160, 160, 120)
STRIP_CURRENT_COLOR = QColor(255, 255, 255, 255)
STRIP_MISSING_COLOR = QColor(200, 70, 70, 200)
STRIP_LATEST_COLOR = QColor(90, 180, 255, 255)
# Rapture FIFO 貼り付けモード: 貼り終えたコマ=緑、次に貼るコマ(=表示中)=青。
FIFO_PASTED_COLOR = QColor(60, 190, 120, 230)
FIFO_NEXT_COLOR = QColor(90, 180, 255, 255)
# モード中の外周の色枠・モード帯・左上バッジの色(次があるとき青、全部貼ったら緑)。表示だけで保存には混ざらない。
FIFO_ACTIVE_COLOR = QColor(0x3B, 0x82, 0xF6, 255)
FIFO_DONE_COLOR = QColor(0x22, 0xA0, 0x62, 255)
FIFO_WARN_TEXT_COLOR = QColor(255, 230, 90, 255)
FIFO_ERROR_TEXT_COLOR = QColor(255, 120, 120, 255)
FIFO_BAND_HEIGHT = 22        # 画像の下・コマ送り帯の上のモード帯の高さ(論理px)
FIFO_BAND_FONT = QFont("Meiryo", 9)
THUMB_ROW_BG_COLOR = QColor(0, 0, 0, 175)
THUMB_FRAME_COLOR = QColor(255, 255, 255, 255)
THUMB_CURRENT_COLOR = QColor(90, 180, 255, 255)
THUMB_LABEL_FONT = QFont("Meiryo", 8)
THUMB_LABEL_HEIGHT = 15
THUMB_ROW_PAD = 4
# 帯から外れてもサムネ列をすぐには消さない(帯とサムネ列を行き来するとちらつくため)。
THUMB_HIDE_DELAY_MS = 300
# コマ送りの連打ではまずサムネを引き伸ばして出し、キー入力が止まってからフル画像を読む(4Kで約0.1秒)。
FULL_IMAGE_DELAY_MS = 80
PREFETCH_DELAY_MS = 150
# これより細い付箋にはサムネ列を出さない(2枚も入らない)。ツールチップで1枚だけ出す。
THUMB_ROW_MIN_WIDTH = 120


def _pretty_hotkey(hotkey: str) -> str:
    """設定の値(ctrl+alt+s)を表示用(Ctrl+Alt+S)にする。"""
    return "+".join(part.strip().capitalize() if len(part.strip()) > 1 else part.strip().upper()
                    for part in str(hotkey).split("+"))


class _OcrPreviewDialog(QDialog):
    """読み取った文字を見せて、直してからコピーするための窓。

    いきなりクリップボードへ入れると「期待通りコピーできたか」が
    分からないので、確定はこの窓で行う。コピーは「コピーして閉じる」
    を押したときだけ(閉じる・Esc では何もコピーしない)。"""

    def __init__(self, parent, text):
        super().__init__(parent)
        self.setWindowTitle(f"OCR 結果（{len(text)}文字）")
        self.setModal(True)
        self.resize(560, 440)
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("読み取った文字です。間違いは直してからコピーできます。"))
        self.editor = QPlainTextEdit(self)
        self.editor.setFont(QFont("Consolas", 10))
        self.editor.setPlainText(text)
        layout.addWidget(self.editor, 1)
        row = QHBoxLayout()
        row.addStretch(1)
        copy_btn = QPushButton("コピーして閉じる", self)
        copy_btn.setDefault(True)
        copy_btn.clicked.connect(self.accept)
        row.addWidget(copy_btn)
        close_btn = QPushButton("閉じる", self)
        close_btn.clicked.connect(self.reject)
        row.addWidget(close_btn)
        layout.addLayout(row)

    def text(self):
        return self.editor.toPlainText()


class CaptureWindow(QWidget):
    def __init__(self, image: QImage, global_pos: QPoint, capture_settings: dict,
                 settings_path=None, close_on_escape: bool = False,
                 session_stem: str = None, session_index: int = 0,
                 capture_hotkey: str = None, first_path=None, rapture_settings: dict = None):
        super().__init__()
        # OS標準のタイトルバーを表示するため枠なし(FramelessWindowHint)は使わない。
        # 自由リサイズを許すと画像とウインドウサイズがズレて描画が崩れるため、
        # サイズはsetFixedSizeで固定し、リサイズはCtrl+ホイールのズームに任せる。
        self.setWindowFlags(Qt.WindowStaysOnTopHint)
        # タイトルバーを操作の手引きにする。連番キャプチャは付箋を触らずに使うものなので、
        # 「次の1枚をどのキーで撮るのか」を常に目に入る場所へ置いておきたい。
        # キーは設定で変えられるため、実際の値を受け取って出す(ハードコードしない)。
        self.setWindowTitle(
            f"Rapture － {capture_hotkey} で次の1枚" if capture_hotkey else "Rapture"
        )
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.StrongFocus)
        # close()時に確実にQObjectを破棄する。常駐アプリで複数ウインドウの参照を
        # リストで持つ都合上、これが無いと閉じても参照が残りメモリリークになる。
        self.setAttribute(Qt.WA_DeleteOnClose)

        self.capture_settings = capture_settings
        self.settings_path = settings_path
        self._ocr_bridge = _OcrBridge()
        self._ocr_bridge.done.connect(self._on_ocr_done)
        # 「画面全体に書き込む」で使う全画面の付箋はタイトルバーの×が画面外に出るため、
        # Escで閉じられないと詰む。通常のキャプチャ付箋の挙動は変えたくないのでオプトインにする。
        self.close_on_escape = close_on_escape

        # 連番セッション: この付箋1枚が1つのセッション。タイムスタンプは付箋を作った時刻で
        # 固定し、撮るたびに連番だけを増やす(rapture_20260823_140919-001.png)。
        # 手順書のように同じ範囲を何度も撮るとき、一連の作業がファイル名でまとまる。
        # session_index は「このセッションで何枚保存済みか」。撮影直後の自動保存を1枚目として
        # 呼び出し側から渡されるため、通常は1から始まる(単独で作られた場合は0)。
        self.session_stem = session_stem or new_session_stem()
        self.session_index = session_index
        # 直前に「保存した」画像。次のキャプチャと突き合わせ、変化が無ければ保存しない。
        # QImageは暗黙的共有なので参照のまま持つと後の処理で中身が変わり得る。必ずcopy()で持つ。
        self._last_saved_image = image.copy() if session_index > 0 else None

        self.zoom_factor = 1.0
        self.always_on_top = True
        self._capture_hotkey = capture_hotkey
        # コマ送りの遅延処理(サムネ列を消す・フル画像を読む・先読み)。状態の作り直し
        # (_reset_sequence_state)が止めるので、先に作っておく。
        self._hide_row_timer = QTimer(self)
        self._hide_row_timer.setSingleShot(True)
        self._hide_row_timer.timeout.connect(self._hide_thumb_row)
        self._full_timer = QTimer(self)
        self._full_timer.setSingleShot(True)
        self._full_timer.timeout.connect(self._flush_full)
        self._prefetch_timer = QTimer(self)
        self._prefetch_timer.setSingleShot(True)
        self._prefetch_timer.timeout.connect(self._prefetch_neighbors)
        self._long_scroll_timer = QTimer(self)
        self._long_scroll_timer.setTimerType(Qt.PreciseTimer)
        self._long_scroll_timer.setInterval(rapture_long.ANIMATION_MS)
        self._long_scroll_timer.timeout.connect(self._long_scroll_step)
        # 描画・テキストの操作履歴(アンドゥ用)は、いま表示中のコマの分のリスト
        # (self.actions_history)。コマごとに持ち、切り替えるたびに差し替える。
        # セッション・サムネ・取り消し履歴などの連番まわりの状態は
        # _reset_sequence_state がまとめて作る(prepare_for_capture と共有)。
        self.actions_history = []
        self._reset_sequence_state(image, first_path, rapture_settings)

        self.pen_color = QColor(capture_settings.get("pen_color", "#ff0000"))
        self.pen_width = capture_settings.get("pen_width", 3)
        self.highlighter_enabled = bool(capture_settings.get("highlighter_enabled", False))

        self._drawing = False
        self._current_stroke = None
        # OCR の範囲指定中かどうかと、ドラッグ中の矩形(画像座標)。
        self._ocr_selecting = False
        self._ocr_drag_start = None
        self._ocr_drag_current = None
        # スポイト/定規(sticky_measure)。_measure_mode は None / "color" / "ruler"。
        # モードは Esc か、メニューでもう一度選ぶまで続く(色をいくつも拾うため)。
        # _measure_hover はカーソル位置のプレビュー、_ruler_start は定規を引き始めた画素。
        # measure_in_output は「測った結果も保存・コピーに入れる」(付箋1枚ごと、既定で入れる)。
        self._measure_mode = None
        self._measure_hover = None
        self._measure_shift = False   # 定規を Shift で水平/垂直に揃えるか(最後に見た修飾キー)
        self._ruler_start = None
        self.measure_in_output = True
        # キャプチャ＆保存の実行中フラグ。hide() → 待つ → 撮る、の非同期処理なので、
        # 待っている間に(連打やホットキー経由で)もう一度入られると hide()/show() の
        # 順序が乱れ、同じ絵を二重に保存してしまう。ScreenFeature.start_capture() が
        # self.overlay で二重起動を弾いているのと同じ作法で弾く。
        self._capturing = False

        # 不具合1対策: タイトルバー分の位置補正は初回表示時のみ行う。毎回やると
        # ダブルクリック非表示からの復帰・再キャプ・最前面トグルのたびにユーザーが
        # ドラッグで動かした位置が失われてしまう。
        self._aligned_once = False

        # 中身(画像)の左上をキャプチャした画面位置に一致させたい値。タイトルバー分の
        # 補正はshowEvent側で初回のみ行うため、ここでは目標位置として保持するだけにする。
        self._target_global_pos = QPoint(global_pos)

        self._set_base_image(image)
        self._apply_zoom(1.0)
        self.move(global_pos)

    def prepare_for_capture(self, image: QImage, global_pos: QPoint,
                            capture_settings: dict = None, settings_path=None,
                            close_on_escape: bool = False, session_stem: str = None,
                            session_index: int = 0, capture_hotkey: str = None,
                            first_path=None, rapture_settings: dict = None):
        """作り置きしてあった付箋を、まっさらな1枚として使い回せる状態に戻す。

        待機プロセス(capture_process.py --prewarm)専用の入口。__init__ が組み立てるのと
        同じ状態へ、既にあるインスタンスを戻す。新しく作らずに使い回すのは、「このプロセスで
        最初のウインドウを画面に出す」費用(native window の生成と初回描画。実測80〜148ms)を
        待機中に前払いしてしまうため。一度出して隠したウインドウを持っておくと、次に出すのは
        実測6〜8msで済む。生成そのものは元から0.5msなので、削れるのは描画のほうだけ。

        __init__ に状態を1つ足したら、ここにも足すこと。片方だけ直すと、待機役から出た
        付箋にだけ前の1枚の状態(描き込み・ズーム・連番・不透明度)が残る、という
        再現しにくい形で出る。"""
        if capture_settings is not None:
            self.capture_settings = capture_settings
        if settings_path is not None:
            self.settings_path = settings_path
        self.close_on_escape = close_on_escape

        self.setWindowTitle(
            f"Rapture － {capture_hotkey} で次の1枚" if capture_hotkey else "Rapture"
        )

        self.session_stem = session_stem or new_session_stem()
        self.session_index = session_index
        # __init__ と同じ約束: 自動保存済み(index>0)で開くときだけ「保存済みの絵」を持つ。
        # QImage は暗黙的共有なので必ず copy() する(参照のままだと後で中身が変わる)。
        self._last_saved_image = image.copy() if session_index > 0 else None

        self.always_on_top = True
        self._capture_hotkey = capture_hotkey
        # 連番まわり(セッション・サムネ・コマごとの描き込み・取り消し履歴・除外の控え・
        # 帯の状態)は __init__ と同じ入口で作り直す。前の1枚の分が残らないように。
        self._reset_sequence_state(image, first_path, rapture_settings)
        self._drawing = False
        self._current_stroke = None
        self._capturing = False
        self._ocr_selecting = False
        self._ocr_drag_start = None
        self._ocr_drag_current = None
        self._measure_mode = None
        self._measure_hover = None
        self._measure_shift = False
        self._ruler_start = None
        self.measure_in_output = True
        # 前の1枚を OCR やスポイトの途中で閉じていると十字カーソルが残っている。
        self.unsetCursor()

        self.pen_color = QColor(self.capture_settings.get("pen_color", "#ff0000"))
        self.pen_width = self.capture_settings.get("pen_width", 3)
        self.highlighter_enabled = bool(
            self.capture_settings.get("highlighter_enabled", False)
        )

        # 下ごしらえのときに 0 にしてある(見えない状態で描かせるため)。戻し忘れると
        # 透明なままの付箋が出る。
        self.setWindowOpacity(1.0)

        # 画像と大きさ。zoom_factor は _apply_zoom が setFixedSize までやってくれる。
        self._set_base_image(image)
        self._apply_zoom(1.0)

        # showEvent のタイトルバー補正を、この1枚ぶんもう一度効かせる。
        self._aligned_once = False
        self._target_global_pos = QPoint(global_pos)
        self.move(global_pos)

    def _set_base_image(self, image: QImage):
        """元画像(QImage, 保存/焼き込み用の正)と、表示用QPixmapを両方更新する。"""
        self.base_image = image
        pixmap = QPixmap.fromImage(image)
        pixmap.setDevicePixelRatio(image.devicePixelRatio() or 1.0)
        self.base_pixmap = pixmap

    # ---------------------------------------------------------------
    # 連番セッション・コマ送り帯・除外(rapture_session.py に純粋な部分がある)
    # ---------------------------------------------------------------
    def _reset_sequence_state(self, image: QImage, first_path, rapture_settings):
        """連番まわりの状態を、まっさらな1枚(または自動保存済みの1枚目)として作る。

        __init__ と prepare_for_capture(待機役の使い回し)の両方がここを通る。状態を足すときは
        ここへ足せば、使い回しで前の1枚の分が残る不具合を作らずに済む。"""
        self._hide_row_timer.stop()
        self._full_timer.stop()
        self._prefetch_timer.stop()
        self._rapture_cfg = rapture_session.load_config(rapture_settings)
        cfg = self._rapture_cfg
        self.session = rapture_session.RaptureSession(
            self.session_stem, next_number=max(0, int(self.session_index)) + 1
        )
        self._thumbs = {}                 # frame_id -> QImage(サムネ)
        self._annotations = {}            # frame_id -> 描き込みのリスト
        self._undo_log = rapture_session.UndoLog()
        self._excluded_bytes = rapture_session.ByteStash(cfg["undo_keep"])
        self._image_cache = rapture_session.LruCache(cfg["image_cache"])
        self._row_visible = False         # サムネ列を出しているか
        self._row_center = 0              # サムネ列の中心にするコマ(有効なコマの中の位置)
        self._hover_index = None          # サムネ列・帯で指しているコマ(同上)
        self._scrubbing = False           # 帯を左ボタンで押さえてなぞっている最中
        self._unsaved_view = False        # 再キャプで撮り直しただけの(保存していない)絵を見ている
        self._pending_full = None         # サムネだけ出していて、フル画像の読み込み待ちのコマ
        # Rapture FIFO(撮った順に Ctrl+V で貼る)。付箋は一覧(マニフェスト)を書く側で、貼る役は本体。
        self._pipe_name = None            # この付箋の待ち受け名(capture_process が張ったあとで渡す)
        self._manifest_path = None        # 書いたマニフェストのパス
        # None=この付箋は FIFO 貼り付けモードでない / {"next": id|None, "pasted": {id}, "unreadable": id|None}。
        # **付箋の表示が正本**: モード中、表示中のコマ=次に貼るコマ(next=None は全部貼った状態)。
        self._fifo = None
        self._fifo_sel_seq = 0            # 付箋が next を変えるたびに +1(本体が一覧を読んで新しい選択だけ採用する)
        self._fifo_cfg = rapture_fifo_core.load_config(None)
        self._fifo_sync_wanted = False    # 表示を next に合わせたいが、描き込み中などで待っている
        self._fifo_restart_seq = 0        # 「先頭からもう一度」のたびに +1(本体が貼った印を消す合図)
        self._end_last_sent = None        # 最後の確認で扱い済みの通知の sent_at(同じ貼り付けでは二度出さない)
        self._end_token = 0               # 新しい通知が来るたびに +1(待っているタイマーを無効にする)
        self._end_dialog = None           # 出ている最中の確認ダイアログ
        self._end_win32 = None            # テストで差し替える Win32Foreground
        # 第4段階(rapture_ext.py): 撮り直し(差し替え)の取り消し用の控え・スマホ送信中の印。
        self._replaced_bytes = rapture_session.ByteStash(max(5, cfg["undo_keep"]))
        self._replace_serial = 0
        self._retake_target = None
        self._retake_final_path = None
        # 縦長キャプチャ(rapture_long.py)。_long は撮っている最中の進行役。
        # _long_views は、縦長のコマの見せ方 {frame_id: {"size": 撮る範囲の論理サイズ, "offset": 送り位置}}。
        # 縦長のコマは縮めて収めず、窓の中で送って見る(offset は画像の論理座標)。
        old_long = getattr(self, "_long", None)
        self._long = None
        if old_long is not None:
            old_long.cancel()
        self._long_views = {}
        self._split_parts = {}            # 分けて連番にした縦長のコマ → 分けたコマの frame_id
        self._long_target = None          # なめらかに送るときの行き先
        self._long_dragging = False
        self._phone_busy = False          # スマホへ送るの画面を開いている(開いている間は撮らない)
        self.actions_history = []
        if first_path and self.session_index > 0:
            frame = self.session.add(
                first_path, number=self.session_index, width=image.width(),
                height=image.height(), dpr=image.devicePixelRatio() or 1.0,
            )
            self._thumbs[frame.frame_id] = self._make_thumb(image)
            self._annotations[frame.frame_id] = self.actions_history
            self._image_cache.put(frame.frame_id, image)

    def _make_thumb(self, image: QImage) -> QImage:
        """サムネ(高さ thumb_height 論理px)。高DPIでぼけないよう画素は dpr 倍で作る。"""
        dpr = self.devicePixelRatioF() or 1.0
        height = max(1, int(round(self._rapture_cfg["thumb_height"] * dpr)))
        if image.height() > image.width() * 3:
            # 縦長の絵をそのまま縮めると糸のように細くなる。先頭の部分だけを見せる。
            image = image.copy(0, 0, image.width(), image.width())
        thumb = image.scaledToHeight(height, Qt.SmoothTransformation)
        thumb.setDevicePixelRatio(dpr)
        return thumb

    def _strip_visible(self) -> bool:
        """帯は、そのセッションの有効なコマが2枚以上のときだけ出す(1枚の付箋の見た目は変えない)。"""
        return (self._rapture_cfg["strip"] and not self.close_on_escape
                and len(self.session.active()) >= 2)

    def _strip_height_now(self) -> int:
        return self._rapture_cfg["strip_height"] if self._strip_visible() else 0

    def _mode_band_height_now(self) -> int:
        """FIFO 貼り付けモード中だけ、画像の下・コマ送り帯の上に出すモード帯の高さ。1枚でも出す。"""
        return FIFO_BAND_HEIGHT if self._fifo is not None and not self.close_on_escape else 0

    def _image_area_height(self) -> int:
        base = self.base_image.size() / (self.base_image.devicePixelRatio() or 1.0)
        height = int(base.height() * self.zoom_factor)
        view = self._long_view()
        return height if view is None else min(height, self._long_room(view))

    # --- 縦長キャプチャのコマ: 窓の中で送って見る ---
    def _long_view(self):
        """いま縦長のコマを見ていれば、その見せ方。ふつうのコマなら None。"""
        if self._unsaved_view or not self._long_views:
            return None
        return self._long_views.get(self.session.current_id)

    def _long_room(self, view) -> int:
        """縦長のコマを見せる高さの上限。窓の位置から画面の下端まで(撮った範囲より小さくはしない)。"""
        top = self.geometry().top()
        screen = self.screen() or QGuiApplication.primaryScreen()
        bottom = screen.availableGeometry().bottom() + 1
        extra = self._mode_band_height_now() + self._strip_height_now() + LONG_SCREEN_MARGIN
        return max(view["size"].height(), bottom - top - extra)

    def _long_max_offset(self) -> float:
        content = self.base_image.height() / (self.base_image.devicePixelRatio() or 1.0)
        return max(0.0, content - self._image_area_height() / self.zoom_factor)

    def _long_offset(self) -> float:
        view = self._long_view()
        return 0.0 if view is None else max(0.0, min(view["offset"], self._long_max_offset()))

    def _long_scroll_to(self, offset: float, smooth: bool = True):
        view = self._long_view()
        if view is None:
            return
        self._long_target = max(0.0, min(offset, self._long_max_offset()))
        if not smooth:
            view["offset"] = self._long_target
            self._long_target = None
            self._long_scroll_timer.stop()
        elif not self._long_scroll_timer.isActive():
            self._long_scrolled_at = time.monotonic()
            self._long_scroll_timer.start()
        self.update()

    def _long_scroll_by(self, delta: float):
        start = self._long_offset() if self._long_target is None else self._long_target
        self._long_scroll_to(start + delta)

    def _long_scroll_step(self):
        view = self._long_view()
        if view is None or self._long_target is None:
            self._long_target = None
            self._long_scroll_timer.stop()
            return
        now = time.monotonic()
        view["offset"] = rapture_long.approach(self._long_offset(), self._long_target,
                                               now - self._long_scrolled_at, 18)
        self._long_scrolled_at = now
        if view["offset"] == self._long_target:
            self._long_target = None
            self._long_scroll_timer.stop()
        self.update()

    def _long_bar_rect(self):
        """右端の、今どこを見ているかの印。全体が収まっていれば None。"""
        limit = self._long_max_offset()
        if self._long_view() is None or limit <= 0:
            return None
        area = self._image_area_height()
        room = area - 8
        length = max(28.0, room * area / (area + limit * self.zoom_factor))
        y = 4 + (room - length) * self._long_offset() / limit
        return QRectF(self.width() - LONG_BAR_WIDTH - 4, y, LONG_BAR_WIDTH, length)

    def _long_bar_press(self, y: float):
        bar = self._long_bar_rect()
        if bar is not None:
            room = max(1.0, self._image_area_height() - 8 - bar.height())
            self._long_scroll_to((y - 4 - bar.height() / 2) / room * self._long_max_offset(), smooth=False)

    def _draw_long_bar(self, painter: QPainter):
        bar = self._long_bar_rect()
        if bar is None:
            return
        painter.setPen(QPen(QColor(255, 255, 255, 190), 1))
        painter.setBrush(QColor(30, 34, 42, 190))
        painter.drawRoundedRect(bar, LONG_BAR_WIDTH / 2, LONG_BAR_WIDTH / 2)

    def _mode_band_rect(self) -> QRect:
        return QRect(0, self._image_area_height(), self.width(), self._mode_band_height_now())

    def _strip_rect(self) -> QRect:
        return QRect(0, self._image_area_height() + self._mode_band_height_now(),
                     self.width(), self._strip_height_now())

    def _row_height(self) -> int:
        return self._rapture_cfg["thumb_height"] + THUMB_LABEL_HEIGHT + THUMB_ROW_PAD * 2

    def _row_enabled(self) -> bool:
        """サムネ列を重ねて出せる大きさか。出せない小さな付箋はツールチップで済ませる。"""
        return (self.width() >= THUMB_ROW_MIN_WIDTH
                and self._image_area_height() >= self._row_height())

    def _thumb_row_rect(self) -> QRect:
        height = self._row_height()
        return QRect(0, self._image_area_height() - height, self.width(), height)

    def _thumb_widths(self, active: list) -> list:
        widths = []
        for frame in active:
            thumb = self._thumbs.get(frame.frame_id)
            if thumb is None:
                widths.append(1)
            else:
                widths.append(max(1, int(thumb.width() / (thumb.devicePixelRatio() or 1.0))))
        return widths

    def _thumb_row_items(self):
        """サムネ列の並べ方 (items, 左に隠れた枚数, 右に隠れた枚数)。"""
        active = self.session.active()
        return rapture_session.thumb_row_layout(
            self._thumb_widths(active), self._row_center, self.width()
        )

    def _strip_hit(self, pos):
        """pos(ウィジェット座標)が帯かサムネ列の上なら ("strip"|"row", 有効なコマの中の位置 or None)。"""
        if not self._strip_visible():
            return None
        count = len(self.session.active())
        rect = self._strip_rect()
        if rect.contains(pos):
            return ("strip", rapture_session.strip_cell_index(pos.x(), rect.width(), count))
        if self._row_visible and self._row_enabled() and self._thumb_row_rect().contains(pos):
            items, _, _ = self._thumb_row_items()
            return ("row", rapture_session.hit_thumb(items, pos.x()))
        return None

    def _hide_thumb_row(self):
        if self._row_visible:
            self._row_visible = False
            self._hover_index = None
            self.update()

    def _end_modes_for_frame_switch(self):
        """コマを切り替えるとき、前のコマ向けの途中の操作を終える(測った結果や選択矩形は前のコマのもの)。"""
        if self._ocr_selecting:
            self._cancel_ocr_selection()
        if self._measure_mode is not None:
            self._end_measure_mode()
        self._drawing = False
        self._current_stroke = None

    def _drop_unsaved_undo(self):
        self._undo_log.discard_if(lambda item: item[1] == rapture_session.UNSAVED)

    def _show_frame(self, frame_id, image: QImage = None, reset_zoom: bool = False,
                    select: bool = True) -> bool:
        """そのコマを表示する。ズームは保つ(撮った直後だけ reset_zoom で 1.0 へ)。

        フル画像がメモリに無ければ、まずサムネを引き伸ばして出し、キー入力が止まってから
        _flush_full で読み直す。FIFO 貼り付けモード中は、表示を変えた=次に貼るコマを選んだことになる
        (select=True。本体が自分で表示を合わせるときなどは select=False)。"""
        frame = self.session.get(frame_id)
        if frame is None:
            return False
        self._end_modes_for_frame_switch()
        self.session.current_id = frame_id
        self._unsaved_view = False
        self._drop_unsaved_undo()
        self.actions_history = self._annotations.setdefault(frame_id, [])
        if image is None:
            image = self._image_cache.get(frame_id)
        self._full_timer.stop()
        if image is not None:
            self._pending_full = None
            self._image_cache.put(frame_id, image)
            self._set_base_image(image)
            self._prefetch_timer.start(PREFETCH_DELAY_MS)
        else:
            self._show_placeholder(frame)
        self._apply_zoom(1.0 if reset_zoom else self.zoom_factor)
        if select and self._fifo is not None:
            self._fifo_select_frame(frame_id)
        return True

    def _show_placeholder(self, frame):
        thumb = self._thumbs.get(frame.frame_id)
        if thumb is None or frame.frame_id in self._long_views or (frame.width, frame.height) != (
                self.base_image.width(), self.base_image.height()):
            # サムネが無い・大きさが違う(窓の大きさを変える必要がある)なら、待たずに読む。
            self._pending_full = frame.frame_id
            self._flush_full()
            return
        stretched = thumb.scaled(frame.width, frame.height, Qt.IgnoreAspectRatio,
                                 Qt.FastTransformation)
        pixmap = QPixmap.fromImage(stretched)
        pixmap.setDevicePixelRatio(frame.dpr or 1.0)
        self.base_pixmap = pixmap
        self._pending_full = frame.frame_id
        self._full_timer.start(FULL_IMAGE_DELAY_MS)

    def _load_frame_image(self, frame):
        """保存先のファイルからフル画像を読む。読めなければ None。"""
        image = QImage(str(frame.path))
        if image.isNull():
            return None
        image.setDevicePixelRatio(frame.dpr or 1.0)
        return image

    def _flush_full(self):
        """サムネだけ出しているコマのフル画像を読んで差し替える。保存・コピー・OCR など
        base_image を使う処理は、必ず先にこれを呼ぶ(何も待っていなければ何もしない)。"""
        frame_id = self._pending_full
        if frame_id is None:
            return
        self._pending_full = None
        self._full_timer.stop()
        frame = self.session.get(frame_id)
        if frame is None or self.session.current_id != frame_id:
            return
        image = self._load_frame_image(frame)
        if image is None:
            frame.missing = True
            thumb = self._thumbs.get(frame_id)
            if thumb is not None:
                # 画面に出ている絵と保存・コピーに渡す絵がずれないよう、サムネ(ぼやけた絵)を土台にする。
                stretched = thumb.scaled(frame.width, frame.height, Qt.IgnoreAspectRatio,
                                         Qt.SmoothTransformation)
                stretched.setDevicePixelRatio(frame.dpr or 1.0)
                self._set_base_image(stretched)
                self._apply_zoom(self.zoom_factor)
            show_toast(f"Rapture\n{Path(frame.path).name} を読めません\n"
                       "(消された・名前を変えられた可能性があります)")
            self.update()
            return
        frame.missing = False
        self._image_cache.put(frame_id, image)
        self._set_base_image(image)
        self._apply_zoom(self.zoom_factor)
        self._prefetch_timer.start(PREFETCH_DELAY_MS)

    def _prefetch_neighbors(self):
        """表示中の前後のコマのフル画像を先に読んでおく(止まって見ているとき)。"""
        try:
            if self._pending_full is not None or self.session.current_id is None:
                return
            for delta in (1, -1):
                neighbor = self.session.step(delta)
                if neighbor is None or neighbor.frame_id in self._image_cache:
                    continue
                image = self._load_frame_image(neighbor)
                if image is not None:
                    self._image_cache.put(neighbor.frame_id, image)
        except Exception:  # noqa: BLE001  先読みの失敗で付箋を止めない
            pass

    def _step_frame(self, delta: int):
        if not self.session.active():
            return
        if self._fifo is not None and self._unsaved_view:
            # 未保存の撮り直しを見ているとき: 元(次に貼るコマ)へ戻るだけ。選び直しにはしない。
            self._fifo_return_from_unsaved()
            return
        target = self.session.step(delta)
        if target is None and self._unsaved_view:
            target = self.session.current()   # 端でも、保存していない絵からは元のコマへ戻れる
        if target is not None:
            self._show_frame(target.frame_id)

    def _go_edge(self, last: bool):
        target = self.session.latest() if last else self.session.first()
        if target is not None:
            self._show_frame(target.frame_id)

    def _badge_text(self):
        if self._unsaved_view:
            return "未保存"
        if self._fifo is not None:
            count = len(self.session.active())
            if self._fifo["next"] is None:
                return f"済 {self._fifo_pasted_count()}/{count}"
            return f"次 {self.session.index_of(self._fifo['next']) + 1}/{count}"
        if self._strip_visible():
            position, count = self.session.position()
            return f"{position}/{count}"
        frame = self.session.current()
        if frame is not None and not frame.excluded:
            return str(frame.number)
        return str(self.session_index) if self.session_index > 0 else None

    def _push_action(self, action: dict):
        """描き込みを足す入口はここ1か所。取り消し履歴(描き込みと除外の1本)にも積む。
        ここを通さずに actions_history へ足すと、Ctrl+Z が描き込みを飛ばして除外を戻す。"""
        self.actions_history.append(action)
        unsaved = self._unsaved_view or self.session.current_id is None
        self._undo_log.push(
            "annotation", rapture_session.UNSAVED if unsaved else self.session.current_id
        )

    # --- 除外と取り消し ---
    def _can_exclude(self) -> bool:
        return len(self.session.active()) >= 2

    def _exclude_current(self):
        """Delete: いま表示中のコマを除外する。"""
        if self._capturing:
            return
        if self._unsaved_view:
            show_toast("Rapture\n保存していない絵は除外できません\n(←→で元のコマへ戻れます)")
            return
        frame = self.session.current()
        if frame is None or frame.excluded:
            return
        self._exclude_frame(frame.frame_id)

    def _exclude_frame(self, frame_id):
        """コマを除外する。既定(exclude_mode=trash)ではファイルをごみ箱へ送る。送れなければ除外しない。"""
        if self._capturing:
            return
        frame = self.session.get(frame_id)
        if frame is None or frame.excluded:
            return
        if not self._can_exclude():
            show_toast("Rapture\n最後の1枚は除外できません")
            return
        was_latest = self.session.latest() is frame
        mode = self._rapture_cfg["exclude_mode"]
        data = None
        if mode == "trash":
            if not os.path.exists(frame.path):
                mode = "session"   # もう無いファイルは、セッションから外すだけ
            else:
                try:
                    data = rapture_session.read_file_bytes(frame.path)
                except OSError as e:
                    show_toast(f"Rapture\n除外できませんでした\n{e}")
                    return
                ok, reason = rapture_session.send_to_trash(frame.path)
                if not ok:
                    show_toast(f"Rapture\n除外できませんでした(ファイルはそのままです)\n{reason}")
                    return
        previous_current = self.session.current_id
        following = None
        was_next = self._fifo is not None and self._fifo["next"] == frame_id
        if was_next:
            # 次に貼るコマを除外したら、並びの後ろのコマが次(後ろが無ければ次なし=全部貼った状態)。
            active_before = self.session.active()
            at = self.session.index_of(frame_id)
            following = active_before[at + 1].frame_id if at + 1 < len(active_before) else None
        new_current = self.session.exclude(frame_id)
        if new_current is None:
            return
        if self._fifo is not None:
            if was_next:
                self._fifo["next"] = following
                self._fifo_sel_seq += 1
            self._fifo["pasted"].discard(frame_id)
        if data is not None:
            self._excluded_bytes.put(frame_id, data)
        self._undo_log.push("exclude", (frame_id, mode))
        self._image_cache.discard(frame_id)
        if was_latest:
            self._refresh_last_saved()
        if self.session.current_id != previous_current and not self._unsaved_view:
            self._show_frame(self.session.current_id, select=False)   # 次は上で決めた(表示から決め直さない)
        else:
            self._apply_zoom(self.zoom_factor)
        self._write_manifest()
        where = "ごみ箱へ送りました" if mode == "trash" else "セッションから外しました"
        show_toast(f"Rapture\n{Path(frame.path).name} を除外しました\n({where}。Ctrl+Z で戻せます)")

    def _refresh_last_saved(self):
        """「変化がなければ保存しない」の比較相手を、いま有効ないちばん新しいコマに置き直す。
        読めなければ None(次は必ず保存する側に倒す)。"""
        latest = self.session.latest()
        if latest is None:
            self._last_saved_image = None
            return
        image = self._image_cache.get(latest.frame_id)
        if image is None:
            image = self._load_frame_image(latest)
        self._last_saved_image = image.copy() if image is not None else None

    def undo(self):
        """Ctrl+Z: 描き込みと除外を、新しいものから1つずつ戻す(1本の履歴)。"""
        while True:
            entry = self._undo_log.pop()
            if entry is None:
                break
            kind, target = entry
            if kind == "annotation":
                if target == rapture_session.UNSAVED:
                    if not (self._unsaved_view or self.session.current_id is None):
                        continue   # 見ていた「保存していない絵」はもう無い
                    items = self.actions_history
                else:
                    items = self._annotations.get(target)
                    if not items:
                        continue
                    if self._unsaved_view or self.session.current_id != target:
                        # 何が戻ったか見えるよう、そのコマへ移ってから消す
                        self._show_frame(target)
                        items = self._annotations[target]
                if items:
                    items.pop()
                    self.update()
                    return
            elif kind == "exclude":
                if self._undo_exclude(target):
                    return
                self._undo_log.push(kind, target)   # 書き戻せなかった。もう一度試せるよう残す
                return
            elif kind == "replace":
                if self._undo_replace(target):
                    return
                self._undo_log.push(kind, target)
                return
            elif kind == "compact":
                if self._undo_compact(target):
                    return
                self._undo_log.push(kind, target)
                return
        if self.actions_history:
            # 履歴を通さず足された描き込みの保険(従来の挙動)
            self.actions_history.pop()
            self.update()

    def _undo_exclude(self, target) -> bool:
        """除外を戻す。履歴の項目として片付いたら True、書き戻せず残すなら False。"""
        frame_id, mode = target
        frame = self.session.get(frame_id)
        if frame is None or not frame.excluded:
            return True
        new_path = None
        if mode == "trash":
            data = self._excluded_bytes.take(frame_id)
            if data is None:
                show_toast("Rapture\n付箋の中では戻せません\n(ごみ箱から元に戻してください)")
                return True
            try:
                new_path = rapture_session.restore_bytes(frame.path, data)
            except OSError as e:
                self._excluded_bytes.put(frame_id, data)
                show_toast(f"Rapture\n除外を戻せませんでした\n{e}")
                return False
        self.session.restore(frame_id, new_path)
        self._image_cache.discard(frame_id)
        self._refresh_last_saved()
        self._show_frame(frame_id)
        self._write_manifest()
        suffix = "" if new_path is None or str(new_path) == str(frame.path) else "(別の名前で戻しました)"
        show_toast(f"Rapture\n{Path(frame.path).name} を戻しました{suffix}")
        return True

    # --- Rapture FIFO(撮った順に Ctrl+V で貼る)。貼るのは本体。付箋は一覧を書いて、印を受け取るだけ ---
    def set_pipe_name(self, name: str):
        """付箋としての待ち受け名を受け取る(待ち受けを張ったあとに capture_process が呼ぶ)。
        マニフェストのファイル名と、本体が進み具合を返す宛先がこの名前で決まる。"""
        self._pipe_name = name
        # 表示を遅らせないよう、一覧の書き出しは表示のあと(次のイベントループ)に回す。
        QTimer.singleShot(0, self._write_manifest_safely)

    def _write_manifest_safely(self):
        try:
            self._write_manifest()
        except RuntimeError:
            pass   # 書く前に付箋が閉じられた(C++ 側の実体が無い)

    def _session_id(self):
        return rapture_fifo_core.session_id_for(self.session_stem, self._pipe_name)

    def _fifo_section(self):
        """マニフェストの fifo 節。モード中だけ書く(本体は next / sel_seq を読む)。"""
        if self._fifo is None:
            return None
        live = {f.frame_id for f in self.session.active()}
        return rapture_fifo_core.build_fifo_section(
            True, self._fifo["next"], self._fifo_sel_seq, self._fifo["pasted"] & live,
            restart_seq=self._fifo_restart_seq)

    def _write_manifest(self, closed: bool = False, hint: bool = True):
        """連番の一覧(マニフェスト)を書く。撮った・除外した・戻した・閉じた・次に貼るコマを選んだときに呼ぶ。
        書けなくても付箋の動作は止めない(FIFO が古い一覧を使うだけ)。モード中は本体へ
        「書き直した」と知らせる(任意のヒント。本体は貼る直前に一覧を読み直す)。"""
        if not self._pipe_name or not self.session.frames:
            return
        try:
            path = rapture_fifo_core.manifest_path_for(self._session_id())
            data = rapture_fifo_core.build_manifest(
                self.session, self._pipe_name,
                (self.capture_settings or {}).get("save_folder", ""), closed=closed,
                fifo=self._fifo_section())
            rapture_fifo_core.write_manifest_atomic(path, data)
            self._manifest_path = str(path)
        except Exception as e:  # noqa: BLE001  Qt のスロットから投げ切らない
            print(f"[rapture] 連番の一覧を書けません: {e}", file=sys.stderr)
            if self._fifo is not None:
                show_toast("Rapture\n次に貼るコマを本体へ伝えられませんでした")
            return
        if self._fifo is not None and hint:
            if not rapture_ipc.send_to_main("rapture_fifo", ["refresh", self._manifest_path]) and not closed:
                # 本体が止まっていると分かった(再起動・終了)。モードの表示を消して知らせる。
                show_toast("Rapture\ntray-tools 本体が動いていないため、FIFO 貼り付けモードを終えました")
                self.clear_fifo_marks()

    # --- FIFO 貼り付けモード(付箋の表示が正本) ---
    def _fifo_pasted_count(self) -> int:
        if self._fifo is None:
            return 0
        return len(self._fifo["pasted"] & {f.frame_id for f in self.session.active()})

    def _fifo_layout_changed(self):
        """モード帯の有無で窓の高さが変わる(画像の位置・大きさは変えない)。"""
        self._apply_zoom(self.zoom_factor)
        if self._fifo is not None:
            floor = self._fifo_cfg["min_opacity_in_mode"]
            if self.windowOpacity() < floor:
                self.setWindowOpacity(floor)   # 色枠・モード帯を見失わない
        self.update()

    def _fifo_busy(self) -> bool:
        """表示を勝手に動かしてはいけない最中(描き込み・OCR・スポイト・帯をなぞり中・撮影中・未保存の絵を見ている)。"""
        return bool(self._capturing or self._ocr_selecting or self._measure_mode is not None
                    or self._drawing or self._scrubbing or self._unsaved_view)

    def _fifo_select_frame(self, frame_id):
        """ユーザーが表示を変えた=次に貼るコマに選んだ。変わったときだけ sel_seq を進めて一覧を書く。"""
        if self._fifo is None:
            return
        frame = self.session.get(frame_id)
        if frame is None or frame.excluded:
            return
        if self._fifo["next"] == frame_id:
            self._fifo["unreadable"] = None
            self.update()
            return
        self._fifo["next"] = frame_id
        self._fifo["unreadable"] = None
        self._fifo_sel_seq += 1
        self._write_manifest()
        self.update()

    def _fifo_sync_display(self):
        """表示を次に貼るコマへ合わせる(次なしのときは動かさない)。描き込み中などは終わるまで待つ。"""
        if self._fifo is None:
            return
        nid = self._fifo["next"]
        frame = self.session.get(nid) if nid is not None else None
        if frame is None or frame.excluded:
            return
        if self._fifo_busy():
            if not self._unsaved_view and not self._fifo_sync_wanted:
                self._fifo_sync_wanted = True
                QTimer.singleShot(300, self._fifo_sync_retry)
            return
        if self.session.current_id != nid:
            self._show_frame(nid, select=False)
        self.update()

    def _fifo_sync_retry(self):
        self._fifo_sync_wanted = False
        try:
            self._fifo_sync_display()
        except RuntimeError:
            pass   # 待っている間に付箋が閉じられた

    def _fifo_return_from_unsaved(self):
        """未保存の撮り直しの表示から、次に貼るコマ(モード外なら元のコマ)へ戻る。選び直しにはしない。"""
        self._unsaved_view = False
        nid = self._fifo["next"] if self._fifo is not None else None
        target = self.session.get(nid) if nid is not None else None
        if target is None or target.excluded:
            target = self.session.current()
        if target is not None:
            self._show_frame(target.frame_id, select=False)

    def apply_fifo_progress(self, payload):
        """本体から届いた「貼った」通知。別の連番のものは無視する。
        貼った印を反映し、付箋の sel_seq が通知の based_on_sel_seq と同じときだけ表示を next へ進める
        (貼っている間にユーザーが選び直していたら、表示は動かさない)。モードに入っていない付箋が
        受けたら(トレイから始めたとき)モードに入る。"""
        if not isinstance(payload, dict):
            return
        if payload.get("session_id") not in (None, self._session_id()):
            return
        pasted = {i for i in (payload.get("pasted") or []) if isinstance(i, int) and not isinstance(i, bool)}
        nxt = payload.get("next")
        nxt = nxt if isinstance(nxt, int) and not isinstance(nxt, bool) else None
        based = payload.get("based_on_sel_seq")
        based = based if isinstance(based, int) and not isinstance(based, bool) else None
        unreadable = payload.get("unreadable")
        unreadable = unreadable if isinstance(unreadable, int) and not isinstance(unreadable, bool) else None
        if self._fifo is None:
            # 本体から始めた(トレイ)。本体が決めた次をそのまま正とし、sel_seq も本体が読んだ値に合わせる。
            self._fifo_cfg = rapture_fifo_core.read_config(self.settings_path)
            self._fifo_sel_seq = based or 0
            self._fifo = {"next": nxt, "pasted": pasted, "unreadable": unreadable}
            self._fifo_layout_changed()
            self._write_manifest()
            self._fifo_sync_display()
            sent = payload.get("sent_at")
            if isinstance(sent, (int, float)) and not isinstance(sent, bool):
                self._end_last_sent = float(sent)   # 入った時点までの貼り付けでは確認を出さない
            return
        self._fifo["pasted"] = pasted
        self._fifo["unreadable"] = unreadable
        target = self.session.get(nxt) if nxt is not None else None
        valid = nxt is None or (target is not None and not target.excluded)
        if based is not None and based == self._fifo_sel_seq and valid:
            changed = self._fifo["next"] != nxt
            self._fifo["next"] = nxt
            if changed:
                self._write_manifest()
            self._fifo_sync_display()
        self.update()
        self._end_consider(payload, nxt)

    # ---------------- 最後まで貼ったときの確認(§5) ----------------
    def _end_consider(self, payload, nxt):
        """通知を見て、確認ダイアログ(または end_prompt=exit の終了)を予約する。出すのは「貼り付けで最後に
        達したとき」だけ: next=null で、sent_at(最後の Ctrl+V を送り直した時刻)が扱い済みより新しいもの。
        撮り足し・選び直し・最後のコマの除外・同じ通知の再送では sent_at が進まないので出ない。"""
        sent = payload.get("sent_at")
        sent = float(sent) if isinstance(sent, (int, float)) and not isinstance(sent, bool) else None
        pending = payload.get("pending")
        pending = pending if isinstance(pending, int) and not isinstance(pending, bool) else 0
        if nxt is not None:
            self._end_token += 1   # 次がある=続いている。待っているものは取り消す
            if sent is not None and (self._end_last_sent is None or sent > self._end_last_sent):
                self._end_last_sent = sent
            return
        if sent is None or (self._end_last_sent is not None and sent <= self._end_last_sent):
            return
        if pending > 0:
            self._end_token += 1   # 順番待ちが残っている。0 になった通知(より新しい sent_at)を待つ
            return
        self._end_last_sent = sent
        mode = self._fifo_cfg["end_prompt"]
        if mode == "off":
            return
        self._end_token += 1
        delay = self._fifo_cfg["end_dialog_delay_ms"] / 1000.0
        self._end_arm(self._end_token, sent + delay - time.time())

    def _end_arm(self, token: int, wait_s: float):
        QTimer.singleShot(max(0, int(wait_s * 1000)), lambda: self._end_fire(token))

    def _end_fire(self, token: int):
        try:
            if token != self._end_token or self._fifo is None or self._fifo["next"] is not None:
                return   # 新しい通知・選び直し・撮り足し・モード終了
            if self._end_dialog is not None:
                return   # 二重には出さない
            if self._fifo_busy() or QApplication.activeModalWidget() is not None:
                self._end_arm(token, self._fifo_cfg["end_dialog_delay_ms"] / 1000.0)   # 済んでから改めて待つ
                return
            if self._fifo_cfg["end_prompt"] == "exit":
                self._end_apply(rapture_fifo_dialog.CHOICE_EXIT)
                return
            self._end_show()
        except RuntimeError:
            pass   # 待っている間に付箋が閉じられた

    def _end_show(self):
        if self.isMinimized() or not self.isVisible():
            self.showNormal()   # 最小化・一時非表示のままでは親の中央に出せない
        done = self._fifo_pasted_count()
        total = len(self.session.active())
        win = self._end_win32
        if win is None:
            win = self._end_win32 = rapture_fifo_dialog.Win32Foreground()

        def created(dialog):
            self._end_dialog = dialog

        def unfocused():
            rapture_ipc.send_to_main("rapture_fifo", ["notice", "end_dialog_unfocused"])

        try:
            choice = rapture_fifo_dialog.run_end_dialog(
                self, guard_ms=self._fifo_cfg["end_dialog_guard_ms"], win=win,
                message=f"最後の1枚まで貼りました（{done}/{total}）。",
                on_unfocused=unfocused, toast=show_toast, on_created=created)
        finally:
            self._end_dialog = None
        self._end_apply(choice)

    def _end_apply(self, choice: str):
        if self._fifo is None:
            return   # ダイアログ中に fifo_ended で終わった
        if choice == rapture_fifo_dialog.CHOICE_EXIT:
            if not rapture_ipc.send_to_main("rapture_fifo", ["stop"]):
                self.clear_fifo_marks()
        elif choice == rapture_fifo_dialog.CHOICE_RESTART:
            active = self.session.active()
            if not active:
                return
            self._fifo["pasted"] = set()
            self._fifo["next"] = active[0].frame_id
            self._fifo["unreadable"] = None
            self._fifo_sel_seq += 1
            self._fifo_restart_seq += 1
            self._write_manifest()
            self._fifo_sync_display()
            self.update()

    def clear_fifo_marks(self):
        """モードを抜ける(本体の fifo_ended・自分で止めたとき)。色枠・モード帯が消える。"""
        was = self._fifo is not None
        self._fifo = None
        self._fifo_sync_wanted = False
        self._end_token += 1
        if self._end_dialog is not None:
            self._end_dialog.force_close()   # ダイアログ中の fifo_ended は「このまま」扱いで閉じる
        if was:
            self._fifo_layout_changed()
            self._write_manifest()   # fifo 節を一覧から外す
        else:
            self.update()

    def _fifo_toggle(self):
        """右クリック: FIFO 貼り付けモードを開始/終了する。開始は、一覧に fifo.next と sel_seq を書いてから
        本体へ start を送り、表示を最初の「次」へ移す(設定 start_from。既定は先頭へ)。"""
        if self._fifo is not None:
            if not rapture_ipc.send_to_main("rapture_fifo", ["stop"]):
                self.clear_fifo_marks()   # 本体が居ないので終わりの知らせは来ない。表示だけ消す
            return
        active = self.session.active()
        if not active:
            show_toast("Rapture\n貼る連番がまだありません")
            return
        self._fifo_cfg = rapture_fifo_core.read_config(self.settings_path)
        current = self.session.current()
        if (self._fifo_cfg["start_from"] == "current" and current is not None
                and not current.excluded and not self._unsaved_view):
            first_next = current.frame_id
        else:
            first_next = active[0].frame_id
        self._fifo = {"next": first_next, "pasted": set(), "unreadable": None}
        self._fifo_sel_seq += 1
        self._write_manifest(hint=False)   # 本体へは下の start で知らせる
        if not self._manifest_path:
            self._fifo = None
            show_toast("Rapture\n貼る連番がまだありません")
            return
        args = ["start", self._manifest_path, str(first_next), "menu"]
        if not rapture_ipc.send_to_main("rapture_fifo", args):
            self._fifo = None
            self._write_manifest()
            show_toast("Rapture\ntray-tools 本体が動いていないため、順に貼れません")
            return
        self._fifo_layout_changed()
        if self._unsaved_view:
            self._fifo_return_from_unsaved()
        else:
            self._fifo_sync_display()

    def closeEvent(self, event):
        self._end_token += 1
        if self._end_dialog is not None:
            self._end_dialog.force_close()
        if self._long is not None:
            session, self._long = self._long, None
            session.cancel()
        # 閉じたことを一覧に残す(FIFO は付箋が閉じても続けられる)。
        try:
            self._write_manifest(closed=True)
        except Exception:  # noqa: BLE001
            pass
        super().closeEvent(event)

    def _open_frame_location(self, frame):
        try:
            if sys.platform == "darwin":
                import capture_mac
                capture_mac.reveal(frame.path)
                return
            subprocess.Popen(["explorer", f"/select,{frame.path}"])
        except OSError as e:
            show_toast(f"Rapture\n開けませんでした\n{e}")

    def _strip_context_menu(self, index, global_pos):
        """帯・サムネ列の右クリックメニュー(index は有効なコマの中の位置)。"""
        active = self.session.active()
        menu = QMenu(self)
        frame = active[index] if index is not None and 0 <= index < len(active) else None
        act_show = act_exclude = act_open = None
        if frame is not None:
            act_show = menu.addAction(
                "このコマを次に貼る" if self._fifo is not None else "このコマを表示")
            act_exclude = menu.addAction("このコマを除外")
            act_exclude.setEnabled(self._can_exclude())
        act_undo = menu.addAction("除外を取り消す")
        last = self._undo_log.peek()
        act_undo.setEnabled(last is not None and last[0] == "exclude")
        if frame is not None:
            act_open = menu.addAction("ファイルの場所を開く")
        ext_actions = self._add_ext_menu_items(menu, strip=True)
        chosen = menu.exec(global_pos)
        if chosen is None:
            return
        if chosen in ext_actions:
            ext_actions[chosen]()
            return
        if chosen == act_show:
            self._show_frame(frame.frame_id)   # モード中は表示を変えた=次に貼るコマの選択
        elif chosen == act_exclude:
            self._exclude_frame(frame.frame_id)
        elif chosen == act_undo:
            self.undo()
        elif chosen == act_open:
            self._open_frame_location(frame)

    # ---------------------------------------------------------------
    # 第4段階(rapture_ext.py): この1枚を撮り直す(差し替え)・連番を詰める・スマホへ送る(QR)
    # ---------------------------------------------------------------
    def _ext_config(self) -> dict:
        return rapture_ext.read_ext_config(self.settings_path)

    def _add_ext_menu_items(self, menu, strip: bool = False) -> dict:
        """第4段階の項目を menu へ足し、{QAction: 実行する関数} を返す。

        右クリックメニューの本体(contextMenuEvent)を最小の差分で保つため、項目の追加と
        実行の対応はここへまとめてある(呼び出し側は「選ばれたらここの関数を呼ぶ」だけ)。
        strip=True は帯・サムネ列のメニュー(連番を詰めるだけ)。"""
        actions = {}
        if self.close_on_escape:
            return actions   # 全画面に書き込む付箋はセッションを持たない
        menu.addSeparator()
        if not strip:
            act = menu.addAction("この1枚を撮り直す（差し替え）")
            act.setEnabled(self._can_retake())
            actions[act] = self._retake_current
        if not strip and self._current_is_long():
            act = menu.addAction("縦長を分けて連番にする（1枚ずつ貼る用）")
            act.setEnabled(self._fifo is None)
            actions[act] = self._split_long
            if ocr_win.available():
                act = menu.addAction("縦長の文字をすべて取り出す（OCR）")
                actions[act] = self._ocr_long
        if self.session.active():
            act = menu.addAction(f"PowerPoint に書き出す（{len(self.session.active())}枚）")
            actions[act] = self._export_pptx
        act = menu.addAction("連番を詰める")
        act.setEnabled(self._compact_available())
        actions[act] = self._compact_sequence
        if not strip and rapture_ext.phone_enabled(self.settings_path):
            act = menu.addAction("スマホへ送る（QR）")
            actions[act] = self._send_to_phone
        return actions

    # --- 書き出し(rapture_export.py): PowerPoint・縦長の分割・縦長の文字 ---
    def _current_is_long(self) -> bool:
        frame = self.session.current()
        return (frame is not None and not frame.excluded and not self._unsaved_view
                and self._frame_is_long(frame))

    def _frame_is_long(self, frame) -> bool:
        return rapture_export.is_long(frame.width, frame.height, frame.frame_id in self._long_views)

    @staticmethod
    def _png_bytes(image: QImage) -> bytes:
        buffer = QBuffer()
        buffer.open(QIODevice.WriteOnly)
        image.save(buffer, "PNG")
        data = bytes(buffer.data())
        buffer.close()
        return data

    @staticmethod
    def _long_pieces(image: QImage, piece=None) -> list:
        """縦長の絵を、文字の行を割らない所で上から順に切ったもの。"""
        rows = rapture_export.split_rows(
            rapture_long.image_to_array(image),
            piece or image.width() * rapture_export.PIECE_RATIO)
        return [image.copy(0, top, image.width(), bottom - top) for top, bottom in rows]

    def _export_slides(self, missing: list):
        """PowerPoint に渡す絵を1枚ずつ作る(描き込み込み)。読めないコマは missing へ。

        分けて連番にした縦長の元は、分けた方が入るので飛ばす。"""
        active = self.session.active()
        for frame in active:
            parts = self._split_parts.get(frame.frame_id)
            if parts and any(f.frame_id in parts for f in active):
                continue
            image = self._load_frame_image(frame)
            if image is None:
                missing.append(Path(frame.path).name)
                continue
            marks = [a for a in self._annotations.get(frame.frame_id, [])
                     if self.measure_in_output or not sticky_measure.is_measurement(a)]
            info = {"dpr": frame.dpr, "name": Path(frame.path).stem}
            if marks:
                image = render_annotated(image, marks)
            pieces = ([image] if not self._frame_is_long(frame)
                      else self._long_pieces(image))
            for piece in pieces:
                if len(pieces) == 1 and not marks:
                    data = Path(frame.path).read_bytes()    # 保存したファイルをそのまま入れる
                else:
                    data = self._png_bytes(piece)
                yield dict(info, data=data, width=piece.width(), height=piece.height())

    def _export_pptx(self):
        """連番を、撮った順に1枚1スライドの .pptx にする。保存先は画像と同じフォルダ。"""
        if not rapture_export.pptx_available():
            show_toast("Rapture\nPowerPoint への書き出しには部品（python-pptx）が必要です\n"
                       "setup.py をもう一度実行すると入ります")
            return
        QGuiApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            missing = []
            folder = Path(self.session.active()[0].path).parent
            path = rapture_session.unique_path(folder / f"{self.session_stem or 'capture'}.pptx")
            count = rapture_export.write_pptx(path, self._export_slides(missing))
        except Exception as e:  # noqa: BLE001  付箋のスロットから投げ切らない
            show_toast(f"Rapture\nPowerPoint に書き出せませんでした\n{e}")
            return
        finally:
            QGuiApplication.restoreOverrideCursor()
        note = f"\n読めなかった {len(missing)} 枚は入っていません" if missing else ""
        show_toast(f"Rapture\nPowerPoint に書き出しました（{count}枚）\n{path.name}{note}")
        self._open_frame_location(SimpleNamespace(path=str(path)))

    def _split_long(self):
        """縦長のコマを切り分けて、続きの連番として保存する。元のコマは残す。

        分けた1枚目を表示するので、そのまま FIFO 貼り付けモードを始めれば上から順に貼れる。"""
        if not self._current_is_long() or self._capturing:
            return
        try:
            self._flush_full()
            source = self.session.current()
            image = render_annotated(self.base_image, self._export_actions())
            added = []
            for piece in self._long_pieces(image):
                piece.setDevicePixelRatio(source.dpr or 1.0)
                number = self.session.next_number
                path = save_image(piece, self.capture_settings, stem=self.session_stem, index=number)
                if path is None:
                    break
                frame = self.session.add(path, number=number, width=piece.width(),
                                         height=piece.height(), dpr=source.dpr)
                self._thumbs[frame.frame_id] = self._make_thumb(piece)
                self._annotations[frame.frame_id] = []
                added.append(frame)
            if not added:
                show_toast("Rapture\n保存に失敗しました")
                return
            self.session_index = self.session.next_number - 1
            self._split_parts[source.frame_id] = {f.frame_id for f in added}
            self._commit_compaction()
            self._last_saved_image = None
            self._show_frame(added[0].frame_id, reset_zoom=True, select=False)
            self._write_manifest()
            show_toast(f"Rapture\n{len(added)}枚に分けました（-{added[0].number:03d} から）\n"
                       "「FIFO 貼り付けモード」で上から順に貼れます")
        except Exception as e:  # noqa: BLE001
            show_toast(f"Rapture\n分けられませんでした\n{e}")

    def _ocr_long(self):
        """縦長の画像の文字を、上から少しずつ読んでつなぐ。

        一度に読ませると大きさの上限で縮められて化けるので、行の間で切って読む。"""
        try:
            self._flush_full()
            pngs = [self._png_bytes(self._ocr_target_image(p, 2.0))
                    for p in self._long_pieces(self.base_image, 1500)]
        except Exception as e:  # noqa: BLE001
            show_toast(f"Rapture\nOCR の準備に失敗しました\n{e}")
            return
        show_toast(f"Rapture\n文字を読み取っています…（{len(pngs)}回に分けて読みます）")

        def work():
            try:
                texts = [ocr_win.recognize_png(png) for png in pngs]
                self._ocr_bridge.done.emit("\n".join(t for t in texts if t))
            except Exception as e:  # noqa: BLE001
                self._ocr_bridge.done.emit(e)

        threading.Thread(target=work, daemon=True).start()

    # --- この1枚を撮り直す(差し替え) ---
    def _can_retake(self) -> bool:
        frame = self.session.current()
        return (frame is not None and not frame.excluded and not self._unsaved_view
                and self._long_view() is None and not self._capturing and not self._phone_busy)

    def _retake_current(self):
        """いま表示中のコマのファイルを、いまの画面で撮り直して置き換える(番号は変わらない)。

        「ミスした1枚を撮り直したい」を、除外＋撮影(欠番が出る・順番が最後になる)より素直にやる。
        置き換える前のファイルのバイト列と描き込みは控え、Ctrl+Z で戻せる。"""
        if not self._can_retake():
            if self._unsaved_view:
                show_toast("Rapture\n保存していない絵は差し替えられません\n(←→で元のコマへ戻れます)")
            return
        frame = self.session.current()
        self._flush_full()
        self._capturing = True
        self._retake_target = frame.frame_id
        dismiss()
        self.hide()
        QTimer.singleShot(RECAPTURE_DELAY_MS, self._perform_retake)

    def _write_image_file(self, image: QImage, path: str) -> bool:
        """差し替え用の書き出し。形式は置き換えるファイルの拡張子に合わせる(jpg のコマは jpg のまま)。"""
        target = str(self._retake_final_path or path)
        if target.lower().endswith((".jpg", ".jpeg")):
            quality = int((self.capture_settings or {}).get("jpeg_quality", 90))
            return image.convertToFormat(QImage.Format_RGB32).save(path, "JPG", quality)
        return image.save(path, "PNG")

    def _perform_retake(self):
        try:
            frame = self.session.get(self._retake_target)
            if frame is None or frame.excluded:
                return
            new_image = self._grab_self_region()
            old_image = self._image_cache.get(frame.frame_id)
            if old_image is None:
                old_image = self._load_frame_image(frame)
            if old_image is not None and new_image == old_image:
                show_toast("Rapture\n変化がないので差し替えませんでした")
                return
            old_bytes = None
            if os.path.exists(frame.path):
                try:
                    old_bytes = rapture_session.read_file_bytes(frame.path)
                except OSError as e:
                    show_toast(f"Rapture\n差し替えできませんでした(ファイルはそのままです)\n{e}")
                    return
            self._retake_final_path = frame.path
            try:
                ok, reason = rapture_ext.replace_file_atomic(
                    frame.path, lambda tmp: self._write_image_file(new_image, tmp))
            finally:
                self._retake_final_path = None
            if not ok:
                show_toast(f"Rapture\n差し替えできませんでした(ファイルはそのままです)\n{reason}")
                return
            self._replace_serial += 1
            key = self._replace_serial
            if old_bytes is not None:
                self._replaced_bytes.put(key, old_bytes)
            meta = (frame.width, frame.height, frame.dpr, frame.captured_at)
            old_actions = self._annotations.get(frame.frame_id, [])
            self._annotations[frame.frame_id] = []   # 撮り直した絵に前の描き込みは合わない(Ctrl+Z で戻る)
            self._undo_log.push("replace", (frame.frame_id, key, old_actions, meta))
            frame.width, frame.height = new_image.width(), new_image.height()
            frame.dpr = new_image.devicePixelRatio() or 1.0
            frame.captured_at = time.time()
            frame.missing = False
            self._thumbs[frame.frame_id] = self._make_thumb(new_image)
            self._image_cache.discard(frame.frame_id)
            if self.session.latest() is frame:
                self._last_saved_image = new_image.copy()
            self._show_frame(frame.frame_id, image=new_image, reset_zoom=True, select=False)
            self._write_manifest_safely()   # FIFO が読む一覧(大きさ・撮影時刻)を更新
            show_toast(f"Rapture\n{Path(frame.path).name} を差し替えました\n(Ctrl+Z で戻せます)")
        except Exception as e:  # noqa: BLE001  Qt のスロットから投げ切ると常駐アプリごと落ちる
            show_toast(f"Rapture\n差し替えに失敗しました\n{e}")
        finally:
            self._capturing = False
            self._retake_target = None
            try:
                self.show()
            except RuntimeError:
                pass

    def _undo_replace(self, target) -> bool:
        """差し替えを戻す。履歴の項目として片付いたら True、書き戻せず残すなら False。"""
        frame_id, key, old_actions, meta = target
        frame = self.session.get(frame_id)
        if frame is None or frame.excluded:
            return True
        data = self._replaced_bytes.take(key)
        if data is None:
            show_toast("Rapture\n差し替え前の絵は付箋の中では戻せません")
            return True
        ok, reason = rapture_ext.write_bytes_atomic(frame.path, data)
        if not ok:
            self._replaced_bytes.put(key, data)
            show_toast(f"Rapture\n差し替えを戻せませんでした\n{reason}")
            return False
        frame.width, frame.height, frame.dpr, frame.captured_at = meta
        self._annotations[frame_id] = old_actions
        self._image_cache.discard(frame_id)
        image = self._load_frame_image(frame)
        if image is not None:
            self._thumbs[frame_id] = self._make_thumb(image)
        if self.session.latest() is frame:
            self._refresh_last_saved()
        self._show_frame(frame_id, image=image, select=False)
        self._write_manifest_safely()
        show_toast(f"Rapture\n{Path(frame.path).name} を差し替え前へ戻しました")
        return True

    # --- 連番を詰める ---
    def _compact_blocked_reason(self):
        """詰められない状況の説明(詰められるなら None)。"""
        if self._capturing:
            return "撮影中は詰められません"
        if self._phone_busy:
            return "スマホへ送る画面を閉じてから詰めてください"
        if self._fifo is not None:
            # FIFO 貼り付け中は本体がファイル名で貼る。リネーム途中に読むとコマが飛ばされる
            return "FIFO 貼り付けモード中は詰められません\n(先にモードを終了してください)"
        return None

    def _compact_available(self) -> bool:
        if self._compact_blocked_reason() is not None:
            return False
        plan = rapture_ext.plan_compaction(self.session.active())
        return bool(plan.moves) or not plan.ok

    def _confirm_compact(self, plan) -> bool:
        box = QMessageBox(self)
        box.setWindowTitle("連番を詰める")
        box.setIcon(QMessageBox.Question)
        box.setText(rapture_ext.summarize_plan(plan))
        box.setStandardButtons(QMessageBox.Yes | QMessageBox.No)
        box.setDefaultButton(QMessageBox.No)
        return box.exec() == QMessageBox.Yes

    def _compact_sequence(self):
        """欠番(除外で空いた番号)を詰めて、ファイル名を 1..N に付け直す(手動操作)。

        名前が衝突しない2段階のリネーム。途中で失敗したら元の名前へ全部戻す。成功したら
        付箋が開いている間は Ctrl+Z で元の名前へ戻せる(除外の取り消しより新しい項目なので、
        先にこれが戻り、そのあと除外が戻せる。ごみ箱の控えの名前と食い違わない)。"""
        reason = self._compact_blocked_reason()
        if reason is not None:
            show_toast(f"Rapture\n{reason}")
            return
        self._flush_full()
        plan = rapture_ext.plan_compaction(self.session.active())
        if not plan.ok:
            show_toast(f"Rapture\n{plan.reason}")
            return
        if not plan.moves:
            show_toast("Rapture\n詰める欠番はありません")
            return
        if self._ext_config()["compact_confirm"] and not self._confirm_compact(plan):
            return
        result = rapture_ext.apply_renames([(m.old_path, m.new_path) for m in plan.moves])
        if not result.ok:
            extra = ""
            if result.stranded:
                extra = "\n戻しきれなかったファイルがあります: " + ", ".join(
                    Path(n).name for n, _ in result.stranded[:3])
            show_toast(f"Rapture\n連番を詰められませんでした(元の名前へ戻しました)\n{result.error}{extra}")
            return
        old_next = self.session.next_number
        for move in plan.moves:
            frame = self.session.get(move.frame_id)
            frame.path = move.new_path
            frame.number = move.new_number
        self.session.next_number = max(f.number for f in self.session.active()) + 1
        self.session_index = self.session.next_number - 1
        self._undo_log.push("compact", {"moves": plan.moves, "old_next": old_next})
        self.update()
        self._write_manifest_safely()   # ファイル名が変わったので、FIFO が読む一覧を書き直す
        show_toast(f"Rapture\n連番を詰めました({len(plan.moves)}個)\n(Ctrl+Z で戻せます)")

    def _commit_compaction(self):
        """新しいコマを撮ったら、それより前の「連番を詰めた」を確定させる(もう Ctrl+Z では戻さない)。

        撮った絵は詰めたあとの番号の続きに入るので、あとから元の名前へ戻すと番号がぶつかる。
        詰める前に除外していたコマの取り消しも、元の番号が別のファイルに使われているため同時に
        閉じる(除外したファイルはごみ箱に残っている)。"""
        items = []
        while True:
            entry = self._undo_log.pop()
            if entry is None:
                break
            items.append(entry)
        items.reverse()
        last = max((i for i, e in enumerate(items) if e[0] == "compact"), default=-1)
        for i, (kind, target) in enumerate(items):
            if kind == "compact":
                continue
            if kind == "exclude" and i < last:
                self._excluded_bytes.take(target[0])
                continue
            self._undo_log.push(kind, target)

    def _undo_compact(self, target) -> bool:
        """連番を詰めたのを元の名前へ戻す。履歴の項目として片付いたら True、戻せず残すなら False。"""
        moves = target["moves"]
        pairs = []
        for move in moves:
            frame = self.session.get(move.frame_id)
            if frame is not None and not frame.excluded:
                pairs.append((move.new_path, move.old_path))
        result = rapture_ext.apply_renames(pairs)
        if not result.ok:
            show_toast(f"Rapture\n連番を詰める前へ戻せませんでした\n{result.error}")
            return False
        for move in moves:
            frame = self.session.get(move.frame_id)
            if frame is not None:
                frame.path = move.old_path
                frame.number = move.old_number
        self.session.next_number = target["old_next"]
        self.session_index = self.session.next_number - 1
        self.update()
        self._write_manifest_safely()
        show_toast("Rapture\n連番を詰める前の名前へ戻しました")
        return True

    # --- スマホへ送る(QR) ---
    def _send_to_phone(self):
        """いま表示している絵(描き込み込み。保存・コピーと同じレンダリング)を、スマホへ QR で渡す。

        あっふの C→S と同じ仕組み(filer_phone.show_share_dialog。LAN の中だけ・合言葉入りの URL)を、
        付箋のプロセスの中でそのまま使う。画像は %TEMP%\\traytools-rapture-phone\\ の一時 PNG で、
        画面(モーダル)を閉じたら消す(開きっぱなしでも15分で閉じる)。付箋を閉じても送信が続く
        作りにはしていない(画面を閉じる=サーバを止める、が あっふ と同じで、漏れる口を残さない)。"""
        if not rapture_ext.phone_enabled(self.settings_path):
            show_toast("Rapture\nスマホへ送るは、この環境では使えません")
            return
        if self._phone_busy or self._capturing:
            return
        path = None
        try:
            self._flush_full()
            rendered = render_annotated(self.base_image, self._export_actions())
            path = rapture_ext.write_phone_png(rendered)
            if path is None:
                show_toast("Rapture\nスマホへ送る絵を書き出せませんでした")
                return
            import filer_phone
            self._phone_busy = True
            try:
                downloads = filer_phone.show_share_dialog(
                    self, [str(path)], app_name="Rapture", with_edits=False)
            except ImportError:
                show_toast("Rapture\nQR の生成に segno が必要です\n(setup.py を実行すると入ります)")
                return
            finally:
                self._phone_busy = False
            show_toast(f"Rapture\nスマホへ送る: 終わりました({downloads}件ダウンロード)")
        except Exception as e:  # noqa: BLE001  付箋プロセスのスロット。投げ切ると付箋の中身を失う
            show_toast(f"Rapture\nスマホへ送れませんでした\n{e}")
        finally:
            if path is not None:
                rapture_ext.remove_quietly(path)

    # --- 帯・サムネ列の描画 ---
    def _draw_strip(self, painter: QPainter):
        if not self._strip_visible():
            return
        rect = self._strip_rect()
        painter.fillRect(rect, STRIP_BG_COLOR)
        active = self.session.active()
        count = len(active)
        current = -1 if self._unsaved_view else self.session.index_of(self.session.current_id)
        top, height = rect.top() + 1, max(1, rect.height() - 2)
        marks = self._fifo
        painter.setPen(Qt.NoPen)
        for x0, x1, first, last in rapture_session.strip_segments(rect.width(), count):
            if first <= current <= last:
                color = STRIP_CURRENT_COLOR
            elif any(active[i].missing for i in range(first, last + 1)):
                color = STRIP_MISSING_COLOR
            elif marks is not None and any(
                    active[i].frame_id in marks["pasted"] for i in range(first, last + 1)):
                color = FIFO_PASTED_COLOR
            else:
                color = STRIP_CELL_COLOR
            painter.fillRect(QRect(x0, top, x1 - x0, height), color)
            if marks is not None and marks["next"] is not None and any(
                    active[i].frame_id == marks["next"] for i in range(first, last + 1)):
                # 次に貼るコマ(=表示中)は、白に変えて上辺に青い太線(青▲は表示中と重複するので廃止)
                painter.fillRect(QRect(x0, rect.top(), x1 - x0, min(3, rect.height())), FIFO_NEXT_COLOR)
        # いちばん新しいコマは右端の細い印で示す
        painter.fillRect(QRect(rect.right() - 1, rect.top(), 2, rect.height()), STRIP_LATEST_COLOR)

    def _draw_thumb_row(self, painter: QPainter):
        if not (self._strip_visible() and self._row_visible and self._row_enabled()):
            return
        active = self.session.active()
        band = self._thumb_row_rect()
        painter.fillRect(band, THUMB_ROW_BG_COLOR)
        items, hidden_left, hidden_right = self._thumb_row_items()
        thumb_height = self._rapture_cfg["thumb_height"]
        top = band.top() + THUMB_ROW_PAD
        current = self.session.index_of(self.session.current_id)
        for index, x0, x1 in items:
            thumb = self._thumbs.get(active[index].frame_id)
            target = QRect(x0, top, x1 - x0, thumb_height)
            if thumb is not None:
                painter.drawImage(target, thumb)
            if index == self._hover_index:
                painter.setPen(QPen(THUMB_FRAME_COLOR, 2))
            elif index == current and not self._unsaved_view:
                painter.setPen(QPen(THUMB_CURRENT_COLOR, 3 if self._fifo is not None else 2))
            else:
                painter.setPen(Qt.NoPen)
            painter.setBrush(Qt.NoBrush)
            painter.drawRect(target.adjusted(0, 0, -1, -1))
            marks = self._fifo
            if marks is not None and active[index].frame_id in marks["pasted"]:
                # 貼り終えたコマは右上に緑の印(次に貼るコマ=表示中は青い太枠で示す)
                painter.fillRect(QRect(target.right() - 9, target.top(), 10, 10), FIFO_PASTED_COLOR)
        painter.setFont(THUMB_LABEL_FONT)
        painter.setPen(THUMB_FRAME_COLOR)
        label_rect = QRect(THUMB_ROW_PAD, band.bottom() - THUMB_LABEL_HEIGHT - 1,
                           band.width() - THUMB_ROW_PAD * 2, THUMB_LABEL_HEIGHT)
        hover = self._hover_index
        if hover is not None and 0 <= hover < len(active):
            frame = active[hover]
            label = f"{hover + 1}/{len(active)}  -{frame.number:03d}"
            if self._fifo is not None:
                label += "（クリックで次に貼るコマにします）"
            painter.drawText(label_rect, Qt.AlignCenter, label)
        if hidden_left:
            painter.drawText(label_rect, Qt.AlignLeft | Qt.AlignVCenter, f"‹ {hidden_left}")
        if hidden_right:
            painter.drawText(label_rect, Qt.AlignRight | Qt.AlignVCenter, f"{hidden_right} ›")

    def _show_strip_tooltip(self, index, global_pos):
        active = self.session.active()
        if index is None or not 0 <= index < len(active):
            return
        frame = active[index]
        QToolTip.showText(global_pos, f"{index + 1}/{len(active)}  {Path(frame.path).name}", self)

    def showEvent(self, event):
        super().showEvent(event)
        # move()はウインドウ枠(タイトルバー込み)の左上を指定するため、タイトルバーが
        # 付いた状態だと中身がその分だけ下にずれる。実際に表示されてOSが確定した
        # frameGeometry と geometry(中身の座標)との差分を使って位置を補正する。
        # 表示直後はOSがまだ装飾サイズを確定していないことがあるため次のイベント
        # ループで補正する。不具合1対策でこれは初回表示時のみ行う。
        if not self._aligned_once:
            self._aligned_once = True
            QTimer.singleShot(0, self._align_to_target_pos)
        self._apply_taskbar_identity()
        if sys.platform == "darwin":
            import capture_mac
            capture_mac.float_window(self, capture_mac.LEVEL_STICKY if self.always_on_top else 0)

    def _apply_taskbar_identity(self):
        """タスクバーのボタンを中クリックしたとき、新しい撮影が始まるようにする。
        Windows は中クリックで「そのアプリの新しい窓」を起動するので、窓に再起動コマンド
        (本体へ撮影開始を頼む呼び出し)を書いておく。失敗しても付箋は普通に使える。
        ピン留めされたボタンでは、ピン留め側のショートカットが優先される。"""
        if getattr(self, "_taskbar_identity_done", False) or sys.platform != "win32":
            return
        self._taskbar_identity_done = True
        try:
            import filer_shell
            import traytools_send
            here = Path(__file__).resolve().parent
            icon = here / "icons" / "rapture.ico"
            command = (f'"{traytools_send.pythonw_executable()}" '
                       f'"{here / "traytools_send.py"}" feature capture')
            filer_shell.set_taskbar_identity(
                int(self.winId()), TASKBAR_APP_ID, command, str(icon), "Rapture")
        except Exception:  # noqa: BLE001
            pass

    def _align_to_target_pos(self):
        frame_offset = self.geometry().topLeft() - self.frameGeometry().topLeft()
        self.move(self._target_global_pos - frame_offset)

    # ---------------------------------------------------------------
    # 描画
    # ---------------------------------------------------------------
    def _scaled_base_pixmap(self):
        """ズーム中の表示用画像。画面の実ピクセルの大きさに、面積平均(縮小)や補間(拡大)で
        一度だけ作り直して使い回す(描くたびに間引きで縮めると文字が潰れるため)。
        等倍(ズーム 1.0 で画像の dpr が窓と同じ)なら None を返して、そのまま描く。"""
        base = self.base_pixmap
        win_dpr = self.devicePixelRatioF() or 1.0
        base_dpr = base.devicePixelRatio() or 1.0
        zoom = self.zoom_factor
        if abs(zoom - 1.0) < 1e-6 and abs(win_dpr - base_dpr) < 1e-6:
            return None
        logical_w = base.width() / base_dpr
        logical_h = base.height() / base_dpr
        if self._long_view() is not None:
            # 縦長のコマは全体を作り直すと重い。見えている所だけを、送るたびに作る。
            y0 = int(self._long_offset() * base_dpr)
            rows = math.ceil(self._image_area_height() / zoom * base_dpr) + 2
            rect = QRect(0, y0, base.width(), min(rows, base.height() - y0))
            size = QSize(max(1, round(logical_w * zoom * win_dpr)),
                         max(1, round(rect.height() / base_dpr * zoom * win_dpr)))
            piece = self.base_image.copy(rect) if self._pending_full is None else base.copy(rect).toImage()
            pixmap = QPixmap.fromImage(piece.scaled(size, Qt.IgnoreAspectRatio, Qt.SmoothTransformation))
            pixmap.setDevicePixelRatio(win_dpr)
            return pixmap
        target_w = max(1, round(logical_w * zoom * win_dpr))
        target_h = max(1, round(logical_h * zoom * win_dpr))
        key = (base.cacheKey(), target_w, target_h, win_dpr)
        cached = getattr(self, "_scaled_cache", None)
        if cached is not None and cached[0] == key:
            return cached[1]
        image = base.toImage()
        # 大きく縮めるときは、半分ずつ縮めてから仕上げる(一気に縮めるより文字の線が残る)
        while image.width() >= target_w * 2 and image.height() >= target_h * 2:
            image = image.scaled(max(target_w, image.width() // 2),
                                 max(target_h, image.height() // 2),
                                 Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
        image = image.scaled(target_w, target_h, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
        pixmap = QPixmap.fromImage(image)
        pixmap.setDevicePixelRatio(win_dpr)
        self._scaled_cache = (key, pixmap)
        return pixmap

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setRenderHint(QPainter.SmoothPixmapTransform)
        scaled = self._scaled_base_pixmap()
        offset = self._long_offset()
        if self._long_view() is not None:
            # 送った分だけずらす。描き込みも画像と一緒に動く(座標は画像の側で持っている)
            painter.setClipRect(QRect(0, 0, self.width(), self._image_area_height()))
            if scaled is not None:
                painter.drawPixmap(0, 0, scaled)
                painter.scale(self.zoom_factor, self.zoom_factor)
                painter.translate(0, -offset)
            else:
                dpr = self.base_pixmap.devicePixelRatio() or 1.0
                offset = round(offset * dpr) / dpr      # 画素の境目に合わせる(文字がぼけない)
                painter.translate(0, -offset)
                painter.drawPixmap(0, 0, self.base_pixmap)
        elif scaled is not None:
            # 縮小・拡大時は、あらかじめ高品質に作り直した画像をそのまま(等倍で)貼る
            painter.drawPixmap(0, 0, scaled)
            painter.scale(self.zoom_factor, self.zoom_factor)
        else:
            painter.scale(self.zoom_factor, self.zoom_factor)
            painter.drawPixmap(0, 0, self.base_pixmap)

        for action in self.actions_history:
            draw_action(painter, action)

        # 描画中のストロークはまだactions_historyに入っていないため、ここで別途描画する。
        # これが無いとマウスボタンを離すまで線が見えないことになる。
        if self._current_stroke is not None:
            draw_action(painter, self._current_stroke)

        # OCR の範囲指定中は、ドラッグ中の矩形を画像座標で重ねて描く。
        if self._ocr_drag_start is not None and self._ocr_drag_current is not None:
            rect = QRectF(self._ocr_drag_start, self._ocr_drag_current).normalized()
            painter.setPen(QPen(QColor(0, 120, 215), 2.0 / max(self.zoom_factor, 0.01)))
            painter.setBrush(QColor(0, 120, 215, 40))
            painter.drawRect(rect)

        # スポイト/定規のプレビュー(まだ actions_history に入っていない1件)。
        preview = self._measure_preview()
        if preview is not None:
            draw_action(painter, preview)

        # バッジはウィジェットへの直接描画で済ませる。保存/コピーが使う render_annotated() は
        # base_image と actions_history からしか絵を作らないため、これで保存画像には混ざらない。
        painter.resetTransform()
        painter.setClipping(False)
        self._draw_long_bar(painter)
        self._draw_fifo_frame(painter)
        self._draw_fifo_band(painter)
        self._draw_strip(painter)
        self._draw_session_badge(painter)
        self._draw_thumb_row(painter)

        # 付箋プロセスが仕込む「最初に描き終わったら1回だけ呼ぶ」計測(rapture_timing.log)。
        # 描画を遅らせないよう、時刻だけ取って書き込みは次のイベントループへ回す。
        # 計測の失敗で描画を止めない(paintEvent の例外はプロセスごと落としうる)。
        callback = getattr(self, "_after_first_paint", None)
        if callback is not None:
            self._after_first_paint = None
            try:
                painted_ms = time.time() * 1000.0
                QTimer.singleShot(0, lambda: callback(painted_ms))
            except Exception:  # noqa: BLE001
                pass

    def _draw_session_badge(self, painter: QPainter):
        """左上の隅に「このセッションで何枚目か」を小さく出す。撮ったつもりで撮れていない、
        逆に連打で増えすぎている、といったズレにその場で気付けるようにするためのもの。
        ウィジェット座標で描くのでCtrl+ホイールのズームでは大きさが変わらない。"""
        text = self._badge_text()
        if text is None:
            return  # まだ1枚も保存していないセッションでは出さない

        painter.setFont(BADGE_FONT)
        metrics = painter.fontMetrics()
        rect = QRect(
            BADGE_MARGIN,
            BADGE_MARGIN,
            metrics.horizontalAdvance(text) + BADGE_PADDING_X * 2,
            metrics.height() + BADGE_PADDING_Y * 2,
        )

        painter.setPen(Qt.NoPen)
        painter.setBrush(self._fifo_color() if self._fifo is not None and not self._unsaved_view
                         else BADGE_BG_COLOR)
        painter.drawRoundedRect(rect, BADGE_RADIUS, BADGE_RADIUS)
        painter.setPen(BADGE_TEXT_COLOR)
        painter.drawText(rect, Qt.AlignCenter, text)

    # --- FIFO 貼り付けモードの見た目(paintEvent の上乗せだけ。保存・コピー・OCR・スマホ送信・撮り直しは
    #     元の画像(base_image)から作るので、ここで描いたものは絶対に混ざらない) ---
    def _fifo_color(self) -> QColor:
        return FIFO_DONE_COLOR if self._fifo is not None and self._fifo["next"] is None else FIFO_ACTIVE_COLOR

    def _draw_fifo_frame(self, painter: QPainter):
        """画像の外周に内側へ frame_px の色枠(窓は広げない)。小さな付箋でも画像が埋まらないよう太さを抑える。"""
        if self._fifo is None:
            return
        height = self._image_area_height()
        thick = min(int(self._fifo_cfg["frame_px"]), self.width() // 4, height // 4)
        if thick <= 0:
            return
        color = self._fifo_color()
        w = self.width()
        painter.fillRect(QRect(0, 0, w, thick), color)
        painter.fillRect(QRect(0, height - thick, w, thick), color)
        painter.fillRect(QRect(0, thick, thick, height - thick * 2), color)
        painter.fillRect(QRect(w - thick, thick, thick, height - thick * 2), color)

    def _fifo_band_text(self, width: int):
        """モード帯の (文面, 文字色)。"""
        fifo = self._fifo
        count = len(self.session.active())
        nid = fifo["next"]
        if fifo["unreadable"] is not None:
            frame = self.session.get(fifo["unreadable"])
            pos = self.session.index_of(fifo["unreadable"]) + 1
            label = rapture_fifo_core.circled(pos) if pos > 0 else (f"-{frame.number:03d}" if frame else "コマ")
            text = f"● {label} を読めません。←→で選び直すか 1つ飛ばす" if width >= 220 else f"● {label} を読めません"
            return text, FIFO_ERROR_TEXT_COLOR
        if nid is None:
            n = self._fifo_pasted_count()
            if width >= 320:
                return f"● FIFO 全部貼りました（{n}/{count}）　撮るか、付箋で選ぶと続きます", BADGE_TEXT_COLOR
            return f"● FIFO 全部貼りました（{n}/{count}）", BADGE_TEXT_COLOR
        frame = self.session.get(nid)
        pos = self.session.index_of(nid) + 1
        number = frame.number if frame is not None else 0
        circ = rapture_fifo_core.circled(pos)
        if self._unsaved_view:
            return f"次 {circ}（表示は未保存の撮り直し。貼るのは保存済みの {circ}）", FIFO_WARN_TEXT_COLOR
        if width >= 220:
            return f"● FIFO 貼り付け中　次 {circ}/{count}　-{number:03d}", BADGE_TEXT_COLOR
        return f"● FIFO 次 {circ}/{count}", BADGE_TEXT_COLOR

    def _draw_fifo_band(self, painter: QPainter):
        """画像の下・コマ送り帯の上のモード帯。有効なコマが1枚でも出す。"""
        if self._fifo is None or not self._mode_band_height_now():
            return
        rect = self._mode_band_rect()
        painter.fillRect(rect, self._fifo_color())
        text, color = self._fifo_band_text(rect.width())
        painter.setFont(FIFO_BAND_FONT)
        painter.setPen(color)
        inner = rect.adjusted(6, 0, -6, 0)
        shown = painter.fontMetrics().elidedText(text, Qt.ElideRight, max(1, inner.width()))
        painter.drawText(inner, Qt.AlignLeft | Qt.AlignVCenter, shown)

    def _to_image_coords(self, pos) -> QPointF:
        """ウインドウローカル座標(ズーム後の見た目座標)を、元画像座標系に変換する。"""
        return QPointF(pos.x() / self.zoom_factor, pos.y() / self.zoom_factor + self._long_offset())

    # ---------------------------------------------------------------
    # マウス操作: Ctrl+左ドラッグ=ペン描画 / 移動はタイトルバーのドラッグ(OS任せ)
    # ---------------------------------------------------------------
    def mousePressEvent(self, event):
        # モード帯の上は何もしない(描き込みの始点にもしない)。
        if (self._mode_band_height_now() and event.button() == Qt.LeftButton
                and self._mode_band_rect().contains(event.position().toPoint())):
            return
        # 帯・サムネ列の上の左クリックは、コマを選ぶ操作(下のどのモードよりも優先)。
        # 帯をなぞる操作は、途中は表示だけ変えて、離したときに(FIFO 貼り付けモード中は)次に貼るコマに選ぶ。
        if event.button() == Qt.LeftButton and not self._capturing:
            hit = self._strip_hit(event.position().toPoint())
            if hit is not None:
                kind, index = hit
                self._scrubbing = kind == "strip"
                if index is not None:
                    self._show_active_index(index, select=kind != "strip")
                return
        # 縦長のコマの右端は、スクロールバーとして使う。
        if (event.button() == Qt.LeftButton and self._long_bar_rect() is not None
                and event.position().x() >= self.width() - LONG_BAR_HIT):
            self._long_dragging = True
            self._long_bar_press(event.position().y())
            return
        # OCR の範囲指定中は、左ドラッグが矩形の指定になる(描画より優先)。
        if self._ocr_selecting and event.button() == Qt.LeftButton:
            self._ocr_drag_start = self._to_image_coords(event.position())
            self._ocr_drag_current = self._ocr_drag_start
            self.update()
            return
        # スポイト/定規のモード中は、Ctrl なしの左ボタンが測定になる(Ctrl+ドラッグのペンは生かす)。
        if (self._measure_mode is not None and event.button() == Qt.LeftButton
                and not event.modifiers() & Qt.ControlModifier):
            self._measure_press(event)
            return
        # 画像部分の左ドラッグでウインドウを動かす機能は廃止した。描き込もうとして
        # (Ctrlを押し損ねて)付箋ごと動かしてしまう事故が多かったため。この付箋は
        # FramelessWindowHint を使っておらずOS標準のタイトルバーがあるので、移動手段は
        # そちらのドラッグとして残っている。
        if event.button() == Qt.LeftButton and event.modifiers() & Qt.ControlModifier:
            self._drawing = True
            width = self.pen_width * (
                HIGHLIGHTER_WIDTH_MULTIPLIER if self.highlighter_enabled else 1
            )
            color = QColor(self.pen_color)
            if self.highlighter_enabled:
                color.setAlpha(HIGHLIGHTER_ALPHA)
            self._current_stroke = {
                "type": "stroke",
                "color": color,
                "width": width,
                "points": [self._to_image_coords(event.position())],
            }

    def mouseMoveEvent(self, event):
        if self._long_dragging:
            self._long_bar_press(event.position().y())
            return
        hit = self._strip_hit(event.position().toPoint())
        if self._scrubbing:
            # 左ボタンを押さえたまま帯をなぞる。帯の外へ出ても、端のコマまで追う。
            rect = self._strip_rect()
            count = len(self.session.active())
            index = rapture_session.strip_cell_index(event.position().x(), rect.width(), count)
            self._hover_index = self._row_center = index
            self._show_active_index(index, select=False)
            return
        if hit is not None:
            self._hide_row_timer.stop()
            kind, index = hit
            if kind == "strip" and index is not None:
                # カーソルの真上のコマを中心にサムネ列を出す
                self._row_visible = self._row_enabled()
                self._row_center = self._hover_index = index
                if not self._row_visible:
                    self._show_strip_tooltip(index, event.globalPosition().toPoint())
            elif kind == "row":
                self._hover_index = index   # 列の上では並びを動かさず、指しているサムネだけ強調
            self.update()
            return
        if self._row_visible and not self._hide_row_timer.isActive():
            self._hide_row_timer.start(THUMB_HIDE_DELAY_MS)
        if self._ocr_selecting and self._ocr_drag_start is not None:
            self._ocr_drag_current = self._to_image_coords(event.position())
            self.update()
            return
        if self._measure_mode is not None and not self._drawing:
            self._measure_hover = self._to_image_coords(event.position())
            self._measure_shift = bool(event.modifiers() & Qt.ShiftModifier)
            self.update()
            return
        if self._drawing and self._current_stroke is not None:
            self._current_stroke["points"].append(self._to_image_coords(event.position()))
            self.update()

    def mouseReleaseEvent(self, event):
        if self._long_dragging and event.button() == Qt.LeftButton:
            self._long_dragging = False
            return
        if self._scrubbing and event.button() == Qt.LeftButton:
            self._scrubbing = False
            if self._fifo is not None and not self._unsaved_view and self.session.current_id is not None:
                self._fifo_select_frame(self.session.current_id)   # 離したところが次に貼るコマ
            return
        if (self._ocr_selecting and event.button() == Qt.LeftButton
                and self._ocr_drag_start is not None):
            self._ocr_drag_current = self._to_image_coords(event.position())
            self._finish_ocr_selection()
            return
        if (self._measure_mode is not None and event.button() == Qt.LeftButton
                and not self._drawing):
            self._measure_release(event)
            return
        if event.button() == Qt.LeftButton:
            if self._drawing and self._current_stroke is not None:
                if len(self._current_stroke["points"]) > 1:
                    self._push_action(self._current_stroke)
                self._current_stroke = None
                self._drawing = False
                self.update()

    def mouseDoubleClickEvent(self, event):
        # 帯の上のダブルクリックは何もしない(一時非表示を帯で誤爆させない)
        if self._strip_hit(event.position().toPoint()) is not None:
            return
        if event.button() == Qt.LeftButton:
            self.hide()
            hide_ms = int(self.capture_settings.get("hide_duration_ms", 2000))
            QTimer.singleShot(hide_ms, self.show)

    # ---------------------------------------------------------------
    # ホイール: 通常=不透明度変更 / Ctrl+ホイール=ズーム
    # (縦長のコマ: 通常=上下に送る / Shift+ホイール=不透明度)
    # ---------------------------------------------------------------
    def wheelEvent(self, event):
        delta = event.angleDelta().y()
        if delta == 0:
            return

        # 帯・サムネ列の上のホイールは前/次のコマ(画像の上は今までどおり不透明度)
        if self._strip_hit(event.position().toPoint()) is not None:
            if not self._capturing:
                self._step_frame(-1 if delta > 0 else 1)
            return

        if event.modifiers() & Qt.ControlModifier:
            factor = ZOOM_STEP if delta > 0 else (1 / ZOOM_STEP)
            self._apply_zoom(self.zoom_factor * factor)
        elif self._long_max_offset() > 0 and self._long_view() is not None \
                and not event.modifiers() & Qt.ShiftModifier:
            self._long_scroll_by(-delta / 120 * LONG_WHEEL_STEP / self.zoom_factor)
        else:
            step = OPACITY_STEP if delta > 0 else -OPACITY_STEP
            floor = MIN_OPACITY
            if self._fifo is not None:
                floor = max(floor, self._fifo_cfg["min_opacity_in_mode"])   # モード中は色枠を見失わない下限
            new_opacity = min(1.0, max(floor, self.windowOpacity() + step))
            self.setWindowOpacity(new_opacity)

    def _apply_zoom(self, new_zoom):
        new_zoom = max(MIN_ZOOM, min(new_zoom, MAX_ZOOM))
        self.zoom_factor = new_zoom
        base_size = self.base_image.size() / (self.base_image.devicePixelRatio() or 1.0)
        # 帯は画像の下に足す(画像の位置は動かない)。撮る範囲は画像の大きさで決まるので、
        # 帯の分だけ窓が伸びても撮影範囲は変わらない。
        self.setFixedSize(int(base_size.width() * new_zoom),
                          self._image_area_height() + self._mode_band_height_now()
                          + self._strip_height_now())
        self.update()

    def _show_active_index(self, index: int, select: bool = True):
        """有効なコマの中の位置で指定してそのコマを表示する(現在と同じなら何もしない)。
        FIFO 貼り付けモード中は、表示を変えた=次に貼るコマの選択(select=False は帯をなぞっている途中で、
        離したときに選ぶ)。表示中のコマを押したときも、次がそのコマでなければ(全部貼った後など)選ぶ。"""
        active = self.session.active()
        if not 0 <= index < len(active):
            return
        frame = active[index]
        if frame.frame_id != self.session.current_id or self._unsaved_view:
            self._show_frame(frame.frame_id, select=select)
        elif select and self._fifo is not None:
            self._fifo_select_frame(frame.frame_id)

    # ---------------------------------------------------------------
    # キーボード: Ctrl+Z でアンドゥ / Ctrl+S で保存 / Ctrl+C でコピー
    # ---------------------------------------------------------------
    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Escape and self._ocr_selecting:
            self._cancel_ocr_selection()
            show_toast("Rapture\nOCR を中止しました")
            return
        if event.key() == Qt.Key_Escape and self._measure_mode is not None:
            self._end_measure_mode()
            return
        # 修飾キーは & ではなく == で見る。& だと「Ctrlが含まれていれば真」なので、
        # 連番キャプチャのホットキー(既定 Ctrl+Alt+S)を付箋にフォーカスがある状態で
        # 押したときに Ctrl+S とも解釈され、同じ絵が単発の名前と連番の名前の両方で
        # 保存されていた。
        ctrl_only = event.modifiers() == Qt.ControlModifier
        # コマ送りと除外は修飾キー無しのときだけ(Ctrl+← などは別の用途に空けておく)。
        # 撮影中(隠れて待っている間)は、撮れた絵の足し先が食い違うので無視する。
        if event.modifiers() == Qt.NoModifier and not self._capturing and event.key() in (
                Qt.Key_Left, Qt.Key_Right, Qt.Key_Home, Qt.Key_End, Qt.Key_Delete):
            key = event.key()
            if key == Qt.Key_Left:
                self._step_frame(-1)
            elif key == Qt.Key_Right:
                self._step_frame(1)
            elif key == Qt.Key_Home:
                self._go_edge(False)
            elif key == Qt.Key_End:
                self._go_edge(True)
            else:
                self._exclude_current()
            return
        if event.key() == Qt.Key_Z and ctrl_only:
            self.undo()
        elif event.key() == Qt.Key_S and ctrl_only:
            self._save()
        elif event.key() == Qt.Key_C and ctrl_only:
            self._copy()
        elif event.key() == Qt.Key_Escape and self.close_on_escape:
            self.close()
        else:
            super().keyPressEvent(event)

    # ---------------------------------------------------------------
    # 保存・コピー(不具合2対策): 元画像 + actions_history を焼き込んで永続化する
    # ---------------------------------------------------------------
    def _export_actions(self) -> list:
        """保存・コピー・背景透過へ渡す描き込み。「測った結果も保存・コピーに入れる」を
        外していれば、スポイト/定規の結果だけを除く(画面上には残る)。"""
        if self.measure_in_output:
            return self.actions_history
        return [a for a in self.actions_history if not sticky_measure.is_measurement(a)]

    def _save(self):
        self._flush_full()
        rendered = render_annotated(self.base_image, self._export_actions())
        save_image(rendered, self.capture_settings)

    def capture_and_save(self):
        """同じ場所を撮り直し、変化があれば連番セッションの次の1枚として保存する。

        手順書を作るときの「操作する → 撮る → 操作する → 撮る」を1キーで回すための入口。
        右クリックメニューと、グローバルホットキー(ScreenFeature.capture_sequence)の
        2つの入口から呼ばれる共通の実処理。付箋を触らずに撮れるよう、キー入力は
        ホットキー側だけに置いている(付箋にキーを割り当てると、文字を打つつもりの
        操作で意図せず撮ってしまう)。
        自分自身が写り込まないよう、_recapture() と同じく一旦隠してから撮る。"""
        if self._long is not None:
            self._long.finish()   # 縦長キャプチャ中は、同じキーで完了(手をページから離さずに済む)
            return
        if self._capturing:
            return  # 撮っている最中。連打で二重に走らせない
        if self._phone_busy:
            # スマホへ送るの画面(モーダル)が開いている間は、付箋を隠して撮ると画面ごと隠れる。
            show_toast("Rapture\nスマホへ送る画面を閉じてから撮ってください")
            return
        # フラグは何かする前に立てる。dismiss() や hide() の途中でイベントループが
        # 回って再入しうるため、後回しにすると二重に走る隙ができる。
        self._capturing = True
        # 直前のトーストが画面隅に残っていると、撮影範囲がそこに掛かる場合に
        # 「変化なし」の判定が狂う。撮る前に消しておく。
        dismiss()
        self.hide()
        QTimer.singleShot(RECAPTURE_DELAY_MS, self._perform_capture_and_save)

    def _perform_capture_and_save(self):
        try:
            new_image = self._grab_self_region()
            # 画面が変わっていないのに連写しても同じ絵が溜まるだけ。QImageの==は内容比較
            # (サイズ違いは即False)なので、これで直前に保存した1枚と突き合わせる。
            # 押したのに無反応だと壊れたように見えるため、見送ったことは必ず知らせる。
            # 比べる相手はセッションのいちばん新しい有効なコマ(いま見ているコマではない)。
            if self._last_saved_image is not None and new_image == self._last_saved_image:
                show_toast("Rapture\n変化がないので保存しませんでした")
                return  # 表示も差し替えない(同じ絵なので描き込みを捨てるだけ損になる)

            # 番号は「使った最大 + 1」。除外しても再利用しない(欠番のまま)。
            number = self.session.next_number
            path = save_image(
                new_image,
                self.capture_settings,
                stem=self.session_stem,
                index=number,
            )
            if path is None:
                show_toast("Rapture\n保存に失敗しました")
                return

            # ファイル名は組み立て直さず、save_image が返した実際のパスを持つ(同名は _2 へ逃げる)。
            frame = self.session.add(
                path, number=number, width=new_image.width(), height=new_image.height(),
                dpr=new_image.devicePixelRatio() or 1.0,
            )
            self.session_index = self.session.next_number - 1
            self._thumbs[frame.frame_id] = self._make_thumb(new_image)
            self._annotations[frame.frame_id] = []
            self._commit_compaction()
            # 撮れたことを必ず知らせる。バッジの数字も増えるが、操作対象のアプリを
            # 見ている最中は付箋の隅まで目が行かず、撮り逃しに気付けないため。
            show_toast(f"Rapture\n{number}枚目を保存しました\n{path.name}")
            # 比較用の控えは必ずディープコピーで持つ(QImageは暗黙的共有)。
            self._last_saved_image = new_image.copy()
            keep_next = None
            if self._fifo is not None:
                nxt = self.session.get(self._fifo["next"]) if self._fifo["next"] is not None else None
                if nxt is not None and not nxt.excluded:
                    keep_next = nxt   # 貼っている途中の撮り足し: 次に貼るコマは変えない
                else:
                    # 全部貼った後の撮り足し: 新しいコマが次(表示も新しいコマ)
                    self._fifo["next"] = frame.frame_id
                    self._fifo["unreadable"] = None
                    self._fifo_sel_seq += 1
            if keep_next is not None:
                position = self.session.index_of(keep_next.frame_id) + 1
                show_toast(f"Rapture\n撮りました（-{number:03d}）\n次に貼るのは"
                           f" {rapture_fifo_core.circled(position)} のままです")
                self._show_frame(keep_next.frame_id, reset_zoom=True, select=False)
            else:
                # 何を見ていても、撮った絵(いちばん新しいコマ)へ飛ぶ。ズームは 1.0 に戻す。
                self._show_frame(frame.frame_id, image=new_image, reset_zoom=True, select=False)
            self._write_manifest()   # Rapture FIFO が読む一覧へ足す
        except Exception as e:
            # Qtのスロット内で例外を投げ切ると常駐アプリごと落ちる。保存はOSError、
            # 画面取得はmss側の独自例外を投げ得るので、まとめて受けて通知に回す。
            show_toast(f"Rapture\nキャプチャ＆保存に失敗しました\n{e}")
        finally:
            # フラグを戻し損ねると以後キャプチャ＆保存が一切効かなくなるので、必ずここで戻す。
            self._capturing = False
            # 隠して待っている150msの間に付箋が閉じられると、WA_DeleteOnClose で
            # C++側の実体が消えており show() が RuntimeError になる。finally の中で
            # 投げ切るとどこにも捕まらず常駐アプリごと落ちるので、ここで受け止める。
            try:
                self.show()
            except RuntimeError:
                pass

    # ---------------------------------------------------------------
    # 縦長キャプチャ(rapture_long.py): 今のコマを1枚目にして、スクロールしながらつなぐ
    # ---------------------------------------------------------------
    def _can_long_capture(self) -> bool:
        return (self._long is None and not self._capturing and not self._phone_busy
                and not self.close_on_escape and self._fifo is None and self._long_view() is None)

    def _begin_long_capture(self):
        if not self._can_long_capture():
            return
        self._flush_full()
        self._end_modes_for_frame_switch()
        self._capturing = True     # 始まるまでの間に、ほかの撮影を割り込ませない
        dismiss()                  # 通知が範囲に掛かっていると、1枚目と合わなくなる
        self.hide()
        QTimer.singleShot(RECAPTURE_DELAY_MS, self._start_long_capture)

    def _start_long_capture(self):
        self._capturing = False
        try:
            hotkey = _pretty_hotkey(self._capture_hotkey) if self._capture_hotkey else ""
            self._long = rapture_long.LongCapture(
                self.base_image, [self.geometry().topLeft(), self._target_global_pos], hotkey, parent=self)
            self._long.finished.connect(self._on_long_finished)
            self._long.canceled.connect(self._on_long_canceled)
            self._long.start()
        except RuntimeError:
            return                 # 待っている間に付箋が閉じられた
        except Exception as e:  # noqa: BLE001  始められなければ、元の付箋に戻す
            self._long = None
            show_toast(f"Rapture\n縦長キャプチャを始められませんでした\n{e}")
            self.show()

    def _on_long_canceled(self):
        if self._long is not None:
            self._long.deleteLater()
            self._long = None
            self.show()

    def _on_long_finished(self, images):
        session, self._long = self._long, None
        session.deleteLater()
        try:
            if not images:
                show_toast("Rapture\nスクロールされなかったので、元の1枚のままです")
                return
            self._adopt_long_images(images)
        except Exception as e:  # noqa: BLE001  できた絵を保存できなくても付箋は落とさない
            show_toast(f"Rapture\n縦長の画像を保存できませんでした\n{e}")
        finally:
            self.show()

    def _adopt_long_images(self, images: list):
        """できた縦長の画像を、この付箋の続きの番号で撮った順に保存し、最後の1枚を見せる(元の1枚は残す)。"""
        size = (self.base_image.size() / (self.base_image.devicePixelRatio() or 1.0))
        rescued = []
        for image in images[:-1]:
            if not self._adopt_long_image(image, size, show=False):
                # 付箋に残せるのは1枚だけなので、途中の分は一時フォルダへ逃がす
                folder = os.path.join(tempfile.gettempdir(), "rapture_rescue")
                rescued.append(save_image(image, {**(self.capture_settings or {}), "save_folder": folder},
                                          stem=self.session_stem, index=len(rescued) + 1))
        if self._adopt_long_image(images[-1], size) and len(images) > 1 and not rescued:
            show_toast(f"Rapture\n縦長の画像を {len(images)}枚に分けて保存しました")
        if rescued:
            where = next((str(p.parent) for p in rescued if p is not None), "")
            show_toast(f"Rapture\n{len(rescued)}枚を保存先に書けませんでした\n"
                       + (f"こちらに置きました: {where}" if where else "一時フォルダにも書けませんでした"))

    def _adopt_long_image(self, image: QImage, size, show: bool = True) -> bool:
        """縦長の1枚を次の番号で保存する。保存できたら True。"""
        number = self.session.next_number
        try:
            path = save_image(image, self.capture_settings, stem=self.session_stem, index=number)
        except OSError:                   # 保存先のフォルダが無い・つながらない
            path = None
        if path is None:
            if not show:
                return False
            # 保存先に書けなくても、撮ったものは失わせない。見るだけの絵として残す(コピーはできる)。
            self._drop_unsaved_undo()
            self._unsaved_view = True
            self._set_base_image(image)
            self.actions_history = []
            self._apply_zoom(1.0)
            show_toast("Rapture\n保存に失敗しました\n画像は付箋に残しています（コピーできます）")
            return False
        frame = self.session.add(path, number=number, width=image.width(), height=image.height(),
                                 dpr=image.devicePixelRatio() or 1.0)
        self.session_index = self.session.next_number - 1
        self._thumbs[frame.frame_id] = self._make_thumb(image)
        self._annotations[frame.frame_id] = []
        self._long_views[frame.frame_id] = {"size": size, "offset": 0.0}
        self._commit_compaction()
        self._last_saved_image = None     # 次の1枚は大きさが違うので、比べる相手にしない
        if show:
            self._show_frame(frame.frame_id, image=image, reset_zoom=True, select=False)
            self._write_manifest()
            show_toast(f"Rapture\n縦長の画像を保存しました（{image.height():,}px）\n{path.name}")
        return True

    def _open_save_folder(self):
        """保存先フォルダをエクスプローラで開く。

        保存しても「どこへ入ったか」がすぐには分からないため。まだ1枚も保存していない
        段階でも開けるよう、フォルダが無ければ作ってから開く。"""
        folder = (self.capture_settings or {}).get("save_folder") or ""
        if not folder:
            show_toast("Rapture\n保存先が設定されていません")
            return
        try:
            os.makedirs(folder, exist_ok=True)
            _open_path(folder)
        except OSError as e:
            # Qtのスロット内で例外を投げ切ると常駐アプリごと落ちるので必ず受ける。
            show_toast(f"Rapture\n保存先を開けませんでした\n{folder}\n{e}")

    def _copy(self):
        self._flush_full()
        rendered = render_annotated(self.base_image, self._export_actions())
        QGuiApplication.clipboard().setImage(rendered)

    # ---------------------------------------------------------------
    # スポイト / 定規(sticky_measure)。色・距離は元画像の画素で出す。
    # ---------------------------------------------------------------
    def _begin_measure_mode(self, mode: str):
        self._flush_full()
        if self._ocr_selecting:
            self._cancel_ocr_selection()
        self._measure_mode = mode
        self._measure_hover = None
        self._ruler_start = None
        self.setCursor(Qt.CrossCursor)
        self.setFocus()
        if mode == "color":
            show_toast("Rapture\nスポイト：クリックした色を残してコピーします（Escで終了）")
        else:
            show_toast("Rapture\n画面定規：ドラッグで測ります。Shiftで水平/垂直（Escで終了）")
        self.update()

    def _end_measure_mode(self):
        self._measure_mode = None
        self._measure_hover = None
        self._ruler_start = None
        self.unsetCursor()
        self.update()

    def _image_px_size(self):
        return self.base_image.width(), self.base_image.height()

    def _image_bounds(self) -> QRectF:
        dpr = self.base_image.devicePixelRatio() or 1.0
        return QRectF(0, 0, self.base_image.width() / dpr, self.base_image.height() / dpr)

    def _snap(self, logical: QPointF):
        width, height = self._image_px_size()
        return sticky_measure.snap_to_pixel(
            logical, self.base_image.devicePixelRatio() or 1.0, width, height
        )

    def _color_action(self, logical: QPointF):
        px, py, center = self._snap(logical)
        return {
            "type": "color",
            "pos": center,
            "pixel": (px, py),
            "color": self.base_image.pixelColor(px, py),
            "bounds": self._image_bounds(),
        }

    def _ruler_action(self, start, logical: QPointF, constrain: bool):
        """start は _snap() の結果。終点を画素に寄せ、Shift なら水平/垂直に揃える。"""
        sx, sy, start_center = start
        ex, ey, _ = self._snap(logical)
        if constrain:
            ex, ey = sticky_measure.constrain_axis((sx, sy), (ex, ey))
        dpr = self.base_image.devicePixelRatio() or 1.0
        return {
            "type": "ruler",
            "start": start_center,
            "end": QPointF((ex + 0.5) / dpr, (ey + 0.5) / dpr),
            "start_px": (sx, sy),
            "end_px": (ex, ey),
            "metrics": sticky_measure.ruler_metrics((sx, sy), (ex, ey)),
            "bounds": self._image_bounds(),
        }

    def _measure_preview(self):
        """paintEvent 用。カーソル位置の仮の1件。描画を止めないよう例外は握りつぶす。"""
        if self._measure_mode is None or self._measure_hover is None:
            return None
        try:
            if self._measure_mode == "color":
                return self._color_action(self._measure_hover)
            if self._ruler_start is not None:
                return self._ruler_action(self._ruler_start, self._measure_hover,
                                          self._measure_shift)
        except Exception:  # noqa: BLE001
            return None
        return None

    def _measure_press(self, event):
        try:
            if self._measure_mode == "ruler":
                self._ruler_start = self._snap(self._to_image_coords(event.position()))
                self._measure_hover = self._to_image_coords(event.position())
                self.update()
        except Exception as e:
            # 付箋プロセスで投げ切ると、貼ってある中身ごとプロセスが消える。
            show_toast(f"Rapture\n測定に失敗しました\n{e}")

    def _measure_release(self, event):
        try:
            pos = self._to_image_coords(event.position())
            if self._measure_mode == "color":
                action = self._color_action(pos)
                self._push_action(action)
                self._copy_color_text(action["color"].name().upper())
            elif self._measure_mode == "ruler" and self._ruler_start is not None:
                action = self._ruler_action(
                    self._ruler_start, pos, bool(event.modifiers() & Qt.ShiftModifier)
                )
                self._ruler_start = None
                # その場のクリック(同じ画素)は測ったことにしない。1x1 の札が増えるだけなので。
                if action["start_px"] != action["end_px"]:
                    self._push_action(action)
            self.update()
        except Exception as e:
            show_toast(f"Rapture\n測定に失敗しました\n{e}")

    def _copy_color_text(self, hex_color: str):
        QGuiApplication.clipboard().setText(hex_color)
        show_toast(f"Rapture\n{hex_color} をコピーしました")

    def leaveEvent(self, event):
        # 付箋の外へ出たらプレビューの札を消す(端に残ると、測った結果と見分けにくい)。
        super().leaveEvent(event)
        if self._row_visible and not self._scrubbing:
            self._hide_row_timer.start(THUMB_HIDE_DELAY_MS)
        if self._measure_mode is not None and self._ruler_start is None:
            self._measure_hover = None
            self.update()

    def _begin_ocr(self):
        """OCR の範囲指定を始める。付箋の上でドラッグした矩形だけを読む。
        その場のクリック(ドラッグなし)なら全体、Esc で中止。"""
        self._flush_full()
        if self._measure_mode is not None:
            self._end_measure_mode()
        self._ocr_selecting = True
        self._ocr_drag_start = None
        self._ocr_drag_current = None
        self.setCursor(Qt.CrossCursor)
        self.setFocus()
        show_toast("Rapture\n読み取る範囲をドラッグしてください（クリックで全体 / Escで中止）")

    def _cancel_ocr_selection(self):
        self._ocr_selecting = False
        self._ocr_drag_start = None
        self._ocr_drag_current = None
        self.unsetCursor()
        self.update()

    def _finish_ocr_selection(self):
        start, current = self._ocr_drag_start, self._ocr_drag_current
        self._cancel_ocr_selection()
        if start is None or current is None:
            return
        rect = QRectF(start, current).normalized().toRect()
        rect = rect.intersected(self.base_image.rect())
        if rect.width() < 8 or rect.height() < 8:
            self._run_ocr(self.base_image)   # クリックだけ = 全体を読む
            return
        self._run_ocr(self.base_image.copy(rect))

    def _ocr_target_image(self, source, min_scale: float = 0.0):
        """OCR に渡す絵を用意する。Windows OCR は白地に黒文字・大きめの
        文字が得意なので、地が暗ければ反転し、小さい絵は広げる
        (判断は ocr_win の純関数。暗い画面の一覧が化けた実例からの対策)。"""
        image = source.convertToFormat(QImage.Format_RGB32)
        thumb = image.scaled(8, 8, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
        total = 0
        for y in range(thumb.height()):
            for x in range(thumb.width()):
                total += qGray(thumb.pixel(x, y))
        mean = total / max(1, thumb.width() * thumb.height())
        if ocr_win.needs_invert(mean):
            image.invertPixels()
        scale = ocr_win.ocr_scale(image.width(), image.height())
        if scale < min_scale:
            scale = min(min_scale, 10000 / max(image.width(), image.height()))
        if scale != 1.0:
            image = image.scaled(round(image.width() * scale),
                                 round(image.height() * scale),
                                 Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
        return image

    def _search_google(self):
        """右クリック「Google で画像検索」: いまの絵を Google レンズで検索する。

        画像を埋め込んだ自動送信のページを一時ファイルに書き、既定のブラウザで開く。
        アップロードはブラウザ自身が行う(google_lens.py の冒頭を参照。この PC から
        直接送る方式は、結果のページが読み込み中のまま止まったので使わない)。
        送るのは描き込みを除いた元の絵(線や文字が検索の邪魔になるため。OCR と同じ)。
        画像が外へ出る操作なので、メニューで選んだときだけ動く。
        Qt のスロットから例外を投げ切ると常駐アプリごと落ちるので、必ず受ける。"""
        try:
            self._flush_full()
            buffer = QBuffer()
            buffer.open(QIODevice.WriteOnly)
            self.base_image.save(buffer, "PNG")
            png = bytes(buffer.data())
            buffer.close()
            path = google_lens.write_form_page(png)
            if not webbrowser.open(Path(path).as_uri()):
                show_toast("Rapture\nブラウザを開けませんでした")
                return
            show_toast("Rapture\nGoogle に画像を送って検索します…")
        except Exception as e:  # noqa: BLE001
            show_toast(f"Rapture\nGoogle で検索できませんでした\n{e}")

    def _run_ocr(self, source):
        """source(元の絵か、その切り抜き)から文字を読んでクリップボードへ載せる。

        読み取りは Windows 標準の OCR(ocr_win)。時間がかかるので別スレッドで
        回し、結果はシグナルで受けてからクリップボードとトーストへ出す。
        描き込み(ペンや蛍光ペン)は読み取りの邪魔になるので、元の絵で読む。"""
        try:
            buffer = QBuffer()
            buffer.open(QIODevice.WriteOnly)
            self._ocr_target_image(source).save(buffer, "PNG")
            png = bytes(buffer.data())
            buffer.close()
        except Exception as e:
            show_toast(f"Rapture\nOCR の準備に失敗しました\n{e}")
            return
        show_toast("Rapture\n文字を読み取っています…")

        def work():
            try:
                self._ocr_bridge.done.emit(ocr_win.recognize_png(png))
            except Exception as e:
                self._ocr_bridge.done.emit(e)

        threading.Thread(target=work, daemon=True).start()

    def _on_ocr_done(self, result):
        try:
            if isinstance(result, Exception):
                show_toast(f"Rapture\n文字を読み取れませんでした\n{result}")
                return
            text = (result or "").strip()
            if not text:
                show_toast("Rapture\n文字が見つかりませんでした")
                return
            # まず結果を見せる。コピーは、内容を確かめて(直して)から
            # 「コピーして閉じる」を押したときだけ行う。
            dialog = _OcrPreviewDialog(self, text)
            if dialog.exec() == QDialog.Accepted:
                copied = dialog.text()
                QGuiApplication.clipboard().setText(copied)
                show_toast(f"Rapture\n{len(copied)}文字をコピーしました")
        except Exception as e:
            show_toast(f"Rapture\nOCR の後処理に失敗しました\n{e}")

    def _open_bg_remove(self):
        """描き込みを焼き込んだ絵を、背景透過の窓(別プロセス)で開く。

        クリップボードを経由しないのは、ユーザーがいま載せている中身を勝手に
        書き換えないため。一時PNGで渡し、向こうが読み終えたら消す。"""
        try:
            self._flush_full()
            rendered = render_annotated(self.base_image, self._export_actions())
            # 高DPIの付箋は devicePixelRatio を持つが、背景透過は画素を扱うだけなので
            # そのまま渡してよい(PNG には倍率が残らず、画素数は撮ったときのまま)。
            bg_remove_launch.spawn_with_image(rendered)
        except Exception as e:
            # 付箋プロセスのスロット。投げ切るとプロセスごと消え、付箋の中身も失う。
            show_toast(f"Rapture\n背景透過を開けませんでした\n{e}")

    # ---------------------------------------------------------------
    # 右クリックメニュー
    # ---------------------------------------------------------------
    def contextMenuEvent(self, event):
        hit = self._strip_hit(event.pos())
        if hit is not None:
            self._strip_context_menu(hit[1], event.globalPos())
            return
        context_pos_image = self._to_image_coords(event.pos())
        menu = QMenu(self)

        # 「コピー」はこのメニューで最も使う操作なので、カーソルの真下に来る先頭に置く。
        # 直後にセパレータを入れて、描画設定(色・線幅…)の並びとは別物だと分かるようにする。
        act_copy = menu.addAction("コピー (Ctrl+C)")
        # コピーの直後に置く。「背景を抜いてからコピーしたい」ときに続けて探す場所なので。
        act_bg_remove = menu.addAction("背景を透過...")
        # OCR は任意の依存(WinRT)が入っているときだけ出す(段階開示)。
        act_ocr = None
        if ocr_win.available():
            act_ocr = menu.addAction("文字を読み取る（OCR）")
        # 画像を Google へ送る操作なので、項目名で外へ出ることが分かるようにしておく。
        act_lens = menu.addAction("Google で画像検索（画像を送信）")
        menu.addSeparator()

        # スポイト/定規。チェックは「いまそのモード中か」。もう一度選ぶと終わる。
        act_eyedropper = menu.addAction("スポイト")
        act_eyedropper.setCheckable(True)
        act_eyedropper.setChecked(self._measure_mode == "color")
        act_ruler = menu.addAction("画面定規")
        act_ruler.setCheckable(True)
        act_ruler.setChecked(self._measure_mode == "ruler")
        act_measure_output = menu.addAction("測った結果も保存・コピーに入れる")
        act_measure_output.setCheckable(True)
        act_measure_output.setChecked(self.measure_in_output)
        menu.addSeparator()

        act_color = menu.addAction("色...")

        width_menu = menu.addMenu("線幅")
        width_actions = {}
        for w in PEN_WIDTH_CHOICES:
            action = width_menu.addAction(f"{w}px")
            action.setCheckable(True)
            action.setChecked(self.pen_width == w)
            width_actions[action] = w

        act_highlighter = menu.addAction("蛍光ペン")
        act_highlighter.setCheckable(True)
        act_highlighter.setChecked(self.highlighter_enabled)

        act_text = menu.addAction("テキスト")
        menu.addSeparator()
        # 「再キャプ」と「キャプチャ＆保存」は入口の違いではなく、保存するかどうかの違い。
        # 名前で違いが分かるようにし、ホットキーは設定の実値を横に出す。
        act_recapture = menu.addAction("撮り直して見るだけ（保存しない）")
        act_capture_save = menu.addAction(
            f"次の1枚を撮る ({_pretty_hotkey(self._capture_hotkey)})"
            if self._capture_hotkey else "次の1枚を撮る"
        )
        act_long = menu.addAction("縦長キャプチャを始める（スクロールしながら撮る）")
        act_long.setEnabled(self._can_long_capture())
        act_exclude = None
        if self._can_exclude() and not self._unsaved_view:
            act_exclude = menu.addAction("このコマを除外 (Delete)")
        # 撮った連番を、別のアプリで Ctrl+V を押すたびに1枚ずつ貼る(本体が貼る。FIFO)。
        act_fifo = None
        if self.session.frames and not self.close_on_escape:
            act_fifo = menu.addAction(
                "FIFO 貼り付けモードを終了" if self._fifo is not None else "FIFO 貼り付けモードを開始")
        act_save = menu.addAction("保存 (Ctrl+S)")
        act_open_folder = menu.addAction("保存フォルダを開く")
        current_frame = self.session.current()
        act_open_file = None
        if current_frame is not None and not self._unsaved_view:
            act_open_file = menu.addAction("ファイルの場所を開く")
        act_ontop = menu.addAction("常に手前に表示")
        act_ontop.setCheckable(True)
        act_ontop.setChecked(self.always_on_top)
        act_opacity_reset = menu.addAction("透明度リセット")
        menu.addSeparator()
        act_settings = menu.addAction("設定")
        act_close = menu.addAction("閉じる")

        ext_actions = self._add_ext_menu_items(menu)

        chosen = menu.exec(event.globalPos())
        if chosen is None:
            return
        if chosen in ext_actions:
            ext_actions[chosen]()
            return

        if chosen == act_eyedropper:
            if act_eyedropper.isChecked():
                self._begin_measure_mode("color")
            else:
                self._end_measure_mode()
        elif chosen == act_ruler:
            if act_ruler.isChecked():
                self._begin_measure_mode("ruler")
            else:
                self._end_measure_mode()
        elif chosen == act_measure_output:
            self.measure_in_output = act_measure_output.isChecked()
        elif chosen == act_color:
            self._choose_color()
        elif chosen in width_actions:
            self.pen_width = width_actions[chosen]
        elif chosen == act_highlighter:
            self.highlighter_enabled = act_highlighter.isChecked()
        elif chosen == act_text:
            self._add_text_at(context_pos_image)
        elif chosen == act_recapture:
            self._recapture()
        elif chosen == act_capture_save:
            self.capture_and_save()
        elif chosen == act_long:
            self._begin_long_capture()
        elif chosen == act_save:
            self._save()
        elif chosen == act_copy:
            self._copy()
        elif chosen == act_bg_remove:
            self._open_bg_remove()
        elif act_ocr is not None and chosen == act_ocr:
            self._begin_ocr()
        elif chosen == act_lens:
            self._search_google()
        elif chosen == act_open_folder:
            self._open_save_folder()
        elif act_exclude is not None and chosen == act_exclude:
            self._exclude_current()
        elif act_fifo is not None and chosen == act_fifo:
            self._fifo_toggle()
        elif act_open_file is not None and chosen == act_open_file:
            self._open_frame_location(current_frame)
        elif chosen == act_ontop:
            self._toggle_always_on_top(act_ontop.isChecked())
        elif chosen == act_opacity_reset:
            self.setWindowOpacity(1.0)
        elif chosen == act_settings:
            self._open_settings_file()
        elif chosen == act_close:
            # 常駐アプリでは「終了」はトレイメニューの役目。ここではこのウインドウだけを閉じる。
            self.close()

    def _choose_color(self):
        color = QColorDialog.getColor(self.pen_color, self, "ペンの色を選択")
        if color.isValid():
            self.pen_color = color

    def _add_text_at(self, image_pos: QPointF):
        text, ok = QInputDialog.getText(self, "テキスト入力", "テキスト:")
        if ok and text:
            self._push_action({
                "type": "text",
                "pos": image_pos,
                "text": text,
                "color": QColor(self.pen_color),
            })
            self.update()

    def _recapture(self):
        """右クリック「再キャプ」: 自分自身が写り込まないよう一旦隠してから、
        現在のウインドウ位置の直下を撮り直す(不具合5対策。以前は最初の選択範囲を
        閉じ込めたクロージャを撮り直していたため、ウインドウを移動しても元の場所が
        撮られてしまっていた)。描画内容はクリアする。"""
        if self._phone_busy:
            return
        self.hide()
        # hide()直後はOSがまだ画面を再描画し切っていないことがあるため、
        # 少し待ってから撮り直す。
        QTimer.singleShot(RECAPTURE_DELAY_MS, self._perform_recapture)

    def _grab_self_region(self) -> QImage:
        """今この付箋が乗っている位置・大きさの範囲を撮る。再キャプとキャプチャ＆保存の共通処理。"""
        # ズーム中でも元画像の論理サイズを基準にする
        logical_size = self.base_image.size() / (self.base_image.devicePixelRatio() or 1.0)
        view = self._long_view()
        if view is not None:
            logical_size = view["size"]   # 縦長のコマを見ていても、撮るのは元の範囲
        # pos()はトップレベルウインドウでは「ウインドウ枠(タイトルバー込み)の左上」を
        # 返すため、そのまま使うと画像の中身(タイトルバーの下から始まる)より
        # タイトルバーの高さ分上をキャプチャしてしまう。_align_to_target_pos と同じ考え方で、
        # クライアント領域の左上であるgeometry().topLeft()を使う。
        return grab_region(QRect(self.geometry().topLeft(), logical_size))

    def _perform_recapture(self):
        try:
            new_image = self._grab_self_region()
            # 撮り直して見るだけ(保存しない・連番も進まない)。いま見ていたコマの描き込みは
            # そのコマに残し、この絵には空の描き込みを持たせる。
            self._end_modes_for_frame_switch()
            self._drop_unsaved_undo()
            self._unsaved_view = True
            self._full_timer.stop()
            self._pending_full = None
            self._set_base_image(new_image)
            self.actions_history = []
            self._apply_zoom(1.0)
        finally:
            self.show()

    def _toggle_always_on_top(self, enabled):
        """不具合1関連対策: setWindowFlags()はWindowsで位置がリセットされることがあるため、
        呼び出しの前後でウインドウ座標を明示的に保存・復元する。"""
        self.always_on_top = enabled
        flags = self.windowFlags()
        if enabled:
            flags |= Qt.WindowStaysOnTopHint
        else:
            flags &= ~Qt.WindowStaysOnTopHint

        was_visible = self.isVisible()
        pos_before = self.pos()
        self.setWindowFlags(flags)
        self.move(pos_before)
        if was_visible:
            self.show()

    def _open_settings_file(self):
        """設定ダイアログUIは持たないため、settings.jsonを既定アプリ(メモ帳等)で開く。"""
        if self.settings_path and os.path.exists(self.settings_path):
            try:
                _open_path(self.settings_path)
            except OSError:
                QMessageBox.information(self, "設定", f"設定ファイル: {self.settings_path}")
        else:
            QMessageBox.information(self, "設定", "設定ファイルが見つかりません。")
