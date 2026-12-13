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
- 画面キャプチャ(Rapture)・音声出力切替・ホットキー類は Windows 専用のまま。今回は対象外。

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
（まだありません）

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
