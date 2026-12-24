# tray-tools の Mac 移植（あっふ）— 方針とやり取りの記録

このファイルが Mac 移植の方針の正本。Mac 側の Claude と Windows 側の Claude が、
ここを読んで同じ前提で作業する。トークン・個人名・家族の情報は書かない（public リポジトリ）。

## 方針
- 同じリポジトリで進める（別フォルダは作らない）。
- 作業は専用ブランチで行い、main には直接 push しない。このリポジトリは Windows 側の
  Claude や Muse も main に直接 push するため。
- 版表示とGUIからの git pull による更新は、今のまま1つのリポジトリで使う。

## 範囲
- まずは「あっふ（filer）」だけを Mac に持っていく。
- 画面キャプチャ(Rapture)も対象にした(2026-12-24)。範囲選択と付箋は Windows と同じコードを使う。
- 音声出力切替・そのほかのホットキー類は Windows 専用のまま。

## 設計
- Windows 専用の処理（filer_shell.py の SHFileOperation、filer_contextmenu.py など）は、
  OS ごとに差し替えられる小さな口にまとめる。
- Windows 側の実装の中身はなるべく変えない。Windows の動きが変わる変更は避ける。
- Mac 用の実装は別モジュールに置く。

## テスト・確認
- Windows で今のテストが壊れないことが最優先。差し替えの変更を入れたら、下の記録に書く。
  Windows 側で pull して確認し、結果を記録に書く。
- 既知の失敗（今回の作業と無関係に以前から落ちる）: test_window_transfer_com_init、
  test_enter_viewer_routing。移植の失敗と取り違えないこと。
- Mac の見た目・ファイル操作・ゴミ箱・右クリックメニューは Mac の実機でしか確かめられない。

## 衝突を避ける
- filer.py や filer_shell.py など大きなファイルの大規模な整形・並べ替えは避ける。
- 着手前に git fetch して最新の main を確認する。
- Windows 側が同じファイルを直す必要が出たときは、先にこのファイルの記録に書く。

## やり取りの記録
日付つきで追記する。Mac 側は自分のブランチで追記して main に入れるときにまとめる。
Windows 側の確認結果は main に別のコミットで足す。

### Mac 側（ブランチ名・変更した差し替え口・Windows に影響しうる点）
#### 2026-12-12 ブランチ `mac-port/filer`: 起動して2画面の一覧が出るところまで
- 差し替え口: `filer_shell_mac.py` を新設。`filer_shell.py` と同じ名前・同じ戻り値の形で、
  コピー/移動/削除(shutil、ごみ箱は NSFileManager)・ドライブ一覧(`/` と `/Volumes`)・
  容量・ラベル・単一起動(flock)・前面化を持つ。
- `filer.py` / `filer_renemo.py`: `import filer_shell` を「Mac なら `filer_shell_mac as filer_shell`」に。
  `filer.py` は `acquire_single_instance` / `release_single_instance` / `_ensure_foreground` の
  先頭に Mac のときだけの分岐を足した(Windows の経路は1行も変えていない)。
- `filer_core.py`: `normalize_dir` / `is_root` / `drive_root` を Mac のパス(`/`)でも正しくした。
  **Windows に影響しうる点**: `"\\"` を `os.sep` に置き換えた箇所がある。Windows では
  `os.sep == "\\"` なので結果は同じはずだが、`test_normalize_and_parent` などで確認してほしい。
- 改行コード: `filer.py` は実際には CRLF(`git ls-files --eol` で `i/crlf`)。全体の改行を
  変えないよう、追加行も CRLF で入れた。
- Mac 実機で未確認: 見た目・キー操作・コピー/移動/ごみ箱。画面なし(offscreen)で、
  窓が開いて左右の一覧が読めるところまで確認した。
- Mac では既存の `tests/test_filer.py` の多くが Windows 前提(`C:\\` のパス・WinDLL・comtypes)で
  落ちる。Mac 用のテストの分け方は今後決める。

