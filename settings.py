# settings.py
# settings.json の読み書きを行う。存在しない場合は自動生成し、壊れている場合は
# デフォルトにフォールバックする(rapture-py/settings.py の挙動を踏襲)。
# 書き込みは必ず一時ファイル経由の os.replace で行い、直前の内容を
# settings.json.bak(1世代)に残す。壊れたファイルは settings.json.broken-<日時> へ
# 退避し、そのプロセスでは以後そのファイルへの保存を止める(既定値で上書きして
# 利用者の設定を消してしまわないため)。
import json
import os
import shutil
import sys
import time
from datetime import datetime
from pathlib import Path

# 既定の保存先。ドライブ直下(C:\bak 等)は権限の無いPCでは作成に失敗しうるので、
# 必ず書けるユーザープロファイル配下にする。
DEFAULT_SAVE_FOLDER = str(Path.home() / "Pictures" / "rapture")

# 音声デバイスIDはPCごとに異なるGUIDなので、既定値としては持てない(他PCで使うと
# 存在しないIDになる)。音声アイコンのメニュー「デバイスを登録/解除…」で選ぶか、
# setup.py の検出で埋める(どちらもIDと match_name を自動で書き込む)。
DEFAULT_SETTINGS = {
    "capture": {
        "hide_duration_ms": 2000,
        "save_folder": DEFAULT_SAVE_FOLDER,
        "save_format": "png",
        "jpeg_quality": 90,
        "history_days": 0,
        "pen_color": "#ff0000",
        "pen_width": 3,
        "highlighter_enabled": False,
        # 付箋が出るまでの待ちを消すための待機プロセス。有効(既定)にすると、Python と Qt を
        # 読み込んで最初の描画まで済ませた付箋プロセスを常に1つ起こしておき、キャプチャの
        # ときはそこへ画像と表示位置を送るだけにする(範囲を選んでから付箋が出るまで
        # 実測10ms前後)。false にすると1枚ごとにプロセスを起こす従来の形へ戻る
        # (このPCで355ms、遅いPCでは3秒以上かかるという報告もある)。
        # 代償は常時1プロセスぶんのメモリ(専有27MB程度)だけ。有効でも無効でも、
        # キャプチャそのものの成否は変わらない(待機役が居なければ従来の道へ落ちる)。
        "prewarm": True,
        # 範囲選択のエッジ吸着(capture_snap.py)。ドラッグ中、枠の各辺を近くの境界(窓の縁・ボタンの枠・
        # 画像の縁・罫線・画面の端)へ寄せる。Ctrl を押している間は反転(オンならオフ、オフならオン)で、
        # 離した瞬間の状態で確定する。numpy の先読みが間に合っていない間は吸着しない。
        "snap_enabled": True,          # false で既定オフ(Ctrl 押下中だけ使える)
        "snap_distance_px": 8,         # 吸着距離(論理px)。0 で完全に無効(Ctrl でも吸わない)
        "snap_threshold": 10,          # 隣り合う画素の色差(0-255)がこれ以上を「境界」とみなす
        "snap_min_coverage": 0.6,      # 辺の長さのうち、境界が続いている割合の下限
        "snap_include_border": True,   # 1〜2px の枠線は、線を含めて切る(false で線の内側)
        "snap_window_edges": True,     # 第2段階用(窓の矩形の辺も候補にする)。今は未使用
        "snap_debug": False,           # 吸着の計算時間を rapture_timing.log へ書く
        "snap_loupe": True,            # カーソル付近の拡大表示(ルーペ)。吸着先の確認用
        "snap_loupe_zoom": 8,          # ルーペの倍率(2〜16)。元画像21x21画素を表示する
        "snap_loupe_corner_cells": 31, # 角(縦横の両方を吸着)のルーペが取り込む範囲(21〜51の奇数。広いほど倍率は下がる)
    },
    # 窓を崩さない入力(click / key / type)の focus=true(前面化してから送る)の条件。
    # 既定は前面化しない。focus=true でも、focus_allow に入っていない窓・ユーザーが直近
    # focus_idle_seconds 秒以内に操作した間は前面化も入力もしない。
    # focus_allow の要素は {"exe": "msedge.exe", "title_contains": "Muse"}(title_contains は省略可)。
    "input": {
        "focus_idle_seconds": 3,
        "focus_allow": [{"exe": "msedge.exe", "title_contains": "Muse"}],
    },
    # 連番キャプチャの「コマ送り帯」と「除外」(rapture_session.py。付箋の中だけで動く)。
    # 型や範囲が違う値は黙って既定に戻る(rapture_session.load_config)。
    #   strip … 付箋の下に細い帯(撮ったコマ=区切り1つ)を出す。有効なコマが2枚以上のときだけ。
    #     false なら出さない(←→・Delete も効かない)
    #   strip_height … 帯の高さ(論理px、4〜24)  thumb_height … 帯にマウスを乗せたとき出るサムネの高さ(24〜160)
    #   exclude_mode … Delete での除外。"trash"=ファイルをごみ箱へ送る(既定) /
    #     "session"=セッションから外すだけ(ファイルは残す)
    #   undo_keep … 除外を付箋の中で Ctrl+Z で戻せる件数(ファイルのバイト列をメモリに控える。0〜200)
    #   image_cache … コマ送りで読み直さないよう覚えておくフル画像の枚数(1〜16)
    "rapture": {
        "strip": True,
        "strip_height": 8,
        "thumb_height": 48,
        "exclude_mode": "trash",
        "undo_keep": 20,
        "image_cache": 3,
    },
    # Rapture 連番キャプチャの第4段階(拡張)と「スマホへ送る(QR)」の設定(rapture_ext.py)。
    #   compact_confirm … 「連番を詰める」の前に確認のダイアログを出す(既定 true。詰めた直後は
    #     付箋が開いている間 Ctrl+Z で元の名前へ戻せる)
    #   phone_send … 付箋の右クリックに「スマホへ送る（QR）」を出す。environment が 1 の PC だけで
    #     有効(あっふの C→S と同じ条件)。false にすると環境1でも出さない
    "rapture_ext": {
        "compact_confirm": True,
        "phone_send": True,
    },
    "screen": {
        # スリープ抑止サブメニューに並べる時限(分)。「無期限」と「解除」は常に付く。
        # スリープ抑止のメニューに並べる時間(分)。ここに無い長さは「時間を指定…」から
        # その場で入れられる。有効中に選び直すと、そこから数え直す(延長になる)。
        "keep_awake_minutes": [15, 30, 60, 120, 240],
        # マウスジグラーも同じ作り(時限の選択肢＋無期限＋解除)。スリープ抑止と違って
        # 周期的に入力を送るので、送る間隔と「何秒無操作なら送るか」も持つ。
        # 間隔の既定60秒は、リモートデスクトップのアイドルタイムアウト(通常10〜15分)に
        # 対して十分余裕がある値。
        "jiggler_minutes": [30, 120],
        "jiggler_interval_seconds": 60,
        "jiggler_idle_seconds": 30,
    },
    # Rapture FIFO 貼り付け(撮った連番を、Ctrl+V を押すたびに撮った順に1枚ずつ貼る。
    # rapture_fifo.py / rapture_fifo_core.py)。付箋の右クリック「この連番を順に貼る」か、
    # トレイの「📥 FIFO貼り付け」から入れる(ホットキーは割り当てない)。型や範囲が違う値は
    # 黙って既定に戻る(rapture_fifo_core.load_config)。
    #   paste_as … 貼る形。"image"=画像(既定) / "image_and_file"=画像+ファイル(CF_HDROP も載せる) /
    #     "path"=ファイルのパスの文字列
    #   start_from … 付箋の「FIFO 貼り付けモードを開始」で始めたときの最初の「次」。"first"=先頭へ表示を移す(既定) /
    #     "current"=付箋で見ているコマから
    #   auto_finish … 付箋が閉じていて全部貼り終えたら自動でオフにする(付箋が開いている間は終えない。撮れば続く)
    #   session_keep_days … 連番の一覧(%LOCALAPPDATA%\traytools\rapture_sessions)を残す日数(1〜365)。
    #     一覧は索引だけなので、消しても画像は失われない
    #   queue_max … 貼っている最中・直後に来た Ctrl+V を捨てずに順番待ちにする最大件数(0〜10。0 で従来どおり捨てる)。
    #     押しっぱなし(オートリピート)は積まない
    #   min_interval_ms … 1回貼ってから次をクリップボードへ載せるまでの最小間隔(0〜2000)。貼り先のアプリが
    #     クリップボードの更新に追いつかず取りこぼすときは伸ばす
    #   clip_settle_ms … クリップボードへ載せてから Ctrl+V を送るまでの待ち(0〜1000。既定150)。別のプロセスが
    #     クリップボードを掴んでいる間に貼り先が読んで取りこぼすのを避ける。0 で待たない(従来)
    #   log_enabled … 診断ログ rapture_fifo.log(アプリのフォルダ。256KB で世代退避)を書く
    #   diag … 貼り付けの300ms・1500ms後に前面窓・クリップボードの様子を diag 行で残す(壊れ画像の切り分け用。log_enabled が前提)
    #   done_ctrl_v … 全部貼った後の Ctrl+V。"swallow"=何も貼らない(既定。クリップボードが私たちの載せたままのとき。別の物を
    #     コピーしていれば普通に貼れる) / "pass"=通す(最後の画像がもう一度貼られる)
    #   frame_px … FIFO 貼り付けモード中の付箋の外周の色枠の太さ(論理px。0〜8。0 で枠なし。表示だけで保存・コピーには入らない)
    #   min_opacity_in_mode … モード中の付箋の不透明度の下限(0.2〜1.0。色枠を見失わないため。ホイールでもこれより下げられない)
    #   end_prompt … 最後まで貼ったときの確認。"dialog"=モーダルのダイアログを出す(既定) / "off"=出さない(次なしのまま) / "exit"=出さずに終える
    #   end_dialog_delay_ms … 最後の Ctrl+V を送り直してからダイアログを出すまでの待ち(200〜1500。貼り先への着地を待つ)
    #   end_dialog_guard_ms … ダイアログが出てから入力を受け付けない時間(0〜2000。押しっぱなしの誤選択防止)
    "rapture_fifo": {
        "paste_as": "image",
        "start_from": "first",
        "auto_finish": True,
        "session_keep_days": 7,
        "queue_max": 3,
        "min_interval_ms": 120,
        "clip_settle_ms": 150,
        "log_enabled": True,
        "diag": True,
        "done_ctrl_v": "swallow",
        "frame_px": 4,
        "min_opacity_in_mode": 0.6,
        "end_prompt": "dialog",
        "end_dialog_delay_ms": 400,
        "end_dialog_guard_ms": 400,
    },
    # 出力デバイスの登録。並び順がそのまま切り替え(audio_toggle)の巡回順になる。
    # 各要素は {label, id, icon, color, match_name}。icon は headphone / speaker /
    # monitor のいずれか(それ以外は色だけの丸)。id と match_name はアプリが自動で
    # 埋めるので手で書かなくてよい。
    "audio": {
        "devices": [],
    },
    # 音声入力(押している間だけ録音する方式)が、押したままなのに止まったら音で知らせる
    # (dictation_guard.py)。音声アイコンのメニューからも切り替えられる。
    #   key … 見るキー。"right ctrl" / "right alt" / "right shift"
    #   process … マイクを使うアプリの実行ファイル名
    #   limit_seconds / warn_before_seconds … 自動で止まる長さと、その何秒前に予告するか
    "dictation_guard": {
        "enabled": False,
        "key": "right ctrl",
        "process": "claude.exe",
        "limit_seconds": 120,
        "warn_before_seconds": 15,
        # 既定の出力とは別に、この名前(一部でよい)の機器でも鳴らす。空なら使わない
        "also_device": "",
    },
    # 外から呼ぶツール。空なら同梱のものを使う(presenter.html はこのフォルダにある)。
    # 別の場所に置いたものを使いたいときだけパスを書く。
    #
    # web_presenter_* は「🌐 サイトを取り込んで開く」(web_presenter.py)の調整用。
    #   timeout_seconds … 読み込みの打ち切り。loadFinished が永遠に来ないサイトがある
    #     ので必ず切る。重いページを相手にして毎回間に合わないなら伸ばす。
    #   settle_ms … 読み込み完了から DOM を取り出すまでの追加の待ち。load 直後に中身を
    #     書き足すページ向け。骨組みだけしか取り込めないときは伸ばす。
    #   strip_scripts … 取り込んだ HTML から <script> を落とす。取り込んだ JS が
    #     発表者ツールの iframe の中で暴れて表示が崩れるサイト向けの逃げ道。
    #     既定は false(スライド送りを JS が担う資料もあるため)。
    #   web_presenter_recent … 入力欄に出す履歴。取り込みに成功したときだけ増える。
    "tools": {
        # HTMLを開くのに使うブラウザ。edge / chrome / firefox、または実行ファイルの
        # フルパス。既定のブラウザに任せないのは、Firefox だと presenter.html が
        # 真っ白になるため(about:blank へ document.write する作りと、Firefox の
        # file:// の扱いが噛み合わない。Chrome と Edge では動く)。
        "browser": "edge",
        # スマホ通知(Pushover)のメニューを出すか。既定は「トークンを登録済みなら
        # 出す」で、この値は「まだ登録していないPCでも出したい」ときに書く。
        # 複数のPCで同じコードを動かしており、業務用の端末に個人の通知先の入口が
        # 並んでいても使い道がないため。
        "pushover": False,
        "presenter": "",
        "web_presenter_timeout_seconds": 30,
        "web_presenter_settle_ms": 800,
        "web_presenter_strip_scripts": False,
        "web_presenter_recent": [],
    },
    # Mac 解除サーバー(mac_unlock.py)。別プロジェクトの unlock_server.py を子プロセスで
    # 預かる。viewer_dir が空(既定)のPCではメニューも出さず、何も起動しない。
    #   viewer_dir … unlock_server.py があるフォルダ(PCごとに書く)
    #   enabled    … true なら tray-tools 起動時にサーバーも起動する(メニューの「動かす」)
    #   python     … 起動に使う Python。既定 "pythonw"(コンソール窓なし)
    "mac_unlock": {
        "viewer_dir": "",
        "enabled": False,
        "python": "pythonw",
    },
    # Ripple(ripple.py)。別プロジェクト mac_viewer の端専用モード(edge_only.pyw)を子プロセスで
    # 預かる。画面の端へマウスを押しつけると Mac を操作できる機能。app_dir が空(既定)のPCでは
    # 起動せず、メニューに「場所が未設定」と出す。
    #   app_dir … mac_viewer のフォルダ(edge_only.pyw と main.py がある場所。PCごとに書く)
    #   enabled … 既定 true。tray-tools 起動時に Ripple を起動する(メニューのオン/オフと連動して保存)
    #   python  … 起動に使う pythonw。空なら mac_unlock.python、それも空なら "pythonw"
    "ripple": {
        "app_dir": "",
        "enabled": True,
        "python": "",
    },
    # 画面に重ねて使うプレゼン支援(presenter_overlay.py)。レーザーポインタ・
    # スポットライト・黒画面/白画面。presenter.html がブラウザの中だけの道具なのに対し、
    # こちらは画面の上に重ねるので対象を選ばない(ウェブでも PowerPoint でも PDF でも効く)。
    #
    # poll_interval_ms は、透過した窓では受け取れないカーソル位置を QCursor.pos() で
    # 読みに行く周期。16で60fps相当。滑らかさと負荷の兼ね合いは presenter_overlay.py の
    # DEFAULT_POLL_INTERVAL_MS に実測値付きで書いてある(33にすると負荷は半分)。
    # partial_repaint は「動いた周りだけ描き直す」。万一描き残し(尾を引く)が出たら
    # false にすると毎回全面を描き直す。
    #
    # target_screen は出す先。"cursor"(既定)ならカーソルのある画面1枚、"all" なら全画面。
    # 既定を1枚にしてあるのは、マルチディスプレイで全画面を覆うと手元の資料や発表者
    # ツールまで見えなくなるため。レーザーとスポットライトは、カーソルが別の画面へ
    # 移れば窓ごと追いかける(黒画面/白画面は出した画面に留まる)。
    #
    # laser_radius は光点の芯の半径、laser_glow_radius はその外に広がる淡い光の半径(px)。
    # spotlight_radius は素通しの半径、spotlight_feather はその外側で減光へ戻すまでの幅、
    # spotlight_dim は周囲の暗さ(0〜1、1で真っ黒)。
    # spotlight_radius と spotlight_dim は、画面ミラー中なら手元のツールバーの上で
    # ホイール(暗さは Shift+ホイール)を回して発表の最中に変えられる。変えた値はここへ
    # 書き戻されるので、次に始めるときも同じ設定で始まる。
    # blank_click_to_close を false にすると、黒画面/白画面はクリックでは消えなくなる
    # (ホットキーとトレイメニューだけで解除する)。
    "presenter_overlay": {
        "poll_interval_ms": 16,
        "partial_repaint": True,
        "target_screen": "cursor",
        "laser_radius": 9,
        "laser_glow_radius": 26,
        "laser_color": "#ff2d2d",
        "laser_opacity": 0.9,
        "spotlight_radius": 140,
        "spotlight_feather": 60,
        "spotlight_dim": 0.72,
        "blank_black_color": "#000000",
        "blank_white_color": "#ffffff",
        "blank_click_to_close": True,
    },
    # 手元の画面の一部を別のモニタへ全画面でミラーする「画面ミラー」(screen_mirror.py)。
    # 範囲を選んだあともその中は普通に操作でき、操作した結果がそのまま向こうに映る。
    # 画面共有(Teams等)に出しているモニタへ向けて使う。
    #
    # 選ぶ範囲の大きさは自由で、固定されるのは縦横比だけ。そのぶん大きく選ぶほど重い。
    # このPCでの実測は 1280x720 で 29.6fps(1コアの71%)、1920x1080 で 25.8fps(108%、
    # コマ落ちする)。重いと感じたら範囲を小さくするか、fps を落とす。範囲選択中は
    # その大きさで出せそうなfpsが出るし、ミラー中は実測値が手元の枠に出る。
    #
    # fps は1秒あたりに送る枚数(1〜60)。既定30。
    # target_screen_name は出す先のモニタ名(QScreen.name())。トレイメニューの
    #   「ミラー先」から選ぶとここへ書かれる。空なら「選択範囲が乗っていないモニタ」の
    #   先頭を自動で使う(モニタが3枚以上ある構成では明示的に選ぶこと)。
    # aspect は範囲選択の既定の縦横比("16:9" / "4:3" / "free")。選択中も 1/2/3 キーと
    #   ホイールで切り替えられる(切り替えた結果はその起動の間だけ覚える)。
    # cursor_* はミラー先に描く矢印。実カーソルは映らないので自前で描いている。
    #   拡大率によらず一定の大きさにしてあり、cursor_size はその一辺(論理px)。
    # click_ripple はクリックした瞬間にミラー先へ波紋を出す。画面共有では「今押した」が
    #   伝わりにくいため。_ms は消えるまでの時間、_radius は広がりきったときの半径。
    # source_frame は手元に「いまミラーしている範囲」の枠を出す。枠は範囲の外側に描くので
    #   ミラーには映り込まない。枠の外の帯に実測fpsも出る。
    # toolbar は手元の枠の下に出す操作パネル(レーザー・スポットライト・黒画面・白画面・
    #   カンペ・静止・範囲の選び直し・終了)。これも範囲の外に置くのでミラーには映り込まない
    #   (置ける場所が無いときは出ない)。右側の説明欄はタイトルバーを兼ねていて、そこを
    #   ドラッグするとミラー範囲ごと動く(大きさは変わらない)。アイコンの上のドラッグでは
    #   動かない——押すつもりで滑っただけで範囲が動いては困るため。
    #   ツールバーの上でホイールを回すとスポットライトの半径、Shift(かCtrl)+ホイールで
    #   暗さが変わる(スポットライトのアイコンの上なら消えていても効く)。変えた値は
    #   presenter_overlay の spotlight_radius / spotlight_dim へ書き戻される。
    # notes は手元のカンペ(発表者だけが見るメモ)を範囲の右隣に出す。中身は notes/
    #   フォルダに置いた *.md / *.txt で、ファイル名がそのまま表示名になる(定型文の
    #   snippets/ と同じ流儀)。読むだけのパネルで、書き足すのは「編集」ボタンから
    #   外部エディタ、直したら「再読込」。「# 見出し」の章は ◀ ▶ でワンクリックで
    #   行き来でき、「目次」で一覧(## は字下げして一緒に並ぶ)、「一覧」で別のカンペへ
    #   切り替えられる。文字の大きさは A- / A+ と Ctrl+ホイール。
    #   置き場所は範囲の右、入らなければ左、どちらも無理なら出さない——共有側に
    #   映してよいものではないので、撮影範囲に掛けるくらいなら出さない。
    # notes_width はそのパネルの幅(論理px)。240 を下回る指定は 240 に丸める
    #   (折り返しだらけで読めないものを出しても意味が無い)。
    # notes_font_size は本文の大きさ(7〜32)。発表中に A- / A+ や Ctrl+ホイールで
    #   変えると、ここへ書き戻される。
    # notes_file は最後に開いていたカンペの表示名。次に始めたときも同じものが開く
    #   (消されていたら先頭のものへ寄せる)。
    # freeze_frame_* は静止(一時停止)しているときの枠の色。通常の枠より目立たせてある。
    #   静止したまま話し続けるのが最悪なので、ここは主張してよい。
    # blank_frame_* はミラー先だけを黒画面/白画面で覆っているときの枠の色。ミラー中の
    #   黒画面/白画面は向こうだけを覆い、手元は普通に見えたままにする(次に何を見せるか
    #   準備できるように)。そのぶん手元の見た目でしか気付けないので、静止とは別の色で
    #   主張する。ミラーしていないときの黒画面/白画面は従来どおりカーソルのある画面を
    #   覆う(presenter_overlay の blank_* を使う)。
    #
    # scaling は拡大方法。"auto"(既定) / "smooth" / "fast"。拡大する以上、補間による
    #   滲みは避けられない(Qt の選択肢は双線形と最近傍の2つだけで、間は無い)。本当の解は
    #   「等倍で映すこと」で、そのために presets に「ミラー先と同じ解像度」を入れてある。
    #   auto は倍率が整数のときだけ fast(最近傍)にする。整数倍なら元の1画素が正方形へ
    #   そのまま分かれるので中間色が生えず、輪郭が鈍らない。半端な倍率で fast にすると
    #   行ごとに太さの違う文字になるので smooth へ落とす。
    #
    # presets は範囲選択中に一発で選べる矩形。一覧が画面に出て、クリックか Ctrl+数字で
    #   選べる。書ける値は
    #     label  … 一覧に出す見出し
    #     width / height … 大きさ(論理px)
    #     size: "target"  … 大きさをミラー先のモニタと同じにする(＝等倍。滲まない)
    #     x / y  … 始点。省略するとその画面の中央。既定では「今カーソルのあるモニタの
    #              左上」からの相対で、screen に QScreen.name() を書けばそのモニタに固定
    #              できる。相対なのは、(0,100) のような値が「作業しているモニタの
    #              タスクバーやアドレスバーを外した位置」の意味で書かれるため。
    #
    # レーザーとスポットライトの色や大きさはここには無い。ミラー先へ描くときも
    # presenter_overlay セクションの値をそのまま使う(同じ道具の同じ光点なので)。
    "screen_mirror": {
        "fps": 30,
        "target_screen_name": "",
        "aspect": "16:9",
        "scaling": "auto",
        # 先頭が「範囲を選ばずに開始したとき」の既定になる。画面の左上に寄せ、縦だけ
        # タイトルバーのぶん下げてある。ブラウザやアプリの枠を外して中身から映すため。
        "presets": [
            {"label": "FHD（左上）", "x": 0, "y": "titlebar", "width": 1920, "height": 1080},
            {"label": "等倍（ミラー先と同じ）", "size": "target"},
            {"label": "上を100空ける", "x": 0, "y": 100, "width": 1600, "height": 900},
            {"label": "HD", "width": 1280, "height": 720},
        ],
        # 名前を付けて保存したミラー設定({name, x, y, width, height, target_screen}
        # の並び)。トレイメニューの「現在の設定を保存」で増え、「保存した設定」から
        # 呼び出す。座標は仮想デスクトップの論理座標。
        "scenes": [],
        "cursor_size": 34,
        "cursor_color": "#ffffff",
        "cursor_outline": "#101010",
        "click_ripple": True,
        "click_ripple_ms": 420,
        "click_ripple_radius": 62,
        "click_ripple_color": "#ffd400",
        "source_frame": True,
        "source_frame_color": "#00c8ff",
        "source_frame_width": 3,
        "source_frame_opacity": 0.55,
        "freeze_frame_color": "#ff8c00",
        "freeze_frame_opacity": 0.9,
        "blank_frame_color": "#a855f7",
        "blank_frame_opacity": 0.9,
        "toolbar": True,
        "notes": True,
        "notes_width": 380,
        "notes_font_size": 11,
        "notes_file": "",
        # カンペを手で動かした先([x, y, width, height]、論理座標)。空なら自動配置。
        # 撮影範囲やミラー先に掛かるようになったら、その回は自動配置へ落ちる。
        "notes_rect": [],
    },
    # フォルダブックマーク。bookmarks は {"name": 表示名, "path": フォルダパス} の配列で、
    # アプリからの登録で増える(削除・並べ替えは settings.json を直接編集する想定)。
    # path に http(s) の URL を書くと Web ページのブックマークになり、既定のブラウザで
    # 開く。Edge / Chrome のお気に入りはピッカーの「ブラウザのお気に入りを取り込む」から
    # 一括で取り込める。
    # target は移動先の決め方: auto(呼んだ時の前面がエクスプローラならそこ、でなければ
    # あふｗ) / afxw(常にあふｗ) / explorer(常にエクスプローラ)。
    "launcher": {
        "target": "auto",
        "afxw_path": r"C:\soft\afxw\AFXW.EXE",
        "bookmarks": [],
    },
    # コマンドパレットの横断検索。web_searches は {name, url} の配列で、url に
    # {query} を含む。パレットに文字を打つと「(名前) で『…』を検索」の行が
    # 接頭辞なしで出て、選ぶとブラウザで開く。社内サイトも同じ形で足せる
    # (SharePoint 単体の例: https://<テナント>.sharepoint.com/search/Pages/results.aspx?k={query})。
    # 既定の Microsoft 365 は SharePoint・OneDrive・Teams・OneNote を横断する
    # 検索。社内環境での動作は未検証(テナント側の設定で結果は変わる)。
    "command_palette": {
        "web_searches": [
            {"name": "Microsoft 365", "url": "https://www.office.com/search?q={query}"},
            {"name": "Box", "url": "https://app.box.com/search?query={query}"},
        ],
    },
    # 統合ピッカーのスタメン管理。pinned_features は `*` で広げて実行した機能を
    # 通常表示へ昇格させたもの(縦ランチャの項目キー)。declined は昇格を断った
    # 項目("feature:<キー>" / "app:<パス>")で、二度聞かないために覚える。
    # どちらもピッカーが自分で書き足す値なので、手で編集する必要はない。
    "unified_picker": {
        "pinned_features": [],
        "declined": [],
    },
    # 定型文。recent は最近コピーしたテンプレート名(新しいものが先頭・上限20件)で、
    # ピッカーの並び順に使う。アプリが自分で書き足す値なので手で編集する必要はない。
    "snippets": {
        "recent": [],
    },
    # クリップボード履歴・FIFO 貼り付け(clipboard_history.py ほか)。
    #   enabled … 履歴の取り込み(コピーの監視)。false なら履歴は空のまま
    #   limit … 履歴の件数(固定したものは数えない・押し出さない)。既定 200
    #   max_text_kb / max_image_mb / max_total_image_mb … テキスト1件・画像1件・画像の合計の上限
    #   autosave … 既定 false(メモリのみ)。true なら履歴の窓のチェックと同じで、テキストだけを
    #     %LOCALAPPDATA%\traytools\ に保存して起動時に復元する。窓のチェックを入れると書き込まれる
    #   paste_on_pick … 「取り出しと同時に貼り付け」。窓のチェックと同じ(窓で変えると書き戻される)
    #   fifo_auto_finish … FIFO で全部貼り終えたら自動で終える。false なら残して Ctrl+V は通常に戻る
    #   theme … auto(OS に従う)/ dark / light
    "clipboard_history": {
        "enabled": True,
        "limit": 200,
        "max_text_kb": 1024,
        "max_image_mb": 8,
        "max_total_image_mb": 64,
        "autosave": False,
        "paste_on_pick": True,
        "fifo_auto_finish": True,
        "theme": "auto",
    },
    # 各ディスプレイのタスクバーに置く、通知領域の代わりの小さなウィジェット。
    # Windowsは通知領域をプライマリのタスクバーにしか出さないため、正面のモニタを
    # セカンダリにしている構成では、トレイを触るたびに視線と手が別の画面へ行ってしまう。
    # 既定は無効。タスクバーが1つしか無いPC(そのまま設定を持ち回るノート等)で勝手に出さない。
    #
    # all_displays が True ならプライマリを含む全ディスプレイに1つずつ出す。False なら
    # セカンダリだけ。置き先はタスクバーの数ではなく画面の数で決めるので、Windowsの
    # 「タスクバーをすべてのディスプレイに表示する」がオフの環境でも全画面に出る
    # (その画面ではタスクバーがあるはずの位置＝画面下端を基準にする)。
    #
    # 位置はタスクバーの時計を UI オートメーションで読んで、その中心に重ねる(taskbar_clock.py)。
    # 時計を読めない画面・時計が全画面アプリなどに覆われているときは出さない(代わりの位置は
    # 使わない)。clock_offsets は、重ねた位置からのずれをディスプレイごとに持つ辞書。キーは
    # モニタの型番(＋シリアル)から作る名札、値は {"dx": 右へのずれ, "dy": 下へのずれ}(px)。
    # Ctrl+左ドラッグで動かしたウィジェットの分だけがここへ書かれる(他の画面は動かない)。
    # 書かれていない画面はずれ 0(時計の真上)になるので、別のPCへこのファイルを持って行っても
    # 壊れない。positions は以前の方式(タスクバーの端からの余白)の名残で、もう読まない。
    #
    # background_color が None なら、表示する直前にその位置の画面を撮って最頻色を使う
    # (タスクバーの透明効果で壁紙が透けるため、決め打ちの色では浮く)。
    # clock_format_* は strftime の書式。先頭ゼロを落とすのは Windows では %#H(%-H はLinux系)。
    #
    # launcher_* は、ウィジェットにマウスを乗せている間だけ真上に出る縦一列のランチャ
    # (taskbar_launcher.py)。本体は時計に化ける都合で幅が59px前後しかなく、Rapture と
    # 音声の2つで埋まる。それ以外の機能へ通知領域まで戻らずに届くようにするためのもの。
    # launcher_items は上から下へ並ぶ順で、書ける名前は
    # palette(コマンドパレット) / capture(キャプチャ) / audio(音声出力切替) / ruler(画面定規) /
    # color_picker(カラーピッカー) / bg_remove(背景を透過) / snippets(定型文) /
    # bookmarks(フォルダブックマーク) / filer(あっふ) / presenter(発表者ツール) /
    # web_presenter(サイトを取り込んで開く) / laser(レーザーポインタ) /
    # spotlight(スポットライト) / blackout(黒画面) / whiteout(白画面) /
    # screen_mirror(画面ミラー) / calendar(カレンダー) /
    # calculator(電卓) / cursor(カーソルを探す)。
    # 減らしても増やしても順を入れ替えてもよい。付け外しはパネルの右クリック
    # メニューから、順番の入れ替えは同じメニューの「並べ替え…」からもできる。
    # GUI で付け外し・並べ替えをすると、launcher_items は表示・非表示を通した
    # 並び全体になり、隠している項目は launcher_hidden に入る(位置は並びの中に
    # 残るので、付け直すと元の場所へ戻る)。[] にするか
    # launcher_enabled を False に
    # すると、マウスを乗せても従来どおり本体だけになる。
    # launcher_close_delay_ms は、カーソルが離れてから畳むまでの猶予。本体からパネルへ
    # 移る途中には必ず「どちらにも乗っていない」瞬間があるので、0にすると項目へ届く前に
    # 閉じる。
    # launcher_defaults_applied は既定には無いキーで、setup.py と起動時の自動同期
    # (settings.sync_settings_file)が読み書きする記録(前回そろえた時点の
    # launcher_items の既定)。既定に増えた項目を既存リストへ足すときに、自分で消した
    # 項目を復活させないためのもの。
    "taskbar_widget": {
        "enabled": False,
        "all_displays": True,
        "positions": {},
        "clock_offsets": {},
        "width": None,
        "height": 31,
        "background_color": None,
        "text_color": None,
        "clock_format_top": "%m/%d(%a)",
        "clock_format_bottom": "%H:%M:%S",
        "launcher_enabled": True,
        "launcher_items": [
            "palette",
            "capture",
            "audio",
            "ruler",
            "color_picker",
            "snippets",
            "bookmarks",
            "presenter",
            "calendar",
            "calculator",
            "cursor",
        ],
        "launcher_item_size": 36,
        "launcher_close_delay_ms": 300,
    },
    # 背景を透過(bg_remove.py)。窓の中で変えた値がここへ書き戻され、次に開いたときの
    # 初期値になる(アプリが自分で書く値なので、手で編集する必要はない)。
    #   edge_feather … 境界のぼかし。許容量からさらにこの色差(ΔE、0〜60)までを半透明にする。
    #     既定 2。AI の図解の薄いボックス(背景との差 ΔE 5〜15)を溶かさないよう小さくしてある
    #   follow_gradient … 背景のムラ(ビネット・グラデーション)に追従する
    #   decontaminate … 半透明の縁から背景色の混ざりを除く(白背景の縁が光るのを防ぐ)
    #   trim … 透明になった余白を切り詰める
    #   split_icons … アイコンに分ける(Office へ1つずつ別の図として貼る・連番で保存する)
    #   split_merge_px … この距離(px)より近い部品は1つのアイコンにまとめる
    #   model … 「AIで抜く」のモデル(isnet-general-use / birefnet-general)
    #   preview_bg … 結果の下に敷く背景(checker / white / black / green)
    # 許容量は覚えない。開くたびに外周の背景のムラから測った「自動」の値で始める(画像ごとに
    # ムラの大きさが違い、前の画像の値を持ち越すと薄いボックスごと抜けるため)。以前の
    # tolerance / feather のキーが残っていたら、窓を閉じたときにアプリが消す。
    # 「画像の内側にある背景色に近い色」(残す／抜く)と、Ctrl+クリックの残す点・残す色も
    # 覚えない。「抜く」のまま次の画像を開くと被写体の内側の白まで抜け、気付かずに載せる
    # 事故が起きるため、毎回既定(残す)に戻す。
    # このほか window_size(窓の大きさ)と last_dir(保存先フォルダ)もアプリが書き足す。
    "bg_remove": {
        "edge_feather": 2,
        "follow_gradient": True,
        "decontaminate": True,
        "trim": False,
        "split_icons": False,
        "split_merge_px": 12,
        "model": "isnet-general-use",
        "preview_bg": "checker",
    },
    # Teams の一人会議を立ち上げる(teams_meeting.py)。「今すぐ会議 → 会議名 → 開始 →
    # 参加 → 文字起こしの開始」を UIA だけで進める(キー送信・マウスは使わない)。
    #   title_format … 会議名。{date:書式} / {time} / {datetime} は定型文と同じ書き方、
    #     {topic} は開始時に入力欄で聞く(空でもよく、残った空白は詰める)。{topic} を
    #     書かなければ聞かない。日時を入れるのは名前をユニークにして、Copilot に
    #     「『一人会議 10/08 14:30 ○○』の内容をまとめて」と名前で頼めるようにするため
    #   camera / mic … 参加前の画面で揃える状態。"on" / "off" / "keep"(触らない)。
    #     状態はボタン名から読む(「カメラをオンにします」なら今オフ)
    #   steps … 手順の上書き・追加。[{"key": "transcript", ...}, ...] の形で、既定の
    #     手順と同じ key なら書いた項目だけ差し替わる。新しい key は "after" / "before"
    #     で位置を決めて足せる。"disabled": true で飛ばせる。業務PCでコードを直さずに
    #     ボタン名の違いを吸収するための口(tools/uia_probe.py --teams が断片を出す)
    #   app … 窓の探し方(process_name / window_class / launch)の上書き
    #   poll_seconds … 要素を探し直す間隔(秒)
    "teams_meeting": {
        "title_format": "一人会議 {date:%m/%d %H:%M} {topic}",
        "camera": "off",
        "mic": "on",
        "steps": [],
    },
    # 簡易2画面ファイラ(filer.py)。あふｗを入れられない PC で、あふｗと同じキーで
    # ファイルを扱うためのもの。窓は別プロセス。
    #   editor … E / V / Shift+Enter で開くエディタ(1ファイルずつ起こす)
    #   shell … F9 で開くシェル(既定 powershell.exe。pwsh.exe なども可)
    #   list_timeout_seconds … フォルダの読み取りを見切るまでの秒数。UNC や切断された
    #     ネットワークドライブで窓が固まらないように、これを過ぎたら元のフォルダに留まる
    #   archive_timeout_seconds … 書庫(.zip/.7z)の中の一覧を見切るまでの秒数。大きな書庫や
    #     ネットワーク上の書庫は目録の読み取りに時間がかかるので、ふつうのフォルダより長い
    #   time_tolerance_sec … W(同名ファイル比較マーク)で時刻を「同じ」とみなす誤差(秒)。
    #     FAT は2秒刻み、ネットワーク越しでもずれるため
    #   box_host … C→P の Box 共有用テキストの URL に使うホスト。会社の Box のように独自の URL
    #     (例 "会社名.app.box.com")だとサインインを求められず開けるので、そちらに替える。
    #     既定は app.box.com。/folder/<ID> 以降は同じ
    #   keys … キー割り当ての上書き。あふｗの AFXW.KEY と同じ4桁(前1桁が SHIFT=1/CTRL=2/
    #     ALT=4 の和、後3桁が仮想キーコード)をキーに、コマンド名を値に書く。空文字で外せる。
    #     コマンド名は filer_core.DEFAULT_KEYMAP を参照
    #   colors … 色の上書き(名前は filer.DEFAULT_COLORS)。書いた色だけ差し替わる
    #   font_families … 一覧の字(既定は MS Gothic)
    #   viewer_extensions … Enter で簡易テキストビュアに回す拡張子(点なし。ここに無いものは
    #     従来どおり関連付けで開く。Ctrl+Enter は常に関連付け)
    #   default_apps … 拡張子ごとの既定アプリ。{"pdf": "C:\\...\\SumatraPDF.exe"} のような
    #     {拡張子: コマンド文字列} で、Enter の通常開き・Ctrl+Enter のどちらでも関連付けの
    #     代わりにそのアプリで開く(ファイルのパスが最後の引数に付く)。画像・テキスト
    #     ビュアなど内部で開く種類には効かない。書かなければ無し
    #   winmerge … Alt+W で使う WinMergeU.exe。空ならレジストリの App Paths と
    #     Program Files / LOCALAPPDATA の既定の場所を探す
    #   ext_colors … 拡張子別表示色。[{"color": "#RRGGBB", "exts": ["zip", "7z"]}, ...] の並びで、
    #     上の行が勝つ。色が付くのは一覧の拡張子の列だけ。書かれていなければ
    #     filer_core.DEFAULT_EXT_COLORS(あふｗの設定から拾った色)。Z の設定ダイアログで
    #     変えるとここが書き換わる
    #   row_color_rules … 行の色分けルール。[{"color": "#RRGGBB", 条件...}, ...] の並びで、
    #     条件(名前のパターン name / exts / min_size・max_size / newer_days・older_days /
    #     attrs "hsr" / folder true|false)が全部成り立つ行に、その色を行全体(名前・
    #     大きさ・日時の列)へ付ける。上の行が勝つ。書かなければ無し。ダイアログは無い
    #   web_link_bases … Web リンク(C→W)。[{"name": 名前, "root": ローカルの同期
    #     フォルダ, "url_base": 対応する Web の場所}, ...] の並びで、root の中にある
    #     ファイルの URL を url_base + 相対パスで組み立ててコピーする(SharePoint /
    #     OneDrive 等)。対象が全部いずれかの root の中のときだけ C メニューに出る。
    #     書かなければ無し
    #   sftp … SFTP 接続先(Alt+S)。{"winscp_path": "WinSCP.exe",
    #     "sites": [{"name": 名前, "target": WinSCP のセッション名か sftp:// の URL}]}
    #     の形で、選ぶと WinSCP で開く(あっふ自体は SFTP を持たない)。書かなければ無し
    #   show_fkey_bar … 窓の下にファンクションキーの段(F1〜F12。押せる)を出すか
    #   fkey_labels … その段の表示名だけの上書き。{"F7": "右クリ", "Shift+F10": "再読込"}
    #     (あふｗの4桁 "0118" でも書ける)。割り当てそのものは keys で変える
    #   tools … Ctrl+Enter の拡張子ごとのメニュー(filer_menus/)で {tool:名前} と書いたツールの
    #     この PC での場所。{"名前": "コマンド 引数"} か {"名前": {"command": [exe, 引数…],
    #     "cwd": 作業フォルダ}}。無い名前は App Paths と PATH から探し、見つからなければ
    #     その項目はメニューに出ない。「ツールを追加」でここに名前付きで書き足される
    # このほか geometry / maximized / left_path / right_path / active / recent /
    # left_sort / right_sort / compare_include_dirs / split_ratio(左右の境界) /
    # log_lines(メッセージ窓の行数) / left_font_size・right_font_size(左右それぞれの一覧の
    # 字の大きさ。Shift/Ctrl+↑↓ でアクティブ窓だけ変わる。無ければ以前の共通の font_size) /
    # show_hidden・show_system(Shift+Z の隠し/システムファイルの表示。無ければ表示する) /
    # viewer_geometry(ビュアの窓の位置と大きさ。ビュアを閉じたときに書く)
    # はアプリが閉じるときなどに書き足す。left_path / right_path は書庫の中のパスのことも
    # ある(次回もその書庫の中が開く)。
    # よく行くフォルダ(Shift+H)の記録と一括改名(Shift+R)の履歴は settings.json ではなく
    # リポジトリの外(%LOCALAPPDATA%\traytools)に置く(公開リポジトリに入れないため)。
    "filer": {
        "editor": "notepad.exe",
        "shell": "powershell.exe",
        "list_timeout_seconds": 5,
        "archive_timeout_seconds": 30,
        "time_tolerance_sec": 2,
        "keys": {},
        "colors": {},
        "viewer_extensions": [
            "log", "txt", "csv", "tsv", "md", "json", "xml", "ini", "cfg", "conf", "yaml",
            "yml", "py", "ps1", "bat", "cmd", "sql", "html", "htm", "css", "js", "ts", "c",
            "h", "cpp", "java", "sh",
            "ino", "pm", "pl", "pod", "hpp", "hh", "cc", "cxx", "hxx", "inl",
            "cs", "go", "rs", "rb", "php", "lua", "kt", "swift", "vb", "vbs",
            "mjs", "cjs", "jsx", "tsx", "vue", "scss", "less", "toml", "jsonl", "ndjson",
            "properties", "gradle", "cmake", "mk", "make", "rst", "tex", "bib", "diff", "patch",
            "inf", "reg", "url", "srt", "vtt", "ass", "ssa", "lrc", "d", "map",
            "md5", "sha1", "sha256", "lst", "gcode", "scad", "asm", "s", "ld", "env",
            "gitignore",
        ],
        "box_host": "app.box.com",
        "winmerge": "",
        "show_fkey_bar": True,
        "fkey_labels": {},
        "tools": {},
    },
    # テキストエディタ(editor/。秀丸の代替として作った内蔵エディタ)。
    #   keymap   … キー割り当ての上書き(命令名 → QKeySequence の文字列)。
    #              既定は editor/keymap.py の DEFAULT_KEYMAP
    #   geometry … 窓の位置と大きさ [x, y, w, h]。エディタを閉じたときに書く
    #   font_family / font_size … 編集エリアの字。Ctrl+ホイールで大きさを
    #              変えると font_size がここへ書き戻される
    #   show_line_numbers / show_outline_pane … 行番号と左ペイン(アウト
    #              ライン)の表示。窓で切り替えるとここへ書き戻される
    #   outline_pattern / highlight_pattern … アウトラインとみなす行・
    #              強調表示する行の正規表現。空なら editor/outline.py の
    #              既定を使う。窓の設定ダイアログで変えると書き戻される
    #   pattern_applying … 正規表現の「適用中」の印。適用の前に True、
    #              正常に適用できたら False に戻る。True のまま残って
    #              いたら前回は適用の途中で固まった疑いがあるので、
    #              起動時に保存済みの式を使わず既定に戻す(起動時の保険)
    "editor": {
        "keymap": {},
        "font_family": "MS Gothic",
        "font_size": 10,
        "show_line_numbers": True,
        "show_outline_pane": True,
        "outline_pattern": "",
        "highlight_pattern": "",
        "pattern_applying": False,
        # False にすると、別プロセスの Python を起こす機能(Python マクロ・正規表現の
        # 検索と置換・見出しの式の変更)を使えなくする。会社の PC の監視で警告が出る場合に使う
        "allow_child_python": True,
    },
    # 写真のスライドショー(slideshow.py。全画面のフォトフレーム)。トレイの
    # 「🖼 スライドショー」から開始・設定する。窓は常駐とは別のプロセス。
    #   folders          … [{"path": フォルダ, "recursive": サブフォルダも含めるか}] の並び。
    #                      複数あるときは、まずフォルダを等確率で選び、その中から一巡する
    #                      まで同じ写真を出さずに選ぶ(大きいフォルダに小さいのが埋もれない)
    #   interval_seconds … 1枚を出しておく秒数(フェードの始まりから次のフェードの始まりまで)
    #   fade_seconds     … クロスフェードの秒数(0 で切り替えのみ)
    #   ken_burns        … ゆっくりズーム(1.00→1.08 の拡大・平行移動。向きはランダム)
    #   monitor          … 表示するモニタの QScreen.name()。空・見つからなければ主モニタ
    #   fps              … 動かしている間の描画の頻度。重ければ 30 に下げる
    "slideshow": {
        "folders": [],
        "interval_seconds": 10,
        "fade_seconds": 1.5,
        "ken_burns": True,
        "monitor": "",
        "fps": 60,
    },
    # フォルダ監視移動(folder_watch.py)。特定フォルダを定期的に見て、入ってきた
    # ファイルを別のフォルダへ移動する。トレイの「📥 フォルダ監視移動」から使う。
    #   rules … [{"source": 元フォルダ, "dest": 先フォルダ,
    #             "interval_seconds": 動作間隔(秒。最小5),
    #             "exclude_extensions": 除外する拡張子(点なし・小文字),
    #             "exclude_patterns": 除外する名前パターン(ワイルドカード),
    #             "enabled": 有効か}] の並び。ダイアログから編集するのが本線で、
    #             手で書いてもよい(壊れた値は folder_watch.normalize_* が既定へ落とす)
    #   exclude_extensions の初期値(crdownload 等)はダウンロード中のファイルを
    #     対象外にするためのもの。ルールにキーが無いときだけ folder_watch 側が
    #     補うので、空リストにすれば「拡張子では除外しない」になる。
    # このほか、サイズと更新時刻が前回のチェックから変わっていないファイルだけを
    # 移動する(書き込み途中のファイルを掴まないための安定判定。folder_watch.py 冒頭)。
    "folder_watch": {
        "rules": [],
    },
    # スクリプト実行パネル(script_runner.py)。ダウンロードフォルダに届いた
    # .py / .ps1 を自動でチェック(読むだけ)し、F5 で実行して結果を
    # クリップボードへ入れる別プロセスの窓。仕様は collab-workspace の
    # docs/work-tools/script-runner-spec.md。
    #   watch_folder    … 見張るフォルダ。空ならダウンロードフォルダ
    #   recent_hours    … 開いた時点で並べる「直近」の幅(時間)
    #   max_items       … 一覧の上限
    #   python          … 実行に使う Python(パスか PATH 上の名前。"py" も可)
    #   timeout_seconds … 実行の時間切れ
    #   head_lines / tail_lines / max_chars … クリップボード文の切り詰め
    #   window_geometry … [x, y, w, h]。窓が覚える
    #   always_on_top   … 前面に固定。窓のチェックで切り替える
    #   hide_no_id      … ID が無いファイルを表示しない。窓のチェックで切り替える
    "script_runner": {
        "watch_folder": "",
        "recent_hours": 24,
        "max_items": 20,
        "python": "python",
        "timeout_seconds": 120,
        "head_lines": 200,
        "tail_lines": 50,
        "max_chars": 20000,
        "window_geometry": None,
        "always_on_top": False,
        "hide_no_id": True,
    },
    # 壁打ち文字起こし(kabeuchi_stt/・kabeuchi_launch.py)。画面アイコンの
    # 「🎙 壁打ち文字起こし…」から別プロセスで開く。録音と認識は常駐の外で動く。
    #   python  … 使う Python(pythonw.exe のパス。空なら %USERPROFILE%\.venvs\kabeuchi-stt の
    #             pythonw.exe、無ければ tray-tools の venv に faster_whisper があるときだけそれ)。
    #             職場PCなどで別の場所に入れたときに指定する
    #   hotkey  … 窓を開くホットキー。既定は割り当てなし(空)。割り当てるなら、Claude アプリなど
    #             常用アプリのショートカットと重ならない組み合わせを選ぶこと。
    #             壁打ち文字起こし自身の録音ホットキーは kabeuchi_stt\settings.json 側
    #   ptt_script … 「押している間だけ音声入力」の ptt.py の場所。空なら同梱の kabeuchi_stt\ptt.py。
    #             そのファイルが無い PC では、メニューに出さない
    "kabeuchi": {
        "python": "",
        "hotkey": "",
        "ptt_script": "",
    },
    # 窓の配置(window_layout.py)。画面アイコンの「🪟 窓の配置」から使う。
    #   presets … [{name, items: [{exe, title, rect: [l, t, r, b], zoomed}]}]
    #             選んだ窓の位置と大きさを名前付きで覚えたもの。適用は手動だけ
    #             (モニタ構成の検知・自動適用はしない)。座標は物理ピクセルで、
    #             PC ごとにモニタ構成が違うので共有せず PC ごとに持つ。
    "window_layout": {
        "presets": [],
    },
    # Copilot 状態監視(copilot_watchdog.py / copilot_status_process.py)。
    # 監視そのものに入切は無い(バーか進捗パネルのどちらかが出る間だけ子が動く)。
    #   bar     … Copilot の窓に出す状態監視バーを出すか。トレイの
    #             「🏷 状態監視バーを表示」と連動する。false でも監視は続き、
    #             状態は右下の進捗パネル(Claude と相乗り)に出る。
    #   enabled … 旧仕様の名残り。もう書かない。bar が無い PC では初期値として
    #             だけ読む(OFF にしていた PC で勝手にバーが出ないように)。
    #
    # 【bar / enabled の既定値をここに置かない理由】
    # load_settings はこの既定値と深くマージする。ここに bar の既定値を置くと
    # 読み込んだ設定には bar が必ず入ることになり、「bar が無い PC では
    # enabled を初期値にする」という引き継ぎが原理的に働かなくなる(実際に
    # 働いていなかった)。バーを出すかの既定(bar → enabled → True)は
    # copilot_watchdog.bar_enabled_from_section が、settings.json を直接
    # 読んだ生の節に対して決める。ここは空の節だけ置く。
    "copilot_status": {},
    # 空文字にすると、そのホットキーは登録されない(無効化できる)。
    "hotkeys": {
        "audio_toggle": "ctrl+alt+h",
        "capture_now": "ctrl+alt+r",
        "capture_sequence": "ctrl+alt+s",
        "mic_mute": "ctrl+alt+m",
        "color_picker": "ctrl+alt+c",
        "always_on_top": "ctrl+alt+t",
        "snippet_picker": "ctrl+alt+v",
        # クリップボード履歴の小窓(V の隣の X)と FIFO 貼り付けのオン/オフ。FIFO は
        # ctrl+alt+f(画面ミラーの一時停止)に「Shift を足した」形。keyboard は押している
        # キーの集合が完全一致したときだけ発火するので、Shift の有無で別物として扱われ、
        # 衝突しない。FIFO の巻き戻し・1つ飛ばす・空にするは既定では未割り当て(メニューと
        # 窓のボタンから呼べる。使うなら settings.json の hotkeys に組み合わせを書く)。
        "clipboard_history": "ctrl+alt+x",
        "clipboard_fifo": "ctrl+alt+shift+f",
        "clipboard_fifo_rewind": "",
        "clipboard_fifo_skip": "",
        "clipboard_fifo_reset": "",
        # あふｗ側でも同じ機能を J に割り当てているので、単独で呼ぶときも同じ指に置く。
        # 統合ピッカー(J ピッカー/パレット/ランチャを寄せた窓)はこのキー1つで開く。
        "launcher": "win+j",
        # カーソルファインダー(カーソルの位置に波紋を出す)。既定は未割り当て。
        "cursor_finder": "",
        # 画面に重ねるプレゼン支援(presenter_overlay.py)。レーザーとスポットライトは
        # マウスを透過する＝自分ではキーもマウスも受け取れないので、ここが唯一の
        # 「畳む手段」になる(トレイメニューからも切れるが、発表中に通知領域まで
        # 手を伸ばすことは考えにくい)。空文字にするとその機能が閉じられなくなるため、
        # 消すならメニューだけで足りるか考えてから。
        # 文字は l=laser / o=spOtlight / b=black / w=white。既に使っている
        # h,r,s,m,c,t,v と win+j のどれとも重ならない組み合わせを選んである。
        "presenter_laser": "ctrl+alt+l",
        "presenter_spotlight": "ctrl+alt+o",
        "presenter_blackout": "ctrl+alt+b",
        "presenter_whiteout": "ctrl+alt+w",
        # 画面ミラー(screen_mirror.py)の開始と「範囲の選び直し」。押すと範囲選択が
        # 出て、選ぶとミラーが始まる。ミラー中に押すと、映したまま範囲だけを選び直す
        # (発表の途中で映す場所を変えたいときに、いったん共有が途切れないように)。
        # p は presentation の p。
        #
        # このキーでは終われないので、終了は screen_mirror_stop に持たせてある
        # (トレイメニューの「⏹ 終了」と手元のツールバーの ✕ でも終われる)。
        # q は quit の q、f は freeze の f。どちらも既に使っている
        # h,r,s,m,c,t,v,l,o,b,w,p と win+j のどれとも重ならない。
        #
        # ミラー中のレーザーとスポットライトに別のキーは要らない。上の
        # presenter_laser / presenter_spotlight がそのままミラー先の光点になる
        # (手元に重ねてしまうと、それが撮られて向こうへ二重に映る)。
        "screen_mirror": "ctrl+alt+p",
        "screen_mirror_stop": "ctrl+alt+q",
        # 静止(一時停止)。押すと今の1枚で止まり、もう一度押すと現在の画面へ戻る。
        # 手元で資料を切り替える間、その様子を見せないためのもの。
        "screen_mirror_freeze": "ctrl+alt+f",
        # 背景を透過(bg_remove.py)。クリップボードの画像を読んでプレビュー窓を開く。
        # e は erase の e。既に使っている h,r,s,m,c,t,v,l,o,b,w,p,q,f と win+j の
        # どれとも重ならない。
        "bg_remove": "ctrl+alt+e",
        # Teams の一人会議を立ち上げる(teams_meeting.py)。n は new の n(毎回新しい
        # 会議を立てるためのキー)。既に使っている h,r,s,m,c,t,v,l,o,b,w,p,q,f,e と
        # win+j のどれとも重ならない。
        "teams_meeting": "ctrl+alt+n",
        # あっふ(filer.py)を開く。既に開いていれば前面へ。既定は割り当てない
        # (開きっぱなしで使う前提なので、起動はトレイメニューで足りる)。以前の
        # ctrl+alt+a は Claude のデスクトップアプリの「アーカイブ」と重なり、チャットを
        # 誤ってアーカイブしてしまったので外した。割り当てるなら他のアプリと重ならない
        # 組み合わせを選ぶこと(グローバルなホットキーは前面のアプリより先に奪う)。
        "filer": "",
    },
}

