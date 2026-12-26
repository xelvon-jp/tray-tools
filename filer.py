# filer.py
# 簡易2画面ファイラ。あふｗ(AfxW)を入れられない PC でも、同じ指の動きでファイルを
# 扱えるようにするためのもの。キーの割り当てはユーザー自身の AFXW.key に寄せてある
# (filer_core.DEFAULT_KEYMAP。settings.json の filer.keys で上書きできる)。
#
# 常駐(tray-tools)とは別のプロセスで動く。起こすのは filer_launch.py で、
# `pythonw filer.py` 単体でも起動できる。別プロセスにしたのは、
#   - ファイル操作(SHFileOperationW)は終わるまで呼んだスレッドを止める。常駐の
#     メインスレッドで呼ぶと、その間ホットキーも付箋も止まる
#   - ネットワークのフォルダは読むだけで固まることがある。巻き添えを常駐に出さない
# ため。COM は使わない(CLAUDE.md の COM の罠を持ち込まない。必要な Win32 は
# filer_shell.py に ctypes で閉じ込めてある)。
#
# 一覧の読み取りは毎回別スレッドで行い、一定時間で見切る(UNC や切断された
# ネットワークドライブで窓ごと固まらないように)。見切ったら元のフォルダに留まる。
import ctypes
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from ctypes import wintypes
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import (
    QAbstractTableModel,
    QByteArray,
    QEvent,
    QItemSelectionModel,
    QMimeData,
    QModelIndex,
    QObject,
    QPoint,
    QRect,
    QRectF,
    Qt,
    QTimer,
    QUrl,
    Signal,
)
from PySide6.QtGui import (
    QAction,
    QBrush,
    QColor,
    QCursor,
    QDesktopServices,
    QDrag,
    QFont,
    QFontMetrics,
    QGuiApplication,
    QKeyEvent,
    QKeySequence,
    QLinearGradient,
    QPainter,
    QPalette,
    QShortcut,
    QTextCharFormat,
    QTextCursor,
)
from PySide6.QtNetwork import QLocalServer
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMenu,
    QMenuBar,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QProgressDialog,
    QPushButton,
    QRadioButton,
    QSizePolicy,
    QSplitter,
    QStyledItemDelegate,
    QTableView,
    QTextBrowser,
    QToolTip,
    QVBoxLayout,
    QWidget,
)

import affx_icon
import filer_archive
import filer_box
import filer_collision
import filer_core as core
import filer_everything
import filer_extmenu
import filer_launch
import filer_look
import filer_phone
import filer_sftp
import filer_weblinks
import filer_history_bar
import filer_rating_bar
if sys.platform == "darwin":  # Mac は差し替え版(docs/mac-port.md)
    import filer_shell_mac as filer_shell
else:
    import filer_shell
import filer_update
import filer_zipupdate
import settings as settings_module
from photometa import config as photo_config
from photometa import filter_expr as photo_filter
from photometa import metacache as photo_metacache
from photometa import writer as photo_writer
from photometa import xmp as photo_xmp
from traytools_send import pythonw_executable

SETTINGS_SECTION = "filer"
ERROR_LOG_PATH = Path(__file__).resolve().parent / "filer_error.log"
# メッセージ窓の内容の控え。画面のログ欄は窓を閉じたら消えるので、ファイルにも残す。
MESSAGE_LOG_PATH = Path(
    os.environ.get("LOCALAPPDATA") or Path.home()
) / "traytools" / "filer.log"
MESSAGE_LOG_MAX_BYTES = 2 * 1024 * 1024


def _append_message_log(text: str) -> None:
    """メッセージ窓の1行を filer.log へ追記する。書けなくても例外にしない。

    大きくなったら filer.log.1 へ1世代だけ退避する。"""
    try:
        MESSAGE_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        try:
            if MESSAGE_LOG_PATH.stat().st_size > MESSAGE_LOG_MAX_BYTES:
                os.replace(
                    MESSAGE_LOG_PATH,
                    MESSAGE_LOG_PATH.with_name("filer.log.1"))
        except OSError:
            pass
        with open(MESSAGE_LOG_PATH, "a", encoding="utf-8") as f:
            f.write(f"{datetime.now():%Y-%m-%d %H:%M:%S}  {text}\n")
    except OSError:
        pass
# F7 のコンテキストメニューを出す子プロセス(COM を使うのはそちらだけ)。
CONTEXT_MENU_SCRIPT = Path(__file__).resolve().parent / "filer_contextmenu.py"
# 既定の配色は、ユーザーのあふｗの「表示色」設定から拾った値(濃紺の地に白、カーソルは
# シアンの下線、マークは灰色のグラデーション)。settings.json の filer.colors に同じ名前で
# 書けば1色ずつ上書きできる。キーの名前は変えないこと(既に書いている人の設定が効かなくなる)。
DEFAULT_COLORS = {
    "background": "#00001c",
    "text": "#ffffff",            # 通常のファイル
    "directory": "#80ffff",       # フォルダ(属性に関係なくこの色)
    "system": "#808080",          # システム属性
    "hidden": "#6c6c6c",          # 隠し属性(システムより少し暗く)
    "readonly": "#ff0080",        # 読み込み専用
    "cursor": "#00ffff",          # アクティブ窓のカーソルの下線(行の背景は塗らない)。
                                  # 実画面から採った淡い鋼色(#bfcddb)はグレーに見えて
                                  # 分かりにくかったので、本人の希望でシアン 2026-10-31
    "cursor_inactive": "#2a4a66",  # 非アクティブ窓のカーソルの下線(細く暗く)
    "mark": "#7f7f7f",            # マークした行の背景(左端の色)
    "mark_end": "#0c0c0c",        # マークした行の背景(右端の色。左→右のグラデーション)
    "mark_text": "",              # マーク行の字の色。空ならファイルの種類の色のまま
    "mark_cursor": "",            # 前の版の名残(今はマーク背景＋下線で示すので使わない)
    "dialog_cursor": "#1a3a8a",   # ソート・比較マークのダイアログと、C / M / Shift+Z などの
                                  # メニューで選んでいる行(メニューは左端に cursor の色の縦線も)
    "dialog_border": "#4a5a8a",   # キーダイアログ(_KeyDialog)の枠線。地(#00001c)と
                                  # 見分けが付く程度の、落ち着いた青灰
    "header_active": "#00001c",   # アクティブ窓のパス表示の地と枠(あふｗと同じく
                                  # 帯は付けず地のまま。区別は字の色とカーソルで)
    "header_active_text": "#ffffff",
    "header_inactive": "#00001c",
    "header_inactive_text": "#c0c0c0",
    "footer_text": "#a0a0b0",
    "isearch": "#ffd400",
    "log_background": "#00001c",
    "log_text": "#f9f9f9",
    # 窓の一番下のステータスバーと、その上のファンクションキーの段。ファンクションキー段は
    # あふｗと同じ明るい灰色の地に黒い字(2026-10-29、本人の実画面に合わせて寄せた)。
    "stash_background": "#14532d",  # 一時置き場を表示している窓の地(通常の #00001c と見分けがつく緑)
    "status_background": "#16163c",
    "status_text": "#e0e0e8",
    "fkey_background": "#f0f0f0",   # あふｗのファンクションキー段(明るい灰色に黒字)
    "fkey_text": "#000000",
    "fkey_border": "#808080",
    # 写真フォルダモードの★の列。段階ごとの角丸バッジで、rating_N が字、rating_N_bg が地。
    # rating_other は ★1・★2(灰色のバッジ)。rating_done はみてね済の「✓」。
    # rating_accent は★の範囲スライダーの選んだ範囲・つまみの色。
    "rating_5": "#ffb0e8",
    "rating_5_bg": "#5a2a50",
    "rating_4": "#9cc8ff",
    "rating_4_bg": "#203a5a",
    "rating_3": "#ffcc66",
    "rating_3_bg": "#4a3a10",
    "rating_reject": "#ff8080",
    "rating_reject_bg": "#4a1e1e",
    "rating_other": "#bbbbbb",
    "rating_other_bg": "#333333",
    "rating_done": "#7ee787",
    "rating_accent": "#ffd400",
}

# カーソルの下線の太さ(px)。アクティブ窓ははっきり、非アクティブ窓は控えめに。
CURSOR_LINE_ACTIVE = 3
CURSOR_LINE_INACTIVE = 1

DEFAULT_FONT_FAMILIES = (["Menlo", "Monaco"] if sys.platform == "darwin"  # Mac に MS ゴシックは無いので等幅の Menlo
                         else ["MS Gothic", "ＭＳ ゴシック", "Consolas"])
DEFAULT_FONT_SIZE = core.DEFAULT_FONT_SIZE
DEFAULT_EDITOR = "/usr/bin/open" if sys.platform == "darwin" else "notepad.exe"  # Mac は関連付けのアプリで開く
# F9 で開くシェル。pwsh.exe(PowerShell 7)にしたければ settings の filer.shell で。
DEFAULT_SHELL = "powershell.exe"
DEFAULT_LIST_TIMEOUT = 5.0
RECENT_LIMIT = 50
# フォルダの自動監視の間隔。短いほど外部の変更に早く追いつくが、指紋の走査
# (フォルダ1つ分の scandir)がその分増える。2秒なら体感の遅れも無く、走査も軽い。
WATCH_INTERVAL_MS = 2000
# 左右の境界を端まで寄せて、ファイル窓の幅がこれ以下になったら「畳まれた」とみなす。
# 畳まれた窓はアクティブにしない(見えない窓でキーが効くと、見えない所のファイルを
# 消したり移したりしてしまう。2026-10-29 本人と相談して、あふｗより安全側に寄せた)。
COLLAPSED_PANE_PX = 4
# ライブ絞り込み: この件数より少なければ打鍵ごとにすぐ絞り、多ければ打ち終わりを待つ。
LIVE_FILTER_IMMEDIATE = 3000
LIVE_FILTER_DELAY_MS = 150
# プレビュー: カーソルが止まってからこれだけ待って読む(連打で読み込みを積まない)。
PREVIEW_DELAY_MS = 120
PREVIEW_EDITS_DELAY = 0.18      # 写真の補正を当てるのは、この秒数カーソルが止まってから
# 画像ビュアの回転・反転のキー(仮想キーコード → core.ImageTurn の操作)。
IMAGE_TURN_KEYS = {82: "R", 76: "L", 72: "H", 86: "V"}
# 画像の読み込み中にオートリピートを捨てる、カーソルを動かすキー。
PREVIEW_REPEAT_KEYS = frozenset((Qt.Key_Up, Qt.Key_Down, Qt.Key_PageUp, Qt.Key_PageDown,
                                 Qt.Key_Left, Qt.Key_Right, Qt.Key_Home, Qt.Key_End))
# 画像の読み込みを待つ上限(秒)。これを過ぎたらリピートを捨てるのをやめる(固まらない保険)。
IMAGE_WAIT_LIMIT = 2.0

# 書庫の中では書き込み系を断る。あふｗも書庫の中(仮想フォルダ)は読むだけ。
ARCHIVE_READONLY = "書庫内では使えません"
ARCHIVE_NO_WRITE = "書庫内へは書き込めません"
OVERWRITE, SKIP, CANCEL = "overwrite", "skip", "cancel"

# offscreen(テスト)では QKeyEvent.nativeVirtualKey() が 0 で来る。そのときだけ
# Qt のキーから仮想キーコードを引く。実機の Windows では常に native の値を使う
# (日本語キーボードの「:」は Qt では Key_Colon/Key_Asterisk と変わるが、VK は 0xBA で一定)。
_QT_TO_VK = {int(k): v for k, v in {
    Qt.Key_Backspace: 8, Qt.Key_Tab: 9, Qt.Key_Backtab: 9, Qt.Key_Return: 13, Qt.Key_Enter: 13,
    Qt.Key_Escape: 27, Qt.Key_Space: 32, Qt.Key_PageUp: 33, Qt.Key_PageDown: 34,
    Qt.Key_End: 35, Qt.Key_Home: 36, Qt.Key_Left: 37, Qt.Key_Up: 38, Qt.Key_Right: 39,
    Qt.Key_Down: 40, Qt.Key_Insert: 45, Qt.Key_Delete: 46,
    Qt.Key_Colon: 186, Qt.Key_Asterisk: 186, Qt.Key_Comma: 188, Qt.Key_Less: 188,
    Qt.Key_Period: 190, Qt.Key_Greater: 190, Qt.Key_Slash: 191, Qt.Key_Question: 191,
}.items()}


def _os_startfile(path) -> None:
    """os.startfile の口。Mac は filer_shell.open_path(open コマンド)、Windows は os.startfile そのまま
    (テストが os.startfile を差し替えても効くよう、呼ぶたびに引く。docs/mac-port.md)。"""
    if sys.platform == "darwin":
        filer_shell.open_path(path)
        return
    os.startfile(path)  # noqa: S606


def _event_mods(event):
    """キーイベントの修飾。Mac では実 Ctrl キー(Qt では Meta)も Ctrl として扱う
    (Windows 配列のキーボードの Ctrl の位置・CapsLock を Ctrl にした使い方でも、
    Windows 版と同じに動くように。Cmd は Qt の既定で Ctrl になっている。docs/mac-port.md)。"""
    mods = event.modifiers()
    if sys.platform == "darwin" and (mods & Qt.MetaModifier):
        mods = (mods & ~Qt.MetaModifier) | Qt.ControlModifier
    return mods


def _vk_of(event) -> int:
    # Mac の nativeVirtualKey() は Mac 独自の番号(↓ が 125 など)で Windows の VK と合わないので使わず、
    # offscreen と同じ「Qt のキーから VK を引く」経路で決める(docs/mac-port.md)。
    vk = 0 if sys.platform == "darwin" else event.nativeVirtualKey()
    if vk:
        return vk
    key = int(event.key())
    if int(Qt.Key_A) <= key <= int(Qt.Key_Z) or int(Qt.Key_0) <= key <= int(Qt.Key_9):
        return key  # 英数字は Qt のキー値と VK が同じ
    if int(Qt.Key_F1) <= key <= int(Qt.Key_F24):
        return 112 + key - int(Qt.Key_F1)
    return _QT_TO_VK.get(key, 0)


def _log_exception(where: str) -> str:
    """例外を filer_error.log に残し、メッセージ窓用の1行を返す(pythonw では標準エラーが
    どこにも出ないので、ファイルに残さないと理由が追えない)。"""
    text = traceback.format_exc()
    try:
        with open(ERROR_LOG_PATH, "a", encoding="utf-8") as f:
            f.write(f"\n===== {datetime.now():%Y-%m-%d %H:%M:%S} {where} =====\n{text}")
    except OSError:
        pass
    try:
        print(text, file=sys.stderr)
    except Exception:  # noqa: BLE001
        # コンソールが cp1252/cp932 の環境では日本語を含む traceback の
        # print が UnicodeEncodeError になる(CI のジョブ失敗の原因)。
        # 書けない文字は落としてでも、落とさずに出す。
        try:
            enc = getattr(sys.stderr, "encoding", None) or "utf-8"
            sys.stderr.write(text.encode(enc, "replace").decode(enc))
            sys.stderr.flush()
        except Exception:  # noqa: BLE001
            pass
    exc_type, exc_value = sys.exc_info()[:2]
    return f"{exc_type.__name__}: {exc_value}" if exc_type else "unknown error"


def _thread_com_init() -> bool:
    """このスレッドで COM(STA) を初期化する。初期化できた(または
    初期化済みだった)なら True を返し、呼び出し側は対で
    _thread_com_uninit() を呼ぶ。モード違いで初期化できなかった
    (RPC_E_CHANGED_MODE)ときは False(戻す対が無い)。"""
    try:
        # 専用の WinDLL から取る(共有の関数オブジェクトに署名を書くと、
        # 他モジュールの同じ関数の署名と取り合いになるため)
        ole32 = ctypes.WinDLL("ole32", use_last_error=True)
        ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
        ole32.CoInitializeEx.restype = ctypes.c_long  # HRESULT
        # COINIT_APARTMENTTHREADED(0x2) | COINIT_DISABLE_OLE1DDE(0x4)
        hr = ole32.CoInitializeEx(None, 0x2 | 0x4)
        return hr in (0, 1)  # S_OK / S_FALSE
    except Exception:  # noqa: BLE001  初期化できなくても転送自体は試す
        return False


def _thread_com_uninit() -> None:
    try:
        ole32 = ctypes.WinDLL("ole32", use_last_error=True)
        ole32.CoUninitialize.argtypes = []
        ole32.CoUninitialize.restype = None
        ole32.CoUninitialize()
    except Exception:  # noqa: BLE001
        pass


def _section(app_settings) -> dict:
    section = (app_settings or {}).get(SETTINGS_SECTION)
    return section if isinstance(section, dict) else {}


def _normalize_editor_open_extensions(value) -> dict:
    """settings の filer.editor_open_extensions を {拡張子: 開くか} に揃える。

    キーは点なし・小文字。値が真偽でないものは捨てる(手で書き換えられた
    設定でも、窓が開かなくならないため)。"""
    if not isinstance(value, dict):
        return {}
    clean = {}
    for key, val in value.items():
        ext = str(key).strip().lstrip(".").lower()
        if ext and isinstance(val, bool):
            clean[ext] = val
    return clean


def save_values(app_settings, settings_path, updates: dict) -> None:
    """filer セクションの該当キーだけを書き換える(bg_remove._save_values と同じ作法)。

    メモリ上の設定を丸ごと書くと既定値まで焼き込まれ、settings.json の姿が変わる。
    常駐が同時に別のキーを書いていても、読み直してから書けば消し合わない。"""
    if isinstance(app_settings, dict):
        section = app_settings.get(SETTINGS_SECTION)
        if not isinstance(section, dict):
            section = app_settings[SETTINGS_SECTION] = {}
        section.update(updates)
    if not settings_path:
        return
    try:
        settings_module.update_settings_section(
            SETTINGS_SECTION, updates, settings_path)
    except Exception as e:  # noqa: BLE001  覚えられないだけ。閉じる操作を止めない
        print(f"[filer] 設定を保存できません: {e}", file=sys.stderr)


# ---------------------------------------------------------------
# 一覧のモデルと描画
# ---------------------------------------------------------------
ENTRY_ROLE = Qt.UserRole + 1
MARK_ROLE = Qt.UserRole + 2
BADGE_ROLE = Qt.UserRole + 3    # ★の列のバッジ(Pane.rating_badge の結果)

# ★の列(COL_RATING)は拡張子の右。写真フォルダモードのときだけ見せる(fit_columns)。
COL_NAME, COL_EXT, COL_RATING, COL_SIZE, COL_DATE = range(5)
COLUMN_COUNT = 5

# 写真の★を読む関数(裏のスレッドで呼ぶ)。テストで差し替えられるよう、ここを通す。
_read_photo_meta = photo_xmp.read_meta

# ★の読み取りの永続キャッシュ(photometa.metacache。ディスクに覚えて、2回目以降は
# stat が一致すればファイルを開かずに返す)。テストで差し替えられるようモジュール
# 変数に置き、初回に使うときに既定のものを遅延して作る。
_photo_metacache = None


def _get_photo_metacache():
    global _photo_metacache
    if _photo_metacache is None:
        _photo_metacache = photo_metacache.default_cache()
    return _photo_metacache


def _read_photo_metas_parallel(paths, cancel=None, progress=None, on_result=None):
    """★をキャッシュ＋並行読みで読む(裏のスレッドで呼ぶ)。

    戻り値は photometa.metacache.read_metas と同じ (results, hits, reads, cancelled)。
    results のキーは photo_key ではなく、渡したパスの文字列そのまま。
    """
    return photo_metacache.read_metas(
        paths, cache=_get_photo_metacache(), cancel=cancel, progress=progress,
        reader=lambda p: _read_photo_meta(p), on_result=on_result)


# ★の読み取りスレッドが結果を渡す単位(読めた順に描き直すが、1枚ごとには送らない)。
PHOTO_READ_BATCH = 32
PHOTO_READ_FLUSH_SECONDS = 0.15
PHOTO_JOURNAL_MS = 1000         # 変更記録(PhotoCuller などが書いた★)を読みに行く間隔
# ★の読み取りの進み具合に出す注意書き(読んだ分は永続キャッシュに残るので、中止しても無駄にならない)
PICK_READ_NOTE = "※中止しても、読んだ分はキャッシュに残り、次回の処理はその分高速化されます"
RATING_SLIDER_MS = 150          # ★の範囲スライダーをドラッグ中、絞り込みを掛け直す間隔
RATING_BADGE_PX = 8             # ★の列のバッジの字(絵文字も)の大きさ(px)。列の幅もこれで測る
RATING_DONE_MARK = "✓"          # みてね済(キーワードの1つ目)のしるし。バッジの右に添える
EXIFTOOL_NOT_FOUND = ("ExifTool が見つかりません。%LOCALAPPDATA%\\traytools\\photo_ratings.json の"
                      " exiftool に場所を書いてください")


def rating_color_key(rating) -> str:
    """★の色のキー(filer.colors。地の色は後ろに _bg)。★1・★2・未選別は rating_other。"""
    return {5: "rating_5", 4: "rating_4", 3: "rating_3", -1: "rating_reject"}.get(
        rating, "rating_other")


def photo_key(path: str) -> str:
    """★のキャッシュのキー(大文字小文字・区切りをそろえたフルパス)。"""
    return os.path.normcase(os.path.normpath(os.path.abspath(path)))


def _format_duration(seconds: float) -> str:
    """ログに出す所要時間(例: 3.5秒 / 1分40秒)。"""
    if seconds < 10:
        return f"{seconds:.1f}秒"
    total = int(round(seconds))
    minutes, secs = divmod(total, 60)
    if minutes and secs:
        return f"{minutes}分{secs}秒"
    if minutes:
        return f"{minutes}分"
    return f"{secs}秒"


class _ReadProgress(QWidget):
    """★の読み取りの進み具合を、一覧の真ん中に出す表示。

    窓の下の小さい行だけでは気づきにくいので、長い読み取りのときは一覧の中央に
    大きめの文字とバーを出す。色は filer.colors に合わせ、終われば消す。
    マウスは素通しする(下の一覧を触れるままにする)。
    """

    def __init__(self, colors, font, parent=None):
        super().__init__(parent)
        self._colors = colors
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 16, 24, 16)
        layout.setSpacing(10)
        self.label = QLabel()
        self.label.setTextFormat(Qt.PlainText)
        self.label.setAlignment(Qt.AlignCenter)
        big = QFont(font)
        big.setPointSize(max(big.pointSize() + 4, 12))
        big.setBold(True)
        self.label.setFont(big)
        layout.addWidget(self.label)
        self.bar = QProgressBar()
        self.bar.setTextVisible(False)
        self.bar.setMinimumWidth(320)
        layout.addWidget(self.bar)
        for w in (self, self.label, self.bar):
            w.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.apply_colors(colors)
        self.hide()

    def apply_colors(self, colors) -> None:
        self._colors = colors
        bg = colors["background"]
        self.setStyleSheet(
            f"_ReadProgress {{ background-color: {bg};"
            f" border: 2px solid {colors['header_active']}; }}"
            f" QLabel {{ color: {colors['text']}; background-color: transparent; }}"
            f" QProgressBar {{ background-color: {bg};"
            f" border: 1px solid {colors['header_active']}; height: 10px; }}"
            f" QProgressBar::chunk {{ background-color: {colors['isearch']}; }}")

    def set_progress(self, text: str, done: int = 0, total: int = 0) -> None:
        self.label.setText(text)
        if total > 0:
            self.bar.setRange(0, total)
            self.bar.setValue(min(done, total))
            self.bar.show()
        else:
            self.bar.setRange(0, 0)     # 数がまだ分からない間は往復するバー
            self.bar.show()
        self.adjustSize()


class FileModel(QAbstractTableModel):
    """1つの窓の一覧。項目は filer_core.Entry、マークは名前の集合で持つ(Pane と共有)。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.entries = []
        self.marks = set()
        # ★の列の文字(Pane が差し替える。写真フォルダモードでなければ空)。
        self.rating_text = lambda entry: ""
        self.rating_badge = None

    def set_entries(self, entries, marks) -> None:
        self.beginResetModel()
        self.entries = list(entries)
        self.marks = marks
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.entries)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else COLUMN_COUNT

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid() or not (0 <= index.row() < len(self.entries)):
            return None
        entry = self.entries[index.row()]
        if role == ENTRY_ROLE:
            return entry
        if role == MARK_ROLE:
            return entry.name in self.marks
        if index.column() == COL_RATING and role in (BADGE_ROLE, Qt.ToolTipRole):
            # ★の列はバッジで描く(RowDelegate)。DisplayRole の文字はツールチップと同じ正式名
            if entry.is_parent:
                return None
            if role == BADGE_ROLE:
                return self.rating_badge(entry) if self.rating_badge else None
            return self.rating_text(entry) or None
        if role == Qt.DisplayRole:
            col = index.column()
            if entry.is_parent:
                return ".." if col == COL_NAME else ""
            if col == COL_NAME:
                return core.split_name(entry)[0]
            if col == COL_EXT:
                # あふｗと同じく点付き(.url)。名前の列とは別にして、長い名前は名前の側を
                # … で省いても拡張子は必ず見えるようにする。
                ext = core.split_name(entry)[1]
                return f".{ext}" if ext else ""
            if col == COL_RATING:
                return self.rating_text(entry)
            if col == COL_SIZE:
                return core.format_size(entry)
            if col == COL_DATE:
                return core.format_mtime(entry.mtime)
        return None

    def row_changed(self, row: int) -> None:
        if 0 <= row < len(self.entries):
            self.dataChanged.emit(self.index(row, 0), self.index(row, COLUMN_COUNT - 1))

    def all_changed(self) -> None:
        if self.entries:
            self.dataChanged.emit(self.index(0, 0),
                                  self.index(len(self.entries) - 1, COLUMN_COUNT - 1))


class RowDelegate(QStyledItemDelegate):
    """行の色を自前で塗る。Qt の選択色に任せないのは、「マーク」と「カーソル」と
    「アクティブかどうか」の組み合わせを、あふｗのように一目で見分けたいため。"""

    def __init__(self, pane):
        super().__init__(pane)
        self.pane = pane

    def paint(self, painter, option, index):
        colors = self.pane.colors
        entry = index.data(ENTRY_ROLE)
        marked = bool(index.data(MARK_ROLE))
        is_cursor = index.row() == self.pane.view.currentIndex().row()
        active = self.pane.is_active()
        rect = option.rect

        # 字の色はファイルの種類(フォルダ/システム/隠し/読み込み専用/通常)で決まる。
        # マーク行でも変えない(あふｗの「通常ファイルの色とマーク背景」と同じ見え方)。
        fg = self.pane.text_color(entry, index.column(), marked)
        modern = filer_look.is_modern(self.pane.window_.theme)
        painter.save()
        try:
            if modern:
                filer_look.paint_row_back(painter, rect, self.pane.view.viewport().width(),
                                          colors, marked, is_cursor, active)
            elif marked:
                # マークは灰色のグラデーション。行全体で1本に見えるよう、列ごとではなく
                # ビューポートの左端〜右端を基準にする。
                width = max(self.pane.view.viewport().width(), 1)
                gradient = QLinearGradient(0, 0, width, 0)
                gradient.setColorAt(0.0, QColor(colors["mark"]))
                gradient.setColorAt(1.0, QColor(colors.get("mark_end") or colors["mark"]))
                painter.fillRect(rect, QBrush(gradient))
            if is_cursor and not modern:
                # カーソル行は背景を塗らず、下線だけ(あふｗのカーソル表示)。
                thick = CURSOR_LINE_ACTIVE if active else CURSOR_LINE_INACTIVE
                color = colors["cursor"] if active else colors["cursor_inactive"]
                painter.fillRect(QRect(rect.left(), rect.bottom() - thick + 1,
                                       rect.width(), thick), QColor(color))
            if index.column() == COL_RATING:
                self._paint_badge(painter, rect, index.data(BADGE_ROLE))
                return
            text = index.data(Qt.DisplayRole) or ""
            painter.setPen(QColor(fg))
            painter.setFont(option.font)
            text_rect = rect.adjusted(4, 0, -4, 0)
            if modern and index.column() == COL_NAME and entry is not None:
                height = QFontMetrics(option.font).height()
                width = filer_look.icon_width(self.pane.window_.theme, height)
                if width:
                    kind = filer_look.kind_of(entry.name, entry.is_dir, entry.is_parent)
                    filer_look.draw_glyph(
                        painter, QRect(rect.left() + 8, rect.top(), width, rect.height()), kind,
                        filer_look.kind_color(kind, colors["background"]), round(height * 0.85))
                text_rect = rect.adjusted(8 + width + 4, 0, -4, 0)
            align = Qt.AlignVCenter | (
                Qt.AlignRight if index.column() == COL_SIZE else Qt.AlignLeft)
            fm = QFontMetrics(option.font)
            # パスを含む名前(フラット表示・検索結果)は真ん中を省く。末尾のファイル名が
            # 切れて見えなくなるのを避けるため(通常の名前は従来どおり右を省く)。
            elide = (Qt.ElideMiddle
                     if index.column() == COL_NAME and os.sep in text
                     else Qt.ElideRight)
            text = fm.elidedText(text, elide, max(text_rect.width(), 0))
            painter.drawText(text_rect, align, text)
        finally:
            painter.restore()


    def _paint_badge(self, painter, rect, badge) -> None:
        """★の列: 段階ごとの色の角丸バッジ(「🖼️ フレーム」)と、みてね済なら右に緑の ✓。"""
        if not badge:
            return
        label, kind, done = badge
        colors = self.pane.colors
        font = rating_badge_font(self.pane.pane_font)
        fm = QFontMetrics(font)
        painter.setClipRect(rect)
        painter.setFont(font)
        painter.setRenderHint(QPainter.Antialiasing)
        x = rect.left() + 4
        height = min(rect.height() - 2, fm.height() + 2)
        top = rect.top() + (rect.height() - height) // 2
        if label:
            width = fm.horizontalAdvance(label) + 2 * RATING_BADGE_PAD
            box = QRectF(x, top, width, height)
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(colors.get(f"{kind}_bg") or colors["rating_other_bg"]))
            painter.drawRoundedRect(box, height / 2.5, height / 2.5)
            painter.setPen(QColor(colors.get(kind) or colors["rating_other"]))
            painter.drawText(box, Qt.AlignCenter, label)
            x += width + 2
        if done:
            painter.setPen(QColor(colors["rating_done"]))
            painter.drawText(QRect(int(x), rect.top(), rect.right() - int(x), rect.height()),
                             Qt.AlignVCenter | Qt.AlignLeft, RATING_DONE_MARK)


def rating_badge_font(font):
    """★の列のバッジの字。一覧の字の書体のまま、大きさは RATING_BADGE_PX。"""
    small = QFont(font)
    small.setPixelSize(RATING_BADGE_PX)
    return small


RATING_BADGE_PAD = 3            # バッジの左右の余白(px)


class FileView(QTableView):
    """キーはすべて窓(FilerWindow)へ渡す。Qt の既定のキー操作(先頭文字での移動・
    Tab でのフォーカス移動など)は使わない。未割り当てのキーで何かが起きないように。"""

    def __init__(self, pane):
        super().__init__(pane)
        self.pane = pane

    def event(self, event):
        try:
            kind = event.type()
            if kind in (QEvent.KeyPress, QEvent.KeyRelease) and event.key() in (
                    Qt.Key_Shift, Qt.Key_Control) + ((Qt.Key_Meta,) if sys.platform == "darwin" else ()):
                # Shift / Ctrl を押している間は、Fキー一覧をその修飾付きの割り当てに
                # 切り替える(あふｗと同じ)。修飾キーそのものの押下・解放では
                # modifiers() にそのキーが入っていたりいなかったりするので、自分で足し引きする。
                flag = Qt.ShiftModifier if event.key() == Qt.Key_Shift else Qt.ControlModifier
                mods = _event_mods(event)
                mods = (mods | flag) if kind == QEvent.KeyPress else (mods & ~flag)
                self.pane.window_.update_fkey_bar(mods)
            if kind == QEvent.KeyPress:
                self.pane.window_.handle_key(self.pane, event)
                return True
        except Exception:  # noqa: BLE001  スロットで投げ切るとプロセスごと落ちる
            self.pane.window_.log(f"エラー: {_log_exception('key')}")
            return True
        return super().event(event)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        try:
            self.pane.fit_columns()
        except Exception:  # noqa: BLE001
            _log_exception("viewResize")

    # --- マウス ---
    # マウスでは行を選ばない・動かさない(あふｗと同じく、指はキーボードに置いたまま)。
    # クリックでカーソル行が飛ぶと、キーで決めた対象が知らないうちに変わる。できるのは
    # 「押した側の窓をアクティブにする」ことと、マークしたものを外のアプリへ
    # ドラッグすることだけ。窓の切り替えだけは、いちいち Tab に手を伸ばすより
    # クリックの方が早い場面があるので許可する(本人の指定)。
    def mousePressEvent(self, event):
        try:
            # 押した側の窓をアクティブにしてキーが効くようにする。カーソル行は
            # 動かさない(行の選択は super を呼ばないので起きない)。押した位置は
            # ドラッグの始まりとして覚えておく。
            self.pane.window_.activate(self.pane.side)
            self._press_pos = (event.position().toPoint()
                               if event.button() == Qt.LeftButton else None)
        except Exception:  # noqa: BLE001
            _log_exception("mousePress")
        event.accept()

    def mouseMoveEvent(self, event):
        try:
            start = getattr(self, "_press_pos", None)
            if start is None or not (event.buttons() & Qt.LeftButton):
                event.accept()
                return
            moved = (event.position().toPoint() - start).manhattanLength()
            if moved >= QApplication.startDragDistance():
                self._press_pos = None
                self.pane.window_.start_drag(self.pane)
        except Exception:  # noqa: BLE001
            self.pane.window_.log(f"エラー: {_log_exception('drag')}")
        event.accept()

    def mouseReleaseEvent(self, event):
        self._press_pos = None
        event.accept()

    def mouseDoubleClickEvent(self, event):
        event.accept()

    def wheelEvent(self, event):
        """ホイールは一覧をスクロールするだけで、カーソル行は基本動かさない。ただし
        カーソルが画面の外へ出そうになったら、画面の端の行まで連れてくる(あふｗと同じ。
        見えない行が Enter や C の対象のまま残ると、何に効くのか分からなくなる)。"""
        super().wheelEvent(event)
        try:
            self.pane.keep_cursor_visible()
        except Exception:  # noqa: BLE001
            _log_exception("wheel")

    def contextMenuEvent(self, event):
        # 右クリックでは、一覧側に内蔵エディタで開ける対象があるときだけ
        # 小さなメニューを出す(「エディタで開く」)。カーソル行は動かさない
        # (マウスでは行を選ばない作法のまま)。対象は F7 と同じく
        # マーク(無ければカーソル行)。シェルのメニューは従来どおり F7。
        try:
            self.pane.window_.activate(self.pane.side)
            menu = self.pane.window_.build_editor_context_menu(self.pane)
            if menu is not None:
                menu.exec(event.globalPos())
        except Exception:  # noqa: BLE001
            _log_exception("contextMenu")
        event.accept()

    def focusInEvent(self, event):
        super().focusInEvent(event)
        try:
            self.pane.window_.activate(self.pane.side, focus=False)
        except Exception:  # noqa: BLE001
            _log_exception("focusIn")

    def currentChanged(self, current, previous):
        super().currentChanged(current, previous)
        # 行の色は delegate がカーソル位置を見て塗るので、前後の行を描き直させる。
        self.viewport().update()
        try:
            self.pane.update_footer()
            if self.pane.is_active():
                self.pane.window_.update_status_bar()
                self.pane.window_.schedule_preview()
        except Exception:  # noqa: BLE001
            _log_exception("currentChanged")


class _ArrowButtonsFilter(QObject):
    """Mac 用: ダイアログのボタンを左右(上下)キーで切り替える(Windows の感覚に合わせる)。

    アプリ全体に1つ掛ける。フォーカスが QDialogButtonBox のボタンにあるときだけ働くので、
    入力欄の中のカーソル移動は邪魔しない。"""

    def eventFilter(self, obj, event):
        if event.type() != QEvent.KeyPress or event.modifiers() & (
                Qt.ControlModifier | Qt.AltModifier | Qt.MetaModifier):
            return False
        step = {Qt.Key_Left: -1, Qt.Key_Up: -1, Qt.Key_Right: 1, Qt.Key_Down: 1}.get(event.key())
        if step is None or not isinstance(obj, QPushButton):
            return False
        box = obj.parentWidget()
        while box is not None and not isinstance(box, QDialogButtonBox):
            box = box.parentWidget()
        if box is None:
            return False
        buttons = sorted((b for b in box.buttons() if b.isVisible() and b.isEnabled()),
                         key=lambda b: (b.mapTo(box, b.rect().topLeft()).y(),
                                        b.mapTo(box, b.rect().topLeft()).x()))
        if len(buttons) < 2:
            return False
        current = obj if obj in buttons else buttons[0]
        target = buttons[(buttons.index(current) + step) % len(buttons)]
        target.setDefault(True)
        target.setFocus()
        return True


def _mac_arrow_buttons(box=None) -> None:
    """Mac のとき、アプリ全体に左右キーのボタン切り替えを入れる(一度だけ)。
    box を渡す呼び方は従来の互換(テストなどで QApplication 直後に呼ばれる)。"""
    global _ARROW_FILTER
    if sys.platform != "darwin":
        return
    app = QApplication.instance()
    if app is None or _ARROW_FILTER is not None:
        return
    _ARROW_FILTER = _ArrowButtonsFilter(app)
    app.installEventFilter(_ARROW_FILTER)


_ARROW_FILTER = None


def _mac_own_menubar(window) -> None:
    """Mac のとき、この窓に自前の空のメニューバーを持たせる(Windows では何もしない)。

    Qt は Mac で、メニューバーを持たない窓の前面でも、ほかの窓(EDDy)のメニューバーを
    全体のメニューとして出す。メニューのキーは Qt のキー処理より先に macOS が拾うので、
    Cmd+R(EDDy の「検索 → 置換」)が頭文字ジャンプ(Ctrl+R)に届かなかった。窓に空の
    メニューバーを付けると、あっふの窓の前面では EDDy のメニューが出ず、キーは handle_key へ
    届く。EDDy の窓の前面では、これまでどおり EDDy 自身のメニューバーが出る。"""
    if sys.platform != "darwin":
        return
    window._mac_menubar = QMenuBar(window)


class _MacCtrlFoldFilter(QObject):
    """Mac 用: 実際の Control キー(Qt では Meta)を、どの窓でも Ctrl として扱う。

    Qt は Mac で Ctrl と Cmd を入れ替えるので、実 Control は Meta で届き、Ctrl 前提の
    キー処理(ビューア・EDDy・各ダイアログ)に合わない。ショートカットに合わなかった
    キー押下だけがここに来るので、Meta を Ctrl に読み替え、窓の QAction に合うものが
    あれば実行、無ければ読み替えた押下として改めて届ける(Cmd はこれまで通り Ctrl)。"""

    _MODIFIER_KEYS = (Qt.Key_Meta, Qt.Key_Control, Qt.Key_Shift, Qt.Key_Alt)
    # Windows 配列の Ins キーは、Mac では Help キーとして届く。
    _KEYS = {Qt.Key_Help: Qt.Key_Insert}

    def eventFilter(self, obj, event):
        if event.type() != QEvent.KeyPress or not isinstance(obj, QWidget):
            return False
        mods = event.modifiers()
        key = self._KEYS.get(event.key(), event.key())
        fold = bool(mods & Qt.MetaModifier) and not mods & Qt.ControlModifier
        if event.key() in self._MODIFIER_KEYS or not (fold or key != event.key()):
            return False
        folded = (mods & ~Qt.MetaModifier) | Qt.ControlModifier if fold else mods
        sequence = QKeySequence(int(key) | int(folded.value))
        window = obj.window()
        if window is not None:
            for action in window.findChildren(QAction):
                if action.isEnabled() and sequence in [action.shortcut(), *action.shortcuts()]:
                    action.trigger()
                    return True
        QApplication.sendEvent(obj, QKeyEvent(event.type(), key, folded, event.text()))
        return True


_CTRL_FOLD_FILTER = None


def _mac_ctrl_fold() -> None:
    """Mac のとき、アプリ全体で実 Control を Ctrl として扱う(一度だけ)。"""
    global _CTRL_FOLD_FILTER
    if sys.platform != "darwin":
        return
    app = QApplication.instance()
    if app is None or _CTRL_FOLD_FILTER is not None:
        return
    _CTRL_FOLD_FILTER = _MacCtrlFoldFilter(app)
    app.installEventFilter(_CTRL_FOLD_FILTER)


class ListBridge(QObject):
    """読み取りスレッド → メインスレッドへ結果を渡す口(Qt はスレッドを跨いで触れない)。"""

    finished = Signal(object)
    # 書庫の展開: 進み具合 (済んだ数, 全体, 名前) と、終わったとき (ExtractResult)。
    progress = Signal(object)
    extracted = Signal(object)
    # F7 のコンテキストメニュー(子プロセス)が終わったとき。値は終了コード。
    context_done = Signal(object)
    box_open_done = Signal(object)      # (パス, 子の終了コード)
    # ドライブのラベル・容量が読めたとき。(根, 種類 "label"|"space", 値)。
    drive_info = Signal(object)
    # プレビューの中身ができたとき。(要求番号, 結果)。
    preview_ready = Signal(object)
    # ハッシュの計算が終わったとき。[(パス, 名前, ハッシュ or None, エラー文字列 or "")]。
    hashed = Signal(object)
    # フォルダ構成(C→I)のツリーができたとき。(根, 行の一覧 or None, エラー文字列)。
    tree_built = Signal(object)
    # 転送キュー: 裏のスレッドで終わった転送の (op, result) を戻す。
    op_done = Signal(object)
    # フォルダの自動監視(外部で中身が変わったら再読込)の結果。
    folder_watch = Signal(object)
    # Shift+F5 の更新: fetch して調べた結果 / pull の結果。
    update_checked = Signal(object)
    update_pulled = Signal(object)
    # Shift+F5 の ZIP 更新: ZIP を見て計画した結果 / 適用した結果。
    zip_checked = Signal(object)
    zip_applied = Signal(object)
    # 版の連番(git log)が数え終わったとき。filer_update.git_version の結果 or None。
    version_ready = Signal(object)
    # 写真の★が読めたとき (side, 世代, [(photo_key, PhotoMeta or None)])。
    photo_meta = Signal(object)
    # ★・キーワードを書き終えたとき (書き込みの番号, 結果の一覧 or None, エラー文字列)。
    photo_written = Signal(object)
    journal_replayed = Signal(object)   # 起動時の変更記録の再生結果({キー: PhotoMeta})
    # 合計ファイルサイズ(I / Shift+I): 途中経過 (番号, 数えた件数) と、終わったとき
    # (番号, core.SizeTally or None, エラー文字列)。
    size_progress = Signal(object)
    size_done = Signal(object)


# ---------------------------------------------------------------
# 片方の窓
# ---------------------------------------------------------------
class Pane(QWidget):
    def __init__(self, window, side: str):
        super().__init__(window)
        self.window_ = window
        self.side = side
        self.colors = window.colors
        self.path = None
        self.all_entries = []      # マスク前(".." を含まない)
        self.entries = []          # 表示中(".." を含む)
        self.marks = set()
        self.mask_text = core.DEFAULT_MASK
        self.patterns = []
        self.history = core.FolderHistory()
        # 並べ方は窓ごと(あふｗと同じ)。前回の設定を引き継ぐ。
        self.sort = core.normalize_sort(_section(window.app_settings).get(f"{side}_sort"))
        self.loading = False
        self.request_id = 0
        self.isearch_text = None   # None ならインクリメンタルサーチ中ではない
        # 書庫の中を見ているときは (書庫ファイル, 中のパス)。ふつうのフォルダなら None。
        # path の方は D:\x\foo.zip\sub の形で、履歴・O・H などはこちらを通す。
        self.archive = None
        # ライブ絞り込み(/)。語は空白区切りで AND。
        self.live_filter = ""
        self.live_words = []
        self._pending_filter = ""
        # 一時置き場(T)。パスの一覧を1つの一覧として出す。stash_from は
        # 置き場を開く前にいたフォルダ(T でもう一度押すと戻る)。
        self.stash = False
        self.stash_from = None
        # フォルダ/ファイル履歴(Shift+H)。よく行くフォルダ(frecency)と最近の
        # ファイルを1つの一覧に出す。項目の名前は一時置き場と同じくフルパス。
        # hist_rows は絞り込み前の行(core.merge_history_rows の結果)、hist_meta は
        # {パス(normcase): 行}。並びは時刻の新しい順で固定(窓の並べ方は効かせない)。
        self.hist = False
        self.hist_from = None
        self.hist_rows = []
        self.hist_meta = {}
        self.hist_kind = "all"     # all / folder / file(段のチップ)
        self.hist_period = 30      # 期間の日数(段のチップ)
        self.hist_partial = False  # 走査が時間予算で打ち切られた
        self.hist_loading = False
        self.hist_cancel = None
        # フラット表示(Alt+B)。いまのフォルダ以下のファイルを1つの一覧に。
        self.flat = False
        self.flat_loading = False
        self.flat_cancel = None
        self.flat_count = 0
        # 文字列検索(G)。結果はフラット表示の形で出す。grep_query が検索語、
        # grep_matches は {相対パス: (ヒット行数, 最初のヒット行)}。
        self.grep_query = None
        self.grep_case = False
        # 自動監視の基準にしたフォルダの指紋(core.folder_signature)。
        # None の間は「まだ基準が無い」。フォルダを移るたびに捨てる。
        self.watch_signature = None
        self.grep_matches = {}
        self.grep_loading = False
        self.grep_cancel = None
        self.grep_count = 0
        # Everything 検索(Shift+F)。結果はフラット表示の形で出す(フラット表示・文字列検索と
        # 同じ一覧の仕組みをそのまま使う)。es_query が検索語、es_all は「全体から探した」か、
        # es_status は "done" / "limit"(上限で打ち切った)。
        self.es_query = None
        self.es_all = False
        self.es_loading = False
        self.es_cancel = None
        self.es_status = "done"
        # 名前で検索(Shift+F → N)。配下を自前で歩いて名前で絞り、結果はフラット表示の形で
        # 出す。ns_mode は "partial" / "exact" / "regex"(core.NAME_MODES)。
        self.ns_query = None
        self.ns_mode = "partial"
        self.ns_loading = False
        self.ns_cancel = None
        self.ns_status = "done"
        self.ns_count = 0
        # 結果の並び("path" = パス順で窓の並べ方に従う / "name" = ファイル名順)。
        # 検索を始めるたびに窓の前回値(window_.name_search_sort)を取り込む。
        self.ns_sort = "path"
        # ★写真抽出(Shift+F → P)。配下の写真のうち★1以上をフラット表示の形で並べる(写真フォルダ
        # モードを強制。窓の下の★の範囲スライダーとは AND)。pick_root は抽出した根(表示中だけ。
        # 抜けたら None)。集めている間は pick_phase が "scan"(写真を探す) / "read"(★を読む)で、
        # 進み具合は pick_count(見つけた数)・pick_read / pick_total(★を読んだ数 / 読む数)。
        self.pick_root = None
        self.pick_loading = False
        self.pick_cancel = None
        self.pick_phase = "scan"
        self.pick_count = 0
        self.pick_read = 0
        self.pick_total = 0
        self._pick_started = 0.0        # 抽出の所要時間(完了ログに出す)の起点
        # 写真フォルダモード(★の列と★の範囲の段)。photo_override は Shift+Z の手動切り替え
        # ("auto" / "on" / "off")で、別のフォルダへ移ったら "auto" に戻る(保存しない)。
        self.photo_override = "auto"
        self.photo_mode = False
        # ★のキャッシュ(photo_key → PhotoMeta。読めなかったものは None)。フォルダを移ったら
        # 捨て、世代(photo_gen)を進めて、まだ届いていない古い読み取りの結果も捨てる。
        self.photo_meta = {}
        self.photo_gen = 0
        self._photo_requested = set()
        # 読みに行ったときの更新日時(photo_key → mtime)。一覧を読み直して日時が変わって
        # いたら読み直す(エクスプローラーで★を変えたときなど)。ExifTool は日時を保つので、
        # あっふ・PhotoCuller の書き込みは変更記録と書いた結果で直す。
        self._photo_mtimes = {}
        self._photo_cancel = threading.Event()
        # ★の列の読み取りの進み具合(中央表示用)。_photo_read_pending はまだ届いて
        # いないキー、_photo_read_total は読み始めた総数。1秒以上かかったときだけ出す。
        self._photo_read_pending = set()
        self._photo_read_total = 0
        self._photo_progress_timer = QTimer(self)
        self._photo_progress_timer.setSingleShot(True)
        self._photo_progress_timer.setInterval(1000)
        self._photo_progress_timer.timeout.connect(self._show_photo_progress)
        self._photo_scan_src = None     # 写真の数を数えた一覧(同じなら数え直さない)
        self._photo_auto = False
        self._photo_keys = {}           # photo_key → 名前(一覧にある写真)
        # ★の絞り込み。状態は下部の★の範囲スライダーの値 rating_range (lo, hi) だけで、
        # rating_node はそれを式(photometa.config.range_expr)にして解析した木(すべてなら
        # None)。窓ごとに持ち、フォルダを移っても保つ(写真フォルダモードでないフォルダでは
        # 効かせないだけで、写真フォルダへ戻ればまた効く)。解くのは段の ✕ と :(マスク解除)。
        # 保存はしない(起動し直せば「すべて」)。
        self.rating_range = (photo_config.RATING_MIN, photo_config.RATING_MAX)
        self.rating_keywords: set[str] = set()   # キーワードの絞り込み(段のチップ。AND)
        self.rating_node = None
        # 写真の枚数(★の絞り込みを掛ける前 / 掛けた後)。下部の段の「表示 12 / 340枚」
        self.photo_total = 0
        self.photo_shown = 0

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self.pane_font = QFont(window.list_font)
        self.pane_font.setPointSize(window.pane_font_sizes[side])
        # 上の2行(あふｗと同じ): 1行目はパスとマスク、2行目はドライブのラベル。
        self.header = QLabel()
        self.header.setTextFormat(Qt.PlainText)
        self.header.setContentsMargins(4, 0, 4, 0)
        layout.addWidget(self.header)
        self.header2 = QLabel()
        self.header2.setTextFormat(Qt.PlainText)
        self.header2.setContentsMargins(4, 0, 4, 0)
        layout.addWidget(self.header2)

        self.model = FileModel(self)
        self.view = FileView(self)
        self.view.setModel(self.model)
        self.view.setItemDelegate(RowDelegate(self))
        self.view.setSelectionMode(QAbstractItemView.NoSelection)
        self.view.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.view.setShowGrid(False)
        self.view.setWordWrap(False)
        self.view.setTabKeyNavigation(False)
        # クリックではフォーカスを取らない(取ると focusIn で押した側の窓がアクティブに
        # なってしまう)。フォーカスはキー操作と mousePressEvent が明示的に渡す。
        self.view.setFocusPolicy(Qt.TabFocus)
        # 横には流さない。入りきらないときは fit_columns が列を減らす。
        self.view.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        # 縦は、ファイルが多くて入りきらないときだけバーを出す(あふｗと同じ)。
        self.view.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.view.verticalHeader().hide()
        self.view.horizontalHeader().hide()
        self.view.verticalHeader().setSectionResizeMode(QHeaderView.Fixed)
        header = self.view.horizontalHeader()
        header.setSectionResizeMode(COL_NAME, QHeaderView.Stretch)
        for col in (COL_EXT, COL_RATING, COL_SIZE, COL_DATE):
            header.setSectionResizeMode(col, QHeaderView.Fixed)
        header.hideSection(COL_RATING)
        layout.addWidget(self.view, 1)

        # ★の読み取りの進み具合(一覧の真ん中に出す)。長い読み取りのときだけ出す。
        self.read_progress = _ReadProgress(window.colors, window.list_font, self)

        # ★の範囲の段(写真フォルダモードのときだけ。一覧の真下)。この窓の
        # ★の範囲・枚数を出し、操作もこの窓にだけ掛かる。ドラッグ中は間引いて掛ける。
        self.rating_bar = filer_rating_bar.RatingBar(window.colors, window.log_font, self)
        self.rating_bar.pressed.connect(self._on_rating_bar_pressed)
        self.rating_bar.range_changed.connect(self._on_rating_slider)
        self.rating_bar.released.connect(self._flush_rating_slider)
        self.rating_bar.clear_requested.connect(self._on_rating_clear)
        self.rating_bar.keyword_toggled.connect(self._on_rating_keyword)
        self.rating_bar.hide()
        layout.addWidget(self.rating_bar)
        # 履歴の絞り込みの段(Shift+H の履歴表示のときだけ。一覧の真下)。
        self.history_bar = filer_history_bar.HistoryBar(window.colors, window.log_font, self)
        self.history_bar.pressed.connect(self._on_history_bar_pressed)
        self.history_bar.filter_changed.connect(self._on_history_filter)
        self.history_bar.close_requested.connect(self._on_history_close)
        self.history_bar.hide()
        layout.addWidget(self.history_bar)
        # 名前で検索の結果の並びを切り替える段(結果を表示している間だけ。一覧の真下)。
        self.ns_sort_bar = QWidget(self)
        ns_bar_layout = QHBoxLayout(self.ns_sort_bar)
        ns_bar_layout.setContentsMargins(6, 2, 6, 2)
        ns_bar_layout.setSpacing(4)
        ns_label = QLabel("並び:", self.ns_sort_bar)
        ns_label.setFont(window.log_font)
        ns_bar_layout.addWidget(ns_label)
        self.ns_sort_buttons = {}
        for value, label in core.NAME_SEARCH_SORT_LABELS.items():
            button = QPushButton(label, self.ns_sort_bar)
            button.setCheckable(True)
            button.setFocusPolicy(Qt.NoFocus)
            button.setFont(window.log_font)
            button.clicked.connect(
                lambda _checked=False, v=value: self._on_ns_sort_clicked(v))
            ns_bar_layout.addWidget(button)
            self.ns_sort_buttons[value] = button
        ns_bar_layout.addStretch(1)
        self.ns_sort_bar.hide()
        layout.addWidget(self.ns_sort_bar)
        self._rating_pending = None     # まだ掛けていないスライダーの値 (lo, hi)
        self._rating_timer = QTimer(self)
        self._rating_timer.setSingleShot(True)
        self._rating_timer.setInterval(RATING_SLIDER_MS)
        self._rating_timer.timeout.connect(self._flush_rating_slider)

        # ライブ絞り込みの入力欄(/ で出る)。窓の下の行のすぐ上。
        self.filter_edit = QLineEdit(self)
        self.filter_edit.setPlaceholderText("絞り込み（空白区切りで AND。Enter 確定 / Esc 解除）")
        self.filter_edit.setStyleSheet(
            f"background-color: {window.colors['background']}; color: {window.colors['isearch']};"
            f" border: 1px solid {window.colors['header_active']};")
        self.filter_edit.textChanged.connect(self._on_filter_text)
        self.filter_edit.installEventFilter(self)
        self.filter_edit.hide()
        layout.addWidget(self.filter_edit)
        self._filter_timer = QTimer(self)
        self._filter_timer.setSingleShot(True)
        self._filter_timer.timeout.connect(self._apply_pending_filter)
        self._flat_timer = QTimer(self)
        self._flat_timer.timeout.connect(self._tick_flat)

        self.footer = QLabel()
        self.footer.setTextFormat(Qt.PlainText)
        self.footer.setContentsMargins(4, 0, 4, 0)
        self.footer.setAlignment(Qt.AlignCenter)   # あふｗは窓の下の行を中央に出す
        layout.addWidget(self.footer)
        self.model.rating_text = self.rating_text
        self.model.rating_badge = self.rating_badge
        # QLabel は既定だと文字列の幅を最小幅にする。深いパスを開くと窓がそれより狭く
        # できなくなり、左右の境界も動かせなくなるので、横幅は文字に合わせない。
        for label in (self.header, self.header2, self.footer):
            label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.apply_font(self.pane_font)
        self.apply_style()

    def apply_font(self, font) -> None:
        """一覧の字を差し替える。行の高さと列の幅も字に合わせて測り直す
        (Shift/Ctrl+↑↓ の拡大縮小で、行が重なったり列が欠けたりしないように)。"""
        self.pane_font = QFont(font)
        self.view.setFont(self.pane_font)
        # 上のパス行・2行目(ラベル)・下の行は固定の字(10pt)。一覧の拡大縮小に
        # 連動させない(2026-10-29 要望。あふｗも小さい字で出す)。高さは字の高さちょうど。
        small = self.window_.log_font
        for widget in (self.header, self.header2, self.footer):
            widget.setFont(small)
            widget.setFixedHeight(QFontMetrics(small).height())
        fm = QFontMetrics(self.pane_font)
        # 行の高さは字の高さちょうど(あふｗと同じく行間を空けない)。Qt の行は既定で
        # 字より数px高く、一覧が間延びして見える。最小の高さも外しておかないと縮まない。
        header = self.view.verticalHeader()
        header.setMinimumSectionSize(1)
        row_height = fm.height()
        if sys.platform == "darwin":
            # Windows の MS ゴシックは「字の高さ = ピクセル換算の字の大きさ」(10pt→13px)。
            # Menlo は同じ大きさでも2px高いので、Windows の行の高さに合わせる。
            row_height = min(row_height, max(1, round(self.pane_font.pointSizeF() * 96 / 72)))
        row_height += filer_look.row_padding(self.window_.theme, row_height)
        header.setDefaultSectionSize(row_height)
        # 列の幅の見本の字。字ごとに幅の違うフォントで M を使うと広すぎる
        wide = self._wide_char = "0" if filer_look.is_modern(self.window_.theme) else "M"
        self._col_widths = {
            col: fm.horizontalAdvance(sample) + 8
            for col, sample in ((COL_EXT, "." + wide * 5), (COL_SIZE, "9,999,999,999 "),
                                (COL_DATE, "26/10/23 12:34:56 "))}
        self._col_widths[COL_RATING] = self._rating_col_width(fm)
        self._name_min = (fm.horizontalAdvance(wide * 12)
                          + filer_look.icon_width(self.window_.theme, fm.height()))
        self.fit_columns()
        self._fit_ext_column()

    def _fit_ext_column(self) -> None:
        """拡張子の列は、そのフォルダで一番長い拡張子が欠けずに入る幅にする。

        あふｗと同じく、長いときは名前の側を削って拡張子は必ず見せる。
        固定の見本 ".MMMMM" の幅では、.safetensors のような長い拡張子が
        … で省かれてしまう。上限だけ付け、病的に長いものは従来どおり省く。"""
        widths = getattr(self, "_col_widths", None)
        entries = getattr(self, "entries", None)
        if not widths or not entries:
            return
        fm = QFontMetrics(self.pane_font)
        need = fm.horizontalAdvance("." + self._wide_char * 5) + 8
        cap = fm.horizontalAdvance(self._wide_char * 24) + 8
        for entry in entries:
            if entry.is_parent:
                continue
            ext = core.split_name(entry)[1]
            if ext:
                need = max(need, fm.horizontalAdvance(f".{ext}") + 8)
                if need >= cap:
                    need = cap
                    break
        if widths[COL_EXT] != need:
            widths[COL_EXT] = need
            self.fit_columns()

    def _rating_col_width(self, _fm=None) -> int:
        """★の列の幅。一番長いバッジ(RATING_BADGE_PX の字で測る)と ✓ が入る幅。"""
        cfg = self.window_.photo_config
        small = QFontMetrics(rating_badge_font(self.pane_font))
        labels = [" ".join(t for t in b if t) for b in (
            photo_config.rating_badge(r, cfg)
            for r in range(photo_config.RATING_MIN, photo_config.RATING_MAX + 1)) if b]
        badge = max(small.horizontalAdvance(t) for t in labels) + 2 * RATING_BADGE_PAD
        return 4 + badge + 2 + small.horizontalAdvance(RATING_DONE_MARK) + 6

    def update_rating_col_width(self) -> None:
        """設定を読み直したとき: ★の列の幅を測り直す。"""
        widths = getattr(self, "_col_widths", None)
        if widths:
            widths[COL_RATING] = self._rating_col_width(QFontMetrics(self.pane_font))
            self.fit_columns()

    def fit_columns(self) -> None:
        """列の幅を窓に合わせる。名前の列が狭くなりすぎるなら、日時 → サイズ → ★ → 拡張子の
        順に列を隠す(境界を寄せたり字を大きくしたりしたときに、名前が読めなくなって
        横スクロールが出るのを防ぐ)。★の列は写真フォルダモードのときだけ出す。"""
        widths = getattr(self, "_col_widths", None)
        if not widths:
            return
        header = self.view.horizontalHeader()
        available = self.view.viewport().width()
        shown = [COL_EXT] + ([COL_RATING] if getattr(self, "photo_mode", False) else [])             + [COL_SIZE, COL_DATE]
        while shown and available - sum(widths[c] for c in shown) < self._name_min:
            shown.pop()
        for col in (COL_EXT, COL_RATING, COL_SIZE, COL_DATE):
            if col in shown:
                header.showSection(col)
                header.resizeSection(col, widths[col])
            else:
                header.hideSection(col)
        self.view.viewport().update()

    # --- 見た目 ---
    def is_active(self) -> bool:
        return self.window_.active_side == self.side

    def apply_style(self) -> None:
        c = self.colors
        active = self.is_active()
        # 一時置き場の表示中は地の色を変えて、通常のフォルダと一目で見分ける。
        background = c["stash_background"] if self.stash else c["background"]
        header_style = (
            f"background-color: {c['header_active'] if active else c['header_inactive']};"
            f" color: {c['header_active_text'] if active else c['header_inactive_text']};")
        self.header.setStyleSheet(header_style)
        self.header2.setStyleSheet(header_style)
        border = c["header_active"] if active else c["header_inactive"]
        self.view.setStyleSheet(
            f"QTableView {{ background-color: {background}; color: {c['text']};"
            f" border: 2px solid {border}; }}"
            # 縦スクロールバーは濃紺の地でも見える色で(素のままだと地に埋もれる)。
            f" QScrollBar:vertical {{ background-color: {background}; width: 12px;"
            f" margin: 0px; }}"
            f" QScrollBar::handle:vertical {{ min-height: 24px; background-color:"
            + (f" {c['cursor_inactive']}; border-radius: 4px; margin: 0px 2px; }}"
               if filer_look.is_modern(self.window_.theme) else " #54687f; }") +
            f" QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical"
            f" {{ height: 0px; }}"
            f" QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical"
            f" {{ background-color: transparent; }}")
        self.footer.setStyleSheet(
            f"background-color: {background}; color: {c['footer_text']};")
        if hasattr(self, "read_progress"):
            self.read_progress.apply_colors(c)
        self.update_header()
        self.view.viewport().update()

    def text_color(self, entry, column: int, marked: bool = False) -> str:
        """1つの欄の字の色。ファイルの種類(フォルダ/システム/隠し/読み込み専用/通常)で
        決まり、拡張子の列だけは拡張子別表示色(filer.ext_colors)を重ねる。属性色の行
        (隠し等)やフォルダには拡張子の色を付けない。行の色分けルール
        (filer.row_color_rules)に一致すれば、拡張子と★以外の列はその色が勝つ。
        マーク行でも変えない(filer.colors の mark_text を書いたときだけそれにする)。"""
        colors = self.colors
        if marked and colors.get("mark_text"):
            return colors["mark_text"]
        kind = entry.color_kind if entry is not None else "text"
        color = colors.get(kind) or colors["text"]
        if column == COL_EXT:
            color = core.ext_color_for(entry, self.window_.ext_color_map) or color
        elif column == COL_RATING:
            meta = self.meta_of(entry)
            if meta is not None:
                color = colors.get(rating_color_key(meta.rating)) or color
        else:
            # 行の色分けルール(filer.row_color_rules)。種類の色より優先する
            # (本人が条件を書いて指定した色なので)。拡張子の列は拡張子別
            # 表示色、★の列は★の色がそれぞれ専門なので、そちらに譲る
            ruled = core.row_color_for(entry, self.window_.row_color_rules)
            if ruled:
                color = ruled
            elif (filer_look.is_modern(self.window_.theme) and kind == "text"
                  and column in (COL_SIZE, COL_DATE)):
                color = colors["footer_text"]   # 大きさと日時は控えめに(名前を目立たせる)
        if filer_look.is_modern(self.window_.theme):
            color = filer_look.readable(color, colors["mark"] if marked else colors["background"])
        return color

    def drive_root(self):
        """この窓のドライブの根(書庫の中なら書庫のあるドライブ)。"""
        return core.drive_root(self.archive[0] if self.archive is not None else self.path)

    def update_header(self) -> None:
        if not hasattr(self, "header2"):
            return
        # 1行目: "C:\Program Files\ *.*"(あふｗと同じく、パスの末尾に \ と空白とマスク)。
        if self.hist:
            text = f"フォルダ/ファイル履歴 {self.mask_text}"
            if self.hist_partial:
                text += "   [走査を打ち切ったため一部のみ]"
        elif self.stash:
            text = f"一時置き場 {self.mask_text}"
        elif self.path:
            sep = "/" if sys.platform == "darwin" else "\\"
            text = self.path if self.path.endswith(sep) else self.path + sep
            text += f" {self.mask_text}"
        else:
            text = "(読み込み中)"
        if self.photo_mode:
            text = "📷 " + text
        if self.pick_root is not None or self.pick_loading:
            text += "   [★写真抽出]"
        elif self.es_query is not None or self.es_loading:
            scope = "全体" if self.es_all else "以下"
            text += f"   [Everything({scope}): {self.es_query or ''}]"
        elif self.ns_query is not None or self.ns_loading:
            mode = core.NAME_MODE_LABELS.get(self.ns_mode, "")
            text += f"   [名前検索({mode}): {self.ns_query or ''}]"
        elif self.grep_query is not None or self.grep_loading:
            text += f"   [検索: {self.grep_query or ''}]"
        elif self.flat or self.flat_loading:
            text += "   [フラット]"
        if self.live_filter:
            text += f"   [絞込: {self.live_filter}]"
        if self.sort != core.DEFAULT_SORT:
            arrow = "↓" if self.sort["descending"] else "↑"
            text += f"   ({core.SORT_LABELS[self.sort['kind']]}{arrow})"
        # Shift+Z で隠しているものがあることを小さく出す(見えないものがあると気付けるように)。
        hidden_kinds = [label for label, shown in (("隠", self.window_.show_hidden),
                                                   ("シ", self.window_.show_system)) if not shown]
        if hidden_kinds:
            text += f"   〈{'/'.join(hidden_kinds)} 非表示〉"
        if self.loading:
            text += "   …"
        self.header.setText(text)
        # 2行目: ドライブのラベル(読み取りは別スレッド。まだなら空)。★の絞り込みは
        # 下の★の範囲の段に出す。
        self.header2.setText(self.window_.drive_label_text(self.drive_root()))
        self.update_ns_sort_bar()

    def update_footer(self) -> None:
        if not hasattr(self, "footer"):
            return  # 組み立ての途中(ビューを作った時点で currentChanged が飛ぶ)
        dirs, files = core.count_dirs_files(self.entries)
        count, total = core.marks_summary(self.entries, self.marks)
        if self.hist:
            if self.hist_loading:
                text = "履歴を集めています…"
            else:
                text = f"履歴 {dirs + files}件（フォルダ {dirs}・ファイル {files}）"
                if self.hist_partial:
                    text += "   ※走査を打ち切ったため一部のみ表示"
                if count:
                    text += f"   Mark {count} ({total:,})"
        elif self.stash:
            size = sum(e.size for e in self.entries if not e.is_dir)
            text = f"一時置き場 {dirs + files}件   {size:,} bytes"
            if count:
                text += f"   Mark {count} ({total:,})"
        elif self.pick_loading:
            if self.pick_phase == "read":
                text = (f"★を読んでいます… {self.pick_read:,} / {self.pick_total:,}（Esc で中止）"
                        f"　{PICK_READ_NOTE}")
            else:
                text = f"写真を探しています… {self.pick_count:,}枚（Esc で中止）"
        elif self.pick_root is not None:
            size = sum(e.size for e in self.entries if not e.is_dir)
            text = core.pick_footer_text(self.pick_root, self.photo_shown, self.photo_total,
                                         size, count, total)
        elif self.es_loading:
            text = "Everything で検索中（Esc で中止）"
        elif self.es_query is not None:
            size = sum(e.size for e in self.entries if not e.is_dir)
            text = f"Everything「{self.es_query}」 {dirs + files}件"
            if self.es_status == "limit":
                text += "（上限で打ち切り）"
            text += f"   {size:,} bytes"
            if count:
                text += f"   Mark {count} ({total:,})"
        elif self.grep_loading:
            text = f"検索中 {self.grep_count:,}ファイル走査（Esc で中止）"
        elif self.grep_query is not None:
            lines = sum(c for c, _ in self.grep_matches.values())
            size = sum(e.size for e in self.entries if not e.is_dir)
            text = f"検索「{self.grep_query}」 {files}件 / {lines:,}行ヒット   {size:,} bytes"
            if count:
                text += f"   Mark {count} ({total:,})"
        elif self.ns_loading:
            text = f"名前で検索中 {self.ns_count:,}件ヒット（Esc で中止）"
        elif self.ns_query is not None:
            size = sum(e.size for e in self.entries if not e.is_dir)
            mode = core.NAME_MODE_LABELS.get(self.ns_mode, "")
            text = f"名前検索「{self.ns_query}」（{mode}） {dirs + files}件"
            if self.ns_status == "limit":
                text += "（上限で打ち切り）"
            text += f"   {size:,} bytes"
            if count:
                text += f"   Mark {count} ({total:,})"
        elif self.flat_loading:
            text = f"収集中 {self.flat_count:,}件（Esc で中止）"
        elif self.flat:
            size = sum(e.size for e in self.entries if not e.is_dir)
            text = core.flat_footer_text(files, size, count, total)
        else:
            space = None
            if self.archive is None:
                space = self.window_.drive_space(self.drive_root())
            text = core.footer_text(dirs, files, *(space or (None, None)),
                                    mark_count=count, mark_bytes=total)
        background = self.colors["stash_background"] if self.stash else self.colors["background"]
        if self.isearch_text is not None:
            text += f"   検索: {self.isearch_text}_"
            self.footer.setStyleSheet(
                f"background-color: {background}; color: {self.colors['isearch']};")
        else:
            self.footer.setStyleSheet(
                f"background-color: {background};"
                f" color: {self.colors['footer_text']};")
        self.footer.setText(text)

    # --- カーソル ---
    def cursor_row(self) -> int:
        return self.view.currentIndex().row()

    def cursor_entry(self):
        row = self.cursor_row()
        return self.entries[row] if 0 <= row < len(self.entries) else None

    def set_cursor(self, row: int) -> None:
        if not self.entries:
            return
        row = max(0, min(row, len(self.entries) - 1))
        index = self.model.index(row, 0)
        self.view.selectionModel().setCurrentIndex(index, QItemSelectionModel.NoUpdate)
        self.view.scrollTo(index)

    def keep_cursor_visible(self) -> None:
        """カーソル行が画面の外なら、画面に全部見えている行のうち近い端の行へ移す。
        画面の中にあるなら動かさない(ホイール用)。"""
        if not self.entries:
            return
        viewport = self.view.viewport().rect()
        first = self.view.rowAt(0)
        last = self.view.rowAt(viewport.height() - 1)
        if first < 0:
            return
        if last < 0:  # 一覧が画面より短い
            last = len(self.entries) - 1
        rows = [row for row in range(first, last + 1)
                if viewport.contains(self.view.visualRect(self.model.index(row, 0)))]
        if not rows:
            return
        row = self.cursor_row()
        if row < rows[0]:
            self.set_cursor(rows[0])
        elif row > rows[-1]:
            self.set_cursor(rows[-1])

    def page_rows(self) -> int:
        height = self.view.verticalHeader().defaultSectionSize() or 1
        return max(1, self.view.viewport().height() // height - 1)

    def targets(self) -> list:
        return core.pick_targets(self.entries, self.marks, self.cursor_row())

    def target_paths(self) -> list:
        return [os.path.join(self.path, e.name) for e in self.targets()]

    def real_dir(self):
        """実在するフォルダ。書庫の中なら書庫ファイルのあるフォルダ。"""
        if self.archive is not None:
            return os.path.dirname(self.archive[0])
        return self.path

    # --- 一覧の読み込み ---
    def load(self, path: str, focus=None, history="visit", keep_marks=False,
             walk_up=False, on_fail=None) -> None:
        """path を別スレッドで読み、終わったら一覧を差し替える。

        history … "visit"(履歴に積む) / None(積まない。再読込) / ("back"|"forward", 直前のパス)
        on_fail … 読めなかったときに呼ぶ(起動時の復元で、次の候補へ回すため)。"""
        # ふつうの読み込みはフラット表示・検索結果・一時置き場・履歴を終える
        # (フォルダを移る・BS・O など)。
        self._stop_flat()
        self._stop_grep()
        self._stop_es()
        self._stop_pick()
        self._stop_name_search()
        self._stop_hist()
        self.hist_from = None
        was_stash = self.stash
        self.stash = False
        self.stash_from = None
        if was_stash:
            # 地の色を通常へ戻す。ここで戻しておかないと、緑のスタイルシートが
            # 残ったままになり、窓をクリック(アクティブ化)するまで直らない。
            self.apply_style()
        self.request_id += 1
        request = self.request_id
        self.loading = True
        self.update_header()
        # 書庫の一覧は大きいと時間がかかる(ネットワーク上の書庫もある)ので、見切りを長めに。
        # 書庫かどうかは字面だけで決める(ここは UI スレッドなので I/O をしない)。
        timeout = self.window_.list_timeout
        if filer_archive.looks_like_archive_path(path):
            timeout = max(timeout, self.window_.archive_timeout)
        timeout_ms = int(timeout * 1000)
        args = dict(path=path, focus=focus, history=history, keep_marks=keep_marks,
                    on_fail=on_fail)
        bridge = self.window_.bridge

        def worker():
            try:
                result = core.read_folder(path, focus, walk_up=walk_up)
                payload = (self.side, request, True, result, args)
            except Exception as e:  # noqa: BLE001  何が来ても結果として返す
                payload = (self.side, request, False, f"{type(e).__name__}: {e}", args)
            try:
                bridge.finished.emit(payload)
            except RuntimeError:
                pass  # 窓が先に閉じた

        threading.Thread(target=worker, daemon=True, name=f"filer-list-{self.side}").start()
        QTimer.singleShot(timeout_ms, lambda: self._on_timeout(
            request, path, on_fail, history, timeout))

    def _on_timeout(self, request, path, on_fail, history, timeout) -> None:
        try:
            if request != self.request_id or not self.loading:
                return
            # 以後この読み取りの結果が来ても捨てる(request_id を進めておく)。
            self.request_id += 1
            self.loading = False
            self.update_header()
            self.window_.log(f"応答がありません({timeout:g}秒): {path}")
            self._undo_history(history)
            if on_fail is not None:
                on_fail()
        except Exception:  # noqa: BLE001
            self.window_.log(f"エラー: {_log_exception('timeout')}")

    def _undo_history(self, history) -> None:
        if isinstance(history, tuple):
            direction, previous = history
            self.history.undo_step(direction, previous)

    def on_loaded(self, request, ok, result, args) -> None:
        if request != self.request_id:
            return  # 見切った後や、次の移動が始まった後に届いた古い結果
        self.loading = False
        if not ok:
            self.update_header()
            self.window_.log(f"開けません: {args['path']}  ({result})")
            self._undo_history(args["history"])
            if args["on_fail"] is not None:
                args["on_fail"]()
            return
        new_path, entries, focus, archive = result
        same = core.same_dir(self.path, new_path) if self.path else False
        if not same:
            # フォルダを移ったら、自動監視の指紋は旧フォルダのものなので捨てる
            # (次の監視で新しいフォルダの基準を取り直す)。
            self.watch_signature = None
        if archive is not None:
            archive_file, inner, skipped = archive
            entering = self.archive is None or not core.same_dir(self.archive[0], archive_file)
            if skipped and entering:
                # 書庫に入ったときに1回だけ知らせる(中を移動するたびには出さない)。
                self.window_.log(f"書庫: 危ないパスのエントリ {skipped}件を除外しました"
                                 "（.. や絶対パス。展開もしません）")
            self.archive = (archive_file, inner)
        else:
            self.archive = None
        previous_name = None
        previous_row = self.cursor_row()
        if same:
            entry = self.cursor_entry()
            previous_name = entry.name if entry is not None else None
        if not (same and args["keep_marks"]):
            self.marks = set()
        if not same:
            # フォルダを移ったらライブ絞り込みは解く(前のフォルダの語が残ると、何も
            # 無いように見えて混乱する)。写真フォルダモードの手動切り替えと★のキャッシュも
            # 捨てる。★の範囲(rating_range)は窓ごとに保つ。
            self.clear_live_filter(rebuild=False)
            self.reset_photo()
        self.last_load_moved = not same     # よく行くフォルダの記録は「移った」ときだけ
        self.path = new_path
        self.all_entries = entries
        self._rebuild()
        # カーソルの行き先: 指定の名前 > (再読込なら)元の名前 > (再読込なら)元の行 > 先頭
        target = self._row_of(focus) if focus else None
        if target is None and same:
            target = self._row_of(previous_name) if previous_name else None
            if target is None:
                target = previous_row
        self.set_cursor(target if target is not None else 0)
        history = args["history"]
        if history == "visit":
            self.history.visit(new_path)
        elif isinstance(history, tuple):
            # 戻る/進むは履歴の側を先に動かしてある。読めた場所に揃えるだけ。
            self.history.current = new_path
        self.window_.on_pane_loaded(self)
        self.update_header()
        self.update_footer()

    def _rebuild(self) -> None:
        """マスク・ライブ絞り込み・Shift+Z を掛け直して表示の並びを作る。

        マークは「まだ一覧にあるもの」だけ持ち越す。絞り込みで見えなくなったマークは
        消さずに持っておく(絞り込みを解けば戻る)。ただし操作の対象になるのは見えている
        マークだけ(pick_targets は表示中の項目から選ぶ)。見えないものまで消したり
        コピーしたりするのは事故の元なので、安全な側に倒した。"""
        win = self.window_
        shown = core.filter_attrs(self.all_entries, win.show_hidden, win.show_system)
        if self.hist:
            # 履歴は「時刻の新しい順」が並びそのものなので、窓の並べ方とマスクは
            # 効かせない(マスクはフォルダを眺めるためのもの)。ライブ絞り込みと
            # 段のチップ(種別・期間)だけを掛ける。
            now = time.time()
            visible = [e for e in core.live_filter_entries(shown, self.live_words)
                       if core.history_row_match(
                           self.hist_meta.get(core.history_key(e.name)),
                           self.hist_kind, self.hist_period, now)]
            self.photo_total = 0
            self.photo_shown = 0
            self.entries = visible
            self.model.set_entries(self.entries, self.marks)
            self._fit_ext_column()
            self.update_photo_mode()
            self.update_rating_bar()
            self.update_history_bar()
            self.update_ns_sort_bar()
            return
        masked = core.filter_entries(shown, self.patterns)
        filtered = core.live_filter_entries(masked, self.live_words)
        if self.ns_query is not None and not self.ns_loading and self.ns_sort == "name":
            # 名前で検索の結果を「名前順」にしたときだけ、窓の並べ方ではなく
            # ファイル名(相対パスの末尾)で並べる。
            visible = core.sort_name_search(filtered)
        else:
            visible = core.sort_entries(filtered, self.sort)
        names = {e.name for e in self.all_entries}
        self.marks = {m for m in self.marks if m in names}
        if self.pick_root is not None:
            # ★写真抽出の基準(★1以上)。R で★を外した写真は、ここで一覧から消える
            visible = [e for e in visible if self.pick_match(e)]
        self.photo_total = sum(1 for e in visible if self.is_photo_entry(e))
        # ★の範囲は写真フォルダモードのときだけ効かせる(写真以外は★で絞らない)
        if self.rating_node is not None and self._photo_mode_now():
            visible = [e for e in visible if e.is_dir or self.rating_match(e)]
            self.photo_shown = sum(1 for e in visible if self.is_photo_entry(e))
        else:
            self.photo_shown = self.photo_total
        parent = [] if (self.flat or self.stash or core.is_root(self.path)) else [core.PARENT_ENTRY]
        self.entries = parent + visible
        self.model.set_entries(self.entries, self.marks)
        self._fit_ext_column()
        self.update_photo_mode()
        self.update_rating_bar()
        self.update_history_bar()
        self.update_ns_sort_bar()

    def _row_of(self, name):
        if not name:
            return None
        folded = name.casefold()
        for row, e in enumerate(self.entries):
            if e.name.casefold() == folded:
                return row
        return None

    def reload(self, keep_marks=False, focus=None) -> None:
        if self.hist:
            self.show_history()
            return
        if self.stash:
            self.show_stash()
            return
        if self.pick_root is not None and self.path:
            self.load_pick(keep_marks=keep_marks)   # 抽出のまま集め直す(★は読んだものを使う)
            return
        if self.es_query is not None and self.path:
            self.load_everything(self.es_query, self.es_all, keep_marks=keep_marks)
            return
        if self.ns_query is not None and self.path:
            self.load_name_search(self.ns_query, self.ns_mode, keep_marks=keep_marks)
            return
        if self.grep_query is not None and self.path:
            self.load_grep(self.grep_query, self.grep_case, keep_marks=keep_marks)
            return
        if self.flat and self.path:
            self.load_flat(keep_marks=keep_marks)   # フラット表示のまま集め直す
            return
        if self.path:
            self.load(self.path, focus=focus, history=None, keep_marks=keep_marks, walk_up=True)

    # --- 一時置き場(T) ---
    def show_stash(self) -> None:
        """一時置き場をこの窓に出す。項目の名前はフルパス(コア側の注記参照)。

        置き場に登録されたパスをその場で stat し直すので、移動・削除された
        実体はここで落ちる(登録からも外し、ログに残す)。"""
        win = self.window_
        if not self.stash:
            self.stash_from = self.real_dir() if self.archive else self.path
        self._stop_flat()
        self._stop_grep()
        self._stop_es()
        self._stop_pick()
        self._stop_name_search()
        self.request_id += 1   # 進行中のフォルダ読み込みを無効化する
        self.loading = False
        entries, missing = core.stash_entries(win.stash_paths)
        if missing:
            win.remove_stash_paths(missing)
            win.log(f"一時置き場: 無くなっていた {len(missing)}件を登録から外しました")
        self.stash = True
        self.path = ""
        self.all_entries = entries
        self._rebuild()
        self.set_cursor(0)
        self.apply_style()
        self.update_header()
        self.update_footer()
        if self.is_active():
            win.update_status_bar()

    def close_stash(self) -> None:
        """置き場を閉じて、開く前にいたフォルダへ戻る。"""
        back = self.stash_from
        if back:
            # 後始末(フラグを落とす・地の色を戻す)は load 側に任せる。ここで
            # 先にフラグを落とすと、load の「置き場を終える」分岐(was_stash)が
            # 素通りして、地の色が緑のまま残る。N でフォルダへ移る経路は
            # 直に load を呼ぶので直っていたが、T で戻る経路はここを通る。
            self.load(back, history=None)
        else:
            self.stash = False
            self.stash_from = None
            self.apply_style()

    # --- フォルダ/ファイル履歴(Shift+H) ---
    def _stop_hist(self) -> None:
        if self.hist_cancel is not None:
            self.hist_cancel.set()
        self.hist_cancel = None
        self.hist = False
        self.hist_loading = False

    def show_history(self) -> None:
        """履歴をこの窓に出す。フォルダ行(frecency)と開いたファイルの記録は
        その場で並べ、走査対象フォルダの新しいファイルは別スレッドで集めて
        後から差し込む(先に出せる行だけでもすぐ見せるため)。項目の名前は
        フルパス(一時置き場と同じで、既存の操作がそのまま動く)。"""
        win = self.window_
        if not self.hist:
            self.hist_from = self.real_dir() if self.archive else self.path
        self._stop_flat()
        self._stop_grep()
        self._stop_es()
        self._stop_pick()
        self._stop_name_search()
        if self.stash:
            self.stash = False
            self.stash_from = None
            self.apply_style()
        self.request_id += 1
        request = self.request_id
        cancel = threading.Event()
        self.hist_cancel = cancel
        self.hist = True
        self.hist_loading = True
        self.loading = True
        self.hist_partial = False
        self.path = ""
        now = time.time()
        folder_rows = core.history_folder_rows(win.frecency, now)
        opened_rows = core.opened_file_rows(win.file_history, now)
        self._set_history_rows(core.merge_history_rows(folder_rows, opened_rows, []))
        self.set_cursor(0)
        self.update_header()
        self.update_footer()
        if self.is_active():
            win.update_status_bar()
        roots = core.history_scan_roots(win.frecency, now, core.downloads_folder(),
                                        win.history_folders)
        bridge = win.bridge

        def worker():
            try:
                scanned, partial = core.collect_history_files(roots, now, cancel=cancel)
                payload = (self.side, request, True,
                           (scanned, partial, folder_rows, opened_rows),
                           dict(path="", hist=True))
            except Exception as e:  # noqa: BLE001
                payload = (self.side, request, False, f"{type(e).__name__}: {e}",
                           dict(path="", hist=True))
            try:
                bridge.finished.emit(payload)
            except RuntimeError:
                pass

        threading.Thread(target=worker, daemon=True, name=f"filer-hist-{self.side}").start()
        self._flat_timer.start(200)

    def _set_history_rows(self, rows) -> None:
        """行の並びから一覧の項目を作る。開いたファイルの行(size が無いもの)は
        ここで stat し直し、消えていたものは記録からも外す(窓へ通知)。
        フォルダ行は実在しないものを出さないだけ(記録の掃除は frecency 側)。"""
        entries = []
        meta = {}
        missing_opened = []
        for row in rows:
            path = row["path"]
            if row["kind"] == "folder":
                if not os.path.isdir(path):
                    continue
                entry = core.Entry(path, True, 0, row["ts"], 0)
            else:
                size, attrs = row.get("size"), row.get("attrs")
                if size is None:
                    try:
                        st = os.stat(path)
                    except OSError:
                        missing_opened.append(path)
                        continue
                    size, attrs = st.st_size, getattr(st, "st_file_attributes", 0)
                entry = core.Entry(path, False, size, row["ts"], attrs)
            entries.append(entry)
            meta[core.history_key(path)] = row
        if missing_opened:
            self.window_.forget_opened_files(missing_opened)
        self.hist_rows = rows
        self.hist_meta = meta
        self.all_entries = entries
        self.marks = set()
        self._rebuild()

    def on_history_loaded(self, request, ok, result, args) -> None:
        if request != self.request_id or not self.hist:
            return
        self.loading = False
        self.hist_loading = False
        self.hist_cancel = None
        self._flat_timer.stop()
        if not ok:
            self.window_.log(f"履歴: 走査できません ({result})")
            self.update_header()
            self.update_footer()
            return
        scanned, partial, folder_rows, opened_rows = result
        self.hist_partial = partial
        current = self.cursor_entry()
        cursor_path = current.name if current is not None else None
        self._set_history_rows(core.merge_history_rows(folder_rows, opened_rows, scanned))
        if cursor_path:
            row = self._row_of(cursor_path)
            if row is not None:
                self.set_cursor(row)
        self.update_header()
        self.update_footer()
        if self.is_active():
            self.window_.update_status_bar()

    def cancel_history(self) -> None:
        """履歴の走査を止める。すでに出ている行(フォルダ・開いた記録)は残す。"""
        if self.hist_loading and self.hist_cancel is not None:
            self.hist_cancel.set()
            self.request_id += 1   # 走査結果の到着を無効化する
            self.hist_loading = False
            self.loading = False
            self.hist_partial = True
            self.update_header()
            self.update_footer()

    def close_history(self) -> None:
        """履歴を閉じて、開く前にいたフォルダへ戻る。"""
        back = self.hist_from
        if back:
            # 後始末(フラグを落とす)は load 側に任せる(close_stash と同じ理由)。
            self.load(back, history=None)
        else:
            self._stop_hist()
            self.hist_from = None

    def update_history_bar(self) -> None:
        """履歴の段をこの窓の状態に合わせる。履歴表示でなければ隠す。"""
        bar = getattr(self, "history_bar", None)
        if bar is None:
            return  # 組み立ての途中
        bar.setVisible(self.hist)
        if self.hist:
            bar.show_state(self.hist_kind, self.hist_period,
                           len(self.entries), len(self.hist_rows))

    def _on_history_bar_pressed(self) -> None:
        try:
            if not self.is_active():
                self.window_.activate(self.side)
        except Exception:  # noqa: BLE001  スロットで投げ切ると落ちる
            _log_exception("historyPress")

    def _on_history_filter(self, kind: str, period_days: int) -> None:
        self.hist_kind = kind
        self.hist_period = period_days
        self.refilter()

    def _on_history_close(self) -> None:
        self.close_history()

    # --- フラット表示(Alt+B) ---
    def _stop_flat(self) -> None:
        if self.flat_cancel is not None:
            self.flat_cancel.set()
        self.flat_cancel = None
        self.flat = False
        self.flat_loading = False

    def load_flat(self, keep_marks: bool = False) -> None:
        """いまのフォルダより下のファイルを別スレッドで集めて1つの一覧にする。
        集めている間は窓の下の行に件数を出し、Esc で中止できる(cancel_flat)。"""
        self._stop_es()
        self._stop_pick()
        if self.flat_cancel is not None:
            self.flat_cancel.set()
        self.request_id += 1
        request = self.request_id
        cancel = threading.Event()
        self.flat_cancel = cancel
        self.flat_loading = True
        self.loading = True
        self.flat_count = 0
        root = self.path
        win = self.window_
        args = dict(path=root, flat=True, keep_marks=keep_marks)
        bridge = win.bridge
        show_hidden, show_system = win.show_hidden, win.show_system

        def progress(count):
            self.flat_count = count

        def worker():
            try:
                entries, status = core.collect_flat(root, show_hidden, show_system,
                                                    win.flat_limit, cancel, progress)
                payload = (self.side, request, True, (entries, status), args)
            except Exception as e:  # noqa: BLE001
                payload = (self.side, request, False, f"{type(e).__name__}: {e}", args)
            try:
                bridge.finished.emit(payload)
            except RuntimeError:
                pass

        threading.Thread(target=worker, daemon=True, name=f"filer-flat-{self.side}").start()
        self._flat_timer.start(200)
        self.update_header()
        self.update_footer()

    def cancel_flat(self) -> None:
        if self.flat_loading and self.flat_cancel is not None:
            self.flat_cancel.set()

    def _tick_flat(self) -> None:
        try:
            if (self.flat_loading or self.grep_loading or self.es_loading
                    or self.ns_loading or self.pick_loading or self.hist_loading):
                self.update_footer()
                if self.pick_loading:
                    self._update_pick_progress()
            else:
                self._flat_timer.stop()
        except Exception:  # noqa: BLE001
            _log_exception("flatTick")

    def on_flat_loaded(self, request, ok, result, args) -> None:
        if request != self.request_id:
            return
        self.loading = False
        self.flat_loading = False
        self.flat_cancel = None
        self._flat_timer.stop()
        if not ok:
            self.window_.log(f"フラット表示: 集められません: {args['path']}  ({result})")
            self.flat = False
            self.update_header()
            self.update_footer()
            return
        entries, status = result
        if status == "cancel":
            self.window_.log("フラット表示: 中止しました")
            self.flat = False
            self.reload()
            return
        if status == "limit":
            self.window_.log(f"フラット表示: {len(entries):,}件で打ち切りました（多すぎるため）")
        if not args.get("keep_marks"):
            self.marks = set()
        self.flat = True
        self.all_entries = entries
        self._rebuild()
        self.set_cursor(0)
        self.update_header()
        self.update_footer()
        if self.is_active():
            self.window_.update_status_bar()

    # --- 文字列検索(G) ---
    def _stop_grep(self) -> None:
        if self.grep_cancel is not None:
            self.grep_cancel.set()
        self.grep_cancel = None
        self.grep_query = None
        self.grep_matches = {}
        self.grep_loading = False

    def load_grep(self, query: str, case_sensitive: bool = False,
                  keep_marks: bool = False) -> None:
        """いまのフォルダより下のファイルの中身から query を別スレッドで探し、
        ヒットしたファイルをフラット表示の形(相対パス名)で並べる。
        探している間は窓の下の行に走査数を出し、Esc で中止できる(cancel_grep)。"""
        self._stop_flat()
        self._stop_es()
        self._stop_pick()
        self._stop_name_search()
        if self.grep_cancel is not None:
            self.grep_cancel.set()
        self.request_id += 1
        request = self.request_id
        cancel = threading.Event()
        self.grep_cancel = cancel
        self.grep_query = query
        self.grep_case = case_sensitive
        self.grep_loading = True
        self.loading = True
        self.grep_count = 0
        root = self.path
        win = self.window_
        args = dict(path=root, grep=query, keep_marks=keep_marks)
        bridge = win.bridge
        show_hidden, show_system = win.show_hidden, win.show_system

        def progress(count):
            self.grep_count = count

        def worker():
            try:
                entries, matches, status = core.grep_files(
                    root, query, case_sensitive, show_hidden, show_system,
                    core.GREP_LIMIT, cancel, progress)
                payload = (self.side, request, True, (entries, matches, status), args)
            except Exception as e:  # noqa: BLE001
                payload = (self.side, request, False, f"{type(e).__name__}: {e}", args)
            try:
                bridge.finished.emit(payload)
            except RuntimeError:
                pass

        threading.Thread(target=worker, daemon=True, name=f"filer-grep-{self.side}").start()
        self._flat_timer.start(200)
        self.update_header()
        self.update_footer()

    def cancel_grep(self) -> None:
        if self.grep_loading and self.grep_cancel is not None:
            self.grep_cancel.set()

    def on_grep_loaded(self, request, ok, result, args) -> None:
        if request != self.request_id:
            return
        self.loading = False
        self.grep_loading = False
        self.grep_cancel = None
        self._flat_timer.stop()
        query = args["grep"]
        if not ok:
            self.window_.log(f"文字列検索: 探せません: {args['path']}  ({result})")
            self._stop_grep()
            self.update_header()
            self.update_footer()
            return
        entries, matches, status = result
        if status == "cancel":
            self.window_.log("文字列検索: 中止しました")
            self._stop_grep()
            self.reload()
            return
        if status == "limit":
            self.window_.log(f"文字列検索: {len(entries):,}件で打ち切りました（多すぎるため）")
        if not args.get("keep_marks"):
            self.marks = set()
        self.flat = True
        self.grep_matches = matches
        self.all_entries = entries
        self._rebuild()
        self.set_cursor(0)
        self.update_header()
        self.update_footer()
        if self.is_active():
            self.window_.update_status_bar()
        lines = sum(c for c, _ in matches.values())
        self.window_.log(f"文字列検索: 「{query}」 {len(entries)}件 / {lines:,}行ヒット")
        for e in entries[:50]:
            count, first = matches.get(e.name, (0, ""))
            if first:
                self.window_.log(f"  {e.name}（{count}行）: {first}")
        if len(entries) > 50:
            self.window_.log(f"  …ほか {len(entries) - 50}件")

    # --- Everything 検索(Shift+F) ---
    def _stop_es(self) -> None:
        if self.es_cancel is not None:
            self.es_cancel.set()
        self.es_cancel = None
        self.es_query = None
        self.es_loading = False
        self.es_status = "done"

    def load_everything(self, query: str, scope_all: bool = False,
                        keep_marks: bool = False) -> None:
        """es.exe で探し、結果をフラット表示の形で並べる(名前はこの窓のフォルダからの
        相対パス。全体から探したときに外のものはフルパス)。es.exe は別スレッドで待つ
        (UI を固めない)。Esc で中止できる(cancel_es)。"""
        win = self.window_
        es_argv = win.find_es()
        if es_argv is None:
            win.log(f"Everything検索: {filer_everything.NOT_FOUND_MESSAGE}")
            return
        self._stop_flat()
        self._stop_grep()
        self._stop_pick()
        self._stop_name_search()
        if self.es_cancel is not None:
            self.es_cancel.set()
        self.request_id += 1
        request = self.request_id
        cancel = threading.Event()
        self.es_cancel = cancel
        self.es_query = query
        self.es_all = bool(scope_all)
        self.es_loading = True
        self.loading = True
        root = self.path
        args = dict(path=root, everything=query, scope_all=self.es_all, keep_marks=keep_marks)
        bridge = win.bridge
        limit, timeout = win.es_limit, win.es_timeout

        def worker():
            try:
                found = filer_everything.run_search(
                    es_argv, query, None if scope_all else root, limit, timeout, cancel)
                entries, missing = filer_everything.to_entries(found.paths, root)
                payload = (self.side, request, True, (found, entries, missing), args)
            except Exception as e:  # noqa: BLE001
                payload = (self.side, request, False, f"{type(e).__name__}: {e}", args)
            try:
                bridge.finished.emit(payload)
            except RuntimeError:
                pass

        threading.Thread(target=worker, daemon=True, name=f"filer-es-{self.side}").start()
        self._flat_timer.start(200)
        self.update_header()
        self.update_footer()

    def cancel_es(self) -> None:
        if self.es_loading and self.es_cancel is not None:
            self.es_cancel.set()

    def on_es_loaded(self, request, ok, result, args) -> None:
        if request != self.request_id:
            return
        self.loading = False
        self.es_loading = False
        self.es_cancel = None
        self._flat_timer.stop()
        query = args["everything"]
        found = entries = None
        missing = 0
        if ok:
            found, entries, missing = result
        if not ok or found.status in ("error", "timeout", "cancel"):
            if not ok:
                self.window_.log(f"Everything検索: 探せません  ({result})")
            elif found.status == "cancel":
                self.window_.log("Everything検索: 中止しました")
            else:
                self.window_.log(f"Everything検索: {found.message}")
            # 通常の表示へ戻す(前の検索結果が出ていたら、それも片付ける)。
            self._stop_es()
            self.load(args["path"], history=None)
            return
        if not args.get("keep_marks"):
            self.marks = set()
        self.flat = True
        self.es_status = found.status
        self.all_entries = entries
        self._rebuild()
        self.set_cursor(0)
        self.update_header()
        self.update_footer()
        if self.is_active():
            self.window_.update_status_bar()
        scope = "全体" if args["scope_all"] else args["path"]
        text = f"Everything検索: 「{query}」 {len(entries)}件（範囲: {scope}）"
        if found.status == "limit":
            text += f"  ※{self.window_.es_limit:,}件で打ち切りました（語を足して絞ってください）"
        if missing:
            text += f"  ※索引にあって実在しない {missing}件は除きました"
        self.window_.log(text)

    # --- 名前で検索(Shift+F → N) ---
    def _stop_name_search(self) -> None:
        if self.ns_cancel is not None:
            self.ns_cancel.set()
        self.ns_cancel = None
        self.ns_query = None
        self.ns_loading = False
        self.ns_status = "done"

    def load_name_search(self, query: str, mode: str,
                         keep_marks: bool = False) -> None:
        """いまのフォルダより下のファイルを自前で歩いて名前で絞り、結果をフラット
        表示の形(相対パス名)で並べる。Everything は使わない。集めている間は窓の
        下の行にヒット件数を出し、Esc で中止できる(cancel_name_search)。"""
        self._stop_flat()
        self._stop_grep()
        self._stop_es()
        self._stop_pick()
        if self.ns_cancel is not None:
            self.ns_cancel.set()
        self.request_id += 1
        request = self.request_id
        cancel = threading.Event()
        self.ns_cancel = cancel
        self.ns_query = query
        self.ns_mode = mode
        self.ns_sort = self.window_.name_search_sort
        self.ns_loading = True
        self.loading = True
        self.ns_count = 0
        root = self.path
        win = self.window_
        args = dict(path=root, name_search=query, name_mode=mode,
                    keep_marks=keep_marks)
        bridge = win.bridge
        show_hidden, show_system = win.show_hidden, win.show_system

        def progress(count):
            self.ns_count = count

        def worker():
            try:
                match = core.build_name_matcher(query, mode)
                entries, status = core.collect_name_search(
                    root, match, show_hidden, show_system,
                    core.NAME_SEARCH_LIMIT, cancel, progress)
                payload = (self.side, request, True, (entries, status), args)
            except Exception as e:  # noqa: BLE001
                payload = (self.side, request, False, f"{type(e).__name__}: {e}", args)
            try:
                bridge.finished.emit(payload)
            except RuntimeError:
                pass

        threading.Thread(target=worker, daemon=True,
                         name=f"filer-name-{self.side}").start()
        self._flat_timer.start(200)
        self.update_header()
        self.update_footer()

    def cancel_name_search(self) -> None:
        if self.ns_loading and self.ns_cancel is not None:
            self.ns_cancel.set()

    def on_name_loaded(self, request, ok, result, args) -> None:
        if request != self.request_id:
            return
        self.loading = False
        self.ns_loading = False
        self.ns_cancel = None
        self._flat_timer.stop()
        query = args["name_search"]
        mode = args["name_mode"]
        if not ok:
            self.window_.log(f"名前検索: 探せません: {args['path']}  ({result})")
            self._stop_name_search()
            self.update_header()
            self.update_footer()
            return
        entries, status = result
        if status == "cancel":
            self.window_.log("名前検索: 中止しました")
            self._stop_name_search()
            self.reload()
            return
        if not args.get("keep_marks"):
            self.marks = set()
        self.flat = True
        self.ns_status = status
        self.all_entries = entries
        self._rebuild()
        self.set_cursor(0)
        self.update_header()
        self.update_footer()
        if self.is_active():
            self.window_.update_status_bar()
        label = core.NAME_MODE_LABELS.get(mode, mode)
        text = f"名前検索: 「{query}」（{label}） {len(entries)}件"
        if status == "limit":
            text += f"  ※{core.NAME_SEARCH_LIMIT:,}件で打ち切りました（語を足して絞ってください）"
        self.window_.log(text)

    # --- ★写真抽出(Shift+F → P) ---
    def _stop_pick(self) -> None:
        if self.pick_cancel is not None:
            self.pick_cancel.set()
        self.pick_cancel = None
        self.pick_root = None
        self.pick_loading = False
        self._hide_read_progress()

    def pick_match(self, entry) -> bool:
        """★写真抽出の基準に合うか(★1以上の写真。★を読めていないものは外す)。"""
        meta = self.meta_of(entry)
        return meta is not None and meta.rating >= core.PICK_MIN_RATING

    def load_pick(self, keep_marks: bool = False) -> None:
        """いまのフォルダより下の写真を裏のスレッドで集め、★を読み、★1以上のものを
        フラット表示の形(相対パス名)で並べる。写真フォルダモードを強制するので、窓の下の
        ★の範囲スライダーでさらに絞れる(基準とは AND)。

        読み終わるまで一覧は差し替えない(窓の下の行に「★を読んでいます… n / m」)。
        読めたものから順に出すと、数千枚では並べ直しのたびにカーソルの行がずれ、マークも
        しにくいため。Esc で中止できる(cancel_pick)。★は読んである分(写真フォルダモードの
        ★の列のキャッシュ)を使い、更新日時が変わっていなければ読み直さない。
        オンライン専用の写真(OneDrive)は★を読むとダウンロードが始まるので飛ばす。"""
        self._stop_flat()
        self._stop_grep()
        self._stop_es()
        # 抽出の表示のまま集め直す(F5・複写の後)ときは、集め終わるまでフラット表示の形を保つ
        self.flat = self.pick_root is not None
        if self.pick_cancel is not None:
            self.pick_cancel.set()
        self.request_id += 1
        request = self.request_id
        cancel = threading.Event()
        self.pick_cancel = cancel
        self.pick_loading = True
        self.loading = True
        self.pick_phase = "scan"
        self.pick_count = self.pick_read = self.pick_total = 0
        self._pick_started = time.monotonic()
        root = self.path
        win = self.window_
        args = dict(path=root, pick=True, keep_marks=keep_marks)
        bridge = win.bridge
        show_hidden, show_system = win.show_hidden, win.show_system
        # 読んである★(UI スレッドの辞書の写し)。更新日時が同じものはそのまま使う
        cache = {key: (meta, self._photo_mtimes.get(key))
                 for key, meta in self.photo_meta.items() if meta is not None}

        def progress(count):
            self.pick_count = count

        def worker():
            try:
                found, offline, status = core.collect_photos(
                    root, show_hidden, show_system, core.PICK_LIMIT, cancel, progress)
                metas, mtimes, picked = {}, {}, []
                cache_hits = disk_reads = 0
                if status != "cancel":
                    self.pick_total = len(found)
                    self.pick_phase = "read"
                    # 読んである★(メモリ内・更新日時が同じもの)はそのまま使い、
                    # 残りはディスクの永続キャッシュ＋並行読みで読む。
                    meta_by_key, offline_keys, todo = {}, set(), []
                    for e in found:
                        path = os.path.join(root, e.name)
                        key = photo_key(path)
                        hit = cache.get(key)
                        if hit is not None and hit[1] == e.mtime:
                            meta_by_key[key] = hit[0]
                            cache_hits += 1
                        elif core.sidecar_online_only(path):
                            offline += 1        # RAW のサイドカーがオンライン専用
                            offline_keys.add(key)
                        else:
                            todo.append((e, path, key))
                    self.pick_read = len(found) - len(todo)
                    if todo:
                        base = self.pick_read

                        def read_progress(done, _total):
                            self.pick_read = base + done

                        results, hits, disk_reads, cancelled = \
                            _read_photo_metas_parallel(
                                [p for _e, p, _k in todo], cancel=cancel,
                                progress=read_progress)
                        cache_hits += hits
                        for _e, path, key in todo:
                            meta_by_key[key] = results.get(path)
                        if cancelled:
                            status = "cancel"
                    if status != "cancel":
                        for e in found:
                            key = photo_key(os.path.join(root, e.name))
                            if key in offline_keys:
                                continue
                            meta = meta_by_key.get(key)
                            metas[key] = meta
                            mtimes[key] = e.mtime
                            if meta is not None and meta.rating >= core.PICK_MIN_RATING:
                                picked.append(e)
                        self.pick_read = len(found)
                payload = (self.side, request, True,
                           (picked, metas, mtimes, offline, status,
                            cache_hits, disk_reads), args)
            except Exception as e:  # noqa: BLE001
                payload = (self.side, request, False, f"{type(e).__name__}: {e}", args)
            win.safe_emit(bridge.finished, payload)

        win.spawn_tracked(worker, f"filer-pick-{self.side}")
        self._flat_timer.start(200)
        self.update_header()
        self.update_footer()

    def cancel_pick(self) -> None:
        if self.pick_loading and self.pick_cancel is not None:
            self.pick_cancel.set()

    def on_pick_loaded(self, request, ok, result, args) -> None:
        if request != self.request_id:
            return
        self.loading = False
        self.pick_loading = False
        self.pick_cancel = None
        self._flat_timer.stop()
        self._hide_read_progress()
        if not ok:
            self.window_.log(f"★写真抽出: 集められません: {args['path']}  ({result})")
            self._stop_pick()
            self.update_header()
            self.update_footer()
            return
        picked, metas, mtimes, offline, status, cache_hits, disk_reads = result
        if status == "cancel":
            # 完了時と同じ内訳(キャッシュ/読み取り)を出す。読み終わった分は永続
            # キャッシュに残っているので、中止しても次回はその分速くなる
            self.window_.log(
                f"★写真抽出: 中止しました（★を読んだ写真 {cache_hits + disk_reads:,} 枚"
                f"／キャッシュ {cache_hits:,} / 読み取り {disk_reads:,}）。"
                "読んだ分はキャッシュに残り、次回の処理はその分高速化されます")
            self._stop_pick()
            self.reload()
            return
        # 読んだ★は写真フォルダモードの★の列のキャッシュに入れる(★の列・R の欄・再読込で使う)
        self.photo_meta.update(metas)
        self._photo_mtimes.update(mtimes)
        self._photo_requested.difference_update(metas)
        self._photo_keys = {}
        if not args.get("keep_marks"):
            self.marks = set()
        self.flat = True
        self.pick_root = args["path"]
        self.all_entries = picked
        self._rebuild()
        self.set_cursor(0)
        self.update_header()
        self.update_footer()
        if self.is_active():
            self.window_.update_status_bar()
        elapsed = _format_duration(time.monotonic() - self._pick_started) \
            if self._pick_started else "?"
        text = (f"★写真抽出: {args['path']} の配下から★{core.PICK_MIN_RATING}以上を"
                f" {len(picked):,} 枚（★を読んだ写真 {len(metas):,} 枚）を {elapsed} で読みました"
                f"（キャッシュ {cache_hits:,} / 読み取り {disk_reads:,}）")
        if status == "limit":
            text += f"  ※{core.PICK_LIMIT:,}枚で打ち切りました（多すぎるため）"
        if offline:
            text += f"  ※オンライン専用の写真 {offline:,} 枚は飛ばしました（ダウンロードさせないため）"
        self.window_.log(text)

    def refilter(self) -> None:
        """表示の絞り込み(Shift+Z)が変わったときに並べ直す。カーソルは同じ項目に付いて
        いき、その項目が消えたら同じ行の辺りに留まる。マークは見えているものだけ残る。"""
        if not self.path and not self.hist:
            self.update_header()
            return
        entry = self.cursor_entry()
        name = entry.name if entry is not None else None
        row = self.cursor_row()
        self._rebuild()
        target = self._row_of(name)
        self.set_cursor(target if target is not None else row)
        self.update_header()
        self.update_footer()

    def set_sort(self, spec) -> None:
        """並べ方を変えて並べ直す。カーソルは同じ項目に付いていく。マークはそのまま。"""
        self.sort = core.normalize_sort(spec)
        entry = self.cursor_entry()
        name = entry.name if entry is not None else None
        if self.path:
            self._rebuild()
            row = self._row_of(name)
            self.set_cursor(row if row is not None else 0)
        self.update_header()
        self.update_footer()

    # --- ライブ絞り込み(/) ---
    def open_live_filter(self) -> None:
        """入力欄を出す。打つたびに一覧を絞る(Enter で確定、Esc で解除)。"""
        self.filter_edit.blockSignals(True)
        self.filter_edit.setText(self.live_filter)
        self.filter_edit.blockSignals(False)
        self.filter_edit.show()
        self.filter_edit.setFocus()
        self.filter_edit.end(False)

    def _on_filter_text(self, text: str) -> None:
        # 少ない一覧ならすぐ、多いときは打ち終わりを少し待ってから絞る(数万件で打鍵ごとに
        # 並べ直すと、打つのが追いつかなくなるため)。
        self._pending_filter = text
        if len(self.all_entries) < LIVE_FILTER_IMMEDIATE:
            self._apply_pending_filter()
        else:
            self._filter_timer.start(LIVE_FILTER_DELAY_MS)

    def _apply_pending_filter(self) -> None:
        try:
            self.set_live_filter(self._pending_filter)
        except Exception:  # noqa: BLE001
            _log_exception("liveFilter")

    def set_live_filter(self, text: str) -> None:
        self.live_filter = (text or "").strip()
        self.live_words = core.parse_live_filter(self.live_filter)
        if self.path:
            self.refilter()
        else:
            self.update_header()

    def close_live_filter(self, keep: bool) -> None:
        """入力欄を閉じる。keep なら絞ったまま(確定)、でなければ解除。"""
        self._filter_timer.stop()
        if keep:
            self.set_live_filter(self.filter_edit.text())
        else:
            self.set_live_filter("")
        self.filter_edit.hide()
        self.view.setFocus()

    def clear_live_filter(self, rebuild: bool = True) -> None:
        self._filter_timer.stop()
        self.filter_edit.hide()
        if not self.live_filter:
            return
        self.live_filter = ""
        self.live_words = []
        if rebuild and self.path:
            self.refilter()

    def _filter_key(self, event) -> bool:
        """入力欄の Enter / Esc。"""
        key = event.key()
        if key in (Qt.Key_Return, Qt.Key_Enter):
            self.close_live_filter(keep=True)
            return True
        if key == Qt.Key_Escape:
            self.close_live_filter(keep=False)
            return True
        return False

    def eventFilter(self, obj, event):
        try:
            if obj is self.filter_edit and event.type() == QEvent.KeyPress:
                if self._filter_key(event):
                    return True
        except Exception:  # noqa: BLE001  スロットで投げ切ると落ちる
            _log_exception("filterKey")
            return True
        return super().eventFilter(obj, event)

    def set_mask(self, text: str) -> None:
        self.mask_text = text if not core.is_default_mask(text) else core.DEFAULT_MASK
        self.patterns = core.parse_mask(self.mask_text)
        entry = self.cursor_entry()
        name = entry.name if entry is not None else None
        self.marks = set()
        if self.path:
            self._rebuild()
            row = self._row_of(name)
            self.set_cursor(row if row is not None else 0)
        self.update_header()
        self.update_footer()

    # --- 写真の★(写真フォルダモード・★の列・★の絞り込み) ---
    def reset_photo(self) -> None:
        """フォルダを移ったとき: 手動の切り替え・キャッシュを捨て、まだ走っている読み取りを
        止める(届いた結果も世代で捨てる)。★の範囲は保つ(窓ごと。解くのは ✕ と :)。"""
        self._photo_cancel.set()
        self._photo_cancel = threading.Event()
        self.photo_gen += 1
        self.photo_meta = {}
        self._photo_requested = set()
        self._photo_read_pending = set()
        self._photo_read_total = 0
        self._photo_progress_timer.stop()
        self._hide_read_progress()
        self._photo_mtimes = {}
        self._photo_scan_src = None
        self._photo_keys = {}
        self.photo_override = "auto"

    def entry_path(self, entry) -> str:
        """一覧の項目のフルパス(フラット表示・検索結果は相対パス、一時置き場はフルパスの名前)。"""
        return os.path.join(self.path or "", entry.name)

    def is_photo_entry(self, entry) -> bool:
        return (entry is not None and not entry.is_dir and not entry.is_parent
                and photo_xmp.is_photo(entry.name))

    def meta_of(self, entry):
        """その項目の★(PhotoMeta)。写真でない・まだ読めていない・読めないなら None。"""
        if not self.is_photo_entry(entry):
            return None
        return self.photo_meta.get(photo_key(self.entry_path(entry)))

    def rating_text(self, entry) -> str:
        """★の列の文字(みてね用 / ❌削除候補 / ベストショット 済 など)。写真フォルダモードでなければ空。"""
        if not self.photo_mode:
            return ""
        meta = self.meta_of(entry)
        if meta is None:
            return ""
        return photo_config.rating_display(meta.rating, meta.keywords, self.window_.photo_config)

    def rating_badge(self, entry):
        """★の列のバッジ (表示する文字, 色の種類, みてね済か)。何も出さないなら None。
        文字は「🖼️ フレーム」(photometa.config.rating_badge)。未選別で済だけなら文字は空。"""
        if not self.photo_mode:
            return None
        meta = self.meta_of(entry)
        if meta is None:
            return None
        cfg = self.window_.photo_config
        kws = cfg.get("keywords") or []
        done = bool(kws) and kws[0]["name"] in meta.keywords
        badge = photo_config.rating_badge(meta.rating, cfg)
        if badge is None and not done:
            return None
        label = " ".join(t for t in badge if t) if badge else ""
        return label, rating_color_key(meta.rating), done

    def rating_match(self, entry) -> bool:
        """★の範囲に合うか。読めていない写真・写真以外は「不明」で隠す。"""
        meta = self.meta_of(entry)
        fn = photo_filter.meta_atom_fn(meta, self.window_.photo_config)
        return photo_filter.evaluate(self.rating_node, fn) is True

    def rating_active(self) -> bool:
        """★の範囲で絞り込んでいるか(写真フォルダモードで、範囲が「すべて」でない)。"""
        return self.photo_mode and self.rating_node is not None

    def needs_photo_meta(self) -> bool:
        return self.photo_mode

    def _photo_key_map(self) -> dict:
        if not self._photo_keys:
            self._photo_keys = {photo_key(self.entry_path(e)): e.name
                                for e in self.all_entries if self.is_photo_entry(e)}
        return self._photo_keys

    def _photo_mode_now(self) -> bool:
        """今の一覧と手動の切り替えから、写真フォルダモードかを決める(photo_mode は変えない。
        一覧を作り直すとき、★の範囲を効かせるかを先に知るため)。"""
        if self.pick_root is not None and self.archive is None:
            return True     # ★写真抽出の表示は写真フォルダモードに固定(Shift+Z でも外れない)
        if self._photo_scan_src is not self.all_entries:
            self._photo_scan_src = self.all_entries
            self._photo_auto = core.is_photo_folder(self.all_entries,
                                                    self.window_.photo_mode_params)
            self._photo_keys = {}
        return (self.archive is None and bool(self.path or self.stash)
                and core.photo_mode_on(self.photo_override, self._photo_auto))

    def update_photo_mode(self) -> None:
        """写真フォルダモードを決め直す(一覧を作り直したとき・手動で切り替えたとき)。
        変わったら列・★の範囲の段・見出しを合わせる。★が要るなら裏で読み始める。"""
        mode = self._photo_mode_now()
        changed = mode != self.photo_mode
        self.photo_mode = mode
        if changed:
            self.fit_columns()
            self.update_header()
            self.update_rating_bar()
        if self.needs_photo_meta():
            QTimer.singleShot(0, self._start_photo_read_safely)

    def set_photo_override(self, value: str) -> None:
        self.photo_override = value if value in core.PHOTO_MODE_OVERRIDES else "auto"
        if self.path or self.stash:
            self.refilter()     # ★の範囲を効かせる/外す(写真フォルダモードのときだけ効く)
        self.update_photo_mode()
        self.update_header()

    def set_rating_range(self, lo: int, hi: int) -> None:
        """★の範囲スライダーの値を差し替える(-1〜5。両端なら★では絞り込まない)。"""
        lo = min(max(int(lo), photo_config.RATING_MIN), photo_config.RATING_MAX)
        hi = min(max(int(hi), photo_config.RATING_MIN), photo_config.RATING_MAX)
        self.rating_range = (min(lo, hi), max(lo, hi))
        self._apply_rating()

    def clear_rating(self, refresh: bool = True) -> None:
        """★の絞り込みを解く(★の範囲を「すべて」に戻し、キーワードの絞り込みも解く)。"""
        self.rating_range = (photo_config.RATING_MIN, photo_config.RATING_MAX)
        self.rating_keywords = set()
        if refresh:
            self._apply_rating()
        else:
            self.rating_node = None

    def rating_expr(self) -> str:
        """★の範囲とキーワードを式にしたもの(「★>=3 && #みてね済」)。すべてなら空。

        キーワードは共通設定にあるものだけ(設定から消えた名前は静かに落とす)。
        並びは設定の順。"""
        parts = []
        expr = photo_config.range_expr(*self.rating_range)
        if expr:
            parts.append(expr)
        names = [kw["name"] for kw in (self.window_.photo_config.get("keywords") or [])]
        self.rating_keywords &= set(names)
        for name in names:
            if name in self.rating_keywords:
                parts.append("#" + photo_filter.quote_name(name))
        return " && ".join(parts)

    def _apply_rating(self) -> None:
        """★の範囲から絞り込みの木を作り直し、一覧に掛け直す。"""
        self.rating_node = photo_filter.parse(self.rating_expr())
        if self.path or self.stash:
            self.refilter()
            self.update_photo_mode()
        else:
            self.update_header()
            self.update_rating_bar()

    # --- ★の範囲の段 ---
    def update_rating_bar(self) -> None:
        """★の範囲の段をこの窓の状態に合わせる。写真フォルダモードでなければ隠す。"""
        bar = getattr(self, "rating_bar", None)
        if bar is None:
            return  # 組み立ての途中
        bar.setVisible(self.photo_mode)
        if not self.photo_mode:
            return
        pending = self._rating_pending
        lo, hi = pending if pending is not None else self.rating_range
        keywords = [(kw["name"], kw["name"] in self.rating_keywords)
                    for kw in (self.window_.photo_config.get("keywords") or [])]
        # ドラッグ中で窓の側がまだ追い付いていないときは、つまみを戻さない
        bar.show_state(lo, hi, self.photo_shown, self.photo_total,
                       self.window_.photo_config, move_slider=pending is None,
                       keywords=keywords)

    def update_ns_sort_bar(self) -> None:
        """名前で検索の並びの段をこの窓の状態に合わせる。結果を表示している
        間だけ出し、押されているボタンを現在の並びに合わせる。"""
        bar = getattr(self, "ns_sort_bar", None)
        if bar is None:
            return  # 組み立ての途中
        shown = self.ns_query is not None and not self.ns_loading and self.flat
        bar.setVisible(shown)
        if not shown:
            return
        for value, button in self.ns_sort_buttons.items():
            button.setChecked(value == self.ns_sort)

    def _on_ns_sort_clicked(self, value: str) -> None:
        """並びの段のボタンを押した: この窓をアクティブにして並べ直し、前回値として
        設定に覚える(窓の側の name_search_sort が正本)。"""
        try:
            if not self.is_active():
                self.window_.activate(self.side)
            if value not in core.NAME_SEARCH_SORTS or value == self.ns_sort:
                self.update_ns_sort_bar()
                return
            self.ns_sort = value
            win = self.window_
            if win.name_search_sort != value:
                win.name_search_sort = value
                save_values(win.app_settings, win.settings_path,
                            {"name_search_sort": value})
            self._rebuild()
            self.update_ns_sort_bar()
        except Exception:  # noqa: BLE001  スロットで投げ切ると落ちる
            _log_exception("nsSort")

    def _on_rating_bar_pressed(self) -> None:
        """段のスライダーか ✕ を押した: この窓をアクティブにする(フォーカスはファイル窓。
        段の部品はフォーカスを取らない)。"""
        try:
            if not self.is_active():
                self.window_.activate(self.side)
        except Exception:  # noqa: BLE001  スロットで投げ切ると落ちる
            _log_exception("ratingPress")

    def _on_rating_slider(self, lo: int, hi: int) -> None:
        """スライダーを動かした。名前はすぐ変え、絞り込みはドラッグ中なら間引いて掛ける。"""
        try:
            self._rating_pending = (lo, hi)
            self.rating_bar.show_range(lo, hi, self.window_.photo_config)
            if self.rating_bar.slider.dragging():
                if not self._rating_timer.isActive():
                    self._rating_timer.start()
            else:
                self._flush_rating_slider()
        except Exception:  # noqa: BLE001
            self.window_.log(f"エラー: {_log_exception('ratingSlider')}")

    def _flush_rating_slider(self) -> None:
        """間引いていたスライダーの値をこの窓に掛ける(タイマー・ボタンを離したとき)。"""
        try:
            self._rating_timer.stop()
            pending, self._rating_pending = self._rating_pending, None
            if pending is not None:
                self.set_rating_range(*pending)
        except Exception:  # noqa: BLE001
            self.window_.log(f"エラー: {_log_exception('ratingSlider')}")

    def _on_rating_keyword(self, name: str, on: bool) -> None:
        """段のキーワードチップ: そのキーワードで絞る／解く(★の範囲とは AND)。"""
        try:
            if on:
                self.rating_keywords.add(name)
            else:
                self.rating_keywords.discard(name)
            self._apply_rating()
        except Exception:  # noqa: BLE001
            self.window_.log(f"エラー: {_log_exception('ratingKeyword')}")

    def _on_rating_clear(self) -> None:
        """段の ✕: この窓の★の範囲を「すべて」に戻し、キーワードの絞り込みも解く。"""
        try:
            self._rating_timer.stop()
            self._rating_pending = None
            self.clear_rating()
            self.window_.log("★の絞り込みを解きました")
        except Exception:  # noqa: BLE001
            self.window_.log(f"エラー: {_log_exception('ratingClear')}")

    # --- ★読み取りの進み具合(一覧の中央表示) ---

    def _show_read_progress(self, text, done: int = 0, total: int = 0) -> None:
        ov = self.read_progress
        ov.set_progress(text, done, total)
        rect = self.view.geometry()
        x = rect.x() + max((rect.width() - ov.width()) // 2, 0)
        y = rect.y() + max((rect.height() - ov.height()) // 3, 0)
        ov.move(x, y)
        ov.show()
        ov.raise_()

    def _hide_read_progress(self) -> None:
        self.read_progress.hide()

    def _update_pick_progress(self) -> None:
        """★写真抽出の進み具合を中央に出す(_flat_timer の周期で呼ばれる)。"""
        if self.pick_phase == "read" and self.pick_total > 0:
            pct = int(self.pick_read * 100 / self.pick_total)
            self._show_read_progress(
                f"★を読んでいます… {self.pick_read:,} / {self.pick_total:,}（{pct}%）　Esc で中止"
                f"\n{PICK_READ_NOTE}",
                self.pick_read, self.pick_total)
        else:
            self._show_read_progress(f"写真を探しています… {self.pick_count:,}枚　Esc で中止")

    def _show_photo_progress(self) -> None:
        """★の列の読み取りが1秒以上続いているとき、中央表示を出す(タイマーから)。"""
        if self._photo_read_pending:
            self._update_photo_progress(force=True)

    def _update_photo_progress(self, force: bool = False) -> None:
        if not force and not self.read_progress.isVisible():
            return
        total = self._photo_read_total
        done = total - len(self._photo_read_pending)
        pct = int(done * 100 / total) if total else 0
        self._show_read_progress(
            f"★を読んでいます… {done:,} / {total:,}（{pct}%）", done, total)

    def _start_photo_read_safely(self) -> None:
        try:
            self.start_photo_read()
        except Exception:  # noqa: BLE001  タイマーから呼ぶ。投げ切ると落ちる
            _log_exception("photoRead")

    def start_photo_read(self) -> None:
        """まだ★を読んでいない写真を裏のスレッドで読む。見えている行から先に。

        読み取りはディスクの永続キャッシュ＋並行読み(photometa.metacache)。
        オンライン専用の写真(OneDrive)は開くとダウンロードが始まるので読まず、
        ★は不明として扱い、飛ばした枚数をログに出す。
        """
        if not self.needs_photo_meta() or self.archive is not None:
            return
        wanted = []
        seen = set()
        skipped_online = 0

        def add(entry):
            nonlocal skipped_online
            if not self.is_photo_entry(entry):
                return
            path = self.entry_path(entry)
            key = photo_key(path)
            if key in seen or key in self._photo_requested:
                return
            if key in self.photo_meta:
                recorded = self._photo_mtimes.get(key)
                if recorded is None or recorded == entry.mtime:
                    return      # 読んだときから変わっていない(書いた結果・変更記録で直したもの)
            seen.add(key)
            self._photo_mtimes[key] = entry.mtime
            if core.is_online_only(entry.attrs):
                # オンライン専用は開かない。読んだものとして覚え(★は不明)、二度と試さない
                self.photo_meta[key] = None
                skipped_online += 1
                return
            wanted.append((key, path))

        first = self.view.rowAt(0)
        last = self.view.rowAt(max(self.view.viewport().height() - 1, 0))
        if first >= 0:
            if last < 0:
                last = len(self.entries) - 1
            for row in range(first, min(last, len(self.entries) - 1) + 1):
                add(self.entries[row])
        for e in self.entries:
            add(e)
        for e in self.all_entries:     # 絞り込みで隠れているものも(掛け直しで出せるように)
            add(e)
        if skipped_online:
            self.window_.log(
                f"★の読み取り: オンライン専用の写真 {skipped_online:,} 枚は飛ばしました"
                "（ダウンロードさせないため）")
        if not wanted:
            return
        self._photo_requested.update(key for key, _p in wanted)
        new_keys = [key for key, _p in wanted if key not in self._photo_read_pending]
        self._photo_read_pending.update(new_keys)
        self._photo_read_total += len(new_keys)
        if self._photo_read_pending and not self._photo_progress_timer.isActive():
            self._photo_progress_timer.start()
        gen = self.photo_gen
        cancel = self._photo_cancel
        signal = self.window_.bridge.photo_meta
        emit = self.window_.safe_emit      # 閉じた後は送らない(閉じる側が終わるのを待つ)
        side = self.side
        key_by_path = {path: key for key, path in wanted}

        def worker():
            batch = []
            flushed = time.monotonic()

            def on_result(path, meta):
                nonlocal batch, flushed
                batch.append((key_by_path[path], meta))
                now = time.monotonic()
                if len(batch) >= PHOTO_READ_BATCH or now - flushed >= PHOTO_READ_FLUSH_SECONDS:
                    send, batch = batch, []
                    flushed = now
                    if cancel.is_set() or not emit(signal, (side, gen, send)):
                        cancel.set()    # 送れない(閉じている等)なら読みも止める

            # RAW のサイドカーがオンライン専用のものは開かずに不明として返す
            todo = []
            for _key, path in wanted:
                if core.sidecar_online_only(path):
                    on_result(path, None)
                else:
                    todo.append(path)
            if todo:
                _read_photo_metas_parallel(todo, cancel=cancel, on_result=on_result)
            if batch and not cancel.is_set():
                emit(signal, (side, gen, batch))

        self.window_.spawn_tracked(worker, f"filer-photo-{side}")

    def on_photo_meta(self, gen, items) -> None:
        """読み取りスレッドから★が届いた(UI スレッド)。古い世代は捨てる。"""
        if gen != self.photo_gen:
            return
        for key, meta in items:
            self.photo_meta[key] = meta
            self._photo_requested.discard(key)
            self._photo_read_pending.discard(key)
        if not self._photo_read_pending:
            self._photo_progress_timer.stop()
            self._photo_read_total = 0
            self._hide_read_progress()
        elif self.read_progress.isVisible():
            self._update_photo_progress()
        self.refresh_photo()

    def apply_photo_metas(self, metas: dict) -> bool:
        """外から分かった★(書いた結果・変更記録)を、この窓に出ている写真にだけ当てる。"""
        keys = self._photo_key_map() if (self.path or self.stash) else {}
        changed = False
        for key, meta in metas.items():
            if key in keys or key in self.photo_meta:
                self.photo_meta[key] = meta
                self._photo_requested.discard(key)
                changed = True
        if changed:
            self.refresh_photo()
        return changed

    def refresh_photo(self) -> None:
        """★が変わった。絞り込み中(★写真抽出の表示を含む)なら掛け直し、そうでなければ
        描き直すだけ。"""
        if self.rating_active() or self.pick_root is not None:
            self.refilter()
        else:
            self.model.all_changed()
            self.view.viewport().update()


# ---------------------------------------------------------------
# 窓
# ---------------------------------------------------------------
class _ChooserMenu(QMenu):
    """文字キーは項目を選ぶだけで、実行は Enter(とクリック)に限るメニュー。

    QMenu の既定では & の付いた文字キーを押した時点で項目が実行される(あふｗの
    &MENU と同じ即決)。それだと C → P のつもりが選択のつもりでもパスコピーが
    走ってしまうので、文字キーは「その項目を選ぶ」までに止める(2026-10-26
    ユーザー要望)。Enter・クリックは従来どおり実行、矢印・Esc も従来どおり。

    deletable を立てたメニューでは Del で「選んでいる項目の削除」を頼める(Alt+J の
    ワークスペース)。その場合は何も実行せずに閉じ、delete_action に項目を残す。"""

    deletable = False
    delete_action = None
    _opened_at = None       # Mac: 開いたときのマウスの位置

    def showEvent(self, event):  # noqa: N802 (Qt の上書き)
        self._opened_at = QCursor.pos()
        super().showEvent(event)

    def mouseMoveEvent(self, event):  # noqa: N802 (Qt の上書き)
        # Mac では、メニューの外にあるマウスの知らせだけで選択が外れ、開いてすぐの Enter が
        # 効かなくなる。外の動きと、開いてから動いていないマウスは無視する。
        if sys.platform == "darwin" and (
                not self.rect().contains(event.position().toPoint())
                or event.globalPosition().toPoint() == self._opened_at):
            event.accept()
            return
        super().mouseMoveEvent(event)

    def keyPressEvent(self, event):  # noqa: N802 (Qt の上書き)
        if self.deletable and event.key() == Qt.Key_Delete:
            current = self.activeAction()
            if current is not None and current.isEnabled() and not current.isSeparator():
                self.delete_action = current
                self.close()
            event.accept()
            return
        text = event.text()
        modifiers = event.modifiers()
        plain = not (modifiers & (Qt.ControlModifier | Qt.AltModifier | Qt.MetaModifier))
        char = text.upper() if len(text) == 1 else ""
        matches = [a for a in self.actions()
                   if a.isEnabled() and not a.isSeparator()
                   and char in (_menu_key_of(a), a.property("filer_menu_alias"))] \
            if plain and char and char.isprintable() and not char.isspace() else []
        # 英数字のほか、項目の頭にある記号も選択だけにする。
        if plain and len(text) == 1 and (text.isalnum() or matches):
            if matches:
                # 同じ文字の項目が複数あれば、押すたびに次へ(Ctrl+Enter のメニューは
                # 共有分とこの PC の分で文字が重なることがある)。
                # 最初の1回は先頭の項目(開いた直後に先頭が選ばれていても、同じ文字の
                # 1つ目へ)。同じ文字を続けて押したときだけ次へ進む。
                current = self.activeAction()
                repeat = getattr(self, "_last_char", None) == char and current in matches
                index = matches.index(current) + 1 if repeat else 0
                self.setActiveAction(matches[index % len(matches)])
            self._last_char = char
            event.accept()  # 対応する項目が無い文字も、実行には使わない
            return
        super().keyPressEvent(event)


class _PanelMenu(_ChooserMenu):
    """Ctrl+Enter の拡張子別メニュー。動きは _ChooserMenu のまま、描き方だけ替える。"""

    def __init__(self, parent, colors, accent):
        super().__init__(parent)
        self._colors, self._accent = colors, accent

    def paintEvent(self, event):  # noqa: N802 (Qt の上書き)
        try:
            filer_look.paint_panel(self, self._colors, self._accent)
        except Exception:  # noqa: BLE001  描けなくてもメニューは使えるように
            _log_exception("panelMenu")
            super().paintEvent(event)


def _menu_key_of(action) -> str:
    """メニュー項目の選択キー(大文字1字)。build_menu が付けた property を優先し、
    無ければ表示テキストの & の次の字から取る。"""
    stored = action.property("filer_menu_key")
    if isinstance(stored, str) and stored:
        return stored.upper()
    text = action.text()
    if "&" in text:
        rest = text.split("&", 1)[1]
        return rest[:1].upper() if rest else ""
    return text[:1].upper() if text else ""


def _menu_style_sheet(colors) -> str:
    """C / M / Shift+Z などのメニュー(_ChooserMenu)の見た目。ファイル窓と同じ地と字の色にし、
    選んでいる行はダイアログのカーソル行(dialog_cursor)の地＋左端にカーソルの色の縦線。

    以前は OS の既定の見た目のままで、地と選んでいる行の色が近すぎてどれが選ばれて
    いるか分かりにくかった(2026-11-01 ユーザー要望)。"""
    c = colors
    return (
        f"QMenu {{ background-color: {c['background']}; color: {c['text']};"
        f" border: 1px solid {c['fkey_border']}; padding: 2px 0px; }}"
        f"QMenu::item {{ background-color: transparent; padding: 3px 24px 3px 8px;"
        f" border-left: 3px solid transparent; }}"
        f"QMenu::item:selected {{ background-color: {c['dialog_cursor']}; color: {c['text']};"
        f" border-left: 3px solid {c['cursor']}; }}"
        f"QMenu::item:disabled {{ color: {c['system']}; }}"
        f"QMenu::separator {{ height: 1px; background-color: {c['fkey_border']};"
        f" margin: 3px 8px; }}"
    )


class _LinkPreview(QTextBrowser):
    """C→P のプレビュー表示。フォルダ URL にマウスを乗せると、tip_for が返した
    リンク先フォルダの情報(名前・パス・ID)をツールチップで出す。クリックは
    anchorClicked で呼び出し側へ渡す(自分では開かない)。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setReadOnly(True)
        self.setOpenLinks(False)
        self.setUndoRedoEnabled(False)
        self.setMouseTracking(True)
        self.viewport().setMouseTracking(True)
        self.tip_for = None
        self._hover_href = ""

    def mouseMoveEvent(self, event):
        super().mouseMoveEvent(event)
        href = self.anchorAt(event.pos())
        if href == self._hover_href:
            return
        self._hover_href = href
        tip = self.tip_for(href) if href and self.tip_for else None
        if tip:
            QToolTip.showText(event.globalPos(), tip, self)
        else:
            QToolTip.hideText()


def parse_command(data: bytes) -> tuple:
    """待ち受け(filer_launch からの依頼)のデータを解釈する。

    戻り値は (命令, パス)。命令は "show"(パスは None)か "navigate"(パスは
    フォルダの文字列)。解釈できないデータは (None, None)で、受け側は無視する。
    データの形は filer_launch 側が作る: 1行目が命令、navigate は2行目に
    パス(UTF-8)が続く。"""
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return None, None
    lines = text.split("\n")
    head = lines[0].strip()
    if head == "show":
        return "show", None
    if head == "navigate" and len(lines) > 1:
        path = lines[1].strip()
        if path:
            return "navigate", path
    return None, None


class FilerWindow(QWidget):
    def __init__(self, app_settings=None, settings_path=None):
        super().__init__()
        self.app_settings = app_settings if app_settings is not None else {}
        self.settings_path = settings_path
        section = _section(self.app_settings)
        # 見た目のテーマ(Shift+Z で選ぶ。既定はあふｗ風)。filer.colors の指定はその上に重ねる
        self.theme = filer_look.theme_of(section)
        self.colors = {**DEFAULT_COLORS, **filer_look.THEMES[self.theme]}
        user_colors = section.get("colors")
        if isinstance(user_colors, dict):
            self.colors.update({k: v for k, v in user_colors.items()
                                if k in DEFAULT_COLORS and isinstance(v, str)})
        self.keymap = core.build_keymap(section.get("keys"))
        self.disabled_keys = core.disabled_codes(section.get("keys"))
        self.editor = section.get("editor") or DEFAULT_EDITOR
        self.shell = section.get("shell") or DEFAULT_SHELL
        if sys.platform == "darwin" and self.editor.lower() == "notepad.exe":
            self.editor = DEFAULT_EDITOR    # settings.json のひな形は Windows の値なので読み替える
        # Enter でビュアに回す拡張子(あふｗの拡張子判別実行)。開いているビュアの窓。
        self.viewer_extensions = core.normalize_viewer_extensions(
            section.get("viewer_extensions"))
        # Box の共有用テキストの URL のホスト(会社の Box の独自 URL 用。既定は app.box.com)。
        filer_box.set_host(section.get("box_host"))
        # E キーで表に無い拡張子を開くか聞いた答え(拡張子 → 開くか)。
        # settings の filer.editor_open_extensions から読む。
        self._editor_open_extensions = _normalize_editor_open_extensions(
            section.get("editor_open_extensions"))
        self._viewers = []
        self._text_editors = []
        # 拡張子ごとの既定アプリ(settings の filer.default_apps。関連付けの代わりに
        # あっふの中で開くアプリを差し替える)
        self.default_apps = core.normalize_default_apps(section.get("default_apps"))
        # Alt+W の WinMerge。空なら App Paths と既定の場所を探す。
        self.winmerge_setting = section.get("winmerge") or ""
        # フラット表示で集める上限(テストでは小さくする)。
        self.flat_limit = core.FLAT_LIMIT
        # Everything 検索(Shift+F)。件数の上限と es.exe を待つ秒数、前回の範囲(全体か)。
        try:
            self.es_limit = max(1, int(section.get("everything_limit") or filer_everything.ES_LIMIT))
        except (TypeError, ValueError):
            self.es_limit = filer_everything.ES_LIMIT
        try:
            self.es_timeout = max(1.0, float(section.get("everything_timeout_seconds")
                                             or filer_everything.ES_TIMEOUT))
        except (TypeError, ValueError):
            self.es_timeout = filer_everything.ES_TIMEOUT
        self.es_scope_all = False
        self.es_environ = None      # None なら os.environ(テストで差し替える)
        # 名前で検索(Shift+F → N)の前回の一致方式。次回も覚える。
        mode = section.get("name_search_mode")
        self.name_search_mode = mode if mode in core.NAME_MODES else "partial"
        # 名前で検索の結果の前回の並び("path" / "name")。次回も覚える。
        nsort = section.get("name_search_sort")
        self.name_search_sort = nsort if nsort in core.NAME_SEARCH_SORTS else "path"
        # フォルダ構成をコピー(C→I)の深さと行数の上限。
        try:
            self.tree_depth = max(1, int(section.get("tree_depth") or core.TREE_DEPTH))
        except (TypeError, ValueError):
            self.tree_depth = core.TREE_DEPTH
        try:
            self.tree_lines = max(2, int(section.get("tree_lines") or core.TREE_LINES))
        except (TypeError, ValueError):
            self.tree_lines = core.TREE_LINES
        # 拡張子別表示色(Z の設定ダイアログで変えられる)。
        self.ext_rules = core.normalize_ext_colors(section.get("ext_colors"))
        self.ext_color_map = core.ext_color_map(self.ext_rules)
        # 行の色分けルール(settings.json の filer.row_color_rules。ダイアログは
        # 無く、手で書く。起動時に読む)
        self.row_color_rules = core.normalize_row_color_rules(
            section.get("row_color_rules"))
        # Web リンク(C→W。同期フォルダ→SharePoint 等の URL)と、SFTP 接続先
        # (Alt+S で WinSCP を起こす)。どちらも filer 側の手書き設定で、起動時に読む
        self.web_link_bases = filer_weblinks.normalize_web_link_bases(
            section.get("web_link_bases"))
        self.sftp_config = filer_sftp.normalize_sftp_config(section.get("sftp"))
        # よく行くフォルダの記録(リポジトリの外。形の違う行は捨てる)。
        stored = core.load_store(core.FRECENCY_STORE, {})
        self.frecency = {p: v for p, v in stored.items()
                         if isinstance(p, str) and isinstance(v, list) and len(v) == 2}
        # 開いたファイルの記録(履歴 Shift+H 用。リポジトリの外。形の違う行は捨てる)。
        stored_files = core.load_store(core.FILE_HISTORY_STORE, {})
        self.file_history = {p: v for p, v in stored_files.items()
                             if isinstance(p, str) and isinstance(v, (int, float))}
        # 履歴の走査へ手動で足すフォルダ(settings の filer.history_folders)。
        extra = section.get("history_folders")
        self.history_folders = ([p for p in extra if isinstance(p, str)]
                                if isinstance(extra, list) else [])
        # ドライブのラベルと容量(窓の2行目と下の行)。読み取りは別スレッドで、結果を
        # ドライブの根ごとに覚える。ラベルはドライブが変わったときだけ、容量は読み直しの
        # たびに読む。読めないうちは空のまま(固まらない方を取る)。
        self._drive_labels = {}
        self._drive_spaces = {}
        self._drive_pending = set()
        # Fキー一覧とステータスバー。
        self.fkey_overrides = section.get("fkey_labels") if isinstance(
            section.get("fkey_labels"), dict) else {}
        self.show_fkey_bar = section.get("show_fkey_bar") is not False
        self._fkey_mods = 0
        self.status_state = "Ready."
        try:
            self.list_timeout = max(0.5, float(section.get("list_timeout_seconds")
                                               or DEFAULT_LIST_TIMEOUT))
        except (TypeError, ValueError):
            self.list_timeout = DEFAULT_LIST_TIMEOUT
        try:
            self.archive_timeout = max(1.0, float(section.get("archive_timeout_seconds")
                                                  or filer_archive.ARCHIVE_LIST_TIMEOUT))
        except (TypeError, ValueError):
            self.archive_timeout = filer_archive.ARCHIVE_LIST_TIMEOUT
        recent = section.get("recent")
        self.recent = [p for p in recent if isinstance(p, str)] if isinstance(recent, list) else []
        # スマホへ送る(QR)は「環境1」の PC だけ(setup.py の環境選択が
        # settings.json の environment に書く)。既定は無効で、メニューにも出ない。
        self.phone_enabled = self.app_settings.get("environment") == 1
        # 一時置き場(T)に登録されたパスの一覧。filer.stash に保存する。
        stash = section.get("stash")
        self.stash_paths = ([os.path.normpath(p) for p in stash if isinstance(p, str)]
                            if isinstance(stash, list) else [])
        # 窓の配分(Alt+←→ / Alt+↑↓ / 境界のドラッグ)。閉じるときに保存する。
        self.split_ratio = core.clamp_split(section.get("split_ratio", core.DEFAULT_SPLIT_RATIO))
        self.log_lines = core.clamp_log_lines(section.get("log_lines", core.DEFAULT_LOG_LINES), 99)
        # ネットワークのフォルダの自動監視は間隔を空ける(2秒ごとの走査が
        # 通信を出し続けるため)。filer.watch_network_seconds で変更可。
        try:
            self.watch_network_seconds = min(
                120.0, max(2.0, float(section.get("watch_network_seconds") or 10.0)))
        except (TypeError, ValueError):
            self.watch_network_seconds = 10.0
        self._watch_network_at = {}   # side -> 最後にネットワーク側を見た時刻
        self._network_drive_cache = {}  # ドライブの根 -> ネットワークかどうか
        # 書庫の展開中(進捗の窓が出ている間)。重ねて始めない。
        self._extracting = None
        # Shift+Z の「隠しファイル / システムファイルを表示する」。既定はどちらも表示。
        self.show_hidden = section.get("show_hidden") is not False
        self.show_system = section.get("show_system") is not False
        # テストのときだけ SHFileOperation に足すフラグ(FOF_NOCONFIRMATION 等)。本番は 0。
        self.extra_op_flags = 0
        self._picker = None
        self._server = None
        # Ctrl+Enter の拡張子ごとのメニュー。ツールの場所は PC ごとの filer.tools。
        # 共有のメニューの置き場・この PC の分の置き場・exe の探し方はテストで差し替える。
        tools = section.get("tools")
        self.tools = dict(tools) if isinstance(tools, dict) else {}
        self.menu_shared_dir = filer_extmenu.MENU_DIR
        self.menu_local_dir = None          # None なら LOCALAPPDATA の traytools/menus
        self.menu_app_path = filer_extmenu.registry_app_path
        self.menu_which = filer_extmenu.shutil.which
        self.menu_exists = os.path.isfile
        # 版(タイトルに出す)。起動時に1回だけ読む。Shift+F5 の更新は別スレッドで。
        # まず .git を読むだけの速い方(日付だけ。ZIP 展開なら「ZIP 日付」)で出し、
        # 連番は git コマンドで別スレッドで数えて差し替える(_start_version_lookup)。
        # git が遅い・固まる PC でも起動を待たせないため。
        self.repo_dir = filer_update.REPO_DIR
        self.version_info = filer_update.quick_version(self.repo_dir)
        self.version = self.version_info["label"]
        self._update_busy = False
        self._restarting = False

        families = section.get("font_families")
        if not (isinstance(families, list) and families):
            families = (filer_look.MODERN_FONTS if filer_look.is_modern(self.theme)
                        else DEFAULT_FONT_FAMILIES)
        self.list_font = QFont()
        self.list_font.setFamilies([str(f) for f in families])
        self.list_font.setStyleHint(QFont.Monospace)
        self.list_font.setPointSize(core.clamp_font_size(section.get("font_size")
                                                         or DEFAULT_FONT_SIZE))
        # 一覧の字の大きさは左右の窓ごとに持つ(あふｗと同じく Shift/Ctrl+↑↓ は
        # アクティブ窓だけに効く)。窓ごとの値が無ければ、以前の共通の font_size を使う。
        # list_font は大きさの基準と、ダイアログ・メッセージ窓の字として残す。
        self.pane_font_sizes = {
            side: core.clamp_font_size(section.get(f"{side}_font_size")
                                       or self.list_font.pointSize())
            for side in ("left", "right")}
        # 一覧以外の字(メッセージ窓・パス表示・ダイアログ等)は 10pt 固定。一覧の
        # 拡大縮小(Shift/Ctrl+↑↓)にも、設定の font_size にも付いていかない
        # (2026-10-29 要望)。
        self.log_font = QFont(self.list_font)
        self.log_font.setPointSize(10)
        # 写真の★(photometa)。共通設定は R・Shift+Z を開くたびに読み直す。写真フォルダモードの
        # 自動判定の数値は settings.json の filer.photo_mode。ExifTool は初めて書くときに
        # 起こし、あっふを閉じるまで1つを使い回す(_photo_session)。
        self.photo_config = photo_config.load_config()
        self.photo_mode_params = core.normalize_photo_mode(section.get("photo_mode"))
        self._photo_session = None
        self._photo_jobs = {}           # 書き込みの番号 → (操作, 書く前の★の控え)
        self._photo_job_seq = 0
        # 閉じるときに終わるのを待つ裏のスレッド(★の読み書きなどの長い処理)。
        # 閉じ始めたら _closing を立て、以後 safe_emit は何も送らない(壊れかけの bridge に
        # Signal を送ると 0xC0000005 で落ちる)。旗の確認と emit は同じ Lock の中でやるので、
        # 「見てから送るまでの隙間」に閉じる側が割り込めない。
        self._closing = False
        self._emit_lock = threading.RLock()
        self._tracked_threads = []

        self.setWindowTitle(filer_update.window_title("", self.version))
        _mac_own_menubar(self)
        # アプリ既定(main で設定)に加え窓自体にも付ける。タスクバーが
        # 実行ファイル側の汎用アイコンを拾う環境でも窓のアイコンが勝つ。
        self.setWindowIcon(affx_icon.qicon())
        self.setObjectName("filerWindow")
        sheet = f"#filerWindow {{ background-color: {self.colors['background']}; }}"
        if filer_look.is_modern(self.theme):
            sheet += f" QSplitter::handle {{ background-color: {self.colors['background']}; }}"
        self.setStyleSheet(sheet)
        self.active_side = section.get("active") if section.get("active") in ("left", "right") else "left"

        self.bridge = ListBridge(self)
        self.bridge.finished.connect(self._on_list_finished)
        self.bridge.progress.connect(self._on_extract_progress)
        self.bridge.extracted.connect(self._on_extracted)
        self.bridge.context_done.connect(self._on_context_done)
        self.bridge.box_open_done.connect(self._on_box_open_done)
        self.bridge.drive_info.connect(self._on_drive_info)
        self.bridge.preview_ready.connect(self._on_preview_ready)
        self.bridge.hashed.connect(self._on_hashed)
        self._hash_busy = False
        self.bridge.tree_built.connect(self._on_tree_built)
        self._tree_busy = False
        # 合計ファイルサイズ(I / Shift+I)。数えている間は (番号, 中止の Event, 占有か, 見出し)。
        self.bridge.size_progress.connect(self._on_size_progress)
        self.bridge.size_done.connect(self._on_size_done)
        self._size_job = None
        self._size_seq = 0
        self._cluster_cache = {}
        # ファイル転送のキュー(_transfer 参照)。実行中の op と待ちの列。
        self.bridge.op_done.connect(self._on_op_done)
        self._op_queue = []
        self._op_running = None
        # フォルダの自動監視。表示中のフォルダの中身が外部で変わったら再読込する。
        # 指紋の走査は別スレッド、判定と再読込はここ(UIスレッド)。
        self.bridge.folder_watch.connect(self._on_folder_watch)
        self.bridge.update_checked.connect(self._on_update_checked)
        self.bridge.update_pulled.connect(self._on_update_pulled)
        self.bridge.zip_checked.connect(self._on_zip_checked)
        self.bridge.zip_applied.connect(self._on_zip_applied)
        self.bridge.version_ready.connect(self._on_version_ready)
        self.bridge.photo_meta.connect(self._on_photo_meta)
        self.bridge.photo_written.connect(self._on_photo_written)
        self.bridge.journal_replayed.connect(self._on_journal_replayed)
        # 変更記録(PhotoCuller などが付けた★)。今の末尾から読む。自分の書き込みは除く。
        self._photo_journal = photo_writer.JournalReader(photo_writer.JOURNAL_PATH)
        self._photo_journal_timer = QTimer(self)
        self._photo_journal_timer.setInterval(PHOTO_JOURNAL_MS)
        self._photo_journal_timer.timeout.connect(self._poll_photo_journal)
        self._photo_journal_timer.start()
        # 起動時のなめ読み(閉じている間に付いた★を永続キャッシュへ反映する)。窓が出てから1回だけ
        QTimer.singleShot(0, self._replay_photo_journal)
        self._watch_checking = False
        self._watch_timer = QTimer(self)
        self._watch_timer.setInterval(WATCH_INTERVAL_MS)
        self._watch_timer.timeout.connect(self._watch_tick)
        self._watch_timer.start()
        # プレビュー(F3)。ON の間は反対窓の場所にプレビューを出す。
        self.preview_on = False
        self.preview_side = None
        self.preview_widget = None
        self.player_mode = False                # 内蔵プレーヤで動画を再生中(↑↓ で前後の動画)
        self.viewer_mode = False                # ビュア状態(Enter で入る。Enter / Esc で出る)
        self._preview_from_enter = False        # Enter で開いたプレビューか(Esc 1回で閉じる)
        self._focus_viewer_when_ready = False   # Enter で開いたテキストは、出たらビュアへ入る
        self._preview_fullscreen = False    # 右窓から入ったプレビューはフルスクリーン
        self._preview_was_maximized = False
        # プレビューの読み込み。要求はここへ積んで1つのスレッドが読む。新しい要求が
        # 来たら、まだ読み始めていない古い要求は捨てる(最新だけ出す)。世代は
        # プレビューを閉じたときに進め、古い結果を捨てる印にする。
        self._preview_queue = []
        self._preview_lock = threading.Lock()
        self._preview_worker_on = False
        self._preview_generation = 0
        # 画像の読み込み中(まだ表示に回っていない)か。読み込み中はキーのオートリピートに
        # よるカーソル移動を捨て、長押しの速さを画像を出せる速さに合わせる
        # (_drops_repeat)。要求ごとの通し番号で、最後に積んだ画像が出たら解く。
        self._preview_seq = 0
        self._image_wait_seq = None         # 待っている画像の要求の番号(None なら待ちなし)
        self._image_wait_since = 0.0
        # 画像ビュアの手動の回転・反転と回転固定(R / L / H / V、Shift+R / Shift+L)
        self.image_turn = core.ImageTurn()
        self._preview_timer = QTimer(self)
        self._preview_timer.setSingleShot(True)
        self._preview_timer.timeout.connect(self._start_preview)

        # 左右の窓とメッセージ窓は QSplitter で区切る。境界はマウスでも動かせ、
        # Alt+矢印(あふｗと同じ)でも動かせる。どちらで動かしても同じ値を保存する。
        root = QVBoxLayout(self)
        root.setContentsMargins(4, 4, 4, 4)
        root.setSpacing(0)
        self.vsplit = QSplitter(Qt.Vertical, self)
        self.hsplit = QSplitter(Qt.Horizontal, self.vsplit)
        # 境界は窓の端まで寄せられる(片方を畳み切るのも可。2026-10-29 要望)。
        # False だと各窓の最小サイズで止まってしまい、端まで寄せられない。
        self.hsplit.setChildrenCollapsible(True)
        self.vsplit.setChildrenCollapsible(False)
        self.hsplit.setHandleWidth(4)
        self.vsplit.setHandleWidth(4)
        self.left = Pane(self, "left")
        self.right = Pane(self, "right")
        self.hsplit.addWidget(self.left)
        self.hsplit.addWidget(self.right)

        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setFocusPolicy(Qt.NoFocus)
        self.log_view.setMaximumBlockCount(500)
        self.log_view.setFont(self.log_font)
        self.log_view.setStyleSheet(
            f"background-color: {self.colors['log_background']}; color: {self.colors['log_text']};"
            " border: none;")
        self.log_view.setMinimumHeight(self._log_height(core.LOG_LINES_MIN))
        self.vsplit.addWidget(self.hsplit)
        self.vsplit.addWidget(self.log_view)
        # 窓の大きさを変えたときは、増えた分をファイル窓に回す(メッセージ窓は行数を保つ)。
        self.vsplit.setStretchFactor(0, 1)
        self.vsplit.setStretchFactor(1, 0)
        self.hsplit.splitterMoved.connect(self._on_hsplit_moved)
        self.vsplit.splitterMoved.connect(self._on_vsplit_moved)
        # 左右の仕切りのダブルクリックで中央へ戻す(eventFilter 参照)。
        self.hsplit.handle(1).installEventFilter(self)
        root.addWidget(self.vsplit)

        # ファンクションキーの段(F1〜F12。押したのと同じコマンドを走らせるボタン)と、
        # 一番下のステータスバー。字はメッセージ窓と同じ基準の大きさ。
        self.fkey_bar = QWidget(self)
        fkey_layout = QHBoxLayout(self.fkey_bar)
        fkey_layout.setContentsMargins(0, 0, 0, 0)
        fkey_layout.setSpacing(1)
        self.fkey_buttons = []
        c = self.colors
        for number in range(1, core.FKEY_COUNT + 1):
            button = QPushButton(self.fkey_bar)
            button.setFocusPolicy(Qt.NoFocus)   # ファイル窓からフォーカスを奪わない
            button.setFont(self.log_font)
            button.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
            button.setFixedHeight(QFontMetrics(self.log_font).height() + 2)
            button.setStyleSheet(
                f"QPushButton {{ background-color: {c['fkey_background']}; color: {c['fkey_text']};"
                f" border: 1px solid {c['fkey_border']}; padding: 0px; }}")
            button.clicked.connect(lambda _checked=False, n=number: self.press_fkey(n))
            fkey_layout.addWidget(button, 1)
            self.fkey_buttons.append(button)
        root.addWidget(self.fkey_bar)
        self.fkey_bar.setVisible(self.show_fkey_bar)

        self.status_bar = QWidget(self)
        self.status_bar.setObjectName("filerStatus")
        self.status_bar.setStyleSheet(
            f"#filerStatus {{ background-color: {c['status_background']}; }}"
            f" #filerStatus QLabel {{ color: {c['status_text']}; }}")
        status_layout = QHBoxLayout(self.status_bar)
        status_layout.setContentsMargins(4, 0, 4, 0)
        status_layout.setSpacing(12)
        self.status_labels = []
        # 状態 / 名前 / サイズ / 日時 / 属性。名前だけが伸び、ほかは字の幅ぶん。
        for stretch, align in ((2, Qt.AlignLeft), (5, Qt.AlignLeft), (2, Qt.AlignRight),
                               (2, Qt.AlignLeft), (1, Qt.AlignLeft)):
            label = QLabel(self.status_bar)
            label.setTextFormat(Qt.PlainText)
            label.setFont(self.log_font)
            label.setAlignment(align | Qt.AlignVCenter)
            label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
            label.setFixedHeight(QFontMetrics(self.log_font).height())
            status_layout.addWidget(label, stretch)
            self.status_labels.append(label)
        root.addWidget(self.status_bar)
        self.update_fkey_bar(Qt.NoModifier)

        self._restore_geometry(section)
        for pane in (self.left, self.right):
            pane.apply_style()
        self.update_status_bar()
        self._start_version_lookup()    # メッセージ窓ができてから(ログに版を出す)

    # --- 窓の位置と前回のパス ---
    def _restore_geometry(self, section) -> None:
        geometry = section.get("geometry")
        restored = False
        if isinstance(geometry, list) and len(geometry) == 4:
            try:
                x, y, w, h = (int(v) for v in geometry)
                rect = QRect(x, y, max(w, 400), max(h, 300))
                # 前回と画面構成が違う(モニタを外した等)なら、見えない所に出さない。
                if any(s.availableGeometry().intersects(rect) for s in QGuiApplication.screens()):
                    self.setGeometry(rect)
                    restored = True
            except (TypeError, ValueError):
                pass
        if not restored:
            screen = QGuiApplication.primaryScreen()
            area = screen.availableGeometry() if screen else QRect(0, 0, 1280, 800)
            w, h = min(1100, area.width() - 40), min(700, area.height() - 40)
            self.setGeometry(area.x() + (area.width() - w) // 2,
                             area.y() + (area.height() - h) // 2, w, h)
        self._start_maximized = bool(section.get("maximized"))

    # --- 窓の配分(左右の境界とメッセージ窓の高さ) ---
    def _log_height(self, lines: int) -> int:
        return QFontMetrics(self.log_font).lineSpacing() * lines + 10

    def _max_log_lines(self) -> int:
        """メッセージ窓の上限。窓全体の半分ほどまで。"""
        total = sum(self.vsplit.sizes()) or self.vsplit.height() or self.height()
        spacing = max(1, QFontMetrics(self.log_font).lineSpacing())
        return max(core.LOG_LINES_MIN, (total // 2 - 10) // spacing)

    def apply_layout(self) -> None:
        """split_ratio と log_lines を splitter に反映する(setSizes は splitterMoved を出さない)。"""
        width = sum(self.hsplit.sizes()) or self.hsplit.width()
        if width > 0:
            left = int(round(width * self.split_ratio))
            self.hsplit.setSizes([left, width - left])
        total = sum(self.vsplit.sizes()) or self.vsplit.height()
        if total > 0:
            self.log_lines = core.clamp_log_lines(self.log_lines, self._max_log_lines())
            log_height = min(self._log_height(self.log_lines), total - 50)
            self.vsplit.setSizes([total - log_height, log_height])
        self._ensure_active_visible()

    # --- 畳まれた窓の扱い ---
    def pane_collapsed(self, side: str) -> bool:
        """その窓が境界を端まで寄せて畳まれているか。

        まだ並べ終わっていない(左右とも幅 0)ときや、プレビューで窓が仕切りから
        外れているときは「畳まれていない」と答える(起動直後に中央へ戻したり、
        アクティブを動かしたりしないように)。"""
        sizes = self.hsplit.sizes()
        if len(sizes) < 2 or sum(sizes) <= 0:
            return False
        index = self.hsplit.indexOf(self.pane(side))
        if index < 0:
            return False
        return sizes[index] <= COLLAPSED_PANE_PX

    def _ensure_active_visible(self) -> None:
        """アクティブの窓が畳まれたら、見えている方の窓へアクティブを移す
        (あふｗの &VSPMV L/R が端へ寄せるときにカーソルを反対側へ移すのと同じ考え方)。"""
        if getattr(self, "preview_on", False) or not hasattr(self, "left"):
            return
        side = self.active_side
        other = "right" if side == "left" else "left"
        if self.pane_collapsed(side) and not self.pane_collapsed(other):
            self.activate(other)

    def center_split(self) -> None:
        """左右の境界を中央へ戻す(仕切りのダブルクリック、畳まれた窓へ移るとき)。"""
        self.split_ratio = core.DEFAULT_SPLIT_RATIO
        self.apply_layout()

    def eventFilter(self, obj, event):
        try:
            if (event.type() == QEvent.MouseButtonDblClick
                    and obj is self.hsplit.handle(1)):
                self.center_split()
                return True
        except Exception:  # noqa: BLE001  スロット内で投げ切るとプロセスごと落ちる
            _log_exception("splitHandle")
        return super().eventFilter(obj, event)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        try:
            self.apply_layout()
        except Exception:  # noqa: BLE001
            _log_exception("resize")

    def showEvent(self, event):
        super().showEvent(event)
        QTimer.singleShot(0, self._apply_layout_safely)

    def _apply_layout_safely(self) -> None:
        try:
            self.apply_layout()
        except Exception:  # noqa: BLE001
            _log_exception("layout")

    def _on_hsplit_moved(self, _pos, _index) -> None:
        try:
            sizes = self.hsplit.sizes()
            if sum(sizes) > 0:
                self.split_ratio = core.clamp_split(sizes[0] / sum(sizes))
            self._ensure_active_visible()   # マウスで畳んだときも見える側へ
        except Exception:  # noqa: BLE001
            _log_exception("hsplit")

    def _on_vsplit_moved(self, _pos, _index) -> None:
        try:
            log_height = self.vsplit.sizes()[1]
            spacing = max(1, QFontMetrics(self.log_font).lineSpacing())
            self.log_lines = core.clamp_log_lines(round((log_height - 10) / spacing),
                                                  self._max_log_lines())
        except Exception:  # noqa: BLE001
            _log_exception("vsplit")

    def start(self) -> None:
        """前回のパスで両窓を開く。無くなっていれば残っている親まで遡り、全部だめなら
        ユーザープロファイル(それも読めなければ C:\\)。"""
        section = _section(self.app_settings)
        home = os.path.expanduser("~")
        # 前回の終わりに消せなかった一時フォルダ(開いたままだったファイル)を片付ける。
        # ファイラは1つしか起きないので、残っているものはすべて前回以前のもの。
        threading.Thread(target=filer_archive.cleanup_temp, daemon=True).start()
        for pane, key in ((self.left, "left_path"), (self.right, "right_path")):
            saved = section.get(key)
            candidates = [p for p in (saved, home, "C:\\") if isinstance(p, str) and p]
            self._load_first(pane, candidates)
        self.activate(self.active_side)
        # J(ブックマーク)の初回が重くならないよう、重いモジュールを空き時間に先読みする。
        QTimer.singleShot(1000, self._preload_modules)

    def _preload_modules(self) -> None:
        """launcher(→ explorer_nav → comtypes)と picker を先に読み込んでおく。

        ファイラ本体の起動を軽く保つため、これらは使うときに読む作りだが、
        そのままだと J を初めて押したときに読み込みの時間(特に comtypes)が
        丸ごと乗り、ピッカーの立ち上がりが引っかかる。起動して少し経った
        空き時間に読み込んでしまえば、初回の J も2回目以降と同じ速さになる。
        読み込むだけで、COM のオブジェクトは作らない。"""
        if getattr(self, "_preloaded", False):
            return
        self._preloaded = True
        try:
            import launcher  # noqa: F401
            import picker  # noqa: F401
        except Exception:  # noqa: BLE001  先読みできなくても、J のときに読み直すだけ
            _log_exception("preload")

    # --- フォルダの自動監視 ---
    def _is_network_cached(self, path) -> bool:
        """そのパスがネットワーク側かどうか(ドライブごとに覚える)。

        GetDriveTypeW を2秒ごとに呼ぶのを避けるためのキャッシュ。
        UNC はドライブを経ないので、そのまま判定する。"""
        if str(path).startswith("\\\\"):
            return True
        root = os.path.splitdrive(os.path.abspath(str(path)))[0]
        if root not in self._network_drive_cache:
            self._network_drive_cache[root] = filer_shell.is_network_path(path)
        return self._network_drive_cache[root]

    def _watch_tick(self) -> None:
        """タイマーから。監視できる状態の窓があれば、指紋を取りに別スレッドを出す。

        ここ(UIスレッド)では I/O をしない。ネットワークのフォルダが固まっても
        画面が止まらないようにするため(読み込み本体と同じ作法)。
        次のどれかなら今回は見送る: 窓が見えていない / 最小化 / モーダル表示中 /
        入力欄(名前変更・絞り込み等)にフォーカス / マウスボタンを押している
        (ドラッグ中) / 前回の走査がまだ終わっていない。"""
        try:
            if self._watch_checking or not self.isVisible() or self.isMinimized():
                return
            if QApplication.activeModalWidget() is not None:
                return
            if isinstance(QApplication.focusWidget(), QLineEdit):
                return
            if QApplication.mouseButtons() != Qt.NoButton:
                return
            targets = []
            now = time.monotonic()
            for pane in (self.left, self.right):
                if (pane.path and pane.archive is None and not pane.flat
                        and pane.grep_query is None and not pane.loading
                        and not pane.flat_loading and not pane.grep_loading):
                    if self._is_network_cached(pane.path):
                        last = self._watch_network_at.get(pane.side, 0.0)
                        if now - last < self.watch_network_seconds:
                            continue        # ネットワーク側は間隔を空ける
                        self._watch_network_at[pane.side] = now
                    targets.append((pane.side, pane.path))
            if not targets:
                return
            self._watch_checking = True
            bridge = self.bridge

            def worker():
                results = {}
                for side, path in targets:
                    if not os.path.isdir(path):
                        results[side] = (path, "gone", None)
                        continue
                    try:
                        results[side] = (path, "ok", core.folder_signature(path))
                    except OSError:
                        results[side] = (path, "error", None)
                try:
                    bridge.folder_watch.emit(results)
                except RuntimeError:
                    pass  # 窓が先に閉じた

            threading.Thread(target=worker, daemon=True, name="filer-watch").start()
        except Exception:  # noqa: BLE001
            self._watch_checking = False
            _log_exception("watch_tick")

    def _on_folder_watch(self, results) -> None:
        """監視の結果を受ける。指紋が基準と違えば、その窓だけ再読込する。

        再読込は load の「同じフォルダ」経路を通るので、カーソルは名前で戻り、
        マークは keep_marks で持ち越す。書庫・フラット・検索結果は対象外
        (フラットは配下全部が対象で重いし、頻繁に変わる。検索結果は問い合わせの
        写しなので、要れば F5 で探し直す)。"""
        self._watch_checking = False
        try:
            for pane in (self.left, self.right):
                found = results.get(pane.side)
                if found is None:
                    continue
                path, status, signature = found
                if not pane.path or not core.same_dir(pane.path, path):
                    continue  # 走査の間にフォルダを移った。結果は捨てる
                if (pane.archive is not None or pane.flat or pane.grep_query is not None
                        or pane.loading or pane.flat_loading or pane.grep_loading):
                    pane.watch_signature = None
                    continue
                if status == "gone":
                    # フォルダ自体が消えた。再読込の walk_up で親へ遡らせる。
                    pane.watch_signature = None
                    pane.reload(keep_marks=True)
                elif status == "ok":
                    if pane.watch_signature is None:
                        pane.watch_signature = signature   # 基準を取るだけ
                    elif signature != pane.watch_signature:
                        pane.watch_signature = signature
                        pane.reload(keep_marks=True)
                # "error"(読めなかった)は一時的なものとして何もしない
        except Exception:  # noqa: BLE001
            _log_exception("folder_watch")

    def _load_first(self, pane, candidates) -> None:
        if not candidates:
            return
        first, rest = candidates[0], candidates[1:]
        pane.load(first, walk_up=True, on_fail=lambda: self._load_first(pane, rest))

    def save_state(self) -> None:
        geometry = (self.normalGeometry()
                    if self.isMaximized() or self.isFullScreen() else self.geometry())
        updates = {
            "geometry": [geometry.x(), geometry.y(), geometry.width(), geometry.height()],
            "maximized": self.isMaximized(),
            "active": self.active_side,
            "recent": self.recent[:RECENT_LIMIT],
            "left_sort": self.left.sort,
            "right_sort": self.right.sort,
            "split_ratio": self.split_ratio,
            "log_lines": self.log_lines,
            "left_font_size": self.left.pane_font.pointSize(),
            "right_font_size": self.right.pane_font.pointSize(),
        }
        if self.left.path:
            updates["left_path"] = self.left.path
        if self.right.path:
            updates["right_path"] = self.right.path
        save_values(self.app_settings, self.settings_path, updates)

    def confirm_losses(self, verb: str = "閉じますか") -> bool:
        """閉じると失われるもの(転送の実行中・待ち)があれば確かめる。閉じてよければ True。
        裏のスレッドごとプロセスが終わるので、黙って閉じると転送が途中で切れる。"""
        if getattr(self, "_op_running", None) is not None or getattr(self, "_op_queue", None):
            running = 1 if self._op_running is not None else 0
            if not self.confirm(
                    "あっふ",
                    f"ファイル転送が残っています（実行中 {running}件・"
                    f"待ち {len(self._op_queue)}件）。\n{verb}？",
                    default_yes=False):
                return False
        editors = getattr(self, "_text_editors", None)
        if editors:
            # 未保存のエディタは、閉じると編集中の内容が消える。窓側の
            # closeEvent でも確認は出るが、再起動(Shift+F5 含む)は
            # ここを先に通るので、まとめて止める(レビュー
            # req-20261113-99 の重大3)。
            try:
                import editor as editor_module

                dirty, unreadable = editor_module.dirty_window_state(editors)
            except Exception:  # noqa: BLE001  読めないなら止まる側に倒す
                dirty, unreadable = 0, 1
            if dirty or unreadable:
                if dirty:
                    what = f"未保存のEDDyが {dirty}窓"
                else:
                    what = "状態の読めないEDDyの窓"
                if not self.confirm(
                        "あっふ",
                        f"{what}あります。\n{verb}？",
                        default_yes=False):
                    return False
        return True

    def safe_emit(self, signal, payload) -> bool:
        """裏のスレッドから Signal を送る。閉じ始めていたら送らずに False。"""
        with self._emit_lock:
            if self._closing:
                return False
            try:
                signal.emit(payload)
            except RuntimeError:        # bridge がもう無い
                return False
        return True

    def spawn_tracked(self, target, name: str) -> threading.Thread:
        """閉じるときに終わりを待つ裏のスレッドを起こす(stop_tracked_threads)。"""
        self._tracked_threads = [t for t in self._tracked_threads if t.is_alive()]
        thread = threading.Thread(target=target, daemon=True, name=name)
        self._tracked_threads.append(thread)
        thread.start()
        return thread

    def stop_tracked_threads(self, timeout: float = 3.0) -> None:
        """以後は emit させず、起こした裏のスレッドが終わるのを待つ(長くても timeout 秒)。
        待ちきれなかったものも emit はしないので、窓を壊してよい。"""
        with self._emit_lock:
            self._closing = True
        deadline = time.monotonic() + timeout
        for thread in self._tracked_threads:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            if thread is not threading.current_thread():
                thread.join(remaining)
        self._tracked_threads = [t for t in self._tracked_threads if t.is_alive()]

    def closeEvent(self, event):
        # 再起動(Shift+F5)では確認も保存も済ませてある(保存を後継の起動と書き合わない)。
        restarting = getattr(self, "_restarting", False)
        if not restarting and not self.confirm_losses():
            event.ignore()
            return
        try:
            if not restarting:
                self.save_state()
            if self._picker is not None:
                self._picker.close()
            if self._extracting is not None:
                self._extracting["cancel"].set()
            for viewer in list(self._viewers):
                viewer.close()
            for editor_window in list(self._text_editors):
                editor_window.close()
            # ★の読み取りを止める(閉じたあとも写真を開いたままにしない)
            for pane in (self.left, self.right):
                pane._photo_cancel.set()
            self._photo_journal_timer.stop()
            # 裏のスレッド(★の読み書き)が終わるのを待ってから ExifTool と窓を壊す
            self.stop_tracked_threads()
            self._close_photo_session()
            # 書庫の中から開いたファイルの一時フォルダ。開いたままのものは消えずに残り、
            # 次の起動で片付く。
            filer_archive.cleanup_temp()
            filer_box.discard_cache()   # Box の sync.db のコピー(一時フォルダ)
        except Exception:  # noqa: BLE001  閉じられなくなるのが最悪
            _log_exception("close")
        super().closeEvent(event)

    # --- 窓の切り替え ---
    def pane(self, side: str) -> Pane:
        return self.left if side == "left" else self.right

    @property
    def active(self) -> Pane:
        return self.pane(self.active_side)

    @property
    def other(self) -> Pane:
        return self.pane("right" if self.active_side == "left" else "left")

    def activate(self, side: str, focus: bool = True) -> None:
        changed = side != self.active_side
        if changed and getattr(self, "preview_on", False) and side == self.preview_side:
            # プレビューを出している側へ移ろうとしたら、プレビューを終えて元の窓に戻す
            # (隠れたままの窓へキーが行くと、見えない所で操作してしまうため)。
            self.preview_off()
        if changed and self.active.isearch_text is not None:
            self.end_isearch()
        if changed and not getattr(self, "preview_on", False) and self.pane_collapsed(side):
            # 畳まれた窓へ移ろうとしたら(←→/Tab/クリック)、境界を中央へ戻してから移る。
            # 見えない窓をアクティブにしない。
            self.center_split()
        self.active_side = side
        if focus:
            self.active.view.setFocus()
        if changed or focus:
            for pane in (self.left, self.right):
                pane.apply_style()
        self._update_title()
        self.update_status_bar()

    def _update_title(self) -> None:
        path = self.active.path or ""
        self.setWindowTitle(filer_update.window_title(path, getattr(self, "version", "")))

    def on_pane_loaded(self, pane) -> None:
        self.recent = core.push_recent(self.recent, pane.path, RECENT_LIMIT)
        self._update_title()
        # 空き容量は読み直しのたび(ファイル操作の後も読み直しが走る)、ラベルは初めての
        # ドライブのときだけ読む。書庫の中は容量を出さないが、ラベルは書庫のあるドライブ。
        root = pane.drive_root()
        if root:
            self.request_drive_info(root, space=pane.archive is None)
        if getattr(pane, "last_load_moved", False) and pane.archive is None:
            self.record_visit(pane.path)
        if pane.is_active():
            self.update_status_bar()
            self.schedule_preview()

    # --- よく行くフォルダ(Shift+H) ---
    def record_visit(self, path: str) -> None:
        """フォルダを訪れたことを記録する(書庫の中は記録しない。呼ぶ側で除いてある)。
        記録はリポジトリの外(%LOCALAPPDATA%\\traytools)。書けなくても操作は止めない。"""
        try:
            core.frecency_add(self.frecency, path, time.time())
            core.save_store(core.FRECENCY_STORE, self.frecency)
        except (OSError, ValueError, TypeError) as e:
            print(f"[filer] よく行くフォルダを記録できません: {e}", file=sys.stderr)

    def _prune_missing_frecency(self) -> None:
        """ローカルの固定ドライブにあって、もう無いフォルダを記録から消す。ネットワーク
        ドライブ・UNC は確かめない(止まりうるので。移動に失敗したときに消す)。"""
        changed = False
        for path in list(self.frecency):
            root = core.drive_root(path)
            if not root or root.startswith("\\\\"):
                continue
            try:
                if filer_shell.drive_type(root) == filer_shell.DRIVE_FIXED and \
                        not os.path.isdir(path):
                    del self.frecency[path]
                    changed = True
            except OSError:
                continue
        if changed:
            try:
                core.save_store(core.FRECENCY_STORE, self.frecency)
            except OSError:
                pass

    def cmd_frecency_jump(self):
        """Shift+H: フォルダ/ファイル履歴をアクティブ窓に出す。

        旧「よく行くフォルダ」の選択窓はこの一覧に置き換えた(よく行くフォルダ
        ≒ 最近行ったフォルダで、同じ履歴として出す方が探しやすいため)。
        フォルダ行は frecency の記録、ファイル行は開いた記録と走査から。
        もう一度押すと開く前にいたフォルダへ戻る。"""
        pane = self.active
        if pane.hist:
            pane.close_history()
            return
        self._prune_missing_frecency()
        pane.show_history()

    # --- ドライブのラベルと容量(別スレッドで読んで覚える) ---
    def drive_label_text(self, root) -> str:
        if not root:
            return ""
        return self._drive_labels.get(os.path.normcase(root), "")

    def drive_space(self, root):
        if not root:
            return None
        return self._drive_spaces.get(os.path.normcase(root))

    def request_drive_info(self, root: str, space: bool = True) -> None:
        """ラベル(まだ知らなければ)と容量を読みに行く。読むのは別スレッドで、終わったら
        drive_info のシグナルで受け取る。同じドライブを同時に二重には読まない。
        相手が切断されたネットワークドライブで止まっても、スレッドが残るだけで窓は
        止まらない(結果が来なければ空のまま)。"""
        key = os.path.normcase(root)
        want_label = key not in self._drive_labels
        if not (want_label or space) or key in self._drive_pending:
            return
        self._drive_pending.add(key)
        bridge = self.bridge
        reader_label, reader_space = self._read_drive_label, self._read_drive_space

        def worker():
            try:
                if want_label:
                    try:
                        label = reader_label(root)
                    except Exception:  # noqa: BLE001
                        label = ""
                    bridge.drive_info.emit((key, "label", label or ""))
                if space:
                    try:
                        value = reader_space(root)
                    except Exception:  # noqa: BLE001
                        value = None
                    bridge.drive_info.emit((key, "space", value))
                bridge.drive_info.emit((key, "done", None))
            except RuntimeError:
                pass  # 窓が先に閉じた

        threading.Thread(target=worker, daemon=True, name="filer-drive").start()

    # テストではここを差し替える(実際のドライブを読まない)。
    _read_drive_label = staticmethod(filer_shell.drive_label)
    _read_drive_space = staticmethod(filer_shell.disk_space)

    def _on_drive_info(self, payload) -> None:
        try:
            key, kind, value = payload
            if kind == "label":
                self._drive_labels[key] = value
            elif kind == "space":
                if value is None:
                    self._drive_spaces.pop(key, None)
                else:
                    self._drive_spaces[key] = value
            else:
                self._drive_pending.discard(key)
                return
            for pane in (self.left, self.right):
                root = pane.drive_root()
                if root and os.path.normcase(root) == key:
                    pane.update_header()
                    pane.update_footer()
        except Exception:  # noqa: BLE001
            _log_exception("driveInfo")

    # --- ステータスバー ---
    def set_status_state(self, text: str) -> None:
        """ステータスバーの左端(処理中の内容。待機中は "Ready.")。"""
        self.status_state = text or "Ready."
        self.update_status_bar()

    def update_status_bar(self) -> None:
        if not hasattr(self, "status_labels"):
            return  # 組み立ての途中
        fields = core.status_fields(self.active.cursor_entry())
        for label, text in zip(self.status_labels, (self.status_state,) + fields):
            label.setText(text)

    # --- ファンクションキーの段 ---
    def _mods_digit(self, mods) -> int:
        digit = 0
        if mods & Qt.ShiftModifier:
            digit |= core.SHIFT
        if mods & Qt.ControlModifier:
            digit |= core.CTRL
        return digit

    def update_fkey_bar(self, mods) -> None:
        """Fキーの段の表示を、いま押している修飾(Shift / Ctrl)の割り当てに合わせる。
        Alt は切り替えない(Alt 付きの割り当ては Alt+F4 の終了だけで、押している間に
        段を書き換えても見せるものがほぼ無い。Alt はメニューの起動にも使われる)。"""
        if not hasattr(self, "fkey_buttons"):
            return
        digit = self._mods_digit(mods)
        self._fkey_mods = digit
        labels = core.fkey_labels(self.keymap, digit, self.fkey_overrides)
        for button, label in zip(self.fkey_buttons, labels):
            button.setText(label)

    def press_fkey(self, number: int) -> None:
        """Fキーの区画を押した(クリック)。そのキーを押したのと同じコマンドを走らせる。
        空の区画では何もしない。フォーカスはファイル窓に残す。"""
        try:
            command = core.fkey_command(self.keymap, self._fkey_mods, number)
            if command:
                self.run_command(command)
            self.active.view.setFocus()
        except Exception:  # noqa: BLE001
            self.log(f"エラー: {_log_exception('fkey')}")

    def changeEvent(self, event):
        super().changeEvent(event)
        try:
            # 窓から離れたら Fキーの段を素の割り当てに戻す(Shift を押したまま別の窓へ
            # 移ると、離したことが届かず切り替わったままになるため)。
            if event.type() == QEvent.ActivationChange and not self.isActiveWindow():
                self.update_fkey_bar(Qt.NoModifier)
        except Exception:  # noqa: BLE001
            _log_exception("changeEvent")

    def _on_list_finished(self, payload) -> None:
        try:
            side, request, ok, result, args = payload
            if args.get("pick"):
                self.pane(side).on_pick_loaded(request, ok, result, args)
            elif args.get("everything") is not None:
                self.pane(side).on_es_loaded(request, ok, result, args)
            elif args.get("name_search") is not None:
                self.pane(side).on_name_loaded(request, ok, result, args)
            elif args.get("grep"):
                self.pane(side).on_grep_loaded(request, ok, result, args)
            elif args.get("flat"):
                self.pane(side).on_flat_loaded(request, ok, result, args)
            elif args.get("hist"):
                self.pane(side).on_history_loaded(request, ok, result, args)
            else:
                self.pane(side).on_loaded(request, ok, result, args)
        except Exception:  # noqa: BLE001
            self.log(f"エラー: {_log_exception('list')}")

    # --- メッセージ窓 ---
    def log(self, text: str) -> None:
        self.log_view.appendPlainText(f"{datetime.now():%H:%M:%S}  {text}")
        _append_message_log(text)

    # --- 前面化(filer_launch からの "show") ---
    def listen(self) -> None:
        server = QLocalServer(self)
        if server.listen(filer_launch.SERVER_NAME):
            server.newConnection.connect(self._on_new_connection)
            self._server = server

    def _on_new_connection(self) -> None:
        try:
            while self._server is not None and self._server.hasPendingConnections():
                sock = self._server.nextPendingConnection()
                sock.readyRead.connect(lambda s=sock: self._on_ready_read(s))
                sock.disconnected.connect(sock.deleteLater)
                # 繋いだ時点で届いていることもある(readyRead を繋ぐ前に来た分)。
                if sock.bytesAvailable():
                    self._on_ready_read(sock)
        except Exception:  # noqa: BLE001  外から叩かれる入口。必ず受ける
            _log_exception("connection")

    def _on_ready_read(self, sock) -> None:
        try:
            data = bytes(sock.readAll())
            command, path = parse_command(data)
            if command is None:
                return  # 知らない依頼は無視する(返事もしない)
            if command == "navigate" and not os.path.isdir(path):
                return  # フォルダでないものへは移らない(依頼ごと無視する)
            # 受け取ったことを返す。送る側はこれを待ってから切るので、
            # 読む前に切られて依頼が消える、が起きない。
            sock.write(b"ok\n")
            sock.flush()
            if command == "navigate":
                # アクティブな窓をそのフォルダへ(履歴に積む通常の移動。
                # 入力やブックマークからの jump_to と同じ)。
                self.jump_to(path)
            self.bring_to_front()
        except Exception:  # noqa: BLE001
            _log_exception("readyRead")

    def bring_to_front(self) -> None:
        if self.isMinimized():
            self.showNormal()
        self.show()
        self.raise_()
        self.activateWindow()
        self.active.view.setFocus()
        QTimer.singleShot(0, self._ensure_foreground)

    def _ensure_foreground(self) -> None:
        """前面化ロックで activateWindow が黙って失敗したときに、もう一度だけ取りに行く
        (picker._ensure_foreground と同じ。filer_launch が前面化の権利を譲ってある)。"""
        if sys.platform == "darwin":
            filer_shell.bring_app_to_front()
            return
        try:
            # 専用の WinDLL から取る(picker の _ensure_foreground と署名が
            # 違うので、共有だと取り合いになる)
            user32 = ctypes.WinDLL("user32", use_last_error=True)
            user32.GetForegroundWindow.argtypes = []
            user32.GetForegroundWindow.restype = wintypes.HWND
            user32.SetForegroundWindow.argtypes = [wintypes.HWND]
            user32.SetForegroundWindow.restype = wintypes.BOOL
            hwnd = int(self.winId())
            if (user32.GetForegroundWindow() or 0) != hwnd:
                user32.SetForegroundWindow(wintypes.HWND(hwnd))
        except Exception:  # noqa: BLE001
            _log_exception("foreground")

    # --- キー ---
    def handle_key(self, pane, event) -> None:
        if pane.side != self.active_side:
            self.activate(pane.side, focus=False)
        mods = _event_mods(event)
        if mods & Qt.MetaModifier:
            return  # Win キーとの組み合わせは使わない
        if event.key() == Qt.Key_Escape and self.active.flat_loading:
            self.active.cancel_flat()   # Esc は「処理の中止」: フラット表示の収集を止める
            return
        if event.key() == Qt.Key_Escape and self.active.grep_loading:
            self.active.cancel_grep()   # Esc は「処理の中止」: 文字列検索を止める
            return
        if event.key() == Qt.Key_Escape and self.active.es_loading:
            self.active.cancel_es()     # Esc は「処理の中止」: Everything 検索を止める
            return
        if event.key() == Qt.Key_Escape and self.active.ns_loading:
            self.active.cancel_name_search()   # Esc は「処理の中止」: 名前検索を止める
            return
        if event.key() == Qt.Key_Escape and self.active.pick_loading:
            self.active.cancel_pick()   # Esc は「処理の中止」: ★写真抽出を止める
            return
        if event.key() == Qt.Key_Escape and self.active.hist_loading:
            self.active.cancel_history()   # Esc は「処理の中止」: 履歴の走査を止める
            return
        if event.key() == Qt.Key_Escape and self._size_job is not None:
            self.cancel_size_total()    # Esc は「処理の中止」: 合計ファイルサイズを止める
            return
        if self.active.isearch_text is not None and self._isearch_key(event):
            return
        # ビュア状態(Enter で入った)のとき: Enter / Esc / BS で出る。Tab はビュア(テキスト・
        # ブラウザ)の中へ入る。一覧にフォーカスがあるとき(md・画像・情報の表示など)も同じ。
        if (self.viewer_mode and self.preview_on and self.preview_widget is not None
                and not (mods & (Qt.ShiftModifier | Qt.ControlModifier | Qt.AltModifier))):
            if event.key() in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Escape, Qt.Key_Backspace):
                self._leave_viewer_mode()
                return
            if event.key() == Qt.Key_Tab:
                self._activate_viewer()
                return
        if event.key() == Qt.Key_Escape and self.preview_on:
            self.preview_off()      # Esc はプレビュー(F3)を抜ける
            return
        if event.key() == Qt.Key_Backspace and self.preview_on:
            self.preview_off()      # ビューア(プレビュー)中の BS もプレビューを抜ける
            return                  # (親フォルダへは行かない。2026-10-29 要望)
        vk = _vk_of(event)
        shift, ctrl, alt = (bool(mods & Qt.ShiftModifier), bool(mods & Qt.ControlModifier),
                            bool(mods & Qt.AltModifier))
        # 画像ビュア(プレビュー中でカーソルが画像)のときだけ、R / L / H / V を
        # 回転・反転に使う(あふｗの画像ビュアのキー)。ファイル一覧やテキストの
        # プレビューでは従来どおり(R=改名 など)。Shift+H / Shift+V は一覧側のまま。
        if (self.preview_on and not (ctrl or alt) and vk in IMAGE_TURN_KEYS
                and (not shift or IMAGE_TURN_KEYS[vk] in ("R", "L"))
                and core.preview_kind(pane.cursor_entry(), self.viewer_extensions) == "image"):
            self.turn_image(IMAGE_TURN_KEYS[vk], shift)
            return
        # 画像の読み込み中は、オートリピート(長押し)によるカーソル移動を捨てる。
        # 長押しの速さが画像を出せる速さになり、カーソルと表示がずれない。
        if self._drops_repeat(event):
            return
        # ログ(メッセージ窓)に選択範囲があれば、Ctrl+C はその文字列のコピーにする。
        # ログはフォーカスを持たない(NoFocus)のでキーはここへ来てしまい、通常は
        # Ctrl+英字の頭文字ジャンプに取られて、選択しても写せなかった。
        if ctrl and not shift and not alt and vk == 67:  # 67 = C
            cursor = self.log_view.textCursor()
            if cursor.hasSelection():
                QGuiApplication.clipboard().setText(
                    core.log_selection_text(cursor.selectedText()))
                return
        # プレビュー中は、本家ビューアと同じく ←→ で前・次のファイルへ移る。
        # ←→ の通常の割当(窓の切り替え)より優先。もとは「画像を表示中」だけ
        # だったが、画像とそれ以外が混ざるフォルダでは、画像でないファイルに
        # 差しかかった途端に → が窓の切り替えになってプレビューが意図せず
        # 終わってしまった(2026-10-29 指摘)。種類によらず効かせる。
        if (self.preview_on and not (shift or ctrl or alt)
                and event.key() in (Qt.Key_Left, Qt.Key_Right)):
            pane.set_cursor(pane.cursor_row()
                            + (1 if event.key() == Qt.Key_Right else -1))
            return
        code = core.scav(vk, shift, ctrl, alt)
        command = self.keymap.get(code)
        if command:
            self.run_command(command)
            return
        # Ctrl+英字 / Ctrl+数字 は頭文字ジャンプ。36 個をキー表に並べず、ここで一括で拾う
        # (filer.keys で個別に割り当てたキーは上で先に処理され、空文字で外したキーは
        # ここでも動かさない)。
        char = core.initial_jump_char(vk, shift, ctrl, alt)
        if char is not None and code not in self.disabled_keys:
            self.jump_initial(char)

    def jump_initial(self, char: str) -> None:
        pane = self.active
        row = core.initial_jump_index(pane.entries, char, pane.cursor_row())
        if row is not None:
            pane.set_cursor(row)

    def run_command(self, command: str) -> None:
        method = getattr(self, f"cmd_{command}", None)
        if method is None:
            return
        try:
            method()
        except Exception:  # noqa: BLE001  1つのコマンドの失敗で窓を落とさない
            self.log(f"エラー({command}): {_log_exception(command)}")

    # --- インクリメンタルサーチ ---
    def cmd_isearch(self) -> None:
        self.active.isearch_text = ""
        self.active.update_footer()

    def end_isearch(self) -> None:
        pane = self.active
        pane.isearch_text = None
        pane.update_footer()

    def _isearch_key(self, event) -> bool:
        """サーチ中のキー。処理したら True。矢印などは検索を終えてから通常の処理へ回す。"""
        pane = self.active
        key = event.key()
        if key in (Qt.Key_Escape, Qt.Key_Return, Qt.Key_Enter):
            self.end_isearch()
            return True
        if key == Qt.Key_Backspace:
            pane.isearch_text = pane.isearch_text[:-1]
            self._isearch_move()
            return True
        text = event.text()
        mods = _event_mods(event)
        if text and text.isprintable() and not (mods & (Qt.ControlModifier | Qt.AltModifier)):
            pane.isearch_text += text
            self._isearch_move()
            return True
        if key in (Qt.Key_Shift, Qt.Key_Control, Qt.Key_Alt):
            return True
        if core.initial_jump_char(_vk_of(event), bool(mods & Qt.ShiftModifier),
                                  bool(mods & Qt.ControlModifier),
                                  bool(mods & Qt.AltModifier)) is not None:
            # Ctrl+英数字(頭文字ジャンプ)はサーチ中は効かせない。サーチを続ける。
            return True
        self.end_isearch()
        return False

    def _isearch_move(self) -> None:
        pane = self.active
        row = core.isearch_index(pane.entries, pane.isearch_text)
        if row is not None:
            pane.set_cursor(row)
        pane.update_footer()

    # --- カーソル ---
    def cmd_cursor_up(self):
        self.active.set_cursor(self.active.cursor_row() - 1)

    def cmd_cursor_down(self):
        self.active.set_cursor(self.active.cursor_row() + 1)

    def cmd_page_up(self):
        self.active.set_cursor(self.active.cursor_row() - self.active.page_rows())

    def cmd_page_down(self):
        self.active.set_cursor(self.active.cursor_row() + self.active.page_rows())

    def cmd_cursor_top(self):
        self.active.set_cursor(0)

    def cmd_cursor_bottom(self):
        self.active.set_cursor(len(self.active.entries) - 1)

    # --- 窓・フォルダ移動 ---
    def cmd_focus_left(self):
        target = core.arrow_target(self.active_side, "left")
        if target:
            self.activate(target)

    def cmd_focus_right(self):
        target = core.arrow_target(self.active_side, "right")
        if target:
            self.activate(target)

    def cmd_switch(self):
        self.activate("right" if self.active_side == "left" else "left")

    def cmd_parent(self):
        pane = self.active
        if pane.hist:
            # 履歴での BS は「開く前にいたフォルダへ戻る」(一時置き場と同じ作法)。
            pane.close_history()
            return
        if pane.stash:
            # 置き場での BS は「開く前にいたフォルダへ戻る」(フラット表示と同じ作法)。
            pane.close_stash()
            return
        if not pane.path:
            return
        if pane.flat or pane.flat_loading or pane.es_loading or pane.pick_loading:
            # フラット表示中の BS は「通常の表示へ戻る」(親へは行かない)。
            # 検索結果(G / Shift+F)・★写真抽出もフラット表示の形なので同じ。
            pane.load(pane.path, history=None)
            return
        parent = core.parent_of(pane.path)
        if parent is None:
            # ドライブのルートでは、BS でドライブの選択へ(2026-10-29 要望)。
            self.cmd_drive()
            return
        # 親に移ったら、いま居たフォルダにカーソルを合わせる(あふｗと同じ)。
        pane.load(parent, focus=os.path.basename(core.normalize_dir(pane.path)))

    def cmd_enter(self):
        pane = self.active
        entry = pane.cursor_entry()
        if entry is None:
            return
        if entry.is_parent:
            self.cmd_parent()
        elif (sys.platform == "darwin" and entry.is_dir and pane.archive is None
              and filer_shell.is_app(os.path.join(pane.path, entry.name))):
            # Mac のアプリ(.app)は中身がフォルダ。Windows の exe と同じ1つのものとして開く。
            # 中を見たいときは F7 の「パッケージの中を開く」。
            self._open_file(entry)
        elif entry.is_dir:
            pane.load(os.path.join(pane.path, entry.name))
        elif pane.archive is None and filer_archive.is_archive_name(entry.name):
            # 書庫ファイルは中へ入る(あふｗの仮想フォルダ)。関連付けで開きたいときは Ctrl+Enter。
            pane.load(os.path.join(pane.path, entry.name))
        elif core.default_app_for(entry.name, self.default_apps) is None:
            # どの種類でも、反対窓のビュア(内蔵ビュア)で開く。もう一度 Enter / Esc で閉じる。
            # 対応していない種類は、名前・サイズ・日時・属性だけを出す。編集や関連付けで
            # 開くのは Ctrl+Enter のメニューから。filer.default_apps に登録した拡張子だけは、
            # 登録したアプリで開く(自分で決めた割り当てを優先)。
            self._open_in_viewer()
        else:
            self._open_file(entry)

    def _open_in_viewer(self) -> None:
        """Enter: プレビューを出して(出ていればそのまま)ビュア状態に入る。"""
        if self.preview_on:
            self.schedule_preview(immediate=True)
        else:
            self.preview_show()
            self._preview_from_enter = True     # Enter で開いたので、出るときに閉じる
        self._enter_viewer_mode()

    # --- 簡易テキストビュア ---
    def _view_entry(self, entry) -> None:
        pane = self.active
        display = os.path.join(pane.path, entry.name)
        if pane.archive is not None:
            # 書庫の中のファイルは一時フォルダへ取り出してから開く。表示名は書庫の中のパス。
            self._extract_to_temp([entry], lambda paths: self.open_viewer(paths[0], display))
            return
        self.open_viewer(display)

    def _viewer_nav_callback(self, path: str):
        """ビュアの ←→(ファイル間移動)の行き先を返す callback を作る。

        開いた時点のアクティブな窓の並びの中で、ビュアで開けるファイル
        (テキスト拡張子)だけを順に移る。端では None を返す。書庫の中の
        ファイルや、窓の並びに無いファイルでは移動できない(None)。"""
        pane = self.active
        if pane is None or pane.archive is not None:
            return None
        targets = []
        for entry in pane.entries:
            if entry.is_dir or entry.is_parent:
                continue
            if core.opens_in_viewer(entry.name, self.viewer_extensions):
                targets.append(os.path.join(pane.path, entry.name))
        try:
            state = {"index": targets.index(path)}
        except ValueError:
            return None

        def navigate(step):
            nxt = state["index"] + step
            if 0 <= nxt < len(targets):
                state["index"] = nxt
                return targets[nxt], targets[nxt]
            return None

        return navigate

    def open_viewer(self, path: str, title: str = None):
        """ビュアの窓を開く(モードレス。いくつ開いてもよい)。開いた窓を返す。"""
        import filer_viewer  # 使うときに読む(ファイラの起動を軽く保つ)

        section = _section(self.app_settings)
        geometry = section.get("viewer_geometry")
        if not (isinstance(geometry, list) and len(geometry) == 4
                and all(isinstance(v, int) for v in geometry)
                and any(s.availableGeometry().intersects(QRect(*geometry))
                        for s in QGuiApplication.screens())):
            geometry = None
        colors = {"background": self.colors["background"], "text": self.colors["text"]}
        try:
            viewer = filer_viewer.TextViewer(
                path, title_name=title or path, font=self.active.pane_font, colors=colors,
                editor_callback=lambda p: self._open_in_editor([p]),
                text_editor_callback=self.open_text_editor,
                nav_callback=self._viewer_nav_callback(path), geometry=geometry)
        except OSError as e:
            self.log(f"ビュアで開けません: {path}  ({e})")
            return None
        viewer.closed.connect(lambda geo, v=viewer: self._on_viewer_closed(v, geo))
        self._viewers.append(viewer)
        viewer.show()
        viewer.raise_()
        viewer.activateWindow()
        viewer.area.setFocus()
        self.log(f"ビュア: {title or path}")
        return viewer

    def _on_viewer_closed(self, viewer, geometry) -> None:
        try:
            if viewer in self._viewers:
                self._viewers.remove(viewer)
            save_values(self.app_settings, self.settings_path, {"viewer_geometry": geometry})
            if self.isVisible():
                # 閉じたらファイラへ戻る(キーがすぐ効くように)。
                self.activateWindow()
                self.active.view.setFocus()
        except Exception:  # noqa: BLE001
            _log_exception("viewerClosed")

    # --- 内蔵テキストエディタ ---
    def open_text_editor(self, path: str):
        """内蔵テキストエディタ(editor/)の窓を開く(モードレス。いくつ開いても
        よい)。開いた窓を返す。Ctrl+Enter の &TEDIT から来る。

        同じファイルを既に開いている窓があれば、新しく作らずそちらを
        前に出す(二重に開くと、別々の編集が上書きし合うため)。"""
        import editor as editor_module  # 使うときに読む(ファイラの起動を軽く保つ)

        existing = editor_module.find_window_for_path(
            self._text_editors, path)
        if existing is not None:
            # そのファイルのタブを前に出す(窓の中のタブ切り替え)。
            activate = getattr(existing, "activate_path", None)
            if activate is not None:
                activate(path)
            existing.show()
            existing.raise_()
            existing.activateWindow()
            self.log(f"エディタ(開いています): {path}")
            return existing

        section = _section(self.app_settings)
        geometry = section.get("editor_geometry")
        if not (isinstance(geometry, list) and len(geometry) == 4
                and all(isinstance(v, int) for v in geometry)
                and any(s.availableGeometry().intersects(QRect(*geometry))
                        for s in QGuiApplication.screens())):
            geometry = None
        editor_section = self.app_settings.get("editor") or {}
        # フォントは渡さない。エディタの設定(editor 節の family /
        # size)が優先され、トレイから開いた窓と同じ見た目になる
        # (レビュー項目4。以前は pane_font を渡していたため、あっふ
        # 経由では MS Gothic 等の設定が効かなかった)。
        window = editor_module.create_window(
            path, geometry=geometry,
            keymap_overrides=editor_section.get("keymap"),
            editor_settings=editor_section,
            on_settings_change=self._save_editor_settings,
            session_path=editor_module.default_session_path())
        window.closed.connect(
            lambda geo, w=window: self._on_text_editor_closed(w, geo))
        self._text_editors.append(window)
        window.show()
        window.raise_()
        window.activateWindow()
        self.log(f"エディタ: {path}")
        return window

    def _save_editor_settings(self, updates) -> None:
        """エディタの表示・フォント・正規表現の変更を editor 節へ保存する
        (窓側の on_settings_change から差分だけ渡ってくる)。"""
        try:
            settings_module.update_settings_section(
                "editor", updates, self.settings_path)
            section = self.app_settings.get("editor")
            if isinstance(section, dict):
                section.update(updates)
        except Exception:  # noqa: BLE001  覚えられないだけ。操作は止めない
            _log_exception("editorSettingsSave")

    def _on_text_editor_closed(self, window, geometry) -> None:
        try:
            if window in self._text_editors:
                self._text_editors.remove(window)
            save_values(self.app_settings, self.settings_path,
                        {"editor_geometry": geometry})
            if self.isVisible():
                self.activateWindow()
                self.active.view.setFocus()
        except Exception:  # noqa: BLE001
            _log_exception("textEditorClosed")

    def cmd_open_assoc(self):
        entry = self.active.cursor_entry()
        if entry is None or entry.is_parent:
            return
        self._open_file(entry)

    def _open_file(self, entry) -> None:
        pane = self.active
        if pane.archive is not None:
            # 書庫の中のファイルは一時フォルダへ取り出してから開く。
            self._extract_to_temp([entry],
                                  lambda paths: self._open_path(paths[0], record=False))
            return
        self._open_path(os.path.join(pane.path, entry.name))

    def _open_path(self, path: str, record: bool = True) -> None:
        """ファイルを開く。拡張子ごとの既定アプリ(filer.default_apps)に登録が
        あれば関連付けでなくそのアプリで開く。起動に失敗したら関連付けで開く。"""
        command = None if os.path.isdir(path) else core.default_app_for(
            path, self.default_apps)
        if command:
            import filer_extmenu  # コマンドの分け方はツールと同じものを使う

            argv = filer_extmenu.os_argv(filer_extmenu.split_command(command) + [path])
            try:
                subprocess.Popen(argv, close_fds=True)
                self.log(f"開く: {path}（{command}）")
            except OSError as e:
                self.log(f"開けません: {path}（{command}: {e}）。関連付けで開きます")
                self._startfile(path, record=record)
                return
            if record:
                self.record_opened_file(path)
            return
        self._startfile(path, record=record)

    def _startfile(self, path: str, record: bool = True) -> None:
        try:
            _os_startfile(path)
            self.log(f"開く: {path}")
        except OSError as e:
            self.log(f"開けません: {path}  ({e})")
            return
        if record:
            self.record_opened_file(path)

    # --- 開いたファイルの記録(履歴 Shift+H) ---
    def record_opened_file(self, path: str) -> None:
        """関連付けでファイルを開いたことを記録する(履歴のファイル行の材料)。

        フォルダは記録しない。書庫の中身は呼び出し側(_startfile の record=False)
        で除いてある。書けなくても操作は止めない(frecency の記録と同じ)。"""
        try:
            if not os.path.isfile(path):
                return
            core.file_history_add(self.file_history, path, time.time())
            core.save_store(core.FILE_HISTORY_STORE, self.file_history)
        except (OSError, ValueError, TypeError) as e:
            print(f"[filer] 開いたファイルを記録できません: {e}", file=sys.stderr)

    def forget_opened_files(self, paths) -> None:
        """消えていた開いたファイルを記録から外す(履歴を出したときに呼ばれる)。"""
        changed = False
        for path in paths:
            key = next((k for k in self.file_history
                        if core.history_key(k) == core.history_key(path)), None)
            if key is not None:
                del self.file_history[key]
                changed = True
        if changed:
            try:
                core.save_store(core.FILE_HISTORY_STORE, self.file_history)
            except OSError:
                pass

    def cmd_open_in_other(self):
        """Shift+Enter: カーソルのフォルダを反対窓で開く。ファイルならエディタで開く。

        あふｗの Shift+Enter はエディタだが、フォルダをエディタへ渡しても開けないので、
        フォルダのときだけ反対窓で開く動きに倒した(2026-10-26 ユーザー要望)。対象は
        マークではなくカーソル行。`..` のときは親フォルダを反対窓で開く。書庫の中の
        フォルダも、cmd_enter と同じパスの組み立てで反対窓へ渡せる。"""
        pane = self.active
        entry = pane.cursor_entry()
        if entry is not None and entry.is_dir:
            if entry.is_parent:
                parent = core.parent_of(pane.path) if pane.path else None
                if parent is not None:
                    self.other.load(parent)
            else:
                self.other.load(os.path.join(pane.path, entry.name))
            return
        self.cmd_edit()

    def cmd_edit(self):
        files = [e for e in self.active.targets() if not e.is_dir]
        if not files:
            return
        # 画像をマークしたまま E / V を押すと、その枚数だけエディタで画像を開こうとして
        # しまう。画像(RAW も)が混ざっていたら確かめる。既定は「いいえ」。
        images = sum(1 for e in files if photo_xmp.is_photo(e.name))
        if images and not self.confirm(
                "あっふ", f"画像 {images} 件を含む {len(files)} 件をエディタで開きますか？",
                default_yes=False):
            return
        if self.active.archive is not None:
            self._extract_to_temp(files, self._open_in_editor)
            return
        self._open_in_editor([os.path.join(self.active.path, e.name) for e in files])

    # --- 内蔵テキストエディタで開く(E / Ctrl+E / 右クリック / プレビュー中も同じ) ---
    def _editor_open_state(self, name: str) -> str:
        """ファイル名から、EDDy で開くかの判定を1つにまとめたもの。

        戻り値は "open"(そのまま開く) / "ask"(開く前に聞く) /
        "never"(開かない)。E キー・右クリックメニュー・Ctrl+Enter
        の出し分けは、すべてここを通す(入口ごとに判定がずれると
        「E では開くのに右クリックに出ない」が起きるため)。

        - ビュア表にある、または E キーで「開く」と覚えた拡張子
          → "open"
        - E キーで「開かない」と覚えた拡張子 → "never"
        - それ以外(表に無く未回答。拡張子の無いファイルを含む)
          → "ask"(拡張子の無いファイルは覚える先が無いので、
          毎回 "ask" のまま)"""
        if core.opens_in_viewer(name, self.viewer_extensions):
            return "open"
        ext = os.path.splitext(name)[1].lstrip(".").lower()
        if ext:
            remembered = self._editor_open_extensions.get(ext)
            if remembered is True:
                return "open"
            if remembered is False:
                return "never"
        return "ask"

    def _text_editor_entries(self, pane) -> list:
        """右クリックメニューに「EDDyで開く」を出すかどうかの判定に
        使う対象(マーク、無ければカーソル行のうち、フォルダでなく、
        EDDy で開く判定が "never" でないもの)。

        判定は E キーと共通(_editor_open_state)。表に無い未回答の
        拡張子も対象に入り、メニューを押したときに E キーと同じ
        確認が出る(_open_targets_in_text_editor)。"""
        return [e for e in pane.targets()
                if not e.is_dir
                and self._editor_open_state(e.name) != "never"]

    def cmd_text_editor(self):
        self._open_targets_in_text_editor(self.active)

    def cmd_script_runner(self):
        """スクリプト実行パネル(別プロセス)を開く。ダウンロードフォルダへ
        届いたスクリプトのチェックと実行はあちらで行う。"""
        import script_runner_launch  # 使うときに読む(ファイラの起動を軽く保つ)

        try:
            script_runner_launch.start(self.settings_path)
        except OSError as e:
            self.log(f"スクリプト実行パネルを起動できません ({e})")

    def ask_open_in_editor(self, ext: str, count: int) -> bool:
        """表に無い拡張子のファイルを EDDy で開くか聞く。ext は点なし・
        小文字(空文字は拡張子なし)、count は件数。テストからは
        差し替えられる。"""
        if ext:
            text = (f"「.{ext}」のファイル（{count} 件）を EDDy で開きますか？\n"
                    "答えはこの拡張子について覚え、次からは聞きません。\n"
                    "画像などのバイナリは、保存すると壊れます。")
        else:
            text = (f"拡張子の無いファイル（{count} 件）を EDDy で開きますか？\n"
                    "拡張子が無いので、次も聞きます。\n"
                    "画像などのバイナリは、保存すると壊れます。")
        answer = QMessageBox.question(
            self, "EDDyで開く", text,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No)
        return answer == QMessageBox.StandardButton.Yes

    def _remember_editor_open(self, ext: str, open_it: bool) -> None:
        """E キーで聞いた答えを、拡張子ごとに settings へ覚える。
        save_values の作法で、そのキーだけを書き換える。"""
        self._editor_open_extensions[ext] = open_it
        save_values(self.app_settings, self.settings_path,
                    {"editor_open_extensions":
                     dict(self._editor_open_extensions)})

    def _open_targets_in_text_editor(self, pane) -> None:
        """E / Ctrl+E: 対象を内蔵テキストエディタ(editor/)で開く。

        書庫の中は &TEDIT と同じく、一時フォルダへ取り出してから
        開く(保存は取り出した側に書かれる)。同じファイルを二重に
        開かないのは open_text_editor の側の作法。

        拡張子がビュア表にあるものはそのまま開く。表に無い拡張子は
        「EDDy で開きますか」と一度だけ聞き、答えは拡張子ごとに
        settings へ覚える(開く＝次から聞かずに開く、開かない＝次から
        聞かずに開かない)。拡張子の無いファイルは覚える先が無いので
        毎回聞く。フォルダは対象にしない。"""
        files = [e for e in pane.targets() if not e.is_dir]
        if not files:
            return
        to_open = []
        skipped = 0
        # 判定は _editor_open_state に一本化(E キー・右クリック・
        # Ctrl+Enter で共通)。"ask" のものは拡張子ごとにまとめる
        # (拡張子ごとに1回聞く)。
        by_ext = {}
        noext = []
        for e in files:
            state = self._editor_open_state(e.name)
            if state == "open":
                to_open.append(e)
                continue
            if state == "never":
                skipped += 1
                continue
            ext = os.path.splitext(e.name)[1].lstrip(".").lower()
            if ext:
                by_ext.setdefault(ext, []).append(e)
            else:
                noext.append(e)
        for ext, entries in by_ext.items():
            if self.ask_open_in_editor(ext, len(entries)):
                self._remember_editor_open(ext, True)
                to_open.extend(entries)
            else:
                self._remember_editor_open(ext, False)
                skipped += len(entries)
        if noext:
            if self.ask_open_in_editor("", len(noext)):
                to_open.extend(noext)
            else:
                skipped += len(noext)
        if not to_open:
            self.log("エディタ: 開くファイルがありません")
            return
        if skipped:
            self.log(f"エディタ: 開かない {skipped} 件は除きました")
        if pane.archive is not None:
            self._extract_to_temp(
                to_open,
                lambda taken: [self.open_text_editor(p) for p in taken],
                pane=pane)
            return
        for e in to_open:
            self.open_text_editor(os.path.join(pane.path, e.name))

    def _open_path_in_text_editor_asking(self, path: str) -> None:
        """パス1件を EDDy で開く(Ctrl+Enter メニューの「EDDyで開く」用)。

        判定は _editor_open_state(E キーと共通)。"ask"(表に無く
        未回答)なら、E キーと同じ確認を出して答えを覚えてから
        開く。"never" なら何もしない(出し分けで項目自体が出ない
        はずだが、念のため)。"""
        state = self._editor_open_state(os.path.basename(path))
        if state == "never":
            return
        if state == "ask":
            ext = os.path.splitext(path)[1].lstrip(".").lower()
            if ext:
                if not self.ask_open_in_editor(ext, 1):
                    self._remember_editor_open(ext, False)
                    return
                self._remember_editor_open(ext, True)
            elif not self.ask_open_in_editor("", 1):
                return
        self.open_text_editor(path)

    def build_editor_context_menu(self, pane):
        """一覧の右クリックメニュー。内蔵エディタで開ける対象がある
        ときだけ「EDDyで開く」を持つ QMenu を返す。無ければ None
        (従来どおり何も出さない)。"""
        if not self._text_editor_entries(pane):
            return None
        menu = QMenu()
        action = menu.addAction("EDDyで開く")
        action.triggered.connect(
            lambda _checked=False, p=pane: self._open_targets_in_text_editor(p))
        return menu

    def _open_in_editor(self, paths) -> None:
        # 1ファイルずつ起こす。メモ帳は引数を1つしか受け取らないので、まとめて渡すと
        # 2つ目以降が「ファイル名の続き」と解釈されて開けない。
        opened = 0
        for path in paths:
            try:
                subprocess.Popen(filer_extmenu.os_argv([self.editor, path]), close_fds=True)
                opened += 1
            except OSError as e:
                self.log(f"エディタを起動できません: {self.editor}  ({e})")
                break
        if opened:
            self.log(f"エディタ: {opened}ファイル ({self.editor})")

    # --- 外のアプリで開く(F9 / F10) ---
    def _real_folder(self):
        """いまの窓の実フォルダ。書庫の中なら書庫ファイルのあるフォルダ(書庫の中の
        パスは PowerShell もエクスプローラも開けない)。"""
        pane = self.active
        if pane.archive is not None:
            return os.path.dirname(pane.archive[0])
        return pane.path

    # --- エクスプローラの右クリックメニュー(F7) ---
    def cmd_context_menu(self):
        """F7: マーク(無ければカーソル行。".." ならいまのフォルダ自身)のコンテキストメニュー。

        メニューは COM(IContextMenu)でしか出せないので、子プロセス filer_contextmenu.py に
        出させる。シェル拡張がまるごと読み込まれる場所なので、ファイラ本体には持ち込まない
        (落ちても子プロセスだけで済む。CLAUDE.md の COM の項)。終わりは待たずに戻り、
        終わったら両窓を読み直す(削除・改名・貼り付けなどをメニューから行った場合)。"""
        pane = self.active
        if pane.archive is not None:
            self.log("書庫内ではコンテキストメニューは使えません")
            return
        if not pane.path:
            return
        paths = core.context_targets(pane.path, pane.entries, pane.marks, pane.cursor_row())
        if not paths:
            return
        if len({os.path.normcase(os.path.dirname(p)) for p in paths}) > 1:
            # フラット表示で別々のフォルダのものをマークしたとき。エクスプローラの
            # メニューは同じフォルダの中のものしか1つにまとめられない。
            self.log("右クリックメニュー: 別々のフォルダのものは1つのメニューにできません")
            return
        x, y = self._context_point(pane)
        self.spawn_context_menu(paths, x, y)

    def _context_point(self, pane):
        """メニューを出す位置(物理ピクセルの画面座標)。カーソル行の左下。"""
        view = pane.view
        rect = view.visualRect(view.currentIndex())
        local = rect.bottomLeft() if rect.isValid() else view.viewport().rect().center()
        point = view.viewport().mapToGlobal(local)
        screen = QGuiApplication.screenAt(point) or self.screen()
        if screen is None:
            return point.x(), point.y()
        origin = screen.geometry().topLeft()
        return core.to_native_point(point.x(), point.y(), origin.x(), origin.y(),
                                    screen.devicePixelRatio())

    def _mac_context_menu(self, paths) -> None:
        """Mac の F7。Finder のメニューは外から出せないので、よく使う項目だけの小さなメニューを出す。"""
        view = self.active.view
        rect = view.visualRect(view.currentIndex())
        local = rect.bottomLeft() if rect.isValid() else view.viewport().rect().center()
        menu = QMenu(self)
        actions = [
            ("開く", lambda: [filer_shell.open_path(p) for p in paths]),
            ("Finder で表示", lambda: filer_shell.reveal_in_finder(paths)),
            ("情報を見る", lambda: filer_shell.show_info(paths)),
            ("クイックルック", lambda: filer_shell.quick_look(paths)),
        ]
        if len(paths) == 1 and filer_shell.is_app(paths[0]):
            actions.append(("パッケージの中を開く", lambda: self.active.load(paths[0])))
        for label, fn in actions:
            menu.addAction(label).triggered.connect(
                lambda _checked=False, fn=fn, label=label: self._mac_run(label, fn))
            if label == "開く":
                self._mac_open_with_menu(menu, paths)
        menu.setActiveAction(menu.actions()[0])     # すぐ ↑↓ Enter で選べるように
        menu.popup(view.viewport().mapToGlobal(local))

    def _mac_open_with_menu(self, menu, paths) -> None:
        """F7 の「このアプリケーションで開く」。どの対象も開けるアプリだけを並べる。"""
        kinds = {"folder" if os.path.isdir(p) else os.path.splitext(p)[1].lstrip(".").lower()
                 for p in paths}
        apps = None
        for kind in sorted(kinds):
            found = filer_shell.assoc_apps(kind)
            apps = found if apps is None else [a for a in apps if a in found]
        if not apps:
            return
        sub = menu.addMenu("このアプリケーションで開く")
        for app in apps[:20]:
            name = filer_shell.app_display_name(app)
            sub.addAction(name).triggered.connect(
                lambda _checked=False, app=app, name=name: self._mac_run(
                    name, lambda: filer_shell.open_with(app, paths)))

    def _mac_run(self, label: str, fn) -> None:
        try:
            fn()
        except OSError as e:
            self.log(f"{label}: できません  ({e})")

    def spawn_context_menu(self, paths, x: int, y: int) -> None:
        if sys.platform == "darwin":
            self._mac_context_menu(paths)
            return
        args = core.context_menu_args(paths, x, y, self._hwnd())
        if args is None:
            # マークが多くて引数に載らない。一時 JSON で渡す(子が読んだら消す)。
            fd, json_path = tempfile.mkstemp(prefix="filer_ctx_", suffix=".json")
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(core.context_menu_payload(paths, x, y, self._hwnd()), f,
                          ensure_ascii=False)
            args = ["--json", json_path]
        argv = [pythonw_executable(), str(CONTEXT_MENU_SCRIPT)] + args
        # メニューの持ち主(子の非表示窓)が前面を取れるように、権利を譲ってから起こす。
        filer_launch._allow_foreground()
        try:
            proc = subprocess.Popen(argv, close_fds=True)
        except OSError as e:
            self.log(f"コンテキストメニューを起動できません  ({e})")
            return
        bridge = self.bridge

        def wait():
            try:
                code = proc.wait()
            except Exception:  # noqa: BLE001
                code = -1
            try:
                bridge.context_done.emit(code)
            except RuntimeError:
                pass  # 窓が先に閉じた

        threading.Thread(target=wait, daemon=True, name="filer-contextmenu").start()

    def open_on_box(self, paths) -> None:
        """Ctrl+Enter「Box.comで開く」: Box Drive 自身の右クリック項目「Box.comで表示」を、
        F7 と同じ子プロセス(filer_contextmenu.py --item)に画面へ出さず実行させる。Box が
        ブラウザを開く。こちらで組み立てた URL ではなく Box 自身の項目を使うので確かで、
        C→P で作る URL の独立した確認にもなる。UI は止めない(子の終了は別スレッドで待つ)。"""
        for path in list(paths)[:5]:      # 項目は1件ずつにしか出ないので1件ずつ。多すぎる開き方はしない
            args = core.context_menu_args([path], 0, 0, self._hwnd(),
                                          items=filer_box.VIEW_ON_BOX_ITEMS)
            if args is None:
                self.log(f"Box: パスが長すぎて開けません: {os.path.basename(path)}")
                continue
            # 子が前面(ブラウザ)を取れるように、権利を譲ってから起こす
            filer_launch._allow_foreground()
            try:
                proc = subprocess.Popen([pythonw_executable(), str(CONTEXT_MENU_SCRIPT)] + args,
                                        close_fds=True)
            except OSError as e:
                self.log(f"Box: 起動できません  ({e})")
                continue
            self.log(f"Box.comで開く: {path}")
            bridge = self.bridge

            def wait(proc=proc, path=path):
                try:
                    code = proc.wait()
                except Exception:  # noqa: BLE001
                    code = -1
                try:
                    bridge.box_open_done.emit((path, code))
                except RuntimeError:
                    pass  # 窓が先に閉じた

            threading.Thread(target=wait, daemon=True, name="filer-boxopen").start()

    def _on_box_open_done(self, info) -> None:
        try:
            path, code = info
            if code == 3:
                self.log("Box: 右クリックに「Box.comで表示」が見つかりません")
            elif code not in (0, None):
                self.log(f"Box: Box.comで開けませんでした（終了コード {code}）: "
                         f"{os.path.basename(path)}")
        except Exception:  # noqa: BLE001
            self.log(f"エラー: {_log_exception('boxOpenDone')}")

    def _on_context_done(self, code) -> None:
        try:
            if code not in (0, None):
                self.log(f"コンテキストメニューを出せませんでした（終了コード {code}）")
            self.left.reload(keep_marks=True)
            self.right.reload(keep_marks=True)
        except Exception:  # noqa: BLE001
            self.log(f"エラー: {_log_exception('contextDone')}")

    def cmd_open_shell(self):
        """F9: いまのフォルダを作業フォルダにして PowerShell を新しい窓で開く。
        パスはコマンド文字列に埋めず cwd で渡す(' や $ を含むフォルダ名で壊れない)。"""
        self._open_shell_at(self._real_folder())

    def _open_shell_at(self, folder) -> None:
        if not folder:
            return
        if sys.platform == "darwin":
            try:
                # filer.shell は Windows の既定(powershell.exe)のままなら Terminal
                app = "Terminal" if self.shell.lower().endswith(".exe") else self.shell
                filer_shell.open_terminal_at(folder, app)
                self.log(f"Terminal: {folder}")
            except OSError as e:
                self.log(f"Terminal を起動できません  ({e})")
            return
        try:
            subprocess.Popen([self.shell, "-NoExit"], cwd=folder,
                             creationflags=subprocess.CREATE_NEW_CONSOLE, close_fds=True)
            self.log(f"PowerShell: {folder}")
        except OSError as e:
            self.log(f"PowerShell を起動できません: {self.shell}  ({e})")

    def cmd_open_explorer(self):
        """F10: いまのフォルダをエクスプローラで開く。"""
        folder = self._real_folder()
        if not folder:
            return
        if sys.platform == "darwin":
            try:
                filer_shell.reveal_folder(folder)
                self.log(f"Finder: {folder}")
            except OSError as e:
                self.log(f"Finder を開けません  ({e})")
            return
        try:
            subprocess.Popen(["explorer.exe", os.path.normpath(folder)], close_fds=True)
            self.log(f"エクスプローラ: {folder}")
        except OSError as e:
            self.log(f"エクスプローラを起動できません  ({e})")

    # --- 拡張子ごとのメニュー(Ctrl+Enter。あふｗの AfxExt) ---
    def menu_resolver(self):
        return filer_extmenu.Resolver(self.tools, app_path=self.menu_app_path,
                                      which=self.menu_which, exists=self.menu_exists)

    def menu_editor(self):
        return filer_extmenu.MenuEditor(self.tools, self.menu_shared_dir, self.menu_local_dir)

    def _menu_context(self, pane, entries) -> dict:
        """マクロの値。entries が空(".." の上)なら、いまのフォルダ自身が対象。"""
        targets = [os.path.join(pane.path, e.name) for e in entries if not e.is_parent]
        if not targets:
            targets = [pane.path]
        cursor = pane.cursor_entry()
        if cursor is not None and not cursor.is_parent:
            name = os.path.basename(cursor.name)
        else:
            name = os.path.basename(core.normalize_dir(pane.path).rstrip("\\")) or pane.path
        return {"targets": targets, "P": pane.path, "F": name, "O": self.other.path or "",
                "E": filer_extmenu.kind_of_name(name)
                if cursor is not None and not cursor.is_dir else "",
                "cwd": pane.real_dir()}

    # ランチャ登録の対象にする拡張子(実行ファイル系)。
    _LAUNCHER_REGISTRABLE_EXTS = ({".app", ".command", ".sh"} if sys.platform == "darwin"
                                  else {".exe", ".bat", ".cmd", ".com", ".lnk"})

    def _launcher_registerable(self, path: str) -> bool:
        """そのパスが「ランチャ登録する」の対象か(実行ファイル系で未登録)。"""
        if os.path.splitext(path)[1].lower() not in self._LAUNCHER_REGISTRABLE_EXTS:
            return False
        import launcher

        current = (settings_module.load_settings(self.settings_path)
                   if self.settings_path else self.app_settings)
        return launcher.find_bookmark_by_path(current, path) is None

    def _launcher_register_path(self, pane, entry):
        """Ctrl+Enter の対象行から、ランチャ登録できるパスを返す。無ければ None。"""
        if entry is None or getattr(entry, "is_parent", False):
            return None
        if entry.is_dir and not (sys.platform == "darwin" and entry.name.lower().endswith(".app")):
            return None
        if pane.archive is not None:
            return None  # 書庫の中のパスは実在のファイルではない
        path = os.path.join(pane.path, entry.name)
        return path if self._launcher_registerable(path) else None

    def _register_launcher(self, path: str) -> None:
        """実行ファイルをランチャ(ブックマーク)に登録する。名前はファイル名で即登録。

        登録の置き場は統合ピッカーと同じ launcher.bookmarks。設定は読み直して
        該当キーだけ差し替える(launcher.save_bookmark の作法)。"""
        import launcher

        current = (settings_module.load_settings(self.settings_path)
                   if self.settings_path else self.app_settings)
        if launcher.find_bookmark_by_path(current, path) is not None:
            self.log(f"ランチャ登録: 登録済みです（{path}）")
            return
        name = os.path.splitext(os.path.basename(path))[0] \
            or os.path.basename(path)
        if launcher.save_bookmark(current, self.settings_path, name, path):
            self.log(f"ランチャ登録: 登録しました（{name} → {path}）")
        else:
            self.log("ランチャ登録: 設定ファイルに保存できませんでした")

    def cmd_ext_menu(self):
        """Ctrl+Enter: 対象の拡張子(フォルダなら folder)のメニューを出す。

        対象はマーク、無ければカーソル行。".." の上ならいまのフォルダ自身(あふｗと同じ)。
        マークの拡張子が混ざっていたら、カーソル行がマークの中にあればその種類、
        無ければマークの先頭の種類で決める。メニューは3層(種類別 → この PC →
        共通 filer_menus/common.txt)で、定義が無い拡張子でも共通だけは出る。
        共通すら無いときだけ、今までどおり関連付けで開く。"""
        pane = self.active
        entry = pane.cursor_entry()
        if entry is None or not pane.path:
            return
        targets = pane.targets()
        if targets and entry in targets:
            kind_entry = entry
        elif targets:
            kind_entry = targets[0]
        else:
            kind_entry = entry
        kind = filer_extmenu.menu_kind(kind_entry)
        shared, local = filer_extmenu.find_menus(kind, self.menu_shared_dir, self.menu_local_dir)
        common = filer_extmenu.common_items(self.menu_shared_dir)
        resolver = self.menu_resolver()
        # ビュア状態では「内蔵ビュアで開く」(&VIEW)は出さない(もう開いているので)
        lines = filer_extmenu.visible_layers(
            [shared, local, common], resolver, in_archive=pane.archive is not None,
            hide_internal=({"VIEW", "PLAY"} if self.player_mode
                         else {"VIEW"} if self.viewer_mode else frozenset()))
        items = self._layer_items(lines, local, common)
        self._name_assoc_app(items, targets or [kind_entry])
        if not items:
            self.cmd_open_assoc()
            return
        items.append(None)
        if self._box_menu_ok():
            # Box Drive の中: Box 自身の右クリック項目「Box.comで表示」を実行する項目を足す
            used = {str(i[0]).upper() for i in items if isinstance(i, tuple)} | {"M"}
            key = next((k for k in "BWXVJ" if k not in used), "?")
            items.append((key, "Box.comで開く", ("box_open",)))
        register_path = self._launcher_register_path(pane, kind_entry)
        if register_path:
            used = {str(i[0]).upper() for i in items if isinstance(i, tuple)} | {"M"}
            key = next((k for k in "LKR" if k not in used), "?")
            items.append((key, "ランチャ登録する", ("register_launcher", register_path)))
        items.append(("M", "メニューを編集", ("edit",)))
        # 何に対するメニューかを帯に出す(ビュア状態なら琥珀色で、ビュアと揃える)
        subject = (f"{len(targets)} 件" if len(targets) > 1 else kind_entry.name)
        import filer_preview
        accent = filer_preview.VIEWER_ACCENT if (self.viewer_mode or self.player_mode) else "#3b4a9c"
        choice = self.choose_menu(kind, items, panel=self._ext_menu_panel(
            pane, kind_entry, targets, subject, kind, accent,
            {str(i[0]).upper() for i in items if isinstance(i, tuple)}))
        if choice is None:
            return
        ctx = self._menu_context(pane, targets)
        self.run_menu_choice(choice, kind, ctx, resolver)

    def _name_assoc_app(self, items, entries) -> None:
        """「関連付けで開く」に、実際に開くアプリの名前を足す(「関連付け(notepad.exe)で開く」)。
        マークした中で開くアプリが分かれるときと、分からないときは、元のまま。"""
        if not any(isinstance(i, tuple) and i[1] == "関連付けで開く" for i in items):
            return
        try:
            names = set()
            for file_name in {os.path.splitext(e.name)[1].lower(): e.name for e in entries}.values():
                command = core.default_app_for(file_name, self.default_apps)
                names.add(os.path.basename(filer_extmenu.split_command(command)[0]) if command
                          else filer_shell.assoc_app_name(file_name))
        except Exception:  # noqa: BLE001  名前が出ないだけ
            _log_exception("assocName")
            return
        if len(names) != 1 or not (name := names.pop()):
            return
        for i, item in enumerate(items):
            if isinstance(item, tuple) and item[1] == "関連付けで開く":
                items[i] = (item[0], f"関連付け（{name}）で開く") + item[2:]

    @staticmethod
    def _layer_items(lines, local, common) -> list:
        """メニューの行を choose_menu の項目にする。区切りには、次の層の名前を見出しに付ける。"""
        headings = {id(line): name for layer, name in ((local, "この PC"), (common, "共通"))
                    for line in layer or []}
        items = []
        for i, line in enumerate(lines):
            if line.separator:
                before = headings.get(id(lines[i - 1])) if i else None
                heading = headings.get(id(lines[i + 1])) if i + 1 < len(lines) else None
                items.append(heading if heading and heading != before else None)
            else:
                items.append((line.key or "?", line.label, line))
        return items

    def _ext_menu_panel(self, pane, entry, targets, subject, kind, accent, keys) -> dict:
        """拡張子別メニューの頭に出すもの。小さな絵は、この PC の中にある画像1枚のときだけ
        (書庫の中・オンライン専用・ネットワークの先は、読むのに時間がかかるので出さない)。"""
        panel = {"title": subject, "accent": accent, "keys": keys,
                 "glyph": filer_look.kind_of(entry.name, entry.is_dir)}
        if len(targets) > 1:
            size = core.format_bytes(sum(e.size for e in targets if not e.is_dir))
            panel["info"] = f"{kind} ・ 合計 {size}"
            return panel
        parts = ["フォルダ" if entry.is_dir else kind]
        if not entry.is_dir:
            parts.append(core.format_bytes(entry.size))
        if entry.mtime:
            parts.append(core.format_mtime(entry.mtime).strip())
        panel["info"] = " ・ ".join(parts)
        if (kind in filer_look.THUMB_EXTS and pane.archive is None
                and 0 < entry.size <= filer_look.THUMB_MAX_BYTES
                and not entry.attrs & core._ONLINE_ONLY_ATTRS
                and not self._is_network_cached(pane.path)):
            panel["image"] = os.path.join(pane.path, entry.name)
        return panel

    def run_menu_choice(self, choice, kind, ctx, resolver) -> None:
        pane = self.active
        if choice == ("add",):
            self.add_tool(kind)
            return
        if isinstance(choice, tuple) and len(choice) == 2 \
                and choice[0] == "register_launcher":
            self._register_launcher(choice[1])
            return
        if choice == ("box_open",):
            self.open_on_box(pane.target_paths())
            return
        if choice == ("edit",):
            self.edit_menu_gui(kind)
            return
        line = choice
        name = filer_extmenu.internal_name(line.command)
        if name is None:
            built = filer_extmenu.build_external(line, ctx, resolver)
            if built is None:
                self.log(f"メニュー: 実行するものが見つかりません: {line.command}")
                return
            argv, cwd = built
            try:
                subprocess.Popen(argv, cwd=cwd if cwd and os.path.isdir(cwd) else None,
                                 close_fds=True)
                self.log(f"{line.label}: {' '.join(argv[1:]) or argv[0]}")
            except OSError as e:
                self.log(f"{line.label} を起動できません: {argv[0]}  ({e})")
            return
        arg = filer_extmenu.internal_arg(line.command)
        if name == "NOP":
            return
        if name == "EXCD":
            parsed = filer_extmenu.parse_excd(arg, ctx)
            if parsed is None:
                self.log(f"メニュー: &EXCD の書き方が読めません: {arg}")
                return
            side, path, inside = parsed
            target = pane if side == "P" else self.other
            if inside:
                target.load(path)
            else:
                parent = core.parent_of(core.normalize_dir(path))
                if parent is None:
                    target.load(path)
                else:
                    target.load(parent, focus=os.path.basename(core.normalize_dir(path)))
            return
        paths = filer_extmenu.internal_targets(arg, ctx)
        uses_targets = "$MF" in arg
        if name == "EDIT":
            if pane.archive is not None and uses_targets:
                self.cmd_edit()
                return
            files = [p for p in paths if not os.path.isdir(p)]
            if files:
                self._open_in_editor(files)
            return
        if name == "TEDIT":
            # 内蔵テキストエディタ(editor/)で開く。書庫の中は &EDIT と同じく
            # 一時フォルダへ取り出してから(保存は取り出した側に書かれる)。
            if pane.archive is not None and uses_targets:
                entries = [e for e in pane.targets() if not e.is_dir]
                if entries:
                    self._extract_to_temp(
                        entries,
                        lambda taken: [self.open_text_editor(p) for p in taken])
                return
            files = [p for p in paths if not os.path.isdir(p)]
            for p in files:
                self.open_text_editor(p)
            return
        if name == "SHELL":
            folder = paths[0] if paths else pane.real_dir()
            if not os.path.isdir(folder):
                folder = os.path.dirname(folder)
            self._open_shell_at(folder)
            return
        if name == "PROPERTY":
            if paths:
                self.spawn_properties(paths)
            return
        if name == "PLAY":
            self._start_player()
            return
        if name == "VIEW":
            entry = pane.cursor_entry()
            if uses_targets and entry is not None and not entry.is_dir:
                if core.preview_kind(entry, self.viewer_extensions) == "image":
                    if self.preview_on:
                        self.schedule_preview(immediate=True)
                    else:
                        self.preview_show()
                else:
                    self._view_entry(entry)
            elif paths and not os.path.isdir(paths[0]):
                self.open_viewer(paths[0])
            return
        if name == "SLIDESHOW":
            self.start_slideshow(paths)
            return
        if name == "SLIDESHOWLIST":
            self.start_slideshow_list(pane)
            return
        if name == "AUTOCOLOR":
            self.start_auto_color(paths)
            return
        if name == "AUTOCOLORUNDO":
            self.start_auto_color(None, undo=True)
            return
        if name == "OPEN":
            if pane.archive is not None and uses_targets:
                for entry in pane.targets() or [pane.cursor_entry()]:
                    if entry is not None and not entry.is_parent:
                        self._open_file(entry)
                return
            for path in paths:
                self._open_path(path)
            return

    def start_auto_color(self, paths, undo: bool = False) -> None:
        """&AUTOCOLOR: 選んだ写真に自動補正（方式3＋肌補正）を一括で付ける。undo=True は直前の一括適用の取り消し。
        実処理は別プロセス（photometa/auto_batch.py → batch_apply.py）。画像以外は除く。
        本体が使う Python には torch が無いので、auto_batch が torch 入りの Python を探して使う。"""
        from photometa import auto_batch
        script, python = auto_batch.find_script(), auto_batch.find_python()
        problem = auto_batch.missing_message(script, python)
        if problem:
            self.log(f"自動補正: {problem}")
            return
        targets = []
        if not undo:
            targets = [p for p in (paths or [])
                       if not os.path.isdir(p) and os.path.splitext(p)[1].lower() in auto_batch.IMAGE_EXT]
            if not targets:
                self.log("自動補正: 対象の画像がありません")
                return
        import filer_autocolor  # 使うときに読む
        dialog = filer_autocolor.AutoColorDialog(self, targets, python, script, undo_only=undo)
        try:
            self.exec_dialog(dialog)
            if dialog.changed:
                self.log("自動補正: " + getattr(dialog, "summary", "完了"))
                for pane in (self.left, self.right):
                    pane.reload()
                if self.preview_on:
                    self.schedule_preview(immediate=True)
        finally:
            dialog.deleteLater()

    def start_slideshow(self, paths) -> None:
        """&SLIDESHOW: 写真のスライドショー(slideshow.py)を、そのフォルダ(サブフォルダ込み)で
        一時的に再生する。登録済みのフォルダの設定は変えない。ファイルが渡されたらその
        フォルダ。マークが複数なら全部を対象にする。窓は別プロセス(slideshow_launch)。"""
        import slideshow_launch  # 使うときに読む
        folders = []
        for path in paths:
            folder = path if os.path.isdir(path) else os.path.dirname(path)
            if folder and os.path.isdir(folder) and folder not in folders:
                folders.append(folder)
        if not folders:
            self.log("スライドショー: フォルダがありません")
            return
        try:
            slideshow_launch.start(folders, self.settings_path)
            self.log(f"スライドショー: {folders[0]}"
                     + (f" ほか{len(folders) - 1}件" if len(folders) > 1 else ""))
        except Exception as e:  # noqa: BLE001
            self.log(f"スライドショーを起動できません  ({e})")

    def start_slideshow_list(self, pane) -> None:
        """&SLIDESHOWLIST: 一覧に見えている写真だけでスライドショーをする(★の段・検索・
        ★写真抽出などで絞った結果のまま)。マークがあればマークしたものだけ。"""
        import slideshow_launch  # 使うときに読む
        from slideshow_core import IMAGE_EXTS
        shown = [e for e in pane.entries if not e.is_parent]
        marked = [e for e in shown if e.name in pane.marks]
        chosen = marked or [e for e in shown if not e.is_dir]
        paths = [pane.entry_path(e) for e in chosen
                 if not e.is_dir and os.path.splitext(e.name)[1].lower() in IMAGE_EXTS]
        skipped = len(chosen) - len(paths)
        note = f"（{skipped} 件は対象外: HEIC・RAW・写真以外）" if skipped else ""
        what = "マークした写真" if marked else "一覧の写真"
        if not paths:
            self.log(f"スライドショー: {what}に再生できるものがありません{note}")
            return
        try:
            slideshow_launch.start_files(paths, self.settings_path)
            self.log(f"スライドショー: {what} {len(paths)} 枚を再生{note}")
        except Exception as e:  # noqa: BLE001
            self.log(f"スライドショーを起動できません  ({e})")

    def spawn_properties(self, paths) -> None:
        if sys.platform == "darwin":
            self._mac_run("情報を見る", lambda: filer_shell.show_info(paths))
            return
        """エクスプローラのプロパティ窓。COM が要るので F7 と同じ子プロセスに出させる
        (filer_contextmenu.py --verb properties)。ファイラ本体は COM を読み込まない。"""
        folders = {os.path.normcase(os.path.dirname(os.path.normpath(p))) for p in paths}
        if len(folders) > 1:
            self.log("プロパティ: 別々のフォルダのものは1つにまとめられません")
            return
        args = core.context_menu_args(paths, 0, 0, self._hwnd(), verb="properties")
        if args is None:
            fd, json_path = tempfile.mkstemp(prefix="filer_ctx_", suffix=".json")
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(core.context_menu_payload(paths, 0, 0, self._hwnd(),
                                                    verb="properties"), f, ensure_ascii=False)
            args = ["--json", json_path]
        filer_launch._allow_foreground()
        try:
            subprocess.Popen([pythonw_executable(), str(CONTEXT_MENU_SCRIPT)] + args,
                             close_fds=True)
            self.log(f"プロパティ: {paths[0]}" + (f" ほか{len(paths) - 1}件" if len(paths) > 1 else ""))
        except OSError as e:
            self.log(f"プロパティを開けません  ({e})")

    # --- ツールの追加(Ctrl+Enter のメニュー末尾 / Z の設定「拡張子とツール」) ---
    def open_with_candidates(self, kind: str) -> list:
        """この拡張子を開ける exe(テストでは差し替える)。"""
        return filer_extmenu.open_with_candidates(kind)

    def describe_exe(self, path: str) -> str:
        return filer_extmenu.file_description(path)

    def ask_add_tool(self, kind: str, editor, initial=None):
        """「ツールを追加」の小ダイアログ。結果の dict(scope 付き)か None。
        テストではここを差し替える。"""
        import filer_settings  # 使うときに読む

        dialog = filer_settings.AddToolDialog(
            self, kind, editor, candidates=self.open_with_candidates,
            describe=self.describe_exe, folder=self.active.real_dir() or "",
            initial=initial, font=self.log_font)
        accepted = self.exec_dialog(dialog) == QDialog.Accepted
        result = dialog.result_value() if accepted else None
        dialog.deleteLater()
        return result

    def add_tool(self, kind: str) -> None:
        editor = self.menu_editor()
        result = self.ask_add_tool(kind, editor)
        if not result:
            return
        try:
            line = editor.add_item(kind, result, result.get("scope") or "local")
        except ValueError as e:
            self.log(f"ツールを追加できません: {e}")
            return
        self.commit_menu_editor(editor)
        self.log(f"メニュー({kind}): 追加しました  {line}")

    def commit_menu_editor(self, editor) -> dict:
        """メニューの写しをファイルへ書き、新しいツールを settings.json の filer.tools に
        (ツールのキーだけ)書き足す。"""
        written = editor.commit()
        if written["tools"]:
            self.save_tools(written["tools"])
        if written["shared"]:
            self.log("リポジトリのファイルを変更しました（他の PC へ配るには commit・push が"
                     "必要です）: " + ", ".join(os.path.basename(p) for p in written["shared"]))
        return written

    def build_menu_edit_dialog(self, kind: str, editor):
        """「メニューを編集」の GUI を組む(テストではここまでで操作する)。"""
        import filer_settings  # 使うときに読む

        # 未登録の拡張子でも、その拡張子のページで開く。種類の一覧は
        # ダイアログが構築時に editor.kinds() で読むので、足すのは構築より
        # 前に。add_kind はメモリ上だけの追加で、ページを開いただけでは
        # ファイルは作られない(操作した時点で書き込まれる)。
        editor.add_kind(kind)
        dialog = filer_settings.MenuEditDialog(
            self, editor,
            ask_tool=lambda k, initial=None: self.ask_add_tool(k, editor, initial),
            on_change=lambda: self.commit_menu_editor(editor),
            open_text=lambda k: self._open_in_editor(
                [filer_extmenu.ensure_local_file(k, self.menu_local_dir)]),
            font=self.log_font)
        dialog.select_kind(kind)
        return dialog

    def edit_menu_gui(self, kind: str) -> None:
        """Ctrl+Enter「メニューを編集」: 編集 GUI を開く。変更はその場で書き込む。"""
        editor = self.menu_editor()
        dialog = self.build_menu_edit_dialog(kind, editor)
        self.exec_dialog(dialog)
        dialog.deleteLater()

    def save_tools(self, updates: dict) -> None:
        """filer.tools の該当キーだけを差し替える(ほかのツールや filer の他のキーは触らない)。"""
        self.tools.update(updates)
        section = self.app_settings.setdefault(SETTINGS_SECTION, {}) if isinstance(
            self.app_settings, dict) else {}
        if isinstance(section, dict):
            current = section.get("tools") if isinstance(section.get("tools"), dict) else {}
            section["tools"] = {**current, **updates}
        if not self.settings_path:
            return
        try:
            def apply(raw):
                filer_section = raw.get(SETTINGS_SECTION)
                if not isinstance(filer_section, dict):
                    filer_section = raw[SETTINGS_SECTION] = {}
                tools = filer_section.get("tools")
                if not isinstance(tools, dict):
                    tools = filer_section["tools"] = {}
                tools.update(updates)

            settings_module.update_settings(apply, self.settings_path)
        except Exception as e:  # noqa: BLE001
            self.log(f"settings.json に書けません: {e}")

    # --- 更新を適用して再起動(Shift+F5) ---
    def check_updates(self, repo_dir):
        """fetch して調べる(別スレッドから呼ぶ。テストでは差し替える)。"""
        return filer_update.check_updates(repo_dir)

    def pull_updates(self, repo_dir):
        return filer_update.pull(repo_dir)

    def update_zip_folder(self) -> Path:
        """Shift+F5 の ZIP 更新で tray-tools-main*.zip を探すフォルダ。

        settings.json の filer.update_zip_folder。空・未設定なら %USERPROFILE%\\Downloads
        (Windows 側でダウンロード先を OneDrive などへ移していると、既定の場所には
        来ないため、変えられるようにした)。"""
        section = self.app_settings.get(SETTINGS_SECTION) if isinstance(
            self.app_settings, dict) else None
        value = section.get("update_zip_folder") if isinstance(section, dict) else None
        if isinstance(value, str) and value.strip():
            return Path(os.path.expandvars(value.strip()))
        return Path.home() / "Downloads"

    def save_update_zip_folder(self, folder) -> None:
        """filer.update_zip_folder だけを差し替えて保存する(ほかのキーは触らない)。"""
        value = str(folder)
        if isinstance(self.app_settings, dict):
            section = self.app_settings.setdefault(SETTINGS_SECTION, {})
            if isinstance(section, dict):
                section["update_zip_folder"] = value
        if not self.settings_path:
            return
        try:
            settings_module.update_settings_section(
                SETTINGS_SECTION, {"update_zip_folder": value},
                self.settings_path)
        except Exception as e:  # noqa: BLE001
            self.log(f"settings.json に書けません: {e}")

    def find_update_zip(self):
        """確認フォルダ(update_zip_folder)の tray-tools-main*.zip のうち一番新しいもの。"""
        return filer_zipupdate.find_downloaded_zip(self.update_zip_folder())

    def zip_check(self, zip_path):
        """ZIP 更新の確認(別スレッドから呼ぶ。テストでは差し替える)。"""
        return filer_zipupdate.check(self.repo_dir, zip_path)

    def zip_apply(self, prepared):
        """ZIP 更新の適用(別スレッドから呼ぶ。テストでは差し替える)。"""
        return filer_zipupdate.apply(prepared, self.repo_dir)

    def disk_version(self, repo_dir):
        """ディスク上の版({"label", "sha"})。起動時の self.version_info と比べる。"""
        return filer_update.version_info(repo_dir)

    def lookup_version(self, repo_dir):
        """git コマンドで版の連番を数える(別スレッドから呼ぶ)。"""
        return filer_update.git_version(repo_dir)

    def _start_version_lookup(self) -> None:
        self._version_done = False
        if not filer_update.has_git(self.repo_dir):
            self._version_done = True
            if self.version_info.get("label"):
                self.log(f"版: {filer_update.describe_version(self.version_info)}")
            return
        bridge, repo = self.bridge, self.repo_dir

        def worker():
            try:
                found = self.lookup_version(repo)
            except Exception:  # noqa: BLE001  版が日付だけになるだけ
                found = None
            try:
                bridge.version_ready.emit(found)
            except RuntimeError:
                pass

        threading.Thread(target=worker, daemon=True, name="filer-version").start()

    def _on_version_ready(self, found) -> None:
        try:
            if found and found.get("label"):
                self.version_info = dict(found)
                self.version = found["label"]
                self._update_title()
            # ハッシュは調べ物用にログへ(タイトルは版だけ)
            if self.version_info.get("label"):
                self.log(f"版: {filer_update.describe_version(self.version_info)}")
        except Exception:  # noqa: BLE001  スロットの中の例外で落とさない
            _log_exception("versionReady")
        finally:
            self._version_done = True

    def cmd_update_restart(self):
        """Shift+F5: git で更新を取り込み、あっふだけを再起動する(常駐はそのまま)。"""
        if self._update_busy:
            self.log("更新: 確認の途中です")
            return
        if not filer_update.has_git(self.repo_dir):
            # ZIP 展開の PC は、ダウンロードフォルダの ZIP から更新する
            self._start_zip_update()
            return
        self._update_busy = True
        self.set_status_state("更新を確認中")
        self.log("更新: 新しいコミットを確かめています（git fetch）…")
        bridge, repo = self.bridge, self.repo_dir

        def worker():
            try:
                info = self.check_updates(repo)
                # 取り込むものが無くても、起動した後にこの PC で commit / pull していれば
                # ファイルの方が新しい。それを見分けるためにディスク上の版も読んでおく
                if isinstance(info, dict) and info.get("state") == "uptodate":
                    info["disk_version"] = self.disk_version(repo)
            except Exception as e:  # noqa: BLE001
                info = {"state": "error", "message": f"更新を確かめられません: {e}"}
            try:
                bridge.update_checked.emit(info)
            except RuntimeError:
                pass

        threading.Thread(target=worker, daemon=True, name="filer-update-check").start()

    def _on_update_checked(self, info) -> None:
        try:
            self._update_busy = False
            self.set_status_state("Ready.")
            state = info.get("state")
            if state == "nogit":
                self._start_zip_update()
                return
            if state == "error":
                self.log("更新: " + (info.get("message") or "失敗しました"))
                return
            if state in ("diverged", "dirty"):
                self.log(filer_update.describe_block(info))
                return
            if state == "uptodate":
                disk = info.get("disk_version") or {}
                if isinstance(disk, str):
                    disk = {"label": disk, "sha": ""}
                running_info = dict(getattr(self, "version_info", None) or {})
                running_info["label"] = self.version or ""
                if (disk.get("label") and running_info["label"]
                        and not filer_update.same_version(disk, running_info)):
                    # 動いているあっふが古いだけ。再起動すれば反映されるので「はい」を既定に
                    disk = filer_update.describe_version(disk)
                    running = filer_update.describe_version(running_info)
                    self.log(f"更新: ファイルは {disk}、動いているのは {running}")
                    if self.confirm("あっふの更新",
                                    f"このPCのファイルは最新版（{disk}）になっていますが、\n"
                                    f"いま動いているのは前の版（{running}）です。\n\n"
                                    "再起動して最新版にしますか？", default_yes=True):
                        self.restart_filer()
                    return
                self.log("更新: 最新です")
                if self.confirm("あっふの更新", "最新です。再起動だけしますか？",
                                default_yes=False):
                    self.restart_filer()
                return
            commits = info.get("commits") or []
            text = f"新しいコミットが {info.get('behind')}件あります。\n\n" + "\n".join(
                commits[:filer_update.LOG_LIMIT]) + "\n\n取り込んで（git pull --ff-only）再起動しますか？"
            if not self.confirm("あっふの更新", text, default_yes=True):
                self.log("更新: 取りやめました")
                return
            self._update_busy = True
            self.set_status_state("更新中")
            bridge, repo = self.bridge, self.repo_dir

            def worker():
                try:
                    result = self.pull_updates(repo)
                except Exception as e:  # noqa: BLE001
                    result = {"ok": False, "message": f"git pull に失敗: {e}"}
                try:
                    bridge.update_pulled.emit((info, result))
                except RuntimeError:
                    pass

            threading.Thread(target=worker, daemon=True, name="filer-update-pull").start()
        except Exception:  # noqa: BLE001  スロットの中の例外で落とさない
            self.log(f"エラー: {_log_exception('updateChecked')}")

    # --- Shift+F5 の ZIP 更新(ZIP 展開の PC 向け) ---
    def _start_zip_update(self) -> None:
        """ダウンロードフォルダの tray-tools-main*.zip(最新のもの)から更新する。

        取得は Edge で行う前提(職場のプロキシではあっふ自身はダウンロードできない)。
        見つからなければ案内を出し、ファイル選択でも更新できるようにする。"""
        found = self.find_update_zip()
        if found is not None:
            self._start_zip_check(found)
            return
        if self.confirm("あっふの更新",
                        f"{self.update_zip_folder()} に tray-tools-main*.zip が"
                        "見つかりませんでした。\n"
                        "Edge で GitHub からダウンロードしてから、"
                        "もう一度 Shift+F5 してください。\n\n"
                        "代わりに、ZIP ファイルを選んで更新しますか？\n"
                        "（別のフォルダの ZIP を選ぶと、次回からそのフォルダを見るか尋ねます）",
                        default_yes=True):
            self._pick_zip_file()
        elif self.confirm("あっふの更新", "再起動だけしますか？", default_yes=False):
            self.restart_filer()

    def _start_zip_check(self, zip_path) -> None:
        """ZIP を見て計画する。"""
        if self._update_busy:
            self.log("更新: 確認の途中です")
            return
        self._update_busy = True
        self.set_status_state("更新を確認中")
        self.log("更新: ZIP を確かめています…")
        bridge = self.bridge

        def worker():
            try:
                info = self.zip_check(zip_path)
            except Exception as e:  # noqa: BLE001
                info = {"state": "error", "message": f"更新を確かめられません: {e}",
                        "zip_path": str(zip_path)}
            try:
                bridge.zip_checked.emit(info)
            except RuntimeError:
                pass

        threading.Thread(target=worker, daemon=True, name="filer-zip-check").start()

    def _on_zip_checked(self, info) -> None:
        try:
            self._update_busy = False
            self.set_status_state("Ready.")
            state = info.get("state")
            if state == "error":
                self.log("更新: " + (info.get("message") or "失敗しました"))
                if self.confirm(
                        "あっふの更新", (info.get("message") or "ZIP を読めませんでした")
                        + "\n\n別の ZIP ファイルを選んで更新しますか？",
                        default_yes=True):
                    self._pick_zip_file()
                elif self.confirm("あっふの更新", "更新はできませんでした。\n"
                                  "再起動だけしますか？", default_yes=False):
                    self.restart_filer()
                return
            if state == "uptodate":
                disk = filer_update.quick_version(self.repo_dir)
                running = self.version or ""
                if disk.get("label") and running \
                        and not filer_update.same_version(disk, {"label": running}):
                    self.log(f"更新: ファイルは {disk['label']}、動いているのは {running}")
                    if self.confirm("あっふの更新",
                                    f"このPCのファイルは最新版（{disk['label']}）になっていますが、\n"
                                    f"いま動いているのは前の版（{running}）です。\n\n"
                                    "再起動して最新版にしますか？", default_yes=True):
                        self.restart_filer()
                    return
                self.log("更新: 最新です")
                if self.confirm("あっふの更新", "最新です。再起動だけしますか？",
                                default_yes=False):
                    self.restart_filer()
                return
            plan = info.get("plan") or {}
            current = filer_update.quick_version(self.repo_dir).get("label") or "?"
            zip_name = Path(info.get("zip_path") or "").name or "ZIP"
            lines = [f"この PC は ZIP 展開です。{zip_name} で更新します。",
                     f"{current} → {info.get('label') or '新しい版'}",
                     f"追加 {len(plan.get('add') or [])}件"
                     f"・上書き {len(plan.get('overwrite') or [])}件"
                     f"・削除 {len(plan.get('delete') or [])}件"]
            deleted = plan.get("delete") or []
            if deleted:
                lines.append("削除: " + "、".join(deleted[:5])
                             + ("…" if len(deleted) > 5 else ""))
            if not info.get("manifest_present"):
                lines.append("（初回なので、削除はしません）")
            if plan.get("requirements_changed"):
                lines.append("依存パッケージも更新します（pip install）")
            downgrade = filer_zipupdate.is_downgrade(current, info.get("label"))
            if downgrade:
                lines.append("⚠ この ZIP は今の版より古いです（更新すると版が戻ります）")
            lines.append("\n更新して再起動しますか？")
            if not self.confirm("あっふの更新", "\n".join(lines),
                                default_yes=not downgrade):
                self.log("更新: 取りやめました")
                return
            self._update_busy = True
            self.set_status_state("更新中")
            bridge = self.bridge

            def worker():
                try:
                    result = self.zip_apply(info)
                except Exception as e:  # noqa: BLE001
                    result = {"ok": False, "message": f"更新に失敗: {e}"}
                try:
                    bridge.zip_applied.emit((info, result))
                except RuntimeError:
                    pass

            threading.Thread(target=worker, daemon=True, name="filer-zip-apply").start()
        except Exception:  # noqa: BLE001  スロットの中の例外で落とさない
            self.log(f"エラー: {_log_exception('zipChecked')}")

    def _pick_zip_file(self) -> None:
        start = self.update_zip_folder()
        if not start.is_dir():
            start = Path.home()
        path, _ = QFileDialog.getOpenFileName(self, "更新に使う ZIP ファイル",
                                              str(start), "ZIP ファイル (*.zip)")
        if path:
            self._remember_zip_folder(Path(path).parent)
            self._start_zip_check(path)

    def _remember_zip_folder(self, folder: Path) -> None:
        """選んだ ZIP のフォルダが確認フォルダと違えば、次回からそこを見るか尋ねる。"""
        current = self.update_zip_folder()
        try:
            same = os.path.normcase(os.path.abspath(folder)) == os.path.normcase(
                os.path.abspath(current))
        except (OSError, ValueError):
            same = False
        if same:
            return
        if self.confirm("あっふの更新",
                        f"次回の Shift+F5 から、このフォルダの ZIP を確認しますか？\n\n{folder}\n\n"
                        f"（いまの確認フォルダ: {current}）",
                        default_yes=True):
            self.save_update_zip_folder(folder)
            self.log(f"ZIP 更新の確認フォルダを変えました: {folder}")

    def _on_zip_applied(self, payload) -> None:
        try:
            self._update_busy = False
            self.set_status_state("Ready.")
            info, result = payload
            if not result.get("ok"):
                self.log("更新: " + (result.get("message") or "失敗しました"))
                return
            self.log(f"更新: ZIP で更新しました（追加 {result.get('added', 0)}件"
                     f"・上書き {result.get('overwritten', 0)}件"
                     f"・削除 {result.get('deleted', 0)}件）")
            if result.get("backup"):
                self.log(f"更新: 上書き・削除したファイルの控え: {result['backup']}")
            pip = result.get("pip")
            if pip:
                if pip.get("ok"):
                    self.log("更新: 依存パッケージを更新しました")
                else:
                    self.log("更新: 依存パッケージの更新に失敗しました"
                             f"（{pip.get('message')}）。"
                             "python setup.py を実行してください")
            self._offer_resident_restart(result.get("files"))
            if not self.restart_filer():
                self.log("更新は取り込みました。あとで Shift+F5 か閉じて開き直すと反映されます")
        except Exception:  # noqa: BLE001
            self.log(f"エラー: {_log_exception('zipApplied')}")

    def _on_update_pulled(self, payload) -> None:
        try:
            self._update_busy = False
            self.set_status_state("Ready.")
            info, result = payload
            if not result.get("ok"):
                self.log("更新: " + (result.get("message") or "失敗しました"))
                return
            self.log(f"更新: {result.get('message')}（{info.get('behind')}件）")
            self._offer_resident_restart(info.get("files"))
            if not self.restart_filer():
                self.log("更新は取り込みました。あとで Shift+F5 か閉じて開き直すと反映されます")
        except Exception:  # noqa: BLE001
            self.log(f"エラー: {_log_exception('updatePulled')}")

    def restart_resident(self):
        """常駐に再起動を頼む((再起動したか, 一言))。テストでは差し替える。"""
        return filer_update.restart_resident()

    def _offer_resident_restart(self, files) -> None:
        """取り込んだ変更に常駐(トレイ)が読むファイルがあれば、常駐も再起動するか聞く。

        以前は「トレイの 🔄 で再起動してください」と書くだけで、2手間かかっていた。
        常駐を落とすかの判断は常駐自身(restart --check)に任せ、断られたら理由を
        そのまま見せる(このあとあっふが再起動してログが流れるので、窓で見せる)。"""
        resident = filer_update.resident_files(files)
        if not resident:
            return
        names = "\n".join(resident[:8]) + ("\n…" if len(resident) > 8 else "")
        if not self.confirm("あっふの更新",
                            "常駐（トレイ）が読み込むファイルも変わりました。\n\n"
                            f"{names}\n\n常駐も再起動しますか？", default_yes=True):
            self.log("常駐側も更新されました。あとでトレイの 🔄 で再起動してください")
            return
        try:
            ok, message = self.restart_resident()
        except Exception as e:  # noqa: BLE001  スロットの中なので落とさない
            ok, message = False, f"常駐の再起動を頼めませんでした: {e}"
        self.log(f"常駐: {message}")
        if not ok:
            self.inform("常駐の再起動", message)

    def inform(self, title: str, text: str) -> None:
        QMessageBox.information(self, title, text)

    def restart_filer(self) -> bool:
        """あっふだけを再起動する。状態を保存 → 単一起動の権利を手放す → 後継を起こす →
        自分は終わる。手放してから起こすのは main.py の _restart と同じ理由(後継が
        「既に開いている」と判断して引き返すため)。起こせなければ取り戻して残る。"""
        if not self.confirm_losses("再起動しますか"):
            self.log("再起動を取りやめました")
            return False
        try:
            self.save_state()
        except Exception:  # noqa: BLE001  保存できなくても再起動はする
            _log_exception("restartSave")
        self.release_instance()
        try:
            self.spawn_successor()
        except OSError as e:
            self.log(f"再起動できません: {e}")
            self.reacquire_instance()
            return False
        self._restarting = True
        self.exit_app()
        return True

    def release_instance(self) -> None:
        if self._server is not None:
            self._server.close()
            self._server = None
        QLocalServer.removeServer(filer_launch.SERVER_NAME)
        release_single_instance()

    def reacquire_instance(self) -> None:
        acquire_single_instance()
        self.listen()

    def spawn_successor(self) -> None:
        filer_launch.spawn()

    def exit_app(self) -> None:
        self.close()
        app = QApplication.instance()
        if app is not None:
            QTimer.singleShot(0, app.quit)

    # --- マーク ---
    def _toggle_mark(self, step: int) -> None:
        pane = self.active
        entry = pane.cursor_entry()
        if entry is not None and not entry.is_parent:
            if entry.name in pane.marks:
                pane.marks.discard(entry.name)
            else:
                pane.marks.add(entry.name)
            pane.model.row_changed(pane.cursor_row())
        pane.set_cursor(pane.cursor_row() + step)
        pane.update_footer()

    def cmd_mark_down(self):
        self._toggle_mark(1)

    def cmd_mark_up(self):
        self._toggle_mark(-1)

    def _mark_range(self, direction: int) -> None:
        pane = self.active
        names = core.range_mark_names(pane.entries, pane.marks, pane.cursor_row(), direction)
        if not names:
            return
        pane.marks.update(names)
        pane.model.all_changed()
        pane.update_footer()

    def cmd_mark_range_up(self):
        self._mark_range(-1)

    def cmd_mark_range_down(self):
        self._mark_range(1)

    def _invert(self, include_dirs: bool) -> None:
        pane = self.active
        new_marks = core.invert_marks(pane.entries, pane.marks, include_dirs)
        # model と同じ集合を指し続けるよう、中身だけ入れ替える。
        pane.marks.clear()
        pane.marks.update(new_marks)
        pane.model.all_changed()
        pane.update_footer()

    def cmd_invert_files(self):
        self._invert(False)

    def cmd_invert_all(self):
        self._invert(True)

    # --- 再読込 ---
    def cmd_reload(self):
        self.active.reload(keep_marks=False)

    def cmd_reload_keep(self):
        self.active.reload(keep_marks=True)

    def cmd_reload_other(self):
        self.other.reload(keep_marks=False)

    # --- 左右のパス ---
    def cmd_sync_to_other(self):
        if self.other.path:
            self.active.load(self.other.path)

    def cmd_sync_other_to_me(self):
        if self.active.path:
            self.other.load(self.active.path)

    def cmd_swap_paths(self):
        left, right = self.left.path, self.right.path
        if left and right:
            self.left.load(right)
            self.right.load(left)

    # --- 履歴・ジャンプ ---
    def cmd_back(self):
        pane = self.active
        previous = pane.history.current
        target = pane.history.back()
        if target is not None:
            pane.load(target, history=("back", previous))

    def cmd_forward(self):
        pane = self.active
        previous = pane.history.current
        target = pane.history.forward()
        if target is not None:
            pane.load(target, history=("forward", previous))

    def _open_picker(self, title, items, on_path, on_accept=None, **kwargs):
        """J/H/L の選択窓(picker.PickerWindow を流用)。決めたらアクティブ窓をそこへ。
        on_accept を渡すと (名前, data) をそのまま受け取る(J の「ここを登録」用)。"""
        from picker import PickerWindow

        if self._picker is not None:
            self._picker.close()

        def accept(_name, data):
            if on_accept is not None:
                return on_accept(_name, data)   # True なら選択窓を閉じない
            path = data[1] if isinstance(data, tuple) else data
            on_path(path)

        picker = PickerWindow(title, items, accept, **kwargs)
        picker.closed.connect(self._on_picker_closed)
        self._picker = picker
        picker.show()
        return picker

    def _on_picker_closed(self) -> None:
        try:
            self._picker = None
            self.activateWindow()
            self.active.view.setFocus()
        except Exception:  # noqa: BLE001
            _log_exception("pickerClosed")

    def jump_to(self, path: str) -> None:
        """入力やブックマークから来たパスへ。ファイルならその置き場所を開いて合わせる
        (判定は読み取りスレッドの read_folder がやる。ネットワーク越しでも固まらない)。"""
        self.active.load(path)

    # --- 一時置き場(T / Shift+T) ---
    def _save_stash(self) -> None:
        save_values(self.app_settings, self.settings_path,
                    {"stash": list(self.stash_paths)})

    def add_stash_paths(self, paths) -> int:
        """パスを置き場へ登録する(重複は除く)。登録できた件数を返す。"""
        known = {os.path.normcase(p) for p in self.stash_paths}
        added = 0
        for path in paths:
            path = os.path.normpath(path)
            if os.path.normcase(path) in known:
                continue
            known.add(os.path.normcase(path))
            self.stash_paths.append(path)
            added += 1
        if added:
            self._save_stash()
        return added

    def remove_stash_paths(self, paths) -> None:
        drop = {os.path.normcase(os.path.normpath(p)) for p in paths}
        kept = [p for p in self.stash_paths if os.path.normcase(p) not in drop]
        if len(kept) != len(self.stash_paths):
            self.stash_paths = kept
            self._save_stash()

    def cmd_stash_add(self):
        pane = self.active
        if pane.stash:
            self.log("一時置き場: 置き場の中からは登録できません")
            return
        if self._refuse_archive("一時置き場への登録"):
            return
        targets = pane.targets()
        if not targets:
            return
        added = self.add_stash_paths(pane.target_paths())
        total = len(self.stash_paths)
        if added:
            self.log(f"一時置き場: {added}件を登録しました（全{total}件）")
            other = self.other
            if other.stash:
                other.show_stash()
        else:
            self.log(f"一時置き場: すでに登録されています（全{total}件）")

    def cmd_stash_toggle(self):
        pane = self.active
        if pane.stash:
            pane.close_stash()
        else:
            pane.show_stash()

    def _stash_remove_selected(self) -> None:
        """置き場での削除キー: 実ファイルは消さず、登録だけを外す。"""
        pane = self.active
        targets = pane.targets()
        if not targets:
            return
        names = [e.name for e in targets]
        if not self.confirm("一時置き場",
                            f"{len(names)}件を一時置き場から外しますか？\n"
                            "（ファイル自体は削除されません）",
                            default_yes=True):
            return
        # カーソルの行き先は通常窓の削除と同じ: 元の名前が残ればその行、
        # 無ければ元の行(次に来たもの)に留まる。先頭へは戻さない。
        entry = pane.cursor_entry()
        prev_name = entry.name if entry is not None else None
        prev_row = pane.cursor_row()
        self.remove_stash_paths(names)
        pane.show_stash()
        if pane.entries:
            target = pane._row_of(prev_name) if prev_name else None
            pane.set_cursor(target if target is not None
                            else min(prev_row, len(pane.entries) - 1))
        self.log(f"一時置き場: {len(names)}件を外しました（全{len(self.stash_paths)}件）")

    def cmd_history_jump(self):
        if not self.recent:
            self.log("履歴がありません")
            return
        items = [(p, p) for p in self.recent]
        self._open_picker("フォルダ履歴", items, self.jump_to)

    def cmd_bookmark_jump(self):
        # launcher は explorer_nav 経由で comtypes を読み込む。ファイラの起動を軽く保つ
        # ため、J を押したときに初めて読む(COM のオブジェクトは作らない。読み込むだけ)。
        import command_launcher
        import launcher
        import unified_picker

        # 押すたびに settings.json を読み直す。ファイラを開いている間に常駐側(Win+J)で
        # 足したブックマークも、開き直さずに出るように。登録・削除・並べ替えも読み直した
        # dict に対して launcher の関数で行う(ファイルはキーだけ差し替えるので、ファイラ
        # 自身の filer セクションとは消し合わない)。
        current = (settings_module.load_settings(self.settings_path)
                   if self.settings_path else self.app_settings)
        # 書庫の中なら書庫のあるフォルダを登録する。ブックマークはあふｗ・エクスプローラ
        # からも使うので、書庫の中のパスを渡しても向こうが開けない。
        add_path = self.active.real_dir()
        picker = None
        history = command_launcher.load_history()
        apps = self._unified_apps()
        try:
            import taskbar_launcher

            features = [(key, item["label"])
                        for key, item in taskbar_launcher.ITEMS.items()]
        except Exception:  # noqa: BLE001  機能の表が読めなくても他のモードは出す
            features = []
        # モードと「未登録アプリを広げたか」は、候補を作る側と共有する dict で持つ。
        state = {"mode": unified_picker.INITIAL_MODE, "apps_expanded": False}

        def build_items() -> list:
            picker_state = current.get("unified_picker")
            pinned = picker_state.get("pinned_features") \
                if isinstance(picker_state, dict) else []
            return unified_picker.build_mode_items(
                state["mode"],
                command_launcher.build_entries(current),
                features=features,
                pinned_keys=[k for k in pinned if isinstance(k, str)],
                recent=list(self.recent),
                add_path=add_path,
                stash_count=len(self.stash_paths), show_import=False)

        def record(data):
            nonlocal history
            raw = data.get("history_text")
            if not raw and data.get("bookmark") and data.get("name"):
                raw = data["name"]
            if raw:
                history = command_launcher.record_history(history, raw)
                command_launcher.save_history(history)

        def accept(_name, data):
            if not isinstance(data, dict):
                return None
            kind = data.get("kind")
            if kind == "stash":
                self.active.show_stash()
                return None
            if kind == "jump":
                self.jump_to(data.get("path") or "")
                record(data)
                return None
            if kind == "open":
                _os_startfile(data.get("target") or "")  # noqa: S606
                record(data)
                return None
            if kind == "exec":
                entry = data.get("entry")
                if entry is None:
                    return None
                action, payload = command_launcher.build_command(entry)
                if action == "exec":
                    command, workdir = payload
                    if command_launcher.run_exec(command, workdir):
                        record(data)
                elif action == "open":
                    _os_startfile(payload)  # noqa: S606
                    record(data)
                elif action == "jump":
                    self.jump_to(payload)
                    record(data)
                return None
            if kind == "feature":
                # 機能の実行は常駐のプロセスの役目。IPC で依頼する。
                self._run_resident_feature(data.get("item_key") or "")
                return None
            if kind == "more_apps":
                state["apps_expanded"] = True
                picker.set_items(build_items())
                return True
            if kind == "app" or kind == "file":
                path = data.get("path") or ""
                if path:
                    _os_startfile(path)  # noqa: S606
                return None
            if kind == "web":
                url = data.get("url") or ""
                if url:
                    _os_startfile(url)  # noqa: S606
                return None
            if kind == "builtin":
                return builtin(data.get("id"))
            if kind == "add":
                return add(data)
            return None

        def builtin(builtin_id):
            nonlocal current
            if builtin_id == "command":
                # 管理窓はモーダルで、保存は窓の側が行う。閉じたら一覧を作り直す。
                command_launcher.open_manager(current, self.settings_path, picker)
                picker.set_items(build_items())
                return True
            if builtin_id == "config":
                if self.settings_path:
                    _os_startfile(self.settings_path)  # noqa: S606
                return None
            if builtin_id == "reload":
                current = (settings_module.load_settings(self.settings_path)
                           if self.settings_path else self.app_settings)
                picker.set_items(build_items())
                self.log("ブックマーク: 登録を読み直しました")
                return True
            return None

        def add(data):
            path = data.get("path") or ""
            if not path:
                return None
            # 登録済みのフォルダなら増やさない。知らせて、その行を選んだまま窓を開けておく
            existing = launcher.find_bookmark_by_path(current, path)
            if existing is not None:
                items = build_items()
                picker.set_items(items)
                for display, payload, _match in items:
                    if isinstance(payload, dict) and (
                            payload.get("path") == path
                            or payload.get("target") == path):
                        picker.select_data(payload, display)
                        break
                self.log(f"ブックマーク: 登録済みです（{existing['name']} → {existing['path']}）")
                return True
            # 名前の既定値はフォルダ名。ルート(C:\)は basename が空なのでパスそのもの。
            default_name = os.path.basename(path.rstrip("\\/")) or path
            # 親はピッカー。窓(self)に付けると、最前面のピッカーの裏に隠れたまま入力を
            # 塞いでしまい、あっふ全体が操作できなくなった(2026-11-01)
            name = launcher._ask_name(picker, default_name)
            if name is None:
                return True
            if launcher.save_bookmark(current, self.settings_path, name, path):
                self.log(f"ブックマーク: 登録しました（{name} → {path}）")
            else:
                self.log("ブックマーク: 設定ファイルに保存できませんでした")
            return None

        def identity(data):
            kind = data.get("kind")
            if kind == "jump":
                return data.get("name") or "", data.get("path") or ""
            if kind == "open":
                return data.get("name") or "", data.get("target") or ""
            if kind == "exec":
                entry = data.get("entry")
                if entry is not None:
                    return entry.name, entry.target
            return "", ""

        def delete(_name, data):
            if not isinstance(data, dict) or not data.get("bookmark"):
                return
            name, path = identity(data)
            if not name:
                return
            if not self.confirm("フォルダブックマーク", f"{name} を削除しますか？",
                                default_yes=False, parent=picker):
                return
            if launcher.delete_bookmark(current, self.settings_path, name, path):
                picker.set_items(build_items())
                self.log(f"ブックマーク: 削除しました（{name}。控え: {launcher.DELETED_LOG_NAME}）")
            else:
                self.log("ブックマーク: 設定ファイルに保存できませんでした")

        def move(_name, data, step):
            if not isinstance(data, dict) or not data.get("bookmark"):
                return
            name, path = identity(data)
            if not name:
                return
            if launcher.move_bookmark(current, self.settings_path, name, path, step):
                picker.set_items(build_items())


        dynamics = unified_picker.make_mode_dynamics(
            entries=command_launcher.build_entries(current),
            apps=apps,
            web_searches=(current.get("command_palette") or {}).get("web_searches"),
            file_search=self._unified_filer_file_search(),
            state=state)

        def mode_change(char):
            state["mode"] = char
            if char is not None:
                picker.set_items(build_items())

        picker = self._open_picker(
            "統合ピッカー", build_items(), self.jump_to, on_accept=accept,
            ime_off=True,   # 開いた直後は無変換(フォルダ名は英数字で打ち始めることが多い)
            **unified_picker.picker_kwargs(
                state, dynamics=dynamics, on_delete=delete, on_move=move,
                on_mode_change=mode_change,
                on_calc=self._open_picker_calculator,
                on_ctrl_enter=lambda name, data: self._picker_ctrl_enter(
                    picker, name, data),
                context="filer"))

    def _run_resident_feature(self, item_key: str) -> None:
        """統合ピッカー(!)で選ばれた機能の実行を、常駐へ IPC で依頼する。

        機能は常駐のプロセスでしか実行できない。送信は応答待ちで詰まる
        ことがあるので別スレッドで投げ、こちらは依頼したことだけ記録する。"""
        if not item_key:
            return

        def work():
            try:
                import traytools_send

                traytools_send.send("feature", [item_key])
            except Exception:  # noqa: BLE001  届かなくてもファイラは続ける
                pass

        threading.Thread(target=work, daemon=True).start()
        self.log(f"機能: 常駐へ実行を依頼しました（{item_key}）")

    def _open_picker_calculator(self, expr: str, pos=None) -> None:
        """統合ピッカーの `=` から電卓(式の作法)を開く。ピッカーは閉じている。

        位置はピッカーのあった場所(実機確認 #1)。"""
        import calculator

        old = getattr(self, "_picker_calculator", None)
        if old is not None:
            old.close()
        window = calculator.create_window(expression_mode=True,
                                          seed=expr or "")
        self._picker_calculator = window

        def forget():
            if getattr(self, "_picker_calculator", None) is window:
                self._picker_calculator = None

        window.closed.connect(forget)
        if pos is not None:
            window.show_at(pos)
        else:
            window.show_at_cursor_screen()

    @staticmethod
    def _picker_row_path(data):
        """ピッカーの行データから (パス, フォルダか) を取る。パスでなければ (None, False)。"""
        kind = data.get("kind")
        if kind == "jump":
            return data.get("path") or None, True
        if kind == "file" or kind == "app":
            return data.get("path") or None, False
        if kind == "exec":
            entry = data.get("entry")
            if entry is not None:
                return entry.target or None, False
        if kind == "open":
            target = data.get("target") or ""
            if target and os.path.exists(target):
                return target, os.path.isdir(target)
        return None, False

    def _picker_ctrl_enter(self, picker, _name, data) -> None:
        """統合ピッカーの Ctrl+Enter: あっふの Ctrl+Enter メニューをピッカーの上に重ねる。

        対象はパスを持つ行。ピッカーは閉じず、メニューを選ばずに閉じたら
        ピッカーに戻る(モーダルなメニューを exec するだけなので自然に戻る)。
        フォルダの行では、先頭に開き方(あっふ左窓・右窓・Explorer 系)を足す。
        実行ファイルの行では「ランチャ登録する」も足す(cmd_ext_menu と同じ)。"""
        if not isinstance(data, dict):
            return
        path, is_dir = self._picker_row_path(data)
        if not path:
            return
        import types

        entry = types.SimpleNamespace(
            name=os.path.basename(path.rstrip("\\/")) or path,
            is_dir=is_dir, is_parent=False)
        kind = filer_extmenu.menu_kind(entry)
        shared, local = filer_extmenu.find_menus(
            kind, self.menu_shared_dir, self.menu_local_dir)
        common = filer_extmenu.common_items(self.menu_shared_dir)
        resolver = self.menu_resolver()
        lines = filer_extmenu.visible_layers(
            [shared, local, common], resolver, in_archive=False)
        items = self._layer_items(lines, (), ())
        used = {str(i[0]).upper() for i in items if isinstance(i, tuple)} | {"M"}

        def free_key(candidates):
            for key in candidates:
                if key not in used:
                    used.add(key)
                    return key
            return "?"

        if is_dir:
            items.append(None)
            for label, value in (
                    ("あっふ左窓で開く", ("open_dest", "left")),
                    ("あっふ右窓で開く", ("open_dest", "right")),
                    ("Finder で開く", ("open_dest", "explorer_new"))) if sys.platform == "darwin" else (
                    ("あっふ左窓で開く", ("open_dest", "left")),
                    ("あっふ右窓で開く", ("open_dest", "right")),
                    ("Explorer（直前アクティブ）", ("open_dest", "explorer")),
                    ("Explorer（直前アクティブに新規タブ）", ("open_dest", "explorer_tab")),
                    ("Explorer（新規窓）", ("open_dest", "explorer_new"))):
                items.append((free_key("LRTEWN"), label, value))
        else:
            # ファイルの行では、EDDy で開く判定が "never" でない
            # ものに限り内蔵エディタの入口を足す(一覧の Ctrl+E・
            # 右クリックと同じ判定 _editor_open_state。未回答の
            # 拡張子は、押したときに E キーと同じ確認が出る)。
            if self._editor_open_state(os.path.basename(path)) != "never":
                items.append((free_key("T"), "EDDyで開く",
                              ("text_editor", path)))
            if self._launcher_registerable(path):
                items.append((free_key("LKR"), "ランチャ登録する",
                              ("register_launcher", path)))
        items.append(("M", "メニューを編集", ("edit",)))
        menu, chosen = self.build_menu(kind, items)
        view = picker.list
        rect = view.visualRect(view.currentIndex())
        pos = view.viewport().mapToGlobal(
            rect.bottomLeft() if rect.isValid() else view.rect().center())
        choice = chosen.get(menu.exec(pos))
        if choice is None:
            return
        if isinstance(choice, tuple) and len(choice) == 2 \
                and choice[0] == "text_editor":
            self._open_path_in_text_editor_asking(choice[1])
            return
        if isinstance(choice, tuple) and len(choice) == 2 \
                and choice[0] == "open_dest":
            self._open_folder_dest(path, choice[1])
            return
        ctx = {"targets": [path], "P": os.path.dirname(path),
               "F": os.path.basename(path), "O": self.other.path or "",
               "E": "" if is_dir else filer_extmenu.kind_of_name(
                   os.path.basename(path)),
               "cwd": os.path.dirname(path)}
        self.run_menu_choice(choice, kind, ctx, resolver)

    def _open_folder_dest(self, path: str, dest: str) -> None:
        """ピッカーのフォルダ行で選ばれた開き方を実行する。"""
        if dest == "left":
            self.left.load(path)
            self.activate("left")
            return
        if dest == "right":
            self.right.load(path)
            self.activate("right")
            return
        if dest in ("explorer", "explorer_tab"):
            import action_log
            import explorer_nav

            hwnd = explorer_nav.last_active_hwnd()
            if hwnd:
                ok = (explorer_nav.navigate_new_tab(hwnd, path)
                      if dest == "explorer_tab"
                      else explorer_nav.navigate(hwnd, path))
                if ok:
                    # 直前アクティブを選んだのだから、その窓を前面に出す
                    # (実機確認 #6。前面化できなくても移動は済んでいる)
                    explorer_nav.activate_window(hwnd)
                    # 画面のログ欄はファイルに残らないので、開き方の分岐を
                    # action.log にも残す(新規タブの効きの切り分け用 #6)
                    action_log.record(
                        "フォルダを開く", f"dest={dest} path={path}", "filer")
                    return
                action_log.record(
                    "フォルダを開く",
                    f"dest={dest} 移動できず新規窓へ path={path}", "filer")
                self.log("フォルダを開く: エクスプローラで開けなかったので、新規窓で開きます")
            else:
                action_log.record(
                    "フォルダを開く",
                    f"dest={dest} エクスプローラ無し・新規窓へ path={path}",
                    "filer")
                self.log("フォルダを開く: エクスプローラが開いていないので、新規窓で開きます")
        # explorer_new、および explorer / explorer_tab で届かなかったときの受け皿
        if sys.platform == "darwin":
            try:
                filer_shell.reveal_folder(path)
            except OSError as e:
                self.log(f"フォルダを開けません: {path}  ({e})")
            return
        try:
            subprocess.Popen(["explorer.exe", os.path.normpath(path)],
                             close_fds=True)
        except OSError as e:
            self.log(f"フォルダを開けません: {path}  ({e})")

    def _unified_apps(self):
        """統合ピッカー用に、スタートメニューのアプリ候補を1度だけ走査する。"""
        cached = getattr(self, "_unified_apps_cache", None)
        if cached is None:
            import command_palette

            cached = command_palette.scan_app_candidates()
            self._unified_apps_cache = cached
        return cached

    def _unified_filer_file_search(self):
        """統合ピッカーの動的候補用に、Everything 検索の関数を返す。

        es が無い・時間切れのときは候補が出ないだけ。時間切れしたら、その窓を
        開いている間はもう試さない(打ち込みが引っかかり続けるため)。"""
        state = {"dead": False, "argv": None}

        def search(query):
            if state["dead"]:
                return []
            if state["argv"] is None:
                state["argv"] = self.active.find_es() or False
                if not state["argv"]:
                    state["dead"] = True
                    return []
            result = filer_everything.run_search(
                state["argv"], query, None, limit=5, timeout=1.5)
            if result.status == "timeout":
                state["dead"] = True
                return []
            if result.status not in ("done", "limit"):
                return []
            return list(result.paths)

        return search

    def cmd_desktop(self):
        self.active.load(filer_shell.desktop_path())

    def cmd_drive(self):
        drives = filer_shell.list_drives()
        # いま居るドライブを選んだ状態で開く(無ければ先頭)。
        current = os.path.normcase(self.active.drive_root() or "")
        row = next((i for i, (root, _label) in enumerate(drives)
                    if os.path.normcase(root) == current), None)
        self._open_picker("ドライブ", [(label, root) for root, label in drives], self.jump_to,
                          initial_row=row)

    # --- マスク ---
    def cmd_mask_clear(self):
        # : はマスクを *.* に戻す。ライブ絞り込みと★の範囲もいっしょに解く(「全部見せる」キー)。
        self.active.clear_live_filter(rebuild=False)
        self.active.clear_rating(refresh=False)
        self.active.set_mask(core.DEFAULT_MASK)

    # --- プレビュー(F3) ---
    def cmd_preview_toggle(self):
        if self.preview_on:
            self.preview_off()
        elif core.preview_kind(self.active.cursor_entry(), self.viewer_extensions) in (
                "image", "text"):
            # 画像・テキストは V / F3 も Enter と同じビュア状態で開く(軽いプレビューと2種類
            # あると紛らわしいため。2026-11-27 陽太さん、テキストは 2026-11-28)。
            # F3 / Enter / Esc / BS のどれでも閉じる。
            self._open_in_viewer()
        else:
            self.preview_show()

    def preview_show(self) -> None:
        """反対窓の場所をプレビューに差し替える(反対窓のパスやマークはそのまま持っておく)。"""
        import filer_preview  # 使うときに読む

        other = self.other
        self.preview_side = other.side
        if self.preview_widget is None:
            self.preview_widget = filer_preview.PreviewWidget(self, self.colors, self.log_font)
            try:
                import filer_video

                filer_video.warm_cv()   # 動画のサムネ用の cv2 を裏で読んでおく
            except Exception:  # noqa: BLE001  速くなるだけの先読み
                pass
            # 埋め込みのテキストビュアから Esc / Tab / Enter で一覧へ戻る
            self.preview_widget.leave.connect(self._leave_preview_viewer)
            self.preview_widget.edit.connect(self._edit_from_preview)
            self.preview_widget.move.connect(self._move_from_preview)
            self.preview_widget.done.connect(self._leave_viewer_mode)
            self.preview_widget.menu.connect(self._menu_from_preview)
            self.preview_widget.video_move.connect(self._move_video)
            self.preview_widget.video_done.connect(self._stop_player)
        index = self.hsplit.indexOf(other)
        self.hsplit.insertWidget(index, self.preview_widget)
        other.hide()
        self.preview_widget.show()
        self.preview_on = True
        self.image_turn.reset()
        self._image_wait_seq = None
        # 右窓から入ったときはフルスクリーンで出す(あふｗのビューア準拠。
        # 2026-10-29 要望)。左窓からのときは従来どおり反対窓の場所だけ。
        self._preview_fullscreen = self.active_side == "right"
        self._preview_was_maximized = self.isMaximized()
        # 戻す先は自分で控える。showNormal() 任せだと、Qt が控えた大きさを失って
        # 画面いっぱいのまま戻ることがある(offscreen のテストで実際に起きた)。
        self._preview_normal_geometry = (
            None if self._preview_was_maximized else self.geometry())
        if self._preview_fullscreen:
            self.showFullScreen()
        self.apply_layout()
        self.active.view.setFocus()
        if self._preview_fullscreen:
            # 大きさが変わってから読み始める(先に読むと小さい箱で縮められる)
            QTimer.singleShot(0, lambda: self.preview_on
                              and self.schedule_preview(immediate=True))
        else:
            self.schedule_preview(immediate=True)

    def _edit_from_preview(self) -> None:
        """プレビューのビュアで Enter: 一覧へ戻って、カーソルのファイルを編集(E と同じ)。"""
        try:
            self.active.view.setFocus()
            self.cmd_text_editor()      # E と同じ(内蔵エディタ EDDy)。filer.editor(メモ帳)ではない
        except Exception:  # noqa: BLE001  スロットで投げ切ると落ちる
            _log_exception("editFromPreview")

    # --- ビュア状態(Enter で入る。どの種類でも Enter / Esc で出る) ---
    def _enter_viewer_mode(self) -> None:
        """ビュア状態に入る。見た目を変え、出せるならビュア(テキスト・ブラウザ)へ入る。"""
        self.viewer_mode = True
        self._focus_viewer_when_ready = True    # 読み込みが終わったら中へ入る
        if self.preview_widget is not None:
            self.preview_widget.set_viewer_mode(True)
        self._activate_viewer()

    def _activate_viewer(self) -> bool:
        """プレビューに出ているものがビュアで操作できるなら、そちらへフォーカスを渡す。"""
        pw = self.preview_widget
        return bool(pw is not None and (pw.focus_viewer() or pw.enter_web()))

    def _leave_viewer_mode(self) -> None:
        """Enter / Esc でビュア状態を出る。Enter で開いたプレビューなら閉じる。
        F3 / V で開いたものは、ふつうのプレビューへ戻る。"""
        try:
            self.viewer_mode = False
            self.player_mode = False
            self._focus_viewer_when_ready = False
            if self.preview_widget is not None:
                self.preview_widget.stop_player()
                self.preview_widget.set_viewer_mode(False)
            if self._preview_from_enter:
                self.preview_off()
            self._leave_preview_viewer()
        except Exception:  # noqa: BLE001
            _log_exception("leaveViewerMode")

    def _menu_from_preview(self) -> None:
        """ビュアで Ctrl+Enter: 一覧へフォーカスを戻して拡張子別メニューを出す。"""
        try:
            if self.player_mode:
                self.cmd_ext_menu()     # 再生は続けたまま、メニューを出す(閉じたらプレーヤへ戻る)
                if self.preview_widget is not None:
                    self.preview_widget.focus_player()
                return
            self._leave_preview_viewer()
            self.cmd_ext_menu()
        except Exception:  # noqa: BLE001
            _log_exception("menuFromPreview")

    # --- 内蔵プレーヤ(動画) ---
    def _start_player(self) -> None:
        """Ctrl+Enter のメニューの「内蔵プレーヤ」: カーソルの動画を、反対窓いっぱいで再生する。"""
        entry = self.active.cursor_entry()
        if core.preview_kind(entry, self.viewer_extensions) not in ("video", "audio"):
            self.log("内蔵プレーヤ: 動画・音声ファイルではありません")
            return
        if not self.preview_on:
            self.preview_show()
            self._preview_from_enter = True
        self.player_mode = True
        self.viewer_mode = True
        if self.preview_widget is not None:
            self.preview_widget.set_viewer_mode(True)
        self.schedule_preview(immediate=True)       # 読めたら _on_preview_ready で再生を始める

    def _media_kind(self) -> str:
        """カーソルが音声なら "audio"、それ以外は "video"(↑↓ で飛ぶ先・何本目かの数え方)。"""
        kind = core.preview_kind(self.active.cursor_entry(), self.viewer_extensions)
        return "audio" if kind == "audio" else "video"

    def _video_counter(self) -> str:
        """「3 / 12」: いまの窓の動画のうち、カーソルが何本目か。"""
        pane = self.active
        want = self._media_kind()
        videos = [i for i, e in enumerate(pane.entries)
                  if core.preview_kind(e, self.viewer_extensions) == want]
        row = pane.cursor_row()
        return f"{videos.index(row) + 1} / {len(videos)}" if row in videos else ""

    def _move_video(self, step: int) -> None:
        """プレーヤで ↑↓: 前・次の動画へ(動画でないファイルは飛ばす)。端では動かない。"""
        try:
            pane = self.active
            want = self._media_kind()
            row = pane.cursor_row() + step
            while 0 <= row < len(pane.entries):
                if core.preview_kind(pane.entries[row], self.viewer_extensions) == want:
                    pane.set_cursor(row)
                    return
                row += step
        except Exception:  # noqa: BLE001
            _log_exception("moveVideo")

    def _stop_player(self) -> None:
        """プレーヤで Esc: 再生をやめて、動画の情報の表示(ビュア状態)へ戻る。"""
        try:
            self.player_mode = False
            if self.preview_widget is not None:
                self.preview_widget.stop_player()
            self.schedule_preview(immediate=True)   # 情報とサムネを出し直す
            self._leave_preview_viewer()
        except Exception:  # noqa: BLE001
            _log_exception("stopPlayer")

    def _move_from_preview(self, step: int) -> None:
        """プレビューのビュアで ←→: 一覧のカーソルを前・次へ(プレビューが読み替わる)。"""
        try:
            pane = self.active
            self._focus_viewer_when_ready = True    # 次のファイルが出たら、またビュアへ入る
            pane.set_cursor(pane.cursor_row() + int(step))
        except Exception:  # noqa: BLE001
            _log_exception("moveFromPreview")

    def _leave_preview_viewer(self) -> None:
        """埋め込みのテキストビュアから一覧へフォーカスを戻す。"""
        try:
            self.active.view.setFocus()
        except Exception:  # noqa: BLE001  スロットで投げ切ると落ちる
            _log_exception("leavePreviewViewer")

    def preview_off(self) -> None:
        if not self.preview_on:
            return
        self.preview_on = False
        self._focus_viewer_when_ready = False
        self._preview_from_enter = False
        self.viewer_mode = False
        self.player_mode = False
        if self._preview_fullscreen:
            self._preview_fullscreen = False
            if self._preview_was_maximized:
                self.showMaximized()
            else:
                self.showNormal()
                saved = getattr(self, "_preview_normal_geometry", None)
                if saved is not None and saved.isValid():
                    self.setGeometry(saved)
        self._preview_timer.stop()
        with self._preview_lock:
            self._preview_generation += 1   # 待ち行列と読み込み中の結果は捨てる
            self._preview_queue.clear()
        self._image_wait_seq = None         # 読み込み待ちは必ず解く(キーを捨て続けない)
        self.image_turn.reset()             # 回転・回転固定はビュアを抜けたら解く
        pane = self.pane(self.preview_side)
        if self.preview_widget is not None:
            self.preview_widget.shutdown()      # 埋め込みビュアの読み込みスレッドを止める
            self.preview_widget.hide()
            self.preview_widget.setParent(None)
            self.preview_widget.deleteLater()
            self.preview_widget = None
        index = 0 if pane.side == "left" else 1
        self.hsplit.insertWidget(index, pane)
        pane.show()
        self.preview_side = None
        self.apply_layout()

    def schedule_preview(self, immediate: bool = False) -> None:
        """カーソルが動いたらプレビューを作り直す。連打で重くならないよう少し待つ。

        画像だけは待たない。下キーの長押しで次々と切り替えたいので、その場で
        読み始める(画像は表示の大きさに縮小して読むので1枚が速い。古い結果は
        要求番号で捨てられる)。"""
        if not getattr(self, "preview_on", False):
            return
        delay = 0 if immediate else PREVIEW_DELAY_MS
        if delay and core.preview_kind(self.active.cursor_entry(),
                                        self.viewer_extensions) == "image":
            delay = 0
        if delay:
            self._preview_timer.start(delay)
            return
        # 待ち時間が無いときはタイマーを経由せず、その場で待ち行列へ積む。
        # 0ミリ秒タイマーだと、イベントが回る前に続いたカーソル移動が1件に
        # 潰れてしまい、通り過ぎた画像が積まれないことがあるため。
        self._preview_timer.stop()
        self._start_preview()

    def _start_preview(self, force: bool = False) -> None:
        """いまのカーソルのファイルを読み込みへ回す(実際の読み取りは _drain_preview)。

        force は同じファイルでも読み直す(回転で縦横が入れ替わり、読み込みの縮小の
        大きさが合わなくなったとき)。"""
        try:
            if not self.preview_on or self.preview_widget is None:
                return
            pane = self.active
            entry = pane.cursor_entry()
            kind = core.preview_kind(entry, self.viewer_extensions)
            widget = self.preview_widget
            path = os.path.join(pane.path, entry.name) if kind != "none" else None
            # 別のファイルへ移ったら、回転固定していなければ向きを戻す
            self.image_turn.on_path(path)
            widget.set_turn(self.image_turn.turn, self.image_turn.suffix(), rerender=False)
            if kind == "none":
                with self._preview_lock:
                    self._preview_queue.clear()
                self._image_wait_seq = None
                widget.show_result({"title": "..", "lines": [], "image": None})
                # 読み込みを通らないので、ここでもフォーカスを一覧へ戻す(HTML のブラウザ表示から
                # ← で「..」へ移ると、隠れたブラウザが握ったままキーが死ぬ。2026-11-28)
                QTimer.singleShot(0, self._rescue_list_focus)
                QTimer.singleShot(200, self._rescue_list_focus)
                self._focus_viewer_when_ready = False   # 「..」で連続は切れる。次はまず一覧で動く
                return
            box = widget.image_box()
            odd = kind == "image" and core.turn_swaps_size(self.image_turn.turn)
            if odd:
                box = (box[1], box[0])   # 回して出すので、縦横を入れ替えた箱に収めて読む
            widget.show_loading(entry.name)
            with self._preview_lock:
                pending = self._preview_queue
                if not force and pending and pending[-1][2] == path:
                    return      # 同じファイルがまだ読み始められずに待っているなら1件でよい
                self._preview_seq += 1
                item = (self._preview_generation, self._preview_seq, path,
                        kind, entry, box, pane.archive, odd)
                # まだ読み始めていない古い要求は捨てて、最新だけを読む。長押しは
                # _drops_repeat で画像を出せる速さに抑えるので、通り過ぎる画像は
                # 出ない。単発の連打では途中を飛ばして、表示がカーソルに早く追いつく。
                self._preview_queue[:] = [item]
                if kind == "image":
                    self._image_wait_seq = self._preview_seq
                    self._image_wait_since = time.monotonic()
                else:
                    self._image_wait_seq = None
                if self._preview_worker_on:
                    return
                self._preview_worker_on = True
            threading.Thread(target=self._drain_preview, daemon=True,
                             name="filer-preview").start()
        except Exception:  # noqa: BLE001
            self._image_wait_seq = None
            self.log(f"エラー: {_log_exception('preview')}")

    def _drain_preview(self) -> None:
        """待ち行列を1件ずつ読み、表示へ回す(読み取りスレッド)。"""
        import filer_preview

        while True:
            with self._preview_lock:
                if not self._preview_queue:
                    self._preview_worker_on = False
                    return
                generation, seq, path, kind, entry, box, archive, odd = \
                    self._preview_queue.pop(0)
            # 写真は、まず切り抜きだけ当てて出す(流し見で補正のある写真だけもたつかないように)
            photo = kind == "image" and archive is None
            options = {"edits": False} if photo else {}
            try:
                result = filer_preview.load_preview(path, kind, entry, box, archive, **options)
            except Exception as e:  # noqa: BLE001  1件の失敗で行列を止めない
                result = {"kind": "info", "title": entry.name, "image": None,
                          "lines": core.info_lines(entry.name, entry)
                          + ["", f"（読めません: {e}）"]}
            result["seq"] = seq
            result["path"] = path
            result["turn_odd"] = odd
            try:
                self.bridge.preview_ready.emit((generation, result))
                if photo and self._preview_settled(generation):
                    edited = filer_preview.with_edits(result, box)
                    if edited is not None and self._preview_settled(generation, 0):
                        self.bridge.preview_ready.emit((generation, edited))
            except RuntimeError:
                pass
            except Exception:  # noqa: BLE001  補正が当てられなくても、最初の絵は出ている
                _log_exception("previewEdits")

    def _preview_settled(self, generation, wait: float = PREVIEW_EDITS_DELAY) -> bool:
        """wait 秒のあいだ次の要求が来なければ True(読み取りスレッドで待つ)。"""
        until = time.monotonic() + wait
        while True:
            with self._preview_lock:
                if self._preview_queue or generation != self._preview_generation:
                    return False
            left = until - time.monotonic()
            if left <= 0:
                return True
            time.sleep(min(left, 0.01))

    def _on_preview_ready(self, payload) -> None:
        try:
            generation, result = payload
            seq = result.get("seq")
            if self._image_wait_seq is not None and seq is not None \
                    and seq >= self._image_wait_seq:
                self._image_wait_seq = None     # 待っていた画像が出た(失敗でも解く)
            if generation != self._preview_generation or self.preview_widget is None:
                return     # プレビューを閉じた(開き直した)あとに届いた結果
            if self.player_mode:
                if (result.get("kind") in ("video", "audio") and result.get("path")
                        and self.preview_widget.play_video(
                            result["path"], result.get("title", ""), self._video_counter())):
                    return      # 内蔵プレーヤで再生(情報の表示は作らない)
                self.player_mode = False    # 動画・音声でない・再生できない: 通常の表示へ
                self.preview_widget.stop_player()
            self.preview_widget.show_result(result)
            # ページが替わってビュアが隠れると、Qt がフォーカスを近くの部品(読み取り専用の
            # 文字欄など)へ移すことがある。そこは矢印キーを食べるだけで、一覧が動かなくなる
            # (2026-11-27 の固まり。Tab で戻る)。落ち着いたあとで一覧へ戻す。
            QTimer.singleShot(0, self._rescue_list_focus)
            QTimer.singleShot(200, self._rescue_list_focus)   # ブラウザ表示は遅れてフォーカスを握る
            if self._focus_viewer_when_ready:
                # Enter で開いたとき・ビュアの ←→ で移ったときは、出たらそのまま中へ入る
                self._focus_viewer_when_ready = False
                self._activate_viewer()
            self._reload_if_turned(result)
            self._update_preview_rating()
        except Exception:  # noqa: BLE001
            self._image_wait_seq = None
            _log_exception("previewReady")

    def _rescue_list_focus(self) -> None:
        """フォーカスが、キーを受け付けない所に迷い込んでいたら、一覧へ戻す。

        ビュア・ブラウザ表示・プレーヤは、いま出ているときだけ持っていてよい。隠れたものや、
        メッセージ窓・プレビューの文字欄のような「矢印キーを食べるだけ」の部品が持っていたら、
        一覧へ戻す(2026-11-27: HTML のブラウザ表示から ← で「..」へ移ると、隠れたブラウザが
        フォーカスを持ったまま、方向キーが効かなくなった)。"""
        try:
            if not self.isActiveWindow() or QApplication.activeModalWidget()                     or QApplication.activePopupWidget():
                return
            fw = QApplication.focusWidget()
            widget = self.preview_widget
            if fw is None:
                if widget is not None and self.preview_on:
                    self.active.view.setFocus()
                return
            if fw is self.log_view:
                self.active.view.setFocus()
                return
            if widget is None or not widget.isAncestorOf(fw):
                return
            allowed = []
            if widget.viewer_shown():
                allowed.append(widget.viewer)
            if widget.web_shown() and self.viewer_mode:     # 一覧で選んだだけのときは持たせない
                allowed.append(widget.web)
            if widget.player_shown():
                allowed.append(widget.player_view)
            if not any(a is fw or a.isAncestorOf(fw) for a in allowed):
                self.active.view.setFocus()
        except Exception:  # noqa: BLE001  タイマーから呼ぶ
            _log_exception("rescueListFocus")

    def _drops_repeat(self, event) -> bool:
        """画像の読み込み中に来た、オートリピートのカーソル移動か(捨てるもの)。

        単発の押下は捨てない(取りこぼすとキーが効かないように感じる)。待ちが
        IMAGE_WAIT_LIMIT 秒を超えたら、固まらないよう捨てるのをやめる。"""
        if not self.preview_on or self._image_wait_seq is None:
            return False
        if not event.isAutoRepeat() or event.key() not in PREVIEW_REPEAT_KEYS:
            return False
        if time.monotonic() - self._image_wait_since > IMAGE_WAIT_LIMIT:
            self._image_wait_seq = None
            return False
        return True

    def turn_image(self, op: str, shift: bool = False) -> None:
        """画像ビュアの R / L / H / V(Shift+R / Shift+L は回転固定)。表示だけを回し、
        ファイルは書き換えない。向きは EXIF の自動回転を当てた後の絵にかかる。"""
        self.image_turn.press(op, shift)
        widget = self.preview_widget
        if widget is None:
            return
        widget.set_turn(self.image_turn.turn, self.image_turn.suffix())
        if widget.last is not None:
            self._reload_if_turned(widget.last)

    def _reload_if_turned(self, result) -> None:
        """縮めて読んだ絵の縦横が、いまの向きと入れ替わっていれば読み直す。

        読み込みは「回した後に窓に収まる」大きさに縮めるので、90°回すと箱の縦横が
        入れ替わり、そのままでは小さく(粗く)出る。いま見ているファイルのときだけ。"""
        if not (result.get("image") is not None and result.get("scaled")):
            return
        if bool(result.get("turn_odd")) == core.turn_swaps_size(self.image_turn.turn):
            return
        entry = self.active.cursor_entry()
        if entry is None or result.get("path") != os.path.join(self.active.path, entry.name):
            return
        self._start_preview(force=True)

    def cmd_live_filter(self):
        self.active.open_live_filter()

    def cmd_flat_view(self):
        """Alt+B: フラット表示の入り切り。入ると、いまのフォルダより下のファイルを全部
        1つの一覧に並べる(名前は相対パス)。もう一度 Alt+B・BS・フォルダの移動で戻る。"""
        pane = self.active
        if not pane.path:
            return
        if pane.archive is not None:
            self.log("書庫内ではフラット表示できません")
            return
        if pane.flat or pane.flat_loading or pane.pick_loading:
            pane.load(pane.path, history=None)
            return
        pane.load_flat()

    def cmd_grep(self):
        """G: 文字列検索。いまのフォルダより下のファイルの中身から探し、ヒットした
        ファイルをフラット表示の形(相対パス)で並べる。書庫の中は探さない。"""
        pane = self.active
        if not pane.path:
            return
        if pane.archive is not None:
            self.log("文字列検索: 書庫内では使えません")
            return
        word = self.ask_text("文字列検索", "探す文字列（サブフォルダも含む・大文字小文字は区別しない）",
                             pane.grep_query or "")
        if word is None or not word.strip():
            return
        pane.load_grep(word.strip(), case_sensitive=False)

    def find_es(self):
        """es.exe を起こす引数の頭([exe, …])。見つからなければ None。
        場所は filer.tools の "es" → App Paths・PATH → 既定のインストール先の順。"""
        return filer_everything.find_es(self.menu_resolver(), self.es_environ,
                                        exists=self.menu_exists)

    def cmd_everything(self):
        """Shift+F: 検索のメニュー。N で名前で検索、E で Everything 検索、P で★写真抽出
        (頭の文字で選んで Enter。先頭の N が Enter の既定)。"""
        choice = self.choose_menu("検索", [
            ("N", "名前で検索", "name_search"),
            ("E", "Everything 検索", "everything_search"),
            ("P", "★写真抽出（配下の★1以上の写真）", "photo_pick"),
            ("Q", "キャンセル", None),
        ])
        if choice:
            self.run_command(choice)

    def cmd_photo_pick(self):
        """Shift+F → P: ★写真抽出。アクティブ窓のフォルダより下の、★1以上の写真をすべて
        集めて写真フォルダモードで並べる(フラット表示の形。名前は相対パス)。窓の下の★の範囲
        スライダーでさらに絞れる。抜けるのはフラット表示と同じ(Alt+B・BS・フォルダの移動)。"""
        pane = self.active
        if pane.stash:
            self.log("★写真抽出: 一時置き場では使えません（T で通常の表示へ）")
            return
        if not pane.path:
            return
        if pane.archive is not None:
            self.log("★写真抽出: 書庫内では使えません")
            return
        pane.load_pick()

    def cmd_everything_search(self):
        """Shift+F → E: Everything 検索。es.exe で名前を探し、結果をフラット表示の形で並べる
        (範囲は既定でアクティブ窓のフォルダ以下。入力窓で全体に切り替えられる)。"""
        pane = self.active
        if pane.stash:
            self.log("Everything検索: 一時置き場では使えません（T で通常の表示へ）")
            return
        if not pane.path:
            return
        if pane.archive is not None:
            self.log("Everything検索: 書庫内では使えません")
            return
        if self.find_es() is None:
            self.log(f"Everything検索: {filer_everything.NOT_FOUND_MESSAGE}")
            return
        answer = self.ask_everything(pane.es_query or "", self.es_scope_all)
        if answer is None:
            return
        query, scope_all = answer
        if not query.strip():
            return
        self.es_scope_all = bool(scope_all)
        pane.load_everything(query.strip(), self.es_scope_all)

    def cmd_name_search(self):
        """Shift+F → N: 名前で検索。配下を自前で歩いて名前で絞り、結果をフラット表示の
        形で並べる(範囲はアクティブ窓のフォルダ以下だけ)。"""
        pane = self.active
        if pane.stash:
            self.log("名前検索: 一時置き場では使えません（T で通常の表示へ）")
            return
        if not pane.path:
            return
        if pane.archive is not None:
            self.log("名前検索: 書庫内では使えません")
            return
        answer = self.ask_name_search(pane.ns_query or "", self.name_search_mode)
        if answer is None:
            return
        query, mode = answer
        if not query.strip():
            return
        if mode != self.name_search_mode:
            self.name_search_mode = mode
            save_values(self.app_settings, self.settings_path,
                        {"name_search_mode": mode})
        pane.load_name_search(query.strip(), mode)

    def cmd_mask_input(self):
        current = self.active.mask_text
        text = self.ask_text("マスク", "表示するファイル（*.txt;*.md / 語だけなら「含む」）",
                             "" if core.is_default_mask(current) else current)
        if text is not None:
            self.active.set_mask(text.strip() or core.DEFAULT_MASK)

    # --- 複写・移動・削除 ---
    def _hwnd(self) -> int:
        try:
            return int(self.winId())
        except Exception:  # noqa: BLE001
            return 0

    def _after_operation(self, label, result, sources, dest=None,
                         dest_pane=None, dest_focus=None) -> None:
        code, aborted = result
        names = f"{len(sources)}件"
        where = f" → {dest}" if dest else ""
        if aborted:
            self.log(f"{label}: 中断しました（{names}{where}）")
        elif code != 0:
            self.log(f"{label}: 失敗しました（コード 0x{code:X}、{names}{where}）")
        else:
            self.log(f"{label}: {names}{where}")
        for pane in (self.left, self.right):
            if (pane is dest_pane and dest_focus and code == 0 and not aborted):
                # あふｗと同じく、送り先の窓では送ったものの行にカーソルを置く
                # (後からフォーカスを移したとき、その行に居るように)。
                pane.reload(focus=dest_focus)
            else:
                pane.reload()

    def _refuse_flat(self, label: str) -> bool:
        """フラット表示中は、名前の付け替え・フォルダ作成を断る。名前が相対パス
        ("sub\\a.txt")なので、改名がフォルダをまたぐ移動になったり、どのフォルダに
        作るのかが曖昧になったりするため。"""
        if self.active.flat or self.active.flat_loading or self.active.pick_loading:
            self.log(f"{label}: フラット表示・検索結果では使えません（Alt+B で通常の表示へ）")
            return True
        return False

    def _refuse_stash(self, label: str) -> bool:
        """一時置き場の表示中は、名前の付け替え・フォルダ作成を断る(フラット
        表示と同じ理由: 名前がフルパスで、置き場所が1つに定まらないため)。"""
        if self.active.stash:
            self.log(f"{label}: 一時置き場では使えません（T で通常の表示へ）")
            return True
        return False

    def _refuse_archive(self, label: str, source: bool = True, dest_pane=None) -> bool:
        """書庫の中で書き込み系を頼まれたら断る(メッセージだけ出して True)。

        source … アクティブ窓が書庫の中なら断る(削除・改名・移動など、元を変える操作)
        dest_pane … 書き込み先の窓。そこが書庫の中なら断る(書庫へは書き込めない)"""
        if dest_pane is not None and dest_pane.archive is not None:
            self.log(f"{label}: {ARCHIVE_NO_WRITE}")
            return True
        if source and self.active.archive is not None:
            self.log(f"{label}: {ARCHIVE_READONLY}")
            return True
        return False

    def _transfer(self, move: bool) -> None:
        src = self.active
        dst = self.other
        label = "移動" if move else "複写"
        if dst.stash:
            # 反対窓が一時置き場なら、複写・移動のキーは「登録」として働く
            # (実体は動かさない。本人の要望: Shift+T より C/M の方が分かりやすい)
            self.cmd_stash_add()
            return
        if self._refuse_archive(label, source=move, dest_pane=dst):
            return
        targets = src.targets()
        if not targets:
            return
        if not dst.path:
            self.log(f"{label}: 反対窓が同じフォルダです")
            return
        # 左右が同じフォルダでも、複写なら同名の確認窓で別名にして複製できる(移動は意味が無い)
        if core.same_dir(src.path, dst.path) and (move or src.archive is not None):
            self.log(f"{label}: 反対窓が同じフォルダです")
            return
        if src.archive is not None:
            # 書庫の中から実フォルダへの複写は「展開」になる。
            self._extract_to_dir(targets, dst.path)
            return
        paths = src.target_paths()
        # 反対窓に同じ名前があれば、転送の前に「同名のファイルが存在しています」で決める
        section = _section(self.app_settings)
        try:
            tolerance = float(section.get("time_tolerance_sec", core.DEFAULT_TIME_TOLERANCE))
        except (TypeError, ValueError):
            tolerance = core.DEFAULT_TIME_TOLERANCE
        plan = filer_collision.plan_transfer(
            paths, dst.path,
            lambda info, suggestion: self.ask_collision(
                info, suggestion, os.path.dirname(info.dest) if info.where else dst.path),
            tolerance, merge_folders=sys.platform == "darwin", move=move)
        if plan.cancelled:
            self.log(f"{label}: 取り消しました")
            return
        if plan.skipped:
            self.log(f"{label}: 同名のため {plan.skipped}件は{label}しませんでした")
        if plan.plain:
            self._enqueue_transfer(move, plan.plain, src, dst)
        if plan.named:
            self._enqueue_named_transfer(move, plan.named, dst, overwrite=plan.overwrite,
                                         plan=plan if plan.merged else None)
        elif move and plan.merged:
            filer_collision.remove_emptied(plan.merged)     # 中が空のフォルダ同士だった
            src.reload()

    def ask_collision(self, info, suggestion, dest_dir):
        """同名の確認窓。(記号, 新しい名前, 残りも同じか) か、取り消しなら None。
        (テストではここを差し替える)"""
        dialog = filer_collision.CollisionDialog(self, info, suggestion, dest_dir)
        # Mac では、日本語入力がオンだと ↑↓ や F / N の1字が変換中の字に取られる。
        # この窓の間だけ英数にし、閉じたら戻す(ピッカーと同じ)。
        mac = sys.platform == "darwin"
        if mac:
            filer_shell.ime_off()
        try:
            accepted = dialog.exec() == QDialog.Accepted
        finally:
            if mac:
                filer_shell.ime_restore()
        if not accepted:
            return None
        return dialog.action, dialog.newname, dialog.apply_all

    def _copy_renamed(self, to_other: bool, rename: bool) -> None:
        """C の名前を変える複写4種(リネーム入力 / _cp 付与 × 反対窓 / ここ)。

        宛先の名前を先に全部決めてから、通常の複写と同じキューに
        (元パス, 先フルパス) の組で積む。実行はシェルの複数宛先コピー。"""
        src = self.active
        label = "複写"
        if self._refuse_archive(label, dest_pane=self.other if to_other else None):
            return
        if self._refuse_stash(label):
            return
        if to_other:
            dst = self.other
            if dst.stash:
                self.log(f"{label}: 反対窓が一時置き場のときは使えません")
                return
            if not dst.path:
                self.log(f"{label}: 反対窓にフォルダがありません")
                return
            # 左右が同じフォルダでも、名前が変わるので複写できる
            # (通常の反対窓コピーは同名になるため _transfer 側で断る)
            dest_dir, dst_pane = dst.path, dst
        else:
            dest_dir, dst_pane = src.path, src
        targets = src.targets()
        if not targets:
            return
        if rename and (src.flat or src.pick_root is not None):
            # 名前が相対パスになる表示では、付け替えた名前の置き場所が定まらない
            self.log(f"{label}: フラット表示・検索結果では使えません（Alt+B で通常の表示へ）")
            return
        pairs = []
        for entry in targets:
            leaf = os.path.basename(entry.name)
            if rename:
                new_leaf = self.ask_text(
                    label, f"コピー先の名前（{leaf}）", text=leaf,
                    select=core.rename_selection_length(leaf, entry.is_dir))
                if new_leaf is None:
                    break  # キャンセル: 残りは複写しない(決めた分は下で実行)
                new_leaf = new_leaf.strip()
                if not new_leaf or any(c in new_leaf for c in '\\/:*?"<>|'):
                    self.log(f"{label}: 名前が使えないため飛ばしました: {leaf}")
                    continue
                if new_leaf == leaf and core.same_dir(dest_dir, src.path):
                    self.log(f"{label}: 同じ名前のため飛ばしました: {leaf}")
                    continue
            elif entry.is_dir:
                new_leaf = leaf + "_cp"
            else:
                new_leaf = core.cp_name(leaf)
            pairs.append((os.path.join(src.path, entry.name),
                          os.path.join(dest_dir, os.path.dirname(entry.name),
                                       new_leaf)))
        if not pairs:
            return
        self._enqueue_named_copy(pairs, dst_pane)

    # --- ファイル転送のキュー ---
    # キューの管理だけ自前で、実行そのものは今までどおりシェルの転送
    # (SHFileOperation。進捗の窓・ごみ箱の「元に戻す」は Windows 標準のまま)。
    # 違うのは呼び出すスレッド: 裏のスレッドから呼ぶので、転送の間も窓は
    # 操作でき、次の転送を積んでおける(Double Commander の操作キューの考え方)。

    def _enqueue_transfer(self, move: bool, paths, src, dst) -> None:
        op = {"move": move, "label": "移動" if move else "複写",
              "paths": list(paths), "dest": dst.path, "dst_pane": dst,
              "from_stash": bool(src.stash),
              "focus": os.path.basename(paths[0]) if paths else None}
        self._op_queue.append(op)
        self._pump_op_queue()
        waiting = f"（待ち {len(self._op_queue)}件）" if self._op_queue else ""
        self.log(f"キューに追加: {op['label']} {len(paths)}件 → {dst.path}{waiting}")

    def _enqueue_named_transfer(self, move, pairs, dst_pane, overwrite=False,
                                plan=None) -> None:
        """同名の確認で決めた (元パス, 先フルパス) の組を、複写か移動でキューへ。
        overwrite のときは Windows の上書き確認を出さない(確認窓で決めたため)。"""
        label = "移動" if move else "複写"
        op = {"move": move, "label": label, "pairs": list(pairs),
              "paths": [s for s, _ in pairs],
              "dest": os.path.dirname(pairs[0][1]), "dst_pane": dst_pane,
              "from_stash": False, "overwrite": overwrite,
              "focus": os.path.basename(pairs[0][1])}
        if plan is not None:        # Mac のフォルダの統合: 行き先は中のファイルでなく元の窓で見る
            op.update(dest=dst_pane.path, focus=plan.focus,
                      emptied=plan.merged if move else [])
        self._op_queue.append(op)
        self._pump_op_queue()
        waiting = f"（待ち {len(self._op_queue)}件）" if self._op_queue else ""
        self.log(f"キューに追加: {label} {len(pairs)}件 → {op['dest']}{waiting}")

    def _enqueue_named_copy(self, pairs, dst_pane) -> None:
        """名前を変える複写をキューへ。(元パス, 先フルパス) の組で実行する。"""
        op = {"move": False, "label": "複写", "pairs": list(pairs),
              "paths": [s for s, _ in pairs],
              "dest": os.path.dirname(pairs[0][1]), "dst_pane": dst_pane,
              "from_stash": False,
              "focus": os.path.basename(pairs[0][1])}
        self._op_queue.append(op)
        self._pump_op_queue()
        waiting = f"（待ち {len(self._op_queue)}件）" if self._op_queue else ""
        self.log(f"キューに追加: 複写 {len(pairs)}件 → {op['dest']}{waiting}")

    def _pump_op_queue(self) -> None:
        if self._op_running is not None or not self._op_queue:
            self._refresh_op_status()
            return
        op = self._op_queue.pop(0)
        self._op_running = op
        self._refresh_op_status()
        func = filer_shell.move_files if op["move"] else filer_shell.copy_files
        hwnd, flags = self._hwnd(), self.extra_op_flags

        def worker():
            # シェルのファイル操作は、呼び出しスレッドで COM(STA)が
            # 初期化されている前提。UI スレッド以外から呼ぶので、ここで
            # 初期化して対で戻す(ごみ箱やコピーフック等のシェル拡張が
            # 絡むときに効く)。
            com_ready = _thread_com_init()
            try:
                if op.get("pairs"):
                    named = (filer_shell.move_files_named if op["move"]
                             else filer_shell.copy_files_named)
                    result = named(
                        [s for s, _ in op["pairs"]],
                        [d for _, d in op["pairs"]], hwnd,
                        flags | (filer_shell.FOF_NOCONFIRMATION if op.get("overwrite") else 0))
                    filer_collision.remove_emptied(op.get("emptied") or [])
                else:
                    result = func(op["paths"], op["dest"], hwnd, flags)
            except Exception:  # noqa: BLE001  結果として戻し、窓は落とさない
                _log_exception("transfer worker")
                result = (0x80004005, False)  # E_FAIL として失敗の形に寄せる
            finally:
                if com_ready:
                    _thread_com_uninit()
            self.bridge.op_done.emit((op, result))

        threading.Thread(target=worker, daemon=True, name="filer-transfer").start()

    def _on_op_done(self, payload) -> None:
        op, result = payload
        self._op_running = None
        try:
            if op["move"] and op["from_stash"] and result == (0, False):
                # 置き場から移動し終えたものは、登録からも外す(実体が移ったため)
                self.remove_stash_paths(op["paths"])
            self._after_operation(op["label"], result, op["paths"], op["dest"],
                                  dest_pane=op["dst_pane"], dest_focus=op["focus"])
        finally:
            self._pump_op_queue()

    def _refresh_op_status(self) -> None:
        """キューの状態をステータスバー左端に出す(終われば Ready. に戻す)。"""
        try:
            if self._op_running is not None:
                text = (f"{self._op_running['label']}中"
                        f" {len(self._op_running['paths'])}件")
                if self._op_queue:
                    text += (f"（キュー待ち {len(self._op_queue)}件"
                             "・Shift+Q で待ちを取り消し）")
                self.set_status_state(text)
            elif self._op_queue:
                self.set_status_state(f"キュー待ち {len(self._op_queue)}件")
            else:
                self.set_status_state("Ready.")
        except Exception:  # noqa: BLE001  ステータス表示で窓を落とさない
            pass

    def cmd_queue_clear(self):
        """Shift+Q: 待ち行列を取り消す。実行中の転送はシェルの窓で止める。"""
        count = len(self._op_queue)
        if not count:
            self.log("キュー: 待ちはありません")
            return
        self._op_queue.clear()
        self.log(f"キュー: 待ち {count}件を取り消しました")
        self._refresh_op_status()

    def cmd_copy_direct(self):
        self._transfer(move=False)

    def cmd_move_direct(self):
        self._transfer(move=True)

    def cmd_copy_menu(self):
        if not self.active.targets():
            return
        items = [
            ("O", "反対窓にコピー", "copy"),
            ("R", "反対窓にリネームしてコピー", "rename_other"),
            ("B", "反対窓にコピー（_cpを付与）", "suffix_other"),
            ("T", "ここにリネームしてコピー", "rename_here"),
            ("D", "ここにコピー（_cpを付与）", "suffix_here"),
            ("P", "フルパスをクリップボードへ（改行区切り）", "path"),
            ("N", "ファイル名のみクリップボードへ", "name"),
            ("H", "ハッシュ(SHA-256)をクリップボードへ", "hash"),
            ("I", "フォルダ構成をコピー", "tree"),
        ]
        if self.phone_enabled:
            # 環境1のときだけ出す(無効な PC では項目自体を見せない)
            items.append(("S", "スマホへ送る（QR）", "phone"))
            items.append(("M", "みてねへ送る（QR・★5とみてね済を付ける）", "mitene"))
        if self._web_link_menu_ok():
            items.append(("W", "Web リンクをコピー（SharePoint 等）", "weblink"))
        items.append(("Q", "キャンセル", None))
        choice = self.choose_menu("複写", items)
        if choice == "copy":
            self._transfer(move=False)
        elif choice == "rename_other":
            self._copy_renamed(to_other=True, rename=True)
        elif choice == "suffix_other":
            self._copy_renamed(to_other=True, rename=False)
        elif choice == "rename_here":
            self._copy_renamed(to_other=False, rename=True)
        elif choice == "suffix_here":
            self._copy_renamed(to_other=False, rename=False)
        elif choice == "phone":
            self.cmd_phone_send()
        elif choice == "mitene":
            self.cmd_mitene_send()
        elif choice == "weblink":
            self._copy_web_links()
        elif choice == "name":
            paths = self.active.target_paths()
            QGuiApplication.clipboard().setText(core.clip_text(paths, names_only=True))
            self.log(f"クリップボード: {len(paths)}件の名前")
        elif choice == "path":
            self._copy_paths()
        elif choice == "hash":
            self._copy_hash()
        elif choice == "tree":
            self._copy_tree()

    def _web_link_menu_ok(self) -> bool:
        """C メニューに「Web リンクをコピー」を出すか。対象がすべて設定済みの
        同期フォルダ(filer.web_link_bases)の中にあるときだけ(Box と同じ出し方)。"""
        try:
            if self.active.archive is not None or not self.web_link_bases:
                return False
            return all(filer_weblinks.web_link_for(p, self.web_link_bases)
                       for p in self.active.target_paths())
        except Exception:  # noqa: BLE001  メニューが開けなくなるのが最悪
            return False

    def _copy_web_links(self):
        """C→W: 対象の Web リンク(SharePoint 等)をクリップボードへ入れる。
        Teams / Slack へは貼るだけで共有できる。"""
        links = []
        for path in self.active.target_paths():
            found = filer_weblinks.web_link_for(path, self.web_link_bases)
            if found:
                links.append(found)
        if not links:
            self.log("Web リンク: 対象が同期フォルダの外でした")
            return
        QGuiApplication.clipboard().setText(
            "\n".join(url for _name, url in links))
        self.log(f"クリップボード: Web リンク {len(links)}件（{links[0][0]}）")

    def _box_menu_ok(self) -> bool:
        """C→P で Box の共有用テキストの選択肢を出すか。対象がすべて Box Drive の中にあり、
        Box Drive の記録(sync.db)があるときだけ。ほかの PC・ほかの場所では聞かずに即フルパス。"""
        try:
            if self.active.archive is not None:
                return False
            return filer_box.all_inside(self.active.target_paths()) and filer_box.available()
        except Exception:  # noqa: BLE001  メニューが開けなくなるのが最悪
            return False

    def _box_share_data(self):
        """対象の Box 共有用テキストの材料を解決して返す。C→P の窓を開く前に
        1回だけ呼ぶ(プレビューと確定で同じ材料を使うため)。

        {text, count, blocks, problems} を返す。text は作れた共有用テキスト
        (1件も作れなければ None)、blocks は塊ごとの [(見出し, URL)]、problems は
        リンクを作れなかった対象の表示文(プレビューの注記用)。記録そのものが
        読めないときは None。問題のログ出力はここで済ませる。

        URL は常に https://app.box.com/folder/<ID> の形(フォルダのメンバーとして
        招待された人が開ける)。共有リンクは作らない・取らない。同じ名前の記録が
        複数あって決められないものはリンクを作らない。"""
        paths = self.active.target_paths()
        cache_dir = os.path.join(filer_archive.TEMP_ROOT, "box_db")
        try:
            ambiguous, mismatched = [], []
            items, missing = filer_box.resolve_many(paths, cache_dir, ambiguous, mismatched)
        except filer_box.BoxDbError:
            self.log("Box: Box Drive の記録が読めません")
            return None
        problems = []
        for name in missing:
            self.log(f"Box: 同期の記録に見つかりません: {name}（アップロード前かも）")
            problems.append(f"{name}：同期の記録に見つかりません")
        for name in ambiguous:
            self.log(f"Box: 同じ名前の記録が複数あるため特定できません: {name}（リンクは作りません）")
            problems.append(f"{name}：同じ名前の記録が複数あるため特定できません")
        for name in mismatched:
            self.log(f"Box: Box 側の記録と一致しないため、リンクを作りません: {name}")
            problems.append(f"{name}：Box 側の記録と一致しません")
        if not items:
            return {"text": None, "count": 0, "blocks": [], "problems": problems}
        return {"text": filer_box.build_share_text(items), "count": len(items),
                "blocks": filer_box.share_blocks(items), "problems": problems}

    def _box_share_text(self):
        """_box_share_data を (テキスト, 件数, 塊) の形で返す。作れなければ None。"""
        data = self._box_share_data()
        if data is None or data["text"] is None:
            return None
        return (data["text"], data["count"], data["blocks"])

    def open_url(self, url):
        """URL を既定のブラウザで開く(テストではここを差し替える)。"""
        return QDesktopServices.openUrl(QUrl(url))

    def _copy_paths(self):
        """C→P: フルパスをクリップボードへ入れる。対象がすべて Box の中で共有用テキストも
        作れるなら(条件は _box_menu_ok と同じ)、プレビュー付きの窓で何をコピーするか聞く
        (フルパス/共有用テキスト/両方)。Box の解決は窓を開く前に1回だけ行い、
        プレビューと確定で同じ材料を使う。"""
        paths = self.active.target_paths()
        full = core.clip_text(paths)
        clip = QGuiApplication.clipboard()
        if not self._box_menu_ok():
            clip.setText(full)
            self.log(f"クリップボード: フルパス {len(paths)}件")
            return
        data = self._box_share_data()
        if data is None:
            data = {"text": None, "count": 0, "blocks": [],
                    "problems": ["Box Drive の記録が読めません"]}
        kind = self.ask_copy_kind(len(paths), full, data)
        if kind is None:
            return
        if kind == "path":
            clip.setText(full)
            self.log(f"クリップボード: フルパス {len(paths)}件")
        elif kind == "box":
            if data["text"] is None:
                return
            clip.setText(data["text"])
            self.log(f"クリップボード: Box の共有用テキスト {data['count']}件")
        else:  # both: 共有分が取れなかったときはフルパスだけ入れる
            if data["text"] is None:
                clip.setText(full)
                self.log(f"クリップボード: フルパス {len(paths)}件（共有用テキストは含めず）")
            else:
                clip.setText(full + "\r\n\r\n" + data["text"])
                self.log(f"クリップボード: フルパス {len(paths)}件＋"
                         f"Box の共有用テキスト {data['count']}件")

    @staticmethod
    def _box_link_tip(shown, url):
        """プレビューのフォルダ URL にホバーしたときのポップアップ文。
        リンク先フォルダの素性(名前・パス・ID)だけを出す。"""
        name = shown.rstrip("/").rsplit("/", 1)[-1] if shown else ""
        folder_id = url.rstrip("/").rsplit("/", 1)[-1] if url else ""
        return (f"{name}（フォルダ）\nパス：{shown}\nフォルダ ID：{folder_id}\n"
                "クリックでブラウザで開きます")

    @staticmethod
    def _copy_preview_html(full_text, data):
        """プレビュー全体の HTML。フルパス → 空行 → 共有用テキスト(作れたとき)を
        1つの <pre> に入れ、共有用テキストのフォルダ URL だけをリンクにする。
        選択に応じた強調は、文書を作ったあと文字の範囲への書式付けで切り替える
        (中身は作り替えない)。"""
        import html as _html
        body = _html.escape(full_text.replace("\r\n", "\n"))
        share = data["text"]
        if share is not None:
            linked = _html.escape(share.replace("\r\n", "\n"))
            for _shown, url in data["blocks"]:
                esc = _html.escape(url)
                linked = linked.replace(esc, f'<a href="{esc}">{esc}</a>')
            body += "\n\n" + linked
        return f"<pre>{body}</pre>"

    @staticmethod
    def _copy_preview_note(kind, data):
        """プレビューの下に出す注記(コピーされる文字列には含めない)。"""
        if kind == "path":
            return ""
        lines = []
        if data["text"] is None and kind == "both":
            lines.append("共有用テキストは作れなかったため、フルパスだけをコピーします。")
        if data["problems"]:
            lines.append("リンクを作れなかったもの：")
            lines += [f"・{p}" for p in data["problems"]]
        return "\n".join(lines)

    def ask_copy_kind(self, count, full_text, data):
        """C→P で Box の共有用テキストも作れるとき、プレビューを見せて何をコピーするか聞く。
        "path" / "box" / "both" / None(キャンセル)を返す。(テストではここを差し替える)

        プレビューには最初から両方のテキスト(フルパス → 空行 → 共有用テキスト)が
        入っていて、選択(P / B / A のキー・←→・↑↓・ボタンのクリック)では中身を
        作り替えず、コピーされる部分を強調し、されない部分をグレーにするだけ。
        Enter か「コピー」で確定する。既定はフルパス。
        プレビューのフォルダ URL はリンクで、ホバーでリンク先フォルダの情報を出し、
        クリックでブラウザで開く(窓は閉じない)。共有用テキストが作れなかったときは
        「Box の共有用テキスト」を選んでも確定できない。"""
        dialog = QDialog(self)
        dialog.setWindowTitle("何をコピーしますか？")
        layout = QVBoxLayout(dialog)
        layout.addWidget(QLabel(f"Box の共有用テキストも作れます（{count}件）"))
        state = {"kind": "path"}
        buttons = {}
        row = QHBoxLayout()
        for kind, label, name in (
                ("path", "P フルパス", "copyKindPath"),
                ("box", "B Box の共有用テキスト", "copyKindBox"),
                ("both", "A 両方", "copyKindBoth")):
            button = QPushButton(label)
            button.setObjectName(name)
            button.setCheckable(True)
            button.setAutoDefault(False)
            button.clicked.connect(lambda _checked=False, k=kind: select(k))
            row.addWidget(button)
            buttons[kind] = button
        row.addStretch(1)
        layout.addLayout(row)
        preview = _LinkPreview(dialog)
        preview.setObjectName("copyKindPreview")
        preview.setMinimumHeight(150)
        preview.setHtml(self._copy_preview_html(full_text, data))
        tips = {url: self._box_link_tip(shown, url) for shown, url in data["blocks"]}
        preview.tip_for = tips.get

        def open_link(qurl):
            try:
                self.open_url(qurl.toString())
            except Exception:  # noqa: BLE001  スロットから例外を投げ切らない
                self.log(f"エラー: {_log_exception('boxOpen')}")

        preview.anchorClicked.connect(open_link)
        layout.addWidget(preview)
        hint = QLabel("グレー表示の部分はコピーされません")
        hint.setObjectName("copyKindHint")
        layout.addWidget(hint)
        note = QLabel(dialog)
        note.setObjectName("copyKindNote")
        note.setWordWrap(True)
        layout.addWidget(note)
        bottom = QHBoxLayout()
        bottom.addStretch(1)
        ok = QPushButton("コピー")
        ok.setObjectName("copyKindOk")
        ok.setDefault(True)
        bottom.addWidget(ok)
        cancel = QPushButton("キャンセル")
        cancel.setObjectName("copyKindCancel")
        cancel.setAutoDefault(False)
        bottom.addWidget(cancel)
        layout.addLayout(bottom)

        # 強調の切り替え: 文書は作り替えず、2つの範囲の文字書式だけを差し替える
        doc = preview.document()
        plain = doc.toPlainText()
        full_plain = full_text.replace("\r\n", "\n")
        ranges = {"path": (0, len(full_plain)), "box": None}
        if data["text"] is not None:
            start = plain.find(data["text"].replace("\r\n", "\n").split("\n", 1)[0],
                               len(full_plain))
            if start >= 0:
                ranges["box"] = (start, len(plain))
        active_fmt = QTextCharFormat()
        active_fmt.setForeground(preview.palette().color(QPalette.ColorRole.Text))
        active_fmt.setBackground(QColor("#dcebfb"))
        dim_fmt = QTextCharFormat()
        dim_fmt.setForeground(QColor("#8f8f8f"))
        dim_fmt.setBackground(QBrush(Qt.BrushStyle.NoBrush))

        def emphasize(kind):
            for key, rng in ranges.items():
                if rng is None:
                    continue
                cursor = QTextCursor(doc)
                cursor.setPosition(rng[0])
                cursor.setPosition(rng[1], QTextCursor.MoveMode.KeepAnchor)
                on = kind == "both" or kind == key
                cursor.mergeCharFormat(active_fmt if on else dim_fmt)

        def select(kind):
            state["kind"] = kind
            for k, b in buttons.items():
                b.setChecked(k == kind)
            emphasize(kind)
            note.setText(self._copy_preview_note(kind, data))
            ok.setEnabled(kind != "box" or data["text"] is not None)

        def confirm():
            if state["kind"] == "box" and data["text"] is None:
                return
            dialog.accept()

        ok.clicked.connect(confirm)
        cancel.clicked.connect(dialog.reject)
        order = ["path", "box", "both"]

        def cycle(delta):
            select(order[(order.index(state["kind"]) + delta) % len(order)])

        for key, kind in (("P", "path"), ("B", "box"), ("A", "both")):
            shortcut = QShortcut(QKeySequence(key), dialog)
            shortcut.activated.connect(lambda k=kind: select(k))
        for seq, delta in (("Up", -1), ("Down", 1), ("Left", -1), ("Right", 1)):
            move = QShortcut(QKeySequence(seq), dialog)
            move.activated.connect(lambda d=delta: cycle(d))
        for seq in ("Return", "Enter"):
            enter = QShortcut(QKeySequence(seq), dialog)
            enter.activated.connect(confirm)
        select("path")
        buttons["path"].setFocus()
        dialog.resize(560, 430)
        if self.exec_dialog(dialog) != QDialog.Accepted:
            return None
        return state["kind"]

    def cmd_phone_send(self):
        """C→S(環境1のときだけ): 対象ファイルをスマホへ QR で渡す。

        ダイアログを開いている間だけ filer_phone の小さなサーバが動き、
        閉じれば URL は無効になる。フォルダと書庫の中身は渡せない。"""
        pane = self.active
        if pane.archive is not None:
            self.log("スマホへ送る: 書庫の中では使えません")
            return
        targets = pane.targets()
        if not targets:
            return
        paths = [p for p in pane.target_paths()
                 if os.path.isfile(p)]
        if not paths:
            self.log("スマホへ送る: ファイルが選ばれていません（フォルダは送れません）")
            return
        try:
            downloads = filer_phone.show_share_dialog(self, paths)
        except ImportError:
            self.log("スマホへ送る: QR の生成に segno が必要です"
                     "（setup.py を実行すると入ります）")
            return
        self.log(f"スマホへ送る: 終わりました（{downloads}件ダウンロード）")

    def cmd_mitene_send(self):
        """C→M(環境1のときだけ): 写真をスマホへ渡し、終わったら★5と「みてね済」を付ける。

        補正のある写真は、当てた JPEG を作って渡す。印は「印を付けて閉じる」を押したときだけ、
        サーバを止めてから書く(配っている最中のファイルを書き換えない)。"""
        pane = self.active
        if pane.archive is not None:
            self.log("みてねへ送る: 書庫の中では使えません")
            return
        paths = [p for p in (pane.entry_path(e) for e in pane.targets())
                 if os.path.isfile(p)]
        if not paths:
            self.log("みてねへ送る: 写真が選ばれていません（フォルダは送れません）")
            return
        import filer_mitene  # 使うときに読む

        self._reload_photo_config()
        can_write = (self._photo_session is not None
                     or bool(photo_config.find_exiftool(self.photo_config)))
        try:
            dialog = filer_mitene.MiteneDialog(self, paths, self.photo_config,
                                               can_write=can_write)
        except ImportError:
            self.log("みてねへ送る: QR の生成に segno が必要です"
                     "（setup.py を実行すると入ります）")
            return
        try:
            accepted = self.exec_dialog(dialog) == QDialog.Accepted
        finally:
            dialog.stop()
        received, total = dialog.progress()
        writes = dialog.writes() if accepted else []
        dialog.deleteLater()
        self.log(f"みてねへ送る: 終わりました（受け取り {received}/{total}件"
                 + ("" if writes else "、印は付けていません") + "）")
        for op, targets in writes:
            self.photo_write(targets, op, self._photo_metas_for(targets))

    def _copy_hash(self):
        """C→H: 対象ファイルの SHA-256 を計算してクリップボードへ入れる。

        大きいファイルでも画面が固まらないよう計算は裏のスレッドで行い、
        終わったら _on_hashed が受け取ってクリップボードへ入れる。"""
        pane = self.active
        if pane.archive is not None:
            self.log("ハッシュ: 書庫の中では使えません")
            return
        files = [e for e in pane.targets() if not e.is_dir]
        if not files:
            self.log("ハッシュ: ファイルが選ばれていません(フォルダは計算しません)")
            return
        if self._hash_busy:
            self.log("ハッシュ: 計算中です。終わってからもう一度どうぞ")
            return
        items = [(os.path.join(pane.path, e.name), e.name) for e in files]
        self._hash_busy = True
        self.log(f"ハッシュ計算中: {len(items)}件")

        def worker():
            results = []
            for path, name in items:
                try:
                    results.append((name, core.sha256_of_file(path), ""))
                except OSError as e:
                    results.append((name, None, str(e)))
            self.bridge.hashed.emit(results)

        threading.Thread(target=worker, daemon=True, name="filer-hash").start()

    def _on_hashed(self, results) -> None:
        self._hash_busy = False
        done = [(name, digest) for name, digest, _err in results if digest]
        for name, digest, err in results:
            if digest:
                self.log(f"SHA-256 {name}: {digest}")
            else:
                self.log(f"ハッシュ: 計算できません: {name}  ({err})")
        if done:
            QGuiApplication.clipboard().setText(core.hash_clip_text(done))
            self.log(f"クリップボード: {len(done)}件のハッシュ")

    def tree_root(self):
        """C→I で書き出すフォルダ。カーソルがフォルダならそのフォルダ、ファイル(や ..)なら
        アクティブ窓のフォルダ。書庫の中では None。"""
        pane = self.active
        if pane.archive is not None:
            return None
        entry = pane.cursor_entry()
        if entry is not None and entry.is_dir and not entry.is_parent:
            return os.path.join(pane.path, entry.name)
        if pane.path:
            return pane.path
        # 一時置き場(パスが無い)でファイルの上なら、そのファイルの置き場所
        return os.path.dirname(entry.name) if entry is not None else None

    def _copy_tree(self):
        """C→I: フォルダ構成を罫線のツリーにしてクリップボードへ。走査は裏のスレッドで
        (ネットワーク上の大きなフォルダでも窓を固めない)。"""
        if self.active.archive is not None:
            self.log("フォルダ構成: 書庫の中では使えません")
            return
        root = self.tree_root()
        if not root:
            return
        if self._tree_busy:
            self.log("フォルダ構成: 作成中です。終わってからもう一度どうぞ")
            return
        self._tree_busy = True
        show_hidden, show_system = self.show_hidden, self.show_system
        depth, max_lines = self.tree_depth, self.tree_lines
        bridge = self.bridge

        def worker():
            try:
                lines, _cut = core.folder_tree(root, show_hidden, show_system, depth, max_lines)
                payload = (root, lines, "")
            except Exception as e:  # noqa: BLE001  結果として返し、窓は落とさない
                payload = (root, None, f"{type(e).__name__}: {e}")
            try:
                bridge.tree_built.emit(payload)
            except RuntimeError:
                pass

        threading.Thread(target=worker, daemon=True, name="filer-tree").start()

    def _on_tree_built(self, payload) -> None:
        try:
            self._tree_busy = False
            root, lines, error = payload
            if lines is None:
                self.log(f"フォルダ構成: 読めません: {root}  ({error})")
                return
            QGuiApplication.clipboard().setText("\r\n".join(lines))
            more = "（一部省略）" if lines and lines[-1].startswith(core.TREE_MORE) else ""
            self.log(f"クリップボード: フォルダ構成 {len(lines)}行{more}  {root}")
        except Exception:  # noqa: BLE001
            self.log(f"エラー: {_log_exception('tree')}")

    # --- 合計ファイルサイズ(I = 占有合計 / Shift+I = 単純合計。あふｗ標準のキー) ---
    def cmd_size_total(self):
        """I: 占有合計ファイルサイズ表示(サイズをクラスタの倍数に切り上げて足す)。"""
        self.start_size_total(allocated=True)

    def cmd_size_total_simple(self):
        """Shift+I: 単純合計ファイルサイズ表示(サイズをそのまま足す)。"""
        self.start_size_total(allocated=False)

    def size_total_targets(self):
        """(フルパスの一覧, 中身だけ数えるか, 見出しに添える名前)。対象が無ければ None。

        マークがあればマークしたもの全部、無ければカーソル行。カーソルが ".." なら
        いまのフォルダ全体(フォルダ自身は数えず中身だけ)。"""
        pane = self.active
        entries = pane.targets()
        if entries:
            if pane.marks:
                label = f"マーク {len(entries)}件"
            else:
                label = os.path.basename(entries[0].name.rstrip("\\/")) or entries[0].name
            return [pane.entry_path(e) for e in entries], False, label
        entry = pane.cursor_entry()
        if not pane.marks and entry is not None and entry.is_parent and pane.path:
            return [pane.path], True, f"{pane.path} 全体"
        return None

    def start_size_total(self, allocated: bool) -> None:
        """対象のファイル数・フォルダ数・合計バイト数を裏のスレッドで数え、メッセージ窓に出す。
        数えている間はステータスバーに件数を出し、Esc で止められる。"""
        kind = "占有合計" if allocated else "単純合計"
        if self._size_job is not None:
            self.log(f"{kind}: 数えている途中です（Esc で中止）")
            return
        pane = self.active
        if pane.archive is not None:
            self._size_total_archive(allocated)
            return
        picked = self.size_total_targets()
        if picked is None:
            return
        paths, contents_only, label = picked
        self._size_seq += 1
        job = self._size_seq
        cancel = threading.Event()
        self._size_job = (job, cancel, allocated, label)
        self.set_status_state("数えています… 0 件")
        bridge = self.bridge
        emit = self.safe_emit
        cluster_of = self._cluster_of

        def progress(count):
            if not emit(bridge.size_progress, (job, count)):
                cancel.set()        # 窓を閉じ始めた。数えるのをやめる

        def worker():
            try:
                tally = core.tally_sizes(paths, cluster_of, cancel, progress,
                                         count_roots=not contents_only)
                payload = (job, tally, "")
            except Exception as e:  # noqa: BLE001  何が来ても結果として返す
                payload = (job, None, f"{type(e).__name__}: {e}")
            emit(bridge.size_done, payload)

        self.spawn_tracked(worker, "filer-size-total")

    def _cluster_of(self, path: str):
        """path のドライブのクラスタの大きさ(読み取りスレッドから呼ぶ。ドライブごとに覚える)。"""
        root = core.drive_root(path)
        if root is None:
            return None
        key = os.path.normcase(root)
        if key not in self._cluster_cache:
            try:
                self._cluster_cache[key] = filer_shell.cluster_size(root)
            except OSError:
                self._cluster_cache[key] = None
        return self._cluster_cache[key]

    def _size_total_archive(self, allocated: bool) -> None:
        """書庫の中: 中の項目の(展開したときの)サイズを足す。目録は読み込み済みなのでその場で。"""
        kind = "占有合計" if allocated else "単純合計"
        pane = self.active
        archive, inner = pane.archive
        entries = pane.targets()
        entry = pane.cursor_entry()
        if entries:
            names = [e.name for e in entries]
            label = f"マーク {len(entries)}件" if pane.marks else entries[0].name
        elif not pane.marks and entry is not None and entry.is_parent:
            names = None
            label = f"{filer_archive.display_path(archive, inner)} 全体"
        else:
            return
        try:
            tally = core.tally_archive(filer_archive.get_index(archive), inner, names)
        except Exception as e:  # noqa: BLE001  壊れた書庫など
            self.log(f"{kind}: 書庫を読めません  ({type(e).__name__}: {e})")
            return
        self.log(core.size_total_text(tally, allocated, label) + "　※書庫の中は展開後のサイズ")

    def cancel_size_total(self) -> None:
        """Esc: 数えるのを止める。結果を待たずにすぐ知らせる(遅いネットワークでも待たせない)。"""
        if self._size_job is None:
            return
        _job, cancel, allocated, _label = self._size_job
        cancel.set()
        self._size_job = None
        self.set_status_state("Ready.")
        self.log(f"{'占有合計' if allocated else '単純合計'}: 中止しました")

    def _on_size_progress(self, payload) -> None:
        try:
            job, count = payload
            if self._size_job is not None and self._size_job[0] == job:
                self.set_status_state(f"数えています… {count:,} 件")
        except Exception:  # noqa: BLE001
            _log_exception("sizeProgress")

    def _on_size_done(self, payload) -> None:
        try:
            job, tally, error = payload
            if self._size_job is None or self._size_job[0] != job:
                return      # 中止した後に届いたもの
            _job, _cancel, allocated, label = self._size_job
            self._size_job = None
            self.set_status_state("Ready.")
            kind = "占有合計" if allocated else "単純合計"
            if tally is None:
                self.log(f"{kind}: 数えられませんでした  ({error})")
                return
            if tally.cancelled:
                self.log(f"{kind}: 中止しました")
                return
            self.log(core.size_total_text(tally, allocated, label))
            if tally.unreadable:
                self.log(f"　読めなかったフォルダ {tally.unreadable:,} 件（その中は数えていません）")
        except Exception:  # noqa: BLE001
            self.log(f"エラー: {_log_exception('sizeTotal')}")

    # --- ワークスペース(Alt+J。左右のパスの組) ---
    def _workspace_side_path(self, pane):
        """保存に使う窓のパス。一時置き場なら開く前にいたフォルダ。"""
        if pane.stash:
            return pane.stash_from
        return pane.path

    def cmd_workspace(self):
        """Alt+J: 左右の窓のパスを名前付きで保存・呼び出し・削除する小さなメニュー。
        先頭は「今の左右を保存…」、続いて保存済みの一覧。Enter で左右を一度に移し、
        Del で削除(確認あり)。保存先は %LOCALAPPDATA%\\traytools(PC ごとの個人データ)。"""
        while True:
            saved = core.load_workspaces()
            keys = "123456789ABCDEFGHIJKLMNOPRTUVWXYZ"   # S(保存)と Q(キャンセル)は除く
            items = [("S", "今の左右を保存…", ("save", None)), None]
            for index, ws in enumerate(saved):
                key = keys[index] if index < len(keys) else "-"
                items.append((key, f"{ws['name']}    {ws['left']} → {ws['right']}",
                              ("open", ws)))
            if not saved:
                items.append(("-", "（保存したワークスペースはまだありません）", None))
            items.append(None)
            items.append(("Q", "キャンセル", None))
            kind, value = self.choose_menu_deletable("ワークスペース（Del で削除）", items)
            if kind == "delete" and (value is None or value[0] != "open"):
                continue   # 保存・キャンセルの行の Del は何もしない(メニューはそのまま)
            if value is None:
                return
            action, ws = value
            if kind == "delete":
                if self.confirm("ワークスペース", f"「{ws['name']}」を削除しますか？\n"
                                f"（{ws['left']} → {ws['right']}）", default_yes=False):
                    try:
                        core.save_workspaces(core.workspace_remove(saved, ws["name"]))
                        self.log(f"ワークスペース: 削除しました（{ws['name']}）")
                    except OSError as e:
                        self.log(f"ワークスペース: 保存できません  ({e})")
                        return
                continue   # 一覧を出し直す(続けて消せるように)
            if action == "save":
                self._save_workspace(saved)
            elif action == "open":
                self.open_workspace(ws)
            return

    def _save_workspace(self, saved) -> None:
        left = self._workspace_side_path(self.left)
        right = self._workspace_side_path(self.right)
        if not left or not right:
            self.log("ワークスペース: 左右のどちらかのパスが決まっていません")
            return
        default = " / ".join(os.path.basename(core.normalize_dir(p).rstrip("\\/")) or p
                             for p in (left, right))
        name = self.ask_text("ワークスペースを保存", f"名前（{left} → {right}）", default)
        if name is None or not name.strip():
            return
        name = name.strip()
        index = core.workspace_find(saved, name)
        if index is not None and not self.confirm(
                "ワークスペース", f"「{saved[index]['name']}」を上書きしますか？",
                default_yes=False):
            return
        try:
            core.save_workspaces(core.workspace_put(saved, name, left, right))
        except OSError as e:
            self.log(f"ワークスペース: 保存できません  ({e})")
            return
        self.log(f"ワークスペース: 保存しました（{name}: {left} → {right}）")

    def open_workspace(self, ws) -> None:
        """左右を一度に移す。開けない側(消えた・繋がらない)はその側だけ移さず知らせる。
        読み取りは窓ごとの別スレッド(load)なので、ネットワークのパスでも固まらない。"""
        self.log(f"ワークスペース: {ws['name']}")
        for pane, key, label in ((self.left, "left", "左"), (self.right, "right", "右")):
            path = ws.get(key)
            if not path:
                continue

            def failed(path=path, label=label):
                self.log(f"ワークスペース: {label}は移動しません（開けません: {path}）")

            pane.load(path, on_fail=failed)

    def cmd_move_menu(self):
        if self._refuse_archive("移動", dest_pane=self.other):
            return
        if not self.active.targets():
            return
        choice = self.choose_menu("移動", [
            ("O", "反対窓に移動", "move"),
            ("Q", "キャンセル", None),
        ])
        if choice == "move":
            self._transfer(move=True)

    def _delete(self, permanent: bool) -> None:
        if self._refuse_archive("削除"):
            return
        pane = self.active
        targets = pane.targets()
        if not targets:
            return
        shown = "\n".join(e.name + ("\\" if e.is_dir else "") for e in targets[:8])
        if len(targets) > 8:
            shown += f"\n…ほか {len(targets) - 8}件"
        if permanent:
            question = f"{len(targets)}件を完全に削除します（ごみ箱に入りません）。よろしいですか？"
        else:
            question = f"{len(targets)}件をごみ箱へ送ります。よろしいですか？"
        # 完全削除も既定のボタンは「はい」(2026-10-27 ユーザー要望。Shift+D は
        # 意図が明確な操作なので、Enter でそのまま実行できるようにする)。
        if not self.confirm("削除", f"{question}\n\n{shown}", default_yes=True):
            return
        paths = [os.path.join(pane.path, e.name) for e in targets]
        result = filer_shell.delete_files(paths, self._hwnd(), permanent=permanent,
                                          extra_flags=self.extra_op_flags)
        self._after_operation("完全削除" if permanent else "削除(ごみ箱)", result, paths)

    def cmd_delete(self):
        if self.active.stash:
            self._stash_remove_selected()
            return
        self._delete(permanent=False)

    def cmd_delete_permanent(self):
        if self.active.stash:
            # 置き場では完全削除も「登録を外す」だけにする(実ファイルは消さない)
            self._stash_remove_selected()
            return
        self._delete(permanent=True)

    # --- 作成・改名 ---
    def cmd_mkdir(self):
        pane = self.active
        if self._refuse_stash("フォルダ作成"):
            return
        if not pane.path or self._refuse_archive("フォルダ作成") or self._refuse_flat("フォルダ作成"):
            return
        # 日時プレフィックスを選択状態で入れて開く。そのまま打ち始めれば消えて
        # 通常の名前になり、→ で確定すれば日時付きになる(付けることが多いため)。
        prefix = core.stamp_prefix(datetime.now())
        name = self.ask_text("フォルダ作成", "新しいフォルダの名前", prefix,
                             select=len(prefix))
        if name is None:
            return
        name = name.strip()
        if name == prefix:
            name = prefix[:-1]  # 日時だけで作るなら末尾の "_" は落とす
        problem = core.validate_name(name)
        if problem:
            self.log(f"フォルダ作成: {problem}")
            return
        if core.name_conflicts([e.name for e in pane.all_entries], name):
            self.log(f"フォルダ作成: 同じ名前があります: {name}")
            return
        path = os.path.join(pane.path, name)
        try:
            os.mkdir(path)
        except OSError as e:
            self.log(f"フォルダ作成: できません: {path}  ({e})")
            return
        self.log(f"フォルダ作成: {path}")
        pane.reload(focus=name)

    def cmd_newtext(self):
        """Shift+E: 空のテキストファイルを作って、そのまま内蔵エディタで開く。
        K(フォルダ作成)と同じく日時プレフィックスを選択状態で入れる(打てば置き換わり、
        → で確定すれば日時付き)。拡張子が無ければ .txt を付ける。中身は空(BOM なし)。"""
        pane = self.active
        if self._refuse_stash("テキスト作成"):
            return
        if not pane.path or self._refuse_archive("テキスト作成") or self._refuse_flat("テキスト作成"):
            return
        prefix = core.stamp_prefix(datetime.now())
        name = self.ask_text("テキスト作成", "新しいテキストファイルの名前", prefix,
                             select=len(prefix))
        if name is None:
            return
        name = name.strip()
        if name == prefix:
            name = prefix[:-1]  # 日時だけで作るなら末尾の "_" は落とす
        if name and os.path.splitext(name)[1] == "":
            name += ".txt"
        problem = core.validate_name(name)
        if problem:
            self.log(f"テキスト作成: {problem}")
            return
        if core.name_conflicts([e.name for e in pane.all_entries], name):
            self.log(f"テキスト作成: 同じ名前があります: {name}")
            return
        path = os.path.join(pane.path, name)
        try:
            with open(path, "x", encoding="utf-8"):
                pass  # 排他的に作る(既存を上書きしない)。空のまま
        except OSError as e:
            self.log(f"テキスト作成: できません: {path}  ({e})")
            return
        self.log(f"テキスト作成: {path}")
        pane.reload(focus=name)
        # 開く先は Ctrl+E と同じ内蔵エディタ(以前は外のエディタだった)。
        # 開けなかったら、作ったばかりの空ファイルは残さない。消すのは
        # この場で作った(排他的に作れて、まだ空のままの)ファイルだけ
        # で、もともとあったファイルがこの経路に来ることはない。
        try:
            opened = self.open_text_editor(path)
        except Exception:  # noqa: BLE001  開く失敗。後始末して知らせる
            _log_exception("newtextOpen")
            opened = None
        if opened is None:
            try:
                if os.path.getsize(path) == 0:
                    os.remove(path)
            except OSError:
                pass
            pane.reload()
            self.log(f"テキスト作成: エディタで開けなかったので、作ったファイルを消しました: {path}")

    def cmd_rename(self):
        """R: ファイル情報の編集(名前・大小の変換・更新日時・属性)。マークがあれば一括変更
        (あふｗと同じ)。対象はマーク、無ければカーソル行。".." は対象外。

        対象に画像(RAW も)があり★を書ける(ExifTool がある)なら、ダイアログの下部に
        「写真の★」の欄(★とキーワード)を足し、OK でファイル情報の変更を当てた後に
        画像だけへ書く。以前は Alt+I(その前は I)の写真メニューで付けていた(2026-11-01)。"""
        pane = self.active
        if self._refuse_stash("ファイル情報の編集"):
            return
        if pane.pick_root is not None and not pane.pick_loading:
            self._rename_picked_photos(pane)
            return
        if not pane.path or self._refuse_flat("ファイル情報の編集"):
            return
        if pane.archive is not None:
            self.log("書庫内では編集できません")
            return
        if pane.marks:
            entries = [e for e in pane.entries if e.name in pane.marks and not e.is_parent]
        else:
            entry = pane.cursor_entry()
            entries = [] if entry is None or entry.is_parent else [entry]
        if not entries:
            return
        import filer_fileinfo  # 使うときに読む

        photos = [e for e in entries if pane.is_photo_entry(e)]
        photo = self._file_info_photo(pane, photos) if photos else None
        renamed = {}

        def apply(plans):
            error = self._apply_file_info(pane, plans)
            if not error:
                renamed.update({p["old"]: p["new"] for p in plans if "new" in p})
            return error

        colors = {k: self.colors[k] for k in ("background", "text", "cursor")}
        dialog = filer_fileinfo.FileInfoDialog(
            self, pane.path, entries, colors=colors, font=self.log_font,
            on_apply=apply, photo=photo)
        accepted = self.exec_dialog(dialog) == QDialog.Accepted
        changes = dialog.photo_changes()
        dialog.deleteLater()
        if accepted and changes:
            self._apply_file_info_photo(pane, photos, renamed, changes)

    def _rename_picked_photos(self, pane) -> None:
        """★写真抽出の表示での R: 写真の★の欄だけのダイアログ(名前・日時・属性は変えない。
        名前が相対パスなので、フラット表示と同じく名前の付け替えはしない)。"""
        if pane.marks:
            entries = [e for e in pane.entries if e.name in pane.marks and not e.is_parent]
        else:
            entry = pane.cursor_entry()
            entries = [] if entry is None or entry.is_parent else [entry]
        photos = [e for e in entries if pane.is_photo_entry(e)]
        if not photos:
            return
        photo = self._file_info_photo(pane, photos)
        if photo is None:
            self.log(EXIFTOOL_NOT_FOUND)
            return
        import filer_fileinfo  # 使うときに読む

        colors = {k: self.colors[k] for k in ("background", "text", "cursor")}
        dialog = filer_fileinfo.FileInfoDialog(
            self, pane.path, photos, colors=colors, font=self.log_font,
            photo=photo, photo_only=True)
        accepted = self.exec_dialog(dialog) == QDialog.Accepted
        changes = dialog.photo_changes()
        dialog.deleteLater()
        if accepted and changes:
            self._apply_file_info_photo(pane, photos, {}, changes)

    def _file_info_photo(self, pane, photos):
        """R のダイアログの「写真の★」の欄の中身(FileInfoDialog の photo)。★を書けない
        (ExifTool が見つからない)なら None で欄を出さない。書庫の中は R ごと断っている。"""
        self._reload_photo_config()
        cfg = self.photo_config
        if self._photo_session is None and not photo_config.find_exiftool(cfg):
            return None
        metas = self._photo_metas_for([pane.entry_path(e) for e in photos])

        def now(values, show):
            values = set(values)
            if len(values) != 1:
                return "いろいろ"
            value = next(iter(values))
            return "不明" if value is None else show(value)

        kws = cfg.get("keywords") or []
        # ★のボタン(❌ 削除 / 未選別 / ★1 / ★2 / ⭐ ベスト / 🖼️ フレーム / 💌 みてね)。
        # 文字と色は★の列のバッジと同じ(rating_badge・rating_color_key)
        ratings = []
        for n in range(photo_config.RATING_MIN, photo_config.RATING_MAX + 1):
            badge = photo_config.rating_badge(n, cfg)
            name = photo_config.rating_name(n, cfg)
            key = rating_color_key(n)
            ratings.append({
                "value": n,
                "label": " ".join(t for t in badge if t) if badge else name,
                "name": name,
                "color": self.colors[key],
                "background": self.colors[f"{key}_bg"],
            })
        return {
            "count": len(photos),
            "ratings": ratings,
            "rating_now": now((m.rating if m is not None else None for m in metas),
                              lambda r: photo_config.rating_name(r, cfg)),
            "keywords": [
                {"name": kw["name"], "key": kw["key"],
                 "now": now(
                     (None if m is None else self._has_keyword(m, kw["name"])
                      for m in metas),
                     lambda on: "付いている" if on else "付いていない")}
                for kw in kws],
        }

    def _apply_file_info_photo(self, pane, photos, renamed, changes) -> None:
        """R のダイアログで選んだ★・キーワードを画像だけに書く(ファイル情報の変更を当てた後。
        名前を変えたものは新しい名前に)。書き込みは photo_write(裏のスレッド)。"""
        paths = []
        for e in photos:
            old = pane.entry_path(e)
            new = os.path.join(pane.path or "", renamed.get(e.name, e.name))
            if new != old:
                # 一覧の読み直しを待たずに書くので、読んである★を新しい名前へ移しておく
                # (移さないと、まだ一覧に無い名前の★として、書いた結果が捨てられる)
                meta = pane.photo_meta.pop(photo_key(old), None)
                if meta is not None:
                    pane.photo_meta[photo_key(new)] = meta
            paths.append(new)
        if "rating" in changes:
            self.photo_write(paths, ("rating", changes["rating"]), self._photo_metas_for(paths))
        for name, on in (changes.get("keywords") or {}).items():
            self.photo_write(paths, ("keyword", name, on), self._photo_metas_for(paths))

    # --- 設定(Z) ---
    def cmd_settings_dialog(self):
        """Z: 設定ダイアログ(あふｗの Z ＝設定プログラム起動)。
        決定で settings.json の filer.ext_colors を差し替えて両窓をその場で描き直し、
        ラベル(キーワード)が変わっていれば共通設定(photo_ratings.json)にも保存する。"""
        import copy

        import filer_settings  # 使うときに読む

        self._reload_photo_config()
        editor = self.menu_editor()
        dialog = filer_settings.SettingsDialog(
            self, self.ext_rules, font=self.log_font, menu_editor=editor,
            ask_tool=lambda kind, initial=None: self.ask_add_tool(kind, editor, initial),
            label_config=copy.deepcopy(self.photo_config),
            editor_open_extensions=dict(self._editor_open_extensions))
        accepted = self.exec_dialog(dialog) == QDialog.Accepted
        rules = dialog.rules
        new_keywords = dialog.label_config["keywords"] if dialog.label_config else None
        new_open_extensions = dialog.editor_open_extensions
        dialog.deleteLater()
        if not accepted:
            return
        if new_open_extensions is not None \
                and new_open_extensions != self._editor_open_extensions:
            # E キーで覚えた拡張子の一覧が変わった(削除された)。
            # 次からは、消えた拡張子はまた聞くようになる。
            self._editor_open_extensions = \
                _normalize_editor_open_extensions(new_open_extensions)
            save_values(self.app_settings, self.settings_path,
                        {"editor_open_extensions":
                         dict(self._editor_open_extensions)})
            self.log("設定: EDDy で開く拡張子の覚えを保存しました（"
                     f"{len(self._editor_open_extensions)}件）")
        if new_keywords is not None and new_keywords != (self.photo_config.get("keywords") or []):
            self.photo_config["keywords"] = new_keywords
            photo_config.save_config(self.photo_config)
            for pane in (self.left, self.right):
                pane.update_rating_bar()
            self.log(f"設定: ラベルを保存しました（{len(new_keywords)}件）")
        written = self.commit_menu_editor(editor)
        if written["local"] or written["shared"]:
            self.log("設定: 拡張子とツールを保存しました（"
                     + ", ".join(os.path.basename(p)
                                 for p in written["local"] + written["shared"]) + "）")
        self.set_ext_rules(rules)
        save_values(self.app_settings, self.settings_path,
                    {"ext_colors": core.ext_colors_to_settings(rules)})
        self.log(f"設定: 拡張子別表示色を保存しました（{len(rules)}行）")

    def set_ext_rules(self, rules) -> None:
        self.ext_rules = core.normalize_ext_colors(core.ext_colors_to_settings(rules))
        self.ext_color_map = core.ext_color_map(self.ext_rules)
        for pane in (self.left, self.right):
            pane.view.viewport().update()

    # --- 一括改名(Renemo 風。Shift+R / Alt+R → Enter) ---
    def cmd_rename_menu(self):
        """Alt+R: 改名のメニュー。先頭が一括改名(あふｗで Alt+R → Enter で Renemo を
        起こしていた指の動きのまま)。2番目は R と同じファイル情報の編集。"""
        choice = self.choose_menu("改名", [
            ("B", "一括改名（Renemo風）", "batch"),
            ("I", "ファイル情報の編集", "info"),
            ("Q", "キャンセル", None),
        ])
        if choice == "batch":
            self.cmd_batch_rename()
        elif choice == "info":
            self.cmd_rename()

    def cmd_batch_rename(self):
        """Shift+R: 一括改名の窓。対象は見えているマーク、無ければ一覧の全部(".." 以外)。"""
        pane = self.active
        if self._refuse_stash("一括改名"):
            return
        if not pane.path or self._refuse_flat("一括改名"):
            return
        if pane.archive is not None:
            self.log("一括改名: 書庫内では使えません")
            return
        entries = [e for e in pane.entries if e.name in pane.marks and not e.is_parent]
        if not entries:
            entries = [e for e in pane.entries if not e.is_parent]
        if not entries:
            return
        import filer_rename
        import filer_renemo  # 使うときに読む

        items = [{"folder": pane.path, "name": e.name, "is_dir": e.is_dir, "size": e.size,
                  "mtime": e.mtime} for e in entries]
        existing = {pane.path: [e.name for e in pane.all_entries]}
        dialog = filer_renemo.RenemoWindow(
            self, items, existing, history=filer_rename.load_history(),
            on_execute=lambda pairs: self._run_batch_rename(pane, pairs),
            on_undo=lambda entry: self._undo_batch_rename(pane, entry),
            font=self.log_font)
        self.exec_dialog(dialog)
        dialog.deleteLater()

    # 実際の改名に使う関数(テストで失敗を起こすために差し替える)。
    rename_func = staticmethod(os.rename)

    def _run_batch_rename(self, pane, pairs):
        """一括改名を行う。失敗の理由か None。途中で失敗したら、それまでの分は巻き戻す。"""
        import filer_rename

        steps = filer_rename.plan_renames(pairs)
        count, error = filer_rename.execute_plan(steps, rename=self.rename_func)
        pane.reload(keep_marks=False)
        if error:
            self.log(f"一括改名: 失敗 {error}")
            return error
        changed = [(s, d) for s, d in pairs if s != d]
        try:
            filer_rename.save_history(filer_rename.add_history(filer_rename.load_history(), changed))
        except OSError as e:
            self.log(f"一括改名: 履歴を残せませんでした（{e}）")
        self.log(f"一括改名: {len(changed)}件")
        return None

    def _undo_batch_rename(self, pane, entry):
        """履歴の1件を元に戻す。戻せない理由か None。戻せたら、その記録は履歴から消す。"""
        import filer_rename

        problems = filer_rename.undo_problems(entry)
        if problems:
            return f"元に戻せません: {problems[0]}"
        steps = filer_rename.plan_renames(filer_rename.undo_pairs(entry))
        count, error = filer_rename.execute_plan(steps, rename=self.rename_func)
        pane.reload(keep_marks=False)
        if error:
            self.log(f"一括改名: 元に戻せませんでした {error}")
            return error
        history = [e for e in filer_rename.load_history() if e != entry]
        try:
            filer_rename.save_history(history)
        except OSError:
            pass
        self.log(f"一括改名: 元に戻しました（{len(entry.get('pairs', []))}件）")
        return None

    def exec_dialog(self, dialog) -> int:
        """モーダルで開く(テストではここを差し替えて、窓を出さずに操作する)。"""
        return dialog.exec()

    def _apply_file_info(self, pane, plans):
        """ファイル情報の変更を当てる。失敗の理由(文字列)か None を返す。

        名前がほかと重なるもの(一括で小文字にしたら重なった、も含む)は、何も変えずに
        理由を返す。当てている途中で失敗したら、そこまでの分は当たったまま読み直して見せ、
        理由を返す(ダイアログは開いたまま)。"""
        folder = pane.path
        for plan in plans:
            if "new" in plan:
                problem = core.validate_name(plan["new"])
                if problem:
                    return f"{plan['old']}: {problem}"
        problem = core.rename_collision(
            [e.name for e in pane.all_entries],
            {p["old"]: p["new"] for p in plans if "new" in p})
        if problem:
            return f"同じ名前があります: {problem}"
        done = []
        error = None
        for plan in plans:
            try:
                filer_shell.apply_file_info(folder, plan)
                done.append(plan)
            except OSError as e:
                error = f"{plan['old']}: {e.strerror or e}"
                break
        for plan in done:
            self.log(f"ファイル情報: {core.describe_file_info(plan)}")
        if done:
            focus = done[0].get("new", done[0]["old"])
            pane.reload(keep_marks=False, focus=focus)
        if error:
            self.log(f"ファイル情報: 失敗 {error}")
        return error

    # --- クリップボード(エクスプローラと相互に貼れる形) ---
    DROP_EFFECT_FORMAT = 'application/x-qt-windows-mime;value="Preferred DropEffect"'

    def _clip_set(self, move: bool) -> None:
        # 書庫の中のものは実ファイルではないので、エクスプローラへ渡せない。
        if self._refuse_archive("切り取り" if move else "クリップボードへコピー"):
            return
        paths = self.active.target_paths()
        if not paths:
            return
        mime = QMimeData()
        # setUrls(ローカルファイル)は Windows のクリップボードでは CF_HDROP になる。
        mime.setUrls([QUrl.fromLocalFile(p) for p in paths])
        mime.setData(self.DROP_EFFECT_FORMAT, QByteArray(core.encode_drop_effect(move)))
        QGuiApplication.clipboard().setMimeData(mime)
        self.log(f"クリップボードへ{'切り取り' if move else 'コピー'}: {len(paths)}件")

    def cmd_clip_copy(self):
        self._clip_set(move=False)

    def cmd_clip_cut(self):
        self._clip_set(move=True)

    def cmd_clip_paste(self):
        pane = self.active
        if pane.stash:
            self.log("貼り付け: 一時置き場へは貼り付けられません")
            return
        if not pane.path or self._refuse_archive("貼り付け", source=False, dest_pane=pane):
            return
        clipboard = QGuiApplication.clipboard()
        mime = clipboard.mimeData()
        if mime is None or not mime.hasUrls():
            self.log("貼り付け: クリップボードにファイルがありません")
            return
        paths = [u.toLocalFile() for u in mime.urls() if u.isLocalFile()]
        paths = [os.path.normpath(p) for p in paths if p]
        if not paths:
            self.log("貼り付け: クリップボードにファイルがありません")
            return
        move = core.decode_drop_effect(bytes(mime.data(self.DROP_EFFECT_FORMAT)))
        same = all(core.same_dir(os.path.dirname(p), pane.path) for p in paths)
        if move:
            if same:
                self.log("貼り付け: 同じフォルダへは移動できません")
                return
            result = filer_shell.move_files(paths, pane.path, self._hwnd(), self.extra_op_flags)
            if result == (0, False):
                # 切り取りは1回きり(エクスプローラと同じ)。残しておくと、移動済みの
                # パスをもう一度貼ろうとしてエラーになる。
                clipboard.clear()
            self._after_operation("貼り付け(移動)", result, paths, pane.path)
        else:
            # 同じフォルダへのコピーは「- コピー」の名前で複製する(エクスプローラと同じ)。
            extra = filer_shell.FOF_RENAMEONCOLLISION if same else 0
            result = filer_shell.copy_files(paths, pane.path, self._hwnd(),
                                            self.extra_op_flags | extra)
            self._after_operation("貼り付け(複写)", result, paths, pane.path)

    # --- 書庫からの展開 ---
    def _archive_plan(self, entries, pane=None):
        """窓(既定はアクティブ窓。書庫の中)の entries を展開する計画。(書庫の索引, 計画)。"""
        archive, inner = (pane or self.active).archive
        # 一覧を読んだときに作った索引がそのまま使われる(書庫が変わっていれば読み直す)。
        index = filer_archive.get_index(archive)
        return index, filer_archive.plan_extract(index, inner, [e.name for e in entries])

    def _extract_to_dir(self, entries, dest: str) -> None:
        """書庫の中のマーク(無ければカーソル)を dest へ展開する。フォルダは中身ごと。
        上書きになるものは1件ずつ尋ねる(「残りも同じ」で以降を省ける)。"""
        if self._extracting is not None:
            self.log("展開: ほかの展開が終わるまで待ってください")
            return
        index, plan = self._archive_plan(entries)
        if not plan:
            self.log("展開: 対象がありません")
            return
        skip = set()
        apply_all = None
        # 大きさと日時が同じもの(前に同じ書庫から展開したもの)は尋ねずに飛ばす。
        # 既定が「上書き・残りも同じ」なので、尋ねるのは本当に違うものだけにしておき、
        # そのうち今あるもののほうが新しい件数も見せる(Enter 1回で新しいものを消さないように)
        all_conflicts = filer_archive.describe_conflicts(index, plan, dest)
        same = [c.rel for c in all_conflicts if c.same]
        if same:
            skip.update(same)
            self.log(f"展開: 中身が同じ {len(same)}件は飛ばします（大きさと日時が同じ）")
        conflicts = [c for c in all_conflicts if not c.same]
        for number, conflict in enumerate(conflicts):
            rest = conflicts[number + 1:]
            if apply_all is not None:
                decision = apply_all
            else:
                decision, same_for_rest = self.ask_overwrite(
                    conflict.rel, len(rest), conflict=conflict,
                    rest_newer=sum(1 for c in rest if c.existing_newer))
                if same_for_rest:
                    apply_all = decision
            if decision == CANCEL:
                self.log("展開: 取り消しました")
                return
            if decision == SKIP:
                skip.add(conflict.rel)
        password = None
        if filer_archive.needs_password(index, plan):
            password = self.ask_password(os.path.basename(index.path))
            if password is None:
                self.log("展開: 取り消しました（パスワード）")
                return

        def done(result):
            self._report_extract(result, dest)
            self.left.reload()
            self.right.reload()

        self._start_extract(index, plan, dest, skip, password, "展開", done)

    def _extract_to_temp(self, entries, on_paths, pane=None) -> None:
        """書庫の中のもの(ファイルもフォルダも)を一時フォルダへ取り出し、取り出せたパスで
        on_paths を呼ぶ(Enter / E / V / Alt+W)。一時フォルダはファイラを閉じるとき・
        次の起動で片付く。pane を省くとアクティブ窓。"""
        if self._extracting is not None:
            self.log("展開: ほかの展開が終わるまで待ってください")
            return
        index, plan = self._archive_plan(entries, pane)
        if not plan:
            return
        password = None
        if filer_archive.needs_password(index, plan):
            password = self.ask_password(os.path.basename(index.path))
            if password is None:
                return
        dest = filer_archive.make_temp_dir()

        def done(result):
            if result.errors or result.cancelled:
                self._report_extract(result, dest)
            paths = [os.path.join(dest, e.name) for e in entries
                     if os.path.exists(os.path.join(dest, e.name))]
            if paths:
                on_paths(paths)

        self._start_extract(index, plan, dest, (), password, "取り出し", done)

    def _start_extract(self, index, plan, dest, skip, password, title, on_done) -> None:
        """展開を別スレッドで走らせ、進み具合を QProgressDialog に出す(中止できる)。"""
        total = sum(1 for p in plan if not p.is_dir)

        def run(progress, cancel):
            try:
                return filer_archive.extract(index, plan, dest, skip=skip, password=password,
                                             progress=progress, cancel=cancel)
            except Exception as e:  # noqa: BLE001  何が来ても結果として返す
                return filer_archive.ExtractResult(errors=[f"{type(e).__name__}: {e}"])

        self._start_job(title, os.path.basename(index.path), total, run, on_done)

    def _start_job(self, title, label, total, run, on_done) -> None:
        """時間のかかる処理(展開・圧縮)を別スレッドで走らせ、進み具合を QProgressDialog に
        出す(中止できる)。run(progress, cancel) は読み取りスレッドで呼ばれ、結果を返す。
        progress(済んだ数, 全体, 名前) で進み具合を知らせる。終わったら on_done(結果) を
        UI スレッドで呼ぶ。同時に走らせるのは1つだけ(self._extracting)。"""
        cancel = threading.Event()
        dialog = QProgressDialog(f"{title}: {label}", "中止", 0, max(total, 1), self)
        dialog.setWindowTitle(title)
        dialog.setWindowModality(Qt.WindowModal)
        # 一瞬で終わる小さな展開でまで窓をちらつかせない。
        dialog.setMinimumDuration(400)
        dialog.setAutoClose(False)
        dialog.setAutoReset(False)
        dialog.canceled.connect(cancel.set)
        self._extracting = {"cancel": cancel, "dialog": dialog, "on_done": on_done,
                            "title": title}
        self.set_status_state(f"{title}中")
        bridge = self.bridge

        emit = self.safe_emit

        def progress(done, all_, name):
            emit(bridge.progress, (done, all_, name))

        def worker():
            try:
                result = run(progress, cancel)
            except Exception as e:  # noqa: BLE001  何が来ても結果として返す
                result = e
            emit(bridge.extracted, result)

        self.spawn_tracked(worker, "filer-job")

    def _on_extract_progress(self, payload) -> None:
        try:
            job = self._extracting
            if job is None:
                return
            done, total, name = payload
            dialog = job["dialog"]
            if total > 0:
                dialog.setMaximum(total)
                dialog.setValue(min(done, total))
                dialog.setLabelText(f"{job['title']}: {done}/{total}\n{name}")
                self.set_status_state(f"{job['title']}中 {done}/{total}")
            else:
                # 全体が分からない(写真を探している途中)。done は見た数
                dialog.setMaximum(0)            # 行ったり来たりの表示
                dialog.setValue(0)              # 待ち時間が過ぎていれば窓を出す
                dialog.setLabelText(f"{job['title']}: 探しています（{done} 枚見ました）\n{name}")
                self.set_status_state(f"{job['title']}中 {done}枚見ました")
        except Exception:  # noqa: BLE001
            _log_exception("extractProgress")

    def _on_extracted(self, result) -> None:
        job = self._extracting
        self._extracting = None
        try:
            self.set_status_state("Ready.")
            if job is None:
                return
            try:
                job["dialog"].close()
                job["dialog"].deleteLater()
            except Exception:  # noqa: BLE001
                pass
            job["on_done"](result)
        except Exception:  # noqa: BLE001
            self.log(f"エラー: {_log_exception('extracted')}")

    def _report_extract(self, result, dest) -> None:
        text = f"展開: {result.written}件 → {dest}"
        if result.skipped:
            text += f"（スキップ {result.skipped}件）"
        if result.cancelled:
            text += "（中止しました）"
        self.log(text)
        for error in result.errors[:5]:
            self.log(f"展開: 失敗 {error}")
        if len(result.errors) > 5:
            self.log(f"展開: ほか {len(result.errors) - 5}件失敗")

    # --- 窓の大きさ・字の大きさ ---
    def cmd_split_left(self):
        self.split_ratio = core.step_split(self.split_ratio, -1)
        self.apply_layout()

    def cmd_split_right(self):
        self.split_ratio = core.step_split(self.split_ratio, 1)
        self.apply_layout()

    def cmd_log_grow(self):
        self.log_lines = core.clamp_log_lines(self.log_lines + 1, self._max_log_lines())
        self.apply_layout()

    def cmd_log_shrink(self):
        self.log_lines = core.clamp_log_lines(self.log_lines - 1, self._max_log_lines())
        self.apply_layout()

    def _change_font(self, step: int) -> None:
        """アクティブ窓の字だけを大きく/小さくする(あふｗと同じく左右別々)。"""
        pane = self.active
        size = core.clamp_font_size(pane.pane_font.pointSize() + step)
        if size == pane.pane_font.pointSize():
            return
        font = QFont(pane.pane_font)
        font.setPointSize(size)
        pane.apply_font(font)
        pane.set_cursor(pane.cursor_row())  # カーソル行を見える所に保つ

    def cmd_font_smaller(self):
        self._change_font(-1)

    def cmd_font_larger(self):
        self._change_font(1)

    # --- ソート ---
    def _side_label(self) -> str:
        return "左" if self.active_side == "left" else "右"

    def cmd_sort_dialog(self):
        spec = self.ask_sort(f"ソート({self._side_label()})", self.active.sort)
        if spec is not None:
            self.active.set_sort(spec)

    def cmd_sort_reverse(self):
        spec = dict(self.active.sort)
        spec["descending"] = not spec["descending"]
        self.active.set_sort(spec)
        order = "降順" if spec["descending"] else "昇順"
        self.log(f"ソート: {core.SORT_LABELS[spec['kind']]} {order}")

    # --- 同名ファイル比較マーク ---
    def cmd_compare_mark(self):
        pane, other = self.active, self.other
        if not pane.path or not other.path:
            return
        if core.same_dir(pane.path, other.path):
            # あふｗはダイアログも出さずに何もしない。黙っていると効いたか分からないので一言だけ。
            self.log("比較マーク: 左右が同じフォルダです")
            return
        section = _section(self.app_settings)
        remembered = bool(section.get("compare_include_dirs"))
        choice = self.ask_compare(f"同名ファイル比較マーク({self._side_label()})", remembered)
        if choice is None:
            return
        if remembered != choice["include_dirs"]:
            save_values(self.app_settings, self.settings_path,
                        {"compare_include_dirs": choice["include_dirs"]})
        try:
            tolerance = float(section.get("time_tolerance_sec", core.DEFAULT_TIME_TOLERANCE))
        except (TypeError, ValueError):
            tolerance = core.DEFAULT_TIME_TOLERANCE
        names = core.compare_marks(
            pane.entries, other.entries, choice["size"], choice["time"],
            include_dirs=choice["include_dirs"], strip_ext=choice["strip_ext"],
            tolerance=tolerance)
        if choice["unmark"]:
            removed = pane.marks & names
            pane.marks.difference_update(names)
            self.log(f"比較マーク解除: {len(removed)}件")
        else:
            if pane.marks:
                how = self.ask_overlap()
                if how is None:
                    return
                if how == "clear":
                    pane.marks.clear()
            pane.marks.update(names)
            self.log(f"比較マーク: {len(names)}件")
        pane.model.all_changed()
        pane.update_footer()

    def cmd_sync_copy(self):
        """フォルダ同期コピー(Shift+W)。今いるフォルダ同士で、相手に無いものと
        差分のあるファイルを一方向にコピーする。削除はしない(コピーのみ)。
        両方にあるフォルダの中身までは見ない(W の比較と同じ範囲)。"""
        label = "同期コピー"
        if self.active.archive is not None or self.other.archive is not None:
            self.log(f"{label}: 書庫の中では使えません")
            return
        if (self.active.flat or self.other.flat
                or self.active.flat_loading or self.other.flat_loading
                or self.active.pick_loading or self.other.pick_loading):
            self.log(f"{label}: フラット表示・検索結果では使えません")
            return
        if self.active.stash or self.other.stash:
            self.log(f"{label}: 一時置き場では使えません")
            return
        left, right = self.left, self.right
        if not left.path or not right.path:
            return
        if core.same_dir(left.path, right.path):
            self.log(f"{label}: 左右が同じフォルダです")
            return
        section = _section(self.app_settings)
        try:
            tolerance = float(section.get("time_tolerance_sec", core.DEFAULT_TIME_TOLERANCE))
        except (TypeError, ValueError):
            tolerance = core.DEFAULT_TIME_TOLERANCE

        def plan(src, dst):
            entries = core.sync_sources(src.entries, dst.entries, tolerance=tolerance)
            total = sum(e.size for e in entries if not e.is_dir)
            dirs = sum(1 for e in entries if e.is_dir)
            return entries, total, dirs

        plans = [plan(left, right), plan(right, left)]
        choice = self.ask_sync(plans, initial=1 if self.active is right else 0)
        if choice is None:
            return
        src, dst = (left, right) if choice == 0 else (right, left)
        entries = plans[choice][0]
        if not entries:
            self.log(f"{label}: 送るものがありません")
            return
        paths = [os.path.join(src.path, e.name) for e in entries]
        self.set_status_state(f"{label}中 {len(paths)}件")
        QApplication.processEvents()
        try:
            result = filer_shell.copy_files(paths, dst.path, self._hwnd(),
                                            self.extra_op_flags)
        finally:
            try:
                self.set_status_state("Ready.")
            except Exception:  # noqa: BLE001  finally の中で投げない(CLAUDE.md)
                pass
        self._after_operation(label, result, paths, dst.path,
                              dest_pane=dst, dest_focus=entries[0].name)

    # --- 各種設定一時切替(Shift+Z。あふｗの S-Z) ---
    def cmd_settings_menu(self):
        """Shift+Z: 各種設定の一時切替。隠し/システムファイルの表示と写真フォルダモード。
        ★の絞り込みは置かない(窓の下の★の範囲の段だけ。2026-11-01)。"""
        override = self.active.photo_override
        menu, chosen = self.build_menu("各種設定一時切替", [
            ("H", "隠しファイルを表示する", "hidden", self.show_hidden),
            ("S", "システムファイルを表示する", "system", self.show_system),
            None,
            # 写真フォルダモードは今の窓だけ。別のフォルダへ移ったら自動に戻る(保存しない)。
            ("A", "写真フォルダモード：自動", "photo_auto", override == "auto"),
            ("N", "写真フォルダモード：常にオン", "photo_on", override == "on"),
            ("F", "写真フォルダモード：常にオフ", "photo_off", override == "off"),
            None,
            *((str(i), f"見た目：{label}", f"theme:{name}", self.theme == name)
              for i, (name, label) in enumerate(filer_look.THEME_LABELS, 1)),
        ])
        choice = self._exec_menu(menu, chosen)
        if isinstance(choice, str) and choice.startswith("theme:"):
            self.set_theme(choice.split(":", 1)[1])
        elif choice in ("photo_auto", "photo_on", "photo_off"):
            value = choice.split("_", 1)[1]
            pane = self.active
            pane.set_photo_override(value)
            label = {"auto": "自動", "on": "常にオン", "off": "常にオフ"}[value]
            self.log(f"設定: 写真フォルダモードを{label}にしました（この窓・このフォルダの間だけ）")
        elif choice is not None:
            self.toggle_attr_filter(choice)

    def set_theme(self, name: str) -> None:
        """見た目のテーマを保存する。色は窓の部品を作るときに決まるので、反映は再起動で。"""
        if name == self.theme:
            return
        save_values(self.app_settings, self.settings_path, {"theme": name})
        label = dict(filer_look.THEME_LABELS)[name]
        self.log(f"設定: 見た目を「{label}」にしました（あっふを開き直すと変わります）")
        if self.confirm("見た目の切り替え",
                        f"見た目を「{label}」にします。\nあっふを再起動して切り替えますか？\n\n"
                        "戻すときも Shift+Z から選べます。", default_yes=True):
            self.restart_filer()

    def toggle_attr_filter(self, which: str) -> None:
        """隠し/システムファイルの表示を切り替えて、両窓を並べ直す(カーソルは同じ項目に
        付いていく)。属性は一覧を読んだときに取ってあるので読み直しは要らない。"""
        if which == "hidden":
            self.show_hidden = not self.show_hidden
            label, on = "隠しファイル", self.show_hidden
        else:
            self.show_system = not self.show_system
            label, on = "システムファイル", self.show_system
        save_values(self.app_settings, self.settings_path,
                    {"show_hidden": self.show_hidden, "show_system": self.show_system})
        for pane in (self.left, self.right):
            pane.refilter()
        self.log(f"設定: {label}を{'表示する' if on else '表示しない'}")

    # --- ドラッグ(ファイラから外のアプリへ) ---
    def drag_mime(self, pane):
        """ドラッグで渡す QMimeData。運ぶものが無ければ None(ドラッグを始めない)。

        運ぶのはマークしたものだけ。マークが無ければ何もしない(マウスでは選ばない)。
        setUrls(ローカルファイル)は Windows では CF_HDROP になり、エクスプローラや
        メールにそのまま落とせる。"""
        paths = core.drag_paths(pane.path or "", pane.entries, pane.marks)
        if not paths:
            return None
        if pane.archive is not None:
            self.log("書庫内からはドラッグできません")
            return None
        mime = QMimeData()
        mime.setUrls([QUrl.fromLocalFile(p) for p in paths])
        return mime

    def start_drag(self, pane) -> None:
        mime = self.drag_mime(pane)
        if mime is None:
            return
        drag = QDrag(pane.view)
        drag.setMimeData(mime)
        # 既定はコピー。落とし先が移動を選ぶこともあるので、終わったら両窓を読み直す。
        result = drag.exec(Qt.CopyAction | Qt.MoveAction, Qt.CopyAction)
        count = len(mime.urls())
        if result == Qt.MoveAction:
            self.log(f"ドラッグ: {count}件を移動しました")
        elif result == Qt.CopyAction:
            self.log(f"ドラッグ: {count}件を渡しました")
        self.left.reload(keep_marks=True)
        self.right.reload(keep_marks=True)

    # --- ZIP 圧縮(P。反対窓に作る) ---
    def cmd_zip_create(self):
        src, dst = self.active, self.other
        if self._refuse_archive("圧縮", source=True, dest_pane=dst):
            return
        targets = src.targets()
        if not targets or not src.path or not dst.path:
            return
        if self._extracting is not None:
            self.log("圧縮: ほかの処理が終わるまで待ってください")
            return
        kind = self.choose_menu("圧縮", [
            ("Z", "ZIP で圧縮", "zip"),
            ("S", "7z で圧縮", "7z"),
            ("Q", "キャンセル", None),
        ])
        if kind is None:
            return
        ext = ".7z" if kind == "7z" else ".zip"
        label = "7z" if kind == "7z" else "ZIP"
        name = self.ask_text("圧縮", f"反対窓（{dst.path}）に作る {label} の名前",
                             core.default_archive_name(src.path, targets, ext))
        if name is None:
            return
        name = name.strip()
        problem = core.validate_name(name)
        if problem:
            self.log(f"圧縮: {problem}")
            return
        dest = os.path.join(dst.path, name)
        if os.path.exists(dest):
            if os.path.isdir(dest):
                self.log(f"圧縮: 同じ名前のフォルダがあります: {name}")
                return
            if not self.confirm("圧縮", f"{name} は既にあります。上書きしますか？",
                                default_yes=False):
                return
        folder = src.path
        names = [e.name for e in targets]

        def run(progress, cancel):
            if kind == "7z":
                return filer_archive.create_7z(folder, names, dest, progress, cancel)
            return filer_archive.create_zip(folder, names, dest, progress, cancel)

        def done(result):
            self._report_zip(result, dest)
            dst.reload(focus=name)

        self._start_job("圧縮", name, len(names), run, done)

    def _report_zip(self, result, dest) -> None:
        if isinstance(result, Exception):
            self.log(f"圧縮: 失敗しました（{type(result).__name__}: {result}）")
            return
        if result.cancelled:
            self.log("圧縮: 中止しました（作りかけの書庫は残していません）")
            return
        if result.error:
            self.log(f"圧縮: 失敗しました（{result.error}。作りかけの書庫は残していません）")
            return
        self.log(f"圧縮: {result.files}ファイル {result.folders}フォルダ"
                 f"（{core.format_bytes(result.source_bytes)}）→ {os.path.basename(dest)}"
                 f"（{core.format_bytes(result.zip_bytes)}）")
        for error in result.skipped[:5]:
            self.log(f"圧縮: 入れられませんでした {error}")
        if len(result.skipped) > 5:
            self.log(f"圧縮: ほか {len(result.skipped) - 5}件入れられませんでした")

    # --- 書庫の展開(U。書庫ファイルそのものを展開する) ---
    def cmd_extract_archive(self):
        src = self.active
        if self._refuse_archive("展開", source=True):
            return
        if self._extracting is not None:
            self.log("展開: ほかの展開が終わるまで待ってください")
            return
        targets = [e for e in src.targets()
                   if not e.is_dir and filer_archive.is_archive_name(e.name)]
        if not targets:
            self.log("展開: 書庫が選ばれていません")
            return
        dest_kind = self.choose_menu("展開", [
            ("O", "反対窓へ展開", "other"),
            ("H", "この窓へ展開", "here"),
            ("Q", "キャンセル", None),
        ])
        if dest_kind is None:
            return
        dst = self.other if dest_kind == "other" else src
        if dst.archive is not None:
            self.log(f"展開: {ARCHIVE_NO_WRITE}")
            return
        if dst.stash:
            self.log("展開: 一時置き場へは展開できません")
            return
        if not dst.path:
            return
        if len(targets) >= 2 and not self.confirm(
                "展開", f"{len(targets)}個の書庫をすべて展開しますか？"):
            return
        queue = [(os.path.join(src.path, e.name), e.name) for e in targets]
        self._extract_archive_queue(queue, dst.path)

    def _extract_archive_queue(self, queue, dest: str) -> None:
        """U の展開を1書庫ずつ進める。入口の確認(単位フォルダの同名・パスワード)を
        済ませてから処理に渡し、終わったら次へ。"""
        if not queue:
            self.left.reload()
            self.right.reload()
            return
        (path, name), rest = queue[0], queue[1:]
        index = None
        password = None
        while index is None:
            try:
                index = filer_archive.get_index(path, password)
            except filer_archive.PasswordRequired:
                # ファイル名まで暗号化された 7z は、パスワードが無いと一覧も出ない。
                password = self.ask_password(name)
                if password is None:
                    self.log(f"展開: {name} を取り消しました（パスワード）")
                    self._extract_archive_queue(rest, dest)
                    return
            except filer_archive.ArchiveError as e:
                self.log(f"展開: {name}: {e}")
                self._extract_archive_queue(rest, dest)
                return
        plan, unit = filer_archive.whole_plan(index, name)
        if not plan:
            self.log(f"展開: {name} には中身がありません")
            self._extract_archive_queue(rest, dest)
            return
        if os.path.lexists(os.path.join(dest, unit)):
            if not self.confirm("展開",
                                f"{unit} は既にあります。上書きしますか？\n"
                                "（「いいえ」でこの書庫をスキップします）",
                                default_yes=False):
                self.log(f"展開: {name} をスキップしました")
                self._extract_archive_queue(rest, dest)
                return
        if password is None and filer_archive.needs_password(index, plan):
            password = self.ask_password(name)
            if password is None:
                self.log(f"展開: {name} を取り消しました（パスワード）")
                self._extract_archive_queue(rest, dest)
                return
        self._extract_archive_run(index, plan, dest, password, rest, name)

    def _extract_archive_run(self, index, plan, dest, password, rest, name) -> None:
        def done(result):
            if isinstance(result, Exception):
                self.log(f"展開: {name}: {type(result).__name__}: {result}")
                self._extract_archive_queue(rest, dest)
                return
            password_failed = (not result.cancelled and result.written == 0
                               and bool(result.errors)
                               and all("パスワード" in e for e in result.errors))
            if password_failed:
                # 間違っていたら再入力を求める(取消でこの書庫をやめる)。
                retry = self.ask_password(name)
                if retry is None:
                    self._report_extract(result, dest)
                    self._extract_archive_queue(rest, dest)
                    return
                self._extract_archive_run(index, plan, dest, retry, rest, name)
                return
            self._report_extract(result, dest)
            self.left.reload()
            self.right.reload()
            if result.cancelled:
                if rest:
                    self.log("展開: 残りの書庫は中止しました")
                return
            self._extract_archive_queue(rest, dest)

        self._start_extract(index, plan, dest, (), password, "展開", done)

    # --- WinMerge で比較(Alt+W) ---
    def _marked_entries(self, pane) -> list:
        return [e for e in pane.entries if e.name in pane.marks and not e.is_parent]

    def cmd_winmerge(self):
        pair = core.winmerge_pair(self._marked_entries(self.left),
                                  self._marked_entries(self.right))
        if pair is None:
            self.log(f"比較: {core.WINMERGE_HINT}")
            return
        exe = core.find_winmerge(self.winmerge_setting, registry=core.registry_winmerge_paths)
        if exe is None and sys.platform == "darwin" and filer_shell.compare_command("", ""):
            exe = "opendiff"        # Xcode の FileMerge
        if exe is None and sys.platform == "darwin":
            self.log("比較: FileMerge（Xcode）が見つかりません。テキストは Alt+D で比べられます")
            return
        if exe is None:
            self.log("比較: WinMerge が見つかりません（filer.winmerge で指定できます）")
            return
        items = [(self.pane(side), entry) for side, entry in pair]
        displays = [os.path.join(pane.path, entry.name) for pane, entry in items]
        resolved = [None, None]

        def step(i):
            # 書庫の中のものは一時フォルダへ取り出してから渡す(1つずつ順に)。
            if i == len(items):
                self.launch_winmerge(exe, displays, resolved)
                return
            pane, entry = items[i]
            if pane.archive is None:
                resolved[i] = displays[i]
                step(i + 1)
                return

            def got(paths, i=i):
                resolved[i] = paths[0]
                step(i + 1)

            self._extract_to_temp([entry], got, pane)

        step(0)

    def launch_winmerge(self, exe, displays, paths) -> None:
        """WinMerge を起こす。引数はリストで渡す(空白を含むパスで壊れない)。左右の表示名
        (/dl /dr)はファイラ上のパス(書庫の中なら書庫の中のパス)。"""
        argv, env = [exe, "/dl", displays[0], "/dr", displays[1], paths[0], paths[1]], None
        if exe == "opendiff":
            argv, env = filer_shell.compare_command(paths[0], paths[1])
        elif sys.platform == "darwin":
            argv = [exe, paths[0], paths[1]]        # /dl などは WinMerge だけの引数
        try:
            subprocess.Popen(argv, close_fds=True, env=env)
            self.log(f"比較: {displays[0]} ⇔ {displays[1]}")
        except OSError as e:
            self.log(f"比較: WinMerge を起動できません（{e}）")

    # --- 内蔵の差分ビューア(Alt+D) ---
    def cmd_sftp_open(self):
        """Alt+S: 設定済みの SFTP 接続先を WinSCP で開く。

        あっふ自体は SFTP を持たず、接続は WinSCP に渡す(filer_sftp の頭書き)。
        接続先が1つだけなら選ばせず直接開く。"""
        sites = self.sftp_config["sites"]
        if not sites:
            self.log("SFTP: 接続先が未設定です（settings.json の filer.sftp.sites）")
            return
        if len(sites) == 1:
            target = sites[0]["target"]
        else:
            items = [(str(i + 1), site["name"], site["target"])
                     for i, site in enumerate(sites[:9])]
            items.append(("Q", "キャンセル", None))
            target = self.choose_menu("SFTP", items)
            if not target:
                return
        command = filer_sftp.build_command(self.sftp_config["winscp_path"], target)
        try:
            subprocess.Popen(command)
            self.log(f"SFTP: WinSCP で開きました（{target}）")
        except OSError as e:
            self.log(f"SFTP: WinSCP を起動できませんでした（{e}）")

    def cmd_diff_view(self):
        """対象の選び方は WinMerge(Alt+W)と同じ。フォルダ同士は WinMerge に任せる。"""
        pair = core.winmerge_pair(self._marked_entries(self.left),
                                  self._marked_entries(self.right))
        if pair is None:
            self.log(f"差分: {core.WINMERGE_HINT}")
            return
        items = [(self.pane(side), entry) for side, entry in pair]
        if any(entry.is_dir for _pane, entry in items):
            self.log("差分: フォルダは内蔵ビューアでは比べられません（WinMerge は Alt+W）")
            return
        displays = [os.path.join(pane.path, entry.name) for pane, entry in items]
        resolved = [None, None]

        def step(i):
            # 書庫の中のものは一時フォルダへ取り出してから読む(WinMerge と同じ)
            if i == len(items):
                self._show_diff(displays, resolved)
                return
            pane, entry = items[i]
            if pane.archive is None:
                resolved[i] = displays[i]
                step(i + 1)
                return

            def got(paths, i=i):
                resolved[i] = paths[0]
                step(i + 1)

            self._extract_to_temp([entry], got, pane)

        step(0)

    def _show_diff(self, displays, paths) -> None:
        import filer_diff  # 使うときに読む(ファイラの起動を軽く保つ)

        try:
            a_lines, a_label, a_cut = filer_diff.read_text_lines(paths[0])
            b_lines, b_label, b_cut = filer_diff.read_text_lines(paths[1])
        except OSError as e:
            self.log(f"差分: 読めません（{e}）")
            return
        rows = filer_diff.diff_rows(a_lines, b_lines)
        added, removed = filer_diff.diff_counts(rows)
        summary = (f"{displays[0]} ⇔ {displays[1]}　追加 {added} 行 / 削除 {removed} 行"
                   f"（{a_label} / {b_label}）")
        if a_cut or b_cut:
            summary += "　※大きいので先頭だけ比べています"
        window = filer_diff.DiffWindow(self, displays[0], displays[1], rows,
                                       self.log_font, self.colors, summary)
        windows = getattr(self, "_diff_windows", None)
        if windows is None:
            windows = self._diff_windows = []
        windows.append(window)
        window.destroyed.connect(lambda _obj=None: windows.remove(window)
                                 if window in windows else None)
        window.show()
        self.log(f"差分: {displays[0]} ⇔ {displays[1]}（追加 {added} / 削除 {removed}）")

    # --- 閉じる ---
    def cmd_quit(self):
        self.close()

    # --- 入力の口(テストではここを差し替える) ---
    def ask_text(self, title: str, label: str, text: str = "", select: int = None):
        """1行入力。キャンセルなら None。select を渡すと先頭からその文字数だけを選んだ
        状態で出す(改名で拡張子の手前まで選ぶため。QInputDialog.getText では選べない)。"""
        dialog = QInputDialog(self)
        dialog.setWindowTitle(title)
        dialog.setLabelText(label)
        dialog.setTextValue(text)
        edit = dialog.findChild(QLineEdit)
        if edit is not None and select is not None:
            # 表示時に全選択されるので、その後で選び直す。
            QTimer.singleShot(0, lambda: edit.setSelection(0, select))
        if dialog.exec() != QInputDialog.Accepted:
            return None
        return dialog.textValue()

    def ask_overwrite(self, rel: str, remaining: int, conflict=None, rest_newer: int = 0):
        """展開先に同じ名前があるとき。(OVERWRITE|SKIP|CANCEL, 残りも同じにするか)。

        conflict(filer_archive.Conflict)があれば、書庫の中と今あるものの日時・大きさを
        並べ、新しいほうに印を付ける。rest_newer は残りのうち今あるもののほうが新しい件数。"""
        box = QMessageBox(self)
        box.setWindowTitle("展開")
        text = f"同じ名前があります。上書きしますか？\n\n{rel}"
        if conflict is not None:
            text += "\n\n" + conflict.describe()
            if conflict.existing_newer:
                text += "\n\n⚠ 今あるもののほうが新しいです（上書きすると古いもので置き換わります）"
        box.setText(text)
        overwrite = box.addButton("上書き(&O)", QMessageBox.AcceptRole)
        skip = box.addButton("スキップ(&S)", QMessageBox.RejectRole)
        cancel = box.addButton("取消", QMessageBox.DestructiveRole)
        # 既定は上書き(展開では全部上書きしたい場面がほとんど。2026-11-04 Nagato)
        box.setDefaultButton(overwrite)
        box.setEscapeButton(cancel)
        _mac_arrow_buttons(box)
        check = None
        if remaining > 0:
            label = f"残り {remaining}件にも同じ扱いをする"
            if rest_newer:
                label += f"（うち {rest_newer}件は今あるもののほうが新しい）"
            check = QCheckBox(label)
            check.setChecked(True)   # 既定で残りにも同じ扱い(毎回付ける手間を無くす)
            box.setCheckBox(check)
        box.exec()
        clicked = box.clickedButton()
        decision = OVERWRITE if clicked is overwrite else SKIP if clicked is skip else CANCEL
        return decision, bool(check is not None and check.isChecked())

    def ask_password(self, archive_name: str):
        """書庫のパスワード。取消なら None。"""
        text, ok = QInputDialog.getText(self, "パスワード", f"{archive_name} のパスワード",
                                        QLineEdit.Password)
        return text if ok else None

    def confirm(self, title: str, text: str, default_yes: bool = True, parent=None) -> bool:
        """parent は、最前面のピッカーから聞くときにピッカーを渡す(窓に付けるとピッカーの裏に隠れる)。"""
        default = QMessageBox.Yes if default_yes else QMessageBox.No
        box = QMessageBox(QMessageBox.Question, title, text,
                          QMessageBox.Yes | QMessageBox.No, parent or self)
        box.setDefaultButton(default)
        _mac_arrow_buttons(box)
        if parent is not None:
            # ピッカーは最前面(WindowStaysOnTopHint)の窓で、子ダイアログはその帯に
            # 入らず裏に隠れることがある。こちらも最前面にして上に出す
            box.setWindowFlags(box.windowFlags() | Qt.WindowStaysOnTopHint)
        return box.exec() == QMessageBox.Yes

    def ask_sort(self, title: str, spec):
        """ソートのダイアログ。決めた並べ方か、取消なら None。"""
        dialog = SortDialog(self, title, spec, self.colors, self.list_font)
        return dialog.result_value if dialog.exec() == QDialog.Accepted else None

    def ask_compare(self, title: str, include_dirs: bool):
        """同名ファイル比較マークの条件。取消なら None。"""
        dialog = CompareDialog(self, title, include_dirs, self.colors, self.list_font)
        return dialog.result_value if dialog.exec() == QDialog.Accepted else None

    def ask_sync(self, plans, initial: int):
        """フォルダ同期コピーの確認。方向(0=左→右 / 1=右→左)か、取消なら None。"""
        dialog = SyncDialog(self, "フォルダ同期コピー", plans, initial,
                            self.colors, self.list_font)
        return dialog.result_value if dialog.exec() == QDialog.Accepted else None

    def ask_overlap(self):
        """既にマークがあるときの扱い。"clear" / "add" / None(取消)。"""
        box = QMessageBox(self)
        box.setWindowTitle("同名ファイル比較マーク")
        box.setText("既にマークがあります。")
        clear = box.addButton("クリアしてからマーク(&C)", QMessageBox.AcceptRole)
        add = box.addButton("重ねてマーク(&A)", QMessageBox.AcceptRole)
        cancel = box.addButton("取消", QMessageBox.RejectRole)
        box.setDefaultButton(clear)
        box.setEscapeButton(cancel)
        _mac_arrow_buttons(box)
        box.exec()
        clicked = box.clickedButton()
        if clicked is clear:
            return "clear"
        if clicked is add:
            return "add"
        return None

    # --- 写真の★(R のダイアログ・変更記録) ---
    def _reload_photo_config(self) -> None:
        """共通設定を読み直す(★の列の幅と★の範囲の段の目盛りも合わせる)。"""
        self.photo_config = photo_config.load_config()
        for pane in (self.left, self.right):
            pane.update_rating_col_width()
            pane.update_rating_bar()

    def _photo_metas_for(self, paths) -> list:
        """対象の今の★(読めていなければその場で読む。読めなければ None)。"""
        pane = self.active
        out = []
        for path in paths:
            meta = pane.photo_meta.get(photo_key(path))
            if meta is None:
                try:
                    meta = _read_photo_meta(path)
                except Exception:  # noqa: BLE001
                    meta = None
            out.append(meta)
        return out

    @staticmethod
    def _has_keyword(meta, name: str) -> bool:
        folded = name.casefold()
        return meta is not None and any(k.casefold() == folded for k in meta.keywords)

    @staticmethod
    def _predict_meta(meta, op):
        base = meta if meta is not None else photo_xmp.PhotoMeta()
        if op[0] == "rating":
            return photo_xmp.PhotoMeta(op[1], base.keywords, base.edits, base.description)
        name, on = op[1], op[2]
        kws = tuple(k for k in base.keywords if k.casefold() != name.casefold())
        return photo_xmp.PhotoMeta(base.rating, kws + ((name,) if on else ()),
                                   base.edits, base.description)

    def _get_photo_session(self):
        if self._photo_session is None:
            self._photo_session = photo_writer.open_session(self.photo_config)
        return self._photo_session

    def _close_photo_session(self) -> None:
        session, self._photo_session = self._photo_session, None
        if session is None:
            return
        try:
            session.close()
        except Exception:  # noqa: BLE001  閉じるときに止めない
            _log_exception("photoSessionClose")

    def _apply_photo_metas_all(self, metas: dict) -> None:
        for pane in (self.left, self.right):
            pane.apply_photo_metas(metas)
        self._update_preview_rating()

    def photo_write(self, paths, op, metas) -> None:
        """★・キーワードを裏のスレッドで書く。表示は先に変え、失敗したものは戻す。
        書き終えたらマークを解く(コピーの後と同じ)。"""
        session = self._get_photo_session()
        if session is None:
            self.log(f"写真の★: {EXIFTOOL_NOT_FOUND}")
            return
        keys = [photo_key(p) for p in paths]
        before = dict(zip(keys, metas))
        self._apply_photo_metas_all({k: self._predict_meta(m, op) for k, m in before.items()})
        pane = self.active
        if pane.marks:
            pane.marks.clear()          # model と同じ集合なので clear で解く
            pane.view.viewport().update()
            pane.update_footer()
            self.update_status_bar()
        self._photo_job_seq += 1
        job = self._photo_job_seq
        self._photo_jobs[job] = (op, before)
        bridge = self.bridge
        emit = self.safe_emit

        def worker():
            try:
                if op[0] == "rating":
                    results = session.set_rating(paths, op[1])
                else:
                    results = session.set_keyword(paths, op[1], op[2])
                payload = (job, results, "")
            except Exception as e:  # noqa: BLE001  何が来ても結果として返す
                payload = (job, None, f"{type(e).__name__}: {e}")
            emit(bridge.photo_written, payload)

        self.spawn_tracked(worker, "filer-photo-write")

    @staticmethod
    def _photo_done_text(op, count: int) -> str:
        if op[0] == "rating":
            n = op[1]
            if n > 0:
                return f"★{n} を {count} 枚に付けました"
            if n == 0:
                return f"★を {count} 枚から外しました"
            return f"削除候補（❌）を {count} 枚に付けました"
        if op[2]:
            return f"{op[1]} を {count} 枚に付けました"
        return f"{op[1]} を {count} 枚から外しました"

    def _on_photo_written(self, payload) -> None:
        try:
            job, results, error = payload
            op, before = self._photo_jobs.pop(job, (None, {}))
            if op is None:
                return
            if results is None:
                self._apply_photo_metas_all(before)     # 表示を戻す
                self.log(f"写真の★: 書けませんでした（{error}）")
                # ExifTool が落ちた・応答しないなら、次は起こし直す
                self._close_photo_session()
                return
            updates = {}
            ok = 0
            failed = []
            for r in results:
                key = photo_key(r.path)
                if r.ok:
                    ok += 1
                    updates[key] = r.after if r.after is not None \
                        else self._predict_meta(before.get(key), op)
                else:
                    failed.append(r)
                    updates[key] = before.get(key) if key in before else r.before
            self._apply_photo_metas_all(updates)
            text = f"写真の★: {self._photo_done_text(op, ok)}"
            if failed:
                text += f"（失敗 {len(failed)}：{failed[0].error or '理由が分かりません'}）"
            # 書けたはずなのに読み直すと違う(ExifTool が黙って捨てたタグなど)。表示は読み直した
            # 実際の値になっているので、気づけるよう理由を添える
            mismatched = [r for r in results if r.ok and getattr(r, "mismatch", None)]
            if mismatched:
                text += (f"（⚠ 読み直すと違う {len(mismatched)}枚："
                         f"{Path(mismatched[0].path).name} {mismatched[0].mismatch}）")
            self.log(text)
        except Exception:  # noqa: BLE001
            self.log(f"エラー: {_log_exception('photoWritten')}")

    def _on_photo_meta(self, payload) -> None:
        try:
            side, gen, items = payload
            self.pane(side).on_photo_meta(gen, items)
            self._update_preview_rating()
        except Exception:  # noqa: BLE001
            _log_exception("photoMeta")

    def _poll_photo_journal(self) -> None:
        """変更記録(PhotoCuller などが付けた★)を読み、一覧に出ている写真なら描き直す。"""
        try:
            self._apply_photo_journal_entries(
                self._photo_journal.read_new(exclude_pid=os.getpid()))
        except Exception:  # noqa: BLE001  タイマーから呼ぶ
            _log_exception("photoJournal")

    def _replay_photo_journal(self) -> None:
        """起動時のなめ読み: 変更記録を先頭から読み直し、閉じている間に付いた★を反映する。

        通常の読み取りは今の末尾からなので、あっふを閉じている間に PhotoCuller などが
        付けた★は取りこぼす。書き込みは更新日時を元に戻すため、stat の照合でも
        気付けず、永続キャッシュに古い★が残ってしまう。そこで起動時に1回だけ、
        .old に回った分も含めて先頭から読み、写真ごとに最後の記録を当てる
        （件数が多いと重いので、写真ごとに最後の1件へ畳んでから反映する）。
        以後は通常の1秒ごとの読み取りが続く。

        記録の読み込みと永続キャッシュへの書き込み(写真ごとの stat と DB)は読み取り
        スレッドで行い、一覧への反映だけ UI スレッドで行う(以前は UI スレッドで全部
        やっていて、記録が多いと起動直後に画面が数秒止まった。2026-11-27、見張りで判明)。"""
        base = self._photo_journal.path
        pid = os.getpid()

        def work():
            try:
                entries = []
                for path in (base + ".old", base):
                    reader = photo_writer.JournalReader(path, from_start=True)
                    entries += reader.read_new(exclude_pid=pid)
                latest: dict = {}
                for e in entries:
                    prev = latest.get(e["path"])
                    if (prev is not None and not isinstance(e.get("description"), str)
                            and isinstance(prev.get("description"), str)):
                        # 旧形式の記録（メモ欄が無い）が新しいときは、直前のメモを引き継ぐ
                        e = {**e, "description": prev["description"]}
                    latest[e["path"]] = e
                if latest:
                    metas = self._journal_metas(list(latest.values()))
                    if metas:
                        self.bridge.journal_replayed.emit(metas)
            except Exception:  # noqa: BLE001  起動時の付属処理(窓が閉じた後の RuntimeError も含む)
                _log_exception("photoJournalReplay")

        threading.Thread(target=work, daemon=True, name="filer-journal-replay").start()

    def _on_journal_replayed(self, metas) -> None:
        """再生の結果を一覧へ当てる(UI スレッド)。"""
        try:
            self._apply_photo_metas_all(metas)
        except Exception:  # noqa: BLE001
            _log_exception("photoJournalReplayApply")

    def _apply_photo_journal_entries(self, entries) -> None:
        """変更記録の行を、一覧（出ている写真）と永続キャッシュへ反映する。"""
        metas = self._journal_metas(entries)
        if metas:
            self._apply_photo_metas_all(metas)

    def _journal_metas(self, entries) -> dict:
        """変更記録の行を永続キャッシュへ書き、{キー: PhotoMeta} を返す(どのスレッドからでも)。"""
        metas = {}
        cache = _get_photo_metacache()
        for e in entries:
            rating = e.get("rating")
            if isinstance(rating, bool) or not isinstance(rating, int):
                continue
            kws = e.get("keywords")
            kws = tuple(k for k in kws if isinstance(k, str)) if isinstance(kws, list) else ()
            edits = None
            if isinstance(e.get("edits"), dict):
                edits = photo_metacache._text_to_edits(json.dumps(e["edits"]))
            desc = e.get("description")
            if not isinstance(desc, str):
                # 旧形式の記録（メモ欄が無い）では、覚えているメモを消さない
                old = cache.get(e["path"])
                desc = old.description if old is not None else ""
            meta = photo_xmp.PhotoMeta(max(-1, min(5, rating)), kws, edits, desc)
            metas[photo_key(e["path"])] = meta
            # 変更記録で分かった★は永続キャッシュにも反映する(書き込みは更新日時を
            # 戻すので、stat の照合だけでは古い値のまま当たってしまう)
            try:
                cache.update(e["path"], meta)
            except Exception:  # noqa: BLE001  キャッシュは付属。失敗しても反映は続ける
                pass
        return metas

    def _update_preview_rating(self) -> None:
        """画像ビュア(F3)の隅の★を、表示中の1枚に合わせる。"""
        widget = getattr(self, "preview_widget", None)
        if not getattr(self, "preview_on", False) or widget is None:
            return
        pane = self.active
        entry = pane.cursor_entry()
        text, color, background = "", self.colors["rating_other"], None
        if pane.archive is None and pane.is_photo_entry(entry):
            path = pane.entry_path(entry)
            key = photo_key(path)
            if pane.photo_meta.get(key) is None:
                try:
                    pane.photo_meta[key] = _read_photo_meta(path)
                except Exception:  # noqa: BLE001
                    pane.photo_meta[key] = None
            meta = pane.photo_meta.get(key)
            if meta is not None:
                text, color, background = self.rating_viewer_text(meta)
        widget.set_rating_text(text, color, background)

    def rating_viewer_text(self, meta):
        """ビュア右上の★: (文字, 字の色, 地の色)。一覧のバッジと同じ色で、文字は
        絵文字＋正式名(「🖼️ フォトフレーム用 ✓」)。未選別なら ☆。"""
        cfg = self.photo_config
        kws = cfg.get("keywords") or []
        done = bool(kws) and kws[0]["name"] in meta.keywords
        badge = photo_config.rating_badge(meta.rating, cfg)
        if badge is None:
            text = "☆"
        else:
            name = "削除候補" if meta.rating == -1 else photo_config.rating_name(meta.rating, cfg)
            text = f"{badge[0]} {name}".strip()
        if done:
            text += f" {RATING_DONE_MARK}"
        if getattr(meta, "edits", None):
            text += " ✂"      # 補正あり（プレビューにも当てて出す）
        key = rating_color_key(meta.rating)
        return text, self.colors[key], self.colors[f"{key}_bg"]

    def build_menu(self, title: str, items, panel=None):
        """文字キーは選択のみ・Enter で実行する小さなメニューを組む。(_ChooserMenu, {QAction: 値})。

        items は (文字, 表示, 値) か (文字, 表示, 値, チェック状態)。チェック状態を渡した
        項目はチェック付きで出す(Shift+Z の ON/OFF)。None は区切り線。先頭の項目を選んだ
        状態にしておく(開いてすぐ Enter で先頭が実行できるように)。

        panel を渡すと、拡張子別メニューの見た目になる(filer_look.paint_panel)。
        panel = {"title": 対象の名前, "accent": 帯の色, "info": 2行目, "image": 小さな絵の元,
        "glyph": 絵の名前}。items に文字列を入れると、見出し付きの区切りになる。"""
        if panel is None:
            menu = _ChooserMenu(self)
            menu.setStyleSheet(_menu_style_sheet(self.colors))
        else:
            menu = _PanelMenu(self, self.colors, panel["accent"])
            menu.setStyleSheet(filer_look.panel_style(self.colors, panel["accent"]))
            menu.setMinimumWidth(340)
            menu.addAction(self._menu_widget_action(
                menu, filer_look.PanelHeader(panel, self.colors)))
        menu.setTitle(title)
        chosen = {}
        used = set()
        for item in items:
            if item is None or isinstance(item, str):
                menu.addSeparator().setProperty("filer_heading", item or "")
                continue
            key, label, value = item[:3]
            alias = ""
            if panel is not None:
                # 同じ文字が重なったら、後の項目には空いている文字を付ける。元の文字を
                # 続けて押して次へ進む操作も残す(alias)。
                if key.upper() in used:
                    alias = key.upper()
                    key = filer_extmenu.suggest_key(label, used | panel.get("keys", set()))
                used.add(key.upper())
            action = menu.addAction(f"&{key}:{label}")
            action.setProperty("filer_menu_key", key)
            action.setProperty("filer_menu_alias", alias)
            action.setProperty("filer_label", label)
            if panel is not None:
                action.setProperty("filer_glyph", filer_look.menu_glyph(value))
            if len(item) > 3:
                action.setCheckable(True)
                action.setChecked(bool(item[3]))
            chosen[action] = value
        first = next((a for a in menu.actions() if a.isEnabled() and not a.isSeparator()), None)
        if first is not None:
            menu.setActiveAction(first)
        if panel is not None:
            menu.addAction(self._menu_label_action(
                menu, "文字で選択　Enter 実行　Esc 閉じる",
                f"color: {self.colors['footer_text']}; padding: 6px 12px 2px 12px; font-size: 9pt;"))
        return menu, chosen

    def _menu_label_action(self, menu, text: str, style: str):
        """メニューの中に置く、選べない1行(案内)。"""
        label = QLabel(text)
        label.setStyleSheet(style)
        return self._menu_widget_action(menu, label)

    def _menu_widget_action(self, menu, widget):
        from PySide6.QtWidgets import QWidgetAction

        action = QWidgetAction(menu)
        action.setDefaultWidget(widget)
        action.setProperty("filer_panel_widget", True)
        action.setEnabled(False)       # 矢印キーの移動で止まらない・選べない
        return action

    def _menu_pos(self):
        view = self.active.view
        rect = view.visualRect(view.currentIndex())
        return view.viewport().mapToGlobal(
            rect.bottomLeft() if rect.isValid() else view.rect().center())

    def _exec_menu(self, menu, chosen):
        first = menu.activeAction()
        # 出した直後にも選び直す。popup の中で選択が外れる版の Qt があっても先頭に戻るように。
        if first is not None:
            QTimer.singleShot(0, lambda: menu.setActiveAction(first) if menu.isVisible() else None)
        pos = self._menu_pos()
        if isinstance(menu, _PanelMenu):
            # 大きさは出してみないと分からないので、先に決めさせる
            menu.ensurePolished()
            pos = self._panel_pos(pos, menu.sizeHint())
        return chosen.get(menu.exec(pos))

    def _panel_pos(self, pos, size):
        """拡張子別メニューの位置。操作している側の窓の中(filer_look.inside_pane)。"""
        screen = self.screen() or QGuiApplication.primaryScreen()
        pane = self.active
        view = pane.view
        row = view.visualRect(view.currentIndex())
        if row.isValid():
            row.moveTopLeft(view.viewport().mapToGlobal(row.topLeft()))
        else:
            row = QRect(pos, pos)
        rect = QRect(pane.mapToGlobal(QPoint(0, 0)), pane.size())
        return QPoint(*filer_look.inside_pane(
            row, rect, size, screen.availableGeometry()))

    def choose_menu(self, title: str, items, panel=None):
        """文字キーは選択のみ・Enter で実行する小さなメニュー。選んだ値か None。
        panel を渡すと拡張子別メニューの見た目になる(build_menu 参照)。"""
        menu, chosen = self.build_menu(title, items, panel)
        return self._exec_menu(menu, chosen)

    def choose_menu_deletable(self, title: str, items):
        """choose_menu の Del 付き。("choose", 値) か、Del を押した項目の ("delete", 値)。
        何も選ばなければ ("choose", None)。"""
        menu, chosen = self.build_menu(title, items)
        menu.deletable = True
        value = self._exec_menu(menu, chosen)
        if menu.delete_action is not None:
            return "delete", chosen.get(menu.delete_action)
        return "choose", value

    def ask_everything(self, text: str, scope_all: bool):
        """Everything 検索の入力窓。(検索語, 全体から探すか) か、取消なら None。"""
        dialog = QDialog(self)
        dialog.setWindowTitle("Everything 検索")
        layout = QVBoxLayout(dialog)
        label = QLabel("探す名前（空白区切りで AND・\"...\" で語句・ext:pdf など Everything の書き方）")
        layout.addWidget(label)
        edit = QLineEdit(text)
        edit.selectAll()
        layout.addWidget(edit)
        check = QCheckBox("全体から探す(&A)（オフならアクティブ窓のフォルダより下だけ）")
        check.setChecked(bool(scope_all))
        layout.addWidget(check)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        edit.setFocus()
        if dialog.exec() != QDialog.Accepted:
            return None
        return edit.text(), check.isChecked()

    def ask_name_search(self, text: str, mode: str):
        """名前で検索の入力窓。(検索語, 一致方式) か、取消なら None。

        一致方式はラジオボタン(部分一致／完全一致／正規表現)。正規表現が不正なら
        窓の中に知らせて閉じない。"""
        dialog = QDialog(self)
        dialog.setWindowTitle("名前で検索")
        layout = QVBoxLayout(dialog)
        label = QLabel("探す名前（部分一致は空白区切りで AND）")
        layout.addWidget(label)
        edit = QLineEdit(text)
        edit.selectAll()
        layout.addWidget(edit)
        radios = {}
        for value, caption in (("partial", "部分一致(&P)"),
                               ("exact", "完全一致(&E)"),
                               ("regex", "正規表現(&R)")):
            radio = QRadioButton(caption)
            radio.setChecked(value == mode)
            radios[value] = radio
            layout.addWidget(radio)
        error = QLabel("")
        error.setStyleSheet("color: #c00000;")
        layout.addWidget(error)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)

        def chosen_mode():
            for value, radio in radios.items():
                if radio.isChecked():
                    return value
            return "partial"

        def try_accept():
            if chosen_mode() == "regex":
                try:
                    core.build_name_matcher(edit.text(), "regex")
                except ValueError as e:
                    error.setText(str(e))
                    return
            dialog.accept()

        buttons.accepted.connect(try_accept)
        edit.setFocus()
        if dialog.exec() != QDialog.Accepted:
            return None
        return edit.text(), chosen_mode()


# ---------------------------------------------------------------
# 小さなダイアログ(ソート / 同名ファイル比較マーク)
# ---------------------------------------------------------------
class _KeyDialog(QDialog):
    """キーだけで操る小さなダイアログの土台。行は QLabel で並べ、カーソル行を色で示す。

    Qt の既定のキー操作(Tab のフォーカス移動・Enter の既定ボタン)は使わないので、
    event() で KeyPress を先に取る。スロット内の例外で落ちないよう、ここで必ず受ける。"""

    def __init__(self, parent, title, colors, font):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.colors = colors
        self.result_value = None
        self.setObjectName("filerDialog")
        border = colors.get("dialog_border", "#4a5a8a")
        self.setStyleSheet(
            f"#filerDialog {{ background-color: {colors['background']};"
            f" border: 1px solid {border}; }}")
        self._font = font
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(10, 10, 10, 10)
        self._layout.setSpacing(3)
        self.row = 0

    def add_label(self, text="", hint=False, rich=False) -> QLabel:
        label = QLabel(text)
        label.setFont(self._font)
        label.setTextFormat(Qt.RichText if rich else Qt.PlainText)
        color = self.colors["footer_text"] if hint else self.colors["text"]
        label.setStyleSheet(f"color: {color}; padding: 3px 8px;")
        self._layout.addWidget(label)
        return label

    def paint_rows(self, rows, framed=None) -> None:
        """rows は [(QLabel, 文字列)]。カーソル行は背景色と左端の縦線、framed の行は
        枠で示す(あふｗのソートで「いまの種類」に枠が付くのと同じ)。"""
        c = self.colors
        for index, (label, text) in enumerate(rows):
            label.setText(text)
            style = f"color: {c['text']}; padding: 3px 8px;"
            if index == self.row:
                style += f" background-color: {c['dialog_cursor']};"
            border = c["header_active"] if index == framed else "transparent"
            style += f" border: 1px solid {border};"
            if index == self.row:
                style += f" border-left: 3px solid {c.get('cursor', '#00ffff')};"
            label.setStyleSheet(style)

    def options_html(self, labels, chosen) -> str:
        """選択肢の並び(リッチテキスト)。選んでいるものに色の帯を付ける。

        〔〕で囲う書き方だと、等幅でないフォントでは選択を動かすたびに幅が
        ずれて行が揺れる。帯なら幅が変わらない。"""
        import html as _html

        parts = []
        for i, label in enumerate(labels):
            text = _html.escape(str(label))
            if i == chosen:
                parts.append(
                    f'<span style="background-color: {self.colors["dialog_cursor"]};'
                    f' color: {self.colors["text"]}">&nbsp;{text}&nbsp;</span>')
            else:
                parts.append(f"&nbsp;{text}&nbsp;")
        return " ".join(parts)

    @staticmethod
    def check_mark(on) -> str:
        """チェックの印。ASCII の [x] / [ ] より一目で分かる字を使う。"""
        return "☑" if on else "☐"

    def event(self, event):
        if event.type() == QEvent.KeyPress:
            try:
                self.on_key(event)
            except Exception:  # noqa: BLE001
                _log_exception("dialog key")
            return True
        return super().event(event)

    def on_key(self, event) -> None:  # 派生側で書く
        pass

    @staticmethod
    def letter_of(event) -> str:
        key = int(event.key())
        return chr(key) if int(Qt.Key_A) <= key <= int(Qt.Key_Z) else ""


class SortDialog(_KeyDialog):
    """あふｗの「ソート」。↑↓で種類、←→/Tab で昇順・降順、G/C でチェック、
    先頭文字(N/F/E/S/T/A/X)を押すと即決定(あふｗと同じ)、Enter でも決定、Esc で取消。"""

    def __init__(self, parent, title, spec, colors, font):
        super().__init__(parent, title, colors, font)
        self.spec = core.normalize_sort(spec)
        self.kind_labels = [self.add_label() for _ in core.SORT_KINDS]
        self.order_label = self.add_label(rich=True)
        self.check_labels = [self.add_label(), self.add_label()]
        self.add_label("↑↓:選択  ←→/Tab:昇降  Enter:決定  Esc:取消", hint=True)
        self.row = core.SORT_KINDS.index(self.spec["kind"])
        self.refresh()

    def refresh(self) -> None:
        letters = {v: k for k, v in core.SORT_SHORTCUTS.items()}
        rows = [(label, f"{letters[kind]}: {core.SORT_LABELS[kind]}")
                for label, kind in zip(self.kind_labels, core.SORT_KINDS)]
        self.paint_rows(rows, framed=core.SORT_KINDS.index(self.spec["kind"]))
        order = self.options_html(["昇順", "降順"], 1 if self.spec["descending"] else 0)
        self.order_label.setText(f"順序:  {order}")
        self.check_labels[0].setText(
            f"{self.check_mark(self.spec['dirs_first'])} G: フォルダを上に集める")
        self.check_labels[1].setText(
            f"{self.check_mark(self.spec['ignore_case'])} C: 大文字小文字区別無し")

    def _decide(self, kind) -> None:
        self.spec["kind"] = kind
        self.result_value = dict(self.spec)
        self.accept()

    def on_key(self, event) -> None:
        key = event.key()
        letter = self.letter_of(event)
        if key == Qt.Key_Escape:
            self.reject()
            return
        if key in (Qt.Key_Return, Qt.Key_Enter):
            self._decide(core.SORT_KINDS[self.row])
            return
        if key in (Qt.Key_Up, Qt.Key_Down):
            step = -1 if key == Qt.Key_Up else 1
            self.row = (self.row + step) % len(core.SORT_KINDS)
        elif key in (Qt.Key_Left, Qt.Key_Right, Qt.Key_Tab, Qt.Key_Backtab):
            self.spec["descending"] = not self.spec["descending"]
        elif letter == "G":
            self.spec["dirs_first"] = not self.spec["dirs_first"]
        elif letter == "C":
            self.spec["ignore_case"] = not self.spec["ignore_case"]
        elif letter in core.SORT_SHORTCUTS:
            # 文字キーは押した時点で決定(あふｗと同じ。本人の指定で即時反映)。
            self._decide(core.SORT_SHORTCUTS[letter])
            return
        self.refresh()


class CompareDialog(_KeyDialog):
    """あふｗの「同名ファイル比較マーク」の条件。↑↓で行、←→で選択肢、Space でチェック、
    A/N/S/T/E は条件プリセットの選択だけ、Enter で決定、Esc で取消。
    Shift を押しながら決定するとマークを外す。"""

    ROW_SIZE, ROW_TIME, ROW_DIRS, ROW_EXT = range(4)

    def __init__(self, parent, title, include_dirs, colors, font):
        super().__init__(parent, title, colors, font)
        self.size_index = core.SIZE_CHOICES.index("any")
        self.time_index = core.TIME_CHOICES.index("any")
        self.include_dirs = bool(include_dirs)
        self.add_label("E:除拡  A:全同  N:全異  S:大同  T:時同", hint=True)
        # 先頭2行は選択肢を色の帯で示すのでリッチテキスト(空白は全角で揃える)
        self.rows = [self.add_label(rich=True), self.add_label(rich=True),
                     self.add_label(), self.add_label()]
        self.add_label("Shift を押しながら決定するとマークを外す", hint=True)
        self.refresh()

    def refresh(self) -> None:
        texts = [
            "サイズ　　　　　" + self.options_html(core.SIZE_LABELS, self.size_index),
            "タイムスタンプ　" + self.options_html(core.TIME_LABELS, self.time_index),
            f"{self.check_mark(self.include_dirs)} フォルダ同士も同名があればマーク",
            "除：拡張子（[大時]比較無効）",
        ]
        self.paint_rows(list(zip(self.rows, texts)))

    def _decide(self, size, time_, strip_ext, unmark) -> None:
        self.result_value = {"size": size, "time": time_, "include_dirs": self.include_dirs,
                             "strip_ext": strip_ext, "unmark": unmark}
        self.accept()

    def on_key(self, event) -> None:
        key = event.key()
        shift = bool(event.modifiers() & Qt.ShiftModifier)
        letter = self.letter_of(event)
        if key == Qt.Key_Escape:
            self.reject()
            return
        if key in (Qt.Key_Return, Qt.Key_Enter):
            self._decide(core.SIZE_CHOICES[self.size_index], core.TIME_CHOICES[self.time_index],
                         self.row == self.ROW_EXT, shift)
            return
        if letter in core.COMPARE_SHORTCUTS:
            # 文字キーは条件プリセットの選択だけ。決定は Enter(メニューと同じ作法)。
            # 除拡張子は「最下行を選んで決定したか」で表すので、プリセットに
            # 合わせてカーソル行も動かす(外すプリセットなら最下行から離す)。
            size, time_, strip_ext = core.COMPARE_SHORTCUTS[letter]
            self.size_index = core.SIZE_CHOICES.index(size)
            self.time_index = core.TIME_CHOICES.index(time_)
            if strip_ext:
                self.row = self.ROW_EXT
            elif self.row == self.ROW_EXT:
                self.row = self.ROW_SIZE
            self.refresh()
            return
        if key in (Qt.Key_Up, Qt.Key_Down):
            self.row = (self.row + (-1 if key == Qt.Key_Up else 1)) % len(self.rows)
        elif key in (Qt.Key_Left, Qt.Key_Right):
            step = -1 if key == Qt.Key_Left else 1
            if self.row == self.ROW_SIZE:
                self.size_index = (self.size_index + step) % len(core.SIZE_CHOICES)
            elif self.row == self.ROW_TIME:
                self.time_index = (self.time_index + step) % len(core.TIME_CHOICES)
        elif key == Qt.Key_Space:
            self.include_dirs = not self.include_dirs
        self.refresh()


class SyncDialog(_KeyDialog):
    """フォルダ同期コピー(Shift+W)の確認。方向を ←→ で選ぶだけ(選択は選択、
    実行は Enter。メニューと同じ作法)。削除はしないことと、両方にある
    フォルダの中身は対象外であることを、押す前にここで明示する。"""

    LABELS = ("左 → 右", "右 → 左")

    def __init__(self, parent, title, plans, initial, colors, font):
        super().__init__(parent, title, colors, font)
        # plans は [(送るエントリ, 合計バイト, フォルダ件数)] × 2(0=左→右、1=右→左)
        self.plans = plans
        self.index = 1 if initial else 0
        # 方向の行は選択肢を色の帯で示すのでリッチテキスト
        self.rows = [self.add_label(rich=True), self.add_label()]
        self.add_label("削除はしません。両方にあるフォルダの中身は対象外です", hint=True)
        self.add_label("Enter: コピー実行  Esc: 取消", hint=True)
        self.refresh()

    def refresh(self) -> None:
        entries, total, dirs = self.plans[self.index]
        options = self.options_html(self.LABELS, self.index)
        if entries:
            detail = (f"送るもの     {len(entries)}件"
                      f"（合計 {core.format_bytes(total)}、うちフォルダ {dirs}件）")
        else:
            detail = "送るもの     ありません（差分なし）"
        self.paint_rows([(self.rows[0], "方向　　　　　　" + options),
                         (self.rows[1], detail)])

    def on_key(self, event) -> None:
        key = event.key()
        if key == Qt.Key_Escape:
            self.reject()
            return
        if key in (Qt.Key_Return, Qt.Key_Enter):
            self.result_value = self.index
            self.accept()
            return
        if key in (Qt.Key_Left, Qt.Key_Right):
            self.index = 1 - self.index
            self.refresh()


# ---------------------------------------------------------------
# 起動
# ---------------------------------------------------------------
ERROR_ALREADY_EXISTS = 183
_mutex_handle = None


def acquire_single_instance() -> bool:
    """先着なら True。既に開いていれば False(CLAUDE.md「単一起動の判定」)。"""
    global _mutex_handle
    if sys.platform == "darwin":
        return filer_shell.acquire_single_instance(filer_launch.MUTEX_NAME)
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
        kernel32.CreateMutexW.restype = wintypes.HANDLE
        handle = kernel32.CreateMutexW(None, False, filer_launch.MUTEX_NAME)
        already = ctypes.get_last_error() == ERROR_ALREADY_EXISTS
    except OSError:
        return True  # 判定できないなら起動を通す
    if not handle:
        return True
    if already:
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL
        kernel32.CloseHandle(handle)
        return False
    _mutex_handle = handle
    return True


def release_single_instance() -> None:
    """握っているミューテックスを手放す(再起動で後継に譲るため)。"""
    global _mutex_handle
    if sys.platform == "darwin":
        filer_shell.release_single_instance()
        return
    if not _mutex_handle:
        return
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL
        kernel32.CloseHandle(_mutex_handle)
    except OSError:
        pass
    _mutex_handle = None


def _startup_path(argv) -> str | None:
    """起動引数で渡されたフォルダ(filer_launch.spawn(path) から)。
    フォルダでなければ None(＝前回の状態で開く)。"""
    if argv and os.path.isdir(argv[0]):
        return argv[0]
    return None


def _apply_taskbar_identity(window) -> None:
    """ピン留めされても、あっふ のアイコンと起動コマンドで戻れるように
    窓へ再起動情報を書く。icons/affx.ico はピンが参照する実ファイルで、
    無ければ描画して置く(失敗しても起動は続ける)。"""
    try:
        icon_path = Path(__file__).resolve().parent / "icons" / "affx.ico"
        blob = affx_icon.ico_bytes()
        if not icon_path.exists() or icon_path.read_bytes() != blob:
            # 無い、または中身が古い(作り方が変わった)ときは作り直す
            icon_path.write_bytes(blob)
        command = (f'"{pythonw_executable()}" '
                   f'"{Path(__file__).resolve()}"')
        filer_shell.set_taskbar_identity(
            int(window.winId()), "traytools.affx", command,
            str(icon_path), "あっふ")
    except Exception:  # noqa: BLE001
        _log_exception("taskbar")


STALL_LOG_PATH = Path(__file__).resolve().parent / "filer_stall.log"
STALL_LIMIT_S = 1.0
STALL_C_LIMIT_S = 2.0


def _start_stall_watchdog(app) -> None:
    """画面が STALL_LIMIT_S 秒以上止まったら、全スレッドの今の処理を filer_stall.log に残す。
    (キーが一切効かなくなる固まりの原因を、起きたあとで追えるようにする。再現しない
    固まり用。UI スレッドが 0.2 秒ごとに時刻を更新し、別スレッドがそれを見張る。)"""
    import faulthandler

    beat = [time.monotonic()]
    # Python の見張りは、画面側が GIL を握ったまま止まると自分も動けず、止まりが終わった後で
    # 書こうとしても拍が更新済みで見逃す。faulthandler の dump_traceback_later は C の
    # スレッドで動くので、GIL に関係なく、拍が途絶えて STALL_C_LIMIT_S 秒たてば書ける。
    try:
        c_log = open(STALL_LOG_PATH, "a", encoding="utf-8")
    except OSError:
        c_log = None

    def on_beat():
        beat[0] = time.monotonic()
        if c_log is not None:
            faulthandler.dump_traceback_later(STALL_C_LIMIT_S, file=c_log)   # 掛け直し

    timer = QTimer(app)
    timer.timeout.connect(on_beat)
    timer.start(200)
    app._stall_timer = timer       # 持っておかないと消える

    def watch():
        try:
            log = open(STALL_LOG_PATH, "a", encoding="utf-8")
        except OSError:
            return
        dumped = 0.0
        while True:
            time.sleep(0.25)
            last = beat[0]
            if time.monotonic() - last < STALL_LIMIT_S:
                continue
            if dumped == last:
                continue            # この停止は記録済み(止まっている間は1回だけ)
            dumped = last
            try:
                log.write(f"\n===== {datetime.now():%Y-%m-%d %H:%M:%S} 画面が "
                          f"{STALL_LIMIT_S:.0f} 秒以上止まっています =====\n")
                log.flush()
                faulthandler.dump_traceback(file=log, all_threads=True)
                log.flush()
            except Exception:  # noqa: BLE001  見張りが原因で落とさない
                pass

    threading.Thread(target=watch, daemon=True, name="filer-stall-watch").start()


def main() -> int:
    # タスクバーで pythonw の汎用アプリとしてまとめられ、汎用アイコンの
    # ままになるのを防ぐ。専用のアプリ ID を名乗ると窓のアイコンが勝つ。
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
            "traytools.affx")
    except Exception:  # noqa: BLE001  名乗れなくても起動は続ける
        pass
    # 窓を最初から RHI 描画にしておく。しないと、HTML のブラウザ表示(WebEngine の OpenGL 系部品)
    # を初めて足したとき Qt が窓そのものを作り直し、画面が 0.2 秒ほど消える(2026-11-28 実測。
    # 起動時に先読みする方式は起動時にちらつくうえ、メモリも常駐するので採らなかった)。
    os.environ.setdefault("QT_WIDGETS_RHI", "1")
    app = QApplication(sys.argv)
    if sys.platform == "darwin":
        core.COMMAND_SHORT_NAMES.update({"open_shell": "Terminal", "open_explorer": "Finder"})
        filer_shell.scale_fonts_like_windows()  # 字を Windows と同じ大きさに(docs/mac-port.md)
        _mac_arrow_buttons()  # ダイアログのボタンを左右キーで切り替える(全ダイアログ共通)
        _mac_ctrl_fold()      # 実 Control キーをどの窓でも Ctrl として扱う
    # 窓とタスクバーのアイコン(本家 AfxW 風のドット明朝。affx_icon が持つ)。
    app.setWindowIcon(affx_icon.qicon())
    if sys.platform == "darwin":
        filer_shell.set_dock_icon()  # Dock のロケット(Python)をあっふの絵に(setWindowIcon の後でないと上書きされる)
    start_path = _startup_path(sys.argv[1:])
    if not acquire_single_instance():
        # 先客が居る。前面に出してもらって引き返す。フォルダ指定があれば
        # 前面化ではなく、そのフォルダへの移動として届ける。
        try:
            if start_path is not None:
                filer_launch.send_navigate(start_path)
            else:
                filer_launch.send_show()
        except Exception:  # noqa: BLE001
            _log_exception("send_show")
        return 0
    try:
        app_settings = settings_module.load_settings()
        window = FilerWindow(app_settings, str(settings_module.SETTINGS_PATH))
        if sys.platform == "darwin":
            filer_shell.apply_windows_chrome(window)  # 仕切りを Windows と同じ色に(docs/mac-port.md)
        window.listen()
        if window._start_maximized:
            window.showMaximized()
        else:
            window.show()
        window.start()
        if start_path is not None:
            # 復元の読み込みより後に始めるので、指定のフォルダが勝つ
            # (古い読み込み結果は request の番号で捨てられる)。
            window.jump_to(start_path)
        _apply_taskbar_identity(window)
        window.bring_to_front()
        _start_stall_watchdog(app)
    except Exception:  # noqa: BLE001
        _log_exception("open")
        return 1
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