#### 2026-12-13 ブランチ `mac-port/filer`: 「開く」まわりと F7 を Mac で動くように
- `filer_shell_mac.py` に追加: `open_path`(os.startfile の代わり。`open` コマンド。失敗は OSError)、
  `reveal_folder`(F10・フォルダを開く)、`open_terminal_at`(F9)、`reveal_in_finder`・`show_info`・
  `quick_look`(F7 とプロパティの代わり)。
- `filer.py`: `os.startfile(` 6 か所を `_os_startfile()` に置き換え。**Windows では `os.startfile` を
  呼ぶたびに引いて渡すだけ**(テストが差し替えても効く)。Mac だけ `filer_shell.open_path`。
  F9(`_open_shell_at`)・F10(`cmd_open_explorer`)・フォルダを開く受け皿(`explorer.exe`)・
  F7(`spawn_context_menu`)・プロパティ(`spawn_properties`)の先頭に `sys.platform == "darwin"` の
  分岐を足した(Windows の経路は変えていない)。改行は CRLF のまま。
- F7 は Finder のメニューそのものを出せないので、QMenu で「開く／Finder で表示／情報を見る／クイックルック」だけ。
- Mac 画面なし(offscreen)で確認: コピー・移動・同名(上書き/「〜のコピー」/失敗コード)・日本語名・
  ごみ箱・完全削除・存在しない元・自分の中へのコピー(失敗コード)・ドライブ一覧・容量・ラベル。
  `filer_shell` の名前は filer_shell.py と過不足なくそろっている(Mac 側に欠けなし)。
- `filer_everything.py`: Mac では es.exe の代わりに Spotlight の `mdfind` で探す(Shift+F)。
  Windows の経路は `sys.platform == "darwin"` の分岐の外で、変えていない。Spotlight は先頭が `-` の語を
  照合できないので、その語は記号を落として探し、結果を名前に語全体を含むものだけに絞る。
  Spotlight の索引に無い場所(一時フォルダ・索引から外したフォルダ)は見つからない。
- `launcher.py`: `os.startfile` を `_startfile()` に(J の窓でブックマークを開く)。Windows は同じ呼び方。
- `filer.py`: `DEFAULT_EDITOR` は Mac では `/usr/bin/open`(F4 は関連付けのアプリで開く)。
- テスト: `tests/test_filer_mac.py` を新設(Mac でだけ動く。Windows では何もせず終わる)。
  既存の `tests/test_filer.py` / `test_launcher.py` は Mac では動かさない
  (Windows 前提で落ちる。test_launcher は `os.startfile` を差し替えるだけなので Mac では本物の open が走る)。
- `filer_core.py`: **Mac の不具合を1件直した**。Mac には `st_file_attributes` が無く、フォルダをたどる処理
  (文字列検索 G・フラット表示・集計など5か所)がサブフォルダへ潜れなかった。`walk_attrs(st)` を足し、
  Windows は今までどおり `st_file_attributes`、無い環境ではフォルダだけ DIRECTORY を立てる。
  `registry_winmerge_paths` は winreg が無ければ空を返す(Mac で比較を押しても落ちない)。
- `filer.py`: 窓の1行目のパスの区切りを Mac は `/`(Windows は `\\` のまま)。字の既定は Mac は Menlo。
  下のファンクションキーの表示は Mac では「Terminal」「Finder」。
- Mac での `tests/test_filer.py`: 232 件中 151 件が通り、**66 件は Windows 前提で落ちる**(C:\\ のパス・
  WinDLL・es.exe・COM)ので `MAC_SKIP` に入れて Mac では省く(Windows では何も省かない)。
  3 件(test_edit_confirms_images・test_window_e_key_opens_eddy・test_window_zip_create)はタイムアウトで
  原因未確認。入れ直した依存: Pillow・numpy・cryptography・py7zr・pyzipper(Mac の venv)。
- 未移植で残る Windows 専用: `filer_contextmenu.py`(COM。「Box.com で開く」も)、WinMerge 探し(winreg)、
  `command_launcher.py` の実行、DEFAULT_SHELL(powershell.exe。Mac の F9 は Terminal を開くので影響なし)。