# settings.py 自身の置き場所を基準にする。cwd に依存させない。
SETTINGS_PATH = Path(__file__).resolve().parent / "settings.json"


class SettingsError(RuntimeError):
    """設定ファイルが壊れていて保存できない、ロックが取れない等のときに上げる。"""


# 壊れていて退避したファイルの置き場所(解決済みパス文字列 -> 退避先パス)。
# このプロセスで壊れたと分かったファイルには、以後 save_settings /
# update_settings で書き込まない(既定値の丸ごと書きで消さないため)。
_broken_files: dict = {}


def settings_load_error(path=None):
    """path の設定ファイルが壊れて退避済みなら退避先パスを、そうでなければ None を返す。"""
    target_path = Path(path) if path else SETTINGS_PATH
    return _broken_files.get(str(target_path.resolve()))


def _quarantine_broken(target_path: Path, reason: str) -> None:
    """壊れた設定ファイルを settings.json.broken-<日時> へ退避し、記録する。"""
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    quarantine = target_path.with_name(f"{target_path.name}.broken-{stamp}")
    counter = 2
    while quarantine.exists():
        quarantine = target_path.with_name(
            f"{target_path.name}.broken-{stamp}-{counter}"
        )
        counter += 1
    try:
        os.replace(target_path, quarantine)
    except OSError:
        quarantine = target_path  # 退避できなければ元の場所のまま記録だけする
    _broken_files[str(target_path.resolve())] = quarantine
    print(
        f"settings: {target_path} が壊れているため {quarantine} へ退避し、"
        f"既定値で動作を続けます。保存は止めています({reason})",
        file=sys.stderr,
    )


