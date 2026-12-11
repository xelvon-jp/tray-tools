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

### Windows 側（pull してテストした結果）
（まだありません）
