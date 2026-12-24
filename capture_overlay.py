# capture_overlay.py
# 「範囲選択オーバーレイ」(素のものと、画面を凍結してから選ばせるもの)と、
# タイマー起動時の「カウントダウン表示」を担当する。
# (rapture-py/overlay.py から移設)
import math
import sys
import time
from dataclasses import replace

from PySide6.QtCore import Qt, QRect, QPoint, QPointF, QEvent, Signal, QTimer
from PySide6.QtGui import QPainter, QColor, QImage, QPen, QFont, QGuiApplication, QMouseEvent
from PySide6.QtWidgets import QWidget

import capture_snap
import errlog
import rapture_timing
if sys.platform == "darwin":
    import window_tools_mac as window_tools
else:
    import window_tools
from capture_grab import device_bounds_to_logical, grab_region, virtual_geometry

# ウィンドウ単位キャプチャ(クリックでカーソル下のウィンドウ全体を選ぶ)の枠。
# ドラッグ中の選択枠 QPen(QColor(0, 200, 255), 2) と一目で区別が付くよう、
# 色も太さも変えている。
WINDOW_FRAME_COLOR = QColor(255, 176, 0)
WINDOW_FRAME_WIDTH = 4
# 枠に添えるラベルの最大文字数。長いタイトル(ブラウザのタブ名など)をそのまま出すと
# 画面を横断してしまうため、これを超えたら省略記号にまとめる。
WINDOW_LABEL_MAX_CHARS = 48


# 物理ピクセル→Qt論理座標の変換(_dpr_at_device_point / _device_bounds_to_logical)は
# capture_grab へ移した。同じ換算をタスクバーウィジェット(taskbar_widget.py)も使うため、
# 座標変換を持っている側(grab_region / virtual_geometry のある capture_grab)へ寄せた。