def _write_json_atomic(target_path: Path, data: dict) -> None:
    """JSON を一時ファイルに書いてから os.replace で差し替える。

    書きかけでプロセスが落ちても、元のファイルは壊れない。差し替え前に
    直前の内容を settings.json.bak(1世代)へ残す。
    """
    target_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = target_path.with_name(f"{target_path.name}.tmp-{os.getpid()}")
    with open(tmp, "w", encoding="utf-8", newline="") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write("\n")  # setup.py の _save_settings と末尾改行を揃える
        f.flush()
        os.fsync(f.fileno())
    if target_path.exists():
        bak = target_path.with_name(f"{target_path.name}.bak")
        bak_tmp = target_path.with_name(f"{target_path.name}.bak.tmp-{os.getpid()}")
        shutil.copyfile(target_path, bak_tmp)
        os.replace(bak_tmp, bak)
    os.replace(tmp, target_path)


def _deep_merge(base: dict, override: dict) -> dict:
    """base(デフォルト)にoverride(読み込んだ値)を再帰的に重ねる。
    セクションごと上書きすると未指定キーが消えてしまうため、辞書同士は再帰的にマージする。"""
    merged = dict(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _deep_merge(merged[key], value)
        else:
            merged[key] = value
    return merged


def load_settings(path=None) -> dict:
    """settings.json を読み込む。存在しない場合は既定値で作り、壊れている場合は
    ファイルを退避してからデフォルトにフォールバックする。"""
    target_path = Path(path) if path else SETTINGS_PATH
    merged = json.loads(json.dumps(DEFAULT_SETTINGS))  # ディープコピー

    if target_path.exists():
        try:
            with open(target_path, "r", encoding="utf-8") as f:
                loaded = json.load(f)
            if not isinstance(loaded, dict):
                raise ValueError("中身が辞書ではありません")
            merged = _deep_merge(merged, loaded)
        except (json.JSONDecodeError, OSError, ValueError) as e:
            # 壊れたファイルは退避し、既定値で継続する。新しいファイルは作らない
            # (作ると利用者の設定が既定値に置き換わってしまう)。
            _quarantine_broken(target_path, str(e))
    elif str(target_path.resolve()) not in _broken_files:
        save_settings(merged, target_path)

    return merged


def save_settings(settings_dict: dict, path=None) -> None:
    """settings.json へ書き込む。保存先フォルダが無ければ作成する。

    書き込みは _write_json_atomic(一時ファイル→os.replace、.bak 1世代)。
    そのプロセスで壊れたと分かったファイルには書かない(標準エラーへ出して
    戻る。呼び出し側の多くが Qt スロットの中で例外を投げられないため、
    ここでは例外にしない)。
    """
    target_path = Path(path) if path else SETTINGS_PATH
    if str(target_path.resolve()) in _broken_files:
        print(
            f"settings: {target_path} は壊れて退避済みのため保存を止めています",
            file=sys.stderr,
        )
        return
    _write_json_atomic(target_path, settings_dict)


def update_settings(changes, path=None, lock_timeout: float = 5.0) -> dict:
    """settings.json の該当キーだけを、ロックを取りながら差し替える。

    ファイルの生の辞書(既定値と混ぜる前の姿)に対して changes のキーだけを
    代入して書き戻すので、他のプロセスが書いたキーや、既定値しか無いキーを
    巻き込まない。一緒に変わるキーは1回の呼び出しでまとめて渡すこと。

    changes には辞書の代わりに、生の辞書を受けて書き換える関数も渡せる
    (節の中のキーだけを触る場合)。関数が False を返したら書き込まず、
    読み込んだ辞書のまま返す。

    ロックは settings.json.lock の O_EXCL 作成で取る。60秒以上前のロックは
    残骸として捨てる。書き換えた生の辞書を返す。壊れたファイル・ロックが
    取れない場合は SettingsError を上げる(save_settings と違い、こちらの
    呼び出し側は新しい作法に合わせて例外を受ける前提)。
    """
    target_path = Path(path) if path else SETTINGS_PATH
    if str(target_path.resolve()) in _broken_files:
        raise SettingsError(f"{target_path} は壊れて退避済みのため保存できません")
    target_path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = target_path.with_name(f"{target_path.name}.lock")
    deadline = time.time() + lock_timeout
    fd = None
    while fd is None:
        try:
            fd = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            try:
                if time.time() - lock_path.stat().st_mtime > 60:
                    lock_path.unlink()  # 残骸のロックは捨てて取り直す
                    continue
            except OSError:
                pass
            if time.time() >= deadline:
                raise SettingsError(f"{lock_path} のロックが取れませんでした")
            time.sleep(0.1)
    try:
        os.write(fd, f"{os.getpid()} {time.time():.0f}\n".encode("ascii"))
        raw: dict = {}
        if target_path.exists():
            try:
                with open(target_path, "r", encoding="utf-8") as f:
                    raw = json.load(f)
                if not isinstance(raw, dict):
                    raise ValueError("中身が辞書ではありません")
            except (json.JSONDecodeError, OSError, ValueError) as e:
                _quarantine_broken(target_path, str(e))
                raise SettingsError(
                    f"{target_path} が壊れていたため退避しました: {e}"
                ) from e
        if callable(changes):
            if changes(raw) is False:
                return raw  # 書き換え側が「書かなくてよい」と判断した
        else:
            for key, value in changes.items():
                raw[key] = json.loads(json.dumps(value))  # 呼び出し側の辞書と切り離す
        _write_json_atomic(target_path, raw)
        return raw
    finally:
        os.close(fd)
        try:
            lock_path.unlink()
        except OSError:
            pass


def update_settings_section(section: str, updates: dict, path=None) -> dict:
    """settings.json の1つの節の中だけを、ロックを取りながら差し替える。

    節が無ければ辞書として作り、updates のキーだけを代入する(節の中の
    他のキーはそのまま)。書き換えた生の辞書を返す。
    """

    def apply(raw: dict) -> None:
        current = raw.get(section)
        if not isinstance(current, dict):
            current = raw[section] = {}
        for key, value in updates.items():
            current[key] = json.loads(json.dumps(value))

    return update_settings(apply, path)


def fill_missing(defaults: dict, current: dict, prefix: str = "") -> list:
    """defaults にあって current に無いキーだけを current へ足す。既存の値は触らない。

    バージョンが上がって設定項目が増えても、既存の settings.json には入らないままに
    なる。load_settings の deep merge で既定値は効くので動作はするが、ファイルを開いても
    「今どんな設定があるのか」が分からない。ここで実体を書き足して見えるようにする。

    足したキーの (パス, 値) の一覧を返す(何が増えたのかを画面に出すため)。
    setup.py の設定更新と、起動時の自動同期(sync_settings_file)で共用する。"""
    added = []
    for key, value in defaults.items():
        path = f"{prefix}{key}"
        if key not in current:
            current[key] = json.loads(json.dumps(value))  # 既定値を汚さないよう複製して渡す
            added.append((path, current[key]))
        elif isinstance(value, dict) and isinstance(current[key], dict):
            added.extend(fill_missing(value, current[key], f"{path}."))
    return added


def new_launcher_items(default_items, current_items, applied_items) -> list:
    """縦ランチャへ足すべき項目。既定にあって、前回そろえた時点の既定には無くて、
    今のリストにも無いもの(既定の並び順で返す)。

    applied_items(前回そろえた既定)を挟むのは、利用者が自分で消した項目を「既定に
    ある」というだけで復活させないため。fill_missing はキーの有無しか見ないので、
    既にあるリストの中身を増やす話はここで受ける。"""
    added = []
    for name in default_items:
        if not isinstance(name, str):
            continue
        if name in applied_items or name in current_items or name in added:
            continue
        added.append(name)
    return added


def sync_settings_file(path=None) -> list:
    """settings.json を今の版に追いつかせる(起動時の自動同期)。

    setup.py の設定更新のうち、対話の要らない部分だけを行う: 不足キーを足すことと、
    縦ランチャの新項目を足すこと。値の変更や環境・音声デバイスの確認はしない
    (それらは setup.py の役目のまま)。

    変更があるときだけ、控え(settings.json.bak_YYYYMMDD_HHMMSS、setup.py と同じ
    名前)を取ってから書き込む。足した項目の説明の一覧を返す(呼び出し側が知らせる)。
    ファイルが無いときは何もしない(load_settings が既定で作る)。読めない・書けない
    ときも、途中で予期しない例外が出たときも、例外を投げずに空の一覧を返し、
    起動を止めない(関数全体を try で包んである)。
    """
    target_path = Path(path) if path else SETTINGS_PATH
    try:
        if not target_path.exists():
            return []
        with open(target_path, "r", encoding="utf-8") as f:
            current = json.load(f)
        if not isinstance(current, dict):
            return []

        before = json.dumps(current, ensure_ascii=False, sort_keys=True)
        changes = [p for p, _value in fill_missing(DEFAULT_SETTINGS, current)]

        widget_cfg = current.get("taskbar_widget")
        if isinstance(widget_cfg, dict):
            default_items = DEFAULT_SETTINGS.get("taskbar_widget", {}).get("launcher_items") or []
            current_items = widget_cfg.get("launcher_items")
            if isinstance(current_items, list) and all(
                isinstance(x, str) for x in current_items
            ):
                applied = widget_cfg.get("launcher_defaults_applied")
                if not isinstance(applied, list):
                    applied = []
                for name in new_launcher_items(default_items, current_items, applied):
                    current_items.append(name)
                    changes.append(f"taskbar_widget.launcher_items += {name}")
                # 記録だけの更新では changes に載せない(利用者から見える変化ではない)が、
                # ファイルは書き換わるので、下の比較で書き込みは行われる。
                widget_cfg["launcher_defaults_applied"] = list(default_items)

        if json.dumps(current, ensure_ascii=False, sort_keys=True) == before:
            return changes
        backup = target_path.with_name(
            f"{target_path.name}.bak_{datetime.now():%Y%m%d_%H%M%S}"
        )
        shutil.copy2(target_path, backup)
        save_settings(current, target_path)
        return changes
    except (OSError, ValueError):
        return []
    except Exception:
        # 予期しない例外でも起動は止めない(この関数の約束)。
        return []

def cleanup_old_captures(capture_settings: dict) -> None:
    """history_days > 0 のとき、保存フォルダ内のN日以上前のキャプチャファイルを削除する。
    デフォルト(0)では何もしない=自動削除しない。
    保存形式を変えても古いファイルが取り残されないよう rapture_*.* を対象にする。"""
    history_days = capture_settings.get("history_days", 0)
    if not history_days or history_days <= 0:
        return

    save_folder = Path(capture_settings.get("save_folder", DEFAULT_SETTINGS["capture"]["save_folder"]))
    if not save_folder.exists():
        return

    cutoff = time.time() - (history_days * 86400)

    for file_path in save_folder.glob("rapture_*.*"):
        try:
            if file_path.stat().st_mtime < cutoff:
                file_path.unlink()
        except OSError:
            # 使用中などで削除できないファイルはスキップする
            pass