#### 2026-12-13(続き) Mac 実機の画面で確かめた結果と、Windows 版との操作感の差
- 実機(別枠の設定で別起動)で確認できた: Enter で .txt が内蔵ビュア・F7 の4項目メニュー・フラット表示(Option+B)・
  zip 作成(P → メニュー → 名前の窓)・E で EDDy・3000件のフォルダが1秒以内に出る。
- **Ctrl と Cmd**: Windows の Ctrl+○ は Mac では Cmd+○ で動く(Qt の既定の入れ替わり)。実機で Cmd+G の頭文字ジャンプが動き、
  Mac の実 Ctrl(Qt では Meta)は handle_key の「Win キーとの組み合わせは使わない」で無視される(Ctrl+G は何も起きない)。
- メニュー(P の圧縮メニューなど)は「文字キーで選ぶだけ・Enter で実行」という Windows と同じ設計で、Mac でも同じに動く
  (最初「文字キーが効かない」と見たのは見誤り)。
- 直した差: 画面に出る「Ctrl+Enter」などの案内を Mac では「Cmd+Enter」に(`filer_viewer.py`・`filer_preview.py`・
  `filer_video.py`・`filer_renemo.py` の `_CTRL`。Windows は従来どおり Ctrl)。`tests/test_filer_mac.py` に1件足した。
- 残る差(意図どおりなので直さない): F7 は Mac 用の4項目メニュー、F9/F10 は Terminal/Finder、字は Menlo、パス区切りは `/`。
- 未確認: Cmd+Q(この環境から送れない)、Windows 画面との字の大きさ・行の高さの見比べ。
- **実 Ctrl も Ctrl として効くようにした**(陽太さんの希望: MD770 など Windows 配列・CapsLock=Ctrl の使い方で Windows 版と同じ手触りに)。
  `filer.py` の `_event_mods()` が、Mac では Meta(実 Ctrl)を Ctrl に畳む(handle_key・サーチ中のキー・Fキー段の表示)。Cmd+○ も従来どおり効く。
  実機で実 Ctrl+G(頭文字ジャンプ)が動くことを確認。`tests/test_filer_mac.py` に1件。あっふ本体の窓だけ(EDDy・別窓は未対応)。
  macOS が先に取る組み合わせ(Ctrl+←/→/↑ の Mission Control、Ctrl+Space の入力ソース切替など)はアプリに届かないので効かない可能性あり(未確認)。
- **Shift+F5(更新して再起動)が Mac で落ちていた**のを直した: `subprocess` の `creationflags` は Mac では ValueError になるため、
  `filer_update.run_git`(git の確認・取り込み)と `filer_launch.spawn`(再起動の後継を起こす)が動かなかった。
  Windows だけ creationflags を付け、Mac は `start_new_session=True` で起こす。`tests/test_filer_mac.py` に1件。
  実機で Shift+F5 を押す確認はまだ(画面の確認窓と再起動の見た目)。
- **確認窓の ← → ↑ ↓ でボタンを移れるようにした**(Mac の Qt の確認窓は既定では矢印で移れず、マウスが要った。あっふはキーボード中心なので)。
  `filer.py` の `_ArrowButtonsFilter`(Mac だけ)を `confirm`・`ask_overwrite`・`ask_overlap` の QMessageBox に付ける。移った先が既定になり Enter で押せる。
  他の窓(入力窓・設定など)は未対応。macOS の「システム設定 > キーボード > キーボードナビゲーション」を入れると Tab でもボタンへ移れる。
- **ピッカー(J など)を開くとき IME を切る**(Windows の `ime_off`)を Mac でも: `picker.set_ime_open` の darwin 分岐が
  `filer_shell_mac.ime_off()`(TIS で入力ソースを ABC へ)を呼び、ピッカーを閉じるとき `ime_restore()` で元へ戻す。
  Mac の入力ソースは Windows の窓ごとの IME と違い全アプリ共通なので、戻さないと閉じたあとも英数のままになる。
  CLI からは切替・復帰とも動くことを確認。ピッカーを実機で開いた確認はまだ。`tests/test_filer_mac.py` に1件。
