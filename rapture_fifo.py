# rapture_fifo.py
# Rapture 連番キャプチャの「FIFO 貼り付け」(本体側の司令塔)。
#
# 撮った連番(付箋が書くマニフェスト。rapture_fifo_core)を、Ctrl+V を押すたびに撮った順に
# 1枚ずつクリップボードへ載せて貼る。クリップボード FIFO(clipboard_capture)と同じ仕組みの
# 部品を使う:
#   clipboard_fifo.FifoPasteHook … FIFO が ON の間だけ **V キーだけ**を止めるフック
#                                   (Ctrl は止めない。Ctrl 入りの suppress は右Ctrlが固まる)
#   clipboard_fifo.send_ctrl_v   … 本物の Ctrl+V の送り直し(SendInput 成功時だけ進める)
#   clipboard_fifo.FifoChip      … フォーカスも入力も奪わない状態表示
# 違うのは貼るものの決め方で、**付箋の表示が正本**(段階B)。付箋は表示を変えるたびに一覧
# (マニフェスト)の fifo.next / sel_seq / order を書き直し、本体は Ctrl+V のたびに一覧を読み直して
# 「付箋が選んだコマ」(sel_seq が新しいとき)か「最後に貼ったコマの並びの次」を貼る
# (RaptureFifoCursor)。貼ったら付箋へ fifo_progress を非同期で知らせ、付箋が表示を次へ進める。
#
# クリップボード FIFO とは同時にオンにならない(V のフックが2本並ぶと順序が不定になる)。
# before_start に「もう一方を止める」処理を渡す。
#
# このモジュールは付箋(別プロセス)の中では使わない。付箋は keyboard を使えない
# (capture_process.py 冒頭)ので、Ctrl+V の横取りは常駐の本体でだけ行う。
import os
import sys
import time

from PySide6.QtCore import QMimeData, QObject, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QGuiApplication, QImage

import clipboard_fifo
import rapture_fifo_core as core
import rapture_fifo_diag
import rapture_fifo_log


_DEFERRED = object()   # _do_paste が「待ち時間の後に続きを実行する」と返す印