class SelectionOverlay(QWidget):
    """全モニタを覆う半透明ウインドウ。ドラッグで矩形を選択し、離した位置で選択確定を通知する。
    ドラッグせずにクリックした場合は、その位置にあるウィンドウ全体を選択する。"""

    # rect_global はQtの論理座標系(スクリーン全体, マルチモニタ考慮済み)でのQRect
    selection_made = Signal(QRect)
    canceled = Signal()

    # ウィンドウ単位の選択を使うかどうか。凍結する側(FrozenSelectionOverlay)だけの機能に
    # せず基底に置いているのは、素のオーバーレイでも同じ操作感にしたいのと、列挙を
    # 「オーバーレイを表示する前」に済ませる必要があり、それが基底の __init__ だから。
    # 継承先で切れるようにしてあるのは画面定規(screen_ruler.RulerOverlay)のため
    # (あちらはA→Bのドラッグを測る道具で、クリックでウィンドウを選ばれても測る物が無い)。
    window_pick_enabled = True
    # ウィンドウ枠のラベルに添える操作の案内(FrozenSelectionOverlay がダブルクリックだと伝える)
    window_frame_hint = ""

    def __init__(self):
        super().__init__()
        self.setWindowFlags(Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setCursor(Qt.CrossCursor)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.StrongFocus)

        # 全モニタ分のQRect(論理座標)を合算し、マルチモニタでも1枚のオーバーレイでカバーする
        virtual_geometry = QRect()
        for screen in QGuiApplication.screens():
            virtual_geometry = virtual_geometry.united(screen.geometry())
        if sys.platform == "darwin":  # Mac はカーソルのある1枚だけ
            import capture_mac
            virtual_geometry = self._mac_geometry = capture_mac.overlay_geometry()
        self._origin = virtual_geometry.topLeft()
        self.setGeometry(virtual_geometry)

        self._start = None
        self._current = None
        self._dragging = False
        # ドラッグ前でもカーソル座標を出すため、ドラッグ中かどうかに関わらず追う
        self._hover = None

        # 開いているウィンドウの一覧。ここで1回だけ作る。
        # このオーバーレイは全モニタを覆うので、表示してしまうと WindowFromPoint は
        # 自分自身しか返さない。表示する前(=まだ show() していないこの時点)に列挙して
        # 矩形を控えておき、以降はカーソル位置から引く。hoverのたびに列挙し直すと重い。
        self._windows = self._collect_windows() if self.window_pick_enabled else []
        # カーソルの下にあるウィンドウ。枠の描画にだけ使う(選択確定時は引き直す)。
        self._hover_window = None

    def showEvent(self, event):
        super().showEvent(event)
        if sys.platform == "darwin":
            import capture_mac
            capture_mac.float_window(self, capture_mac.LEVEL_OVERLAY)
            capture_mac.activate()
        self.activateWindow()
        self.raise_()
        self.setFocus()

    # ---------------------------------------------------------------
    # ウィンドウ単位の選択
    # ---------------------------------------------------------------
    def _collect_windows(self) -> list:
        """今開いているウィンドウを (QRect(Qt論理座標のグローバル座標), タイトル) の一覧にする。
        前面から順に並ぶので、ある座標を含む最初の1件がその位置の最前面のウィンドウ。

        自分自身のHWNDを除外して渡す。まだ表示していないので列挙されないはずだが、
        自分を撮ってしまうと何も分からない絵になるため念のため。"""
        windows = []
        for _hwnd, title, bounds in window_tools.list_windows(exclude_hwnd=int(self.winId())):
            rect_global = device_bounds_to_logical(bounds)
            if rect_global.isEmpty():
                continue
            windows.append((rect_global, title))
        return windows

    def _window_at(self, point_local):
        """ローカル座標の位置にあるウィンドウ (QRect, タイトル)。無ければ None。"""
        if point_local is None:
            return None
        point_global = self._to_global(point_local)
        for rect_global, title in self._windows:
            if rect_global.contains(point_global):
                return rect_global, title
        return None

    def _window_rect_at(self, point_local):
        """ローカル座標の位置にあるウィンドウの矩形(グローバル座標)。無ければ None。
        画面の外にはみ出している部分は撮れないので、オーバーレイの範囲で切っておく。"""
        window = self._window_at(point_local)
        if window is None:
            return None
        rect_global = window[0].intersected(QRect(self._origin, self.size()))
        return rect_global if not rect_global.isEmpty() else None

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self._start = event.position().toPoint()
            self._current = self._start
            self._dragging = True
            self.update()

    def mouseMoveEvent(self, event):
        self._hover = event.position().toPoint()
        if self._dragging:
            self._current = self._hover
        else:
            # 範囲を決める前は「クリックすればこのウィンドウが撮れる」を枠で示す。
            # ドラッグ中は引き直さない(枠を描くのはドラッグ前だけなので不要)。
            self._hover_window = self._window_at(self._hover)
        self.update()

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton and self._dragging:
            self._dragging = False
            rect_local = QRect(self._start, self._current).normalized()

            # 小さすぎる選択(クリックだけ等)は、その位置にあるウィンドウ全体の選択として扱う。
            # ウィンドウが見つからない位置(壁紙の上など)では従来どおり無視して選択を続ける。
            if rect_local.width() < 4 or rect_local.height() < 4:
                window_rect = self._window_rect_at(self._current)
                if window_rect is not None:
                    self.selection_made.emit(window_rect)
                    return
                self._start = None
                self._current = None
                self.update()
                return

            # 確定する矩形。素のオーバーレイでは生の矩形そのもの。吸着する側
            # (FrozenSelectionOverlay)は、ここを差し替えて吸着後の矩形を返す。
            rect_global = self._selection_rect_local().translated(self._origin)
            self._finish_selection(rect_global)

    def _selection_rect_local(self) -> QRect:
        """いま描く/確定する選択矩形(ローカル論理座標)。既定はドラッグの始点と現在位置そのまま。"""
        return QRect(self._start, self._current).normalized()

    def _finish_selection(self, rect_global: QRect):
        self.selection_made.emit(rect_global)

    def _draw_selection_extras(self, painter, rect_local):
        """選択枠の上に足す描画(吸着した辺の色替えなど)。既定は何もしない。"""

    def _info_suffix(self) -> str:
        """情報表示の末尾に足す文字(吸着の状態など)。既定は無し。"""
        return ""

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Escape:
            self.canceled.emit()
        else:
            super().keyPressEvent(event)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        self._draw_background(painter)

        if self._dragging and self._start is not None and self._current is not None:
            rect_local = self._selection_rect_local()

            self._draw_selection_background(painter, rect_local)

            pen = QPen(QColor(0, 200, 255), 2)
            painter.setPen(pen)
            painter.drawRect(rect_local)
            self._draw_selection_extras(painter, rect_local)

            self._draw_info(painter, rect_local)
        else:
            self._draw_window_frame(painter)
            self._draw_hover_info(painter)
        self._draw_top_layer(painter)

    def _draw_top_layer(self, painter):
        """最前面に足す描画(吸着のガイド線・ルーペなど)。既定は何もしない。"""

    def _hover_suffix(self) -> str:
        """ドラッグ前のカーソル座標表示の末尾に足す文字。既定は無し。"""
        return ""

    def _draw_background(self, painter):
        """全面の減光。情報表示と同様、サブクラス(FrozenSelectionOverlay)が
        背景の作り方だけ差し替えられるよう切り出してある。"""
        painter.fillRect(self.rect(), QColor(0, 0, 0, 100))

    def _draw_selection_background(self, painter, rect_local):
        """選択範囲部分だけ塗りを消して見やすくする。"""
        painter.save()
        painter.setCompositionMode(QPainter.CompositionMode_Clear)
        painter.fillRect(rect_local, Qt.transparent)
        painter.restore()

    def _draw_window_frame(self, painter):
        """カーソルの下にあるウィンドウを枠で囲む。クリックすればどこが撮れるのかを、
        ドラッグを始める前に見せるためのもの。"""
        if self._hover_window is None:
            return
        rect_global, title = self._hover_window
        # 画面からはみ出した部分は撮れないので、確定時(_window_rect_at)と同じくここでも切る。
        # 見えている枠と実際に撮れる範囲を一致させるため。凍結画像を描き直す側(Frozen)が
        # 画像の外を参照しないようにする意味もある。
        rect_local = rect_global.translated(-self._origin).intersected(self.rect())
        if rect_local.isEmpty():
            return

        # 枠の中だけ減光を解除する。選択範囲のときと同じ見え方にしたいので、
        # 背景の作り方はサブクラスごとの _draw_selection_background に任せる。
        self._draw_selection_background(painter, rect_local)

        painter.setBrush(Qt.NoBrush)
        painter.setPen(QPen(WINDOW_FRAME_COLOR, WINDOW_FRAME_WIDTH))
        # 線は矩形の上に中央揃えで乗るため、そのまま描くと半分が外へはみ出す。
        # 最大化ウインドウでは画面外に切られて枠が細く見えるので、内側へ寄せる。
        painter.drawRect(rect_local.adjusted(
            WINDOW_FRAME_WIDTH // 2, WINDOW_FRAME_WIDTH // 2,
            -WINDOW_FRAME_WIDTH // 2, -WINDOW_FRAME_WIDTH // 2,
        ))

        label = title.strip() if title else ""
        if len(label) > WINDOW_LABEL_MAX_CHARS:
            label = label[:WINDOW_LABEL_MAX_CHARS - 1] + "…"
        # 名前の無いウインドウもあるので、その場合は大きさで代用する。
        if not label:
            label = f"{rect_local.width()} x {rect_local.height()}"
        label += self.window_frame_hint
        painter.setPen(WINDOW_FRAME_COLOR)
        painter.setFont(QFont("Meiryo", 10))
        painter.drawText(QPoint(rect_local.x() + 4, max(rect_local.y() - 6, 12)), label)

    def _to_global(self, point: QPoint) -> QPoint:
        """オーバーレイ内のローカル座標を実際の画面座標へ直す。
        オーバーレイの左上は仮想デスクトップの左上であり、プライマリの左や上にモニタが
        あると原点が(0,0)にならない。ローカル座標のまま表示すると実際の画面座標とずれる。"""
        return point + self._origin

    def _draw_info(self, painter, rect_local):
        """選択中の情報表示。減光や選択枠の描画を共有したまま表示内容だけ差し替えられるよう、
        サブクラス(screen_ruler.RulerOverlay)のために切り出してある。"""
        origin = self._to_global(rect_local.topLeft())
        info_text = (f"{rect_local.width()} x {rect_local.height()}  ({origin.x()}, {origin.y()})"
                     + self._info_suffix())
        painter.setPen(QColor(255, 255, 255))
        painter.setFont(QFont("Meiryo", 10))
        text_pos = QPoint(rect_local.x(), max(rect_local.y() - 6, 12))
        painter.drawText(text_pos, info_text)

    def _draw_hover_info(self, painter):
        """まだドラッグしていないときのカーソル座標表示。範囲を決める前に
        「今どこを指しているか」が分かるようにする。"""
        if self._hover is None:
            return
        point = self._to_global(self._hover)
        painter.setPen(QColor(255, 255, 255))
        painter.setFont(QFont("Meiryo", 10))
        painter.drawText(
            QPoint(self._hover.x() + 14, max(self._hover.y() - 8, 12)),
            f"({point.x()}, {point.y()})" + self._hover_suffix(),
        )