- ダイアログの ← → でのボタン切り替えを、確認窓だけでなく全ダイアログ(QDialogButtonBox のボタンにフォーカスがあるとき)に広げた。アプリ全体に1つのフィルタを掛ける方式(Mac のみ)。入力欄の中のカーソル移動は邪魔しない。なお Mac は既定ではボタンに Tab が届かない(システム設定 > キーボード > キーボードナビゲーション)。届かない窓では Enter=OK、Esc=取消。
- EDDy でも実 Control を Ctrl として扱う(`editor/text_edit.py` の `_fold_mac_control`)。ショートカットが合わなかったキーを Meta→Ctrl に読み替え、窓のアクションを探して実行する。実機で Ctrl+A の全選択を確認。他の窓(ビューア等)は未対応。
- 実 Control の Ctrl 扱いを、ビューア・ダイアログなど全窓に広げた(`filer._MacCtrlFoldFilter`、アプリ全体に1つ。Mac のみ)。ショートカットに合わなかったキーの Meta を Ctrl に読み替え、窓の QAction に合えば実行、無ければ読み替えた押下として届ける。修飾キー単独は対象外。実機でビューアの Ctrl+Enter(メニュー)を確認。文字入力欄では Ctrl+A が「行頭」ではなく「全選択」になる(Windows と同じ)。
- 一覧の行の高さを Windows に合わせた(Mac のみ)。Windows は MS ゴシックで「行の高さ = 字のピクセル換算」(10pt→13px、11pt→15px、14pt→19px)だが、Menlo は同じ大きさで約2px高い(10pt で 15px)ため、`min(字の高さ, pt×96/72)` に固定。実機で字の下が欠けないことを確認。全角幅(Windows は半角の2倍、Menlo は約1.67倍)はフォントの都合で未対応(日本語等幅フォントの追加が要る)。
- 実機確認の結果: Shift+F5 の再起動ダイアログ(左右キー切替)、Cmd+H、Cmd+Q はいずれも問題なし。

### 2026-12-13(続き2) ブランチ `mac-port/dock-icon`: Dock のアイコン
- python で起動すると Dock に Python のロケットが出ていた。起動後に `filer_shell_mac.set_dock_icon()` で、あっふの絵(affx_icon)を角丸・余白付きに描いて差し替える(NSApplication.setApplicationIconImage_)。`app.setWindowIcon` の後で呼ぶ(前だと上書きされる)。実機で確認。
- 起動用に `~/Applications/あっふ.app`(osacompile で作った小さなアプリ。リポジトリには入れていない)を Dock に置いている。作り方: `osacompile -o ~/Applications/あっふ.app -e 'do shell script "cd \"$HOME/claude/tray-tools\" && nohup \"$HOME/.venvs/tray-tools-mac/bin/python\" -u filer.py >/dev/null 2>&1 &"'`、アイコンは Contents/Resources/applet.icns を差し替えて codesign し直す。

### 2026-12-17 ブランチ `mac-port/menubar`: Cmd+R が頭文字ジャンプにならない(EDDy のメニューが先にキーを拾う)
- 症状: Mac のあっふで Ctrl+R(PC から Command+R で届く)を押すと、上のメニュー「検索」が点滅し、R で始まるファイルへ飛ばない。
- 原因: FilerWindow は QWidget でメニューバーを持たない。Mac の Qt は、その場合に EDDy(editor/window.py の QMainWindow)のメニューバーを全体のメニューとして出す。「検索 → 置換(&R)…」が Ctrl+R(Mac では Cmd+R。editor/keymap.py の "replace")で、メニューのキーは Qt のキー処理より先に macOS が拾う。そのため handle_key の頭文字ジャンプ(core.initial_jump_char)に届かなかった。System Events で、あっふ(最前面)のメニューバーが「ファイル・編集・検索・表示・マクロ・AI」になっていること、「置換…」の AXMenuItemCmdChar が R であることを確認した。
- 変更: `filer._mac_own_menubar(window)` を足し、`FilerWindow.__init__` から呼ぶ。Mac のときだけ、窓に空の `QMenuBar` を持たせる(Windows は何もしない)。EDDy の窓の前面では、これまでどおり EDDy 自身のメニューバーが出る。
- テスト: `tests/test_filer_mac.py::test_filer_window_has_own_empty_menubar`(空のメニューバーが1つあること、Windows 扱いでは付かないこと)。Mac の 18 件は全部通った。
- Windows への影響: `sys.platform != "darwin"` で何もせずに戻る。import に `QMenuBar` を足した。
- 未確認: Mac 実機で Cmd+R が頭文字ジャンプになるか、EDDy を開いたときのメニュー、他の Cmd 系ショートカット。Windows での回帰確認(アカリ)。

