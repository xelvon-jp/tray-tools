# capture_window.py
# キャプチャ結果を表示する「枠なし相当・常に最前面」の付箋ウインドウ。
# 描画(ペン/蛍光ペン/テキスト)、ホイールでの透明度変更、Ctrl+ホイールでのズーム、
# ダブルクリック一時非表示、右クリックメニュー、保存(Ctrl+S)/コピー(Ctrl+C)をここで扱う。
# (rapture-py/capture_window.py から移設。不具合1〜5を修正)
import os
import threading
import time
import webbrowser
from pathlib import Path

from PySide6.QtCore import (
    QBuffer,
    QIODevice,
    QObject,
    Qt,
    QPoint,
    QPointF,
    QRect,
    QRectF,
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
    qGray,
)
from PySide6.QtWidgets import (
    QColorDialog,
    QDialog,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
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
import sticky_measure
from toast import dismiss, show_toast


class _OcrBridge(QObject):
    """OCR のワーカースレッドから結果を戻す器(bg_remove の _AiBridge と同じ流儀)。
    中身は、成功なら読み取れた文字列、失敗なら例外。"""

    done = Signal(object)

PEN_WIDTH_CHOICES = [1, 2, 3, 5, 8, 12]
HIGHLIGHTER_WIDTH_MULTIPLIER = 4
HIGHLIGHTER_ALPHA = 90
MIN_ZOOM = 0.2
MAX_ZOOM = 5.0
ZOOM_STEP = 1.1
MIN_OPACITY = 0.2
OPACITY_STEP = 0.1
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
                 capture_hotkey: str = None):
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
        # 描画・テキストの操作履歴(アンドゥ用)。要件は直近3回程度で十分だが、
        # 実装を単純にするため件数制限はせずスタックとして扱う。
        self.actions_history = []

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
        logical_size = self.base_image.size() / (self.base_image.devicePixelRatio() or 1.0)
        self.setFixedSize(logical_size)
        self.move(global_pos)

    def prepare_for_capture(self, image: QImage, global_pos: QPoint,
                            capture_settings: dict = None, settings_path=None,
                            close_on_escape: bool = False, session_stem: str = None,
                            session_index: int = 0, capture_hotkey: str = None):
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
        self.actions_history = []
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

    def _align_to_target_pos(self):
        frame_offset = self.geometry().topLeft() - self.frameGeometry().topLeft()
        self.move(self._target_global_pos - frame_offset)

    # ---------------------------------------------------------------
    # 描画
    # ---------------------------------------------------------------
    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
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
        self._draw_session_badge(painter)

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
        if self.session_index <= 0:
            return  # まだ1枚も保存していないセッションでは出さない

        painter.setFont(BADGE_FONT)
        text = str(self.session_index)
        metrics = painter.fontMetrics()
        rect = QRect(
            BADGE_MARGIN,
            BADGE_MARGIN,
            metrics.horizontalAdvance(text) + BADGE_PADDING_X * 2,
            metrics.height() + BADGE_PADDING_Y * 2,
        )

        painter.setPen(Qt.NoPen)
        painter.setBrush(BADGE_BG_COLOR)
        painter.drawRoundedRect(rect, BADGE_RADIUS, BADGE_RADIUS)
        painter.setPen(BADGE_TEXT_COLOR)
        painter.drawText(rect, Qt.AlignCenter, text)

    def _to_image_coords(self, pos) -> QPointF:
        """ウインドウローカル座標(ズーム後の見た目座標)を、元画像座標系に変換する。"""
        return QPointF(pos.x() / self.zoom_factor, pos.y() / self.zoom_factor)

    # ---------------------------------------------------------------
    # マウス操作: Ctrl+左ドラッグ=ペン描画 / 移動はタイトルバーのドラッグ(OS任せ)
    # ---------------------------------------------------------------
    def mousePressEvent(self, event):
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
                    self.actions_history.append(self._current_stroke)
                self._current_stroke = None
                self._drawing = False
                self.update()

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.hide()
            hide_ms = int(self.capture_settings.get("hide_duration_ms", 2000))
            QTimer.singleShot(hide_ms, self.show)

    # ---------------------------------------------------------------
    # ホイール: 通常=不透明度変更 / Ctrl+ホイール=ズーム
    # ---------------------------------------------------------------
    def wheelEvent(self, event):
        delta = event.angleDelta().y()
        if delta == 0:
            return

        if event.modifiers() & Qt.ControlModifier:
            factor = ZOOM_STEP if delta > 0 else (1 / ZOOM_STEP)
            self._apply_zoom(self.zoom_factor * factor)
        else:
            step = OPACITY_STEP if delta > 0 else -OPACITY_STEP
            new_opacity = min(1.0, max(MIN_OPACITY, self.windowOpacity() + step))
            self.setWindowOpacity(new_opacity)

    def _apply_zoom(self, new_zoom):
        new_zoom = max(MIN_ZOOM, min(new_zoom, MAX_ZOOM))
        self.zoom_factor = new_zoom
        base_size = self.base_image.size() / (self.base_image.devicePixelRatio() or 1.0)
        self.setFixedSize(int(base_size.width() * new_zoom), int(base_size.height() * new_zoom))
        self.update()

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

    def undo(self):
        if self.actions_history:
            self.actions_history.pop()
            self.update()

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
        if self._capturing:
            return  # 撮っている最中。連打で二重に走らせない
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
            if self._last_saved_image is not None and new_image == self._last_saved_image:
                show_toast("Rapture\n変化がないので保存しませんでした")
                return  # 表示も差し替えない(同じ絵なので描き込みを捨てるだけ損になる)

            path = save_image(
                new_image,
                self.capture_settings,
                stem=self.session_stem,
                index=self.session_index + 1,
            )
            if path is None:
                show_toast("Rapture\n保存に失敗しました")
                return

            self.session_index += 1
            # 撮れたことを必ず知らせる。バッジの数字も増えるが、操作対象のアプリを
            # 見ている最中は付箋の隅まで目が行かず、撮り逃しに気付けないため。
            show_toast(f"Rapture\n{self.session_index}枚目を保存しました\n{path.name}")
            # 比較用の控えは必ずディープコピーで持つ(QImageは暗黙的共有)。
            self._last_saved_image = new_image.copy()
            self._set_base_image(new_image)
            self.actions_history.clear()
            self._apply_zoom(1.0)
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
            os.startfile(folder)
        except OSError as e:
            # Qtのスロット内で例外を投げ切ると常駐アプリごと落ちるので必ず受ける。
            show_toast(f"Rapture\n保存先を開けませんでした\n{folder}\n{e}")

    def _copy(self):
        rendered = render_annotated(self.base_image, self._export_actions())
        QGuiApplication.clipboard().setImage(rendered)

    # ---------------------------------------------------------------
    # スポイト / 定規(sticky_measure)。色・距離は元画像の画素で出す。
    # ---------------------------------------------------------------
    def _begin_measure_mode(self, mode: str):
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
                self.actions_history.append(action)
                self._copy_color_text(action["color"].name().upper())
            elif self._measure_mode == "ruler" and self._ruler_start is not None:
                action = self._ruler_action(
                    self._ruler_start, pos, bool(event.modifiers() & Qt.ShiftModifier)
                )
                self._ruler_start = None
                # その場のクリック(同じ画素)は測ったことにしない。1x1 の札が増えるだけなので。
                if action["start_px"] != action["end_px"]:
                    self.actions_history.append(action)
            self.update()
        except Exception as e:
            show_toast(f"Rapture\n測定に失敗しました\n{e}")

    def _copy_color_text(self, hex_color: str):
        QGuiApplication.clipboard().setText(hex_color)
        show_toast(f"Rapture\n{hex_color} をコピーしました")

    def leaveEvent(self, event):
        # 付箋の外へ出たらプレビューの札を消す(端に残ると、測った結果と見分けにくい)。
        super().leaveEvent(event)
        if self._measure_mode is not None and self._ruler_start is None:
            self._measure_hover = None
            self.update()

    def _begin_ocr(self):
        """OCR の範囲指定を始める。付箋の上でドラッグした矩形だけを読む。
        その場のクリック(ドラッグなし)なら全体、Esc で中止。"""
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

    def _ocr_target_image(self, source):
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
        act_recapture = menu.addAction("再キャプ")
        act_capture_save = menu.addAction("キャプチャ＆保存")
        act_save = menu.addAction("保存 (Ctrl+S)")
        act_open_folder = menu.addAction("保存フォルダを開く")
        act_ontop = menu.addAction("常に手前に表示")
        act_ontop.setCheckable(True)
        act_ontop.setChecked(self.always_on_top)
        act_opacity_reset = menu.addAction("透明度リセット")
        menu.addSeparator()
        act_settings = menu.addAction("設定")
        act_close = menu.addAction("閉じる")

        chosen = menu.exec(event.globalPos())
        if chosen is None:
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
            self.actions_history.append({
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
        self.hide()
        # hide()直後はOSがまだ画面を再描画し切っていないことがあるため、
        # 少し待ってから撮り直す。
        QTimer.singleShot(RECAPTURE_DELAY_MS, self._perform_recapture)

    def _grab_self_region(self) -> QImage:
        """今この付箋が乗っている位置・大きさの範囲を撮る。再キャプとキャプチャ＆保存の共通処理。"""
        # ズーム中でも元画像の論理サイズを基準にする
        logical_size = self.base_image.size() / (self.base_image.devicePixelRatio() or 1.0)
        # pos()はトップレベルウインドウでは「ウインドウ枠(タイトルバー込み)の左上」を
        # 返すため、そのまま使うと画像の中身(タイトルバーの下から始まる)より
        # タイトルバーの高さ分上をキャプチャしてしまう。_align_to_target_pos と同じ考え方で、
        # クライアント領域の左上であるgeometry().topLeft()を使う。
        return grab_region(QRect(self.geometry().topLeft(), logical_size))

    def _perform_recapture(self):
        try:
            new_image = self._grab_self_region()
            self._set_base_image(new_image)
            self.actions_history.clear()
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
                os.startfile(self.settings_path)
            except OSError:
                QMessageBox.information(self, "設定", f"設定ファイル: {self.settings_path}")
        else:
            QMessageBox.information(self, "設定", "設定ファイルが見つかりません。")