class RaptureFifoController(QObject):
    """Rapture FIFO を1つだけ持つ。ScreenFeature が保持する(持たないと GC で消える)。"""

    changed = Signal()
    _own_window_key = Signal()   # フックスレッド→メインスレッド: 付箋/本体が前面のとき Ctrl+V を通した

    def __init__(self, app_settings, notify=None, clipboard=None, send=None, hook=None,
                 mark_own_change=None, send_to_sticky=None, list_pipes=None,
                 before_start=None, manifest_base=None, load_image=None,
                 register_rebind=True, parent=None, clock=None, later=None, log_path=None, diag_win=None,
                 foreground_pid=None, own_pids=None, clip_seq=None):
        super().__init__(parent)
        self._clock = clock or time.monotonic
        self._later = later or QTimer.singleShot   # (ms, 関数)。テストでは差し替える
        self._log_path = log_path
        self._diag_win = diag_win       # 診断の Win32 窓口。None なら本物(テストでは差し替える)
        self._put_serial = 0            # 載せ替えるたびに進める(診断の superseded 判定用)
        self._put_seq = -1              # 載せた直後の GetClipboardSequenceNumber
        self._clip_seq = clip_seq               # 今のクリップボード通し番号を返す関数。None なら本物
        self._foreground_pid = foreground_pid   # 前面窓の pid を返す関数。None なら本物(テストでは差し替える)
        self._own_pids_fn = own_pids            # 付箋の pid 集合を返す関数。None なら待ち受け名から
        self._own_pids = frozenset({os.getpid()})   # 通す窓(本体自身＋付箋)。メインスレッドで更新し、フックは読むだけ
        self._own_timer = None
        self._last_hint = None
        self._gen = 0                  # 止める・位置を動かすたびに進める。古い待ち時間の処理を無効にする
        self._last_sent = None         # 最後に Ctrl+V を送った時刻(最小間隔の起点)
        self._last_sent_wall = None    # 同じ時刻の time.time()(付箋への通知に載せる。最後の確認ダイアログ用)
        self._target = None            # 貼る対象を決めた理由 {"src": sel|local|start, "sel_seq": n}
        self.app_settings = app_settings if app_settings is not None else {}
        self.config = core.load_config(self.app_settings.get("rapture_fifo"))
        self._notify = notify or (lambda title, message: None)
        self._clipboard = clipboard or QGuiApplication.clipboard()
        self._send = send                      # None なら本物の SendInput(テストでは差し替える)
        self._mark_own_change = mark_own_change or (lambda: None)
        self._send_to_sticky = send_to_sticky  # (パイプ名, コマンド, 引数) を付箋へ。None なら capture_process.send
        self._list_pipes = list_pipes          # 生きている付箋の待ち受け名(新しい順)。None なら capture_process
        self._before_start = before_start or (lambda: None)
        self._manifest_base = manifest_base
        self._load_image = load_image or self._default_load_image

        self.active = False
        self.cursor = None
        self.manifest_path = None
        self.manifest = None
        self._stamp = None
        self.chip = None

        self.hook = hook or clipboard_fifo.FifoPasteHook(
            self.can_paste, parent=self, queue_limit=self.config["queue_max"],
            on_event=self._on_hook_event, may_intercept=self._may_intercept)
        self._own_window_key.connect(self._on_own_window_key, Qt.QueuedConnection)
        self.hook.paste_requested.connect(self._on_paste_requested, Qt.QueuedConnection)
        if register_rebind:
            try:
                import hotkeys
                hotkeys.add_rebind_listener(self.hook.on_rebind)
            except Exception as e:  # noqa: BLE001  復旧の登録に失敗しても FIFO は使える
                print(f"[tray-tools] Rapture FIFO フックの復旧を登録できません: {e}", file=sys.stderr)

        app = QGuiApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(self.shutdown)

    # ---------------- 診断ログ ----------------
    def _log(self, kind: str, **fields) -> None:
        """rapture_fifo.log へ1行。設定で止められる。失敗しても貼り付けは止めない。"""
        if not self.config.get("log_enabled", True):
            return
        rapture_fifo_log.write(kind, fields, path=self._log_path)

    def _on_hook_event(self, kind: str, **fields) -> None:
        """フック(キーボードのスレッド)からの知らせ。Ctrl+V の要求・順番待ち・捨てた理由。"""
        self._log("key_" + kind, **fields)
        if kind == "pass_own_window":
            try:
                self._own_window_key.emit()   # 付箋への一言はメインスレッドで出す
            except Exception:  # noqa: BLE001
                pass

    # ---------------- 付箋・本体が前面のときは横取りしない ----------------
    HINT_INTERVAL_S = 3.0
    OWN_PIDS_REFRESH_MS = 5000

    def _may_intercept(self) -> bool:
        """フックスレッドから。前面が本体自身か付箋なら False(通す)。ごく軽く: pid を引くだけ。"""
        try:
            if self._foreground_pid is not None:
                pid = int(self._foreground_pid())
            else:
                pid = rapture_fifo_diag.foreground_pid(self._diag_win)
        except Exception:  # noqa: BLE001
            return True
        return not (pid and pid in self._own_pids)

    def _refresh_own_pids(self) -> None:
        """メインスレッド。付箋の待ち受け名(traytools.rapture.<ms>.<pid>)から pid 集合を作る。
        フックスレッドではパイプ列挙をしない(重い)ので、ここで作っておく。"""
        pids = {os.getpid()}
        try:
            if self._own_pids_fn is not None:
                pids.update(int(p) for p in self._own_pids_fn())
            else:
                import capture_process
                for name in self._pipes():
                    parsed = capture_process._parse_pipe_name(name)
                    if parsed is not None:
                        pids.add(parsed[1])
        except Exception as e:  # noqa: BLE001  列挙に失敗しても前回の集合のまま
            print(f"[tray-tools] Rapture FIFO: 付箋の pid を取れません: {e}", file=sys.stderr)
            return
        self._own_pids = frozenset(pids)

    def _start_own_timer(self) -> None:
        self._refresh_own_pids()
        if self._own_timer is None:
            self._own_timer = QTimer(self)
            self._own_timer.timeout.connect(self._refresh_own_pids)
        self._own_timer.start(self.OWN_PIDS_REFRESH_MS)

    def _stop_own_timer(self) -> None:
        if self._own_timer is not None:
            self._own_timer.stop()

    def _on_own_window_key(self) -> None:
        """付箋が前面で Ctrl+V が押された。貼り先をクリックするよう、付箋へ一言(3秒に1回まで)。"""
        now = self._clock()
        if self._last_hint is not None and now - self._last_hint < self.HINT_INTERVAL_S:
            return
        self._last_hint = now
        if self.active and self.manifest is not None and self.manifest.pipe:
            self._to_sticky("toast", ["Rapture FIFO\n貼り先のアプリをクリックしてから Ctrl+V"])

    def _drop_pending(self, why: str) -> None:
        """順番待ちを捨てる(止める・位置を動かす・終了)。待ち時間の途中の処理も無効にする。"""
        self._gen += 1
        try:
            n = self.hook.clear_pending() if hasattr(self.hook, "clear_pending") else 0
        except Exception:  # noqa: BLE001
            n = 0
        if n:
            self._log("pending_dropped", count=n, why=why)

    # ---------------- フックスレッドから呼ばれる ----------------
    def can_paste(self) -> bool:
        """モード中か。**メモリの状態だけで答える**(ファイルを触らない)。
        モード中は常に握り潰す(付箋が WAITING から選び直した直後でも、本体のメモリの古い状態で素通りさせない)。
        貼るコマが無かったときの扱い(何も貼らない/普通の Ctrl+V の送り直し)は、メインスレッドで
        一覧を読んでから _do_paste が決める。前面が付箋・本体のときの素通りは _may_intercept。"""
        return bool(self.active and self.cursor is not None)

    def _clip_still_ours(self) -> bool:
        """クリップボードが、私たちが最後に載せた直後のまま変わっていないか(フックスレッドから呼ばれる)。"""
        if self._put_seq < 0:
            return False
        return self._now_clip_seq() == self._put_seq

    def _now_clip_seq(self) -> int:
        try:
            return int(self._clip_seq()) if self._clip_seq is not None else rapture_fifo_diag.clip_seq()
        except Exception:  # noqa: BLE001
            return -1

    # ---------------- 読み込み ----------------
    @staticmethod
    def _default_load_image(path):
        image = QImage(str(path))
        return None if image.isNull() else image

    def _reload(self, force: bool = False) -> bool:
        """一覧が書き直されていれば読み直す(更新時刻と大きさが変わったときだけ)。読み直したら True。
        読めない・無いときは今の一覧のまま(付箋が閉じて掃除された後でも貼り続けられる)。
        force=True は常に読む(Ctrl+V のたび。更新時刻と大きさが同じでも中身(sel_seq・next)が変わりうるため)。
        付箋が os.replace で書き換えている最中は一瞬開けないことがあるので、1度だけ少し待って読み直す。"""
        if not self.manifest_path or self.cursor is None:
            return False
        try:
            st = os.stat(self.manifest_path)
        except OSError:
            return False
        stamp = (st.st_mtime_ns, st.st_size)
        if not force and stamp == self._stamp:
            return False
        manifest = core.read_manifest(self.manifest_path)
        if manifest is None:
            time.sleep(0.01)
            manifest = core.read_manifest(self.manifest_path)
            if manifest is None:
                return False
        self._stamp = stamp
        self.manifest = manifest
        self.cursor.update(manifest.frames, manifest.closed, manifest.order, manifest.fifo)
        return True

    # ---------------- 入切 ----------------
    def start(self, manifest_path, start_frame_id=None, explicit=False) -> str:
        """この連番で Rapture FIFO を始める。戻り値は応答の1行("OK ..." / "ERR ...")。

        start_frame_id: 付箋が「いま見ている/指したコマ」。explicit なら必ずそこから、
        そうでなければ設定 start_from が "current" のときだけそこから(既定は先頭から)。"""
        if not core.is_manifest_path(manifest_path, self._manifest_base):
            return "ERR 連番の一覧のパスが不正です"
        manifest = core.read_manifest(manifest_path)
        if manifest is None:
            self._notify("Rapture FIFO", "連番の一覧を読めませんでした")
            return "ERR 連番の一覧を読めません"
        self._before_start()
        if self.active:
            self._send_ended()   # 別の連番へ乗り換えるとき、前の付箋の印を消す
        self.cursor = core.RaptureFifoCursor(manifest.frames, manifest.closed, manifest.order, manifest.fifo)
        self.manifest = manifest
        self.manifest_path = str(manifest_path)
        try:
            st = os.stat(self.manifest_path)
            self._stamp = (st.st_mtime_ns, st.st_size)
        except OSError:
            self._stamp = None
        if manifest.fifo is None and start_frame_id is not None and (explicit or self.config["start_from"] == "current"):
            # 一覧に fifo 節が無い = 古い付箋。昔どおり指定のコマから始める(新しい付箋は fifo.next が正で、id は無視)。
            self.cursor.start_at(start_frame_id)   # 除外済み・無いコマなら先頭のまま
        if not self.hook.installed and not self.hook.install():
            self.active = False
            self._send_ended()   # 付箋が先にモードの表示を出しているので、消してもらう
            self.cursor = None
            self._notify("Rapture FIFO", "Ctrl+V のフックを登録できませんでした")
            return "ERR Ctrl+V のフックを登録できません"
        self.active = True
        self._gen += 1
        self._last_sent = None
        self._put_seq = -1
        self._start_own_timer()
        self._log("start", frames=self.cursor.total, next=self._next_no(), src=self.cursor.source(),
                  sel_seq=self.cursor.sel_known, min_interval_ms=self.config["min_interval_ms"],
                  queue_max=self.config["queue_max"], paste_as=self.config["paste_as"])
        self._ensure_chip()
        self._after_change()
        return "OK Rapture FIFO を始めました"

    def stop(self, notify_sticky: bool = True) -> None:
        """終える(貼る位置は残さない)。先にフックを外す(以後 Ctrl+V には一切触れない)。"""
        was_active = self.active
        self._drop_pending("stop")
        if was_active:
            self._log("stop", pasted=self.cursor.pasted_count if self.cursor else 0,
                      total=self.cursor.total if self.cursor else 0)
        self.hook.uninstall()
        self._release_busy()
        self._stop_own_timer()
        self._put_seq = -1
        self.active = False
        if notify_sticky and was_active:
            self._send_ended()
        self.cursor = None
        self.manifest = None
        self.manifest_path = None
        self._stamp = None
        if self.chip is not None:
            self.chip.hide_chip()
        self.changed.emit()

    def _release_busy(self) -> None:
        """「処理中」(連打を捨てる状態)を必ず解く。残ると最大 BUSY_TIMEOUT(1.5秒)、次の Ctrl+V が捨てられる。"""
        try:
            self.hook.finish()
        except Exception:  # noqa: BLE001
            pass

    def _finish(self) -> None:
        """全部貼り終えた(付箋は閉じている)。「完了」を出して終える。"""
        text = f"Rapture　全部貼付け済（{self.cursor.pasted_count}/{self.cursor.total}）　完了"
        self._log("finish", pasted=self.cursor.pasted_count, total=self.cursor.total)
        self.stop()
        if self.chip is not None:
            self.chip.show_done(text)

    def shutdown(self) -> None:
        """終了時: Ctrl+V のフックを外す。"""
        try:
            self._drop_pending("shutdown")
            self.hook.uninstall()
            self._release_busy()
            self._stop_own_timer()
            self.active = False
        except Exception as e:  # noqa: BLE001
            print(f"[tray-tools] Rapture FIFO の終了処理: {e}", file=sys.stderr)

    # ---------------- 操作(トレイ・付箋のメニューから) ----------------
    def refresh(self) -> None:
        """付箋が一覧を書き直した合図(任意のヒント。正しさは貼る直前の読み直しで担保する)。
        チップの表示を即座に合わせるだけで、付箋へは何も送らない(付箋の書き込み→通知→書き込みの輪を作らない)。"""
        if not self.active:
            return
        before = self.cursor.total if self.cursor is not None else 0
        self._reload(force=True)
        self._log("refresh", total=self.cursor.total if self.cursor else 0)
        self._after_change(send=False)
        # 撮り足されたときは、状態表示を青く光らせる(貼ったときの緑と見分ける)
        if self.active and self.cursor is not None and self.cursor.total > before and self.chip is not None:
            self.chip.pulse("queued")

    def rewind(self) -> bool:
        """先頭へ戻す(トレイ・ホットキーから)。付箋へは通知で表示を先頭へ進めてもらう(段階 C で付箋への依頼に置き換わる)。"""
        if not self.active:
            return False
        self._reload(force=True)   # 処理中・順番待ちの Ctrl+V は捨てない(新しい位置から貼る)
        self.cursor.rewind()
        self._log("rewind")
        self._after_change()
        return True

    def skip(self) -> bool:
        if not self.active:
            return False
        self._reload(force=True)
        if self.cursor.skip():
            self._log("skip", next=self._next_no())
            self._after_change()
            return True
        self._notify("Rapture FIFO", "飛ばすコマがありません")
        return False

    def start_latest(self) -> str:
        """いちばん新しい付箋の連番で始める(トレイから)。"""
        try:
            pipes = self._pipes()
        except Exception:  # noqa: BLE001
            pipes = []
        if not pipes:
            self._notify("Rapture FIFO", "付箋がありません")
            return "ERR 付箋がありません"
        path = core.find_manifest_for_pipe(pipes[0], self._manifest_base)
        if path is None:
            self._notify("Rapture FIFO", "この付箋の連番の一覧がまだありません\n(1枚撮ると一覧ができます)")
            return "ERR 連番の一覧がありません"
        return self.start(str(path))

    def toggle_latest(self) -> str:
        if self.active:
            self.stop()
            return "OK Rapture FIFO を止めました"
        return self.start_latest()

    def _pipes(self) -> list:
        if self._list_pipes is not None:
            return self._list_pipes()
        import capture_process
        return capture_process.list_sticky_pipes()

    # ---------------- 外から叩かれる入口(main の "rapture_fifo") ----------------
    def handle_command(self, args) -> str:
        """付箋が送ってくるコマンドを解く。外から叩かれる口なので、引数は全部検証する。
        start <一覧のパス> [コマ id] [menu|explicit] / stop / refresh [一覧のパス]
        (seek は廃止: 付箋の選択は一覧の書き込みで伝わる。古い付箋から届いても無視して OK を返す)"""
        args = [str(a) for a in (args or [])]
        verb = args[0].strip().lower() if args else ""
        path = args[1] if len(args) > 1 else ""

        def frame_id(index):
            try:
                return int(args[index]) if len(args) > index and args[index].strip() else None
            except ValueError:
                return None

        if verb == "start":
            explicit = len(args) > 3 and args[3].strip().lower() == "explicit"
            return self.start(path, frame_id(2), explicit)
        if verb == "seek":
            self._log("seek_ignored")
            return "OK"
        if verb == "stop":
            self.stop()
            return "OK"
        if verb == "notice":
            # 付箋の最後の確認が前面に出られなかったとき、チップで知らせる(任意の合図。無視してよい)。
            if (self.active and self.chip is not None and len(args) > 1
                    and args[1].strip() == "end_dialog_unfocused"):
                self.chip.show_done("付箋で確認してください（FIFO 全部貼りました）")
            return "OK"
        if verb == "refresh":
            # 別の連番の知らせは無視する(対象は始めたときに固定してある)。
            if self.active and (not path or os.path.normcase(path) == os.path.normcase(self.manifest_path or "")):
                self.refresh()
            return "OK"
        return f"ERR 知らない操作です: {verb}"

    # ---------------- 貼り付け ----------------
    def _next_no(self):
        nxt = self.cursor.peek() if self.cursor is not None else None
        return nxt.number if nxt is not None else "-"

    def _on_paste_requested(self) -> None:
        """メインスレッド。Ctrl+V を握り潰した後始末: 次のコマを載せて Ctrl+V を送り直す。
        前の貼り付けから最小間隔(min_interval_ms)が経っていなければ、その分待ってから載せる
        (貼り先がクリップボードの更新に追いつけるように)。待っている間も、処理中として
        次の Ctrl+V は順番待ちに積まれる。"""
        self._schedule(self._gen)

    def _schedule(self, gen: int) -> None:
        try:
            wait = 0
            if self._last_sent is not None:
                elapsed = (self._clock() - self._last_sent) * 1000.0
                wait = int(max(0.0, self.config["min_interval_ms"] - elapsed))
            if wait > 0:
                self._log("wait", ms=wait)
                self._later(wait, lambda: self._run_one(gen))
                return
        except Exception as e:  # noqa: BLE001
            print(f"[tray-tools] Rapture FIFO の待ち時間: {e}", file=sys.stderr)
        self._run_one(gen)

    def _run_one(self, gen: int) -> None:
        if gen != self._gen:
            return   # 待っている間に止められた・位置を動かされた(待ちは破棄済み)
        ok = False
        try:
            result = self._do_paste(gen)
            if result is _DEFERRED:
                return   # クリップボードが落ち着くのを待っている。続きが _finish_deferred で終える
            ok = result is not False
        except Exception as e:  # noqa: BLE001  Qt のスロットから投げ切らない
            print(f"[tray-tools] Rapture FIFO の貼り付けに失敗: {e}", file=sys.stderr)
            self._log("error", error=type(e).__name__)
        self._end_one(gen, ok)

    def _end_one(self, gen: int, ok: bool) -> None:
        if not ok and gen == self._gen:
            # 読めない・載せられない・送れない: 同じ失敗を順番待ちの分だけ繰り返さない
            self._drop_pending("failed")
            gen = self._gen
        self._after_one(gen)

    def _finish_deferred(self, gen, frame, t0, t_loaded, t_clip, serial=None, target=None) -> None:
        """クリップボードへ載せて clip_settle_ms 待った後: Ctrl+V を送って貼った印を付ける。"""
        if gen != self._gen:
            # 待っている間に止められた(stop / 乗り換え)。位置の選び直し(seek/skip/rewind)は gen を
            # 進めないので、ここへ来るのは止められたときだけ。この1枚は捨てるが、処理中の状態は必ず解く。
            self._log("deferred_dropped", no=frame.number)
            if not self.active:
                self._release_busy()
            return
        if serial is not None and serial != self._put_serial:
            # 待っている間に、同じコマ(まだ貼った印が付いていないので peek が同じ)を載せ直す
            # 貼り付けが重なって走った。本体のメインスレッドが長く止まった後などに、溜まった
            # 待ちが一斉に解けると、同じコマを何度も貼ってしまう。最後に載せた1回だけが送る。
            # 古い待ちは貼らずに終える(順番待ちはそのまま次へ進める)。
            self._log("deferred_superseded", no=frame.number)
            self._end_one(gen, True)
            return
        ok = False
        try:
            ok = self._send_and_mark(frame, t0, t_loaded, t_clip, target) is not False
        except Exception as e:  # noqa: BLE001
            print(f"[tray-tools] Rapture FIFO の貼り付けに失敗: {e}", file=sys.stderr)
            self._log("error", error=type(e).__name__)
        self._end_one(gen, ok)

    def _after_one(self, gen: int) -> None:
        """1件終えた。順番待ちが残っていれば続けて処理し(処理中のまま)、無ければ横取りを解く。"""
        try:
            if gen == self._gen and self.active and self.can_paste_more():
                self._log("next_queued", pending=getattr(self.hook, "pending", 0))
                self.hook.touch_busy()
                self._schedule(gen)
                return
        except Exception as e:  # noqa: BLE001
            print(f"[tray-tools] Rapture FIFO の順番待ち: {e}", file=sys.stderr)
        try:
            self.hook.finish()
        except Exception:  # noqa: BLE001
            pass

    def can_paste_more(self) -> bool:
        """順番待ちを1件取り出せたか。"""
        take = getattr(self.hook, "take_pending", None)
        return bool(take()) if take is not None else False

    def _do_paste(self, gen=None):
        if not self.active or self.cursor is None:
            return
        # 貼る直前に一覧を読み直す: 付箋の選択(sel_seq が新しければそれが勝つ)・除外・撮り足しを知る。
        self._reload(force=True)
        sel_at_decision = self.cursor.sel_known
        skipped = []
        frame = self.cursor.peek()
        # ファイルが無くなったコマは飛ばす(貼った印は付けない)。読めるかどうかは貼る直前に確かめる。
        while frame is not None and not os.path.exists(frame.path):
            self.cursor.mark_missing(frame, sel_at_decision)
            skipped.append(frame)
            self._log("missing", no=frame.number)
            frame = self.cursor.peek()
        if skipped:
            names = "、".join(os.path.basename(f.path) for f in skipped[:3])
            self._notify("Rapture FIFO", f"見つからないので飛ばしました\n{names}" + ("…" if len(skipped) > 3 else ""))
        if frame is None:
            if self.config.get("done_ctrl_v", "swallow") == "swallow" and self._clip_still_ours():
                # 全部貼った後。クリップボードは最後に載せた画像のまま: 送り直すと二重に貼られるので何もしない。
                self._log("done_swallow", sel_seq=sel_at_decision)
                self._notify("Rapture FIFO", "全部貼り終えました\n(もう貼るコマはありません)")
                return
            # 握り潰した Ctrl+V は何も貼っていない。クリップボードにあるものを普通に貼り直す。
            self._log("nothing_to_paste")
            self.hook.begin_injection()
            if not clipboard_fifo.send_ctrl_v(self._send):
                self.hook.cancel_injection()
            self._after_change()
            return
        # 貼る対象とその理由(sel=付箋の選択が勝った / local=最後に貼ったコマの並びの次 / start=開始位置)
        src = "local" if skipped else self.cursor.source()
        self._target = {"src": src, "sel_seq": sel_at_decision}
        if src == "sel":
            self._log("manifest_sel", no=frame.number, sel_seq=sel_at_decision)
        t0 = self._clock()
        image = self._load_image(frame.path)
        if image is None:
            self._log("unreadable", no=frame.number)
            self._notify("Rapture FIFO",
                         f"{os.path.basename(frame.path)} を読めません\n付箋で選び直すか「1つ飛ばす」で次へ進めます")
            self._send_progress(extra={"unreadable": frame.frame_id})
            return False
        t_loaded = self._clock()
        if not self._put_on_clipboard(frame, image):
            self._log("clipboard_failed", no=frame.number)
            self._notify("Rapture FIFO", "クリップボードへ載せられませんでした\n付箋で選び直すか「1つ飛ばす」で次へ進めます")
            return False
        t_clip = self._clock()
        self._put_serial += 1
        self._put_seq = self._now_clip_seq()
        settle = int(self.config.get("clip_settle_ms", 0))
        if settle > 0 and gen is not None:
            # 載せた直後は別のプロセス(クリップボード履歴など)が掴んでいることがある。
            # 画面を止めずに待ってから送る(止めると貼り先が私たちから読めなくなる)。
            serial = self._put_serial
            target = dict(self._target)
            self._later(settle, lambda: self._finish_deferred(gen, frame, t0, t_loaded, t_clip, serial, target))
            return _DEFERRED
        return self._send_and_mark(frame, t0, t_loaded, t_clip)

    def _send_and_mark(self, frame, t0, t_loaded, t_clip, target=None):
        target = target or self._target or {"src": "local", "sel_seq": self.cursor.sel_known}
        self.hook.begin_injection()
        sent = clipboard_fifo.send_ctrl_v(self._send)
        t_sent = self._clock()
        if not sent:
            # 送れていないので進めない(1つ飛ばしてしまうのを防ぐ)
            self.hook.cancel_injection()
            self._log("send_failed", no=frame.number)
            self._notify("Rapture FIFO", "貼り付けを送れませんでした\nもう一度 Ctrl+V を押してください")
            return False
        since_last = -1 if self._last_sent is None else int(round((t_sent - self._last_sent) * 1000))
        self._last_sent = t_sent
        self._last_sent_wall = time.time()
        # 貼れた。最後に貼ったコマにする。付箋の選択は、貼ると決めた時点までのものだけ採用済みにする
        # (貼っている間に選び直されていたら、次の Ctrl+V で使う)。
        self.cursor.mark_pasted(frame, target.get("sel_seq"))
        if self.chip is not None:
            self.chip.pulse("pasted")
        self._log("paste", no=frame.number, src=target.get("src"), sel_seq=target.get("sel_seq"),
                  load_ms=int(round((t_loaded - t0) * 1000)),
                  clip_to_send_ms=int(round((t_sent - t_clip) * 1000)),
                  settle_ms=int(self.config.get("clip_settle_ms", 0)), since_last_ms=since_last,
                  chip=f"{self.cursor.pasted_count}/{self.cursor.total}")
        self._schedule_diag(frame.number)
        self._after_change()

    # ---------------- 貼り付け後の診断(壊れ画像の切り分け用) ----------------
    DIAG_AFTER_MS = (300, 1500)

    def _diag_on(self) -> bool:
        return bool(self.config.get("diag", True)) and bool(self.config.get("log_enabled", True))

    def _schedule_diag(self, no) -> None:
        """貼った直後に、300ms 後と 1500ms 後の2回、メインスレッドを止めずに様子を1行ずつ残す。"""
        if not self._diag_on():
            return
        serial, base_seq = self._put_serial, self._put_seq
        for ms in self.DIAG_AFTER_MS:
            due = self._clock() + ms / 1000.0
            try:
                self._later(ms, lambda ms=ms, due=due: self._run_diag(no, ms, due, serial, base_seq))
            except Exception:  # noqa: BLE001  診断のために貼り付けを止めない
                pass

    def _run_diag(self, no, ms, due, serial, base_seq) -> None:
        try:
            lag = max(0, int(round((self._clock() - due) * 1000)))
            fields = rapture_fifo_diag.snapshot(base_seq, superseded=(serial != self._put_serial),
                                                win=self._diag_win)
            self._log("diag", no=no, t=ms, main_lag_ms=lag, **fields)
        except Exception as e:  # noqa: BLE001
            try:
                self._log("diag", no=no, t=ms, err=type(e).__name__)
            except Exception:  # noqa: BLE001
                pass

    def _put_on_clipboard(self, frame, image) -> bool:
        """設定 paste_as の形でクリップボードへ載せる。載せたあと、履歴に取り込ませない印を付ける。"""
        try:
            mime = QMimeData()
            kind = self.config["paste_as"]
            if kind == "path":
                mime.setText(str(frame.path))
            else:
                mime.setImageData(image)
                if kind == "image_and_file":
                    mime.setUrls([QUrl.fromLocalFile(str(frame.path))])
            self._clipboard.setMimeData(mime)
        except Exception as e:  # noqa: BLE001
            print(f"[tray-tools] Rapture FIFO: クリップボードへ載せられません: {e}", file=sys.stderr)
            return False
        try:
            self._mark_own_change()
        except Exception as e:  # noqa: BLE001  印の失敗で貼り付けは止めない
            print(f"[tray-tools] Rapture FIFO: 自分の変更の印を付けられません: {e}", file=sys.stderr)
        return True

    # ---------------- 進み具合の通知・表示 ----------------
    def _after_change(self, send: bool = True) -> None:
        if not self.active or self.cursor is None:
            return
        if self.cursor.should_finish(self.config["auto_finish"]):
            self._finish()
            return
        self._update_chip()
        if send:
            self._send_progress()
        self.changed.emit()

    def _session_id(self) -> str:
        return self.manifest.session_id if self.manifest is not None else ""

    def _send_progress(self, extra=None) -> None:
        """付箋へ「貼った」通知を送る(中身は RaptureFifoCursor.progress_payload)。付箋の sel_seq が
        based_on_sel_seq と同じときだけ、付箋は表示を next へ進める。非同期・同種は最新に畳まれる。
        送れなくても FIFO は止めない(表示が追いつかないだけ。本体は手元の計算で貼り続ける)。"""
        if self.manifest is None or not self.manifest.pipe or self.cursor is None:
            return
        payload = self.cursor.progress_payload(self._session_id())
        payload["pending"] = int(getattr(self.hook, "pending", 0) or 0)
        payload["sent_at"] = self._last_sent_wall
        if extra:
            payload.update(extra)
        self._to_sticky("fifo_progress", [payload])

    def _send_ended(self) -> None:
        if self.manifest is None or not self.manifest.pipe:
            return
        self._to_sticky("fifo_ended", [])

    def _to_sticky(self, command: str, args: list) -> None:
        try:
            if self._send_to_sticky is not None:
                self._send_to_sticky(self.manifest.pipe, command, args)
            else:
                import capture_process
                # 非同期: 付箋が同時に本体へ書いていても本体のメインスレッドを止めない
                # (同期 send は互いの読み取りを待ち合うデッドロックを起こした)。
                # 同種の通知(progress等)は最新だけで足りるので、溜まったら古いものを捨てる。
                capture_process.post(self.manifest.pipe, command, args,
                                     coalesce_key=(self.manifest.pipe, command))
        except Exception as e:  # noqa: BLE001  付箋が居ない・壊れた。印が出ないだけ(貼る位置は進める)
            try:
                self._log("to_sticky_failed", command=command, error=type(e).__name__)
            except Exception:  # noqa: BLE001
                pass

    def _ensure_chip(self) -> None:
        if self.chip is None:
            self.chip = clipboard_fifo.FifoChip()

    def target_label(self) -> str:
        return core.stem_time_label(self.manifest.stem) if self.manifest is not None else ""

    def _update_chip(self) -> None:
        if self.chip is not None and self.active and self.cursor is not None:
            self.chip.show_status(self.cursor.status_text(self.target_label()))

    # ---------------- 再起動の巻き添え・起動時の後始末 ----------------
    def blocker_text(self):
        """再起動で失うものがあれば説明(無ければ None)。位置はメモリだけにある。"""
        if not self.active or self.cursor is None:
            return None
        return f"Rapture FIFO 残り{self.cursor.remaining}枚"

    def startup_housekeeping(self) -> None:
        """起動時: 古いマニフェストを消し、本体の再起動で消えた FIFO の印が付箋に残らないよう知らせる。"""
        try:
            core.cleanup_old_manifests(self._manifest_base, self.config["session_keep_days"])
        except Exception as e:  # noqa: BLE001
            print(f"[tray-tools] Rapture FIFO の掃除: {e}", file=sys.stderr)
        try:
            for pipe in self._pipes():
                try:
                    if self._send_to_sticky is not None:
                        self._send_to_sticky(pipe, "fifo_ended", [])
                    else:
                        import capture_process
                        capture_process.post(pipe, "fifo_ended", [])
                except Exception:  # noqa: BLE001
                    continue
        except Exception:  # noqa: BLE001
            pass