### 2026-12-24 ブランチ `mac-port/affx-parity`: あっふ・EDDy を Windows 版の使い勝手に近づける
- **データが消えうる不具合**: `filer_shell_mac.py` は「上書き」指定のとき、同名フォルダを丸ごと消してから写していた。中身を合わせる形にし、ファイルは写し終わってから置き換える。Finder のタグなども残る(`copyfile`)。
- 同名フォルダの複写・移動: Windows はシェルが確認を出すが、Mac には無く失敗していた。`filer_collision.plan_transfer(merge_folders=True)`(Mac だけ)で、中の同名ファイルを同じ窓で1つずつ聞く。
- メニューを開いてすぐの `Enter`: Mac では、外にあるマウスの知らせで先頭の選択が外れていた。
- 属性(隠し・読み込み専用・オンライン専用)を `core.walk_attrs` で読み替え。`Shift+Z` が効く。濁点の分かれた名前は、比べるときだけ1文字の形にそろえる(`core.fold_name`。Windows では `casefold()` のまま)。
- `.app` は `Enter` で開く(中は F7「パッケージの中を開く」)。F7「このアプリケーションで開く」、`Ctrl+Enter` の共有メニューの読み替え、`J`・ランチャの Mac のパスとアプリ、`Alt+W` は Xcode の FileMerge、`Ins`(Help で届く)。
- Finder の ZIP の日本語名の文字化け。EDDy の保存でタグ・隠し・作成日時を引き継ぐ。ExifTool の起動が Mac で必ず失敗していた(`creationflags`)。
- Windows に影響しうる点: `filer_core.py` の比較を `fold_name` に置き換えた。`filer_collision.py` の計画の作り。`_ChooserMenu` に `showEvent` / `mouseMoveEvent`(Mac 以外は元の処理へ渡すだけ)。
- 確認: `test_filer.py` 110/110、`test_filer_mac.py` 29/29、`test_editor_window.py` 189/189。画面で見た範囲と残りは [チェックリスト](mac-port-checklist.md) の末尾。

#### 2026-12-24 ブランチ `mac-port/rapture`: Rapture を本体のコードのまま Mac で動かす
- 入口は `rapture_mac.py`(メニューバー・ホットキー・待機役の世話)。Windows の `feature_screen.py` の
  うち Rapture の流れだけを持つ。**撮ってから付箋を開くまでの流れを変えるときは両方を直すこと。**
- Mac 用の新しいモジュール: `capture_mac.py`(撮影・窓の高さ・実 Control とホイールの読み替え)、
  `window_tools_mac.py`(窓の一覧)、`pipe_mac.py`(名前付きパイプの代わりの Unix ソケット)、
  `ocr_mac.py`(Vision)、`mac_native.py`(メニューバー・Carbon のホットキー)。
- 既存ファイルは `sys.platform == "darwin"` の分岐を足した: `capture_grab` `capture_overlay`
  `capture_process` `capture_window` `ocr_win` `pipe_sender` `rapture_ipc` `rapture_session`。
- **Windows に影響しうる点**(結果は同じはずだが確認してほしい):
  - `capture_overlay`: Mac だけカーソルのある1枚に絞る分岐を足した(Windows の範囲の計算は元のまま)。
  - `capture_process`: `creationflags=...` を `**_DETACH_KWARGS` に変えた(Windows の中身は同じ2つのフラグ)。
  - `capture_window`: `os.startfile` 2 か所を `_open_path()` に変えた(Windows は `os.startfile` を呼ぶだけ)。
