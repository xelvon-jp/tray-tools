# editor/window.py
# テキストエディタの窓。土台は QPlainTextEdit(editor/text_edit.py の
# TextEdit)、独立した QMainWindow。
#
# 第1段の範囲(仕様 docs/work-tools/spec.md 案B):
#   開く / 新規 / 上書き保存 / 名前を付けて保存(文字コードと改行は
#   開いたときのものを守り、変換は利用者が選んだときだけ)、
#   検索(次へ・前へ)、選択範囲を AI に投げる(copilot_io 経由)。
#
# 第2段の土台(同じく案B):
#   矩形選択は rect_edit の共用部品(text_edit 経由。こちらの矩形は
#   行を足せる)。マクロは「命令の列」の記録・再生(editor/macros.py)。
#   編集の操作は命令層(execute_command)を通し、キー割り当てと
#   マクロの再生が同じ命令を呼ぶ。F4 は直前の命令の繰り返し。
#   行の並べ替え・重複行の削除・選んだ範囲の変換(全角・半角と
#   大文字・小文字。editor/convert.py)も命令として載っている。
#
# 実機フィードバック(2026-11-13)で足したもの:
#   行番号、リボン風ツールバー、左ペイン(アウトラインのツリー＋下部の
#   ファイル情報)、フォントの既定(MS Gothic)と Ctrl+ホイールでの
#   大きさ変更、星印の行の強調表示、アウトライン・強調の正規表現の
#   設定ダイアログ、行末まで切り取り(Ctrl+K、命令 cut_to_end)。
#
# 第3段で足したもの:
#   正規表現の検索・置換(命令 replace_next / replace_all。実処理は
#   editor/rxfind.py が別プロセスで回す。固まる式でも窓は止まらない)、
#   フォルダ内の横断検索(grep。editor/grep.py と grep_dialog.py)、
#   文書内のすべて検索(ヒットした行の一覧から飛ぶ。editor/findall.py
#   と findall_dialog.py。検索バーの語と条件を引き継いで開く)、
#   不可視文字の表示・現在行の強調・太いカーソル・配色プリセット
#   (editor/colors.py。「秀丸風」あり)、外部で変更されたファイルの
#   監視(QFileSystemWatcher)と再読み込みの提案。
# 保存まわりの安全策(同じく第3段):
#   書き込みは原子的で、直前の内容は .bak に控える(document.py)。
#   開いた後に外部で変わっていたら、上書きの前に確認する。保存先の
#   文字コードで書けない文字があれば、化けを承知で書くか確認する。
#   改行が混在する文書は、開いたときに知らせる。混在していない文書
#   はその改行のまま保存し、混在した文書は明示的な保存(上書き保存・
#   名前を付けて保存)のときに3択(混在のまま／CRLF に統一／LF に
#   統一)で聞く(Nagato の決定、2026-11-13)。ダイアログ無しの書き
#   込み(save_to の直接呼び出し、grep して置換の一括書き込み、
#   セッションの控え)では聞かない。
# 表示の状態とフォントと正規表現は settings の editor 節に保存され、
# 呼び側が on_settings_change で受けて update_settings_section する。
#
# 最近使ったファイル(2026-11-13): 開いたファイルを editor 節の
# recent_files に新しい順で最大20件覚え、ファイルメニューの
# サブメニューから開き直せる。同じファイルは先頭へ繰り上げる。
# 無くなったファイルは、選んだときに静かに失敗して履歴から外す。
# 無題の新規文書は履歴に入れない(名前を付けて保存したら入る)。
#
# 編集マーク(2026-11-13): 開いて(または保存して)から編集した行は、
# 行番号の色が変わる(配色の line_number_edited_foreground)。
# マークの保持と追随は本文(text_edit)が行い、窓は開いた直後と
# 保存した直後に消して基準にする。次の編集行・前の編集行への
# 移動は命令(next_edited_line / prev_edited_line、既定は
# F2 / Ctrl+F2)で、端では反対側へ回る。
#
# ブックマーク(2026-11-13): 行に印を付けると、行番号のわきに ● が
# 出る(配色の line_number_bookmark_foreground)。印の保持と追随は
# 本文(text_edit)が編集マークと同じ作法で行い、窓は文書を開いた
# 直後と新規の直後だけ消す(保存では消えない。ファイルには保存
# しない、開いている間だけの印)。付け外し・次・前への移動は命令
# (toggle_bookmark / next_bookmark / prev_bookmark、既定は
# Ctrl+F7 / Ctrl+F8 / Ctrl+Shift+F8。F7 / F8 は秀丸に合わせて
# 切り取り・コピーが使う)、一覧は bookmark_dialog の窓(既定は
# Ctrl+Shift+B)から選んで飛ぶ。
#
# タブ＋メモ帳式セッション(2026-11-13): ファイルは窓の中のタブ
# として開く(ファイルごとに新しい窓は出さない)。文書ごとの表示と
# 状態は editor/document_view.py の DocumentView が持ち、窓は
# 「今のタブ」を _edit / _doc 等のプロパティで指す。編集した内容は
# 控え(ドラフト)を自動で取り続け(editor/session.py。置き場は
# %LOCALAPPDATA%\traytools\editor_session.json で、リポジトリの外)、
# ファイル自体は明示的に保存するまで書き換わらない。窓やタブを
# 閉じるとき「保存しますか」は出さず、次に開くと前回のタブ・
# 未保存の内容・カーソル位置がそのまま戻る(無題も同じ)。控えが
# 常に取れているので、未保存のタブは再起動の妨げに数えない
# (restart_loss_count)。先にあった間隔式の自動保存(間隔が来たら
# 実ファイルへ書く形)は、この方式に置き換えて取り除いた。
#
# 閉じたタブを開き直す(2026-11-14): タブを閉じると、そのタブの
# 状態を直近10件まで別の小さな控え(editor_closed_tabs.json)に
# 残し、Ctrl+Shift+T で直近に閉じたものから順に開き直せる。
# 再起動しても残る。ファイルが外で消えていれば、控えの内容を
# 無題の文書として開き直す。同じファイルが既に開いている場合は、
# そのタブを前に出す(控えだけが持つ未保存の編集があるときは、
# 無題の文書として別タブに開き直す)。
#
# 無題の保存では形式の画面を出さない(2026-11-13): 新規に作った
# 文書を保存するとき、文字コード・改行・BOM を選ぶ画面
# (SaveOptionsDialog)は出さず、ファイル名を付ける窓だけにする
# (煩わしいという Nagato の指摘)。形式は文書が持っている今の値
# (新規文書の既定 = UTF-8 / CRLF / BOM 無し)でそのまま書き、
# 変えたいときは保存後にステータスバーの文字コード表示から
# 変える。既に名前のある文書の「名前を付けて保存」では、従来
# どおり形式の画面を出す。
#
# キー割り当ての画面(2026-11-13): 命令と現在の割り当てを一覧し、
# その場でキーを押して変えられる(editor/keymap_dialog.py)。変更は
# editor 節の keymap(既定と違う項目だけの上書き分)へ差分で保存
# され、開いている窓のアクションへその場で付け直される。別の命令
# が使っているキーを付けたら、前の命令は割り当てなしになる
# (後勝ち。重なったままではショートカットがどちらも効かないため。
# 画面に知らせが出る)。
#
# リアルタイム検索(2026-11-13): 検索欄に打っている途中から、起点
# (打ち始めたときの本文カーソル位置)から一番近いヒットへその場で
# 飛ぶ。条件は検索バーの大小区別・正規表現をそのまま使う。起点は
# 直前のヒットが選択されている間は保たれるので、打ち進めても次々
# と先のヒットへずれていかない。Enter の次検索は、選ばれたヒット
# の後ろから続く。通常の文字列はその場で探し(str.find)、正規
# 表現は式の文法だけ先に確かめてから、少し間引いて(タイマー)
# 既存の非同期経路(_run_rx_async)で探す。ヒットが無ければ検索欄
# の背景が薄い赤になる(ステータスにも従来どおり出す)。
# 入力への反応は textEdited(人が打ったときだけ。setText では
# 来ない)なので、マクロ再生やプログラムからの設定では走らない。
# 正規表現まわりには、遅い式で固まらないための仕掛けが3つある:
#   各行は先頭200字だけ match する(outline.MATCH_HEAD_CHARS)、
#   設定ダイアログは OK のときに別プロセスで試験して遅い式を断る
#   (trial_patterns)、適用の前に「適用中」の印を書いて起動時に
#   残っていたら既定に戻す(pattern_applying、起動時の保険)。
#
# マクロの言語化・登録(2026-11-13): 記録したマクロは、1行1命令の
# テキスト形式で書き出し・読み込みできる(editor/macros.py の
# commands_to_text / commands_from_text。ファイル保存・読み込みは
# .txt でテキスト形式、.json で従来の JSON。読み込みは中身でも
# 見分ける)。名前を付けて登録したマクロは editor 節の macros に
# 残り、マクロメニューから実行できる。登録ごとにキーも1つ付け
# られ、組み込みの命令と重なるキーは効かない(組み込み優先。
# 管理画面では組み込みと重なるキーは付けられない)。管理画面
# (editor/macro_dialog.py)では、登録・名前の変更・削除・キー変更・
# テキストでの編集ができる。
#
# 拡張子別の設定(2026-11-13): 折り返し(方式と桁数)、Markdown の
# 色付け、フォント(名前と大きさ)、タブの幅を、ファイルの拡張子
# ごとに変えられる。持ち方は色の設定と同じ「全体+上書き」で、
# editor 節の extension_settings(拡張子 → 項目 → 値)に上書きだけを
# 持ち、上書きの無い項目は全体の設定に追随する(editor/
# ext_settings.py が対応表と解決、ext_settings_dialog.py が設定
# 画面)。適用はタブ(ビュー)ごとで、文書を読み込んだときと名前を
# 付けて保存したときに、その拡張子の実効値へ合わせ直す。無題は
# 全体に従う。全体のタブ幅は editor 節の tab_width(無いときは
# 既定の8文字)。Ctrl+ホイールの大きさ変更は、効いて
# いる大きさの出どころ(その拡張子の上書きか全体か)へ書き戻す。
# タブキーでスペースを入れる類の扱いは無い(タブは常にタブ文字)。
#
# grep して置換(2026-11-13): フォルダ内の複数ファイルを対象に
# 置換する(editor/greplace.py と greplace_dialog.py)。検索メニュー
# と、grep の窓の「置換…」から開く。安全側の作り: まず対象ファイル
# と件数のプレビューを出し(書かない)、条件を変えたら実行は押せ
# なくなる。実行は確認のあとで、1ファイルごとにプレビュー時点の
# ディスクの印と照合してから書く(変わっていたものは飛ばす)。
# 開いているタブのファイルは対象から外す。書き込みは文書モデル
# 経由なので、文字コードと改行は保たれ、.bak が残る。書けない
# 文字コードのファイルはプレビューの時点で対象から外れる。
#
# 分割表示(2026-11-14): タブごとに、同じ文書を2ペインで同時に
# 眺めて編集できる(表示メニューの「左右に分割」「上下に分割」)。
# 2枚目は1枚目と QTextDocument を共有し、編集は即座にもう片方へ
# 反映される。カーソルとスクロールはペインごとに独立で、フォーカス
# のあるペインが「現在のペイン」として検索・保存・命令の対象になる
# (窓の _edit はビューの active_edit を指す)。編集マーク・ブック
# マーク・行ごとの改行種別の控えは、置き場(_TrackingState)を共有
# するので両ペインでそろう。追随の計算は文書に付いた1枚目だけが
# 行う。ペイン間の移動は命令 focus_next_pane(秀丸の F6 相当で、
# 既定も F6。キー割り当ての画面で変えられる)。分割の状態
# (向き・2枚目のカーソル・スプリッタの幅)はセッションの控えに残り、
# 次に開いたときも戻る。
#
# タスクバーの身元(2026-11-14): 窓は常駐・あっふ と同じプロセスで
# 開くので、そのままだとタスクバーで開いた側のアプリと同じボタン
# にまとめられてしまう。初回表示時(showEvent)に、窓へ EDDy 専用の
# AppUserModelID(TASKBAR_APP_ID)を書いて独立したボタンにする
# (Windows のみ。filer_shell.set_taskbar_identity 経由)。
#
# 落ちないための作法(このリポジトリの決まり):
#   - 外と触る入口(ファイル読み書き・送信)は例外を利用者への文にする。
#     スロットで投げ切るとプロセスごと終了する
#   - Copilot への送信は別スレッドで走らせ、結果は Signal 経由で窓に戻す
#     (ワーカースレッドから Qt を直接触らない。_AgentLoopBridge と同じ)。
#     UIA の実体は copilot_io の裏方プロセスが持つ(常駐の中で UIA を
#     動かすと pycaw と同居して即死するため。copilot_io 側の作法)
import json
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

from PySide6.QtCore import (
    QFileSystemWatcher,
    QObject,
    QPoint,
    QSignalBlocker,
    Qt,
    QTimer,
    QUrl,
    Signal,
)
from PySide6.QtGui import (
    QAction,
    QColor,
    QCursor,
    QDesktopServices,
    QFont,
    QGuiApplication,
    QIcon,
    QKeySequence,
    QPainter,
    QPixmap,
    QPolygon,
    QShortcut,
    QTextCursor,
)
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QTabWidget,
    QToolBar,
    QVBoxLayout,
    QWidget,
)

import copilot_io
import text_encoding
from editor import ai_target as aitmod
from editor import child_python
from editor import colors as colormod
from editor import convert as convmod
from editor import wordnav
from editor import document as docmod
from editor import ext_settings as extmod
from editor import macro_py
from editor import macro_spec
from editor import macros as macmod
from editor import outline
from editor import editor_icon
from editor import reformat as refmtmod
from editor import hmregex
from editor import rxfind
from editor import session as sessionmod
from editor.document_view import SPLIT_ORIENTATIONS, DocumentView
from editor.ai_target_dialog import (
    AiTargetDialog,
    enumerate_visible_windows,
)
from editor.bookmark_dialog import BookmarkDialog
from editor.color_dialog import ColorSettingsDialog
from editor.ext_settings_dialog import ExtensionSettingsDialog
from editor.findall_dialog import FindAllDialog
from editor.grep_dialog import GrepDialog
from editor.greplace_dialog import GrepReplaceDialog
from editor.highlighter import MARKDOWN_EXTENSIONS, LineHighlighter
from editor import keymap as keymapmod
from editor.keymap_dialog import KeymapSettingsDialog, normalize_keys
from editor.macro_dialog import MacroLibraryDialog
from editor.macro_py_dialog import PANE_WIDTH, MacroPythonPane
from editor.multi_cursor import MAX_CURSORS
from editor.outline_pane import OutlinePane
from editor.text_edit import MARKER_COLORS, TextEdit

# 利用者の目に触れる製品名(2026-11-13 に Nagato が命名)。内部の
# モジュール名(editor/ パッケージや settings の editor 節)は変えない。
APP_NAME = "EDDy"
# EDDy の版。タイトルバーに出す(「ファイル名 - EDDy 1.0」)。
# 利用者が「いまの版」を言えるようにするための目印で、機能の
# まとまりが変わる節目で上げる。
EDDY_VERSION = "1.2"
# タスクバーで使う窓ごとのアプリID(AppUserModelID)。EDDy の窓は常駐や
# あっふ と同じプロセスで開くので、プロセスのID(traytools.app.1 /
# traytools.affx)のままだとタスクバーで同じアプリにまとめられてしまう。
# 窓にこのIDを書くと、別のアプリとして独立したボタンになる(Windows
# のみ。付け方は _apply_taskbar_identity)。
TASKBAR_APP_ID = "traytools.eddy"
ENCODING_ORDER = ["utf-8", "cp932", "utf-16-le", "utf-16-be", "euc_jp", "iso2022_jp"]
# フォントの既定。settings の editor 節(font_family / font_size)で
# 上書きできる。大きさは第1段までの既定(10pt)に合わせた。
DEFAULT_FONT_FAMILY = "MS Gothic"
DEFAULT_FONT_SIZE = 10
# アウトラインの再構築を編集に追随させるときのまとめ待ち(ms)。
OUTLINE_REBUILD_DELAY_MS = 300

# フォントの大きさの保存のまとめ待ち(ms)。Ctrl+ホイールの1ノッチ
# ごとに設定ファイルを書くと書き込みが嵐になるので、止まってから
# まとめて1回だけ書く。
FONT_SAVE_DELAY_MS = 600

# 正規表現の「適用中」の印に使う、settings の editor 節のキー。
# 式を適用する前に True を書き、正常に適用できたら False に戻す。
# 起動したときに True のまま残っていたら、前回は適用の途中で固まった
# 疑いがあるので、保存済みの式は使わず既定に戻して開く(起動時の保険)。
PATTERN_APPLYING_KEY = "pattern_applying"

# 最近使ったファイル(settings の editor 節 recent_files のキーと上限)。
# 開いた順ではなく「最近開いた順」で持ち、同じファイルは先頭へ
# 繰り上げる(remember_recent_file)。
RECENT_FILES_KEY = "recent_files"
RECENT_FILES_LIMIT = 20

# 控え(ドラフト)を書き出すまとめ待ち(ms)。打鍵やカーソル移動の
# たびにファイルへ書くと書き込みが嵐になるので、止まってから
# まとめて1回だけ書く(フォントの大きさの遅延保存と同じ作法)。
# 窓を閉じるときとアプリの終了時は、その場で書き切る。
SESSION_SAVE_DELAY_MS = 500
# 控えの書き出し待ちの上限(ms)。入力が続くとまとめ待ちが延び
# 続けて控えがいつまでも残らないので、最初の変更からこの時間が
# 経ったら、止まるのを待たずに必ず書く。静かな場面では従来どおり
# SESSION_SAVE_DELAY_MS で書く。
SESSION_SAVE_MAX_WAIT_MS = 3000
# リアルタイム検索で、正規表現のときに探し始めるまでの間引き(ms)。
# 打つたびに別プロセスを起こさないための待ちで、通常の文字列の
# ときは待たずにその場で探す。
INCREMENTAL_SEARCH_DELAY_MS = 120
# 検索の一致箇所すべての色付けの上限(件)。文書が大きく一致が
# 膨大でも固まらないよう、先頭からこの件数までだけ色を付ける。
SEARCH_HIGHLIGHT_LIMIT = 1000
# 編集中に色付けを付け直すまでの間引き(ms)。打つたびに数え直さ
# ないための待ち(セッションの控えの遅延と同じ考え方)。
HIGHLIGHT_REFRESH_DELAY_MS = 300

# キー割り当て(settings の editor 節 keymap のキー)。値は命令名 →
# キーの上書き分(既定と違う項目だけ。割り当てを外した命令は空文字列)
# で、実効の表は editor/keymap.py の merge_keymap で作る。
# キー割り当ての画面(editor/keymap_dialog.py)から変えると、その場で
# この窓のアクションへ付け直して、差分をこのキーで保存する。
KEYMAP_KEY = "keymap"

# 登録マクロ(settings の editor 節 macros のキー)。値は
# {名前: {"commands": [...], "key": "..."}} で、整えは
# editor/macros.py の sanitize_registered が行う。管理画面
# (editor/macro_dialog.py)から変えると、その場でマクロメニューへ
# 付け直して、差分をこのキーで保存する。
MACROS_KEY = "macros"

# AI へのマクロ依頼文(settings の editor 節 macro_prompt の
# キー)。値は依頼文の文字列で、未設定・空なら既定
# (editor/macro_spec.py の PROMPT_TEXT)を使う。AI メニューの
# 「マクロ依頼文の編集…」から変えると、差分をこのキーで
# 保存する。
MACRO_PROMPT_KEY = "macro_prompt"

# AI の投げ先(settings の editor 節 ai_target のキー)。値は
# プロファイルの name で、未設定・空なら自動(いままでどおり、
# 起きている窓に合うものを copilot_loop が選ぶ)。カスタムの
# 辞書は AI_PROFILES_KEY (editor 節の copilot_profiles) に並びで
# 持つ (形は copilot_loop.profiles が受けるものと同じ)。AI
# メニューの「投げ先の設定…」から変えると、差分を保存する。
AI_TARGET_KEY = "ai_target"
AI_PROFILES_KEY = "copilot_profiles"

# 拡張子別の設定(settings の editor 節 extension_settings のキー)。
# 値は拡張子 → 項目 → 値の対応(全体と違う項目だけの上書き分)で、
# 実効の組は editor/ext_settings.py の resolve で作る。設定画面
# (editor/ext_settings_dialog.py)から変えると、その場で開いている
# タブへ付け直して、差分をこのキーで保存する。
EXTENSION_SETTINGS_KEY = "extension_settings"

# 全体のタブ幅(settings の editor 節 tab_width のキー)。値は半角の
# 文字数で、無いときは既定の8文字(None)。拡張子別の
# 上書きの受けにもなる(editor/ext_settings.py の tab_width)。


def sanitize_recent_files(value, limit=RECENT_FILES_LIMIT):
    """設定から読んだ履歴を整える(文字列だけ・重複なし・上限まで)。

    設定は手で書き換えられることもあるので、壊れた値が混ざって
    いても窓が開かなくならないよう、ここで黙って落とす。"""
    if not isinstance(value, list):
        return []
    result = []
    seen = set()
    for item in value:
        if not isinstance(item, str) or not item:
            continue
        key = os.path.normcase(os.path.abspath(item))
        if key in seen:
            continue
        seen.add(key)
        result.append(item)
        if len(result) >= limit:
            break
    return result


def remember_recent_file(recent, path, limit=RECENT_FILES_LIMIT):
    """履歴の先頭に path を置いた新しい並びを返す。

    既に載っているファイルは重複させず、先頭へ繰り上げる。
    並びは最大で limit 件まで(古いものから落ちる)。"""
    target = os.path.abspath(path)
    key = os.path.normcase(target)
    kept = [item for item in sanitize_recent_files(recent)
            if os.path.normcase(os.path.abspath(item)) != key]
    return ([target] + kept)[:limit]


# 折り返しの方式(settings の editor 節 wrap_mode の値)。
#   column … 指定の桁数で折り返す / window … 窓の幅で折り返す /
#   none … 折り返さない。いずれも見た目だけで、文書は変えない。
WRAP_MODE_COLUMN = "column"
WRAP_MODE_WINDOW = "window"
WRAP_MODE_NONE = "none"
WRAP_MODES = (WRAP_MODE_COLUMN, WRAP_MODE_WINDOW, WRAP_MODE_NONE)
DEFAULT_WRAP_MODE = WRAP_MODE_WINDOW
DEFAULT_WRAP_COLUMN = 80
# 「桁数」の実体は QPlainTextEdit に無い(FixedColumnWidth は
# QTextEdit のもの)。本文の右に余白を取って見える幅を桁数ぶんに
# 狭める形で実現する(editor/text_edit.py の set_wrap_column)。

# 設定ダイアログの試験を別プロセスで待つ上限(秒)。試験自体の制限
# (outline.TRIAL_TIME_LIMIT_SEC)に、子プロセスの起動のぶんを足したもの。
# 上限を超えたら子プロセスごと止める(遅い式は呼び出し側では止められない)。
TRIAL_SUBPROCESS_TIMEOUT_SEC = outline.TRIAL_TIME_LIMIT_SEC + 2.0

# 試験の子プロセスで走らせるコード。標準入力の JSON
# ({"patterns": [...], "samples": [...]})を読み、各式を各試験文字列に
# match して、かかった秒数を標準出力へ1行で出す。Qt は読み込まない。
_TRIAL_CHILD_CODE = (
    "import json, re, sys, time\n"
    "data = json.load(sys.stdin)\n"
    "start = time.perf_counter()\n"
    "for pattern in data['patterns']:\n"
    "    rx = re.compile(pattern)\n"
    "    for sample in data['samples']:\n"
    "        rx.match(sample)\n"
    "sys.stdout.write(repr(time.perf_counter() - start))\n"
)


def trial_patterns(patterns, timeout=TRIAL_SUBPROCESS_TIMEOUT_SEC):
    """正規表現の並びが遅すぎないかを、別プロセスで試験する。

    戻り値は match にかかった秒数。時間切れ・起動失敗・応答が読めない
    ときは None(= 遅すぎるか、確かめられなかった。どちらも保存しない
    側に倒す)。遅い式は同じプロセスでは止められないので、子プロセス
    ごと打ち切れる形にしてある。"""
    if not child_python.allowed:
        return None
    payload = json.dumps({
        "patterns": [str(p) for p in patterns],
        "samples": outline.adversarial_samples(),
    })
    try:
        proc = subprocess.run(
            [sys.executable, "-c", _TRIAL_CHILD_CODE],
            input=payload, capture_output=True, text=True,
            timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0:
        return None
    try:
        return float(proc.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        return None


def _default_sender(text, force=False, profile=None):
    """copilot_io.send_text への既定の送信役。

    窓の送信口は (text, force, profile) の形にそろえてある。
    copilot_io.send_text の第2引数は transport なので、force と
    profile はキーワードで渡す。位置で渡すと、force のつもりの
    True が transport に化けて、書きかけ確認のあとの送り直しが
    必ず失敗する (fake の sender では見えなかった不具合)。"""
    return copilot_io.send_text(text, force=force, profile=profile)


class _SendBridge(QObject):
    """送信スレッド → 窓への結果の受け渡し(オブジェクトは使い回す)。"""

    finished = Signal(object)


class _RxBridge(QObject):
    """正規表現の処理スレッド → 窓への結果の受け渡し。

    rxfind.run_operation は別プロセスの完了を待つ(上限5秒)。GUI の
    スレッドで待つと、その間窓が固まる(レビュー req-20261113-107
    の指摘)。送信(_SendBridge)と同じく、裏スレッドで待って結果
    だけをシグナルで戻す。"""

    finished = Signal(object)


def dirty_window_state(windows):
    """エディタの窓の並びから、再起動・終了で失われる (件数,
    状態を読めなかった件数) を返す。

    再起動・終了の巻き添え判定(feature_screen.restart_blockers と
    filer.confirm_losses)が共用する。数えるのは「閉じたら失われる
    未保存の内容」で、窓が restart_loss_count を持てばそれを使う
    (EDDy は控えが常に取れているので、セッションが有効な窓は 0 を
    返す。未保存でも EDDy のために再起動を止めない)。持たない窓は
    is_dirty で代用する。読めない窓は「失われるものがあるかも」
    側に倒すため、落とさず件数として返す。"""
    dirty = 0
    unreadable = 0
    for window in windows or []:
        if window is None:
            continue
        try:
            counter = getattr(window, "restart_loss_count", None)
            if callable(counter):
                dirty += int(counter())
            elif window.is_dirty():
                dirty += 1
        except Exception:  # noqa: BLE001  読めない窓は「あるかも」側に倒す
            unreadable += 1
    return dirty, unreadable


def find_window_for_path(windows, path):
    """窓の並びから、path を開いている窓を探す。無ければ None。

    同じファイルを二重に開かないために、呼び側(ファイラ)が窓を
    作る前に使う。タブのどれかに開いていれば、その窓が当たる
    (open_paths を持つ窓)。パスの比べは、大文字小文字と表記の
    揺れを吸収するため normcase + abspath でそろえる。"""
    if not path:
        return None
    target = os.path.normcase(os.path.abspath(path))
    for window in windows or []:
        if window is None:
            continue
        try:
            if hasattr(window, "open_paths"):
                opened_paths = window.open_paths()
            else:
                opened_paths = [window.current_document().path]
        except Exception:  # noqa: BLE001  読めない窓は飛ばす
            continue
        for opened in opened_paths:
            if opened and os.path.normcase(
                    os.path.abspath(opened)) == target:
                return window
    return None


def _compile_or_default(text, default_rx, default_text):
    """正規表現の文字列をコンパイルする。不正なら (既定, 既定の文字列)。

    設定ファイルが手で書き換えられていても、窓が開かなくならないため。"""
    try:
        return re.compile(text), text
    except re.error:
        return default_rx, default_text


class SaveOptionsDialog(QDialog):
    """「名前を付けて保存」で、文字コード・改行・BOM を選ぶ小さな窓。

    既定は文書が持っている今の値。ここで変えたときだけ変換が起きる。
    出るのは、既に名前のある文書を別名で保存するときだけ。無題の
    文書の保存では出さない(形式は文書の既定でそのまま書く)。

    改行が混在した文書では、改行の選択肢の先頭に「混在のまま」が
    加わり、既定でそれが選ばれる(values() の改行は None になる。
    呼び側はその場合、行ごとの改行を保って書く)。"""

    def __init__(self, doc, parent=None):
        super().__init__(parent)
        self.setWindowTitle("保存の形式")
        self._encoding = QComboBox()
        for enc in ENCODING_ORDER:
            self._encoding.addItem(
                text_encoding.ENCODING_LABELS.get(enc, enc), enc)
        self._encoding.setCurrentIndex(
            max(0, ENCODING_ORDER.index(doc.encoding))
            if doc.encoding in ENCODING_ORDER else 0)
        self._newline = QComboBox()
        if doc.mixed_newlines:
            # 混在した文書だけの選択肢。データは None(=改行を
            # 指定しない)で、呼び側が「混在のまま」と解釈する。
            self._newline.addItem("混在のまま", None)
        self._newline.addItem("CRLF", docmod.CRLF)
        self._newline.addItem("LF", docmod.LF)
        if doc.mixed_newlines:
            self._newline.setCurrentIndex(0)  # 混在のまま
        else:
            self._newline.setCurrentIndex(
                0 if doc.newline == docmod.CRLF else 1)
        self._bom = QCheckBox("BOM を付ける")
        self._bom.setChecked(doc.bom)
        self._encoding.currentIndexChanged.connect(self._sync_bom_enabled)
        self._sync_bom_enabled()

        form = QFormLayout(self)
        form.addRow("文字コード", self._encoding)
        form.addRow("改行", self._newline)
        form.addRow("", self._bom)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok
            | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)

    def _sync_bom_enabled(self):
        supported = bool(text_encoding.bom_bytes(self._encoding.currentData()))
        self._bom.setEnabled(supported)
        if not supported:
            self._bom.setChecked(False)

    def values(self):
        """(文字コード, 改行, BOM を付けるか)。

        改行が混在した文書で「混在のまま」を選んだときだけ、改行は
        None になる(行ごとの改行を保って書く合図)。"""
        return (self._encoding.currentData(),
                self._newline.currentData(),
                self._bom.isChecked())


class PatternSettingsDialog(QDialog):
    """アウトラインとみなす行・強調表示する行の正規表現を編集する窓。

    不正な正規表現はエラーを出して受け付けない(保存しない)。文法が
    通っても、遅すぎる式(破滅的なバックトラックで窓が固まるもの)は
    試験してからでないと受け付けない。

    trial_runner は「式の並び → かかった秒数(確かめられなければ
    None)」の関数で、既定は別プロセスで試験する trial_patterns。
    テストでは差し替えられる。"""

    def __init__(self, outline_pattern, highlight_pattern, parent=None,
                 trial_runner=None):
        super().__init__(parent)
        self._trial_runner = (trial_runner if trial_runner is not None
                              else trial_patterns)
        self.setWindowTitle("アウトライン・強調の設定")
        self._outline_edit = QLineEdit(outline_pattern)
        self._highlight_edit = QLineEdit(highlight_pattern)
        self._error_label = QLabel()
        self._error_label.setWordWrap(True)
        self._error_label.setStyleSheet("color: #c00000;")

        form = QFormLayout(self)
        form.addRow("アウトラインとみなす行の正規表現", self._outline_edit)
        form.addRow("強調表示する行の正規表現", self._highlight_edit)
        form.addRow(self._error_label)
        row = QHBoxLayout()
        self._reset_button = QPushButton("既定に戻す")
        self._reset_button.clicked.connect(self._reset_defaults)
        row.addWidget(self._reset_button)
        row.addStretch(1)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok
            | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        row.addWidget(buttons)
        form.addRow(row)

    def _reset_defaults(self):
        self._outline_edit.setText(outline.DEFAULT_OUTLINE_PATTERN)
        self._highlight_edit.setText(outline.DEFAULT_HIGHLIGHT_PATTERN)
        self._error_label.clear()

    def validation_error(self):
        """不正があれば利用者向けの文を、無ければ None を返す。"""
        for label, value in (
                ("アウトライン", self._outline_edit.text()),
                ("強調表示", self._highlight_edit.text())):
            if not value.strip():
                return f"{label}の正規表現が空です"
            try:
                re.compile(value)
            except re.error as e:
                return f"{label}の正規表現が不正です（{e}）"
        return None

    def trial_error(self):
        """遅すぎる式なら利用者向けの文を、問題なければ None を返す。

        試験文字列は outline.adversarial_samples(意地の悪い並び)。
        試験全体で outline.TRIAL_TIME_LIMIT_SEC を超える式と、試験
        自体が確かめられなかった場合は、保存しない側に倒す。"""
        if self._trial_runner is trial_patterns and not child_python.allowed:
            return "式の変更は、" + child_python.MESSAGE
        outline_text, highlight_text = self.values()
        try:
            seconds = self._trial_runner([outline_text, highlight_text])
        except Exception:  # noqa: BLE001  試験できないものは通さない
            seconds = None
        if seconds is None or seconds > outline.TRIAL_TIME_LIMIT_SEC:
            return ("正規表現の判定に時間がかかりすぎます"
                    "（窓が固まるおそれがあるため、保存しません）")
        return None

    def accept(self):  # noqa: N802  Qt の上書きではないが名前は Qt 側に合わせる
        error = self.validation_error()
        if error is None:
            error = self.trial_error()
        if error is not None:
            self._error_label.setText(error)
            return
        super().accept()

    def values(self):
        """(アウトラインの正規表現, 強調表示の正規表現)。"""
        return (self._outline_edit.text(), self._highlight_edit.text())


class MacroPromptDialog(QDialog):
    """AI へのマクロ依頼文を編集する窓。

    欄には現在の依頼文(設定値か既定)が入る。「既定に戻す」は
    欄を既定の文へ戻すだけで、保存は「保存」を押したとき
    (呼び側が Accepted のときだけ value() を設定へ書く)。"""

    def __init__(self, prompt, parent=None):
        super().__init__(parent)
        self.setWindowTitle("マクロ依頼文の編集")
        self._edit = QPlainTextEdit(prompt)
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel(
            "マクロペインの「AIへの依頼をコピー」で使う依頼文です。"
            "コピーのとき、プレースホルダ行"
            "「（仕様書の全文がここに入ります）」は"
            "仕様書の全文に置き換わります。"))
        layout.addWidget(self._edit, 1)
        row = QHBoxLayout()
        self._reset_button = QPushButton("既定に戻す")
        self._reset_button.clicked.connect(
            lambda: self._edit.setPlainText(macro_spec.PROMPT_TEXT))
        row.addWidget(self._reset_button)
        row.addStretch(1)
        self._save_button = QPushButton("保存")
        self._save_button.clicked.connect(self.accept)
        row.addWidget(self._save_button)
        cancel_button = QPushButton("キャンセル")
        cancel_button.clicked.connect(self.reject)
        row.addWidget(cancel_button)
        layout.addLayout(row)
        self.resize(560, 420)

    def value(self):
        """欄の依頼文。"""
        return self._edit.toPlainText()


class _EdObject:
    """ed の受け物(属性に関数を動的に付けるだけの空の型)。"""


class _EditorPyApi:
    """Python マクロの API(ed)を、窓の命令層へつなぐ橋。

    名前の一覧と引数の形は editor/macro_py.py の API_SPEC と
    QUERY_NAMES が正本。ここは「ed の関数 → 窓の命令」の対応と、
    問い合わせ(本文・選択・カーソル位置の読み取り)だけを持つ。
    ファイルや OS へ触れる口は、API の側にもこちらにも無い。"""

    def __init__(self, window):
        self._window = window

    def api_object(self):
        """ed として渡すオブジェクト(属性が API の関数)。"""
        api = _EdObject()
        for name, params in macro_py.API_SPEC.items():
            setattr(api, name, self._make_handler(name, params))
        for query in macro_py.QUERY_NAMES:
            setattr(api, query, getattr(self, "_query_" + query))
        return api

    def _make_handler(self, name, params):
        window = self._window

        def call(*args, **kwargs):
            window._check_python_run_view()
            bound = {}
            for index, (param, _default) in enumerate(params):
                if index < len(args):
                    bound[param] = args[index]
            for key, value in kwargs.items():
                bound[key] = value
            # 「再生中」の印は、この命令の実行の間だけ立てる。
            # セッション全体で立てっぱなしにすると、ステップ実行
            # の合間に利用者が手で入れた編集まで、再生の変化と
            # みなして記録から漏れてしまう。入れ子に備えて前の
            # 値を戻す。
            previous = window._replaying
            window._replaying = True
            try:
                return window.execute_command(name, bound, _note=False)
            finally:
                window._replaying = previous

        return call

    # 問い合わせ(読み取りだけ)
    def _query_text(self):
        self._window._check_python_run_view()
        return self._window.text()

    def _query_selected_text(self):
        self._window._check_python_run_view()
        return self._window._edit.textCursor().selectedText()

    def _query_cursor_line(self):
        self._window._check_python_run_view()
        return self._window._edit.textCursor().blockNumber() + 1

    def _query_line_count(self):
        self._window._check_python_run_view()
        return self._window._edit.document().blockCount()


