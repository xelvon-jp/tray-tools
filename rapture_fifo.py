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
# 違うのは貼るものの持ち方で、こちらは「コピーされた中身の複製」ではなく「付箋が持つ一覧の
# 位置」を指す(RaptureFifoCursor)。あとから除外・追加されるので、貼る直前に一覧を読み直す。
#
# クリップボード FIFO とは同時にオンにならない(V のフックが2本並ぶと順序が不定になる)。
# before_start に「もう一方を止める」処理を渡す。
#
# このモジュールは付箋(別プロセス)の中では使わない。付箋は keyboard を使えない
# (capture_process.py 冒頭)ので、Ctrl+V の横取りは常駐の本体でだけ行う。
import os
import sys

from PySide6.QtCore import QMimeData, QObject, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QGuiApplication, QImage

import clipboard_fifo
import rapture_fifo_core as core


class RaptureFifoController(QObject):
    """Rapture FIFO を1つだけ持つ。ScreenFeature が保持する(持たないと GC で消える)。"""

    changed = Signal()

    def __init__(self, app_settings, notify=None, clipboard=None, send=None, hook=None,
                 mark_own_change=None, send_to_sticky=None, list_pipes=None,
                 before_start=None, manifest_base=None, load_image=None,
                 register_rebind=True, parent=None):
        super().__init__(parent)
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

        self.hook = hook or clipboard_fifo.FifoPasteHook(self.can_paste, parent=self)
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

    # ---------------- フックスレッドから呼ばれる ----------------
    def can_paste(self) -> bool:
        """いま貼るコマがあるか。**メモリの状態だけで答える**(ファイルを触らない)。"""
        cursor = self.cursor
        return bool(self.active and cursor is not None and cursor.has_next())

    # ---------------- 読み込み ----------------
    @staticmethod
    def _default_load_image(path):
        image = QImage(str(path))
        return None if image.isNull() else image

    def _reload(self, force: bool = False) -> bool:
        """一覧が書き直されていれば読み直す(更新時刻と大きさが変わったときだけ)。読み直したら True。
        読めない・無いときは今の一覧のまま(付箋が閉じて掃除された後でも貼り続けられる)。"""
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
            return False
        self._stamp = stamp
        self.manifest = manifest
        self.cursor.update(manifest.frames, manifest.closed)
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
        self.cursor = core.RaptureFifoCursor(manifest.frames, manifest.closed)
        self.manifest = manifest
        self.manifest_path = str(manifest_path)
        try:
            st = os.stat(self.manifest_path)
            self._stamp = (st.st_mtime_ns, st.st_size)
        except OSError:
            self._stamp = None
        if start_frame_id is not None and (explicit or self.config["start_from"] == "current"):
            self.cursor.seek(start_frame_id)   # 除外済み・無いコマなら先頭のまま
        if not self.hook.installed and not self.hook.install():
            self.active = False
            self.cursor = None
            self._notify("Rapture FIFO", "Ctrl+V のフックを登録できませんでした")
            return "ERR Ctrl+V のフックを登録できません"
        self.active = True
        self._ensure_chip()
        self._after_change()
        return "OK Rapture FIFO を始めました"

    def stop(self, notify_sticky: bool = True) -> None:
        """終える(貼る位置は残さない)。先にフックを外す(以後 Ctrl+V には一切触れない)。"""
        was_active = self.active
        self.hook.uninstall()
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

    def _finish(self) -> None:
        """全部貼り終えた(付箋は閉じている)。「完了」を出して終える。"""
        text = f"Rapture　全部貼付け済（{self.cursor.pasted_count}/{self.cursor.total}）　完了"
        self.stop()
        if self.chip is not None:
            self.chip.show_done(text)

    def shutdown(self) -> None:
        """終了時: Ctrl+V のフックを外す。"""
        try:
            self.hook.uninstall()
            self.active = False
        except Exception as e:  # noqa: BLE001
            print(f"[tray-tools] Rapture FIFO の終了処理: {e}", file=sys.stderr)

    # ---------------- 操作(トレイ・付箋のメニューから) ----------------
    def refresh(self) -> None:
        """付箋が一覧を書き直した合図。"""
        if not self.active:
            return
        before = self.cursor.total if self.cursor is not None else 0
        self._reload(force=True)
        self._after_change()
        # 撮り足されたときは、状態表示を青く光らせる(貼ったときの緑と見分ける)
        if self.active and self.cursor is not None and self.cursor.total > before and self.chip is not None:
            self.chip.pulse("queued")

    def rewind(self) -> bool:
        if not self.active:
            return False
        self._reload(force=True)
        self.cursor.rewind()
        self._after_change()
        return True

    def skip(self) -> bool:
        if not self.active:
            return False
        self._reload(force=True)
        if self.cursor.skip():
            self._after_change()
            return True
        self._notify("Rapture FIFO", "飛ばすコマがありません")
        return False

    def seek(self, frame_id) -> bool:
        if not self.active:
            return False
        self._reload(force=True)
        if self.cursor.seek(frame_id):
            self._after_change()
            return True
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
        start <一覧のパス> [コマ id] [menu|explicit] / seek <一覧のパス> <コマ id> / stop / refresh [一覧のパス]"""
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
            target = frame_id(2)
            if target is None:
                return "ERR コマが指定されていません"
            if self.active and self.manifest_path and os.path.normcase(path) == os.path.normcase(self.manifest_path):
                return "OK" if self.seek(target) else "ERR そのコマには移れません"
            return self.start(path, target, True)   # まだ(または別の連番で)入っていなければ、そこから始める
        if verb == "stop":
            self.stop()
            return "OK"
        if verb == "refresh":
            # 別の連番の知らせは無視する(対象は始めたときに固定してある)。
            if self.active and (not path or os.path.normcase(path) == os.path.normcase(self.manifest_path or "")):
                self.refresh()
            return "OK"
        return f"ERR 知らない操作です: {verb}"

    # ---------------- 貼り付け ----------------
    def _on_paste_requested(self) -> None:
        """メインスレッド。Ctrl+V を握り潰した後始末: 次のコマを載せて Ctrl+V を送り直す。"""
        try:
            self._do_paste()
        except Exception as e:  # noqa: BLE001  Qt のスロットから投げ切らない
            print(f"[tray-tools] Rapture FIFO の貼り付けに失敗: {e}", file=sys.stderr)
        finally:
            try:
                self.hook.finish()
            except Exception:  # noqa: BLE001
                pass

    def _do_paste(self) -> None:
        if not self.active or self.cursor is None:
            return
        self._reload()
        skipped = []
        frame = self.cursor.peek()
        # ファイルが無くなったコマは飛ばす(貼った印は付けない)。読めるかどうかは貼る直前に確かめる。
        while frame is not None and not os.path.exists(frame.path):
            self.cursor.mark_missing(frame)
            skipped.append(frame)
            frame = self.cursor.peek()
        if skipped:
            names = "、".join(os.path.basename(f.path) for f in skipped[:3])
            self._notify("Rapture FIFO", f"見つからないので飛ばしました\n{names}" + ("…" if len(skipped) > 3 else ""))
        if frame is None:
            # 握り潰した Ctrl+V は何も貼っていない。クリップボードにあるものを普通に貼り直す。
            self.hook.begin_injection()
            if not clipboard_fifo.send_ctrl_v(self._send):
                self.hook.cancel_injection()
            self._after_change()
            return
        image = self._load_image(frame.path)
        if image is None:
            self._notify("Rapture FIFO",
                         f"{os.path.basename(frame.path)} を読めません\n「1つ飛ばす」で次へ進めます")
            return
        if not self._put_on_clipboard(frame, image):
            self._notify("Rapture FIFO", "クリップボードへ載せられませんでした\n「1つ飛ばす」で次へ進めます")
            return
        self.hook.begin_injection()
        if not clipboard_fifo.send_ctrl_v(self._send):
            # 送れていないので進めない(1つ飛ばしてしまうのを防ぐ)
            self.hook.cancel_injection()
            self._notify("Rapture FIFO", "貼り付けを送れませんでした\nもう一度 Ctrl+V を押してください")
            return
        self.cursor.mark_pasted(frame)
        if self.chip is not None:
            self.chip.pulse("pasted")
        self._after_change()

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
    def _after_change(self) -> None:
        if not self.active or self.cursor is None:
            return
        if self.cursor.should_finish(self.config["auto_finish"]):
            self._finish()
            return
        self._update_chip()
        self._send_progress()
        self.changed.emit()

    def _session_id(self) -> str:
        return self.manifest.session_id if self.manifest is not None else ""

    def _send_progress(self) -> None:
        """付箋へ「貼った分の印」を送る。送れなくても FIFO は止めない(印が出ないだけ)。"""
        if self.manifest is None or not self.manifest.pipe or self.cursor is None:
            return
        self._to_sticky("fifo_progress", [self.cursor.progress_payload(self._session_id())])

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
                capture_process.send(self.manifest.pipe, command, args)
        except Exception:  # noqa: BLE001  付箋が居ない・取り込み中。印が出ないだけ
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
                        capture_process.send(pipe, "fifo_ended", [])
                except Exception:  # noqa: BLE001
                    continue
        except Exception:  # noqa: BLE001
            pass