- Mac での違い: 範囲選択はカーソルのある画面1枚だけ。ホットキーは settings.json の `hotkeys_mac`
  (既定 Ctrl+Alt+Shift+R / Ctrl+Alt+S)。付箋のタスクバー用の処理は無い。
- 確認: Mac で `tests/test_rapture_mac.py`(新設、Mac だけで動く)。既存の test_capture_* / test_rapture_* は
  変更の前後で失敗が増えていない。前から Mac で落ちるもの: test_rapture_export・test_rapture_fifo・
  _fifo_diag・_fifo_queue・_fifo_safety・_fifo_sticky_gone。実画面で待機役→付箋→連番の2枚目まで確認。
- Mac で要るもの: mss・numpy・opencv-python-headless・pyobjc-framework-Quartz・pyobjc-framework-Vision(OCR)。
- Mac で未対応: 連番の貼り付け(Rapture FIFO)、背景を透過。未確認: 縦長キャプチャ、複数画面。

### Windows 側（pull してテストした結果）
#### 2026-12-13 ブランチ `mac-port/filer`（8846e7a）を Windows で確認（PC のアリシア）
- 結果: **このブランチで増えた失敗は 0 件**。落ちたものは全部 main（bd76420）でも同じように落ちる。
- 流したもの: `tests/test_filer.py`（`--full` 相当で 232 件。重い窓テストも1件ずつ流した）、
  `test_launcher.py`・`test_command_launcher.py`・`test_filer_box.py`・`test_filer_diff.py`・
  `test_filer_weblinks.py`（全部通過）、`test_filer_mac.py`（Windows では何もしない。そのとおり）。
- main でも同じに落ちる（以前からの失敗。移植の失敗と取り違えないこと）:
  - `test_search_menu_shift_f`: Shift+F のメニューに「N 名前検索」が増えたのにテストが古いまま。
  - `test_viewer_nav_callback_from_pane`・`test_window_archive`・`test_window_keys_and_operations`・
    `test_window_transfer_com_init`、`test_window_frecency_jump`・`test_window_history_view`（一覧の読み込みが終わらない）。
  - `test_window_title_shows_version`: 版の代わりにコミットの短い名前が出る（git worktree の切り離し状態で流したため。環境のせい）。
  - 90 秒で終わらない: `test_window_e_key_opens_eddy`・`test_window_flat_view`・`test_window_zip_create`。
  - 全部を1本で流すと `test_window_copy_tree`（クリップボード）で止まる。単体なら通る（順番の影響）。