def _draw_toolbar_icon(kind):
    """リボンのボタン用の小さいアイコン (16×16) を描いて返す。

    kind は "split_vertical" (上下に分割: 四角を横線で割る) /
    "split_horizontal" (左右に分割: 四角を縦線で割る) /
    "record" (赤い丸)。
    """
    pixmap = QPixmap(16, 16)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    if kind in ("split_vertical", "split_horizontal"):
        painter.setPen(QColor(70, 70, 70))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRect(1, 1, 13, 13)
        if kind == "split_vertical":
            painter.drawLine(1, 8, 14, 8)
        else:
            painter.drawLine(8, 1, 8, 14)
    elif kind == "record":
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(198, 40, 40))
        painter.drawEllipse(2, 2, 12, 12)
    painter.end()
    return QIcon(pixmap)


def _taskbar_icon_file(root: Path) -> Path:
    """固定したボタンが参照するアイコンの実ファイル。無いか古ければ作る。"""
    path = root / "icons" / "eddy.ico"
    blob = editor_icon.ico_bytes()
    if not path.exists() or path.read_bytes() != blob:
        path.write_bytes(blob)
    return path


class EditorWindow(QMainWindow):
    """テキストエディタの窓。ファイルはタブとして開き、文書ごとの
    表示と状態は DocumentView(editor/document_view.py)が持つ。窓は
    「今のタブ」を _edit / _doc 等のプロパティで指す。閉じたら
    closed にジオメトリ([x, y, w, h])が流れる(ビュアと同じ形。
    呼び側が設定へ保存する)。

    editor_settings は settings の editor 節(辞書)。font_family /
    font_size / show_line_numbers / show_outline_pane / outline_pattern /
    highlight_pattern / pattern_applying(適用中の印。起動時の保険で
    読む)/ keymap(キー割り当ての上書き分。コンストラクタの
    keymap_overrides でも受ける)/ extension_settings(拡張子別の
    上書き分)/ tab_width(全体のタブ幅。無いときは既定の8文字)/
    ai_target(AI の投げ先の選択)/ copilot_profiles(投げ先の
    カスタム)を読み(無いキーは既定)、表示やフォントや正規表現が変わったら、
    差分を on_settings_change(辞書を受ける関数)へ流すので、保存は
    呼び側の流儀(update_settings_section)に任せる。

    session_path は、タブと控えの置き場(editor/session.py の
    セッションファイル)。渡されたときだけ、前回のタブを戻し、
    編集中の控えを取り続ける。渡さなければ(テスト等)、タブは
    動くが控えの保存・復元はしない。"""

    closed = Signal(object)

    def __init__(self, path=None, *, geometry=None, keymap_overrides=None,
                 sender=None, font=None, editor_settings=None,
                 on_settings_change=None, session_path=None, parent=None):
        super().__init__(parent)
        # 窓のアイコンはテキストエディタ用(常駐の Rapture と区別する)。
        # 入口(feature_screen / ファイラ)はすべてこの窓を通るので、
        # ここで付ければ全部に付く。
        self.setWindowIcon(editor_icon.qicon())
        child_python.configure(editor_settings)
        # タスクバーのアプリIDは、窓が画面に出たとき(showEvent)に
        # 付ける。HWND が要るので作った直後には付けない。
        # タブとビュー。プロパティ(_edit / _doc 等)はこの並びの
        # 「今のタブ」を見るので、他の初期化より先に用意する。
        self._views = []
        self._tabs = None
        # セッション(タブと控え)。slot は session.claim で引き取った
        # 自分の窓ぶんの記録で、capture のたびに中身を差し替える。
        self._session_path = (str(session_path)
                              if session_path is not None else None)
        self._session_slot = None
        # 閉じたタブの控え(Ctrl+Shift+T で開き直す分)。セッションの
        # 控えと同じ場所に、セッションとは別の小さなファイルで持つ
        # (editor_closed_tabs.json、直近10件まで)。セッションが無い
        # 窓では、メモリの中だけで持つ(再起動では消える)。
        self._closed_tabs_path = (
            os.path.join(os.path.dirname(self._session_path),
                         sessionmod.CLOSED_TABS_FILENAME)
            if self._session_path is not None else None)
        self._closed_tabs = (
            sessionmod.closed_tabs(self._closed_tabs_path)
            if self._closed_tabs_path is not None else [])
        self._session_timer = QTimer(self)
        self._session_timer.setSingleShot(True)
        self._session_timer.setInterval(SESSION_SAVE_DELAY_MS)
        self._session_timer.timeout.connect(self._flush_session)
        # 控えの書き出し待ちの始まり(monotonic 秒。待ちが無いときは
        # None)。まとめ待ちの上限(SESSION_SAVE_MAX_WAIT_MS)の起点。
        self._session_pending_since = None
        # 控えの書き込みが失敗しているか。失敗したままの窓は、再起動・
        # 終了の巻き添え(restart_loss_count)に数える(成功したら戻る)。
        self._session_save_failed = False
        self._keymap = keymapmod.merge_keymap(keymap_overrides)
        self._keymap_overrides = keymapmod.sanitize_overrides(
            keymap_overrides)
        # キー割り当てが付いたアクションの控え(命令名 → アクションの
        # 並び)。_action が積み、キー割り当ての画面で変えたときに
        # _apply_keymap_to_actions が付け直す。検索バーの次・前への
        # ショートカットも同じく付け直すので、控えを持っておく。
        self._keymap_actions = {}
        self._find_next_shortcut = None
        self._find_prev_shortcut = None
        # 送信の実体は差し替えられる(テストは fake を入れる)。
        # 既定は _default_sender (copilot_io.send_text へキーワードで渡す)。
        self._sender = sender if sender is not None else _default_sender
        self._send_thread = None
        self._bridge = _SendBridge(self)
        self._bridge.finished.connect(self._on_send_finished)
        # 正規表現の非同期実行(結果は世代で切り分ける)。世代と
        # 実行中の控えは文書ごと(ビュー)が持ち、受け渡しの橋だけ
        # 窓に置く(結果には、対象のビューも一緒に流す)。
        self._rx_bridge = _RxBridge(self)
        self._rx_bridge.finished.connect(self._on_rx_finished)
        # リアルタイム検索の間引きタイマー(正規表現のとき用)。
        # 起点と直前のヒットの控えは文書ごと(ビュー)が持つ。
        self._inc_timer = QTimer(self)
        self._inc_timer.setSingleShot(True)
        self._inc_timer.timeout.connect(self._do_incremental_search)
        # 検索の一致箇所の色付けの付け直し(編集で古い位置に残さ
        # ないため)。間引きして、止まってから付け直す。色を付け
        # ているビューも控える(タブを切り替えたら前の分を消す)。
        self._highlight_timer = QTimer(self)
        self._highlight_timer.setSingleShot(True)
        self._highlight_timer.setInterval(HIGHLIGHT_REFRESH_DELAY_MS)
        self._highlight_timer.timeout.connect(
            self._refresh_match_highlights)
        self._highlight_view = None
        # Copilot の入力欄に書きかけの文があるとき、上書きして送って
        # よいかの確認も差し替えられる(戻り値は bool)。
        self.ask_overwrite_input = None
        # 保存・外部変更まわりの確認も差し替えられる。
        # ask_external_overwrite: 開いた後に外部で変わったファイルを
        #   上書きしてよいか(戻り値は bool)
        # ask_external_reload: 外部で変わったファイルを再読み込み
        #   してよいか(戻り値は bool)
        # ask_unencodable_save: 保存先の文字コードで書けない文字が
        #   あるとき、置換文字で書いてよいか(引数は書けない文字の
        #   並び。戻り値は bool)
        # ask_mixed_newline: 改行が混在した文書を明示的に保存する
        #   とき、どう保存するか(戻り値は "keep"=混在のまま /
        #   "crlf"=CRLF に統一 / "lf"=LF に統一 / None=保存しない)
        self.ask_external_overwrite = None
        self.ask_external_reload = None
        self.ask_unencodable_save = None
        self.ask_mixed_newline = None
        # ask_session_save_failed: 閉じるときに控えが書けなかった
        #   場合の行き先(戻り値は "retry"=もう一度書く /
        #   "discard"=そのまま閉じる(未保存の編集は失われる) /
        #   "cancel"=閉じない)
        self.ask_session_save_failed = None
        self._shown_word = ("", "")     # (条件を織り込んだ式, 元の語)
        # ask_close_unsaved: 未保存のタブを1つ閉じるときの行き先
        #   (引数は文書の名前。戻り値は "save" / "discard" / "cancel")
        self.ask_close_unsaved = None
        # ask_hardlink_save: 保存先がハードリンクのときの行き先
        #   (引数は保存先。戻り値は "shared"=共有したまま上書き /
        #   "separate"=このファイルだけ切り離して保存 /
        #   "cancel"=保存しない)
        self.ask_hardlink_save = None
        # ask_no_backup_save: ハードリンクを共有したまま上書きする
        #   ときに控え(.bak)が作れなかった場合の行き先
        #   (引数は書き込み先。戻り値は真=控えなしでそのまま書く /
        #   偽=書かない)
        self.ask_no_backup_save = None
        self._pending_send_text = None
        self._on_settings_change = on_settings_change
        section = editor_settings if isinstance(editor_settings, dict) else {}
        # 最近使ったファイル(新しい順)。開くたびに先頭へ繰り上げて
        # _persist_settings で呼び側へ流す(保存は呼び側の流儀)。
        self._recent_files = sanitize_recent_files(
            section.get(RECENT_FILES_KEY))

        # マクロ(命令の列の記録・再生)と命令層の状態。文書の変化の
        # 信号が流れ始める前に用意する。
        self._recorder = macmod.MacroRecorder()
        # 記録中に起きた「記録できない操作」の件数(項目3の知らせ)。
        self._macro_skips = 0
        self._current_macro = []
        self._current_macro_name = ""
        # いまのマクロが Python のとき、そのソース(命令の列の
        # マクロでは None)。読み込み・登録マクロの再生で切り替わる。
        self._current_python_source = None
        self._python_dialog = None
        self._python_block_cursor = None
        self._python_run_edit = None
        self._python_dialog_name = None
        # いまのペインが「記録用」(記録の差し込みが結びついた
        # もの) かどうか。記録用でないペインには、記録を始めても
        # 差し込みを結びつけない (登録マクロの本文へ記録が入り
        # 込んでしまうため)。
        self._python_pane_live = False
        # 登録マクロ(名前 → {"commands", "key"})。メニューの組み立て
        # (_build_menus)でアクションにし、変更のたびに付け直す。
        self._registered_macros = macmod.sanitize_registered(
            section.get(MACROS_KEY))
        # AI へのマクロ依頼文の設定値(文字列でなければ未設定と
        # して None。既定への置き換えは macro_prompt_text が
        # 行う)。
        prompt_setting = section.get(MACRO_PROMPT_KEY)
        self._macro_prompt = (prompt_setting
                              if isinstance(prompt_setting, str)
                              else None)
        # AI の投げ先(プロファイルの選択と、カスタムの並び)。
        self._ai_target = aitmod.sanitize_selection(
            section.get(AI_TARGET_KEY))
        self._ai_target_profiles = aitmod.sanitize_profiles(
            section.get(AI_PROFILES_KEY))
        self._registered_macro_actions = {}
        self._registered_menu_items = []
        self._macro_menu = None
        self._in_command = False      # 命令の実行中(変化を二重に数えない)
        self._replaying = False       # マクロの再生中
        # 元に戻す・やり直しの最中かと、変化の直前の (選択の開始,
        # 選択の終了, カーソル位置) は、文書ごと(ビュー)が持つ
        # (suppress_change_record / change_cache)。
        self._command_impls = {
            "insert_text": self._cmd_insert_text,
            "delete_backward": self._cmd_delete_backward,
            "delete_forward": self._cmd_delete_forward,
            "delete_selection": self._cmd_delete_selection,
            "cut_to_end": self._cmd_cut_to_end,
            "delete_line": self._cmd_delete_line,
            "move_third_up": self._cmd_move_third_up,
            "move_third_down": self._cmd_move_third_down,
            "goto_last_edit": self._cmd_goto_last_edit,
            "goto_matching_bracket": self._cmd_goto_matching_bracket,
            "duplicate_line": self._cmd_duplicate_line,
            "convert_hiragana": lambda _args: self._convert_selection(
                convmod.to_hiragana),
            "convert_katakana": lambda _args: self._convert_selection(
                convmod.to_katakana),
            "convert_kana_half": lambda _args: self._convert_selection(
                convmod.kana_to_half),
            "convert_ascii_half": lambda _args: self._convert_selection(
                convmod.ascii_to_half),
            "convert_ascii_full": lambda _args: self._convert_selection(
                convmod.ascii_to_full),
            "convert_katakana_half": lambda _args: self._convert_selection(
                convmod.katakana_to_half),
            "convert_katakana_full": lambda _args: self._convert_selection(
                convmod.katakana_to_full),
            "indent_lines": self._cmd_indent_lines,
            "unindent_lines": self._cmd_unindent_lines,
            "insert_line_above": self._cmd_insert_line_above,
            "find_next": self._cmd_find_next,
            "find_prev": self._cmd_find_prev,
            "move_line_start": self._cmd_move_line_start,
            "move_line_end": self._cmd_move_line_end,
            "goto_line": self._cmd_goto_line,
            "next_edited_line": self._cmd_next_edited_line,
            "prev_edited_line": self._cmd_prev_edited_line,
            "toggle_bookmark": self._cmd_toggle_bookmark,
            "next_bookmark": self._cmd_next_bookmark,
            "prev_bookmark": self._cmd_prev_bookmark,
            "move_line_up": self._cmd_move_line_up,
            "move_line_down": self._cmd_move_line_down,
            "move_char_left": self._cmd_move_char_left,
            "move_char_right": self._cmd_move_char_right,
            "move_word_left": self._cmd_move_word_left,
            "move_word_right": self._cmd_move_word_right,
            "move_document_start": self._cmd_move_document_start,
            "move_document_end": self._cmd_move_document_end,
            "move_page_up": self._cmd_move_page_up,
            "move_page_down": self._cmd_move_page_down,
            "select_all": self._cmd_select_all,
            "sort_lines": self._cmd_sort_lines,
            "remove_duplicate_lines": self._cmd_remove_duplicate_lines,
            "reformat_text": self._cmd_reformat_text,
            "convert_halfwidth": self._cmd_convert_halfwidth,
            "convert_fullwidth": self._cmd_convert_fullwidth,
            "convert_lower": self._cmd_convert_lower,
            "convert_upper": self._cmd_convert_upper,
            "convert_tab_to_space": self._cmd_convert_tab_to_space,
            "convert_space_to_tab": self._cmd_convert_space_to_tab,
            "convert_lead_half_to_full":
                self._cmd_convert_lead_half_to_full,
            "convert_lead_full_to_half":
                self._cmd_convert_lead_full_to_half,
            "convert_newline_lf": self._cmd_convert_newline_lf,
            "convert_newline_crlf": self._cmd_convert_newline_crlf,
            "replace_next": self._cmd_replace_next,
            "replace_all": self._cmd_replace_all,
        }

        # 本文のフォントと、ビューごとに効かせる表示の希望。実際の
        # 適用はビューを作るとき(_add_view)に行う。
        if font is not None:
            self._edit_font = font
        else:
            family = section.get("font_family") or DEFAULT_FONT_FAMILY
            size = section.get("font_size")
            if not isinstance(size, int) or size <= 0:
                size = DEFAULT_FONT_SIZE
            self._edit_font = QFont(str(family), size)
        self._line_numbers_pref = bool(section.get("show_line_numbers", True))

        # アウトライン・強調の正規表現(実効値)。設定が空なら既定、
        # 不正なら既定に倒す(窓が開かなくならないため)。
        # 起動時の保険: 前回の適用で「適用中」の印(pattern_applying)が
        # 残っていたら、前回は適用の途中で固まった疑いがある。保存済み
        # の式は使わず既定に戻して開く(設定への書き戻しは、印を立てる
        # ときに一緒に流す)。
        self._pattern_reset_updates = None
        if section.get(PATTERN_APPLYING_KEY):
            outline_text = ""
            highlight_text = ""
            self._pattern_reset_updates = {
                "outline_pattern": "",
                "highlight_pattern": "",
            }
        else:
            outline_text = section.get("outline_pattern") or ""
            highlight_text = section.get("highlight_pattern") or ""
        outline_rx, self._outline_pattern_text = _compile_or_default(
            outline_text or outline.DEFAULT_OUTLINE_PATTERN,
            outline.DEFAULT_OUTLINE_RX, outline.DEFAULT_OUTLINE_PATTERN)
        self._outline_rx = outline_rx
        highlight_rx, self._highlight_pattern_text = _compile_or_default(
            highlight_text or outline.DEFAULT_HIGHLIGHT_PATTERN,
            outline.DEFAULT_HIGHLIGHT_RX, outline.DEFAULT_HIGHLIGHT_PATTERN)
        # 強調表示は文書ごと(ビュー)が持つ。式の実効値だけ窓に置き、
        # ビューを作るときにその文書のハイライタへ渡す。
        self._highlight_rx = highlight_rx
        self._pattern_guard_armed = False

        # 表示の設定(第3段): 不可視文字・現在行の強調・太いカーソル・
        # 配色。ここでは設定を読むだけ(保存は切り替えのときに流す)。
        # 適用はビューごと(_add_view)。
        self._invisibles_pref = bool(section.get("show_invisibles"))
        self._current_line_pref = bool(
            section.get("highlight_current_line", True))
        self._wide_cursor_pref = bool(section.get("wide_cursor"))
        self._auto_indent_pref = bool(section.get("auto_indent", True))
        # 表示の追加(メニューの「表示」で切り替える)。設定の名前 → 値。
        self._view_prefs = {
            "bracket_match": bool(section.get("bracket_match", True)),
            "url_highlight": bool(section.get("url_highlight", True)),
            "ruler": bool(section.get("ruler")),
            "heading_bar": bool(section.get("heading_bar")),
            "sync_panes": bool(section.get("sync_panes")),
        }
        self._sync_windows = False
        self._syncing_scroll = False
        self._marker_color = 0
        # 配色は「プリセット+上書き」(editor/colors.py)。プリセット名の
        # 正本は color_preset で、旧キー color_scheme は移行前の設定を
        # 読むための受け(書き込みは color_preset のみ)。
        scheme_name = (section.get("color_preset")
                       or section.get("color_scheme")
                       or colormod.DEFAULT_SCHEME)
        if scheme_name not in colormod.COLOR_SCHEMES:
            scheme_name = colormod.DEFAULT_SCHEME
        self._color_scheme_name = scheme_name
        self._color_overrides = colormod.sanitize_overrides(
            section.get("color_overrides"))

        # 折り返し(方式と桁数)と、Markdown の色付けの希望。適用は
        # ビューごと(保存は切り替えのときに流す)。Markdown が実際に
        # 効くかは、そのタブのファイルの拡張子で決まる
        # (_update_markdown_highlight)。
        wrap_mode = section.get("wrap_mode")
        self._wrap_mode = (wrap_mode if wrap_mode in WRAP_MODES
                           else DEFAULT_WRAP_MODE)
        wrap_column = section.get("wrap_column")
        self._wrap_column = (wrap_column if isinstance(wrap_column, int)
                             and wrap_column > 0 else DEFAULT_WRAP_COLUMN)
        self._markdown_pref = bool(section.get("markdown_highlight", True))
        self._outline_pane_pref = bool(section.get("show_outline_pane", True))

        # 拡張子別の設定(全体+上書き。editor/ext_settings.py)。
        # 全体のフォント(名前と大きさ)は、上の _edit_font を正本に
        # して控える(Ctrl+ホイールの書き戻し先の判定に使う)。
        self._font_family = self._edit_font.family()
        base_size = self._edit_font.pointSize()
        self._font_size_base = (base_size if base_size > 0
                                else DEFAULT_FONT_SIZE)
        self._tab_width = extmod.sanitize_tab_width(
            section.get("tab_width"))
        self._ext_settings = extmod.sanitize(
            section.get(EXTENSION_SETTINGS_KEY))

        # フォントの大きさの遅延保存(Ctrl+ホイールの嵐対策)。
        # _pending_font_persist は、たまっている保存の差分そのもの
        # (全体の大きさなら {"font_size": n}、拡張子の上書きなら
        # {"extension_settings": {...}})。
        self._pending_font_size = None
        self._pending_font_persist = None
        self._font_save_timer = QTimer(self)
        self._font_save_timer.setSingleShot(True)
        self._font_save_timer.setInterval(FONT_SAVE_DELAY_MS)
        self._font_save_timer.timeout.connect(self._flush_pending_font_size)

        # タブと最初のビュー(無題)。外部変更の監視・正規表現の状態・
        # マクロ記録の控え等の文書ごとの状態は、ビューが持ち、
        # 信号の接続もビューごと(_connect_view)。
        self._tabs = QTabWidget()
        self._tabs.setTabsClosable(True)
        self._tabs.setMovable(True)
        self._tabs.tabCloseRequested.connect(
            self._on_tab_close_clicked)
        self._tabs.tabBar().tabMoved.connect(self._on_tab_moved)
        self._tabs.currentChanged.connect(self._on_current_tab_changed)
        self._add_view()
        # Ctrl+Tab / Ctrl+Shift+Tab でタブを切り替える。
        self._next_tab_shortcut = QShortcut(
            QKeySequence("Ctrl+Tab"), self)
        self._next_tab_shortcut.setContext(
            Qt.ShortcutContext.WindowShortcut)
        self._next_tab_shortcut.activated.connect(self.activate_next_tab)
        self._prev_tab_shortcut = QShortcut(
            QKeySequence("Ctrl+Shift+Tab"), self)
        self._prev_tab_shortcut.setContext(
            Qt.ShortcutContext.WindowShortcut)
        self._prev_tab_shortcut.activated.connect(self.activate_prev_tab)

        self._find_bar = self._build_find_bar()
        central = QWidget()
        layout = QVBoxLayout(central)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(self._tabs)
        layout.addWidget(self._find_bar)
        # 右ペイン(Python マクロ)は、スプリッタの右側へあとから
        # 差す。ペインが無い間は、中央は従来どおりの並びだけ。
        self._main_splitter = QSplitter(Qt.Orientation.Horizontal)
        self._main_splitter.addWidget(central)
        self._main_splitter.setStretchFactor(0, 1)
        self.setCentralWidget(self._main_splitter)
        self._find_bar.hide()

        self._build_menus()
        self._build_toolbar()
        self._enc_label = QLabel()
        self._pos_label = QLabel()
        self.statusBar().addPermanentWidget(self._enc_label)
        self.statusBar().addPermanentWidget(self._pos_label)
        if geometry and len(geometry) == 4:
            self.setGeometry(*geometry)
        else:
            self.resize(760, 560)
        # ここから先で式が実際に走る(アウトライン抽出と強調の適用)。
        # 適用の前に「適用中」の印を立て、無事に開けたら消す。途中で
        # 固まれば印が残り、次回の起動で既定に戻る(起動時の保険)。
        self._arm_pattern_guard()
        self._refresh_all()
        # セッションがあれば、前回のタブと控えを戻す。そのうえで
        # 起動時に渡されたファイルを開く(戻したタブにあれば、
        # そのタブを前に出すだけ)。
        restored = self._restore_session()
        if path:
            self.open_path(path)
        elif restored:
            self._refresh_all()
        self._disarm_pattern_guard()
        if self._session_path is not None:
            # 終了時(再起動含む)にも控えを書き切る。aboutToQuit は
            # 窓の closeEvent を経ずに落ちる経路の受け。
            app = QGuiApplication.instance()
            if app is not None:
                app.aboutToQuit.connect(self._flush_session)
        # キーの重なりがあれば、起動時にステータスバーで知らせる
        # (黙ってどちらかを落とさない。付け方は _shortcut_keys_for
        # の先勝ちで、表そのものは変えない)。
        conflicts = self.keymap_conflicts()
        if conflicts:
            detail = "、".join(
                f"『{keys}』（{'・'.join(
                    keymapmod.command_label(n) for n in names)}）"
                for keys, names in conflicts.items())
            self.statusBar().showMessage(
                f"キー割り当てに重なりがあります：{detail}。"
                "キー割り当ての設定で直せます。", 15000)
        # 開いた直後は本文にフォーカスを置く(ショートカットは本文に
        # フォーカスがあるときだけ効く作りなので)。
        self._edit.setFocus()

    # ---------------------------------------------------------------
    # ビュー(タブ)とセッション
    # ---------------------------------------------------------------
    # 文書ごとの状態は DocumentView が持つ。窓の既存の処理は
    # 「今のタブ」に対して書かれているので、_edit / _doc 等は
    # プロパティで今のビューへ寄せる。
    def _current_view(self):
        """今開いているタブのビュー。タブが無ければ None。"""
        if self._tabs is None or not self._views:
            return None
        index = self._tabs.currentIndex()
        if 0 <= index < len(self._views):
            return self._views[index]
        return self._views[-1]

    @property
    def _edit(self):
        # 今のタブの「現在のペイン」。分割していなければ1枚目で、
        # 検索・保存・命令の対象はフォーカスのあるペインになる。
        return self._current_view().active_edit()

    @_edit.setter
    def _edit(self, value):
        self._current_view().edit = value

    @property
    def _doc(self):
        return self._current_view().doc

    @_doc.setter
    def _doc(self, value):
        self._current_view().doc = value

    @property
    def _highlighter(self):
        return self._current_view().highlighter

    @_highlighter.setter
    def _highlighter(self, value):
        self._current_view().highlighter = value

    @property
    def _outline_pane(self):
        return self._current_view().outline_pane

    @property
    def _rx_pending(self):
        return self._current_view().rx_pending

    @_rx_pending.setter
    def _rx_pending(self, value):
        self._current_view().rx_pending = value

    @property
    def _rx_generation(self):
        return self._current_view().rx_generation

    @_rx_generation.setter
    def _rx_generation(self, value):
        self._current_view().rx_generation = value

    @property
    def _inc_base(self):
        return self._current_view().inc_base

    @_inc_base.setter
    def _inc_base(self, value):
        self._current_view().inc_base = value

    @property
    def _inc_span(self):
        return self._current_view().inc_span

    @_inc_span.setter
    def _inc_span(self, value):
        self._current_view().inc_span = value

    @property
    def _suppress_change_record(self):
        return self._current_view().suppress_change_record

    @_suppress_change_record.setter
    def _suppress_change_record(self, value):
        self._current_view().suppress_change_record = value

    @property
    def _external_change_pending(self):
        return self._current_view().external_change_pending

    @_external_change_pending.setter
    def _external_change_pending(self, value):
        self._current_view().external_change_pending = value

    def _add_view(self):
        """新しいタブ(無題のビュー)を足して返す。

        表示の設定(フォント・行番号・配色・折り返し等)は窓の設定値
        でそろえ、文書ごとの信号を窓へつなぐ。"""
        view = DocumentView(self._tabs)
        self._apply_font_to_view(view)
        if not self._line_numbers_pref:
            view.edit.set_line_numbers_visible(False)
        view.edit.set_show_invisibles(self._invisibles_pref)
        view.edit.set_current_line_enabled(self._current_line_pref)
        view.edit.setCursorWidth(3 if self._wide_cursor_pref else 1)
        view.edit.auto_indent = self._auto_indent_pref
        view.highlighter = LineHighlighter(
            view.edit.document(), self._highlight_rx)
        view.outline_pane.setVisible(self._outline_pane_pref)
        view.outline_timer.setInterval(OUTLINE_REBUILD_DELAY_MS)
        self._apply_color_scheme_to_view(view)
        self._apply_wrap_to_view(view)
        self._update_markdown_highlight(view)
        self._connect_view(view)
        self._apply_view_prefs(view)
        # キー割り当ての付いたアクションは、本文にフォーカスがある
        # ときだけ効く作りなので、新しい本文にも登録する
        # (メニューより前に作った最初のビューは _action 側で登録
        # される。_keymap_actions が空の間はここでは何もしない)。
        for actions in self._keymap_actions.values():
            for action in actions:
                view.edit.addAction(action)
        # 登録マクロのアクションも同じ作法(本文にフォーカスがある
        # ときだけショートカットが効く)。
        for action in self._registered_macro_actions.values():
            view.edit.addAction(action)
        self._views.append(view)
        self._tabs.addTab(view, "")
        self._update_tab_label(view)
        return view

    def _connect_view(self, view):
        """ビューの文書ごとの信号を、窓の処理へつなぐ。"""
        document = view.edit.document()
        document.modificationChanged.connect(
            lambda _modified, v=view: self._on_view_modified(v))
        document.contentsChanged.connect(
            lambda v=view: self._on_view_contents_changed(v))
        document.contentsChange.connect(
            lambda pos, removed, added, v=view:
            self._on_document_change_for_macro(v, pos, removed, added))
        self._connect_edit(view, view.edit)
        view.watcher.fileChanged.connect(
            lambda path, v=view: self._on_watched_file_changed(v, path))
        view.outline_timer.timeout.connect(
            lambda v=view: self._rebuild_outline(v))
        view.outline_pane.jump_requested.connect(
            lambda line, v=view: self._jump_to_line(line, v))
        view.heading_bar.jump_requested.connect(
            lambda line, v=view: self._jump_to_line(line, v))

    def _connect_edit(self, view, edit):
        """本文1枚ぶんの信号を、窓の処理へつなぐ。

        文書の信号は _connect_view が文書につなぐ(分割の2枚目と
        文書を共有しても、文書の信号は1回だけつながる)。こちらは
        ペインごとの信号だけ: カーソル・選択・フォントの大きさ・
        マクロ記録のためのキー通知。分割の2枚目にも同じようにつなぐ
        (_split_view)。"""
        edit.cursorPositionChanged.connect(
            lambda v=view: self._on_view_cursor_moved(v))
        edit.selectionChanged.connect(
            lambda v=view: self._on_view_selection_changed(v))
        edit.font_size_changed.connect(
            lambda size, v=view: self._on_font_size_changed(size, v))
        edit.url_activated.connect(self.open_url)
        for bar in (edit.verticalScrollBar(), edit.horizontalScrollBar()):
            bar.valueChanged.connect(
                lambda _value, v=view, e=edit: self._on_scrolled(v, e))
        edit.move_key.connect(self._on_move_key)
        edit.command_key.connect(self._on_command_key)
        edit.unrecorded_move.connect(self._note_macro_skip)
        edit.mouse_pressed.connect(self._note_macro_skip)
        edit.undo_redo_started.connect(
            lambda v=view: setattr(v, "suppress_change_record", True))
        edit.undo_redo_finished.connect(
            lambda v=view: setattr(v, "suppress_change_record", False))

    def _on_view_modified(self, view):
        self._update_tab_label(view)
        if view is self._current_view():
            self._refresh_title()
        self._schedule_session_save()

    def _on_view_cursor_moved(self, view):
        view.track_change_cache()
        view.heading_bar.set_line(
            view.active_edit().textCursor().blockNumber())
        if view is self._current_view() and hasattr(self, "_pos_label"):
            self._refresh_position()
        self._schedule_session_save()

    def _on_view_selection_changed(self, view):
        # 選択だけが変わったときも、マクロ記録の材料(直前の選択)を
        # 取り直す。カーソル位置が動かない全選択(selectAll で末尾に
        # いた場合など)では cursorPositionChanged が出ないため、
        # ここで取り直さないと古い選択で切り分けてしまう。
        view.track_change_cache()
        if view is self._current_view() and hasattr(self, "_pos_label"):
            self._refresh_position()

    def _on_view_contents_changed(self, view):
        view.outline_timer.start()
        self._refresh_pane_counts(view)
        self._schedule_session_save()
        # 検索の色付けは、編集で位置がずれる。検索バーが出ている
        # 間は、少し待ってから付け直す(古い位置に残さない)。
        if view is self._current_view() \
                and getattr(self, "_find_bar", None) is not None \
                and self._find_bar.isVisible() \
                and self._find_edit.text():
            self._highlight_timer.start()

    def _update_tab_label(self, view):
        """タブの見出しを、文書の名前(未保存なら *)に合わせる。"""
        try:
            index = self._views.index(view)
        except ValueError:
            return
        name = view.doc.display_name
        if view.is_modified():
            name += " *"
        self._tabs.setTabText(index, name)

    def _activate_view(self, view):
        try:
            index = self._views.index(view)
        except ValueError:
            return
        self._tabs.setCurrentIndex(index)

    def activate_next_tab(self):
        """次のタブへ(Ctrl+Tab)。端では反対側へ回る。"""
        if len(self._views) > 1:
            index = (self._tabs.currentIndex() + 1) % len(self._views)
            self._tabs.setCurrentIndex(index)

    def activate_prev_tab(self):
        """前のタブへ(Ctrl+Shift+Tab)。端では反対側へ回る。"""
        if len(self._views) > 1:
            index = (self._tabs.currentIndex() - 1) % len(self._views)
            self._tabs.setCurrentIndex(index)

    def _on_current_tab_changed(self, _index):
        view = self._current_view()
        if view is None or not hasattr(self, "_enc_label"):
            return  # 組み立ての途中(タブだけ先にできる間)は何もしない
        if hasattr(self, "_find_scope_check"):
            blocker = QSignalBlocker(self._find_scope_check)
            self._find_scope_check.setChecked(
                view.find_scope is not None)
            del blocker
        self._reset_incremental_search()
        self._refresh_all()
        self._rebase_scroll_sync()
        # 検索の色付けは今のタブだけに付ける。切り替えたら、
        # 前のタブの分を消して今のタブへ付け直す。
        if hasattr(self, "_find_bar"):
            self._refresh_match_highlights()
        if view.external_change_pending:
            # 裏のタブで起きた外部変更は、前に出たときに決着させる。
            self._handle_external_change(view)

    def _remove_view(self, view):
        """ビューをタブから外す。タブが無くなったら無題を1つ足す。"""
        watched = view.watcher.files()
        if watched:
            view.watcher.removePaths(watched)
        view.watched_path = None
        try:
            index = self._views.index(view)
        except ValueError:
            return
        self._views.pop(index)
        self._tabs.removeTab(index)
        view.deleteLater()
        if not self._views:
            self._add_view()

    def _on_tab_moved(self, source, target):
        """タブが動いたとき、ビューの並びも合わせる(ドラッグでも、
        閉じたタブを元の位置へ戻すときでも、ここだけが直す)。"""
        self._views[:] = [self._tabs.widget(i)
                          for i in range(self._tabs.count())]
        self._schedule_session_save()

    def _on_tab_close_clicked(self, index):
        """タブの×。保存するかは、マウスのすぐそばのメニューで聞く
        (窓の中央のダイアログまで動かさずに済むように)。"""
        self.request_close_tab(index, at=QCursor.pos())

    def request_close_tab(self, index=None, at=None):
        """利用者の操作でタブを1つ閉じる。未保存なら、保存するかを
        聞く(窓ごと閉じるときは、次に開くと全部戻るので聞かない)。

        「保存しない」で閉じた内容も、閉じたタブの控えには残る
        (Ctrl+Shift+T で戻せる)。閉じたら True。

        at(画面上の点)を渡すと、ダイアログでなくその場所の
        メニューで聞く。キーで閉じるときは渡さない。"""
        if index is None:
            index = self._tabs.currentIndex()
        if not 0 <= index < len(self._views):
            return False
        view = self._views[index]
        empty_untitled = (view.doc.path is None
                          and view.edit.document().isEmpty())
        if view.is_modified() and not empty_untitled:
            self._activate_view(view)
            choice = self._ask_close_unsaved_choice(
                view.doc.display_name, at)
            if choice == "cancel" or (choice == "save" and not self.save()):
                return False
        if view in self._views:
            self.close_tab(self._views.index(view))
        return view not in self._views

    def _ask_close_unsaved_choice(self, name, at=None):
        """未保存のタブを閉じるときの行き先。"save" / "discard" /
        "cancel"。差し替え口(ask_close_unsaved)があればそちらを使う。"""
        if self.ask_close_unsaved is not None:
            return self.ask_close_unsaved(name)
        if at is not None:
            menu = self._build_close_unsaved_menu(name)
            clicked = menu.exec(at)
            menu.deleteLater()
            # 外側のクリックや Esc は、何も選ばれない=閉じない
            return (clicked and clicked.data()) or "cancel"
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Question)
        box.setWindowTitle(APP_NAME)
        box.setText(f"「{name}」は保存されていません。\n保存しますか？")
        save_button = box.addButton(
            "保存(&S)", QMessageBox.ButtonRole.AcceptRole)
        discard_button = box.addButton(
            "保存しない(&N)", QMessageBox.ButtonRole.DestructiveRole)
        cancel_button = box.addButton(
            "キャンセル", QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(save_button)
        box.setEscapeButton(cancel_button)
        box.exec()
        clicked = box.clickedButton()
        if clicked is save_button:
            return "save"
        return "discard" if clicked is discard_button else "cancel"

    def _build_close_unsaved_menu(self, name):
        """×のそばに出す「保存する／保存しない／キャンセル」。

        先頭の見出しは選べない。マウスの真下に来るのはここなので、
        ×をダブルクリックしても、勢いで何かを選んでしまわない。"""
        menu = QMenu(self)
        short = menu.fontMetrics().elidedText(
            name, Qt.TextElideMode.ElideMiddle, 260)
        title = menu.addAction(
            f"「{short.replace('&', '&&')}」は保存されていません")
        title.setEnabled(False)
        menu.addSeparator()
        for label, choice in (("保存する(&S)", "save"),
                              ("保存しない(&N)", "discard"),
                              ("キャンセル(&C)", "cancel")):
            menu.addAction(label).setData(choice)
        return menu

    def close_tab(self, index=None):
        """タブを閉じる。確認は出さない(控えが書ける限り)。

        閉じたタブはセッションからも外れる(次に開いても戻らない。
        メモ帳と同じ)。窓を閉じた場合は、開いているタブが全部
        そのまま戻る。最後のタブを閉じたら、新しい無題のタブに
        置き換わる(窓は閉じない)。

        ただし、そのタブに未保存の編集があり、控えが書けないとき
        は、窓を閉じるときと同じ3択で聞く(もう一度書く／そのまま
        閉じる／閉じない。既定は閉じない)。黙って閉じると、タブが
        控えからも外れて編集がどこにも残らないため。未保存の編集
        が無いタブは、控えが書けなくても聞かずに閉じる。"""
        if index is None:
            index = self._tabs.currentIndex()
        if not 0 <= index < len(self._views):
            return
        view = self._views[index]
        # 閉じたタブは「閉じたタブ」の控えとして残す(Ctrl+Shift+T
        # で開き直せるように)。閉じたときのタブの位置も一緒に残す。
        # 「閉じない」を選んだときは、残さない。
        closed_entry = self._capture_view_entry(view)
        closed_entry["index"] = index
        if view.is_modified() and not self._flush_session():
            if not self._confirm_tab_close_without_session():
                return
        self._remove_view(view)
        self._record_closed_tab(closed_entry)
        self._flush_session()

    def _confirm_tab_close_without_session(self) -> bool:
        """控えが書けないままタブを閉じてよいか、利用者と決める。

        閉じてよければ True。窓を閉じるときの
        _confirm_close_without_session と同じ3択で、違いは
        「閉じない」がイベントでなく戻り値で伝わることだけ。"""
        while True:
            choice = self._ask_session_save_failed_choice()
            if choice == "retry":
                if self._flush_session():
                    return True
                continue
            return choice == "discard"

    def close_current_tab_or_window(self):
        """「閉じる」(Ctrl+W)。タブが複数あれば今のタブを閉じ、
        1つだけなら窓を閉じる(タブが無かった頃の動きと同じ)。"""
        if len(self._views) > 1:
            self.request_close_tab(self._tabs.currentIndex())
        else:
            self.close()

    # ---------------------------------------------------------------
    # 閉じたタブを開き直す(Ctrl+Shift+T)
    # ---------------------------------------------------------------
    def _record_closed_tab(self, entry):
        """閉じたタブの記録を、控えの先頭へ足す。

        直近 CLOSED_TABS_LIMIT 件まで残し、古いものから捨てる
        (大きさと期限の上限は、保存のときに session 側が当てる)。
        変更していない空の無題タブは記録しない(戻しても意味が
        無く、本物の未保存タブの控えを押し出すだけのため)。
        ファイルへの書き出しが失敗しても、閉じる操作は止めない
        (ステータスで知らせるだけ)。"""
        if entry.get("path") is None and not entry.get("dirty"):
            return
        entry["closed_at"] = time.time()
        self._closed_tabs.insert(0, entry)
        del self._closed_tabs[sessionmod.CLOSED_TABS_LIMIT:]
        self._save_closed_tabs()

    def _save_closed_tabs(self):
        """閉じたタブの控えをファイルへ書く。

        よその新しい控えと重なって退避が起きたら、結果を受けて
        ステータスで知らせる(黙って捨てない)。"""
        if self._closed_tabs_path is None:
            return
        try:
            notice = sessionmod.save_closed_tabs(self._closed_tabs_path)
        except Exception:  # noqa: BLE001  記録の失敗で編集を止めない
            self.statusBar().showMessage(
                "閉じたタブの記録を保存できませんでした", 4000)
            return
        if notice is not None:
            self._notify_newer_closed_tabs(notice)

    def clear_closed_tabs(self):
        """閉じたタブの控えを全部消す(開き直しの履歴の消去)。"""
        if not self._closed_tabs:
            self.statusBar().showMessage(
                "閉じたタブの履歴はありません", 4000)
            return
        del self._closed_tabs[:]
        self._save_closed_tabs()
        self.statusBar().showMessage(
            "閉じたタブの履歴を消しました", 4000)

    def _move_view_to_index(self, view, index):
        """ビューを、タブの並びの指定位置へ移す。

        閉じたときの位置へ開き直すためのもの。_views の並びは
        _on_tab_moved が合わせる。"""
        try:
            current = self._views.index(view)
        except ValueError:
            return
        index = max(0, min(int(index), len(self._views) - 1))
        if current == index:
            return
        try:
            self._tabs.tabBar().moveTab(current, index)
        except Exception:  # noqa: BLE001  タブ欄だけ動かなくても致命傷ではない
            return

    def _reopen_entry(self, entry):
        """記録1件を新しいタブへ戻す。戻せたらそのビュー、戻せな
        ければ None(変更の無いタブで、ファイルが消えている場合)。

        閉じたときの位置へ戻す。戻したタブは呼び側で前に出すこと。"""
        view = self._add_view()
        if not self._restore_view(view, entry):
            self._remove_view(view)
            return None
        index = entry.get("index")
        if isinstance(index, int):
            self._move_view_to_index(view, index)
        return view

    def _try_reopen_entry(self, entry):
        """記録1件の開き直しを試す。(成功したか, ビュー) を返す。

        例外が出ても記録は呼び側に残る(開き直しが成功してから
        記録を取り出す作法のため)。戻せない記録(変更の無いタブで
        ファイルが消えている)なら (True, None): 記録は捨てて
        よいことが確定している。"""
        try:
            return True, self._reopen_entry(entry)
        except Exception:  # noqa: BLE001  失敗で記録を失わない
            return False, None

    def reopen_closed_tab(self):
        """直近に閉じたタブを開き直す(Ctrl+Shift+T)。

        直近に閉じたものから順に、1回で1つ開き直す。開き直した
        タブは、閉じたときの内容とカーソル位置で戻る(分割の状態
        も含む)。同じファイルが既に開いている場合は、そのタブを
        前に出す(重ねて開かない)。ただし、控えだけが持つ未保存の
        編集がある場合は、その内容を無題の文書として別タブに開き
        直す(ファイルへの紐付けはしない)。ファイルが外で消えて
        いて控えがあれば、無題の文書として開き直す。控えが無く
        ファイルも無い場合は、その記録を捨てて知らせる。

        記録は、開き直しが成功してから取り出す(先に取り出すと、
        開き直しで例外が出たときに記録まで失われるため)。失敗
        したら記録は残し、知らせる。"""
        if not self._closed_tabs:
            self.statusBar().showMessage("開き直すタブがありません", 4000)
            return
        entry = self._closed_tabs[0]
        path = entry.get("path")
        existing = self.find_view_for_path(path) if path else None
        if existing is not None:
            if entry.get("dirty") and existing.edit.toPlainText() \
                    != (entry.get("text") or ""):
                # 開いているタブとは別の、控えだけが持つ未保存の
                # 編集がある。同じファイルを重ねて開くことはしない
                # ので、控えの内容を無題の文書として開き直す。
                untitled = dict(entry)
                untitled["path"] = None
                ok, view = self._try_reopen_entry(untitled)
                if not ok or view is None:
                    self.statusBar().showMessage(
                        "開き直しに失敗しました"
                        "（記録は残してあります）", 4000)
                    return
                self._closed_tabs.pop(0)
                self._save_closed_tabs()
                self._activate_view(view)
                view.active_edit().setFocus()
                self._flush_session()
                return
            self._activate_view(existing)
            existing.active_edit().setFocus()
            self._closed_tabs.pop(0)
            self._save_closed_tabs()
            return
        if entry.get("dirty") and path is not None \
                and not os.path.exists(path):
            # ファイルが外で消えていた。控えの内容を無題の文書と
            # して開き直す(ファイルへの紐付けはしない)。
            entry = dict(entry)
            entry["path"] = None
        ok, view = self._try_reopen_entry(entry)
        if not ok:
            self.statusBar().showMessage(
                "開き直しに失敗しました（記録は残してあります）",
                4000)
            return
        self._closed_tabs.pop(0)
        self._save_closed_tabs()
        if view is None:
            self.statusBar().showMessage(
                "ファイルが見つからないため開き直せませんでした", 4000)
            return
        self._activate_view(view)
        view.active_edit().setFocus()
        self._flush_session()

    # ---------------------------------------------------------------
    # 分割表示(同じ文書を2ペインで見る)
    # ---------------------------------------------------------------
    def _split_view(self, view, orientation_name):
        """そのタブを分割表示にする。2枚目の本文を返す。

        orientation_name は "horizontal"(左右) / "vertical"(上下)。
        既に分割していれば向きだけ変わる。新しい2枚目には、1枚目と
        そろえた表示(フォント・配色・折り返し等)と信号の接続と
        アクションの登録を行う(セッションからの復元でも使う)。"""
        orientation = SPLIT_ORIENTATIONS.get(orientation_name)
        if orientation is None or view is None:
            return None
        already = view.split_edit is not None
        second = view.split(orientation)
        if not already:
            self._setup_pane(view, second)
        return second

    def _setup_pane(self, view, edit):
        """新しく足したペイン(分割の2枚目)を、1枚目とそろえる。

        表示の適用はビュー単位の口(_apply_font_to_view 等)が両
        ペインへ行き渡るので、それを呼び直すのが本体。こちらの
        ペイン固有の分は、行番号などの希望と、信号の接続と、
        ショートカット付きアクションの登録。"""
        self._apply_font_to_view(view)
        if not self._line_numbers_pref:
            edit.set_line_numbers_visible(False)
        edit.set_show_invisibles(self._invisibles_pref)
        edit.set_current_line_enabled(self._current_line_pref)
        edit.setCursorWidth(3 if self._wide_cursor_pref else 1)
        edit.auto_indent = self._auto_indent_pref
        self._apply_color_scheme_to_view(view)
        self._apply_wrap_to_view(view)
        self._connect_edit(view, edit)
        self._apply_view_prefs(view)
        self._rebase_scroll_sync()
        for actions in self._keymap_actions.values():
            for action in actions:
                edit.addAction(action)
        for action in self._registered_macro_actions.values():
            edit.addAction(action)

    def split_current_view(self, orientation_name):
        """今のタブを分割する(メニュー・キー割り当ての受け口)。"""
        view = self._current_view()
        if view is None:
            return
        second = self._split_view(view, orientation_name)
        if second is not None:
            second.setFocus()
            self._schedule_session_save()
            # 新しくできたペインにも、検索の色付けを付ける。
            self._refresh_match_highlights()

    def unsplit_current_view(self):
        """今のタブの分割をやめる(メニュー・キー割り当ての受け口)。"""
        view = self._current_view()
        if view is None or view.split_edit is None:
            return
        focused_second = view.active_edit() is view.split_edit
        view.unsplit()
        if focused_second:
            view.edit.setFocus()
        self._schedule_session_save()

    def is_split(self, view=None) -> bool:
        """そのタブ(既定は今のタブ)が分割表示かどうか。"""
        if view is None:
            view = self._current_view()
        return view is not None and view.split_edit is not None

    def focus_next_pane(self):
        """もう片方のペインへフォーカスを移す(秀丸の F6 相当)。

        分割していないタブでは何もしない。キー割り当ての命令
        focus_next_pane として用意してあり、既定は F6(キー割り
        当ての画面で変えられる)。"""
        view = self._current_view()
        if view is None or view.split_edit is None:
            return
        target = (view.edit if view.active_edit() is view.split_edit
                  else view.split_edit)
        target.setFocus()

    @staticmethod
    def _same_path(a, b):
        return (a is not None and b is not None
                and os.path.normcase(os.path.abspath(a))
                == os.path.normcase(os.path.abspath(b)))

    def find_view_for_path(self, path):
        """path を開いているタブ(ビュー)を探す。無ければ None。"""
        if not path:
            return None
        for view in self._views:
            if self._same_path(view.doc.path, path):
                return view
        return None

    def _is_pristine(self, view):
        """手付かずの無題か(開くときに置き換えてよいタブか)。"""
        return (view.doc.path is None and not view.is_modified()
                and view.edit.toPlainText() == "")

    # ---------------------------------------------------------------
    # セッション(タブと控えの保存・復元)
    # ---------------------------------------------------------------
    def _restore_session(self) -> bool:
        """セッションがあれば、前回のタブと控えを戻す。戻したら True。

        戻せなかったタブ(変更の無いタブで、ファイルが消えている
        もの)は静かに落とす。控えのあるタブは、ファイルが消えて
        いても内容を戻す(本文が失われる経路を作らない)。"""
        if self._session_path is None:
            return False
        try:
            self._session_slot = sessionmod.claim(self._session_path)
        except Exception:  # noqa: BLE001  控えが読めなくても窓は開く
            self._session_slot = None
            return False
        self._notify_corrupt_session()
        self._notify_closed_tabs_notice()
        entries = list((self._session_slot or {}).get("tabs") or [])
        if not entries:
            return False
        initial = self._current_view()
        restored = []
        for entry in entries:
            view = self._add_view()
            if self._restore_view(view, entry):
                restored.append(view)
            else:
                self._remove_view(view)
        if not restored:
            return False
        if initial is not None and self._is_pristine(initial):
            self._remove_view(initial)
        active = (self._session_slot or {}).get("active") or 0
        try:
            active = int(active)
        except (TypeError, ValueError):
            active = 0
        active = max(0, min(active, len(restored) - 1))
        self._activate_view(restored[active])
        # 戻した顔ぶれで控えを取り直す(落としたタブを記録から消す)。
        self._flush_session()
        return True

    def _restore_view(self, view, entry) -> bool:
        """セッションの記録1件をビューへ戻す。戻せたら True。"""
        path = entry.get("path")
        dirty = bool(entry.get("dirty"))
        if not dirty:
            if path is None:
                self._apply_loaded_doc(view, docmod.TextDocument())
                return True
            try:
                doc = docmod.load_document(path)
            except OSError:
                return False  # 変更の無いタブでファイルが消えた
            self._apply_loaded_doc(view, doc)
            self._restore_cursor(view, entry)
            self._restore_split(view, entry)
            return True
        text = entry.get("text") or ""
        doc = None
        if path is not None:
            try:
                doc = docmod.load_document(path)
            except OSError:
                doc = None
        external_pending = False
        if doc is None:
            # ファイルが読めない(消えた等)。控えの形式で文書を作り、
            # 本文は控えから戻す(保存すればファイルは作り直される)。
            doc = docmod.TextDocument(
                path=path,
                encoding=entry.get("encoding")
                or docmod.DEFAULT_ENCODING,
                bom=bool(entry.get("bom")),
                newline=entry.get("newline") or docmod.DEFAULT_NEWLINE)
        elif (entry.get("disk_mtime") is not None
                and (entry.get("disk_mtime") != doc.disk_mtime
                     or entry.get("disk_size") != doc.disk_size)):
            # ディスクが、控えを取った時点から変わっていた。控えを
            # 優先して戻し、外部変更として扱う: ディスクの印は控え
            # 時点のものにしておくので、保存のときに既存の確認
            # (外部で変更されています)がそのまま効く。
            external_pending = True
            doc.disk_mtime = entry.get("disk_mtime")
            doc.disk_size = entry.get("disk_size")
        self._apply_loaded_doc(view, doc, text=text, modified=True,
                               external_pending=external_pending)
        self._restore_cursor(view, entry)
        self._restore_split(view, entry)
        if external_pending and view is self._current_view():
            self.statusBar().showMessage(
                "このファイルは外部で変更されました"
                "（編集中の内容はそのままです。保存するときに確認します）", 0)
        return True

    @staticmethod
    def _restore_cursor(view, entry):
        """記録しておいたカーソル位置と選択を戻す。

        位置は QTextCursor の単位で記録してあり、範囲外は Qt 側が
        文書の範囲に収める。"""
        try:
            position = int(entry.get("cursor") or 0)
            anchor = int(entry.get("anchor") or 0)
        except (TypeError, ValueError):
            return
        cursor = view.edit.textCursor()
        cursor.setPosition(anchor)
        if position != anchor:
            cursor.setPosition(position, QTextCursor.MoveMode.KeepAnchor)
        view.edit.setTextCursor(cursor)

    def _restore_split(self, view, entry):
        """記録しておいた分割の状態を、そのタブへ戻す。

        向きが記録に無ければ何もしない。2枚目のカーソルと、
        スプリッタの幅(高さ)も記録どおりに戻す。"""
        name = entry.get("split")
        if name not in SPLIT_ORIENTATIONS:
            return
        second = self._split_view(view, name)
        if second is None:
            return
        try:
            position = int(entry.get("split_cursor") or 0)
            anchor = int(entry.get("split_anchor") or 0)
        except (TypeError, ValueError):
            position = anchor = 0
        cursor = second.textCursor()
        cursor.setPosition(anchor)
        if position != anchor:
            cursor.setPosition(position, QTextCursor.MoveMode.KeepAnchor)
        second.setTextCursor(cursor)
        sizes = entry.get("split_sizes")
        if (isinstance(sizes, list) and len(sizes) == 2
                and all(isinstance(size, int) and size > 0
                        for size in sizes)):
            view.splitter.setSizes(sizes)

    def _capture_view_entry(self, view):
        """ビュー1つ分の状態を、セッションの記録の形で返す。

        変更の無いタブはパスとカーソルだけ(戻すときはディスクから
        読み直す)。変更のあるタブは本文と形式とディスクの印まで
        控える(ファイル自体は書き換わらない)。閉じたタブの記録
        (Ctrl+Shift+T 用)も同じ形で作る。"""
        view.sync_text()
        doc = view.doc
        cursor = view.edit.textCursor()
        entry = {
            "path": doc.path,
            "dirty": bool(view.is_modified()),
            "cursor": cursor.position(),
            "anchor": cursor.anchor(),
        }
        if view.split_edit is not None:
            # 分割の状態(向き・2枚目のカーソル・幅)も控える。
            # 戻すときに、同じ文書を同じ眺めで開き直せる。
            split_cursor = view.split_edit.textCursor()
            entry["split"] = view.split_name()
            entry["split_cursor"] = split_cursor.position()
            entry["split_anchor"] = split_cursor.anchor()
            entry["split_sizes"] = [
                int(size) for size in view.splitter.sizes()]
        if entry["dirty"]:
            entry.update({
                "text": doc.text,
                "encoding": doc.encoding,
                "bom": doc.bom,
                "newline": doc.newline,
                "disk_mtime": doc.disk_mtime,
                "disk_size": doc.disk_size,
            })
        return entry

    def _capture_session_state(self):
        """いまのタブの顔ぶれを、セッションの記録の形で返す。"""
        tabs = [self._capture_view_entry(view) for view in self._views]
        index = self._tabs.currentIndex() if self._tabs is not None else 0
        return {"tabs": tabs, "active": max(0, index)}

    def _schedule_session_save(self):
        """控えの書き出しを予約する(まとめ待ち。止まってから書く)。

        入力が続いても、最初の変更から SESSION_SAVE_MAX_WAIT_MS
        で必ず書く(待ちの上限)。静かな場面では従来どおり
        SESSION_SAVE_DELAY_MS で書く。"""
        if self._session_path is not None and self._session_slot is not None:
            now = time.monotonic()
            if not self._session_timer.isActive():
                self._session_pending_since = now
            first = self._session_pending_since
            if first is None:
                first = now
                self._session_pending_since = now
            deadline = first + SESSION_SAVE_MAX_WAIT_MS / 1000.0
            delay_ms = min(SESSION_SAVE_DELAY_MS,
                           max(0, round((deadline - now) * 1000)))
            self._session_timer.start(delay_ms)

    def _flush_session(self):
        """控えをいま書き出す。セッションが無ければ何もしない。

        スロットの中身をいまのタブで差し替えてから、ファイル全体
        (他の窓のスロットと未使用分を含む)を書く。失敗しても編集は
        止めない(ステータスに残すだけ)。書けたら True、失敗したら
        False を返す(閉じる側が「無言で消えない」ための判断に使う)。
        失敗したことは _session_save_failed に残し、再起動・終了の
        巻き添え判定が読む(次に書けたら戻る)。"""
        if self._session_path is None or self._session_slot is None:
            return True
        self._session_timer.stop()
        self._session_pending_since = None
        try:
            state = self._capture_session_state()
            self._session_slot.clear()
            self._session_slot.update(state)
            notice = sessionmod.save(self._session_path)
        except Exception:  # noqa: BLE001  控えの失敗で編集を止めない
            self._session_save_failed = True
            self.statusBar().showMessage("控えを保存できませんでした", 4000)
            return False
        self._session_save_failed = False
        if notice is not None:
            self._notify_newer_session(notice)
        return True

    def _notify_corrupt_session(self):
        """壊れた控えを退避していたら、ステータスで知らせる。

        退避そのものは session.load_session_file が読み込みのときに
        済ませている。ここでは記録を受け取って文にするだけ。
        新しい版の EDDy が書いた控え(version が大きい)も同じ口で
        届くので、kind で文面を分ける。"""
        notice = sessionmod.take_corrupt_notice(self._session_path)
        if notice is None:
            return
        backup = notice.get("backup")
        if notice.get("kind") == "newer":
            if backup:
                self.statusBar().showMessage(
                    "新しい版の EDDy が書いた控えがあったため、"
                    f"{os.path.basename(backup)} へ退避しました"
                    "（この版では読み込めず、前回のタブは戻せません"
                    "でした）", 15000)
            else:
                self.statusBar().showMessage(
                    "新しい版の EDDy が書いた控えがありましたが、"
                    "退避できませんでした"
                    "（前回のタブは戻せませんでした）", 15000)
            return
        if backup:
            self.statusBar().showMessage(
                "控えのファイルが壊れていたため、"
                f"{os.path.basename(backup)} へ退避しました"
                "（前回のタブは戻せませんでした）", 15000)
        else:
            self.statusBar().showMessage(
                "控えのファイルが壊れていて読み直せませんでした"
                "（前回のタブは戻せませんでした）", 15000)

    def _notify_closed_tabs_notice(self):
        """新しい版が書いた「閉じたタブ」の控えを退避していたら、
        ステータスで知らせる。

        退避そのものは session.load_closed_tabs_file が読み込みの
        ときに済ませている。ここでは記録を受け取って文にするだけ。"""
        if self._closed_tabs_path is None:
            return
        notice = sessionmod.take_closed_tabs_notice(
            self._closed_tabs_path)
        if notice is None:
            return
        backup = notice.get("backup")
        if backup:
            self.statusBar().showMessage(
                "新しい版の EDDy が書いた「閉じたタブ」の控えが"
                f"あったため、{os.path.basename(backup)} へ退避"
                "しました（閉じたタブの履歴は戻せませんでした）",
                15000)
        else:
            self.statusBar().showMessage(
                "新しい版の EDDy が書いた「閉じたタブ」の控えが"
                "ありましたが、退避できませんでした"
                "（閉じたタブの履歴は戻せませんでした）", 15000)

    def _notify_newer_closed_tabs(self, notice):
        """保存のときに、よその新しい「閉じたタブ」の控えを退避
        していたら、ステータスで知らせる。

        退避そのものは session.save_closed_tabs が済ませている。
        ここでは結果を受け取って文にするだけ。"""
        backup = notice.get("backup")
        if backup:
            self.statusBar().showMessage(
                "他の EDDy が書いた新しい「閉じたタブ」の控えが"
                f"あったため、{os.path.basename(backup)} へ退避"
                "しました（この窓の履歴を優先しました）", 15000)
        else:
            self.statusBar().showMessage(
                "他の EDDy が書いた新しい「閉じたタブ」の控えが"
                "ありましたが、退避できませんでした"
                "（この窓の履歴を優先しました）", 15000)

    def _notify_newer_session(self, notice):
        """新しい側の控えを退避していたら、ステータスで知らせる。

        退避そのものは session.save が保存のときに済ませている。
        ここでは結果を受け取って文にするだけ。"""
        backup = notice.get("backup")
        if backup:
            self.statusBar().showMessage(
                "他の EDDy が書いた新しい控えがあったため、"
                f"{os.path.basename(backup)} へ退避しました"
                "（この窓の控えを優先しました）", 15000)
        else:
            self.statusBar().showMessage(
                "他の EDDy が書いた新しい控えがありましたが、"
                "退避できませんでした（この窓の控えを優先しました）",
                15000)

    def _ask_session_save_failed_choice(self):
        """閉じるときに控えが書けなかった場合の行き先を聞く。

        戻り値は "retry"(もう一度書く) / "discard"(そのまま閉じる。
        未保存の編集は失われる) / "cancel"(閉じない)。
        差し替え口(ask_session_save_failed)があればそちらを使う。"""
        if self.ask_session_save_failed is not None:
            return self.ask_session_save_failed()
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle(APP_NAME)
        box.setText(
            "控え（自動保存）を保存できませんでした。\n"
            "このまま閉じると、未保存の編集が失われます。")
        retry_button = box.addButton(
            "もう一度試す", QMessageBox.ButtonRole.AcceptRole)
        discard_button = box.addButton(
            "そのまま閉じる", QMessageBox.ButtonRole.DestructiveRole)
        cancel_button = box.addButton(
            "閉じない", QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(cancel_button)
        box.exec()
        clicked = box.clickedButton()
        if clicked is retry_button:
            return "retry"
        if clicked is discard_button:
            return "discard"
        return "cancel"

    def _confirm_close_without_session(self, event) -> bool:
        """控えが書けないまま閉じてよいか、利用者と決める。

        閉じてよければ True(呼び側は閉じる処理を続ける)、閉じ
        なければ event を ignore して False。未保存の編集が無い
        ときは聞かない(失われるものが無い)。"""
        if not any(view.is_modified() for view in self._views):
            return True
        while True:
            choice = self._ask_session_save_failed_choice()
            if choice == "retry":
                if self._flush_session():
                    return True
                continue
            if choice == "discard":
                return True
            event.ignore()
            return False

    # ---------------------------------------------------------------
    # 組み立て
    # ---------------------------------------------------------------
    def _action(self, label, slot, keymap_name=None, menu=None):
        action = QAction(label, self)
        if keymap_name:
            # 命令名を objectName にも残す。本文側が、矩形選択中の
            # キーを「どの命令のキーか」で照合するために使う
            # (text_edit の _block_clipboard_key)。
            action.setObjectName(keymap_name)
            keys = self._shortcut_keys_for(keymap_name)
            if keys:
                action.setShortcut(QKeySequence(keys))
            # ショートカットは本文にフォーカスがあるときだけ効かせる。
            # 窓全体に効かせると、検索欄で打った Ctrl+K が本文の
            # 行末まで切り取りとして動いてしまう(レビュー項目6)。
            action.setShortcutContext(
                Qt.ShortcutContext.WidgetWithChildrenShortcut)
            self._edit.addAction(action)
            self._keymap_actions.setdefault(keymap_name, []).append(action)
        action.triggered.connect(slot)
        if menu is not None:
            menu.addAction(action)
        return action

    def _build_menus(self):
        file_menu = self.menuBar().addMenu("ファイル(&F)")
        self._action("新規(&N)", self.new_document, "new", file_menu)
        self._act_open = self._action(
            "開く(&O)…", self.open_dialog, "open", file_menu)
        self._act_save = self._action(
            "上書き保存(&S)", lambda: self.save(), "save", file_menu)
        self._act_save_as = self._action(
            "名前を付けて保存(&A)…", self.save_as, "save_as", file_menu)
        # 中身は開くたびに作り直す(開いた直後の履歴とずれないため)。
        self._recent_menu = file_menu.addMenu("最近使ったファイル(&R)")
        self._recent_menu.aboutToShow.connect(self._rebuild_recent_menu)
        self._rebuild_recent_menu()
        file_menu.addSeparator()
        # 「閉じる」はタブを閉じる(複数あるとき)。1つだけなら窓を
        # 閉じる(close_current_tab_or_window)。
        self._action("閉じる(&C)", self.close_current_tab_or_window,
                     "close_window", file_menu)
        self._action("閉じたタブを開き直す(&T)", self.reopen_closed_tab,
                     "reopen_closed_tab", file_menu)
        self._action("閉じたタブの履歴を消す(&H)", self.clear_closed_tabs,
                     None, file_menu)

        edit_menu = self.menuBar().addMenu("編集(&E)")
        # 元に戻す等は QPlainTextEdit の標準キー(Ctrl+Z 等)が効く。
        # メニューからは同じ槽を呼ぶだけ(最中の変化は記録しない)。
        self._action("元に戻す(&U)", self._undo_edit, None, edit_menu)
        self._action("やり直し(&R)", self._redo_edit, None, edit_menu)
        edit_menu.addSeparator()
        # 切り取り・コピー・貼り付けは、秀丸の F7 / F8 / F9 を受ける
        # ためキー割り当ての命令にもする。槽は呼ぶたびに今のペインを
        # 引く(組み立て時点の本文へ固定すると、タブや分割を切り替え
        # たあとも最初のペインを触ってしまう)。Ctrl+X / Ctrl+C /
        # Ctrl+V の標準キーも従来どおり効く。
        self._action("切り取り(&T)", lambda: self._edit.cut(),
                     "cut", edit_menu)
        self._action("コピー(&C)", lambda: self._edit.copy(),
                     "copy", edit_menu)
        self._action("貼り付け(&P)", lambda: self._edit.paste(),
                     "paste", edit_menu)
        self._action("すべて選択(&A)", self._edit.selectAll, None, edit_menu)
        edit_menu.addSeparator()
        self._action("単語をコピー(&W)", self.copy_word_at_cursor,
                     "copy_word", edit_menu)
        self._action("行をコピー(&Y)", self.copy_current_line,
                     "copy_line", edit_menu)
        self._action("追加切り抜き(&Q)", self.cut_append_selection,
                     "cut_append", edit_menu)
        self._action("追加コピー(&X)", self.copy_append_selection,
                     "copy_append", edit_menu)
        # バックスペース(Ctrl+H)はメニューには出さない。本文に
        # フォーカスがあるときだけ効くアクションとして置く(命令
        # delete_backward を呼ぶので、マクロにも記録される)。
        self._action("バックスペース", lambda: self.execute_command(
            "delete_backward"), "backspace")
        edit_menu.addSeparator()
        self._act_cut_eol = self._action(
            "行末まで切り取り(&K)",
            lambda: self.execute_command("cut_to_end"),
            "cut_to_end", edit_menu)
        self._action("行を削除(&D)",
                     lambda: self.execute_command("delete_line"),
                     "delete_line", edit_menu)
        self._action("行の二重化",
                     lambda: self.execute_command("duplicate_line"),
                     "duplicate_line", edit_menu)
        self._act_auto_indent = QAction("自動字下げ", self)
        self._act_auto_indent.setCheckable(True)
        self._act_auto_indent.setChecked(self._auto_indent_pref)
        self._act_auto_indent.toggled.connect(self.set_auto_indent)
        edit_menu.addAction(self._act_auto_indent)
        edit_menu.addSeparator()
        self._action("行を並べ替え（昇順）(&S)",
                     lambda: self.execute_command(
                         "sort_lines", {"order": "asc"}),
                     None, edit_menu)
        self._action("行を並べ替え（降順）(&R)",
                     lambda: self.execute_command(
                         "sort_lines", {"order": "desc"}),
                     None, edit_menu)
        self._action("重複行を削除(&U)",
                     lambda: self.execute_command("remove_duplicate_lines"),
                     None, edit_menu)
        self._action("整形(&M)",
                     lambda: self.execute_command("reformat_text"),
                     "reformat_text", edit_menu)
        convert_menu = edit_menu.addMenu("変換(&T)")
        self._action("全角 → 半角(&H)",
                     lambda: self.execute_command("convert_halfwidth"),
                     None, convert_menu)
        self._action("半角 → 全角(&F)",
                     lambda: self.execute_command("convert_fullwidth"),
                     None, convert_menu)
        self._action("全角ひらがなに(&I)",
                     lambda: self.execute_command("convert_hiragana"),
                     "convert_hiragana", convert_menu)
        self._action("全角カタカナに(&K)",
                     lambda: self.execute_command("convert_katakana"),
                     "convert_katakana", convert_menu)
        self._action("半角カタカナに(&J)",
                     lambda: self.execute_command("convert_kana_half"),
                     "convert_kana_half", convert_menu)
        self._action("英数字・記号だけ半角に(&A)",
                     lambda: self.execute_command("convert_ascii_half"),
                     "convert_ascii_half", convert_menu)
        self._action("英数字・記号だけ全角に(&B)",
                     lambda: self.execute_command("convert_ascii_full"),
                     "convert_ascii_full", convert_menu)
        self._action("カタカナだけ半角に(&C)",
                     lambda: self.execute_command("convert_katakana_half"),
                     "convert_katakana_half", convert_menu)
        self._action("カタカナだけ全角に(&D)",
                     lambda: self.execute_command("convert_katakana_full"),
                     "convert_katakana_full", convert_menu)
        self._action("大文字 → 小文字(&L)",
                     lambda: self.execute_command("convert_lower"),
                     None, convert_menu)
        self._action("小文字 → 大文字(&U)",
                     lambda: self.execute_command("convert_upper"),
                     None, convert_menu)
        self._action("タブ → スペース(&T)",
                     lambda: self.execute_command("convert_tab_to_space"),
                     None, convert_menu)
        self._action("スペース → タブ（行頭のみ）(&S)",
                     lambda: self.execute_command("convert_space_to_tab"),
                     None, convert_menu)
        self._action("行頭の半角スペース → 全角スペース（幅を保つ）(&W)",
                     lambda: self.execute_command(
                         "convert_lead_half_to_full"),
                     None, convert_menu)
        self._action("行頭の全角スペース → 半角スペース（幅を保つ）(&N)",
                     lambda: self.execute_command(
                         "convert_lead_full_to_half"),
                     None, convert_menu)
        convert_menu.addSeparator()
        self._action("改行コード CRLF → LF",
                     lambda: self.execute_command("convert_newline_lf"),
                     None, convert_menu)
        self._action("改行コード LF → CRLF",
                     lambda: self.execute_command("convert_newline_crlf"),
                     None, convert_menu)
        self._action("指定行へ移動(&G)…", self.ask_goto_line,
                     "goto_line", edit_menu)
        self._action("最後に編集した所へ",
                     lambda: self.execute_command("goto_last_edit"),
                     "goto_last_edit", edit_menu)
        self._action("対応する括弧へ移動",
                     lambda: self.execute_command("goto_matching_bracket"),
                     "goto_matching_bracket", edit_menu)
        self._action("次の編集行へ(&N)",
                     lambda: self.execute_command("next_edited_line"),
                     "next_edited_line", edit_menu)
        self._action("前の編集行へ(&P)",
                     lambda: self.execute_command("prev_edited_line"),
                     "prev_edited_line", edit_menu)
        edit_menu.addSeparator()
        self._action("ブックマークの付け外し(&B)",
                     lambda: self.execute_command("toggle_bookmark"),
                     "toggle_bookmark", edit_menu)
        self._action("次のブックマークへ(&J)",
                     lambda: self.execute_command("next_bookmark"),
                     "next_bookmark", edit_menu)
        self._action("前のブックマークへ(&V)",
                     lambda: self.execute_command("prev_bookmark"),
                     "prev_bookmark", edit_menu)
        self._action("ブックマーク一覧(&L)…", self.show_bookmark_dialog,
                     "bookmark_list", edit_menu)
        edit_menu.addSeparator()
        self._action("直前の操作を繰り返す(&F)", self.repeat_last,
                     "repeat_last", edit_menu)

        search_menu = self.menuBar().addMenu("検索(&S)")
        self._act_find = self._action(
            "検索(&F)…", self.show_find_bar, "find", search_menu)
        self._action("次を検索(&N)", lambda: self.execute_command("find_next"),
                     "find_next", search_menu)
        self._action("前を検索(&P)", lambda: self.execute_command("find_prev"),
                     "find_prev", search_menu)
        self._action("カーソル位置の単語を検索(&W)",
                     self.find_word_at_cursor, "find_word", search_menu)
        self._action("検索を始めた所へ戻る(&B)",
                     self.return_to_search_start, "search_origin",
                     search_menu)
        self._action("検索結果をすべて選択（複数カーソル）(&M)",
                     self.select_all_matches, "select_all_matches",
                     search_menu)
        marker_menu = search_menu.addMenu("カラーマーカー(&C)")
        self._action("付ける(&A)", lambda: self.add_color_marker(),
                     "add_marker", marker_menu)
        for index, (name, _color) in enumerate(MARKER_COLORS):
            self._action(f"付ける: {name}(&{index + 1})",
                         lambda _checked=False, n=index:
                         self.add_color_marker(n), None, marker_menu)
        marker_menu.addSeparator()
        self._action("次のマーカーへ(&N)",
                     lambda: self.jump_color_marker(True),
                     "next_marker", marker_menu)
        self._action("前のマーカーへ(&P)",
                     lambda: self.jump_color_marker(False),
                     "prev_marker", marker_menu)
        self._action("ここのマーカーを外す(&D)",
                     lambda: self.remove_color_marker(),
                     "remove_marker", marker_menu)
        self._action("すべて外す(&R)",
                     lambda: self.remove_color_marker(everywhere=True),
                     "clear_markers", marker_menu)
        self._action("カーソル位置の URL を開く(&U)",
                     self.open_url_at_cursor, "open_url", search_menu)
        search_menu.addSeparator()
        self._action("置換(&R)…", self.show_find_bar, "replace", search_menu)
        self._action("すべて検索(&A)…", self.show_find_all_dialog,
                     "find_all", search_menu)
        self._action("フォルダ内を検索(&G)…", self.show_grep_dialog,
                     None, search_menu)
        self._action("フォルダ内を検索して置換(&H)…",
                     self.show_grep_replace_dialog, None, search_menu)

        view_menu = self.menuBar().addMenu("表示(&V)")
        self._act_outline = QAction("アウトライン(&O)", self)
        self._act_outline.setCheckable(True)
        # 初期値は設定(利用者の選択)から取る。窓がまだ表示されて
        # いない組み立て中に isVisible() を見ると、ペインを表示に
        # していても必ず False になり、ボタンの表示だけ OFF に
        # ずれる(Nagato の実機報告、2026-11-14 の件2)。
        self._act_outline.setChecked(self._outline_pane_pref)
        self._act_outline.toggled.connect(self.set_outline_pane_visible)
        view_menu.addAction(self._act_outline)
        self._act_line_numbers = QAction("行番号(&L)", self)
        self._act_line_numbers.setCheckable(True)
        self._act_line_numbers.setChecked(self._edit.line_numbers_visible())
        self._act_line_numbers.toggled.connect(self.set_line_numbers_visible)
        view_menu.addAction(self._act_line_numbers)
        view_menu.addSeparator()
        self._act_invisibles = QAction("不可視文字(&I)", self)
        self._act_invisibles.setCheckable(True)
        self._act_invisibles.setChecked(self._edit.show_invisibles())
        self._act_invisibles.toggled.connect(self.set_invisibles_visible)
        view_menu.addAction(self._act_invisibles)
        self._act_current_line = QAction("現在行の強調(&C)", self)
        self._act_current_line.setCheckable(True)
        self._act_current_line.setChecked(self._edit.current_line_enabled())
        self._act_current_line.toggled.connect(
            self.set_current_line_highlight)
        view_menu.addAction(self._act_current_line)
        self._act_wide_cursor = QAction("太いカーソル(&W)", self)
        self._act_wide_cursor.setCheckable(True)
        self._act_wide_cursor.setChecked(self._edit.cursorWidth() > 1)
        self._act_wide_cursor.toggled.connect(self.set_wide_cursor)
        view_menu.addAction(self._act_wide_cursor)
        self._view_pref_actions = {}
        for name, label in (("bracket_match", "対応する括弧の強調"),
                            ("url_highlight", "URL の色付け"),
                            ("ruler", "ルーラー"),
                            ("heading_bar", "見出しバー")):
            self._add_view_pref_action(view_menu, name, label)
        scheme_menu = view_menu.addMenu("配色(&S)")
        self._scheme_actions = {}
        for name in colormod.scheme_names():
            action = QAction(name, self)
            action.setCheckable(True)
            action.setChecked(name == self._color_scheme_name)
            action.triggered.connect(
                lambda _checked=False, n=name: self.apply_color_scheme(n))
            scheme_menu.addAction(action)
            self._scheme_actions[name] = action
        self._action("色の設定(&E)…", self.show_color_settings,
                     None, view_menu)
        self._action("キー割り当ての設定(&K)…", self.show_keymap_settings,
                     None, view_menu)
        self._action("拡張子別の設定(&X)…", self.show_extension_settings,
                     None, view_menu)
        wrap_menu = view_menu.addMenu("折り返し(&R)")
        self._wrap_actions = {}
        for mode, label in ((WRAP_MODE_COLUMN, "桁数で折り返す(&C)"),
                            (WRAP_MODE_WINDOW, "ウィンドウ幅(&W)"),
                            (WRAP_MODE_NONE, "折り返さない(&N)")):
            action = QAction(label, self)
            action.setCheckable(True)
            action.setChecked(mode == self._wrap_mode)
            action.triggered.connect(
                lambda _checked=False, m=mode: self.set_wrap_mode(m))
            wrap_menu.addAction(action)
            self._wrap_actions[mode] = action
        wrap_menu.addSeparator()
        self._action("折り返し桁数の設定(&S)…", self._ask_wrap_column,
                     None, wrap_menu)
        self._act_markdown = QAction("Markdown の色付け(&M)", self)
        self._act_markdown.setCheckable(True)
        self._act_markdown.setChecked(self._markdown_pref)
        self._act_markdown.toggled.connect(self.set_markdown_highlight)
        view_menu.addAction(self._act_markdown)
        view_menu.addSeparator()
        # 分割表示(同じ文書を2ペインで見る)。ペインの切り替えだけ
        # 秀丸に合わせて既定で F6 を付け、分割そのものはキー割り
        # 当ての画面で付けられる(命令 split_horizontal /
        # split_vertical / close_split / focus_next_pane)。
        self._act_split_horizontal = self._action(
            "左右に分割(&H)",
            lambda: self.split_current_view("horizontal"),
            "split_horizontal", view_menu)
        self._act_split_vertical = self._action(
            "上下に分割(&V)",
            lambda: self.split_current_view("vertical"),
            "split_vertical", view_menu)
        self._action("分割をやめる(&U)", self.unsplit_current_view,
                     "close_split", view_menu)
        self._action("次のペインへ(&N)", self.focus_next_pane,
                     "focus_next_pane", view_menu)
        self._add_view_pref_action(
            view_menu, "sync_panes", "分割した左右・上下を同時にスクロール")
        self._act_sync_windows = QAction(
            "ほかの EDDy の窓と同時にスクロール", self)
        self._act_sync_windows.setCheckable(True)
        self._act_sync_windows.toggled.connect(self.set_sync_windows)
        view_menu.addAction(self._act_sync_windows)
        view_menu.addSeparator()
        self._action("アウトライン・強調の設定(&P)…",
                     self.show_pattern_settings, None, view_menu)

        macro_menu = self.menuBar().addMenu("マクロ(&M)")
        self._macro_menu = macro_menu
        self._act_macro_record = QAction("記録開始(&R)", self)
        self._act_macro_record.setCheckable(True)
        self._act_macro_record.toggled.connect(self.set_macro_recording)
        macro_menu.addAction(self._act_macro_record)
        # 記録の開始／終了にもキー割り当て(既定は Shift+F1)を付ける。
        # _action で作るアクションと同じ作法(本文にフォーカスがある
        # ときだけ効く・付け直しと新しい本文への登録の対象にする)。
        record_keys = self._shortcut_keys_for("macro_record")
        if record_keys:
            self._act_macro_record.setShortcut(QKeySequence(record_keys))
        self._act_macro_record.setShortcutContext(
            Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self._edit.addAction(self._act_macro_record)
        self._keymap_actions.setdefault("macro_record", []).append(
            self._act_macro_record)
        # Shift+F2 は、Python マクロのペインの通し実行 (Nagato
        # の指示 2026-11-14: マクロの操作は基本的にペインの下の
        # ボタン群でするので、「再生」の入口は置かない)。
        self._act_macro_run_all = self._action(
            "通し実行(&T)", self.run_python_macro_all,
            "macro_run_all", macro_menu)
        self._action("Python で開く(&Y)…",
                     lambda: self.show_python_macro_dialog(),
                     None, macro_menu)
        macro_menu.addSeparator()
        self._action("マクロを保存(&S)…", self.save_macro_dialog,
                     None, macro_menu)
        self._action("マクロを開く(&O)…", self.load_macro_dialog,
                     None, macro_menu)
        # 登録マクロの管理 (読み込み・削除・名前の変更・キー
        # 割り当て) は、Python マクロのペイン上部の段へ統合した
        # (2026-11-14)。管理画面の窓はもう開かない。
        # 登録マクロの項目はこの後ろへ足す(変更のたびに付け直す)。
        self._rebuild_registered_macro_menu()

        # 宛先は環境ごとに違う(Copilot / Muse / Claude)ため、
        # メニューの名前は特定の AI に寄せない「AI」にする
        # (2026-11-14)。中身の送信経路(copilot_io)は当面そのまま。
        ai_menu = self.menuBar().addMenu("AI(&A)")
        self._act_send = self._action(
            "選択範囲を AI に投げる(&S)", self.send_selection,
            "send_selection", ai_menu)
        ai_menu.addSeparator()
        self._action("マクロ依頼文の編集(&P)…", self.edit_macro_prompt,
                     None, ai_menu)
        self._action("投げ先の設定(&T)…", self.show_ai_target_settings,
                     None, ai_menu)

    def _add_view_pref_action(self, menu, name, label):
        action = QAction(label, self)
        action.setCheckable(True)
        action.setChecked(self._view_prefs[name])
        action.toggled.connect(
            lambda checked, n=name: self.set_view_pref(n, checked))
        menu.addAction(action)
        self._view_pref_actions[name] = action

    def _rebuild_recent_menu(self):
        """最近使ったファイルのサブメニューを、いまの履歴で作り直す。

        メニューを開くたびに呼ばれる(aboutToShow)ので、開いた
        直後の状態ともずれない。履歴が無ければ、空と分かる
        無効な項目だけを出す。"""
        menu = self._recent_menu
        menu.clear()
        if not self._recent_files:
            empty = menu.addAction("（履歴はありません）")
            empty.setEnabled(False)
            return
        for path in self._recent_files:
            action = menu.addAction(path)
            action.triggered.connect(
                lambda _checked=False, p=path: self.open_recent_file(p))
        menu.addSeparator()
        clear = menu.addAction("履歴を消す(&C)")
        clear.triggered.connect(self.clear_recent_files)

    def _build_toolbar(self):
        """リボン風のツールバー。メニューと同じ QAction を並べるので、
        処理もチェック状態も二重にならない。"""
        toolbar = QToolBar("操作", self)
        toolbar.setMovable(False)
        toolbar.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
        for action in (self._act_open, self._act_save, self._act_save_as,
                       self._act_find, self._act_send):
            toolbar.addAction(action)
        toolbar.addSeparator()
        # 分割とマクロの3ボタンは、アイコン＋文字で出す (ツール
        # バー全体の既定は文字だけのまま)。
        for action, icon_kind, tip in (
                (self._act_split_vertical, "split_vertical",
                 "上下に分割"),
                (self._act_split_horizontal, "split_horizontal",
                 "左右に分割"),
                (self._act_macro_record, "record",
                 "マクロの記録を開始／終了します")):
            action.setIcon(_draw_toolbar_icon(icon_kind))
            action.setToolTip(tip)
            toolbar.addAction(action)
            button = toolbar.widgetForAction(action)
            if button is not None:
                button.setToolButtonStyle(
                    Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        toolbar.addSeparator()
        # 使用頻度の低いボタンは後ろへ回す (窓が狭くて溢れる
        # ときは、こちら側から溢れる)。
        toolbar.addAction(self._act_outline)
        toolbar.addAction(self._act_line_numbers)
        self.addToolBar(toolbar)
        self._toolbar = toolbar

    def _build_find_bar(self):
        bar = QFrame()
        outer = QVBoxLayout(bar)
        outer.setContentsMargins(6, 4, 6, 4)
        outer.setSpacing(4)
        row = QHBoxLayout()
        row.addWidget(QLabel("検索"))
        self._find_edit = QLineEdit()
        self._find_edit.returnPressed.connect(
            lambda: self.execute_command("find_next"))
        # リアルタイム検索: 人が打ったときだけ(textEdited)反応する。
        # setText では来ないので、マクロ再生やテストの一括設定では
        # 走らない。
        self._find_edit.textEdited.connect(self._on_find_edited)
        row.addWidget(self._find_edit, 1)
        self._find_case = QCheckBox("大文字小文字を区別")
        self._find_case.toggled.connect(self._on_find_condition_changed)
        row.addWidget(self._find_case)
        self._find_regex = QCheckBox("正規表現")
        self._find_regex.toggled.connect(self._on_find_condition_changed)
        row.addWidget(self._find_regex)
        self._find_word = QCheckBox("単語")
        self._find_word.setToolTip("単語として独立しているものだけを探す")
        self._find_word.toggled.connect(self._on_find_condition_changed)
        row.addWidget(self._find_word)
        self._find_fuzzy = QCheckBox("あいまい")
        self._find_fuzzy.setToolTip("全角と半角を区別しない")
        self._find_fuzzy.toggled.connect(self._on_find_condition_changed)
        row.addWidget(self._find_fuzzy)
        self._find_scope_check = QCheckBox("選択範囲だけ")
        self._find_scope_check.setToolTip(
            "今選んでいる範囲の中だけで検索・置換する")
        self._find_scope_check.toggled.connect(self._on_find_scope_toggled)
        row.addWidget(self._find_scope_check)
        next_button = QPushButton("次へ")
        next_button.clicked.connect(lambda: self.execute_command("find_next"))
        row.addWidget(next_button)
        prev_button = QPushButton("前へ")
        prev_button.clicked.connect(lambda: self.execute_command("find_prev"))
        row.addWidget(prev_button)
        close_button = QPushButton("閉じる")
        close_button.clicked.connect(self._hide_find_bar)
        row.addWidget(close_button)
        outer.addLayout(row)
        replace_row = QHBoxLayout()
        replace_row.addWidget(QLabel("置換"))
        self._replace_edit = QLineEdit()
        replace_row.addWidget(self._replace_edit, 1)
        replace_button = QPushButton("置換")
        replace_button.clicked.connect(
            lambda: self.execute_command("replace_next"))
        replace_row.addWidget(replace_button)
        replace_all_button = QPushButton("すべて置換")
        replace_all_button.clicked.connect(
            lambda: self.execute_command("replace_all"))
        replace_row.addWidget(replace_all_button)
        outer.addLayout(replace_row)
        escape = QShortcut(QKeySequence("Esc"), bar)
        escape.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        escape.activated.connect(self._hide_find_bar)
        # 本文側のショートカットは本文にフォーカスがあるときだけ
        # 効くので、検索欄にフォーカスがあっても次・前へ進めるよう、
        # 検索バーにも同じキー(F3 等)を置く。
        # 割り当てが空でもオブジェクトは作っておく(あとからキー割り
        # 当ての画面で付け直せるように。空のままでは発火しない)。
        next_shortcut = QShortcut(
            QKeySequence(self._keymap.get("find_next") or ""), bar)
        next_shortcut.setContext(
            Qt.ShortcutContext.WidgetWithChildrenShortcut)
        next_shortcut.activated.connect(
            lambda: self.execute_command("find_next"))
        self._find_next_shortcut = next_shortcut
        prev_shortcut = QShortcut(
            QKeySequence(self._keymap.get("find_prev") or ""), bar)
        prev_shortcut.setContext(
            Qt.ShortcutContext.WidgetWithChildrenShortcut)
        prev_shortcut.activated.connect(
            lambda: self.execute_command("find_prev"))
        self._find_prev_shortcut = prev_shortcut
        return bar

    # ---------------------------------------------------------------
    # 設定の保存(呼び側へ差分を流す)
    # ---------------------------------------------------------------
    def _persist_settings(self, updates):
        """表示・フォント・正規表現の変更を呼び側へ渡す。

        スロットから呼ばれるので、保存に失敗しても窓を落とさない。"""
        if self._on_settings_change is None:
            return
        try:
            self._on_settings_change(dict(updates))
        except Exception:  # noqa: BLE001  保存の失敗で編集を止めない
            self.statusBar().showMessage("設定を保存できませんでした", 4000)

    def _arm_pattern_guard(self):
        """正規表現の適用の前に「適用中」の印(PATTERN_APPLYING_KEY)を
        設定へ書く。

        保存の口が無い(呼び側が設定を持たない)ときは何もしない。
        起動時の保険で既定に戻す場合は、その書き戻し(式を空にする)
        も同じ書き込みで流す。"""
        if self._on_settings_change is None:
            return
        updates = {PATTERN_APPLYING_KEY: True}
        if self._pattern_reset_updates:
            updates.update(self._pattern_reset_updates)
            self._pattern_reset_updates = None
        self._persist_settings(updates)
        self._pattern_guard_armed = True

    def _disarm_pattern_guard(self):
        """適用が無事に済んだので「適用中」の印を消す。"""
        if not self._pattern_guard_armed:
            return
        self._pattern_guard_armed = False
        self._persist_settings({PATTERN_APPLYING_KEY: False})

    # ---------------------------------------------------------------
    # 表示の切り替え
    # ---------------------------------------------------------------
    def set_outline_pane_visible(self, visible):
        visible = bool(visible)
        self._outline_pane_pref = visible
        for view in self._views:
            view.outline_pane.setVisible(visible)
        if self._act_outline.isChecked() != visible:
            blocker = QSignalBlocker(self._act_outline)
            self._act_outline.setChecked(visible)
        self._persist_settings({"show_outline_pane": visible})

    def outline_pane_visible(self) -> bool:
        # 表示の実体ではなく設定(利用者の選択)を返す。組み立て中は
        # isVisible() が常に False で、当てにならないため。
        return self._outline_pane_pref

    def set_line_numbers_visible(self, visible):
        visible = bool(visible)
        self._line_numbers_pref = visible
        for view in self._views:
            for edit in view.panes():
                edit.set_line_numbers_visible(visible)
        if self._act_line_numbers.isChecked() != visible:
            blocker = QSignalBlocker(self._act_line_numbers)
            self._act_line_numbers.setChecked(visible)
        self._persist_settings({"show_line_numbers": visible})

    def line_numbers_visible(self) -> bool:
        return self._edit.line_numbers_visible()

    def set_invisibles_visible(self, visible):
        visible = bool(visible)
        self._invisibles_pref = visible
        for view in self._views:
            for edit in view.panes():
                edit.set_show_invisibles(visible)
        if self._act_invisibles.isChecked() != visible:
            blocker = QSignalBlocker(self._act_invisibles)
            self._act_invisibles.setChecked(visible)
        self._persist_settings({"show_invisibles": visible})

    def invisibles_visible(self) -> bool:
        return self._edit.show_invisibles()

    def set_current_line_highlight(self, enabled):
        enabled = bool(enabled)
        self._current_line_pref = enabled
        for view in self._views:
            for edit in view.panes():
                edit.set_current_line_enabled(enabled)
        if self._act_current_line.isChecked() != enabled:
            blocker = QSignalBlocker(self._act_current_line)
            self._act_current_line.setChecked(enabled)
        self._persist_settings({"highlight_current_line": enabled})

    def current_line_highlight(self) -> bool:
        return self._edit.current_line_enabled()

    # ---------------------------------------------------------------
    # 表示の追加(括弧の強調・URL・ルーラー・見出しバー・同時スクロール)
    # ---------------------------------------------------------------
    def _apply_view_prefs(self, view):
        prefs = self._view_prefs
        for edit in view.panes():
            edit.set_bracket_match(prefs["bracket_match"])
            edit.set_ruler_visible(prefs["ruler"])
            edit.open_urls = prefs["url_highlight"]
        view.highlighter.set_urls_enabled(prefs["url_highlight"])
        view.heading_bar.setVisible(prefs["heading_bar"])

    def set_view_pref(self, name, enabled):
        self._view_prefs[name] = bool(enabled)
        for view in self._views:
            self._apply_view_prefs(view)
        self._view_pref_actions[name].setChecked(bool(enabled))
        if name == "sync_panes":
            self._rebase_scroll_sync()
        self._persist_settings({name: bool(enabled)})

    def _editor_windows(self):
        """このプロセスで開いている EDDy の窓。"""
        return [w for w in QApplication.topLevelWidgets()
                if isinstance(w, EditorWindow) and w.isVisible()]

    def set_sync_windows(self, enabled):
        """ほかの EDDy の窓と、同時にスクロールする。"""
        windows = self._editor_windows()
        if enabled and len(windows) < 2:
            self.statusBar().showMessage(
                "ほかに EDDy の窓がありません", 5000)
            enabled = False
        for window in {self, *windows}:
            window._sync_windows = bool(enabled)
            blocker = QSignalBlocker(window._act_sync_windows)
            window._act_sync_windows.setChecked(bool(enabled))
            del blocker
        self._rebase_scroll_sync()
        if enabled:
            self.statusBar().showMessage(
                f"EDDy の窓 {len(windows)} つを同時にスクロールします", 5000)

    def _rebase_scroll_sync(self):
        """今の位置を、同時スクロールの基準にする(ずれは保ったまま動く)。"""
        windows = (self._editor_windows() if self._sync_windows else [])
        for window in {self, *windows}:
            view = window._current_view()
            for edit in view.panes() if view is not None else ():
                edit.sync_base = (edit.verticalScrollBar().value(),
                                  edit.horizontalScrollBar().value())

    def _on_scrolled(self, view, edit):
        if self._syncing_scroll or view is not self._current_view():
            return
        targets = []
        if self._view_prefs["sync_panes"]:
            targets += [pane for pane in view.panes() if pane is not edit]
        others = []
        if self._sync_windows:
            others = [w for w in self._editor_windows()
                      if w is not self and w._sync_windows]
            targets += [w._edit for w in others]
        if not targets:
            return
        moved = (edit.verticalScrollBar().value() - edit.sync_base[0],
                 edit.horizontalScrollBar().value() - edit.sync_base[1])
        for window in (self, *others):
            window._syncing_scroll = True
        try:
            for target in targets:
                target.verticalScrollBar().setValue(
                    target.sync_base[0] + moved[0])
                target.horizontalScrollBar().setValue(
                    target.sync_base[1] + moved[1])
        finally:
            for window in (self, *others):
                window._syncing_scroll = False

    def open_url(self, url):
        """URL を既定のブラウザで開く(http / https だけ)。"""
        if url.startswith(("http://", "https://")):
            QDesktopServices.openUrl(QUrl(url))

    def open_url_at_cursor(self):
        url = self._edit.url_at(self._edit.textCursor().position())
        if url:
            self.open_url(url)
        else:
            self.statusBar().showMessage(
                "カーソルの所に URL がありません", 4000)

    # ---------------------------------------------------------------
    # カラーマーカー(開いている間だけの色付け)
    # ---------------------------------------------------------------
    def add_color_marker(self, index=None):
        """選んだ範囲(無ければカーソル位置の単語)に色を付ける。"""
        if index is not None:
            self._marker_color = index
        cursor = self._edit.textCursor()
        start, end = cursor.selectionStart(), cursor.selectionEnd()
        if start == end:
            block = cursor.block()
            span = wordnav.word_at(
                block.text(), cursor.position() - block.position())
            if span is None:
                return
            start, end = (block.position() + span[0],
                          block.position() + span[1])
        self._edit.add_marker(start, end, self._marker_color)
        cursor.setPosition(end)
        self._edit.setTextCursor(cursor)
        self._refresh_marker_panes()

    def remove_color_marker(self, everywhere=False):
        cursor = self._edit.textCursor()
        span = ((None, None) if everywhere else
                (cursor.selectionStart(), cursor.selectionEnd()))
        self._edit.remove_markers(*span)
        self._refresh_marker_panes()

    def _refresh_marker_panes(self):
        for pane in self._current_view().panes():
            pane._refresh_extra_selections()

    def jump_color_marker(self, forward):
        starts = [start for start, _end, _index in self._edit.markers()]
        if not starts:
            self.statusBar().showMessage("カラーマーカーがありません", 4000)
            return
        cursor = self._edit.textCursor()
        here = cursor.position()
        if forward:
            target = next((s for s in starts if s > here), starts[0])
        else:
            target = next((s for s in reversed(starts) if s < here),
                          starts[-1])
        cursor.setPosition(target)
        self._edit.setTextCursor(cursor)
        self._center_cursor()

    # ---------------------------------------------------------------
    # 複数カーソル
    # ---------------------------------------------------------------
    def select_all_matches(self):
        """検索に当たる所をすべて選ぶ(そのまま打つと、全部が変わる)。

        検索バーが閉じているときは、選んでいる文字(無ければカーソル
        位置の単語)で探す。"""
        bar = self._find_bar.isVisible()
        word = self._find_edit.text() if bar else (
            self._edit.textCursor().selectedText() or self._word_at_cursor())
        if not word or "\u2029" in word:
            return
        pattern, regex = (self._search_pattern(
            {}, word, self._find_regex.isChecked()) if bar else (word, False))
        text = self._edit.toPlainText()
        revision = self._edit.document().revision()

        def done(result):
            if self._edit.document().revision() != revision:
                return
            spans = [span for span in self._spans_to_utf16(
                result["spans"], text) if span[1] > span[0]]
            if not spans:
                self.statusBar().showMessage(
                    f"「{word}」は見つかりません", 4000)
                return
            self._edit.set_multi_selection(spans)
            self._edit.setFocus()
            more = "（多いので先頭だけ）" if result["truncated"] else ""
            self.statusBar().showMessage(
                f"{len(spans)} か所を選びました{more}。Esc で1つに戻ります",
                6000)

        self._run_rx_async(
            "find_all", done, text=text, pattern=pattern, regex=regex,
            case_sensitive=(self._find_case.isChecked() if bar else True),
            limit=MAX_CURSORS, **(self._scope_limits(text) if bar else {}))

    def set_auto_indent(self, enabled):
        """改行したとき、前の行の字下げを引き継ぐか。"""
        self._auto_indent_pref = bool(enabled)
        for view in self._views:
            for edit in view.panes():
                edit.auto_indent = self._auto_indent_pref
        self._persist_settings({"auto_indent": self._auto_indent_pref})

    def set_wide_cursor(self, wide):
        wide = bool(wide)
        self._wide_cursor_pref = wide
        for view in self._views:
            for edit in view.panes():
                edit.setCursorWidth(3 if wide else 1)
        if self._act_wide_cursor.isChecked() != wide:
            blocker = QSignalBlocker(self._act_wide_cursor)
            self._act_wide_cursor.setChecked(wide)
        self._persist_settings({"wide_cursor": wide})

    def wide_cursor(self) -> bool:
        return self._edit.cursorWidth() > 1

    # ---------------------------------------------------------------
    # 拡張子別の設定(全体+上書き。editor/ext_settings.py)
    # ---------------------------------------------------------------
    def _view_extension(self, view) -> str:
        """そのタブのファイルの拡張子(小文字・ドット無し)。
        無題・ビューが無ければ ""(全体の設定に従う)。"""
        if view is None or view.doc is None:
            return ""
        return extmod.extension_of(view.doc.path)

    def _global_display_values(self) -> dict:
        """全体の表示設定の値(拡張子別の解決の土台)。"""
        return {
            "wrap_mode": self._wrap_mode,
            "wrap_column": self._wrap_column,
            "markdown_highlight": self._markdown_pref,
            "font_family": self._font_family,
            "font_size": self._font_size_base,
            "tab_width": self._tab_width,
        }

    def _effective_display(self, view) -> dict:
        """そのタブの実効の表示設定(全体に拡張子の上書きを重ねた組)。"""
        return extmod.resolve(self._global_display_values(),
                              self._ext_settings,
                              self._view_extension(view))

    def _apply_font_to_view(self, view):
        """実効のフォントとタブ幅を、1つのビューの本文へ適用する
        (保存はしない)。分割していれば両ペインへ行き渡る。

        フォントは今のものを写して family / 大きさだけ変える
        (QFont を作り直すと、太字などの他の属性が落ちてしまうため)。
        """
        effective = self._effective_display(view)
        for edit in view.panes():
            font = edit.font()
            font.setFamily(effective["font_family"])
            font.setPointSize(effective["font_size"])
            edit.setFont(font)
            edit.set_tab_width(effective["tab_width"])

    def _apply_view_display(self, view):
        """実効の表示設定(折り返し・Markdown・フォント・タブ幅)を、
        1つのビューへまとめて適用する(保存はしない)。

        文書を読み込んだとき・名前を付けて保存したときのように、
        そのタブの拡張子が決まった(変わった)タイミングで呼ぶ。"""
        self._apply_wrap_to_view(view)
        self._update_markdown_highlight(view)
        self._apply_font_to_view(view)

    def apply_extension_settings(self, settings_map):
        """拡張子別の設定画面からの変更(上書きの対応)を反映して
        保存する。開いているタブは、その場でその拡張子の実効値に
        合わせ直す。保存は extension_settings キーへの差分のみ。"""
        self._ext_settings = extmod.sanitize(settings_map)
        for view in self._views:
            self._apply_view_display(view)
        self._persist_settings({
            EXTENSION_SETTINGS_KEY: {
                ext: dict(items)
                for ext, items in self._ext_settings.items()},
        })

    def show_extension_settings(self):
        """拡張子別の設定画面(editor/ext_settings_dialog.py)を開く。

        変更はその場でこの窓へ反映され、設定へ保存される
        (apply_extension_settings 経由)。"""
        current_ext = self._view_extension(self._current_view())
        dialog = ExtensionSettingsDialog(
            self, settings_map=self._ext_settings,
            global_values=self._global_display_values(),
            extensions=self._known_extensions(),
            current_extension=current_ext or "txt",
            on_change=self.apply_extension_settings)
        dialog.exec()

    def extension_settings(self) -> dict:
        """設定へ保存している上書き分(拡張子 → 項目 → 値)の写し。"""
        return {ext: dict(items)
                for ext, items in self._ext_settings.items()}

    def _known_extensions(self) -> list:
        """設定済みと、開いているタブの拡張子の並び(画面の候補用)。"""
        found = set(self._ext_settings)
        for view in self._views:
            ext = self._view_extension(view)
            if ext:
                found.add(ext)
        return sorted(found)

    # ---------------------------------------------------------------
    # 折り返し(見た目だけ。文書の内容は変えない)
    # ---------------------------------------------------------------
    def _apply_wrap_to_view(self, view):
        """そのタブの実効の方式・桁数を、本文へ適用する(保存はしない)。
        分割していれば両ペインへ行き渡る。"""
        effective = self._effective_display(view)
        if effective["wrap_mode"] == WRAP_MODE_NONE:
            wrap_mode = QPlainTextEdit.LineWrapMode.NoWrap
        else:
            # 「桁数」も「ウィンドウ幅」も、折り返し自体は窓幅で
            # 行う。「桁数」は右の余白で見える幅を狭めて実現する。
            wrap_mode = QPlainTextEdit.LineWrapMode.WidgetWidth
        # 桁数は、方式が「桁数」のときだけ余白を取る。
        column = (effective["wrap_column"]
                  if effective["wrap_mode"] == WRAP_MODE_COLUMN else None)
        for edit in view.panes():
            edit.setLineWrapMode(wrap_mode)
            edit.set_wrap_column(column)

    def _apply_wrap_mode(self):
        """方式・桁数を、全部のタブへ適用する(保存はしない)。

        各タブは自分の拡張子の実効値で適用される(上書きのある
        タブは、全体を変えても上書きのまま)。"""
        for view in self._views:
            self._apply_wrap_to_view(view)

    def _apply_wrap_column(self):
        """桁数を全部のタブへ伝える(各タブは実効値で適用)。"""
        for view in self._views:
            self._apply_wrap_to_view(view)

    def set_wrap_mode(self, mode):
        if mode not in WRAP_MODES:
            mode = DEFAULT_WRAP_MODE
        self._wrap_mode = mode
        self._apply_wrap_mode()
        for name, action in self._wrap_actions.items():
            if action.isChecked() != (name == mode):
                blocker = QSignalBlocker(action)
                action.setChecked(name == mode)
        self._persist_settings({"wrap_mode": mode})

    def wrap_mode(self) -> str:
        return self._wrap_mode

    def set_wrap_column(self, column):
        try:
            column = int(column)
        except (TypeError, ValueError):
            return
        if column <= 0:
            return
        self._wrap_column = column
        if self._wrap_mode == WRAP_MODE_COLUMN:
            self._apply_wrap_column()
        self._persist_settings({"wrap_column": column})

    def wrap_column(self) -> int:
        return self._wrap_column

    def _ask_wrap_column(self):
        try:
            value, ok = QInputDialog.getInt(
                self, APP_NAME, "折り返しの桁数", self._wrap_column,
                8, 1000, 1)
            if ok:
                self.set_wrap_column(value)
                # 桁数を決めたら、その方式で見えるように切り替える。
                if self._wrap_mode != WRAP_MODE_COLUMN:
                    self.set_wrap_mode(WRAP_MODE_COLUMN)
        except Exception as e:  # noqa: BLE001  スロットで投げ切らない
            self.statusBar().showMessage(f"設定できませんでした ({e})")

    # ---------------------------------------------------------------
    # Markdown の色付け(拡張子で判定し、希望で切り替える)
    # ---------------------------------------------------------------
    def _update_markdown_highlight(self, view=None):
        """そのタブのファイルが Markdown なら色付けを効かせる。

        効くのは、利用者の希望(設定 markdown_highlight)が入っていて、
        かつ拡張子が .md / .markdown のときだけ。ただし、その拡張子に
        拡張子別の上書き(markdown_highlight)があれば、そちらが
        そのまま効く(.md で切ることも、.txt で入れることもできる)。
        view が無ければ全部のタブへ適用する。"""
        if view is None:
            for item in self._views:
                self._update_markdown_highlight(item)
            return
        ext = self._view_extension(view)
        overrides = self._ext_settings.get(ext) or {}
        if "markdown_highlight" in overrides:
            enabled = bool(overrides["markdown_highlight"])
        else:
            enabled = bool(self._markdown_pref) \
                and ext in MARKDOWN_EXTENSIONS
        if view.highlighter is not None:
            view.highlighter.set_markdown_enabled(enabled)

    def set_markdown_highlight(self, enabled):
        enabled = bool(enabled)
        self._markdown_pref = enabled
        if self._act_markdown.isChecked() != enabled:
            blocker = QSignalBlocker(self._act_markdown)
            self._act_markdown.setChecked(enabled)
        self._update_markdown_highlight()
        self._persist_settings({"markdown_highlight": enabled})

    def markdown_highlight(self) -> bool:
        """利用者の希望(設定値)。実際に効いているかは拡張子にも
        よるので、ハイライタ側の markdown_enabled を見ること。"""
        return self._markdown_pref

    def _apply_color_scheme_to_view(self, view):
        """実効の配色(プリセット+上書き)を、1つのビューの本文と
        ハイライタへ反映する。"""
        scheme = colormod.resolve_scheme(
            self._color_scheme_name, self._color_overrides)
        for edit in view.panes():
            edit.apply_colors(scheme)
        if view.highlighter is not None:
            view.highlighter.set_background(
                QColor(scheme["star_background"]))
            view.highlighter.set_markdown_colors(scheme)

    def _apply_color_scheme_to_views(self):
        """実効の配色(プリセット+上書き)を全部のタブへ反映する。"""
        for view in self._views:
            self._apply_color_scheme_to_view(view)

    def _sync_scheme_actions(self):
        for scheme_name, action in self._scheme_actions.items():
            if action.isChecked() != (scheme_name == self._color_scheme_name):
                blocker = QSignalBlocker(action)
                action.setChecked(scheme_name == self._color_scheme_name)

    def apply_color_scheme(self, name):
        """配色プリセット(editor/colors.py)を切り替えて保存する。

        上書きした項目はそのまま残り、上書きの無い項目は新しい
        プリセットに追随する。"""
        if name not in colormod.COLOR_SCHEMES:
            name = colormod.DEFAULT_SCHEME
        self._color_scheme_name = name
        self._apply_color_scheme_to_views()
        self._sync_scheme_actions()
        self._persist_settings({"color_preset": name})

    def apply_color_settings(self, name, overrides):
        """色の設定画面からの変更(プリセットと上書き)を反映して保存する。"""
        if name not in colormod.COLOR_SCHEMES:
            name = colormod.DEFAULT_SCHEME
        self._color_scheme_name = name
        self._color_overrides = colormod.sanitize_overrides(overrides)
        self._apply_color_scheme_to_views()
        self._sync_scheme_actions()
        self._persist_settings({
            "color_preset": name,
            "color_overrides": dict(self._color_overrides),
        })

    def show_color_settings(self):
        """色の設定画面(editor/color_dialog.py)を開く。

        変更はその場でこの窓へ反映され、設定へ保存される
        (apply_color_settings 経由)。"""
        dialog = ColorSettingsDialog(
            self, preset_name=self._color_scheme_name,
            overrides=self._color_overrides,
            on_change=self.apply_color_settings)
        dialog.exec()

    def color_scheme_name(self) -> str:
        return self._color_scheme_name

    def color_overrides(self) -> dict:
        return dict(self._color_overrides)

    def apply_keymap_settings(self, overrides):
        """キー割り当ての画面からの変更(上書き分)を反映して保存する。

        実効の表を作り直し、登録済みのアクションと検索バーの
        ショートカットへ付け直す(開いているこの窓にその場で効く)。
        保存は keymap キーへの差分(丸ごと書き換えはしない)。"""
        self._keymap_overrides = keymapmod.sanitize_overrides(overrides)
        self._keymap = keymapmod.merge_keymap(self._keymap_overrides)
        self._apply_keymap_to_actions()
        # 登録マクロのショートカットは、組み込みとの重なりで付け
        # 直しが要るので、こちらも作り直す。
        self._rebuild_registered_macro_menu()
        self._persist_settings({KEYMAP_KEY: dict(self._keymap_overrides)})

    def _apply_keymap_to_actions(self):
        """実効のキー割り当てを、_action で登録したアクションと
        検索バーの次・前へのショートカットへ付け直す。"""
        for name, actions in self._keymap_actions.items():
            keys = self._shortcut_keys_for(name)
            sequence = QKeySequence(keys) if keys else QKeySequence()
            for action in actions:
                action.setShortcut(sequence)
        for name, shortcut in (("find_next", self._find_next_shortcut),
                               ("find_prev", self._find_prev_shortcut)):
            if shortcut is not None:
                keys = self._shortcut_keys_for(name)
                shortcut.setKey(
                    QKeySequence(keys) if keys else QKeySequence())

    def show_keymap_settings(self):
        """キー割り当ての画面(editor/keymap_dialog.py)を開く。

        変更はその場でこの窓へ反映され、設定へ保存される
        (apply_keymap_settings 経由)。"""
        dialog = KeymapSettingsDialog(
            self, keymap=self._keymap,
            on_change=self.apply_keymap_settings)
        dialog.exec()

    def keymap(self) -> dict:
        """実効のキー割り当て(命令名 → キー)の写し。"""
        return dict(self._keymap)

    def keymap_conflicts(self):
        """重なっているキー → 命令名の並び(COMMAND_LABELS の順)。

        表(と保存される上書き分)はそのままにして、実行時の
        付け方だけ _shortcut_keys_for が先勝ちで決める。"""
        by_key = {}
        for name, _label in keymapmod.COMMAND_LABELS:
            keys = self._keymap.get(name) or ""
            if keys:
                normalized = QKeySequence(keys).toString(
                    QKeySequence.SequenceFormat.PortableText)
                by_key.setdefault(normalized, []).append(name)
        return {keys: names for keys, names in by_key.items()
                if len(names) > 1}

    def _shortcut_keys_for(self, name, table=None):
        """その命令に実際に付けるキー。

        重なりがあるキーは、並び(COMMAND_LABELS)で先の命令が
        持ち、後ろの命令には付けない。両方に付けると Qt の
        ショートカットの競合でどちらも効かなくなるため。表は
        変えないので、重なりはキー割り当ての画面で見て直せる。"""
        table = self._keymap if table is None else table
        keys = table.get(name) or ""
        if not keys:
            return ""
        normalized = QKeySequence(keys).toString(
            QKeySequence.SequenceFormat.PortableText)
        for other, _label in keymapmod.COMMAND_LABELS:
            if other == name:
                break
            other_keys = table.get(other) or ""
            if other_keys and QKeySequence(other_keys).toString(
                    QKeySequence.SequenceFormat.PortableText) == normalized:
                return ""
        return keys

    def keymap_overrides(self) -> dict:
        """設定へ保存している上書き分(既定と違う項目だけ)の写し。"""
        return dict(self._keymap_overrides)

    def font_size(self) -> int:
        return self._edit.font_size()

    def _on_font_size_changed(self, size, view=None):
        # Ctrl+ホイールは連続して流れてくるので、設定への保存は
        # その場ではせず、止まってから最後の差分を1回だけ書く
        # (遅延保存)。控えへの反映はその場で行う。
        if view is None:
            view = self._current_view()
        self._pending_font_size = size
        # 書き戻し先は、そのタブに効いている大きさの出どころ。
        # その拡張子に大きさの上書きがあれば上書きへ、無ければ
        # 全体の大きさへ(従来どおり、他のタブにも同じ大きさが
        # 当たる)。上書きのある他のタブは、自分の上書きのまま。
        ext = self._view_extension(view)
        overrides = self._ext_settings.get(ext) or {}
        if ext and "font_size" in overrides:
            updated = {name: dict(items)
                       for name, items in self._ext_settings.items()}
            updated[ext]["font_size"] = size
            self._ext_settings = extmod.sanitize(updated)
            self._pending_font_persist = {
                EXTENSION_SETTINGS_KEY: {
                    name: dict(items)
                    for name, items in self._ext_settings.items()},
            }
        else:
            self._font_size_base = size
            self._pending_font_persist = {"font_size": size}
        self._font_save_timer.start()
        for item in self._views:
            self._apply_font_to_view(item)

    def _flush_pending_font_size(self):
        """たまっているフォントの大きさの保存を、いま書く。"""
        if self._pending_font_persist is None:
            self._pending_font_size = None
            return
        updates = self._pending_font_persist
        self._pending_font_persist = None
        self._pending_font_size = None
        self._font_save_timer.stop()
        self._persist_settings(updates)

    # ---------------------------------------------------------------
    # アウトラインと左ペインの情報
    # ---------------------------------------------------------------
    def _rebuild_outline(self, view=None):
        if view is None:
            view = self._current_view()
        if view is None:
            return
        entries, truncated = outline.extract_outline_ex(
            view.edit.toPlainText(), self._outline_rx,
            limit=outline.OUTLINE_ENTRY_LIMIT)
        view.heading_bar.set_entries(
            entries, view.active_edit().textCursor().blockNumber())
        view.outline_pane.set_outline(
            outline.build_outline_tree(entries), truncated=truncated)

    def _center_cursor(self, target=None):
        """カーソルが中央に来るようスクロールする。マクロの再生中
        は行わない。

        再生中は、命令の合間にイベント処理が入らないまま次の命令
        が続く。文書全体の置換(replace_all)の直後はレイアウトが
        大きく作り直される途中で、その状態で中央寄せを繰り返すと
        Qt のレイアウトに触れて落ちる(実測: replace_all の後に
        goto_line をループで呼ぶと落ちた。2026-11-14)。再生中の
        スクロールは見た目だけの話なので、再生が終わってからの
        利用者の操作に任せる。"""
        if self._replaying:
            return
        (target if target is not None else self._edit).centerCursor()

    def _jump_to_line(self, line_number, view=None):
        if view is None:
            view = self._current_view()
        if view is None:
            return
        if view is not self._current_view():
            self._activate_view(view)
        document = view.edit.document()
        if line_number < 0 or line_number >= document.blockCount():
            return
        # ブロック番号で引く。findBlockByLineNumber は折り返した
        # 「見た目の行」で数えるので、長い行があると別の行へ飛ぶ。
        block = document.findBlockByNumber(line_number)
        cursor = QTextCursor(block)
        # 飛ぶ先は、分割していれば現在のペイン(見ている側)。
        target = view.active_edit()
        target.setTextCursor(cursor)
        self._center_cursor(target)
        target.setFocus()

    def _file_size_text(self, view=None):
        if view is None:
            view = self._current_view()
        path = view.doc.path if view is not None else None
        if path:
            try:
                return f"{os.path.getsize(path):,} バイト"
            except OSError:
                pass
        return "—"

    def _refresh_pane_info(self, view=None):
        if view is None:
            view = self._current_view()
        if view is None:
            return
        doc = view.doc
        label = text_encoding.ENCODING_LABELS.get(doc.encoding,
                                                  doc.encoding)
        format_text = (
            f"{label} / BOM {'あり' if doc.bom else 'なし'} / "
            f"{docmod.NEWLINE_LABELS.get(doc.newline, '')}")
        if doc.lossy_decode:
            format_text += " / 一部読み替えあり"
        view.outline_pane.set_file_info(
            path=doc.path, format_text=format_text,
            size_text=self._file_size_text(view))
        self._refresh_pane_counts(view)

    def _refresh_pane_counts(self, view=None):
        if view is None:
            view = self._current_view()
        if view is None:
            return
        document = view.edit.document()
        # 文字数は characterCount で数える(toPlainText の全文コピーは
        # 大きい文書で打鍵のたびに重い。characterCount は末尾の段落
        # 区切りを1つ余分に数えるので、その分を引く)。
        view.outline_pane.set_counts(
            document.blockCount(), max(0, document.characterCount() - 1))

    # ---------------------------------------------------------------
    # アウトライン・強調の正規表現の設定
    # ---------------------------------------------------------------
    def show_pattern_settings(self):
        try:
            dialog = PatternSettingsDialog(
                self._outline_pattern_text, self._highlight_pattern_text,
                self)
            if dialog.exec() == QDialog.DialogCode.Accepted:
                outline_text, highlight_text = dialog.values()
                self._set_patterns(outline_text, highlight_text)
        except Exception as e:  # noqa: BLE001  スロットで投げ切らない
            self.statusBar().showMessage(f"設定を開けませんでした ({e})")

    def _set_patterns(self, outline_text, highlight_text):
        """正規表現を差し替え、開いている窓へ即反映して保存する。

        適用の前に「適用中」の印を立てる。適用の途中で固まれば印が
        残り、次回の起動で既定に戻る(起動時の保険)。"""
        self._arm_pattern_guard()
        self._outline_pattern_text = outline_text
        self._highlight_pattern_text = highlight_text
        self._outline_rx = outline.compile_pattern(outline_text)
        self._highlight_rx = outline.compile_pattern(highlight_text)
        for view in self._views:
            if view.highlighter is not None:
                view.highlighter.set_pattern(self._highlight_rx)
        self._rebuild_outline()
        # 既定と同じ式は、文字列ではなく空で保存する(空 = 組み込み
        # 既定を使う、という決め)。こうしておくと、組み込み既定を
        # あとで良くしたときに、保存済みの窓も追随する。
        updates = {
            "outline_pattern": (
                "" if outline_text == outline.DEFAULT_OUTLINE_PATTERN
                else outline_text),
            "highlight_pattern": (
                "" if highlight_text == outline.DEFAULT_HIGHLIGHT_PATTERN
                else highlight_text),
        }
        if self._pattern_guard_armed:
            # 適用が済んだので、印も同じ書き込みで消す。
            updates[PATTERN_APPLYING_KEY] = False
            self._pattern_guard_armed = False
        self._persist_settings(updates)

    # ---------------------------------------------------------------
    # 表示の更新
    # ---------------------------------------------------------------
    def _refresh_title(self):
        dirty = self._edit.document().isModified()
        name = self._doc.display_name
        self.setWindowTitle(
            f"{name}{' *' if dirty else ''} - {APP_NAME} {EDDY_VERSION}")

    def _refresh_status_labels(self):
        label = text_encoding.ENCODING_LABELS.get(self._doc.encoding,
                                                  self._doc.encoding)
        text = f"{label} / {docmod.NEWLINE_LABELS.get(self._doc.newline, '')}"
        if self._doc.lossy_decode:
            text += " / 一部読み替えあり"
        if self._doc.mixed_newlines:
            # 混在のままでは保存しない(明示的な保存のときに、混在
            # のままか・どちらへ統一かを聞く)。統一を選んで保存
            # すれば mixed_newlines が落ち、表示も _refresh_all
            # 経由で一緒に消える。
            text += " / 改行混在（保存時に選びます）"
        if docmod.link_kind(self._doc.path):
            # 保存先がリンク(シンボリック／ハード)。保存でリンクを
            # 保つ作法が効く相手だと分かるよう、印を出す。
            text += " / リンク"
        self._enc_label.setText(text)

    def _refresh_position(self):
        cursor = self._edit.textCursor()
        line = cursor.blockNumber() + 1
        column = cursor.positionInBlock() + 1
        text = f"{line} 行 {column} 桁"
        if cursor.hasSelection():
            # 選択範囲の文字数と行数。改行は1文字に数える(選択文字列
            # では段落の区切りが U+2029 で、そのまま1文字)。
            # 行数は、選択の文字がまたがっている行の数(末尾が次の
            # 行頭ちょうどのときは、その行は数えない)。
            chars = len(cursor.selectedText())
            document = self._edit.document()
            start_block = document.findBlock(
                cursor.selectionStart()).blockNumber()
            end_pos = cursor.selectionEnd()
            if end_pos > cursor.selectionStart():
                end_pos -= 1
            end_block = document.findBlock(end_pos).blockNumber()
            text += f"（選択 {chars} 文字 / {end_block - start_block + 1} 行）"
        self._pos_label.setText(text)
        self._outline_pane.set_cursor_position(line, column)

    def _refresh_all(self, view=None):
        """窓の表示を、今のタブ(または渡されたビュー)に合わせ直す。"""
        if view is None:
            view = self._current_view()
        if view is None:
            return
        if view is self._current_view():
            self._refresh_title()
            self._refresh_status_labels()
            self._refresh_position()
        self._update_markdown_highlight(view)
        self._refresh_pane_info(view)
        # ここで同期的に作り直すので、編集の追随で予約された分は
        # 要らない(二重に走らせない)。
        view.outline_timer.stop()
        self._rebuild_outline(view)

    # ---------------------------------------------------------------
    # 開く・新規
    # ---------------------------------------------------------------
    def open_path(self, path) -> bool:
        """ファイルをタブとして開く。失敗したら理由をステータスに
        出して False。

        既にタブにあれば、そのタブを前に出すだけ(読み直さない)。
        今のタブが手付かずの無題なら、そこへ読み込む(起動直後に
        空のタブが残らないように)。それ以外は新しいタブを足す。
        未保存の編集があっても確認は出さない(今のタブはそのまま
        残るので、捨てることにはならない)。"""
        existing = self.find_view_for_path(path)
        if existing is not None:
            self._activate_view(existing)
            existing.active_edit().setFocus()
            # 「最近使った」順は、タブを前に出したことも使うこと
            # として数える(履歴の先頭へ繰り上がる)。
            self._note_recent_file(existing.doc.path)
            return True
        try:
            doc = docmod.load_document(path)
        except OSError as e:
            self.statusBar().showMessage(f"開けませんでした: {path} ({e})")
            return False
        current = self._current_view()
        if current is not None and self._is_pristine(current):
            view = current
        else:
            view = self._add_view()
            self._activate_view(view)
        self._apply_loaded_doc(view, doc)
        self._show_load_notices(doc)
        self._note_recent_file(doc.path)
        view.active_edit().setFocus()
        return True

    def _apply_loaded_doc(self, view, doc, *, text=None, modified=False,
                          external_pending=False):
        """読み込んだ(または控えから戻した)文書をビューへ据える。

        text を渡すと、文書モデルの本文ではなくその文字列を表示
        する(控えの復元用。行ごとの改行種別の控えは使わず、文書の
        改行設定で描く)。監視の張り替えもここで行う。"""
        view.doc = doc
        view.suppress_change_record = True
        try:
            view.edit.setPlainText(doc.text if text is None else text)
        finally:
            view.suppress_change_record = False
        if text is None:
            # 行ごとの改行種別の控えを本文へ渡す(改行記号の描き分け用)。
            view.edit.set_line_newlines(doc.line_newlines, doc.newline)
        else:
            view.edit.set_line_newlines(None, doc.newline)
        # 読み込んだ内容が編集マークの基準になる。
        view.edit.clear_edited_lines()
        view.edit.forget_last_edit()
        # ブックマークは前の文書の印なので、開き直したら消す。
        view.edit.clear_bookmarks()
        view.edit.document().setModified(modified)
        # 分割していれば、控えの消去(編集マーク・ブックマーク)は
        # 共有の置き場に効くので、もう片方の行番号も合わせ直す。
        view.refresh_pane_areas()
        view.external_change_pending = external_pending
        self._update_tab_label(view)
        self._update_watcher(view)
        # 拡張子が決まったので、表示設定はその拡張子の実効値に
        # 合わせ直す(拡張子別の設定)。
        self._apply_view_display(view)
        if view is self._current_view():
            self._refresh_all()
        else:
            self._refresh_pane_info(view)
            self._rebuild_outline(view)

    def _set_loaded_doc(self, doc):
        """読み込んだ文書を今のタブに据える(開く・再読み込みの
        共通処理)。読み替え・改行混在の知らせもここで出す。"""
        self._apply_loaded_doc(self._current_view(), doc)
        self._show_load_notices(doc)

    def _show_load_notices(self, doc):
        notices = []
        if doc.lossy_decode:
            notices.append(
                "一部の文字を読み替えました（保存すると置換文字で書かれます）")
        if doc.mixed_newlines:
            notices.append(
                "改行コードが混在しています"
                "（保存するときに、混在のままか統一かを聞きます）")
        if notices:
            self.statusBar().showMessage("。".join(notices))

    def reload_from_disk(self) -> bool:
        """ディスクの内容で読み直す(外部変更の再読み込み)。

        未保存の編集があるときは呼ばない前提(呼び側で切り分ける)。"""
        path = self._doc.path
        if not path:
            return False
        try:
            doc = docmod.load_document(path)
        except OSError as e:
            self.statusBar().showMessage(f"再読み込みできませんでした ({e})")
            return False
        self._set_loaded_doc(doc)
        self.statusBar().showMessage("再読み込みしました", 4000)
        return True

    def open_dialog(self):
        try:
            start = os.path.dirname(self._doc.path) if self._doc.path else ""
            path, _ = QFileDialog.getOpenFileName(
                self, "開く", start, "すべてのファイル (*)")
            if path:
                self.open_path(path)
        except Exception as e:  # noqa: BLE001  スロットで投げ切らない
            self.statusBar().showMessage(f"開けませんでした ({e})")

    def new_document(self):
        """新しい無題のタブを開く。確認は出さない(今のタブは
        そのまま残る)。"""
        view = self._add_view()
        self._activate_view(view)
        view.active_edit().setFocus()
        self._schedule_session_save()

    # ---------------------------------------------------------------
    # 最近使ったファイル
    # ---------------------------------------------------------------
    def recent_files(self):
        """最近使ったファイルの並び(新しい順)。控えを返す。"""
        return list(self._recent_files)

    def _note_recent_file(self, path):
        """開いた(または名前を付けて保存した)ファイルを履歴の
        先頭へ。並びが変わったときだけ設定へ流す。"""
        if not path:
            return
        updated = remember_recent_file(self._recent_files, path)
        if updated != self._recent_files:
            self._recent_files = updated
            self._persist_settings({RECENT_FILES_KEY: list(updated)})

    def _forget_recent_file(self, path):
        """履歴から1件外す(無くなったファイルを選んだとき)。"""
        key = os.path.normcase(os.path.abspath(path))
        updated = [item for item in self._recent_files
                   if os.path.normcase(os.path.abspath(item)) != key]
        if updated != self._recent_files:
            self._recent_files = updated
            self._persist_settings({RECENT_FILES_KEY: list(updated)})

    def clear_recent_files(self):
        """履歴を全部消す(サブメニューの「履歴を消す」)。"""
        if not self._recent_files:
            return
        self._recent_files = []
        self._persist_settings({RECENT_FILES_KEY: []})

    def open_recent_file(self, path) -> bool:
        """履歴の項目から開く。

        既にタブに開いているファイルなら読み直さず、そのタブを
        前に出す。無くなっているファイルは、ダイアログを出さず
        静かに失敗して、履歴からも外す(タブに残っていても、
        履歴の項目としては外す。文書そのものはタブに残る)。"""
        if not os.path.isfile(path):
            self._forget_recent_file(path)
            self.statusBar().showMessage(
                f"ファイルが見つかりませんでした: {path}", 4000)
            return False
        existing = self.find_view_for_path(path)
        if existing is not None:
            self._activate_view(existing)
            existing.active_edit().setFocus()
            self._note_recent_file(existing.doc.path)
            return True
        return self.open_path(path)

    # ---------------------------------------------------------------
    # 外部で変更されたファイルの監視
    # ---------------------------------------------------------------
    def _update_watcher(self, view=None):
        """そのビューの監視対象を、その文書のファイルに合わせる。"""
        if view is None:
            view = self._current_view()
        if view is None:
            return
        path = view.doc.path
        if view.watched_path and view.watched_path != path:
            view.watcher.removePath(view.watched_path)
            view.watched_path = None
        if path and os.path.exists(path):
            if path not in view.watcher.files():
                view.watcher.addPath(path)
            view.watched_path = path
        else:
            view.watched_path = None

    def _on_watched_file_changed(self, view, _path):
        # 自分の保存(原子的な置き換え)でも発火する。ディスクの印が
        # 控えと一致していれば自分の書き込みなので、監視を張り直す
        # だけ(置き換えで監視が外れるため)。
        if not docmod.external_changed(view.doc):
            self._update_watcher(view)
            return
        if view is self._current_view():
            self._handle_external_change(view)
        else:
            # 裏のタブは印だけ立てて、前に出たときに決着させる
            # (_on_current_tab_changed が _handle_external_change を
            # 呼ぶ)。編集中に裏でダイアログは出さない。
            view.external_change_pending = True

    def _handle_external_change(self, view=None):
        """外部で変わったことへの反応(今のタブについて)。

        未保存の編集が無ければ再読み込みを提案する。編集中なら、
        打鍵の邪魔をしないよう知らせるだけに留め、上書きの可否は
        保存直前の確認(更新時刻のチェック)に任せる。"""
        if view is None:
            view = self._current_view()
        if view is None or view.doc.path is None:
            return
        if not docmod.external_changed(view.doc):
            view.external_change_pending = False
            return
        if view.is_modified():
            view.external_change_pending = True
            self.statusBar().showMessage(
                "このファイルは外部で変更されました"
                "（編集中の内容はそのままです。保存するときに確認します）", 0)
            return
        # 未編集なら、ここで決着させる(再読み込みするかどうかは
        # 利用者が決める)。印は落とすので、断っても次の外部変更
        # までは聞き直さない。
        view.external_change_pending = False
        if self._ask_reload_external():
            self.reload_from_disk()

    @property
    def external_change_pending(self) -> bool:
        """外部変更があり、まだ決着していない(編集中に知らされた)か。"""
        return self._external_change_pending

    def _ask_reload_external(self) -> bool:
        if self.ask_external_reload is not None:
            return bool(self.ask_external_reload())
        answer = QMessageBox.question(
            self, APP_NAME,
            "このファイルは外部で変更されました。\n再読み込みしますか？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes)
        return answer == QMessageBox.StandardButton.Yes

    # ---------------------------------------------------------------
    # 保存
    # ---------------------------------------------------------------
    def _sync_text(self):
        self._doc.text = self._edit.toPlainText()
        # 行ごとの改行種別も、本文が追随させている今の並びへ合わせる
        # (混在の判定は、読み込み時点の控えではなく今の状態でする)。
        # 控えが無いビュー(控えから戻した下書き等)では、文書側の
        # 控え(読み込み時の並び)をそのまま使う。
        kinds = self._edit.line_newlines()
        if kinds is not None:
            self._doc.line_newlines = kinds
            self._doc.mixed_newlines = docmod.kinds_are_mixed(kinds)

    def _current_line_newline_kinds(self):
        """「混在のまま」保存に使う、行ごとの改行種別の今の並び。

        本文の控えがあればそれ、無ければ文書側の控え(読み込み時の
        並び)。どちらも無ければ None(その場合は文書の改行設定で
        補って書かれる)。"""
        kinds = self._edit.line_newlines()
        if kinds is not None:
            return kinds
        return self._doc.line_newlines

    def _ask_mixed_newline_choice(self):
        """改行が混在した文書を保存するときの3択。

        戻り値は "keep"(混在のまま) / "crlf"(CRLF に統一) /
        "lf"(LF に統一) / None(やめる。窓を閉じた場合もこちら)。
        差し替え口(ask_mixed_newline)があればそちらを使う。"""
        if self.ask_mixed_newline is not None:
            return self.ask_mixed_newline()
        box = QMessageBox(self)
        box.setWindowTitle(APP_NAME)
        box.setText(
            "改行コードが混在しています。\n"
            "保存するときの改行をどうしますか？")
        keep_button = box.addButton(
            "混在のまま", QMessageBox.ButtonRole.AcceptRole)
        crlf_button = box.addButton(
            "CRLF に統一", QMessageBox.ButtonRole.AcceptRole)
        lf_button = box.addButton(
            "LF に統一", QMessageBox.ButtonRole.AcceptRole)
        box.addButton(QMessageBox.StandardButton.Cancel)
        box.setDefaultButton(keep_button)
        box.exec()
        clicked = box.clickedButton()
        if clicked is keep_button:
            return "keep"
        if clicked is crlf_button:
            return "crlf"
        if clicked is lf_button:
            return "lf"
        return None

    def _mixed_newline_save_args(self):
        """明示的な保存(上書き保存・名前を付けて保存)の前に、改行の
        混在をどう扱うか決める。

        混在していなければ {}(引数なし=従来どおり)。混在していれば
        利用者に聞き、決まったら save_to へ渡す引数の dict、やめた
        ら None を返す。ダイアログ無しで書く経路(save_to の直接の
        呼び出しや、grep して置換の一括書き込み)では通らないので、
        そちらでは聞かれない。"""
        self._sync_text()
        if not self._doc.mixed_newlines:
            return {}
        choice = self._ask_mixed_newline_choice()
        if choice == "keep":
            return {"line_newlines": self._current_line_newline_kinds()}
        if choice == "crlf":
            return {"newline": docmod.CRLF}
        if choice == "lf":
            return {"newline": docmod.LF}
        self.statusBar().showMessage(
            "保存をやめました（改行の扱いが選ばれていません）", 8000)
        return None

    def save(self) -> bool:
        """上書き保存。保存先が無ければ「名前を付けて保存」に回す。

        改行が混在していれば、保存の前に3択で聞く(やめたら保存
        しない)。"""
        if self._doc.path is None:
            return self.save_as()
        args = self._mixed_newline_save_args()
        if args is None:
            return False
        return self.save_to(self._doc.path, **args)

    def save_to(self, path, encoding=None, newline=None, bom=None,
                line_newlines=None) -> bool:
        """ダイアログ無しで、指定の形式で書く(呼び側・テスト用)。

        改行の混在の3択はここでは聞かない(聞くのは save /
        save_as の仕事で、決まった結果を newline / line_newlines で
        受け取る)。line_newlines を渡すと、行ごとの改行を保って
        書く(「混在のまま」)。

        保存の前の確認が2つある(どちらも黙って進めない):
          - 上書き先が開いているファイル自身で、開いた後に外部で
            変わっていたら、上書きしてよいか確かめる
          - 保存先の文字コードで書けない文字があれば、置換文字に
            化けるのを承知で書くか確かめる"""
        self._sync_text()
        if (path is not None and self._doc.path is not None
                and os.path.normcase(os.path.abspath(path))
                == os.path.normcase(os.path.abspath(self._doc.path))
                and docmod.external_changed(self._doc)):
            if not self._confirm_external_overwrite():
                self.statusBar().showMessage(
                    "保存をやめました（ファイルが外部で変更されています）",
                    8000)
                return False
        enc = encoding if encoding is not None else self._doc.encoding
        bad = docmod.find_unencodable(self._doc.text, enc)
        errors = "strict"
        if bad:
            if not self._confirm_unencodable_save(bad, enc):
                self.statusBar().showMessage(
                    "保存をやめました（書けない文字があります）", 8000)
                return False
            errors = "replace"
        try:
            docmod.save_document(self._doc, path=path, encoding=encoding,
                                 newline=newline, bom=bom, errors=errors,
                                 line_newlines=line_newlines,
                                 ask_hardlink=self._ask_hardlink_save_choice,
                                 ask_no_backup=self._ask_no_backup_save_choice)
        except docmod.SaveCancelled:
            self.statusBar().showMessage(
                "保存をやめました（確認でやめるが選ばれました）", 8000)
            return False
        except (OSError, UnicodeEncodeError, ValueError) as e:
            self.statusBar().showMessage(f"保存できませんでした: {e}")
            return False
        self._edit.document().setModified(False)
        self._external_change_pending = False
        # 描き分けの控えも、実際に書いた内容に合わせ直す
        # (doc.line_newlines は save_document が書いたバイト列から
        # 数え直してある。統一すればそろい、混在のままなら混在のまま)。
        self._edit.set_line_newlines(self._doc.line_newlines,
                                     self._doc.newline)
        # 保存した内容が編集マークの新しい基準になる。
        self._edit.clear_edited_lines()
        # 分割していれば、もう片方の行番号(編集マーク)も合わせ直す。
        self._current_view().refresh_pane_areas()
        self._refresh_all()
        self._update_watcher()
        # 名前を付けて保存して拡張子が付いた(変わった)ら、表示
        # 設定はその拡張子の実効値に切り替える(拡張子別の設定)。
        self._apply_view_display(self._current_view())
        # 名前を付けて保存したら、そのファイルも履歴に入れる
        # (無題の新規文書は、名前が付くまでは入らない)。
        self._note_recent_file(self._doc.path)
        self.statusBar().showMessage("保存しました", 4000)
        return True

    def _ask_hardlink_save_choice(self, target):
        """保存先がハードリンクのときの行き先を聞く。

        戻り値は document 側の語("shared"=共有したまま上書きする
        / "separate"=このファイルだけ切り離して保存する /
        "cancel"=やめる)。差し替え口(ask_hardlink_save)があれば
        そちらを使う。既定は「やめる」(黙って進めない作法に
        合わせる)。"""
        if self.ask_hardlink_save is not None:
            return self.ask_hardlink_save(target)
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Question)
        box.setWindowTitle(APP_NAME)
        box.setText(
            "このファイルは、ほかの名前と中身を共有しています"
            "（ハードリンク）。\nどう保存しますか？")
        shared_button = box.addButton(
            "共有したまま上書きする", QMessageBox.ButtonRole.AcceptRole)
        separate_button = box.addButton(
            "このファイルだけ切り離して保存する",
            QMessageBox.ButtonRole.ActionRole)
        cancel_button = box.addButton(
            "やめる", QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(cancel_button)
        box.exec()
        clicked = box.clickedButton()
        if clicked is shared_button:
            return "shared"
        if clicked is separate_button:
            return "separate"
        return "cancel"

    def _ask_no_backup_save_choice(self, target):
        """控え(.bak)が作れなかったとき、そのまま書いてよいか聞く。

        戻り値は真=控えなしでそのまま書く / 偽=書かない。
        差し替え口(ask_no_backup_save)があればそちらを使う。
        既定は「書かない」(共有したままの上書きは元に戻せない
        ため、黙って進めない作法に合わせる)。"""
        if self.ask_no_backup_save is not None:
            return bool(self.ask_no_backup_save(target))
        answer = QMessageBox.question(
            self, APP_NAME,
            "控え（.bak）が作れませんでした。\n"
            "このファイルはほかの名前と中身を共有していて、"
            "そのまま上書きすると元に戻せません。\n"
            "控えなしで上書きしますか？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No)
        return answer == QMessageBox.StandardButton.Yes

    def _confirm_external_overwrite(self) -> bool:
        """開いた後に外部で変わったファイルを上書きしてよいか。"""
        if self.ask_external_overwrite is not None:
            return bool(self.ask_external_overwrite())
        answer = QMessageBox.question(
            self, APP_NAME,
            "このファイルは、開いた後に外部で変更されています。\n"
            "そのまま保存すると、外部での変更は上書きされて消えます。"
            "保存しますか？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No)
        return answer == QMessageBox.StandardButton.Yes

    def _confirm_unencodable_save(self, chars, encoding) -> bool:
        """書けない文字を置換文字にして書いてよいか。"""
        if self.ask_unencodable_save is not None:
            return bool(self.ask_unencodable_save(list(chars)))
        preview = "、".join(chars[:10])
        if len(chars) > 10:
            preview += " …"
        label = text_encoding.ENCODING_LABELS.get(encoding, encoding)
        answer = QMessageBox.question(
            self, APP_NAME,
            f"保存先の文字コード（{label}）では書けない文字があります"
            f"（{preview}）。\n"
            "そのまま保存すると、それらの文字は置換文字に化けます。"
            "保存しますか？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No)
        return answer == QMessageBox.StandardButton.Yes

    def save_as(self) -> bool:
        try:
            start = self._doc.path or ""
            path, _ = QFileDialog.getSaveFileName(
                self, "名前を付けて保存", start, "すべてのファイル (*)")
            if not path:
                return False
            if self._doc.path is None:
                # 無題の文書は、形式を選ぶ画面を出さない(煩わしい
                # という Nagato の指摘、2026-11-13)。文書が持って
                # いる今の形式(新規文書の既定)でそのまま書く。
                # 形式を変えたいときは、保存したあとにステータス
                # バーの文字コード表示から変える。ただし改行が
                # 混在していれば(貼り付け等で混ざった場合)、3択は
                # ここでも聞く。
                args = self._mixed_newline_save_args()
                if args is None:
                    return False
                return self.save_to(path, **args)
            self._sync_text()
            dialog = SaveOptionsDialog(self._doc, self)
            if dialog.exec() != QDialog.DialogCode.Accepted:
                return False
            encoding, newline, bom = dialog.values()
            if newline is None:
                # 混在した文書で「混在のまま」が選ばれた(形式の
                # 画面にだけある選択)。行ごとの改行を保って書く。
                return self.save_to(
                    path, encoding=encoding, bom=bom,
                    line_newlines=self._current_line_newline_kinds())
            return self.save_to(path, encoding=encoding, newline=newline,
                                bom=bom)
        except Exception as e:  # noqa: BLE001  スロットで投げ切らない
            self.statusBar().showMessage(f"保存できませんでした ({e})")
            return False

    # ---------------------------------------------------------------
    # タスクバーの身元(Windows のみ)
    # ---------------------------------------------------------------
    def showEvent(self, event):  # noqa: N802  Qt の上書き
        super().showEvent(event)
        # 表示のたびに付け直す(窓を作り直すと HWND が変わって
        # AppUserModelID が外れるため。同じ値を同じ窓へ書くのは
        # 上書きなので害はない)。
        self._apply_taskbar_identity()

    def _apply_taskbar_identity(self) -> None:
        """窓に EDDy 専用の AppUserModelID を付ける(Windows のみ)。

        EDDy の窓は常駐・あっふ と同じプロセスで開くため、付けないと
        タスクバーで開いた側のアプリと同じボタンにまとめられてしまう。
        窓ごとにIDを書けば、EDDy は独立したボタンとグループになる。
        あわせて、タスクバーに固定(ピン留め)されたときの起動コマンド・
        アイコン・名前も書く。書かないと Python 本体が固定されて、
        押しても EDDy は開かない。起動係は eddy_launch.py(開いて
        いれば前に出し、無ければ常駐に開いてもらう)。
        Windows でなければ何もしない。付けられなくても編集は止めない。"""
        if sys.platform != "win32":
            return
        try:
            import filer_shell
            import traytools_send

            here = Path(__file__).resolve().parent.parent
            filer_shell.set_taskbar_identity(
                int(self.winId()), TASKBAR_APP_ID,
                f'"{traytools_send.pythonw_executable()}" '
                f'"{here / "eddy_launch.py"}"',
                str(_taskbar_icon_file(here)), APP_NAME)
        except Exception:  # noqa: BLE001  身元が付かないだけ。操作は止めない
            pass

    # ---------------------------------------------------------------
    # 閉じる(確認は出さない。控えが内容を守る)
    # ---------------------------------------------------------------
    def closeEvent(self, event):  # noqa: N802  Qt の上書き
        # 「保存しますか」は出さない。控えはここで書き切るので、
        # 未保存の内容も次に開いたときにタブとして戻る。
        # 遅延保存のたまりも、閉じる前に書き切る。
        # ただし控えが書けないときは別で、そのまま閉じると未保存の
        # 編集が無言で消える。書けなかったら利用者に選ばせる
        # (もう一度書く／そのまま閉じる／閉じない)。
        self._flush_pending_font_size()
        if not self._flush_session() \
                and not self._confirm_close_without_session(event):
            return
        # Python マクロのペインが出ていたら一緒に閉じる (実行
        # セッションの子プロセスを残さない。アオイの指摘
        # req-20261114-22)。
        if self._python_dialog is not None:
            try:
                self._python_dialog.close()
            except RuntimeError:
                pass
            self._python_dialog = None
            self._python_dialog_name = None
            self._python_pane_live = False
        # セッションのスロットは手放す(中身はファイルに残り、
        # 次に開く窓が引き取ってタブを戻す)。
        if self._session_path is not None and self._session_slot is not None:
            try:
                sessionmod.release(self._session_path, self._session_slot)
            except Exception:  # noqa: BLE001  閉じる処理は止めない
                pass
            self._session_slot = None
        # 監視はここで外す。窓の破棄後に監視イベントが届くと
        # (Linux の inotify では)壊れることがあるため。
        for view in self._views:
            watched = view.watcher.files()
            if watched:
                view.watcher.removePaths(watched)
            view.watched_path = None
        g = self.geometry()
        self.closed.emit([g.x(), g.y(), g.width(), g.height()])
        super().closeEvent(event)

    # ---------------------------------------------------------------
    # 編集(標準に無いもの)
    # ---------------------------------------------------------------
    def cut_to_end_of_line(self):
        """行末まで切り取り(命令 cut_to_end、既定は Ctrl+K)。

        選択範囲があれば通常の切り取り。無ければ、カーソル位置から
        行末まで(改行そのものは含めない)を切り取ってクリップボードへ
        入れる。行末にカーソルがあるときは何もしない。削除は1回の
        undo で戻せる単位にする。"""
        cursor = self._edit.textCursor()
        if cursor.hasSelection():
            self._edit.cut()
            return
        if cursor.atBlockEnd():
            return
        cursor.movePosition(QTextCursor.MoveOperation.EndOfBlock,
                            QTextCursor.MoveMode.KeepAnchor)
        text = cursor.selectedText()
        if not text:
            return
        QGuiApplication.clipboard().setText(text)
        cursor.beginEditBlock()
        cursor.removeSelectedText()
        cursor.endEditBlock()
        self._edit.setTextCursor(cursor)

    def _word_at_cursor(self):
        """カーソル位置の単語。空白や記号の上なら空文字列。"""
        cursor = self._edit.textCursor()
        block = cursor.block()
        span = wordnav.word_at(
            block.text(), cursor.position() - block.position())
        if span is None:
            return ""
        cursor.setPosition(block.position() + span[0])
        cursor.setPosition(block.position() + span[1],
                           QTextCursor.MoveMode.KeepAnchor)
        return cursor.selectedText()

    def copy_word_at_cursor(self):
        """単語をコピー(キー割り当ての命令 copy_word、既定は F5)。

        選択範囲があれば、その範囲をコピーする(通常のコピーと
        同じ)。無ければ、カーソル位置の単語をコピーする。単語の
        切り取りは写し用のカーソルで行い、本体のカーソルと選択は
        動かさない。単語が取れない位置(空白の上など)では何もしない。"""
        cursor = self._edit.textCursor()
        if cursor.hasSelection():
            self._edit.copy()
            return
        text = self._word_at_cursor()
        if text:
            QGuiApplication.clipboard().setText(text)

    def copy_current_line(self):
        """行をコピー(キー割り当ての命令 copy_line、既定は Shift+F5)。

        選択範囲があれば、その範囲をコピーする(通常のコピーと
        同じ)。無ければ、カーソルのある行全体をコピーする。行の
        後ろに改行があれば改行も含める(貼ると行として入る)。文書
        の最後の行で後ろに改行が無いときは、行の文字だけになる。
        カーソルと選択は動かさない。"""
        cursor = self._edit.textCursor()
        if cursor.hasSelection():
            self._edit.copy()
            return
        block = cursor.block()
        text = block.text()
        if block.next().isValid():
            kinds = self._edit.line_newlines()
            number = block.blockNumber()
            kind = (kinds[number]
                    if kinds is not None and 0 <= number < len(kinds)
                    else None)
            text += (kind if kind in (docmod.CRLF, docmod.LF, docmod.CR)
                     else self._doc.newline)
        QGuiApplication.clipboard().setText(text)

    def copy_append_selection(self):
        """追加コピー(キー割り当ての命令 copy_append、既定は
        Shift+F8)。選択範囲を、クリップボードの今の中身の末尾へ
        足してコピーする。選択が無ければ何もしない。矩形選択の
        ときは矩形の内容を足す(本文側の copy_append が受ける)。"""
        if self._edit.copy_append():
            return
        cursor = self._edit.textCursor()
        if not cursor.hasSelection():
            return
        clipboard = QGuiApplication.clipboard()
        clipboard.setText(
            clipboard.text()
            + self._edit.selection_text_with_newlines(cursor))

    def cut_append_selection(self):
        """追加切り抜き(キー割り当ての命令 cut_append、既定は
        Shift+F7)。選択範囲を切り取り、クリップボードの今の中身の
        末尾へ足す。選択が無ければ何もしない。切り取りは1回の
        undo で戻せる単位にする。矩形選択のときは矩形を切り取って
        足す(本文側の cut_append が受ける)。"""
        if self._edit.cut_append():
            return
        cursor = self._edit.textCursor()
        if not cursor.hasSelection():
            return
        clipboard = QGuiApplication.clipboard()
        combined = clipboard.text() + self._edit.selection_text_with_newlines(
            cursor)
        cursor.beginEditBlock()
        cursor.removeSelectedText()
        cursor.endEditBlock()
        self._edit.setTextCursor(cursor)
        clipboard.setText(combined)

    # ---------------------------------------------------------------
    # 命令層(キー割り当てとマクロの再生が同じ命令を呼ぶ)
    # ---------------------------------------------------------------
    def execute_command(self, name, args=None, _note=True) -> bool:
        """名前つき命令を1つ実行する。

        実行できたら True。実行した命令は記録係(MacroRecorder)へ
        渡る(記録中なら列に残り、F4 の「直前の命令」にもなる)。
        再生の最中は _note=False で呼ばれ、記録には混ざらない。
        命令の実体(_cmd_*)は「記録に残す引数」を返し、None なら
        その回は記録しない(空の検索など)。"""
        impl = self._command_impls.get(name)
        if impl is None:
            return False
        if self._edit.has_extra_cursors():
            if name in ("delete_backward", "delete_forward"):
                self._edit.multi_delete(name == "delete_backward")
                return True
            # ほかの命令はカーソル1つが前提なので、1つに戻してから行う。
            self._edit.clear_extra_cursors()
        self._in_command = True
        try:
            effective = impl(args or {})
        finally:
            self._in_command = False
            self._track_change_cache()
        if _note and effective is not None:
            self._recorder.note_command(name, effective)
        return True

    def repeat_last(self):
        """F4: 直前の命令をもう一度実行する(命令が無ければ何もしない)。
        記録できない操作(矩形編集・マウス移動など)が間に起きていたら、
        控えは消えているので何もしない(_note_macro_skip が消す)。"""
        last = self._recorder.last_command
        if last is None:
            return
        name, args = last
        self.execute_command(name, dict(args))

    def _move_cursor(self, operation, args):
        count = args.get("count", 1)
        try:
            count = max(1, int(count))
        except (TypeError, ValueError):
            count = 1
        extend = bool(args.get("extend"))
        mode = (QTextCursor.MoveMode.KeepAnchor if extend
                else QTextCursor.MoveMode.MoveAnchor)
        cursor = self._edit.textCursor()
        for _ in range(count):
            cursor.movePosition(operation, mode)
        self._edit.setTextCursor(cursor)
        return {"count": count, "extend": extend}

    def _cmd_move_line_start(self, args):
        return self._move_cursor(
            QTextCursor.MoveOperation.StartOfBlock, args)

    def _cmd_move_line_end(self, args):
        return self._move_cursor(
            QTextCursor.MoveOperation.EndOfBlock, args)

    def _cmd_goto_line(self, args):
        """指定行へ移動(命令 goto_line)。line は1始まりで、範囲外は
        文書の範囲に収める。移動そのものは _jump_to_line(grep や
        アウトラインからの移動と同じ作法: 行頭に置いて中央に寄せる)。
        数字として読めない line は None(移動も記録もしない)。記録に
        残るのは、収めたあとの行番号。"""
        try:
            line = int(args.get("line"))
        except (TypeError, ValueError):
            return None
        block_count = self._edit.document().blockCount()
        line = max(1, min(line, max(1, block_count)))
        self._jump_to_line(line - 1)
        return {"line": line}

    def edited_lines(self):
        """編集マークの付いた行(1始まり、昇順)。

        開いて(または保存して)から編集した行。本文がブロック番号で
        持っているものを、利用者向けの行番号に直して返す。"""
        return [number + 1 for number in self._edit.edited_lines()]

    def _cmd_next_edited_line(self, args):
        return self._move_to_edited_line(forward=True)

    def _cmd_prev_edited_line(self, args):
        return self._move_to_edited_line(forward=False)

    def _move_to_edited_line(self, forward):
        """編集マークのある行へ順に移動する(命令 next_edited_line /
        prev_edited_line)。カーソルより後ろ(前)の直近のマークへ
        飛び、端まで行ったら反対側の端に回る。マークが無ければ
        None(移動も記録もしない)。移動そのものは _jump_to_line
        (行頭に置いて中央に寄せる)。"""
        marks = self._edit.edited_lines()
        if not marks:
            return None
        current = self._edit.textCursor().blockNumber()
        if forward:
            target = next((n for n in marks if n > current), marks[0])
        else:
            target = next(
                (n for n in reversed(marks) if n < current), marks[-1])
        self._jump_to_line(target)
        return {}

    def bookmarks(self):
        """ブックマークの付いた行(1始まり、昇順)。

        開いている間だけの印。本文がブロック番号で持っているものを、
        利用者向けの行番号に直して返す。"""
        return [number + 1 for number in self._edit.bookmarks()]

    def _cmd_toggle_bookmark(self, args):
        """カーソル行のブックマークの付け外し(命令 toggle_bookmark)。"""
        line = self._edit.textCursor().blockNumber()
        self._edit.toggle_bookmark(line)
        # 印はペイン間で共有なので、もう片方の行番号も合わせ直す。
        view = self._current_view()
        if view is not None:
            view.refresh_pane_areas()
        return {}

    def _cmd_next_bookmark(self, args):
        return self._move_to_bookmark(forward=True)

    def _cmd_prev_bookmark(self, args):
        return self._move_to_bookmark(forward=False)

    def _move_to_bookmark(self, forward):
        """ブックマークのある行へ順に移動する(命令 next_bookmark /
        prev_bookmark)。カーソルより後ろ(前)の直近の印へ飛び、
        端まで行ったら反対側の端に回る。印が無ければ None(移動も
        記録もしない)。移動そのものは _jump_to_line(行頭に置いて
        中央に寄せる)。"""
        marks = self._edit.bookmarks()
        if not marks:
            return None
        current = self._edit.textCursor().blockNumber()
        if forward:
            target = next((n for n in marks if n > current), marks[0])
        else:
            target = next(
                (n for n in reversed(marks) if n < current), marks[-1])
        self._jump_to_line(target)
        return {}

    def _cmd_move_line_up(self, args):
        return self._move_cursor(QTextCursor.MoveOperation.Up, args)

    def _cmd_move_line_down(self, args):
        return self._move_cursor(QTextCursor.MoveOperation.Down, args)

    def _cmd_move_char_left(self, args):
        return self._move_cursor(QTextCursor.MoveOperation.Left, args)

    def _cmd_move_char_right(self, args):
        return self._move_cursor(QTextCursor.MoveOperation.Right, args)

    def _cmd_move_word_left(self, args):
        return self._move_word(args, forward=False)

    def _cmd_move_word_right(self, args):
        return self._move_word(args, forward=True)

    def _move_word(self, args, forward):
        """語の先頭単位の移動(区切りは editor/wordnav.py)。"""
        count, extend, mode = self._count_and_mode(args)
        cursor = self._edit.textCursor()
        for _ in range(count):
            if not wordnav.step(cursor, forward, mode):
                break
        self._edit.setTextCursor(cursor)
        return {"count": count, "extend": extend}

    def _count_and_mode(self, args):
        try:
            count = max(1, int(args.get("count", 1)))
        except (TypeError, ValueError):
            count = 1
        extend = bool(args.get("extend"))
        return count, extend, (QTextCursor.MoveMode.KeepAnchor if extend
                               else QTextCursor.MoveMode.MoveAnchor)

    def _cmd_move_document_start(self, args):
        return self._move_cursor(QTextCursor.MoveOperation.Start, args)

    def _cmd_move_document_end(self, args):
        return self._move_cursor(QTextCursor.MoveOperation.End, args)

    def _cmd_move_page_up(self, args):
        return self._move_page(args, forward=False)

    def _cmd_move_page_down(self, args):
        return self._move_page(args, forward=True)

    def _cmd_move_third_up(self, args):
        return self._move_page(args, forward=False, divide=3)

    def _cmd_move_third_down(self, args):
        return self._move_page(args, forward=True, divide=3)

    def _cmd_goto_last_edit(self, args):
        """最後に編集した所へ移動する(命令 goto_last_edit)。"""
        position = self._edit.last_edit_position()
        if position is None:
            self.statusBar().showMessage("まだ編集していません", 4000)
            return None
        cursor = self._edit.textCursor()
        cursor.setPosition(position)
        self._edit.setTextCursor(cursor)
        self._center_cursor(self._edit)
        return {}

    def _cmd_goto_matching_bracket(self, args):
        """対応する括弧へ移動する(命令 goto_matching_bracket)。"""
        cursor = self._edit.textCursor()
        pair = wordnav.matching_bracket(
            self._edit.document(), cursor.position())
        if pair is None:
            self.statusBar().showMessage("対応する括弧がありません", 4000)
            return None
        _count, extend, mode = self._count_and_mode(args)
        cursor.setPosition(pair[1], mode)
        self._edit.setTextCursor(cursor)
        self._edit.ensureCursorVisible()
        return {"extend": extend}

    def _cmd_duplicate_line(self, args):
        """カーソル行を下に複製し、同じ桁のまま下の行へ移る
        (秀丸の「行の二重化」。命令 duplicate_line)。"""
        cursor = self._edit.textCursor()
        block = cursor.block()
        column = cursor.position() - block.position()
        cursor.setPosition(block.position() + block.length() - 1)
        cursor.insertText("\n" + block.text())
        cursor.setPosition(cursor.block().position() + column)
        self._edit.setTextCursor(cursor)
        return {}

    def _move_page(self, args, forward, divide=1):
        """1画面分(見えている行数ぶん)の移動。count は画面の数。
        本文の page_step_lines で数えるので、再生時も押したときと
        同じ行数ぶん動く(窓の大きさが変われば行数も変わる)。"""
        count = args.get("count", 1)
        try:
            count = max(1, int(count))
        except (TypeError, ValueError):
            count = 1
        extend = bool(args.get("extend"))
        mode = (QTextCursor.MoveMode.KeepAnchor if extend
                else QTextCursor.MoveMode.MoveAnchor)
        operation = (QTextCursor.MoveOperation.Down if forward
                     else QTextCursor.MoveOperation.Up)
        cursor = self._edit.textCursor()
        lines = max(1, self._edit.page_step_lines() // divide)
        for _ in range(lines * count):
            cursor.movePosition(operation, mode)
        self._edit.setTextCursor(cursor)
        self._edit.ensureCursorVisible()
        return {"count": count, "extend": extend}

    def _cmd_select_all(self, args):
        self._edit.selectAll()
        return {}

    def _cmd_insert_text(self, args):
        text = str(args.get("text") or "")
        if not text:
            return None
        cursor = self._edit.textCursor()
        cursor.insertText(text)
        self._edit.setTextCursor(cursor)
        return {"text": text}

    def _cmd_delete_backward(self, args):
        return self._delete_chars(args, forward=False)

    def _cmd_delete_forward(self, args):
        return self._delete_chars(args, forward=True)

    def _delete_chars(self, args, forward):
        count = args.get("count", 1)
        try:
            count = max(1, int(count))
        except (TypeError, ValueError):
            count = 1
        cursor = self._edit.textCursor()
        for _ in range(count):
            if forward:
                cursor.deleteChar()
            else:
                cursor.deletePreviousChar()
        self._edit.setTextCursor(cursor)
        return {"count": count}

    def _cmd_delete_selection(self, args):
        cursor = self._edit.textCursor()
        if not cursor.hasSelection():
            return None
        cursor.removeSelectedText()
        self._edit.setTextCursor(cursor)
        return {}

    def _cmd_cut_to_end(self, args):
        self.cut_to_end_of_line()
        return {}

    def _cmd_delete_line(self, args):
        cursor = self._edit.textCursor()
        block = cursor.block()
        pos = block.position()
        text_len = len(block.text())
        if block.next().isValid():
            start, end = pos, pos + text_len + 1       # 改行ごと消す
        elif pos > 0:
            start, end = pos - 1, pos + text_len       # 前の改行ごと
        else:
            start, end = pos, pos + text_len           # 1行だけの文書
        cursor.setPosition(start)
        cursor.setPosition(end, QTextCursor.MoveMode.KeepAnchor)
        cursor.removeSelectedText()
        self._edit.setTextCursor(cursor)
        return {}

    # ---------------------------------------------------------------
    # 行の並べ替え・重複行の削除・整形・範囲の変換
    # ---------------------------------------------------------------
    def _cmd_indent_lines(self, args):
        """選んでいる各行の頭へタブを1つ入れる(命令 indent_lines)。
        空の行は触らない。選択は残すので、続けて押せばもう1段下がる。"""
        return self._shift_lines(lambda text: (0, "\t") if text else None)

    def _cmd_unindent_lines(self, args):
        """選んでいる各行の頭から、タブ1つ(無ければタブ1つ分までの
        半角スペース)を消す(命令 unindent_lines)。"""
        width = self._tab_width_for_convert()

        def edit(text):
            if text.startswith("\t"):
                return 1, ""
            spaces = len(text) - len(text.lstrip(" "))
            return (min(spaces, width), "") if spaces else None
        return self._shift_lines(edit)

    def _shift_lines(self, edit):
        """選択のある各行の頭を edit(行の文字) → (消す字数, 入れる字)で
        直す。None の行は触らない。1回の undo で戻る単位にする。"""
        document = self._edit.document()
        cursor = self._edit.textCursor()
        if not cursor.hasSelection():
            return None
        backward = cursor.position() < cursor.anchor()
        first, last = self._target_line_range()
        end = QTextCursor(document)
        end.setPosition(cursor.selectionEnd())
        work = QTextCursor(document)
        changed = False
        work.beginEditBlock()
        try:
            for number in range(first, last + 1):
                block = document.findBlockByNumber(number)
                change = edit(block.text())
                if change is None:
                    continue
                changed = True
                work.setPosition(block.position())
                work.setPosition(block.position() + change[0],
                                 QTextCursor.MoveMode.KeepAnchor)
                work.insertText(change[1])
        finally:
            work.endEditBlock()
        if not changed:
            return None
        start = document.findBlockByNumber(first).position()
        anchor, position = ((end.position(), start) if backward
                            else (start, end.position()))
        cursor.setPosition(anchor)
        cursor.setPosition(position, QTextCursor.MoveMode.KeepAnchor)
        self._edit.setTextCursor(cursor)
        return {}

    def _cmd_insert_line_above(self, args):
        """今の行の上に空の行を入れ、そこへカーソルを移す(秀丸の
        「空行挿入」。命令 insert_line_above)。"""
        cursor = self._edit.textCursor()
        start = cursor.block().position()
        indent = self._edit.indent_for_new_line(cursor.block().text())
        cursor.setPosition(start)
        cursor.insertText(indent + "\n")
        cursor.setPosition(start + len(indent))
        self._edit.setTextCursor(cursor)
        return {}

    def _target_line_range(self):
        """並べ替え・重複削除の対象の (開始ブロック, 終了ブロック)。

        複数行にまたがる選択があれば、その行の範囲(選択の終わりが
        行頭ちょうどのときは、その行は含めない)。無ければ文書全体。
        どちらの場合も、文書の最後のブロックが空(末尾の改行の後ろ)
        なら対象から外す。含めると並べ替えで末尾の改行が消え、
        空行が先頭へ来てしまう。"""
        document = self._edit.document()
        cursor = self._edit.textCursor()
        if not cursor.hasSelection():
            first, last = 0, document.blockCount() - 1
        else:
            start_block = document.findBlock(cursor.selectionStart())
            end_block = document.findBlock(cursor.selectionEnd())
            first = start_block.blockNumber()
            last = end_block.blockNumber()
            if last > first and cursor.selectionEnd() == end_block.position():
                last -= 1
        if (last > first and last == document.blockCount() - 1
                and not document.findBlockByNumber(last).text()):
            last -= 1
        return first, last

    def _replace_line_range(self, first, last, new_lines):
        """first〜last ブロックの本文を new_lines で置き換える。
        1回の undo で戻せる単位にし、カーソルは範囲の頭へ置く。"""
        document = self._edit.document()
        start_block = document.findBlockByNumber(first)
        end_block = document.findBlockByNumber(last)
        start = start_block.position()
        end = end_block.position() + len(end_block.text())
        cursor = self._edit.textCursor()
        cursor.setPosition(start)
        cursor.setPosition(end, QTextCursor.MoveMode.KeepAnchor)
        cursor.beginEditBlock()
        cursor.insertText("\n".join(new_lines))
        cursor.endEditBlock()
        cursor.setPosition(start)
        self._edit.setTextCursor(cursor)

    def _cmd_sort_lines(self, args):
        order = args.get("order")
        order = "desc" if order == "desc" else "asc"
        first, last = self._target_line_range()
        if last - first < 1:
            return None  # 1行以下では並べ替える意味が無い
        document = self._edit.document()
        lines = [document.findBlockByNumber(n).text()
                 for n in range(first, last + 1)]
        new_lines = sorted(lines, reverse=(order == "desc"))
        if new_lines == lines:
            return None  # 変わらないなら記録も undo も作らない
        self._replace_line_range(first, last, new_lines)
        return {"order": order}

    def _cmd_remove_duplicate_lines(self, args):
        first, last = self._target_line_range()
        document = self._edit.document()
        lines = [document.findBlockByNumber(n).text()
                 for n in range(first, last + 1)]
        seen = set()
        new_lines = []
        for line in lines:
            if line not in seen:
                seen.add(line)
                new_lines.append(line)
        if len(new_lines) == len(lines):
            return None  # 重複が無ければ何もしない
        self._replace_line_range(first, last, new_lines)
        return {}

    def _cmd_reformat_text(self, args):
        """整形(命令 reformat_text)。対象は並べ替えと同じ行範囲
        (選択があればその行、無ければ文書全体)。段落の中の改行を
        取り除いてから、句点で文ごとに改行し直し、行が折り返しの
        桁数を超えるときだけ読点でも改行する。実処理は reformat.py
        (Markdown を壊さない保護込み)。置き換えは行範囲の置換な
        ので、入る改行は文書の改行設定に従い、1回の undo で戻る。
        変わらなければ None(記録も undo も作らない)。"""
        first, last = self._target_line_range()
        document = self._edit.document()
        lines = [document.findBlockByNumber(n).text()
                 for n in range(first, last + 1)]
        # 桁数は、そのタブの実効値(拡張子別の上書きがあればそれ)。
        column = self._effective_display(
            self._current_view())["wrap_column"]
        new_lines = refmtmod.format_lines(lines, column)
        if not new_lines or new_lines == lines:
            return None
        self._replace_line_range(first, last, new_lines)
        return {}

    def _convert_selection(self, func):
        """選択範囲の文字列を func で変換して置き換える。選択が無い、
        または変換で変わらなければ None(記録しない)。"""
        cursor = self._edit.textCursor()
        if not cursor.hasSelection():
            return None
        # 段落の区切りは U+2029 で返るので、変換の前に \n に戻す。
        text = cursor.selectedText().replace("\u2029", "\n")
        new_text = func(text)
        if new_text == text:
            return None
        cursor.beginEditBlock()
        cursor.insertText(new_text)
        cursor.endEditBlock()
        self._edit.setTextCursor(cursor)
        return {}

    def _cmd_convert_halfwidth(self, args):
        return self._convert_selection(convmod.to_halfwidth)

    def _cmd_convert_fullwidth(self, args):
        return self._convert_selection(convmod.to_fullwidth)

    def _cmd_convert_lower(self, args):
        return self._convert_selection(convmod.to_lower)

    def _cmd_convert_upper(self, args):
        return self._convert_selection(convmod.to_upper)

    def _convert_lines(self, func):
        """対象の行範囲の各行を func で変換して置き換える。

        対象は並べ替え・整形と同じ行範囲(選択があればその行、
        無ければ文書全体)で、置き換えは1回の undo で戻る単位に
        なる。変わらなければ None(記録も undo も作らない)。"""
        first, last = self._target_line_range()
        document = self._edit.document()
        lines = [document.findBlockByNumber(n).text()
                 for n in range(first, last + 1)]
        new_lines = [func(line) for line in lines]
        if new_lines == lines:
            return None
        self._replace_line_range(first, last, new_lines)
        return {}

    def _tab_width_for_convert(self):
        """タブ・スペース変換で使うタブ幅。そのタブの実効値
        (拡張子別の上書きがあればそれ)。全体の既定(8文字)の
        ときは 8 として数える。"""
        width = self._effective_display(self._current_view())["tab_width"]
        return 8 if width is None else width

    def _cmd_convert_tab_to_space(self, args):
        """タブ → スペース(命令 convert_tab_to_space)。対象の行範囲
        のタブを、タブ幅で次のタブ位置までの半角スペースに広げる
        (桁は表示幅で数える)。"""
        width = self._tab_width_for_convert()
        return self._convert_lines(
            lambda line: convmod.tab_to_space(line, width))

    def _cmd_convert_space_to_tab(self, args):
        """スペース → タブ(命令 convert_space_to_tab)。対象の行範囲
        の、行頭のスペースだけをタブに直す(文中の空白は触らない)。
        """
        width = self._tab_width_for_convert()
        return self._convert_lines(
            lambda line: convmod.space_to_tab(line, width))

    def _cmd_convert_lead_half_to_full(self, args):
        """行頭のスペースを全角優先に組み直す(命令
        convert_lead_half_to_full)。幅は保たれる。"""
        return self._convert_lines(convmod.lead_half_to_full)

    def _cmd_convert_lead_full_to_half(self, args):
        """行頭のスペースを全部半角に組み直す(命令
        convert_lead_full_to_half)。幅は保たれる。"""
        return self._convert_lines(convmod.lead_full_to_half)

    def _convert_newline(self, newline):
        """改行コードを newline(CRLF / LF)にそろえる。

        ほかの変換と同じく、選択があればその行の範囲だけ、無ければ
        文書全体が対象。本文は常に "\n" で、改行の種類は行ごとの
        控えとして持ち保存のときに書き分けるので、控えを差し替えて
        未保存の変更にする。範囲だけを変えて CRLF と LF が混ざれば、
        保存のときの3択(混在のまま／統一)に任せる。すべてすでに
        そろっていれば None(何も起こさない)。"""
        self._sync_text()
        has_selection = self._edit.textCursor().hasSelection()
        count = self._edit.document().blockCount()
        kinds = self._edit.line_newlines()
        if kinds is None:
            kinds = self._doc.line_newlines
        if kinds is None or len(kinds) != count:
            kinds = [self._doc.newline] * (count - 1) + [None]
        first, last = self._target_line_range()
        new_kinds = list(kinds)
        for n in range(first, min(last, count - 1) + 1):
            if new_kinds[n] is not None:
                new_kinds[n] = newline
        label = docmod.NEWLINE_LABELS[newline]
        if new_kinds == list(kinds) and (
                has_selection or (self._doc.newline == newline
                                  and not self._doc.mixed_newlines)):
            self.statusBar().showMessage(
                f"すでに {label} です", 4000)
            return None
        if not has_selection:
            self._doc.newline = newline
        self._doc.line_newlines = new_kinds
        self._doc.mixed_newlines = docmod.kinds_are_mixed(new_kinds)
        # 控えは分割した2枚目と共有の置き場なので、1回で足りる。
        self._edit.set_line_newlines(new_kinds, self._doc.newline)
        self._edit.document().setModified(True)
        self._schedule_session_save()
        self._refresh_all()
        where = "選択した行" if has_selection else "文書全体"
        self.statusBar().showMessage(
            f"{where}の改行コードを {label} にしました"
            "（保存すると反映されます）", 6000)
        return {}

    def _cmd_convert_newline_lf(self, args):
        return self._convert_newline(docmod.LF)

    def _cmd_convert_newline_crlf(self, args):
        return self._convert_newline(docmod.CRLF)

    def _cmd_find_next(self, args):
        return self._find_command(args, forward=True)

    def _cmd_find_prev(self, args):
        return self._find_command(args, forward=False)

    def _find_command(self, args, forward):
        word = args.get("text")
        if word is None:
            word = self._find_edit.text()
        else:
            word = str(word)
        if not word:
            return None
        case = args.get("case")
        case = self._find_case.isChecked() if case is None else bool(case)
        regex = args.get("regex")
        regex = self._find_regex.isChecked() if regex is None else bool(regex)
        used = {"text": word, "case": case, "regex": regex}
        self._note_search_origin()
        pattern, use_regex = self._search_pattern(args, word, regex, used)
        self._do_find(forward, pattern, case, use_regex)
        return used

    def _search_pattern(self, args, word, regex, used=None):
        """検索の条件をまとめた (式, 正規表現か)。

        単語だけ・あいまい・選択範囲だけのどれかが入っていれば、
        その条件を織り込んだ正規表現にする。args に無い条件は検索
        バーの値を使う(マクロの再生中は「なし」。記録に残っていない
        条件で結果が変わらないように)。used を渡すと、使った条件を
        書き足す(マクロの記録用)。"""
        live = not self._replaying and "text" not in args
        whole = bool(args.get("word", live and self._find_word.isChecked()))
        fuzzy = bool(args.get("fuzzy",
                              live and self._find_fuzzy.isChecked()))
        if used is not None:
            if whole:
                used["word"] = True
            if fuzzy:
                used["fuzzy"] = True
        if not (whole or fuzzy or self._scope_range() is not None):
            return word, regex
        pattern = hmregex.build(word, regex=regex, fuzzy=fuzzy, word=whole)
        self._shown_word = (pattern, word)
        return pattern, True

    def _shown(self, pattern):
        """利用者に見せる検索語(条件を織り込む前の、打ったままの語)。"""
        return (self._shown_word[1] if self._shown_word[0] == pattern
                else pattern)

    # ---------------------------------------------------------------
    # 選択範囲だけの検索・検索を始めた所へ戻る
    # ---------------------------------------------------------------
    def _on_find_scope_toggled(self, checked):
        view = self._current_view()
        if view is None:
            return
        view.find_scope = None
        if checked:
            cursor = self._edit.textCursor()
            if not cursor.hasSelection():
                self.statusBar().showMessage(
                    "先に、検索する範囲を選んでください", 5000)
                blocker = QSignalBlocker(self._find_scope_check)
                self._find_scope_check.setChecked(False)
                del blocker
                return
            self._set_find_scope(cursor.selectionStart(),
                                 cursor.selectionEnd())
            cursor.setPosition(cursor.selectionStart())
            self._edit.setTextCursor(cursor)
        self._on_find_condition_changed(checked)

    def _set_find_scope(self, begin, end):
        """範囲を文書のカーソル2つで持つ(編集しても範囲が付いてくる)。"""
        document = self._edit.document()
        first, last = QTextCursor(document), QTextCursor(document)
        first.setPosition(begin)
        first.setKeepPositionOnInsert(True)
        last.setPosition(end)
        self._current_view().find_scope = (first, last)

    def _scope_range(self):
        """選択範囲だけの検索の (開始, 終了)。Qt の単位。無ければ None。"""
        view = self._current_view()
        scope = getattr(view, "find_scope", None)
        if scope is None or self._replaying or not self._find_bar.isVisible():
            return None
        return scope[0].position(), scope[1].position()

    def _scope_limits(self, text):
        """正規表現の実行へ渡す範囲(begin / stop)。Python の単位。"""
        scope = self._scope_range()
        if scope is None:
            return {}
        return {"begin": self._py_index(scope[0], text),
                "stop": self._py_index(scope[1], text)}

    def _note_search_origin(self):
        """検索を始めた所を控える。直前のヒットの上から続けて探す間は、
        最初の所のまま変えない。"""
        view = self._current_view()
        cursor = self._edit.textCursor()
        span = (cursor.selectionStart(), cursor.selectionEnd())
        if view.search_origin is None or span != view.search_hit:
            view.search_origin = cursor.position()

    def return_to_search_start(self):
        """検索を始めた所へカーソルを戻す。"""
        view = self._current_view()
        if view.search_origin is None:
            self.statusBar().showMessage("まだ検索していません", 4000)
            return
        cursor = self._edit.textCursor()
        cursor.setPosition(min(
            view.search_origin,
            max(0, self._edit.document().characterCount() - 1)))
        view.search_hit = (cursor.position(), cursor.position())
        self._edit.setTextCursor(cursor)
        self._center_cursor()
        self._edit.setFocus()

    def find_word_at_cursor(self):
        """カーソル位置の単語を検索欄に入れて、検索バーを開く。"""
        word = self._word_at_cursor()
        if word:
            self._find_edit.setText(word)
        self.show_find_bar()

    # ---------------------------------------------------------------
    # 置換(検索バーとマクロが同じ命令を通る)
    # ---------------------------------------------------------------
    def _cmd_replace_next(self, args):
        return self._replace_command(args, replace_all=False)

    def _cmd_replace_all(self, args):
        return self._replace_command(args, replace_all=True)

    def _replace_options(self, args):
        """置換の材料(検索語・置換語・大小区別・正規表現か)。

        引数で渡ってこなかった分は検索バーの今の値を使う(記録には、
        実際に使った値が全部残る)。"""
        word = args.get("text")
        word = self._find_edit.text() if word is None else str(word)
        repl = args.get("repl")
        repl = self._replace_edit.text() if repl is None else str(repl)
        case = args.get("case")
        case = self._find_case.isChecked() if case is None else bool(case)
        regex = args.get("regex")
        regex = self._find_regex.isChecked() if regex is None else bool(regex)
        return word, repl, case, regex

    def _replace_command(self, args, replace_all):
        word, repl, case, regex = self._replace_options(args)
        if not word:
            return None
        used = {"text": word, "repl": repl, "case": case, "regex": regex}
        pattern, use_regex = self._search_pattern(args, word, regex, used)
        if use_regex and not regex:
            repl = repl.replace("\\", "\\\\")
        word, regex = pattern, use_regex
        # 置換の最中に、間引き待ちのリアルタイム検索が割り込んで
        # 世代を進めてしまわないよう、先に止める(_do_find と同じ)。
        self._inc_timer.stop()
        text = self._edit.toPlainText()
        if regex and not self._replaying:
            # 正規表現の置換は裏スレッドで回す。結果が返る前に材料は
            # 記録する(見つからなかった回も記録に残るが、再生のとき
            # 見つからなければ何も起きない)。マクロ再生中は、命令の
            # 順序を守るため同期で処理する。
            if replace_all:
                self._start_replace_all_regex(text, word, repl, case)
            else:
                self._start_replace_next_regex(text, word, repl, case)
            return used
        try:
            if replace_all:
                done = self._apply_replace_all(text, word, repl, case, regex)
            else:
                done = self._apply_replace_next(text, word, repl, case, regex)
        except rxfind.RegexFault as e:
            self.statusBar().showMessage(str(e), 8000)
            return None
        if not done:
            self.statusBar().showMessage(
                f"「{self._shown(word)}」は見つかりません", 4000)
            return None
        return used

    def _start_replace_all_regex(self, text, word, repl, case):
        """正規表現の全部置換(非同期)。結果が返るまでに文書が
        変わっていたら、古い結果で上書きしないよう置換をやめる。"""
        revision = self._edit.document().revision()
        scope = self._scope_range()

        def done(result):
            if self._edit.document().revision() != revision:
                self.statusBar().showMessage(
                    "文書が変わったため、置換をやめました", 4000)
                return
            new_text, count = result["text"], result["count"]
            if not count:
                self.statusBar().showMessage(
                    f"「{self._shown(word)}」は見つかりません", 4000)
                return
            self._suppress_change_record = True
            try:
                cursor = self._edit.textCursor()
                cursor.beginEditBlock()
                cursor.movePosition(QTextCursor.MoveOperation.Start)
                cursor.movePosition(QTextCursor.MoveOperation.End,
                                    QTextCursor.MoveMode.KeepAnchor)
                cursor.insertText(new_text)
                cursor.endEditBlock()
                self._edit.setTextCursor(cursor)
            finally:
                self._suppress_change_record = False
            if scope is not None:
                # 本文を丸ごと差し替えたので、範囲を張り直す。
                self._set_find_scope(
                    scope[0], scope[1] + self._utf16_len(new_text)
                    - self._utf16_len(text))
            self._track_change_cache()
            self.statusBar().showMessage(f"{count} 件置換しました", 4000)

        self._run_rx_async("replace_all", done, text=text, pattern=word,
                           repl=repl, regex=True, case_sensitive=case,
                           **self._scope_limits(text))

    def _start_replace_next_regex(self, text, word, repl, case):
        """正規表現の次置換(非同期)。守りは全部置換と同じ。"""
        cursor = self._edit.textCursor()
        start = self._py_index(cursor.selectionStart(), text)
        revision = self._edit.document().revision()

        def done(result):
            if self._edit.document().revision() != revision:
                self.statusBar().showMessage(
                    "文書が変わったため、置換をやめました", 4000)
                return
            if result["span"] is None:
                self.statusBar().showMessage(
                    f"「{self._shown(word)}」は見つかりません", 4000)
                return
            span = result["span"]
            expanded = result["replacement"]
            begin16 = self._utf16_index(span[0], text)
            end16 = self._utf16_index(span[1], text)
            self._suppress_change_record = True
            try:
                cursor2 = self._edit.textCursor()
                cursor2.setPosition(begin16)
                cursor2.setPosition(end16, QTextCursor.MoveMode.KeepAnchor)
                cursor2.beginEditBlock()
                cursor2.insertText(expanded)
                cursor2.endEditBlock()
                # 同期版と同じく、カーソルは置換した範囲の直後へ
                # (連続押下で次のマッチへ進むように)。
                cursor2.setPosition(begin16 + self._utf16_len(expanded))
                self._edit.setTextCursor(cursor2)
            finally:
                self._suppress_change_record = False
            self._track_change_cache()

        self._run_rx_async("replace_one", done, text=text, pattern=word,
                           repl=repl, start=start, regex=True,
                           case_sensitive=case, **self._scope_limits(text))

    def _apply_replace_all(self, text, word, repl, case, regex):
        """全部置換して、文書へ一括で反映する。置換したら True。"""
        if self._python_block_cursor is not None:
            # Python マクロの実行区間の中では一括差し替えをしない
            # (_apply_replace_all_in_run 参照)。
            return self._apply_replace_all_in_run(
                text, word, repl, case, regex)
        if regex:
            result = rxfind.run_operation(
                "replace_all", text=text, pattern=word, repl=repl,
                regex=True, case_sensitive=case)
            new_text, count = result["text"], result["count"]
        else:
            rx = rxfind.compile_search(word, regex=False,
                                       case_sensitive=case)
            new_text, count = rxfind.replace_all_text(
                text, rx, repl, regex=False)
        if not count:
            return False
        cursor = self._edit.textCursor()
        cursor.beginEditBlock()
        cursor.movePosition(QTextCursor.MoveOperation.Start)
        cursor.movePosition(QTextCursor.MoveOperation.End,
                            QTextCursor.MoveMode.KeepAnchor)
        cursor.insertText(new_text)
        cursor.endEditBlock()
        self._edit.setTextCursor(cursor)
        self.statusBar().showMessage(f"{count} 件置換しました", 4000)
        return True

    def _apply_replace_all_in_run(self, text, word, repl, case, regex):
        """Python マクロの実行区間の中での全部置換。置換したら True。

        実行区間の編集ブロックを開いたまま文書全体を一括で差し
        替えると、文書のブロックがすべて作り直された状態で固まり、
        その後のレイアウトを触る操作(ステップ実行中の描画や
        行ジャンプのセンタリング)でプロセスが落ちることが実測で
        分かった(2026-11-14。センタリング側は _center_cursor で
        実行中は止めてある)。実行区間の1ブロックの中で完結する
        よう、置換前の本文で数えた一致を後ろから1件ずつ置き換える
        (置換後の文字列は再走査しないので、一括差し替えと同じ
        意味になる)。undo も実行全体で1単位のままになる。"""
        spans = rxfind.replace_spans(text, word, repl, regex=regex,
                                      case_sensitive=case)
        if not spans:
            return False
        edits = [(self._utf16_index(begin, text),
                  self._utf16_index(end, text), expanded)
                 for begin, end, expanded in spans]
        cursor = self._edit.textCursor()
        for begin, end, expanded in reversed(edits):
            cursor.setPosition(begin)
            cursor.setPosition(end, QTextCursor.MoveMode.KeepAnchor)
            cursor.insertText(expanded)
        self._edit.setTextCursor(cursor)
        self.statusBar().showMessage(f"{len(edits)} 件置換しました", 4000)
        return True

    def _apply_replace_next(self, text, word, repl, case, regex):
        """カーソル(選択の開始)以後の最初のマッチを1件だけ置換する。
        置換したら True。カーソルは置換した範囲の直後へ置く
        (続けて置換を押すと、置換後の文字列自体には引っかから
        ず、次のマッチへ進む)。"""
        cursor = self._edit.textCursor()
        start = self._py_index(cursor.selectionStart(), text)
        if regex:
            result = rxfind.run_operation(
                "replace_one", text=text, pattern=word, repl=repl,
                start=start, regex=True, case_sensitive=case)
            if result["span"] is None:
                return False
            span = result["span"]
            expanded = result["replacement"]
        else:
            rx = rxfind.compile_search(word, regex=False,
                                       case_sensitive=case)
            span = rxfind.find_span_next(text, rx, start)
            if span is None:
                return False
            match = rx.match(text, span[0])
            expanded = rxfind.expand_replacement(match, repl, regex=False)
        begin16 = self._utf16_index(span[0], text)
        end16 = self._utf16_index(span[1], text)
        cursor.setPosition(begin16)
        cursor.setPosition(end16, QTextCursor.MoveMode.KeepAnchor)
        cursor.beginEditBlock()
        cursor.insertText(expanded)
        cursor.endEditBlock()
        cursor.setPosition(begin16 + self._utf16_len(expanded))
        self._edit.setTextCursor(cursor)
        return True

    # ---------------------------------------------------------------
    # 位置の単位の変換(Python の文字列の位置 ⇔ QTextCursor の位置)
    # ---------------------------------------------------------------
    @staticmethod
    def _utf16_len(text):
        """QTextCursor の単位(UTF-16 のコード単位)での長さ。"""
        return len(text.encode("utf-16-le")) // 2

    def _utf16_index(self, py_index, text):
        """Python の文字列の位置を、QTextCursor の位置へ。

        絵文字(サロゲートペア)があると両者はずれる。第2段のマクロ
        記録と同じ理由で、正規表現の結果( Python 側の位置)を本文へ
        戻すときに要る。"""
        return self._utf16_len(text[:py_index])

    def _py_index(self, utf16_index, text):
        """QTextCursor の位置を、Python の文字列の位置へ。"""
        data = text.encode("utf-16-le")
        return len(data[:utf16_index * 2].decode("utf-16-le"))

    # ---------------------------------------------------------------
    # マクロの記録(文書の変化と移動キーの切り分け)
    # ---------------------------------------------------------------
    def _track_change_cache(self, view=None):
        """そのビューの「直前の選択・カーソル」の控えを取り直す。"""
        if view is None:
            view = self._current_view()
        if view is not None:
            view.track_change_cache()

    def _on_move_key(self, name, extend):
        # 移動は本文が標準で済ませている。ここでは「起きたこと」と
        # して記録係へ渡すだけ(実行はしない)。
        self._recorder.note_command(name, {"count": 1, "extend": bool(extend)})

    def _on_command_key(self, name, extend):
        # PageUp / PageDown / Ctrl+A は、命令層で実行する(本文の
        # keyPressEvent が command_key で寄せてくる)。
        self.execute_command(name, {"extend": bool(extend)})

    def _note_macro_skip(self):
        """記録できない操作が起きたときの共通の口。

        その操作が「直前の操作」になるので、F4 の控えは記録中か
        どうかによらず消す(残すと、F4 がその前の命令を繰り返して
        見た目と違う結果になる。第2段レビューの残件)。
        件数を数えて知らせるのは記録中だけ(再生結果が実物と違う
        ことに利用者が気づけるように)。"""
        self._recorder.clear_last_command()
        if not self._recorder.recording:
            return
        self._macro_skips += 1
        self._update_record_label()

    def _on_document_change_for_macro(self, view, pos, removed, added):
        try:
            if not (self._in_command or self._replaying
                    or view.suppress_change_record):
                doc = view.edit.document()
                sel_start, sel_end, cursor_before = view.change_cache
                selection_replaced = (
                    removed > 0
                    and sel_start is not None and sel_end is not None
                    and sel_start == pos and sel_end == pos + removed)
                if (not selection_replaced
                        and pos == 0 and added > 0
                        and added >= doc.characterCount() - 1
                        and (removed > 0 or added > 1)):
                    # 文書の丸ごと差し替え(ファイルの読み込み等)は
                    # 編集の記録にしない。ただし記録中に起きたら、
                    # 知らせる対象にする。条件の最後の節は、空の文書
                    # への最初の打鍵(removed=0, added=1)を差し替えと
                    # 間違えないため。選択範囲の上書き(全選択して
                    # 打ち直す等)は、選択が変わった範囲と一致する
                    # のでここには入れず、下の切り分けで「選択範囲の
                    # 削除 + 挿入」として記録する。
                    self._recorder.break_insert_chain()
                    self._note_macro_skip()
                elif (added == 0 and removed == 1 and pos == 0
                        and sel_start == sel_end and cursor_before == 0
                        and doc.characterCount() <= 1):
                    # 差し替えの前半で出る「空にする削除」も記録
                    # しない(実体は末尾の区切り文字だけ)。代償として、
                    # 1文字だけの文書での Del は記録に残らない。
                    self._recorder.break_insert_chain()
                    self._note_macro_skip()
                else:
                    inserted = ""
                    if added > 0:
                        # pos / added は UTF-16 の単位。Python の文字列
                        # の位置とは絵文字(サロゲートペア)でずれるので、
                        # 挿入された文字列はカーソルで取る。
                        cursor = QTextCursor(doc)
                        cursor.setPosition(pos)
                        cursor.setPosition(
                            pos + added, QTextCursor.MoveMode.KeepAnchor)
                        inserted = cursor.selectedText().replace(
                            "\u2029", "\n")
                    recorded = self._recorder.feed_change(
                        pos, removed, added, inserted,
                        sel_start, sel_end, cursor_before)
                    if not recorded:
                        # 選択範囲を打って上書きする入力、矩形選択での
                        # 編集など、命令に切り分けられなかった変化。
                        # 黙って外さず知らせる(記録中は件数。F4 の
                        # 控えは記録中でなくても消える)。
                        self._note_macro_skip()
        except Exception:  # noqa: BLE001  記録の失敗で編集を止めない
            pass
        finally:
            self._track_change_cache(view)

    def _undo_edit(self):
        self._suppress_change_record = True
        try:
            self._edit.undo()
        finally:
            self._suppress_change_record = False
            self._track_change_cache()

    def _redo_edit(self):
        self._suppress_change_record = True
        try:
            self._edit.redo()
        finally:
            self._suppress_change_record = False
            self._track_change_cache()

    # ---------------------------------------------------------------
    # マクロ(記録・再生・保存)
    # ---------------------------------------------------------------
    @property
    def macro_recording(self) -> bool:
        return self._recorder.recording

    def recorded_commands(self) -> list:
        """記録中の命令の列(写し)。"""
        return [dict(entry, args=dict(entry.get("args") or {}))
                for entry in self._recorder.commands]

    def _update_record_label(self):
        """記録中の印を、いまの状態に合わせる。

        印はリボンの記録ボタン自体の色で出す (記録中は赤くし、
        終わったら戻す)。以前はツールバーの左端に赤いラベルを
        常駐させていたが、Nagato の指示でボタンに寄せた。ツール
        バーやボタンがまだ無いタイミングで呼ばれても、何もせず
        戻る。"""
        action = getattr(self, "_act_macro_record", None)
        toolbar = getattr(self, "_toolbar", None)
        if action is None or toolbar is None:
            return
        button = toolbar.widgetForAction(action)
        if button is None:
            return
        if self._recorder.recording:
            button.setStyleSheet(
                "background-color: #c62828; color: white;"
                " font-weight: bold;")
        else:
            button.setStyleSheet("")

    def set_macro_recording(self, on):
        on = bool(on)
        if on == self._recorder.recording:
            return
        if on:
            self._recorder.start()
            self._macro_skips = 0
            self._act_macro_record.setText("記録終了(&R)")
            self._update_record_label()
            # 記録が始まったことに気づきやすくする合図(赤くなる
            # 記録ボタンが常駐の印、こちらは開始の瞬間の一時表示)。
            self.statusBar().showMessage("マクロの記録を始めました", 4000)
            # 記録の様子をその場で見られるよう、Python マクロの
            # ペインを自動で出す。記録の差し込みは、記録用の
            # ペインにだけ結びつける。記録用でないペイン (登録
            # マクロなど) が開いているときに差し込みを結ぶと、
            # 登録マクロの本文へ記録が入り込んでしまう (差し替え
            # の形だった頃は、見出しの登録名のまま保存して登録
            # マクロを上書きできた。アオイの指摘 req-20261114-26)。
            # そのペインは差し替えずに閉じて、記録用を新しく
            # 出す。閉じるのを断られたら (実行中)、そのペインを
            # 前に出すだけにする。
            pane = self._python_dialog
            if pane is not None and not self._python_pane_live:
                if pane.try_close():
                    self._python_dialog = None
                    self._python_dialog_name = None
                    self._python_pane_live = False
            if self._python_dialog is None:
                self.show_python_macro_dialog(live=True)
            else:
                self._python_dialog.show()
            # 記録の増分を、記録用ペインへ文として差し込む口を
            # 結ぶ (ペインが用意できてから)。
            self._recorder.on_entry = self._on_recorded_entry
        else:
            # 記録の差し込み口は先に外す (終了処理の途中の変化を
            # ペインへ差し込まないため)。
            self._recorder.on_entry = None
            self._recorder.stop()
            self._update_record_label()
            self._current_macro = self.recorded_commands()
            # 記録用ペインが開いていたら、その本文をいまの
            # Python マクロにする (手編集も含めて、再生と保存が
            # 画面の内容と一致するように)。記録用ペインが無い
            # ときは従来どおり、命令の列だけを残す。
            pane = self._python_dialog
            if pane is not None and self._python_pane_live:
                self._current_python_source = pane.source()
            else:
                self._current_python_source = None
            self._current_macro_name = ""
            self._act_macro_record.setText("記録開始(&R)")
            message = (f"マクロの記録を終了しました"
                       f"（{len(self._current_macro)} 手）")
            if self._macro_skips:
                message += (f"。記録できない操作が {self._macro_skips} 件"
                            "あり、再生結果が実物と違う場合があります")
            self.statusBar().showMessage(message, 8000)
        action = getattr(self, "_act_macro_record", None)
        if action is not None and action.isChecked() != on:
            blocker = QSignalBlocker(action)
            action.setChecked(on)

    def _on_recorded_entry(self, kind, entry):
        """記録で命令が増えた・伸びたときに、記録用ペインへ文と
        して差し込む (記録係の on_entry)。記録用ペインが開いて
        いなければ何もしない。"""
        pane = self._python_dialog
        if pane is not None and self._python_pane_live:
            pane.apply_recorded(kind, entry)

    def play_macro(self, commands=None) -> bool:
        """マクロを再生する。commands が無ければ、最後に記録・読み
        込みしたマクロ。再生全体は1回の undo で戻せる単位にする。"""
        if commands is None and self._current_python_source:
            return self.play_python_macro(self._current_python_source)
        if commands is None:
            commands = self._current_macro
        if not commands:
            self.statusBar().showMessage("再生するマクロがありません", 4000)
            return False
        self._replaying = True
        cursor = self._edit.textCursor()
        cursor.beginEditBlock()
        try:
            for entry in commands:
                self.execute_command(entry["cmd"],
                                     dict(entry.get("args") or {}),
                                     _note=False)
        finally:
            cursor.endEditBlock()
            self._replaying = False
            self._track_change_cache()
        return True

    # ---------------------------------------------------------------
    # Python マクロ(editor/macro_py.py)
    # ---------------------------------------------------------------
    def _make_python_session(self, source, pump=None):
        """Python マクロの実行セッションを作る。文法が読めなければ
        ステータスに出して None。作るだけでは実行しない(実行は
        子プロセスで、step / run_all を呼んだときだけ)。"""
        try:
            return macro_py.PythonStepper(
                source, _EditorPyApi(self).api_object(), pump=pump)
        except macro_py.PythonMacroError as e:
            self.statusBar().showMessage(
                f"Python マクロのエラー: {e}", 8000)
            return None

    def _begin_python_run(self):
        """Python マクロの実行区間の開始(undo の単位と、実行中の
        タブの固定)。「再生中」の印はここでは立てない (セッション
        が生きている間の手作業まで再生扱いになるため。印は命令
        ごとに _EditorPyApi の受け口で立てる)。

        区間の途中で呼ばれてもよい (ステップの合間に編集ブロック
        だけ閉じた _flush_python_run のあとで、開き直すため)。
        タブの固定は最初の1回だけ、ブロックは閉じていれば開く。"""
        # 実行を始めたタブを覚える。途中でタブが切り替わったら、
        # 続きが切り替え先で実行されてしまうので止める (下の
        # _check_python_run_view)。
        if self._python_run_edit is None:
            self._python_run_edit = self._edit
        if self._python_block_cursor is None:
            self._python_block_cursor = \
                self._python_run_edit.textCursor()
            self._python_block_cursor.beginEditBlock()

    def _end_python_block(self):
        """実行区間の編集ブロックを閉じる。

        ブロックを閉じると、中の変化がまとめて contentsChange
        で届く。実行による変化を記録へ混ぜないよう、閉じる間
        だけ「再生中」の印を立てる (まとめて届く変化は、記録の
        切り分けの対象にしない)。"""
        if self._python_block_cursor is None:
            return
        previous = self._replaying
        self._replaying = True
        try:
            self._python_block_cursor.endEditBlock()
        finally:
            self._replaying = previous
        self._python_block_cursor = None

    def _flush_python_run(self):
        """実行区間の編集ブロックだけを閉じる (タブの固定は保つ)。

        ステップ実行の合間にペインから呼ばれる。Qt は編集
        ブロックの中の変化を、ブロックを閉じるまでまとめて
        伏せてしまうので、開けたままだと合間の手作業が記録係
        へ届かない。記録中だけ閉じる (記録中でなければ、実行
        全体を1回の undo で戻せる単位のままにする)。"""
        if not self._recorder.recording:
            return
        self._end_python_block()
        self._track_change_cache()

    def _end_python_run(self):
        self._end_python_block()
        self._python_run_edit = None
        self._track_change_cache()

    def _check_python_run_view(self):
        """Python マクロの実行中に、実行を始めたタブと違うタブが
        前面になっていたら、実行を止める (アオイの指摘 req-
        20261114-22: ステップ実行の合間にタブを切り替えると、
        2文目以降が切り替え先のタブで実行された)。"""
        run_edit = self._python_run_edit
        if run_edit is None:
            return
        try:
            current = self._edit
        except Exception:  # noqa: BLE001  ビューが壊れていたら止める
            current = None
        if current is not run_edit:
            raise macro_py.PythonMacroError(
                "タブが切り替わったため、マクロの実行を止めました")

    def play_python_macro(self, source) -> bool:
        """Python のマクロを通しで実行する。

        実行は本体とは別のプロセスで行う(利用者のプログラムと
        して扱い、本体を巻き込まないため)。全体は1回の undo で
        戻せる単位にする(play_macro と同じ)。エラーは行番号
        つきでステータスに出す。実行が長引いたら「停止」の小さな
        窓を出し、止められるようにする(子プロセスごと終了する
        ので、無限ループでも本体は固まらない)。"""
        session_box = {}
        stop_dialog_box = {}
        started = time.monotonic()

        def pump():
            QGuiApplication.processEvents()
            session = session_box.get("session")
            if (session is not None and "dialog" not in stop_dialog_box
                    and not session.done
                    and time.monotonic() - started > 0.3):
                dialog = QDialog(self)
                dialog.setWindowTitle("マクロ (Python) - EDDy")
                dialog.setModal(True)
                layout = QVBoxLayout(dialog)
                layout.addWidget(QLabel("Python マクロを実行しています"))
                stop_button = QPushButton("停止")
                stop_button.clicked.connect(session.stop)
                layout.addWidget(stop_button)
                stop_dialog_box["dialog"] = dialog
                dialog.show()

        session = self._make_python_session(source, pump=pump)
        if session is None:
            return False
        session_box["session"] = session
        self._begin_python_run()
        try:
            session.run_all()
        except macro_py.PythonMacroError as e:
            self.statusBar().showMessage(
                f"Python マクロのエラー: {e}", 8000)
            return False
        finally:
            dialog = stop_dialog_box.get("dialog")
            if dialog is not None:
                dialog.close()
                dialog.deleteLater()
            session.close()
            self._end_python_run()
        if session.stopped:
            self.statusBar().showMessage("Python マクロを止めました", 8000)
            return False
        if session.output:
            self.statusBar().showMessage(
                "print: " + " / ".join(session.output), 8000)
        return True

    def _apply_pane_width(self, pane):
        """右ペインの幅が PANE_WIDTH になるよう、スプリッタの
        配分を合わせる。ペインが既に取り替えられていたら何も
        しない。"""
        if self._python_dialog is not pane:
            return
        total = self._main_splitter.width()
        if total > PANE_WIDTH + 200:
            self._main_splitter.setSizes(
                [total - PANE_WIDTH, PANE_WIDTH])

    def run_python_macro_all(self):
        """Python マクロのペインを通し実行する (Shift+F2)。

        ペインが開いていれば前面に出して、そのまま通し実行する。
        開いていなければ開いてから通し実行する (実行するものが
        無ければ、ペインが開いて状態表示に理由が出る)。"""
        pane = self._python_dialog
        if pane is not None:
            try:
                pane.isVisible()
            except RuntimeError:
                pane = None
                self._python_dialog = None
                self._python_dialog_name = None
                self._python_pane_live = False
        if pane is None:
            pane = self.show_python_macro_dialog()
        else:
            pane.show()
            pane.raise_()
        if pane is not None:
            pane.run_all()
        return pane

    def show_python_macro_dialog(self, source=None, name="",
                                 on_save=None, live=False,
                                 registered_name=None):
        """マクロの Python を右ペインで見て・直して・実行する画面
        を開く。

        source が無ければ、いまのマクロ(記録した命令の列を Python
        へ変換したもの)を開く。on_save は (名前, ソース) を受ける
        登録の口で、渡されなければ「登録マクロとして残す」口を
        使う(同じ名前の登録があれば、そのキー割り当ては引き
        継ぐ)。live は記録開始の経路だけが渡す印で、このときだけ
        ペインを記録用にする(記録の差し込みは記録用ペインにだけ
        結びつけるため)。registered_name は、登録マクロから
        開いたときのその名前 (ペインの登録マクロ段で「読み込み
        中」として扱う)。"""
        if on_save is None:
            def on_save(name, new_source):
                key = ""
                entry = self._registered_macros.get(name)
                if entry is not None:
                    key = entry.get("key") or ""
                self.register_python_macro(name, new_source, key=key)
        if source is None:
            if self._current_python_source:
                source = self._current_python_source
            else:
                commands = (self.recorded_commands()
                            if self._recorder.recording
                            else self._current_macro)
                source = macro_py.commands_to_python(
                    commands, self._current_macro_name or "マクロ")
        # 右ペインとして出す (EDDy の画面を操作しながら、記録が
        # 増えていくのを見たり、その場でステップ実行したりできる
        # ように)。同じマクロのペインが出ていたら前面へ出すだけ。
        # 別のマクロを開くときは、今のペインを閉じてから開き直す
        # (アオイの指摘 req-20261114-22: 別のマクロを編集しよう
        # としても前の画面が出るだけだった)。
        dialog_name = name or self._current_macro_name
        existing = self._python_dialog
        if existing is not None:
            try:
                existing.isVisible()
            except RuntimeError:
                existing = None
                self._python_dialog = None
                self._python_dialog_name = None
                self._python_pane_live = False
        if existing is not None:
            if self._python_dialog_name == dialog_name:
                existing.show()
                return existing
            if not existing.try_close():
                # 実行中のペインは閉じられない。閉じたつもりで
                # 新しいペインを作ると、古いペインへの参照を
                # 失って子プロセスが残るおそれがあるので、作ら
                # ずに既存のペインを前に出すだけにする
                # (アオイの指摘 req-20261114-26)。
                existing.show()
                return existing
        pane_box = {}

        def _note_loaded(new_name):
            # ペインで読み込み・名前の変更・保存があったとき、
            # 窓側の「いまのペインのマクロ名」も合わせておく
            # (次に開くときの同名判定がずれないように)。
            if self._python_dialog is pane_box.get("pane"):
                self._python_dialog_name = new_name or ""

        pane = MacroPythonPane(
            None, source=source, name=dialog_name,
            session_factory=self._make_python_session,
            begin_run=self._begin_python_run,
            end_run=self._end_python_run,
            flush_run=self._flush_python_run,
            on_save=on_save,
            live_source=(True if live else None),
            library=self._pane_library(),
            loaded_name=registered_name,
            prompt_text=self.macro_prompt_text,
            on_loaded=_note_loaded)
        pane_box["pane"] = pane
        pane.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self._python_dialog = pane
        self._python_dialog_name = dialog_name
        self._python_pane_live = bool(live)
        self._main_splitter.addWidget(pane)
        self._apply_pane_width(pane)
        # 初回表示のタイミングでもう一度合わせる (生成直後は
        # スプリッタの幅がまだ確定していないことがあるため)。
        # なお、既定幅が効かなかった主因はペイン側の最小幅の
        # 方で、そちらはペインのボタン配置で解消してある
        # (req-20261114-26)。
        QTimer.singleShot(
            0, lambda: self._apply_pane_width(pane))

        def _forget_pane(*args):
            # 別のマクロのペインに取り替えた直後に、古いペインの
            # destroyed が遅れて届くことがある。今のペインで
            # なければ触らない。
            if self._python_dialog is pane:
                self._python_dialog = None
                self._python_dialog_name = None
                self._python_pane_live = False

        pane.destroyed.connect(_forget_pane)
        pane.show()
        return pane

    def save_macro(self, path, name="") -> bool:
        """いまのマクロ(記録中なら記録中の列)を書く。

        拡張子が .py なら Python、.txt ならテキスト形式(1行1命令)、
        それ以外は従来の JSON で書く。いまのマクロが Python の
        ときは、.py にそのまま書く(Python → 命令の列への変換は
        しないので、他の形式には書けない)。"""
        lowered = str(path).lower()
        if (not self._recorder.recording
                and self._current_python_source):
            if not lowered.endswith(".py"):
                self.statusBar().showMessage(
                    "Python のマクロは .py で保存してください", 6000)
                return False
            try:
                with open(path, "w", encoding="utf-8", newline="") as f:
                    f.write(self._current_python_source)
            except OSError as e:
                self.statusBar().showMessage(
                    f"マクロを保存できませんでした: {e}")
                return False
            return True
        commands = (self.recorded_commands() if self._recorder.recording
                    else self._current_macro)
        try:
            with open(path, "w", encoding="utf-8", newline="") as f:
                if lowered.endswith(".py"):
                    f.write(macro_py.commands_to_python(commands, name))
                elif lowered.endswith(".txt"):
                    f.write(macmod.commands_to_text(commands, name))
                else:
                    f.write(macmod.macro_to_json(commands, name))
        except OSError as e:
            self.statusBar().showMessage(f"マクロを保存できませんでした: {e}")
            return False
        return True

    def load_macro(self, path) -> list:
        """マクロのファイルを読み、いまのマクロにする。命令の列を
        返す(Python のマクロは命令の列が無いので空を返し、ソースは
        _current_python_source に持つ)。形式は中身で見分ける
        ({ か [ で始まれば JSON、それ以外はテキスト形式として
        読んでみて、読めなければ Python として読む)。読めなければ
        ValueError / OSError を上げる(呼び側が伝える)。"""
        with open(path, encoding="utf-8") as f:
            text = f.read()
        # 先頭の BOM と空白を除いて、{ か [ で始まれば JSON。
        head = text.lstrip("\ufeff \t\r\n")
        if head.startswith(("{", "[")):
            name, commands = macmod.macro_from_json(text)
            self._current_python_source = None
        else:
            try:
                name, commands = macmod.commands_from_text(text)
            except ValueError:
                # テキスト形式で読めなければ、Python として読む
                # (文法が読めなければ、そちらのエラーを上げる)。
                invalid = macro_py.validate_python(text)
                if invalid is not None:
                    raise ValueError(invalid)
                self._current_macro = []
                self._current_macro_name = (
                    os.path.splitext(os.path.basename(str(path)))[0])
                self._current_python_source = text
                return []
            self._current_python_source = None
        self._current_macro = commands
        self._current_macro_name = name
        return commands

    def save_macro_dialog(self):
        try:
            path, _ = QFileDialog.getSaveFileName(
                self, "マクロを保存", "",
                "マクロ (*.json *.txt *.py);;すべてのファイル (*)")
            if not path:
                return
            name = os.path.splitext(os.path.basename(path))[0]
            if self.save_macro(path, name):
                self.statusBar().showMessage("マクロを保存しました", 4000)
        except Exception as e:  # noqa: BLE001  スロットで投げ切らない
            self.statusBar().showMessage(f"マクロを保存できませんでした ({e})")

    def load_macro_dialog(self):
        try:
            path, _ = QFileDialog.getOpenFileName(
                self, "マクロを開く", "",
                "マクロ (*.json *.txt *.py);;すべてのファイル (*)")
            if not path:
                return
            commands = self.load_macro(path)
        except Exception as e:  # noqa: BLE001  理由は利用者への文にする
            self.statusBar().showMessage(f"マクロを読めませんでした: {e}")
            return
        # 開く・読み込むだけでは実行しない(実行は利用者が Python
        # の画面の実行ボタンを押したときだけ)。
        if self._current_python_source:
            self.statusBar().showMessage(
                "Python マクロを読み込みました"
                "（実行は Python マクロの画面から）", 6000)
        else:
            self.statusBar().showMessage(
                f"マクロを読み込みました（{len(commands)} 手。"
                "実行は Python マクロの画面から）", 6000)

    # ---------------------------------------------------------------
    # 登録マクロ(名前を付けて設定に残し、メニューとキーで呼ぶ)
    # ---------------------------------------------------------------
    def registered_macros(self) -> dict:
        """登録マクロの対応(名前 → {"commands", "key"} または
        {"python", "key"})の写し。"""
        return macmod.copy_registered(self._registered_macros)

    def macro_prompt_text(self):
        """現在のマクロ依頼文(設定にあればそれ、無ければ既定)。

        マクロペインの「AIへの依頼をコピー」が、仕様書と
        組み合わせる前の依頼文として使う。"""
        if self._macro_prompt:
            return self._macro_prompt
        return macro_spec.PROMPT_TEXT

    def set_macro_prompt_text(self, text):
        """マクロ依頼文を設定へ保存する(次回のコピーから効く)。"""
        self._macro_prompt = text
        self._persist_settings({MACRO_PROMPT_KEY: text})

    def edit_macro_prompt(self):
        """マクロ依頼文の編集窓を開き、保存されたら設定へ書く。"""
        dialog = MacroPromptDialog(self.macro_prompt_text(), self)
        if dialog.exec():
            self.set_macro_prompt_text(dialog.value())

    # ---------------------------------------------------------------
    # AI の投げ先(プロファイルの選択とカスタム)
    # ---------------------------------------------------------------
    def ai_target_selection(self):
        """いま選ばれている投げ先(プロファイル名。自動なら "")。"""
        return self._ai_target

    def ai_target_profile(self):
        """送信へ渡す投げ先。自動なら None、組み込みなら名前、
        カスタムなら辞書そのもの。カスタムが選ばれているのに
        辞書が無ければ None(自動と同じ扱いに倒す)。"""
        name = self._ai_target
        if not name:
            return None
        if name == aitmod.CUSTOM_PROFILE_NAME:
            return aitmod.find_profile(self._ai_target_profiles, name)
        return name

    def apply_ai_target(self, selection, custom_profile=None):
        """投げ先の変更を反映して保存する(設定画面からの口)。

        custom_profile が渡されたら、カスタムの並びへ差し替えて
        一緒に保存する。変わった分だけ差分を流す。"""
        updates = {}
        selection = aitmod.sanitize_selection(selection)
        if selection != self._ai_target:
            self._ai_target = selection
            updates[AI_TARGET_KEY] = selection
        if custom_profile is not None:
            profiles = aitmod.upsert_profile(
                self._ai_target_profiles, custom_profile)
            if profiles != self._ai_target_profiles:
                self._ai_target_profiles = profiles
                updates[AI_PROFILES_KEY] = profiles
        if updates:
            self._persist_settings(updates)

    def show_ai_target_settings(self):
        """「AI の投げ先」の設定画面を開く。

        組み込みの一覧は copilot_io の裏方から取る(copilot_loop を
        常駐の中で import しないため)。開くときに1回だけ裏方を
        起こす。取れなければ名前だけの最小限に倒す(自動と
        カスタムはそのまま使える)。"""
        try:
            builtins = copilot_io.list_profiles(timeout=15.0)
        except Exception:  # noqa: BLE001  一覧が取れないだけ
            builtins = [{"name": name}
                        for name in ("mscopilot", "m365")]
        custom = aitmod.find_profile(
            self._ai_target_profiles, aitmod.CUSTOM_PROFILE_NAME)
        dialog = AiTargetDialog(
            builtins, self._ai_target, custom, self,
            enumerate_windows=enumerate_visible_windows,
            prober=lambda profile: copilot_io.probe_input(
                profile=profile),
            filler=lambda text, profile: copilot_io.fill_text(
                text, profile=profile))
        if dialog.exec():
            custom_profile = None
            if dialog.custom_dirty:
                built = dialog.custom_profile()
                if (built["process_name"] or built["window_class"]
                        or built["app_id_prefix"]
                        or built["input_automation_id"]):
                    custom_profile = built
            self.apply_ai_target(
                dialog.selection_name(), custom_profile)

    def apply_registered_macros(self, mapping):
        """登録マクロの変更を反映して保存する。

        管理画面(editor/macro_dialog.py)からの変更を受ける口。
        メニューの項目とショートカットを付け直し、保存は macros
        キーへの差分のみ(丸ごと書き換えはしない)。"""
        self._registered_macros = macmod.sanitize_registered(mapping)
        self._rebuild_registered_macro_menu()
        self._persist_settings(
            {MACROS_KEY: macmod.copy_registered(self._registered_macros)})

    def register_macro(self, name, commands, key=""):
        """いまのマクロなどを、名前を付けて登録する。"""
        mapping = self.registered_macros()
        mapping[str(name)] = {"commands": macmod.copy_commands(commands),
                              "key": key}
        self.apply_registered_macros(mapping)

    def register_python_macro(self, name, source, key=""):
        """Python のマクロを、名前を付けて登録する。"""
        mapping = self.registered_macros()
        mapping[str(name)] = {"python": source, "key": key}
        self.apply_registered_macros(mapping)

    # ---------------------------------------------------------------
    # Python ペインの登録マクロ段への口 (管理画面と同じ保存経路)
    # ---------------------------------------------------------------
    def _pane_library(self):
        """MacroPythonPane の登録マクロ段へ渡す口の集まり。

        読み書きは管理画面 (MacroLibraryDialog) と同じ保存経路
        (apply_registered_macros) を使い、名前とキーの検証も
        管理画面の規則にそろえる。"""
        return SimpleNamespace(
            names=self._library_names,
            load=self._library_load,
            delete=self._library_delete,
            rename=self._library_rename,
            key_of=self._library_key_of,
            set_key=self._library_set_key)

    def _library_names(self):
        return list(self._registered_macros)

    def _library_load(self, name):
        """登録マクロを Python のソースで返す。

        Python の登録はソースそのまま、命令の列の登録は管理画面
        の「Python で開く」と同じ変換で Python にする。無ければ
        None。"""
        entry = self._registered_macros.get(name)
        if entry is None:
            return None
        if "python" in entry:
            source = entry["python"]
        else:
            source = macro_py.commands_to_python(
                entry.get("commands") or [], name)
        return {"source": source, "key": entry.get("key") or ""}

    def _library_delete(self, name):
        if name not in self._registered_macros:
            raise ValueError(f"マクロがありません（{name}）")
        mapping = self.registered_macros()
        del mapping[name]
        self.apply_registered_macros(mapping)

    def _library_rename(self, old, new):
        """名前の変更。検証は管理画面の rename_macro と同じ。"""
        new = macmod.validate_macro_name(new)
        if old not in self._registered_macros:
            raise ValueError(f"マクロがありません（{old}）")
        if new != old and new in self._registered_macros:
            raise ValueError(f"同じ名前のマクロが既にあります（{new}）")
        if new != old:
            mapping = self.registered_macros()
            renamed = {}
            for key_name, entry in mapping.items():
                renamed[new if key_name == old else key_name] = entry
            self.apply_registered_macros(renamed)
        return new

    def _library_key_of(self, name):
        entry = self._registered_macros.get(name)
        if entry is None:
            return ""
        return entry.get("key") or ""

    def _library_set_key(self, name, text):
        """キー割り当ての変更。管理画面の set_macro_key と同じ規則
        (組み込みの命令と重なるキーは付けられない。登録どうしで
        重なったら後勝ちで外す)。戻り値は (付けられたか, 知らせ
        の文)。"""
        if name not in self._registered_macros:
            return (False, f"マクロがありません（{name}）")
        normalized = normalize_keys(text)
        if normalized is None:
            return (False, "読めないキーです。")
        reserved = {}
        for cmd_name, keys in self._keymap.items():
            if keys:
                normalized_reserved = normalize_keys(keys)
                if normalized_reserved:
                    reserved[normalized_reserved] = \
                        keymapmod.command_label(cmd_name)
        if normalized and normalized in reserved:
            return (False,
                    f"『{normalized}』は組み込みの命令"
                    f"（{reserved[normalized]}）が使っているので、"
                    "マクロには付けられません。")
        mapping = self.registered_macros()
        displaced = []
        if normalized:
            for other, entry in mapping.items():
                if other == name:
                    continue
                if (normalize_keys(entry.get("key") or "") or "") \
                        == normalized:
                    entry["key"] = ""
                    displaced.append(other)
        mapping[name]["key"] = normalized
        self.apply_registered_macros(mapping)
        if displaced:
            names = "・".join(displaced)
            return (True,
                    f"『{normalized}』は『{names}』から外して"
                    f"『{name}』へ付けました。")
        return (True, "")

    def play_registered_macro(self, name) -> bool:
        """登録マクロを再生する。無ければステータスに出して False。"""
        entry = self._registered_macros.get(name)
        if entry is None:
            self.statusBar().showMessage(
                f"登録マクロがありません（{name}）", 4000)
            return False
        if "python" in entry:
            self._current_python_source = entry["python"]
            self._current_macro_name = name
            return self.play_python_macro(entry["python"])
        self._current_python_source = None
        self._current_macro = macmod.copy_commands(entry["commands"])
        self._current_macro_name = name
        return self.play_macro(self._current_macro)

    def show_macro_library(self):
        """マクロの管理画面(editor/macro_dialog.py)を開く。

        変更はその場でメニューへ反映され、設定へ保存される
        (apply_registered_macros 経由)。画面で「実行」を押したら、
        閉じたあとにそのマクロを再生する。"""
        reserved = {}
        for cmd_name, keys in self._keymap.items():
            if keys:
                reserved[keys] = keymapmod.command_label(cmd_name)
        dialog = MacroLibraryDialog(
            self, macros=self._registered_macros,
            reserved_keys=reserved,
            current_commands=lambda: (
                self.recorded_commands() if self._recorder.recording
                else macmod.copy_commands(self._current_macro)),
            on_change=self.apply_registered_macros)
        dialog.exec()
        if dialog.run_requested:
            self.play_registered_macro(dialog.run_requested)
        if dialog.python_requested:
            self._open_registered_macro_python(dialog.python_requested)

    def _open_registered_macro_python(self, name):
        """登録マクロを Python の右ペインで開く。

        Python の登録はそのソースを、命令の列の登録は Python へ
        変換したものを開く。ペインで保存すると、Python の登録と
        して残る(キーは引き継ぐ)。"""
        entry = self._registered_macros.get(name)
        if entry is None:
            return
        if "python" in entry:
            source = entry["python"]
        else:
            source = macro_py.commands_to_python(
                entry.get("commands") or [], name)
        self.show_python_macro_dialog(
            source=source, name=name, registered_name=name)

    def _rebuild_registered_macro_menu(self):
        """登録マクロのメニュー項目とショートカットを作り直す。

        ショートカットは、組み込みの命令が使っているキーとは付け
        ない(組み込み優先)。登録どうしで重なったら先の登録が勝つ
        (管理画面では後勝ちで解消されるので、重なりが残るのは
        設定を手で書き換えた場合だけ)。"""
        menu = self._macro_menu
        for item in self._registered_menu_items:
            if menu is not None:
                menu.removeAction(item)
            item.deleteLater()
        self._registered_menu_items = []
        self._registered_macro_actions = {}
        if menu is None:
            return
        if self._registered_macros:
            self._registered_menu_items.append(menu.addSeparator())
        used = set()
        for keys in self._keymap.values():
            if keys:
                normalized = QKeySequence(keys).toString(
                    QKeySequence.SequenceFormat.PortableText)
                if normalized:
                    # 照合は正規化した形で(表記ゆれで重なりを
                    # 見落とさないため)。
                    used.add(normalized.split(", ")[0])
        for name, entry in self._registered_macros.items():
            # 名前の "&" は Qt のメニューではニーモニックの印になる
            # ので、表示だけ "&&" に逃がす(名前そのものは変えない。
            # "&" が消えて別のキーに割り当たるのを防ぐため)。
            action = QAction(name.replace("&", "&&"), self)
            keys = (entry.get("key") or "").strip()
            normalized = (QKeySequence(keys).toString(
                QKeySequence.SequenceFormat.PortableText) if keys else "")
            if normalized and normalized not in used:
                action.setShortcut(QKeySequence(normalized))
                used.add(normalized)
            action.setShortcutContext(
                Qt.ShortcutContext.WidgetWithChildrenShortcut)
            for view in self._views:
                for edit in view.panes():
                    edit.addAction(action)
            action.triggered.connect(
                lambda _checked=False, n=name:
                self.play_registered_macro(n))
            menu.addAction(action)
            self._registered_menu_items.append(action)
            self._registered_macro_actions[name] = action

    # ---------------------------------------------------------------
    # 検索
    # ---------------------------------------------------------------
    def show_find_bar(self):
        self._reset_incremental_search()
        self._note_search_origin()
        self._find_bar.show()
        self._find_edit.setFocus()
        self._find_edit.selectAll()
        self._refresh_match_highlights()

    def _hide_find_bar(self):
        self._reset_incremental_search()
        self._find_scope_check.setChecked(False)
        self._find_bar.hide()
        self._clear_match_highlights()
        self._edit.setFocus()

    # ---------------------------------------------------------------
    # 指定行ジャンプ
    # ---------------------------------------------------------------
    def ask_goto_line(self):
        """行番号を聞いて、その行へ移動する(編集メニューと Ctrl+G)。

        入力は折り返し桁数の設定と同じ QInputDialog の小さな窓。
        Enter で移動して閉じ、Esc では何もせず閉じる(数字でない
        入力は、入力欄の検証で確定できない)。範囲は文書の行数まで
        (命令側でも収めるので、再生時の範囲外はそちらで収まる)。"""
        try:
            block_count = self._edit.document().blockCount()
            current = self._edit.textCursor().blockNumber() + 1
            value, ok = QInputDialog.getInt(
                self, APP_NAME, "移動する行", current,
                1, max(1, block_count), 1)
            if ok:
                self.execute_command("goto_line", {"line": value})
        except Exception as e:  # noqa: BLE001  スロットで投げ切らない
            self.statusBar().showMessage(f"移動できませんでした ({e})")

    # ---------------------------------------------------------------
    # ブックマークの一覧
    # ---------------------------------------------------------------
    def show_bookmark_dialog(self):
        """ブックマークの一覧の窓を開く。

        項目は開いた時点の印と行の内容(この窓はモーダルなので、
        開いている間に本文は変わらない)。選んだ行への移動は
        _jump_to_line(行頭に置いて中央に寄せる)。"""
        try:
            document = self._edit.document()
            entries = []
            for number in self._edit.bookmarks():
                block = document.findBlockByNumber(number)
                entries.append(
                    (number + 1, block.text() if block.isValid() else ""))
            dialog = BookmarkDialog(
                self, entries=entries,
                on_jump=lambda line: self._jump_to_line(max(0, line - 1)))
            dialog.exec()
        except Exception as e:  # noqa: BLE001  スロットで投げ切らない
            self.statusBar().showMessage(
                f"ブックマークを開けませんでした ({e})")

    # ---------------------------------------------------------------
    # フォルダ内の横断検索(grep)
    # ---------------------------------------------------------------
    def show_grep_dialog(self):
        try:
            folder = (os.path.dirname(self._doc.path)
                      if self._doc.path else "")
            word = self._find_edit.text()
            if not word:
                cursor = self._edit.textCursor()
                if cursor.hasSelection():
                    word = cursor.selectedText().replace("\u2029", "\n")
                    if "\n" in word:
                        word = ""
            pending = []
            dialog = GrepDialog(
                self, folder=folder, word=word,
                case_sensitive=self._find_case.isChecked(),
                on_jump=self.open_path_at_line,
                on_replace=lambda f, w, c: pending.append((f, w, c)))
            dialog.exec()
            if pending:
                f, w, c = pending[0]
                self.show_grep_replace_dialog(
                    folder=f, word=w, case_sensitive=c)
        except Exception as e:  # noqa: BLE001  スロットで投げ切らない
            self.statusBar().showMessage(f"検索を開けませんでした ({e})")

    def show_grep_replace_dialog(self, folder=None, word=None,
                                 case_sensitive=None):
        """フォルダ内の横断置換(grep して置換)の窓を開く。

        条件の初期値は検索バーから引き継ぐ(フォルダは今の文書の
        フォルダ、語が空なら選択中の文字列。grep の窓と同じ作法)。
        開いているファイルは対象から外すため、開いているパスの
        取得関数を渡す。"""
        try:
            if folder is None:
                folder = (os.path.dirname(self._doc.path)
                          if self._doc.path else "")
            if word is None:
                word = self._find_edit.text()
                if not word:
                    cursor = self._edit.textCursor()
                    if cursor.hasSelection():
                        word = cursor.selectedText().replace("\u2029", "\n")
                        if "\n" in word:
                            word = ""
            if case_sensitive is None:
                case_sensitive = self._find_case.isChecked()
            dialog = GrepReplaceDialog(
                self, folder=folder, word=word,
                repl=self._replace_edit.text(),
                case_sensitive=case_sensitive,
                regex=self._find_regex.isChecked(),
                open_paths=self.open_paths,
                on_jump=self.open_path_at_line)
            dialog.exec()
        except Exception as e:  # noqa: BLE001  スロットで投げ切らない
            self.statusBar().showMessage(f"置換を開けませんでした ({e})")

    # ---------------------------------------------------------------
    # 文書内のすべて検索(ヒットした行の一覧)
    # ---------------------------------------------------------------
    def show_find_all_dialog(self):
        """今の文書のすべて検索の窓を開く。

        検索の語と条件(大小区別・正規表現)は検索バーから引き継ぐ
        (語が空なら、選択中の1行を語にする。grep の窓と同じ作法)。
        選んだ行への移動は _jump_to_line(行頭に置いて中央に寄せる)。"""
        try:
            word = self._find_edit.text()
            if not word:
                cursor = self._edit.textCursor()
                if cursor.hasSelection():
                    word = cursor.selectedText().replace("\u2029", "\n")
                    if "\n" in word:
                        word = ""
            dialog = FindAllDialog(
                self, text=self._edit.toPlainText(), word=word,
                case_sensitive=self._find_case.isChecked(),
                regex=self._find_regex.isChecked(),
                on_jump=lambda line: self._jump_to_line(max(0, line - 1)))
            dialog.exec()
        except Exception as e:  # noqa: BLE001  スロットで投げ切らない
            self.statusBar().showMessage(f"検索を開けませんでした ({e})")

    def open_path_at_line(self, path, line) -> bool:
        """ファイルを開いて、行(1始まり)へ飛ぶ。grep の結果から使う。

        既に同じファイルをタブに開いていれば、そのタブを前に
        出して飛ぶだけ。別のファイルなら新しいタブで開く。"""
        existing = self.find_view_for_path(path)
        if existing is not None:
            self._activate_view(existing)
            self._jump_to_line(max(0, line - 1), existing)
            return True
        if not self.open_path(path):
            return False
        self._jump_to_line(max(0, line - 1))
        return True

    # ---------------------------------------------------------------
    # 検索の一致箇所すべての色付け
    # ---------------------------------------------------------------
    def _refresh_match_highlights(self):
        """いまの検索語に一致する箇所すべてへ色を付ける。

        現在のヒットは選択の色で見分けるため、色付けからは除く
        (_apply_match_highlights)。検索バーが出ていない・語が
        空のときは消す。通常検索はその場で数え(文字列の走査は
        速い)、正規表現は別プロセスの find_all に任せる(固まる
        式はそちらの時間切れが守る)。件数の上限は
        SEARCH_HIGHLIGHT_LIMIT で、超えたら先頭から上限まで。"""
        view = self._current_view()
        if view is None:
            return
        if not self._find_bar.isVisible() or not self._find_edit.text():
            self._clear_match_highlights()
            return
        typed = self._find_edit.text()
        word, use_regex = self._search_pattern(
            {}, typed, self._find_regex.isChecked())
        case_sensitive = self._find_case.isChecked()
        text = view.edit.toPlainText()
        if use_regex:
            try:
                rxfind.compile_search(word, regex=True,
                                      case_sensitive=case_sensitive)
            except rxfind.RegexFault:
                self._clear_match_highlights()
                return
            revision = view.edit.document().revision()

            def done(result, view=view, word=typed, text=text,
                     revision=revision):
                if self._current_view() is not view:
                    return
                if not self._find_bar.isVisible() \
                        or self._find_edit.text() != word:
                    return
                if view.edit.document().revision() != revision:
                    # 計算の間に編集された。付け直しは編集側の
                    # 間引きタイマー(_highlight_timer)が担う。
                    return
                self._apply_match_highlights(
                    view, self._spans_to_utf16(result["spans"], text))

            self._run_rx_async(
                "find_all", done, text=text, pattern=word,
                regex=True, case_sensitive=case_sensitive,
                limit=SEARCH_HIGHLIGHT_LIMIT, **self._scope_limits(text))
            return
        spans = []
        start = 0
        while len(spans) < SEARCH_HIGHLIGHT_LIMIT:
            index = docmod.find_next(text, word, start, case_sensitive)
            if index < 0:
                break
            spans.append((index, index + len(word)))
            start = index + max(1, len(word))
        self._apply_match_highlights(
            view, self._spans_to_utf16(spans, text))

    def _spans_to_utf16(self, spans, text):
        """(開始, 終了) の並びを Python の位置から QTextCursor の
        位置へ。本文にサロゲートペアが無ければ両者は一致する
        ので、その場合は変換しない(件数が多いときの節約)。"""
        if self._utf16_len(text) == len(text):
            return list(spans)
        return [(self._utf16_index(start, text),
                 self._utf16_index(end, text)) for start, end in spans]

    def _apply_match_highlights(self, view, spans):
        """色付けの範囲を、ビューの両ペインへ反映する。

        前に別のビューへ付けていた分は消す(色は今のタブだけに
        付ける)。現在のヒット(アクティブなペインで選択中の範囲
        と一致するもの)は、選択の色で見分けるため除く。"""
        if self._highlight_view is not None \
                and self._highlight_view is not view:
            for pane in self._highlight_view.panes():
                pane.set_match_highlights([])
        self._highlight_view = view
        cursor = view.active_edit().textCursor()
        if cursor.hasSelection():
            current = (cursor.selectionStart(), cursor.selectionEnd())
            if current in spans:
                spans.remove(current)
        for pane in view.panes():
            pane.set_match_highlights(spans)

    def _clear_match_highlights(self):
        """色付けをすべて消す(検索バーを閉じたとき)。"""
        self._highlight_timer.stop()
        if self._highlight_view is not None:
            for pane in self._highlight_view.panes():
                pane.set_match_highlights([])
            self._highlight_view = None
        view = self._current_view()
        if view is not None:
            for pane in view.panes():
                pane.set_match_highlights([])

    def _do_find(self, forward: bool, word=None, case_sensitive=None,
                 regex=None) -> bool:
        """検索の実体。word / case_sensitive / regex が None なら検索欄の
        値を使う(命令層からは、記録・再生のために使った値を渡してくる)。"""
        # 間引き待ちのリアルタイム検索が残っていたら止める(Enter を
        # 押した直後に、遅れて来たリアルタイム検索が選択を戻して
        # しまわないように)。
        self._inc_timer.stop()
        if word is None:
            word = self._find_edit.text()
        if not word:
            return False
        if case_sensitive is None:
            case_sensitive = self._find_case.isChecked()
        if regex is None:
            word, regex = self._search_pattern(
                {}, word, self._find_regex.isChecked())
        if regex:
            return self._do_find_regex(forward, word, case_sensitive)
        text = self._edit.toPlainText()
        cursor = self._edit.textCursor()
        if forward:
            start = (cursor.selectionEnd() if cursor.hasSelection()
                     else cursor.position())
            index = docmod.find_next(text, word, start, case_sensitive)
            if index < 0:
                index = docmod.find_next(text, word, 0, case_sensitive)
        else:
            start = (cursor.selectionStart() if cursor.hasSelection()
                     else cursor.position())
            index = docmod.find_prev(text, word, start, case_sensitive)
            if index < 0:
                index = docmod.find_prev(text, word, len(text), case_sensitive)
        if index < 0:
            self.statusBar().showMessage(f"「{word}」は見つかりません", 4000)
            self._refresh_match_highlights()
            return False
        cursor.setPosition(index)
        cursor.setPosition(index + len(word), QTextCursor.MoveMode.KeepAnchor)
        self._edit.setTextCursor(cursor)
        self._note_search_hit()
        self._center_cursor()
        self._refresh_match_highlights()
        return True

    # ---------------------------------------------------------------
    # リアルタイム検索(打っている途中からヒットへ飛ぶ)
    # ---------------------------------------------------------------
    def _reset_incremental_search(self):
        """リアルタイム検索の状態を初期化する(検索バーを開く・
        閉じるときと、検索語が空になったとき)。"""
        self._inc_timer.stop()
        self._inc_base = None
        self._inc_span = None
        self._set_find_not_found(False)

    def _set_find_not_found(self, not_found):
        """ヒットが無いときは検索欄の背景を薄い赤にする。見つ
        かったとき・語が空のときは元の見た目に戻す(ステータス
        バーの「見つかりません」と併用する、この窓の作法)。"""
        self._find_edit.setStyleSheet(
            "background-color: #ffd7d7;" if not_found else "")

    def _mark_incremental_not_found(self, word):
        self._set_find_not_found(True)
        self.statusBar().showMessage(
            f"「{self._shown(word)}」は見つかりません", 4000)
        # 一致が無いので、色付けも付け直して消す。
        self._refresh_match_highlights()

    def _on_find_edited(self, _text):
        """検索欄への入力のたびに呼ばれる。textEdited は人が打った
        ときだけ来る(setText では来ない)ので、マクロ再生やプロ
        グラムからの設定では走らない。"""
        self._request_incremental_search()

    def _on_find_condition_changed(self, _checked):
        """大小区別・正規表現の切り替えでも探し直す。検索バーが
        出ていないときは何もしない(材料だけ先に設定される使い方
        で、勝手に検索が走らないように)。"""
        if self._find_bar.isVisible():
            self._request_incremental_search()

    def _request_incremental_search(self):
        word = self._find_edit.text()
        if not word:
            self._reset_incremental_search()
            return
        self._note_search_origin()
        pattern, use_regex = self._search_pattern(
            {}, word, self._find_regex.isChecked())
        if not use_regex:
            self._inc_timer.stop()
            self._do_incremental_search()
            return
        # 正規表現: 式の文法だけ先に確かめる(コンパイル自体は固ま
        # らない。破滅的な式の実行は別プロセス側が時間切れで守る)。
        # 不正なら、その場で知らせて探さない(打ちかけの式で、別
        # プロセスを起こし続けないためでもある)。
        try:
            rxfind.compile_search(
                pattern, regex=True,
                case_sensitive=self._find_case.isChecked())
        except rxfind.RegexFault as e:
            self._inc_timer.stop()
            self._set_find_not_found(True)
            self.statusBar().showMessage(str(e), 8000)
            return
        # 打つたびに別プロセスを起こさないよう、少し待ってから
        # 探す(間引き)。新しい入力が来たらタイマーは数え直し。
        self._inc_timer.start(INCREMENTAL_SEARCH_DELAY_MS)

    def _incremental_base(self) -> int:
        """リアルタイム検索の起点(本文の位置)。

        直前のヒットがそのまま選択されている間は、打ち始めた
        ときの起点を使い続ける(打つたびに次のヒットへずれていか
        ないように)。選択が他へ移っていたら、そこを新しい起点
        にする。"""
        cursor = self._edit.textCursor()
        if self._inc_span is not None and cursor.hasSelection() and \
                (cursor.selectionStart(), cursor.selectionEnd()) \
                == self._inc_span:
            return self._inc_base
        base = (cursor.selectionStart() if cursor.hasSelection()
                else cursor.position())
        self._inc_base = base
        return base

    def _apply_incremental_hit(self, start, end, base):
        """ヒットを選択にして、起点とヒットの範囲を控える。"""
        cursor = self._edit.textCursor()
        cursor.setPosition(start)
        cursor.setPosition(end, QTextCursor.MoveMode.KeepAnchor)
        self._edit.setTextCursor(cursor)
        self._center_cursor()
        self._inc_base = base
        self._inc_span = (start, end)
        self._note_search_hit()
        self._refresh_match_highlights()

    def _do_incremental_search(self):
        """検索欄の今の語で、起点から一番近いヒットへ飛ぶ。

        通常の文字列はその場で探す(str.find は大きな文書でも速く、
        既存の次検索も同じ作法)。正規表現は _do_incremental_regex
        (既存の非同期経路)に回す。"""
        if not self._find_bar.isVisible():
            return
        word = self._find_edit.text()
        if not word:
            self._set_find_not_found(False)
            return
        case_sensitive = self._find_case.isChecked()
        word, use_regex = self._search_pattern(
            {}, word, self._find_regex.isChecked())
        if use_regex:
            self._do_incremental_regex(word, case_sensitive)
            return
        text = self._edit.toPlainText()
        base = self._incremental_base()
        index = docmod.find_next(text, word, base, case_sensitive)
        if index < 0 and base > 0:
            index = docmod.find_next(text, word, 0, case_sensitive)
        if index < 0:
            self._mark_incremental_not_found(word)
            return
        self._set_find_not_found(False)
        self._apply_incremental_hit(index, index + len(word), base)

    def _do_incremental_regex(self, word, case_sensitive):
        """リアルタイム検索の正規表現版。実処理は既存の非同期
        経路(_run_rx_async。別プロセス＋世代管理で、古い結果は
        捨てられる)に乗せ、起点より後ろに無ければ先頭から探す
        (巻き戻しは1回だけ、次検索の作法と同じ)。"""
        text = self._edit.toPlainText()
        base16 = self._incremental_base()
        base = self._py_index(base16, text)
        limits = self._scope_limits(text)
        revision = self._edit.document().revision()

        def apply_span(span):
            self._set_find_not_found(False)
            self._apply_incremental_hit(
                self._utf16_index(span[0], text),
                self._utf16_index(span[1], text), base16)

        def done(result):
            if self._edit.document().revision() != revision:
                return  # 検索の間に文書が変わった。結果は古い
            span = result["span"]
            if span is not None:
                apply_span(span)
                return
            if base == 0:
                self._mark_incremental_not_found(word)
                return

            def wrapped(result2):
                if self._edit.document().revision() != revision:
                    return
                span2 = result2["span"]
                if span2 is None:
                    self._mark_incremental_not_found(word)
                    return
                apply_span(span2)

            self._run_rx_async("find_next", wrapped, text=text,
                               pattern=word, start=0, regex=True,
                               case_sensitive=case_sensitive, **limits)

        self._run_rx_async("find_next", done, text=text, pattern=word,
                           start=base, regex=True,
                           case_sensitive=case_sensitive, **limits)

    # ---------------------------------------------------------------
    # 正規表現の非同期実行(待ちは裏スレッド、適用は GUI スレッド)
    # ---------------------------------------------------------------
    def _run_rx_async(self, op, on_done, **kwargs):
        """rxfind.run_operation を裏スレッドで回し、結果を on_done
        (結果の辞書)へ GUI スレッドで渡す。

        失敗(RegexFault)はステータスに出して on_done は呼ばない。
        新しい実行が始まったら古い結果は捨てる(検索や置換を連打
        しても、古い結果が後の状態を上書きしない)。結果は発注した
        タブについてのもので、そのタブが今のタブでなくなっていたら
        捨てる(裏のタブの本文を、目を離した直後に差し替えない
        ため)。世代と待ち受けはビューごとに持つ。"""
        view = self._current_view()
        if view is None:
            return
        view.rx_generation += 1
        generation = view.rx_generation
        view.rx_pending = (generation, on_done)
        bridge = self._rx_bridge

        def run():
            try:
                payload = (view, generation,
                           rxfind.run_operation(op, **kwargs))
            except rxfind.RegexFault as e:
                payload = (view, generation, e)
            except Exception as e:  # noqa: BLE001  理由は利用者への文にする
                payload = (view, generation, rxfind.RegexFault(
                    f"検索を実行できませんでした（{e}）"))
            bridge.finished.emit(payload)

        threading.Thread(target=run, daemon=True,
                         name="editor-rxfind").start()

    def _on_rx_finished(self, payload):
        view, generation, result = payload
        pending = view.rx_pending
        if pending is None or pending[0] != generation:
            return  # 新しい実行が始まっている。古い結果は捨てる
        view.rx_pending = None
        if view is not self._current_view():
            return  # 発注したタブは裏に回った。結果は捨てる
        if isinstance(result, rxfind.RegexFault):
            self.statusBar().showMessage(str(result), 8000)
            return
        pending[1](result)

    def _do_find_regex(self, forward: bool, word, case_sensitive) -> bool:
        """正規表現の検索(対話操作)。実処理は別プロセスで、待ちは
        裏スレッド(_run_rx_async)なので、遅い式でも窓は固まらない。
        マクロ再生中は、命令の順序を守るため同期版を使う。"""
        if self._replaying:
            return self._do_find_regex_sync(forward, word, case_sensitive)
        text = self._edit.toPlainText()
        cursor = self._edit.textCursor()
        if forward:
            start16 = (cursor.selectionEnd() if cursor.hasSelection()
                       else cursor.position())
        else:
            start16 = (cursor.selectionStart() if cursor.hasSelection()
                       else cursor.position())
        start = self._py_index(start16, text)
        revision = self._edit.document().revision()
        op = "find_next" if forward else "find_prev"
        limits = self._scope_limits(text)

        def done(result):
            if self._edit.document().revision() != revision:
                return  # 検索の間に文書が変わった。結果は古いので捨てる
            span = result["span"]
            if span is not None:
                self._apply_find_span(span, text)
                return
            wrap_start = 0 if forward else len(text)

            def wrapped(result2):
                if self._edit.document().revision() != revision:
                    return
                span2 = result2["span"]
                if span2 is None:
                    self.statusBar().showMessage(
                        f"「{self._shown(word)}」は見つかりません", 4000)
                    return
                self._apply_find_span(span2, text)

            self._run_rx_async(op, wrapped, text=text, pattern=word,
                               start=wrap_start, regex=True,
                               case_sensitive=case_sensitive, **limits)

        self._run_rx_async(op, done, text=text, pattern=word, start=start,
                           regex=True, case_sensitive=case_sensitive,
                           **limits)
        return True

    def _apply_find_span(self, span, text):
        """検索で得た (開始, 終了) を選択にする。text は検索時点の
        本文(位置の単位の変換に使う)。"""
        cursor = self._edit.textCursor()
        cursor.setPosition(self._utf16_index(span[0], text))
        cursor.setPosition(self._utf16_index(span[1], text),
                           QTextCursor.MoveMode.KeepAnchor)
        self._edit.setTextCursor(cursor)
        self._note_search_hit()
        self._center_cursor()
        self._refresh_match_highlights()

    def _note_search_hit(self):
        cursor = self._edit.textCursor()
        self._current_view().search_hit = (
            cursor.selectionStart(), cursor.selectionEnd())

    def _do_find_regex_sync(self, forward: bool, word, case_sensitive) -> bool:
        """正規表現の検索の同期版(マクロ再生専用)。実処理は
        rxfind が別プロセスで回すので、不正な式はエラー表示に、
        固まる式は時間切れの失敗になる。"""
        text = self._edit.toPlainText()
        cursor = self._edit.textCursor()
        if forward:
            start16 = (cursor.selectionEnd() if cursor.hasSelection()
                       else cursor.position())
        else:
            start16 = (cursor.selectionStart() if cursor.hasSelection()
                       else cursor.position())
        start = self._py_index(start16, text)
        op = "find_next" if forward else "find_prev"
        try:
            span = rxfind.run_operation(
                op, text=text, pattern=word, start=start,
                regex=True, case_sensitive=case_sensitive)["span"]
            if span is None:
                wrap_start = 0 if forward else len(text)
                span = rxfind.run_operation(
                    op, text=text, pattern=word, start=wrap_start,
                    regex=True, case_sensitive=case_sensitive)["span"]
        except rxfind.RegexFault as e:
            self.statusBar().showMessage(str(e), 8000)
            return False
        if span is None:
            self.statusBar().showMessage(f"「{word}」は見つかりません", 4000)
            return False
        cursor.setPosition(self._utf16_index(span[0], text))
        cursor.setPosition(self._utf16_index(span[1], text),
                           QTextCursor.MoveMode.KeepAnchor)
        self._edit.setTextCursor(cursor)
        self._center_cursor()
        self._refresh_match_highlights()
        return True

    # ---------------------------------------------------------------
    # AI へ送る
    # ---------------------------------------------------------------
    def send_selection(self):
        cursor = self._edit.textCursor()
        if not cursor.hasSelection():
            self.statusBar().showMessage("選択範囲がありません")
            return
        if self._send_thread is not None:
            self.statusBar().showMessage("AI へ送信中です")
            return
        # QPlainTextEdit の選択文字列は段落の区切りが U+2029 になる。
        text = cursor.selectedText().replace("\u2029", "\n")
        self._start_send(text, force=False)

    def _start_send(self, text, force):
        """送信を裏のスレッドで始める。sender の呼び方は
        sender(text) が通常、sender(text, True) が「入力欄の上書きを
        承知で送る」再送(force)。投げ先のプロファイルが選ばれて
        いるときだけ、キーワード profile= で併せて渡す(自動の
        ときの呼び方は従来と1つも変えない)。"""
        self._pending_send_text = text
        self.statusBar().showMessage("AI へ送信しています…")

        def run():
            try:
                profile = self.ai_target_profile()
                if profile is not None:
                    result = self._sender(text, force, profile=profile)
                elif force:
                    result = self._sender(text, True)
                else:
                    result = self._sender(text)
            except Exception as e:  # noqa: BLE001  理由は利用者への文にする
                result = copilot_io.SendResult(
                    False, f"AI に送れませんでした（{e}）")
            self._bridge.finished.emit(result)

        self._send_thread = threading.Thread(
            target=run, daemon=True, name="editor-copilot-send")
        self._send_thread.start()

    def _on_send_finished(self, result):
        self._send_thread = None
        if getattr(result, "needs_confirm", False):
            # Copilot の入力欄に書きかけの文がある。そのまま送ると
            # 上書きされて消えるので、利用者に確かめてから送り直す。
            if self._confirm_overwrite_input():
                text = self._pending_send_text
                if text:
                    self._start_send(text, force=True)
                    return
            self.statusBar().showMessage(
                "送信をやめました（入力欄の文はそのままです）", 8000)
            return
        self.statusBar().showMessage(result.message, 0 if not result.ok else 8000)

    def _confirm_overwrite_input(self) -> bool:
        """AI の入力欄の書きかけを上書きして送ってよいか。"""
        if self.ask_overwrite_input is not None:
            return bool(self.ask_overwrite_input())
        answer = QMessageBox.question(
            self, APP_NAME,
            "AI の入力欄に書きかけの文があります。\n"
            "そのまま送ると、選択している範囲で上書きされて、"
            "書きかけの文は消えます。送りますか？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No)
        return answer == QMessageBox.StandardButton.Yes

    # ---------------------------------------------------------------
    # テスト・呼び側からの参照
    # ---------------------------------------------------------------
    def is_dirty(self) -> bool:
        """どれかのタブに未保存の変更があるか。再起動・終了の
        巻き添え判定(feature_screen.restart_blockers、
        filer.confirm_losses)から呼ばれる。"""
        return any(view.is_modified() for view in self._views)

    def restart_loss_count(self) -> int:
        """窓を閉じたら失われる未保存の内容の件数。

        セッション(控え)が有効な窓は、閉じても控えから戻るので
        普段は 0(= EDDy のために再起動を止めない)。ただし控えの
        書き込みが失敗している窓だけは 1 と数える(控えが無いまま
        閉じると、未保存の内容がどこにも残らないため。通常の未保存
        タブは、控えが書けている限り数えない)。セッションが無効な窓
        (テスト等)は、未保存のタブの数を返す
        (dirty_window_state がこれを使う)。"""
        if self._session_path is not None:
            return 1 if self._session_save_failed else 0
        return sum(1 for view in self._views if view.is_modified())

    def tab_count(self) -> int:
        """開いているタブの数。"""
        return len(self._views)

    def open_paths(self) -> list:
        """タブで開いているファイルのパス(無題は除く)。"""
        return [view.doc.path for view in self._views if view.doc.path]

    def contains_path(self, path) -> bool:
        """そのファイルがタブに開いているか。"""
        return self.find_view_for_path(path) is not None

    def activate_path(self, path) -> bool:
        """そのファイルのタブを前に出す。開いていなければ False。

        外部から「ファイルを開く」要求が来たときに、呼び側
        (feature_screen・filer の単一インスタンス経路)が使う。"""
        view = self.find_view_for_path(path)
        if view is None:
            return False
        self._activate_view(view)
        return True

    def current_document(self) -> docmod.TextDocument:
        self._sync_text()
        return self._doc

    def text(self) -> str:
        return self._edit.toPlainText()