class FrozenSelectionOverlay(SelectionOverlay):
    """画面を凍結してから範囲を選ばせるオーバーレイ。

    開いた時点で全モニタ分を1枚のQImageとして撮り、その静止画を全画面に表示する。選択が
    確定しても撮り直さず crop() でこの画像から切り出すので、選択中に見えていた絵と保存される
    絵が必ず一致する(色を吸い取るオーバーレイと同じ発想)。カウントダウン中に開いたメニューや
    ツールチップは、選択操作で消えても撮れる。"""

    window_frame_hint = "  [ダブルクリックで撮影]"

    def __init__(self, snap_settings=None, image=None, monitor_rects=None):
        """snap_settings: settings の capture 節(辞書)。吸着の設定 snap_* を読む。None なら既定値。
        image / monitor_rects: テスト用に凍結画像・モニタ矩形(物理px, 凍結画像の座標)を外から渡す口。
        None なら従来どおり実際の画面を撮り、実際のモニタ矩形を使う。"""
        super().__init__()
        geometry = virtual_geometry()
        if sys.platform == "darwin":
            geometry = self._mac_geometry
        self._image = image if image is not None else grab_region(geometry)
        self._dpr = self._image.devicePixelRatio() or 1.0

        # --- エッジ吸着(capture_snap.py)。使えない・失敗したときは _snap_field が None のまま
        # 従来どおりに動く。
        self._snap_params = capture_snap.params_from_settings(snap_settings, self._dpr)
        self._snap_field = None
        self._snap_extras = ((), ())
        self._snap_keepalive = None
        self._snap_state = {}        # 前回吸った辺(ヒステリシス用)
        self._snap_result = None     # 今描いている吸着結果(SnapResult)。吸っていなければ None
        self._snap_skip_next = False
        self._snap_times = []        # snap_debug 用の計算時間(ms)
        self._ctrl_down = False
        self._hover_snap = (None, None)  # ドラッグ前の始点吸着(縦の境界x, 横の境界y。物理px)
        self._hover_skip_next = False
        self._loupe_times = []           # snap_debug 用: ルーペ描画の時間(ms)
        self._monitor_rects = []         # モニタ矩形(物理px)。エッジの区間をモニタで切るのに使う
        self._span_cache = {}
        self._snap_base = None       # 吸着計算の直近の結果(予算超過で計算を飛ばしたとき使い回す)
        self._nudge = (0, 0)         # 矢印キーの微調整量(物理px)。マウスを動かすとリセット
        self._last_move_pos = None
        self._start_dev = None       # 吸着/微調整で動かした始点の画素(物理px)。無ければ None
        self._sel_dev = None         # 吸着・微調整後の選択矩形(物理px, 半開)。素のままなら None
        self._press_pos = None       # 押した位置(吸着で動かす前の生の論理座標)
        self._pending = False        # 2クリック方式: 始点を確定して終点のクリックを待っている
        self._press_confirm = False  # いまの押下は2回目(終点)のクリック
        self._ignore_next_release = False  # ダブルクリックの後の離しは無視する
        self._final_device = None    # 確定した吸着後の矩形(物理px, QRect)
        self._emitted_global = None  # 上の矩形を論理座標にして通知したもの(crop の照合用)
        self._setup_snap(monitor_rects)

    # ---------------------------------------------------------------
    # エッジ吸着
    # ---------------------------------------------------------------
    def _setup_snap(self, monitor_rects):
        try:
            if self._snap_params.distance <= 0:
                return
            if not capture_snap.is_ready():
                # numpy の先読みが間に合っていない。待たせず、この回は吸着しない
                # (読み込みは始めておき、次の回から使えるようにする)。
                capture_snap.prewarm_async()
                return
            image = self._image
            if image.format() not in (QImage.Format_ARGB32, QImage.Format_RGB32,
                                      QImage.Format_ARGB32_Premultiplied):
                image = image.convertToFormat(QImage.Format_ARGB32)
            self._snap_keepalive = image  # 配列は画像のバッファを直接参照するので生かしておく
            self._snap_field = capture_snap.field_from_buffer(
                image.constBits(), image.width(), image.height(), image.bytesPerLine())

            if monitor_rects is None:
                monitor_rects = []
                screens = QGuiApplication.screens()
                if sys.platform == "darwin":
                    import capture_mac
                    screens = capture_mac.overlay_screens()
                for screen in screens:
                    g = screen.geometry().translated(-self._origin)
                    monitor_rects.append((
                        int(round(g.left() * self._dpr)), int(round(g.top() * self._dpr)),
                        int(round((g.right() + 1) * self._dpr)), int(round((g.bottom() + 1) * self._dpr))))
            self._monitor_rects = list(monitor_rects)
            extras_x, extras_y = [], []
            for mx0, my0, mx1, my1 in monitor_rects:
                extras_x += [(mx0, my0, my1), (mx1, my0, my1)]
                extras_y += [(my0, mx0, mx1), (my1, mx0, mx1)]
            self._snap_extras = (extras_x, extras_y)
        except Exception:  # noqa: BLE001  吸着が作れなくても範囲選択は動かす
            self._snap_field = None
            errlog.guard("capture_overlay", "_setup_snap", notify=False)

    def _snap_active(self) -> bool:
        """いま吸着を掛けるか。設定の既定を、Ctrl 押下中は反転する。"""
        return self._snap_params.enabled != self._ctrl_down

    def _raw_device_rect(self, rect_local: QRect) -> tuple:
        """ドラッグの生の矩形(論理, 両端の画素を含む)を、凍結画像の物理px・半開区間にする。"""
        d = self._dpr
        return (int(round(rect_local.left() * d)), int(round(rect_local.top() * d)),
                int(round((rect_local.right() + 1) * d)), int(round((rect_local.bottom() + 1) * d)))

    def _drag_raw_device(self) -> tuple:
        """ドラッグ(または2クリックの伸ばし中)の生の矩形を物理px・半開区間で返す。
        始点を吸着・微調整で物理pxに動かしてあるときは、その画素から数える。"""
        raw = self._raw_device_rect(QRect(self._start, self._current).normalized())
        if self._start_dev is None:
            return raw
        sx, sy = self._start_dev
        cx, cy = self._device_point(self._current)
        x0, x1 = (sx, cx + 1) if cx >= sx else (cx, sx + 1)
        y0, y1 = (sy, cy + 1) if cy >= sy else (cy, sy + 1)
        return (x0, y0, x1, y1)

    def _moving_keys(self) -> tuple:
        """いま動かしている角の辺 ("l"/"r", "t"/"b")。始点より右/下にカーソルがあれば r/b。"""
        if self._start_dev is not None:
            cx, cy = self._device_point(self._current)
            return ("r" if cx >= self._start_dev[0] else "l", "b" if cy >= self._start_dev[1] else "t")
        return ("r" if self._current.x() >= self._start.x() else "l",
                "b" if self._current.y() >= self._start.y() else "t")

    def _refresh_snap(self):
        """選択中の矩形を、吸着と矢印キーの微調整込みで作り直す。例外は握って生の矩形に戻す。
        結果: _sel_dev(最終の物理px矩形。素のままなら None)、_snap_result(吸った辺があるときだけ)。"""
        if self._start is None or self._current is None:
            self._snap_result = None
            self._sel_dev = None
            return
        raw_local = QRect(self._start, self._current).normalized()
        small = raw_local.width() < 4 or raw_local.height() < 4  # クリック直後など
        raw = self._drag_raw_device()
        base = None
        if self._snap_field is not None and not small and self._snap_active():
            if self._snap_skip_next:
                # 前回の計算が予算を超えた。この回は計算を飛ばして直前の結果を使う。
                self._snap_skip_next = False
                base = self._snap_base
            else:
                try:
                    started = time.perf_counter()
                    base = capture_snap.snap_rect(
                        self._snap_field, raw, self._snap_params,
                        extras_x=self._snap_extras[0], extras_y=self._snap_extras[1],
                        prev=self._snap_state)
                    elapsed_ms = (time.perf_counter() - started) * 1000.0
                    if self._snap_params.debug:
                        self._snap_times.append(elapsed_ms)
                    if elapsed_ms > capture_snap.BUDGET_MS:
                        self._snap_skip_next = True
                    self._snap_state = base.edges
                except Exception:  # noqa: BLE001  計算の失敗で操作を止めない。以後は吸着しない
                    base = None
                    self._snap_state = {}
                    self._snap_field = None
                    errlog.guard("capture_overlay", "_refresh_snap", notify=False)
            self._snap_base = base
        else:
            self._snap_state = {}
            self._snap_base = None

        rect = base.rect if base is not None else raw
        edges = dict(base.edges) if base is not None else {}
        nx, ny = self._nudge
        nudged = bool((nx or ny) and not small)
        if nudged:
            mx, my = self._moving_keys()
            rect = capture_snap.apply_nudge(
                rect, mx, my, nx, ny, (self._image.width(), self._image.height()))
            if nx:
                edges.pop(mx, None)  # 微調整した辺は「吸着した辺」ではない
            if ny:
                edges.pop(my, None)
        keep = bool(edges) or nudged or (self._start_dev is not None and not small)
        self._sel_dev = rect if keep else None
        self._snap_result = capture_snap.SnapResult(rect=rect, edges=edges, changed=True) if edges else None

    def _snapped_device_rect(self):
        """吸着・微調整が効いているときの物理px矩形 (x0,y0,x1,y1)。効いていなければ None。"""
        return self._sel_dev

    def _selection_rect_local(self) -> QRect:
        raw = super()._selection_rect_local()
        rect = self._snapped_device_rect()
        if rect is None:
            return raw
        d = self._dpr
        left, top = int(math.floor(rect[0] / d)), int(math.floor(rect[1] / d))
        right, bottom = int(math.ceil(rect[2] / d)), int(math.ceil(rect[3] / d))
        return QRect(left, top, max(right - left, 1), max(bottom - top, 1))

    def _finish_selection(self, rect_global: QRect):
        # 離した瞬間の吸着結果を物理pxのまま控える。論理座標は1px未満の端数を表せないので、
        # crop() は通知した論理矩形と一致するときだけ、この物理矩形で切る。
        rect = self._snapped_device_rect()
        if rect is not None:
            self._final_device = QRect(rect[0], rect[1], rect[2] - rect[0], rect[3] - rect[1])
            self._emitted_global = QRect(rect_global)
        else:
            self._final_device = None
            self._emitted_global = None
        if self._snap_params.debug and (self._snap_times or self._loupe_times):
            try:
                rapture_timing.write("吸着", None, {
                    "n": len(self._snap_times),
                    "max": (f"{max(self._snap_times):.1f}ms" if self._snap_times else "-"),
                    "avg": (f"{sum(self._snap_times) / len(self._snap_times):.1f}ms"
                            if self._snap_times else "-"),
                    "loupe_max": (f"{max(self._loupe_times):.1f}ms" if self._loupe_times else "-"),
                    "loupe_avg": (f"{sum(self._loupe_times) / len(self._loupe_times):.1f}ms"
                                  if self._loupe_times else "-"),
                })
            except Exception:  # noqa: BLE001
                pass
        super()._finish_selection(rect_global)

    def mousePressEvent(self, event):
        self._ctrl_down = bool(event.modifiers() & Qt.ControlModifier)
        if event.button() == Qt.LeftButton and self._pending:
            # 2クリック方式の2回目。終点は離したときに確定する(ダブルクリックとの競合を避けるため)。
            self._press_confirm = True
            return
        self._press_confirm = False
        super().mousePressEvent(event)
        if event.button() == Qt.LeftButton and self._dragging and self._start is not None:
            self._press_pos = QPoint(self._start)  # 吸着で動かす前の押した位置
            self._hover = QPoint(self._start)      # 生のカーソル位置(クリック判定に使う)
            # 押した瞬間の始点を、ガイドが出ていた境界(吸える軸だけ)と微調整量へ置く。
            px, py = self._device_point(self._start)
            sx, sy = self._hover_snap_at(self._start)
            nx, ny = self._nudge
            self._start_dev = None
            if sx is not None or sy is not None or nx or ny:
                ex = min(max((px if sx is None else sx) + nx, 0), self._image.width() - 1)
                ey = min(max((py if sy is None else sy) + ny, 0), self._image.height() - 1)
                self._start_dev = (ex, ey)
                self._start = QPoint(min(max(int(math.floor(ex / self._dpr)), 0), self.width() - 1),
                                     min(max(int(math.floor(ey / self._dpr)), 0), self.height() - 1))
                self._current = self._start
            self._hover_snap = (None, None)
            self._nudge = (0, 0)
        self._refresh_snap()

    def mouseMoveEvent(self, event):
        self._ctrl_down = bool(event.modifiers() & Qt.ControlModifier)
        pos = event.position().toPoint()
        if pos != self._last_move_pos:
            self._last_move_pos = pos
            self._nudge = (0, 0)  # マウスを動かしたら、その位置に吸着し直す
        super().mouseMoveEvent(event)
        if self._dragging:
            self._refresh_snap()
        else:
            self._refresh_hover_snap()

    def mouseDoubleClickEvent(self, event):
        """ダブルクリック=カーソル下のウィンドウ全体を撮る。1回目のクリックで仮に確定した
        始点(2クリック方式)は捨てる。後に来る離しのイベントは無視する。"""
        if event.button() != Qt.LeftButton:
            return
        self._ctrl_down = bool(event.modifiers() & Qt.ControlModifier)
        self._reset_selection()
        self._ignore_next_release = True
        self._final_device = None
        self._emitted_global = None
        if self.window_pick_enabled:
            window_rect = self._window_rect_at(event.position().toPoint())
            if window_rect is not None:
                self.selection_made.emit(window_rect)
                return
        self.update()

    def _commit_by_key(self):
        """Enter による終点の確定。クリックでの確定と同じ経路(吸着・微調整後の矩形)を通す。
        始点が未確定・範囲が小さすぎる(クリックでも確定しない条件)・確定済みなら何もしない。"""
        if not self._dragging or self._start is None or self._current is None:
            return
        raw_local = QRect(self._start, self._current).normalized()
        if raw_local.width() < 4 or raw_local.height() < 4:
            return
        button_may_be_down = (not self._pending) or self._press_confirm
        self._pending = False
        self._press_confirm = False
        if button_may_be_down:
            self._ignore_next_release = True  # この後に来るボタンを離すイベントで二重確定しない
        self._final_device = None
        self._emitted_global = None
        self._snap_skip_next = False
        self._refresh_snap()
        pos = QPointF(self._current)
        SelectionOverlay.mouseReleaseEvent(self, QMouseEvent(
            QEvent.MouseButtonRelease, pos, pos, Qt.LeftButton, Qt.NoButton, Qt.NoModifier))

    def _reset_selection(self):
        """選択中の状態(始点・2クリックの待ち・微調整)を捨てて、始点の選び直しへ戻る。"""
        self._dragging = False
        self._pending = False
        self._press_confirm = False
        self._start = None
        self._current = None
        self._start_dev = None
        self._press_pos = None
        self._snap_result = None
        self._sel_dev = None
        self._snap_state = {}
        self._snap_base = None
        self._hover_snap = (None, None)
        self._nudge = (0, 0)
        self.update()

    def mouseReleaseEvent(self, event):
        self._ctrl_down = bool(event.modifiers() & Qt.ControlModifier)
        if event.button() == Qt.LeftButton and self._ignore_next_release:
            self._ignore_next_release = False
            return
        self._final_device = None
        self._emitted_global = None
        if event.button() != Qt.LeftButton or not self._dragging:
            super().mouseReleaseEvent(event)
            return
        confirming = self._press_confirm
        self._press_confirm = False
        # 判定に使うのは生のカーソル位置(_current は吸着した始点のままのことがある)
        cursor = self._hover if self._hover is not None else self._current
        raw_local = QRect(self._start, self._current).normalized()
        action = capture_snap.release_action(
            confirming,
            (self._press_pos.x(), self._press_pos.y()) if self._press_pos is not None
            else (self._start.x(), self._start.y()),
            (cursor.x(), cursor.y()), raw_local.width(), raw_local.height())
        if action == "pending":
            # 押して放した位置が同じ=始点クリック。終点のクリックを待つ(伸ばし中の表示はドラッグと同じ)。
            self._pending = True
            self._snap_state = {}
            self._refresh_snap()
            self.update()
            return
        if action == "stay":
            self.update()
            return
        if action == "cancel":
            self._reset_selection()
            return
        self._pending = False
        self._snap_skip_next = False  # 確定する矩形は必ず計算し直す
        self._refresh_snap()
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event):
        key = event.key()
        if key == Qt.Key_Control:
            self._on_ctrl_changed(True)
            return
        if key in (Qt.Key_Return, Qt.Key_Enter):
            # Enter(テンキーの Enter も)で、いまの終点で範囲を確定する。修飾キー付きは何もしない。
            if (event.modifiers() & ~Qt.KeypadModifier) == Qt.NoModifier:
                self._commit_by_key()
            return
        if key == Qt.Key_Escape and self._pending:
            # 始点だけ確定している間の最初の Esc は、始点を取り消して選び直しへ戻る
            self._reset_selection()
            return
        direction = {Qt.Key_Left: "left", Qt.Key_Right: "right",
                     Qt.Key_Up: "up", Qt.Key_Down: "down"}.get(key)
        if direction is not None and (self._dragging or self._hover is not None):
            # 動かしている点(ボタンを押す前は始点候補、選択中は終点の角)を1px(Shift で10px)ずらす
            dx, dy = capture_snap.nudge_delta(direction, bool(event.modifiers() & Qt.ShiftModifier))
            self._nudge = (self._nudge[0] + dx, self._nudge[1] + dy)
            if self._dragging:
                self._snap_skip_next = False
                self._refresh_snap()
            self.update()
            return
        super().keyPressEvent(event)

    def keyReleaseEvent(self, event):
        if event.key() == Qt.Key_Control:
            self._on_ctrl_changed(False)
        else:
            super().keyReleaseEvent(event)

    def _on_ctrl_changed(self, down: bool):
        """Ctrl を押した/離した。マウスを動かさなくても吸着を掛け直して描き直す。"""
        self._ctrl_down = down
        self._snap_skip_next = False
        if self._dragging:
            self._refresh_snap()
        else:
            self._hover_skip_next = False
            self._refresh_hover_snap()
        self.update()

    def _draw_selection_extras(self, painter, rect_local):
        """吸った辺だけ色を変えて重ねる(通常の水色と区別できる黄緑)。"""
        if self._snap_result is None:
            return
        x0, y0 = rect_local.x(), rect_local.y()
        x1, y1 = x0 + rect_local.width(), y0 + rect_local.height()
        edges = self._snap_result.edges
        # どの境界に合っているかが見えるよう、吸った辺の延長線を画面の端まで薄く引く
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing, False)
        painter.setPen(QPen(QColor(160, 230, 40, 110), 1))
        for key, pos in (("l", x0), ("r", x1)):
            if key in edges:
                painter.drawLine(pos, 0, pos, self.height())
        for key, pos in (("t", y0), ("b", y1)):
            if key in edges:
                painter.drawLine(0, pos, self.width(), pos)
        painter.restore()
        painter.setPen(QPen(QColor(160, 230, 40), 2))
        if "l" in edges:
            painter.drawLine(x0, y0, x0, y1)
        if "r" in edges:
            painter.drawLine(x1, y0, x1, y1)
        if "t" in edges:
            painter.drawLine(x0, y0, x1, y0)
        if "b" in edges:
            painter.drawLine(x0, y1, x1, y1)

    def _snap_status(self) -> str:
        """吸着の状態の短い言葉。吸着の仕組みが使えない回は空。"""
        if self._snap_field is None:
            return ""
        if not self._snap_active():
            return "吸着オフ"
        return "吸着" if self._snap_result is not None else "吸着先なし"

    def _nudge_text(self) -> str:
        nx, ny = self._nudge
        if not (nx or ny):
            return ""
        parts = ([f"x{nx:+d}"] if nx else []) + ([f"y{ny:+d}"] if ny else [])
        return "  微調整 " + " ".join(parts)

    def _info_suffix(self) -> str:
        status = self._snap_status()
        text = f"  {status}" if status else ""
        if self._pending:
            text += "  [終点をクリック / Enter]"
        return text + self._nudge_text()

    def _hover_suffix(self) -> str:
        """ドラッグ前の座標表示の末尾。始点が吸うかどうかを、押す前に分からせる。"""
        text = ""
        if self._snap_field is not None:
            if not self._snap_active():
                text = "  吸着オフ"
            else:
                sx, sy = self._hover_snap
                if sx is not None and sy is not None:
                    text = "  吸着(角)"
                elif sx is not None:
                    text = "  吸着(縦線)"
                elif sy is not None:
                    text = "  吸着(横線)"
                else:
                    text = "  吸着先なし"
        return text + self._nudge_text()

    # ---------------------------------------------------------------
    # ドラッグ前の始点吸着
    # ---------------------------------------------------------------
    def _device_point(self, point: QPoint) -> tuple:
        """論理座標の点を、凍結画像の物理px(画像内に収めた画素)にする。"""
        x = min(max(int(point.x() * self._dpr), 0), self._image.width() - 1)
        y = min(max(int(point.y() * self._dpr), 0), self._image.height() - 1)
        return x, y

    def _hover_snap_at(self, point: QPoint) -> tuple:
        """点の近くの縦・横の境界 (x, y)(物理px)。吸着しない状況なら (None, None)。"""
        if self._snap_field is None or point is None or not self._snap_active():
            return (None, None)
        try:
            started = time.perf_counter()
            px, py = self._device_point(point)
            result = capture_snap.snap_point(
                self._snap_field, px, py, self._snap_params,
                extras_x=self._snap_extras[0], extras_y=self._snap_extras[1])
            elapsed_ms = (time.perf_counter() - started) * 1000.0
            if self._snap_params.debug:
                self._snap_times.append(elapsed_ms)
            if elapsed_ms > capture_snap.BUDGET_MS:
                self._hover_skip_next = True
            return result
        except Exception:  # noqa: BLE001
            self._snap_field = None
            errlog.guard("capture_overlay", "_hover_snap_at", notify=False)
            return (None, None)

    def _refresh_hover_snap(self):
        if self._hover_skip_next:
            self._hover_skip_next = False  # 前回が重かった。この回は直前の結果のまま
            return
        self._hover_snap = self._hover_snap_at(self._hover)

    # ---------------------------------------------------------------
    # 最前面: ドラッグ前のガイド線とルーペ
    # ---------------------------------------------------------------
    GUIDE_COLORS = {
        "snap": QColor(160, 230, 40, 230),   # 吸着先(黄緑)
        "raw": QColor(255, 150, 30, 230),    # 吸着オフ中の生のカーソル位置(橙)
        "nudge": QColor(255, 90, 220, 230),  # 矢印キーで微調整中(桃)
    }

    def _draw_top_layer(self, painter):
        try:
            if not self._dragging:
                self._draw_hover_guides(painter)
            if self._snap_params.loupe:
                self._draw_loupes(painter)
        except Exception:  # noqa: BLE001  描画の失敗で操作を止めない(1回だけ記録して以後出さない)
            self._snap_params = replace(self._snap_params, loupe=False)
            errlog.guard("capture_overlay", "_draw_top_layer", notify=False)

    def _hover_guide_plan(self):
        """ドラッグ前のガイド線 (x の (位置, 種類) か None, y の同)。物理px。"""
        if self._hover is None:
            return (None, None)
        return capture_snap.guide_plan(
            self._device_point(self._hover), self._hover_snap, self._nudge,
            self._snap_active(), self._snap_field is not None)

    def _draw_hover_guides(self, painter):
        """ドラッグ前、始点の位置を画面いっぱいの細い線(縦・横。両方あれば十字)で示す。
        吸着先は黄緑。吸着オフ(Ctrl)の間も消さず、生のカーソル位置に橙で出す。矢印キーで微調整中は桃。"""
        plan = self._hover_guide_plan()
        if plan == (None, None):
            return
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing, False)
        if plan[0] is not None:
            painter.setPen(QPen(self.GUIDE_COLORS[plan[0][1]], 1))
            x = int(math.floor(plan[0][0] / self._dpr))
            painter.drawLine(x, 0, x, self.height())
        if plan[1] is not None:
            painter.setPen(QPen(self.GUIDE_COLORS[plan[1][1]], 1))
            y = int(math.floor(plan[1][0] / self._dpr))
            painter.drawLine(0, y, self.width(), y)
        painter.restore()

    def _monitor_at(self, point_dev):
        """物理px の点を含むモニタ矩形 (x0,y0,x1,y1)。無ければ画像全体。"""
        for rect in self._monitor_rects:
            if rect[0] <= point_dev[0] < rect[2] and rect[1] <= point_dev[1] < rect[3]:
                return rect
        return (0, 0, self._image.width(), self._image.height())

    def _edge_span_at(self, axis, boundary, cursor_dev):
        """吸着した境界が、カーソルの射影を含んで続いている区間(モニタで切る)。取れなければ None。"""
        if self._snap_field is None:
            return None
        mon = self._monitor_at(cursor_dev)
        clip = (mon[1], mon[3]) if axis == "x" else (mon[0], mon[2])
        along = cursor_dev[1] if axis == "x" else cursor_dev[0]
        key = (axis, boundary, along, clip)
        if key in self._span_cache:
            return self._span_cache[key]
        try:
            span = capture_snap.edge_span(self._snap_field, axis, boundary, along, self._snap_params, clip)
        except Exception:  # noqa: BLE001  区間が取れなくてもルーペは出せる(射影点にする)
            span = None
        if len(self._span_cache) > 64:
            self._span_cache.clear()
        self._span_cache[key] = span
        return span

    def _loupe_specs(self):
        """出すルーペの一覧と、避ける矩形。([仕様...], avoid)。
        仕様 = {"kind": "corner"/"v"/"h"/None, "center": 中心の画素, "raw": 生のカーソルの画素,
                "cells"/"zoom": 取り込み範囲と倍率, "lines_x"/"lines_y", "text", "point": 論理座標の中心}。
        縦と横の両方を吸着(または微調整)していれば角のルーペ1つ(中心は角の交点・取り込み範囲は広め)。
        片方だけなら、その吸着した境界の中点付近を映すルーペ1つ。どちらも無ければ生のカーソルに1つ。"""
        dpr = self._dpr
        zoom = self._snap_params.loupe_zoom
        index = {"l": 0, "t": 1, "r": 2, "b": 3}
        moving = None
        if self._dragging and self._start is not None and self._current is not None:
            cursor = self._current
            raw_px = self._device_point(cursor)
            raw_rect = self._drag_raw_device()
            final = self._sel_dev if self._sel_dev is not None else raw_rect
            base_rect = self._snap_base.rect if self._snap_base is not None else raw_rect
            mx, my = self._moving_keys()
            moving = (mx, my)
            edges = self._snap_result.edges if self._snap_result is not None else {}
            nx, ny = self._nudge
            x_on = mx in edges or bool(nx)
            y_on = my in edges or bool(ny)
            x_snapped, y_snapped = mx in edges, my in edges
            base_x, base_y = base_rect[index[mx]], base_rect[index[my]]
            bx, by = final[index[mx]], final[index[my]]
            dx, dy = bx - raw_rect[index[mx]], by - raw_rect[index[my]]
            side_x = (final[1], final[3])  # 選択範囲の縦の辺(縦エッジとの重なりを見る)
            side_y = (final[0], final[2])
            sel = self._selection_rect_local()
            avoid = [(sel.x() - 2, sel.y() - 2, sel.width() + 4, sel.height() + 4)]
        elif self._hover is not None:
            cursor = self._hover
            raw_px = self._device_point(cursor)
            sx, sy = self._hover_snap if self._snap_active() else (None, None)
            nx, ny = self._nudge
            x_on = sx is not None or bool(nx)
            y_on = sy is not None or bool(ny)
            x_snapped, y_snapped = sx is not None, sy is not None
            base_x = raw_px[0] if sx is None else sx
            base_y = raw_px[1] if sy is None else sy
            bx, by = base_x + nx, base_y + ny
            dx, dy = bx - raw_px[0], by - raw_px[1]
            side_x = side_y = None
            avoid = []
        else:
            return [], []
        avoid.append((cursor.x() - 24, cursor.y() - 24, 48, 48))  # マウスポインタに24pxの余白

        def spec(kind, center, cells, text, lines_x, lines_y):
            return {"kind": kind, "axis": kind, "center": center, "raw": raw_px, "cells": cells,
                    "zoom": zoom if kind != "corner" else capture_snap.corner_zoom(zoom, cells),
                    "lines_x": lines_x, "lines_y": lines_y, "text": text,
                    "point": (center[0] / dpr, center[1] / dpr), "moving": moving}

        cells = capture_snap.LOUPE_CELLS
        if x_on and y_on:
            cc = self._snap_params.loupe_corner_cells
            specs = [spec("corner", (base_x, base_y), cc, capture_snap.heading_text("corner", dx, dy),
                          [bx], [by])]
        elif x_on:
            mid = raw_px[1]
            if x_snapped:
                span = self._edge_span_at("x", base_x, raw_px)
                found = (capture_snap.overlap_midpoint(span, side_x, raw_px[1]) if side_x is not None
                         else capture_snap.edge_midpoint(span, raw_px[1]))
                if found is not None:
                    mid = found
                elif side_x is not None:
                    mid = (side_x[0] + side_x[1]) // 2
            elif side_x is not None:
                mid = (side_x[0] + side_x[1]) // 2
            specs = [spec("v", (base_x, mid), cells, capture_snap.heading_text("v", dx, dy), [bx], [])]
        elif y_on:
            mid = raw_px[0]
            if y_snapped:
                span = self._edge_span_at("y", base_y, raw_px)
                found = (capture_snap.overlap_midpoint(span, side_y, raw_px[0]) if side_y is not None
                         else capture_snap.edge_midpoint(span, raw_px[0]))
                if found is not None:
                    mid = found
                elif side_y is not None:
                    mid = (side_y[0] + side_y[1]) // 2
            elif side_y is not None:
                mid = (side_y[0] + side_y[1]) // 2
            specs = [spec("h", (mid, base_y), cells, capture_snap.heading_text("h", dx, dy), [], [by])]
        else:
            specs = [spec(None, raw_px, cells, self._snap_status_for_loupe(), [], [])]
            specs[0]["point"] = (float(cursor.x()), float(cursor.y()))
        return specs, avoid

    def _snap_status_for_loupe(self) -> str:
        if self._snap_field is None:
            return ""
        if not self._snap_active():
            return "吸着オフ"
        return "吸着先なし"

    def _monitor_region(self, mark):
        """印を含むモニタの論理座標 (x, y, w, h)。ルーペを置く向き(余白の広い側)の判定に使う。"""
        d = self._dpr
        mon = self._monitor_at((int((mark[0] + mark[2] // 2) * d), int((mark[1] + mark[3] // 2) * d)))
        return (int(mon[0] / d), int(mon[1] / d), int((mon[2] - mon[0]) / d), int((mon[3] - mon[1]) / d))

    def _loupe_plan(self, specs, avoid):
        """各ルーペの配置 [(spec, 印の矩形 or None, ルーペの左上)](論理座標)。
        エッジ/角のルーペは、その位置に「取り込み範囲の印」を置き、ルーペ本体は印から離して
        (置く向きの優先順は preferred_order)ポインタ・選択範囲・印・他のルーペに重ならないように置く。
        エッジが無いときの1つだけ、印なしでカーソルの右下(従来どおり)。"""
        bar = 20
        bounds = (self.width(), self.height())
        if specs and all(spec["kind"] for spec in specs):
            marks = [capture_snap.mark_rect(sp["center"], sp["cells"], self._dpr) for sp in specs]
            sizes = [(sp["cells"] * sp["zoom"], sp["cells"] * sp["zoom"] + bar) for sp in specs]
            orders = [capture_snap.preferred_order(m, self._monitor_region(m), sp["moving"])
                      for m, sp in zip(marks, specs)]
            places = capture_snap.loupe_anchor_layout(marks, sizes, bounds, avoid, orders=orders)
            return [(sp, m, pl) for sp, m, pl in zip(specs, marks, places)]
        size = capture_snap.LOUPE_CELLS * self._snap_params.loupe_zoom
        places = capture_snap.loupe_layout([sp["point"] for sp in specs], (size, size + bar), bounds, avoid)
        return [(sp, None, pl) for sp, pl in zip(specs, places)]

    def _draw_loupes(self, painter):
        """吸着した縁・角に取り込み範囲の印を出し、離した所のルーペと引き出し線でつなぐ。
        縁が無ければカーソルの右下にルーペだけ1つ。"""
        specs, avoid = self._loupe_specs()
        if not specs:
            return
        started = time.perf_counter()
        bar = 20
        plan = self._loupe_plan(specs, avoid)
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing, False)
        painter.setBrush(Qt.NoBrush)
        for sp, mark, (lx, ly) in plan:
            if mark is None:
                continue
            size = sp["cells"] * sp["zoom"]
            (x1, y1), (x2, y2) = capture_snap.leader_points(mark, (lx, ly, size, size + bar))
            # 引き出し線と印(黄緑。背景に埋もれないよう黒の縁取り付き)
            for color, width in ((QColor(0, 0, 0, 220), 3), (QColor(160, 230, 40), 1)):
                painter.setPen(QPen(color, width))
                painter.drawLine(x1, y1, x2, y2)
                painter.drawRect(QRect(mark[0], mark[1], mark[2], mark[3]))
        painter.restore()
        for sp, _mark, (lx, ly) in plan:
            self._draw_one_loupe(painter, sp, lx, ly, sp["cells"], sp["zoom"],
                                 sp["cells"] * sp["zoom"], bar)
        if self._snap_params.debug:
            self._loupe_times.append((time.perf_counter() - started) * 1000.0)

    def _draw_one_loupe(self, painter, spec, lx, ly, cells, zoom, size, bar):
        cx, cy = spec["center"]
        sx0, sy0, _w, _h = capture_snap.loupe_source_rect(cx, cy, cells)
        crop = self._image.copy(QRect(sx0, sy0, cells, cells))  # 画像の外は透明で埋まる
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing, False)
        painter.fillRect(lx - 2, ly - 2, size + 4, size + bar + 4, QColor(20, 20, 20, 235))
        painter.drawImage(QRect(lx, ly, size, size), crop)  # 平滑化しないので画素が四角く見える
        if zoom >= 6:
            painter.setPen(QPen(QColor(0, 0, 0, 55), 1))
            for i in range(1, cells):
                painter.drawLine(lx + i * zoom, ly, lx + i * zoom, ly + size)
                painter.drawLine(lx, ly + i * zoom, lx + size, ly + i * zoom)
        painter.setPen(QPen(QColor(160, 230, 40), 2))
        for boundary in spec["lines_x"]:
            pos = capture_snap.loupe_line_pos(boundary, sx0, zoom, size)
            if pos is not None:
                painter.drawLine(lx + pos, ly, lx + pos, ly + size)
        for boundary in spec["lines_y"]:
            pos = capture_snap.loupe_line_pos(boundary, sy0, zoom, size)
            if pos is not None:
                painter.drawLine(lx, ly + pos, lx + size, ly + pos)
        # 生のカーソルの画素(ルーペの範囲内にあるとき)を白黒の二重枠で
        rcx, rcy = spec["raw"][0] - sx0, spec["raw"][1] - sy0
        if 0 <= rcx < cells and 0 <= rcy < cells:
            cell = QRect(lx + rcx * zoom, ly + rcy * zoom, zoom, zoom)
            painter.setBrush(Qt.NoBrush)
            painter.setPen(QPen(QColor(0, 0, 0), 3))
            painter.drawRect(cell)
            painter.setPen(QPen(QColor(255, 255, 255), 1))
            painter.drawRect(cell)
        painter.setPen(QColor(255, 255, 255))
        painter.setFont(QFont("Meiryo", 9))
        painter.drawText(QRect(lx + 4, ly + size, size - 8, bar), Qt.AlignVCenter | Qt.AlignLeft, spec["text"])
        painter.restore()

    def _draw_background(self, painter):
        painter.drawImage(0, 0, self._image)
        painter.fillRect(self.rect(), QColor(0, 0, 0, 100))

    def _draw_selection_background(self, painter, rect_local):
        # 素のCompositionMode_Clearで抜くと下の静止画ごと消えて穴が空く。
        # 選択範囲だけ静止画を描き直して、減光していない状態に戻す。
        painter.drawImage(rect_local, self._image, self._to_device(rect_local))

    def _to_device(self, rect_local: QRect) -> QRect:
        """オーバーレイ内のローカル座標(Qt論理座標)を、凍結画像の物理ピクセル座標へ直す。"""
        return QRect(
            int(rect_local.x() * self._dpr),
            int(rect_local.y() * self._dpr),
            int(rect_local.width() * self._dpr),
            int(rect_local.height() * self._dpr),
        )

    def crop(self, rect_global: QRect) -> QImage:
        """凍結画像から rect_global(Qt論理座標のグローバル座標)の範囲を切り出す。
        オーバーレイの左上は仮想デスクトップの左上なので、原点を引いてから物理ピクセルへ直す。"""
        if (self._final_device is not None and self._emitted_global is not None
                and rect_global == self._emitted_global):
            # 吸着で決めた物理pxの矩形をそのまま使う(論理座標を経由すると DPR が整数でないとき
            # 1px ずれうる)。
            rect_device = QRect(self._final_device)
        else:
            rect_device = self._to_device(rect_global.translated(-self._origin))
        # 画面構成の端数などで画像からはみ出しうる。はみ出した領域は未定義になるためクランプする。
        rect_device = rect_device.intersected(self._image.rect())
        if rect_device.isEmpty():
            rect_device = QRect(0, 0, 1, 1)

        cropped = self._image.copy(rect_device)
        # 付箋ウインドウは論理サイズの算出にdevicePixelRatioを使う。設定し直さないと
        # 高DPI環境で2倍の大きさのウインドウが開いてしまう。
        cropped.setDevicePixelRatio(self._dpr)
        return cropped


class CountdownOverlay(QWidget):
    """タイマー起動時、画面隅に小さくカウントダウンを表示するウインドウ。"""

    finished = Signal()

    def __init__(self, seconds: int):
        super().__init__()
        self.setWindowFlags(Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
        self.setAttribute(Qt.WA_TranslucentBackground)

        self._remaining = seconds
        self.resize(120, 80)

        screen_geo = QGuiApplication.primaryScreen().geometry()
        self.move(screen_geo.right() - 140, screen_geo.top() + 20)

        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)
        self._timer.start(1000)

    def _tick(self):
        self._remaining -= 1
        if self._remaining <= 0:
            self._timer.stop()
            self.finished.emit()
        else:
            self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setBrush(QColor(0, 0, 0, 180))
        painter.setPen(Qt.NoPen)
        painter.drawRoundedRect(self.rect(), 12, 12)

        painter.setPen(QColor(255, 255, 255))
        painter.setFont(QFont("Meiryo", 28, QFont.Bold))
        painter.drawText(self.rect(), Qt.AlignCenter, str(max(self._remaining, 0)))