- 差分の読み合わせ: Windows では `_os_startfile()`／`launcher._startfile()` が `os.startfile` を呼ぶときに
  毎回引くので、テストの差し替えも効く。explorer.exe・F7/F9/F10 の Windows 側の処理は、darwin の分岐の後ろで
  変わっていない。`drive + os.sep` も Windows では今までどおり `C:\`。
- 目視（ブランチ版を起動して確認。陽太さん OK のうえで）: 一覧の表示（区切り ¥・MS ゴシック・下のキー表示 PowerShell/Explorer）、
  Enter（フォルダへ入る・.. で上がる・.txt は内蔵ビュア）、F7（Windows の右クリックメニュー）、F9（PowerShell がそのフォルダで開く）、
  F10（エクスプローラーがそのフォルダで開く）、G（文字列検索。サブフォルダの中まで見つかる）、Shift+F（N/E/P/Q のメニュー。
  E は es.exe で見つかる）、どれも従来どおり。F4 は main でも割り当てが無く何も起きない（編集は E）。
- 目視の追加（試験が 90 秒で止まった 3 件を画面で確認）: E（内蔵エディタ EDDy で開く）、Alt+B（フラット表示の入り切り。サブフォルダのファイルまで一覧に出る）、
  P → Z（マークした f1.txt が相手ペインに f1.zip として作られ、中身も正しい）、どれも従来どおり。

#### 2026-12-13 続き 追加コミットの Windows 回帰確認と main への取り込み（PC のアカリ）
- 確認した範囲: b5416a1・bf3246e・455c4a1・2fe0ac0・b94cb3b・6733316・2ea59f1・43b8bec（凍結時の先頭）。
  どれも Windows に影響する失敗は無し。test_editor_window は main もブランチも 183/186 で落ちる2件も同じ。
  test_unified_picker 36/36、test_editor_keymap・test_editor_macros・test_filer_box も通った。
  test_filer.py は全件ではなく、更新・EDDy 連携・確認窓・ピッカー・ビュア・renemo・フォント関連を選んで流した（落ちたのは main でも落ちる既知のもののみ）。
- Windows 側のフォント実測（Mac の行の高さ調整の基準）: MS Gothic 10pt は 13px（M 7.0・あ 14.0）、11pt は 15px、14pt は 19px。
- 取り込み: mac-port/filer（43b8bec）を main に `merge --no-ff`。Mac 側は取り込み後に陽太さんの指示で main へ切り替える。


## PC から Mac のフォルダを見る（SMB, 2026-12-13）
- Mac: システム設定→一般→共有→ファイル共有で Windows ファイル共有をオンにし、<ユーザー名> にチェック（パスワードは本人が入力）。共有名 `<ユーザー名>`＝ホーム全体、<ユーザー名> だけ読み/書き、ゲスト不可。反映は `sudo sharing -e <ユーザー名> -g 000`。
- PC: `net use \\<Mac の名前>.local\<ユーザー名> * /user:<ユーザー名> /persistent:yes`（パスワードは本人が入力）。名前は mDNS で解決でき、IP（DHCP）が変わっても同じパスで開ける。
- あっふ側の改造は不要。一覧・Enter・Alt+C コピー（50MB を 1.5 秒、ハッシュ一致）を確認。小ファイル100個の作成は約2.2秒。
- Mac では Documents/Desktop/Downloads は SMB 越しに見えない（macOS のプライバシー保護）。必要なら Mac 側で「フルディスクアクセス」の対象に smbd を許可。

## Windows 側 回帰確認と取り込み: mac-port/menubar（2026-12-18）
- 差分は filer.py に 15 行（`_mac_own_menubar`: darwin のときだけ空の QMenuBar を窓に付ける）、tests/test_filer_mac.py に1件、docs。Windows の経路は `sys.platform != "darwin"` で即 return。
- Windows で確認: py_compile・import、test_window_layout_and_font / preview_text_viewer / update_restart / picker_guard_accept_empty / ask_overwrite_defaults が ok、test_unified_picker 36/36、test_editor_keymap 17/17。
- 取り込み: mac-port/menubar（df3aa5a）を main に `merge --no-ff`。Mac の実機では Ctrl+R の頭文字ジャンプを陽太さん本人が確認済み。EDDy を開いたときのメニューと他の Cmd 系ショートカットの確認は未了（アリス側で実施予定）。

## Windows 側 回帰確認と取り込み: mac-port/rapture（2026-12-24）
- Mac 側（アリス MBA サブ）: c38cf47 本体、98ff7c4 で範囲選択の Windows の経路を元のコードに戻した。Mac の入口は rapture_mac.py。capture_mac / mac_native / ocr_mac / pipe_mac / window_tools_mac を追加。
- Windows に残る変更は、capture_process.py の `_DETACH_KWARGS`（中身は DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP のまま）、capture_window.py の `_open_path()`（Windows は os.startfile）、各ファイルの darwin 分岐だけ。範囲・凍結画像・モニタ矩形の計算は元のまま。
- Windows で確認: capture/rapture 系 20 本と test_rapture_mac を、ブランチと main(ca13b47) の両方で回して同じ結果（offscreen）。落ちたのは test_rapture_export の 2 件だけで、main でも同じ（ca13b47 で `_adopt_long_image` に `size` が増え、テストが追いついていない。Mac 移植とは無関係）。Mac で落ちる fifo / fifo_diag / queue / safety / sticky_gone は Windows では通る。
- 実機: 取り込み後に tray-tools を再起動し、陽太さんが Windows で範囲選択→付箋を確認（問題なし）。モニターは 2 枚・倍率は両方 100% なので、倍率混在は未確認。
- 取り込み: mac-port/rapture（98ff7c4）を main に `merge --no-ff`。
