# filer_autocolor.py
# あっふの Ctrl+Enter（画像）「自動補正（方式3＋肌補正）」の進捗ダイアログ。
# 実処理は別プロセス auto_color_proto\batch_apply.py（photometa/auto_batch.py が起動・進捗の読み取りを担当）。
# このファイルは表示だけ（PySide6）。重いモデルは本体に載せない。
#
# 流れ: 確認（上書きチェック）→ 開始 → 進捗（枚数・スキップ数・キャンセル）→ 結果
#       → 「この一括適用を取り消す」（同じダイアログで取り消しを走らせる）
from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (QCheckBox, QDialog, QHBoxLayout, QLabel, QProgressBar, QPushButton, QVBoxLayout)

from photometa import auto_batch


class AutoColorDialog(QDialog):
    job_event = Signal(dict)
    job_exited = Signal(int, str)

    def __init__(self, parent, paths, python, script, undo_only=False, start_now=False):
        """paths: 対象の画像。undo_only=True なら、まだ戻していない最新の一括適用を取り消す確認から始める。"""
        super().__init__(parent)
        self.paths, self.python, self.script = list(paths), python, script
        self.undo_only = undo_only
        self.job = None
        self.list_file = None
        self.undo_file = None            # 直前の適用の取り消しファイル（start イベントで分かる）
        self.changed = False             # 補正を書いた／戻したか（呼び出し側が表示を直す合図）
        self.finished = False
        self.undo_running = False
        self.last_counts = {}
        self.setWindowTitle("自動補正の取り消し" if undo_only else "自動補正（方式3＋肌補正）")
        self.setMinimumWidth(460)
        lay = QVBoxLayout(self)
        if undo_only:
            text = "直前の一括適用を取り消します。適用後に手で補正を変えた写真は戻しません。"
        else:
            text = (f"{len(self.paths)} 枚の写真に、自動補正（方式3＋肌補正）を補正として保存します。\n"
                    "元の写真は変えません（XMP の補正）。切り抜き・傾きはそのままです。")
        self.lbl = QLabel(text)
        self.lbl.setWordWrap(True)
        lay.addWidget(self.lbl)
        self.chk_overwrite = QCheckBox("既に補正がある写真も上書きする")
        self.chk_overwrite.setVisible(not undo_only)
        lay.addWidget(self.chk_overwrite)
        self.bar = QProgressBar()
        self.bar.setVisible(False)
        lay.addWidget(self.bar)
        self.lbl_now = QLabel("")
        self.lbl_now.setWordWrap(True)
        lay.addWidget(self.lbl_now)
        row = QHBoxLayout()
        row.addStretch(1)
        self.btn_undo = QPushButton("この一括適用を取り消す")
        self.btn_undo.setVisible(False)
        self.btn_undo.clicked.connect(self.start_undo)
        self.btn_start = QPushButton("取り消す" if undo_only else "開始")
        self.btn_start.setDefault(True)
        self.btn_start.clicked.connect(self.start_undo if undo_only else self.start_apply)
        self.btn_close = QPushButton("閉じる")
        self.btn_close.clicked.connect(self.on_close_clicked)
        for b in (self.btn_undo, self.btn_start, self.btn_close):
            row.addWidget(b)
        lay.addLayout(row)
        self.job_event.connect(self.on_event, Qt.QueuedConnection)
        self.job_exited.connect(self.on_exited, Qt.QueuedConnection)
        self._done = self._skipped = self._failed = self._faceless = 0
        if start_now:
            self.btn_start.click()

    # ---- 起動
    def _launch(self, cmd):
        self.btn_start.setEnabled(False)
        self.btn_undo.setVisible(False)
        self.chk_overwrite.setEnabled(False)
        self.btn_close.setText("キャンセル")
        self.bar.setVisible(True)
        self.bar.setRange(0, 0)                    # 準備中（モデルを読み込む間）
        self.lbl_now.setText("準備中…（初回はモデルの読み込みに少しかかります）")
        self.finished = False
        self.job = auto_batch.BatchJob(cmd, self.job_event.emit, self.job_exited.emit)
        try:
            self.job.start()
        except OSError as e:
            self.job_exited.emit(-1, f"起動できません: {e}")

    def start_apply(self):
        self._done = self._skipped = self._failed = self._faceless = 0
        self.list_file = auto_batch.write_list_file(self.paths)
        cmd = auto_batch.build_apply_command(self.python, self.script, self.list_file,
                                             overwrite=self.chk_overwrite.isChecked())
        self._launch(cmd)

    def start_undo(self):
        cmd = auto_batch.build_undo_command(self.python, self.script, self.undo_file or "latest")
        self.undo_running = True
        self.changed = False
        self._launch(cmd)

    # ---- 進捗
    def on_event(self, ev):
        kind = ev.get("event")
        if kind in ("start", "undo_start"):
            total = int(ev.get("total", 0))
            self.bar.setRange(0, max(total, 1))
            self.bar.setValue(0)
            if kind == "start" and ev.get("undo"):
                self.undo_file = ev["undo"]
        elif kind in ("item", "undo_item"):
            self.bar.setRange(0, max(int(ev.get("total", self.bar.maximum())), 1))
            self.bar.setValue(int(ev.get("index", 0)))
            st = ev.get("status")
            if kind == "item":
                if st == "done":
                    self._done += 1
                    self.changed = True
                elif st == "skipped":
                    self._skipped += 1
                elif st == "failed":
                    self._failed += 1
                if ev.get("skin") == "skip":
                    self._faceless += 1
                name = str(ev.get("path", "")).replace("/", "\\").rsplit("\\", 1)[-1]
                self.lbl_now.setText(f"{ev.get('index')}/{ev.get('total')}  {name}\n"
                                     f"補正 {self._done}・スキップ {self._skipped}・失敗 {self._failed}"
                                     f"（顔なし {self._faceless}）")
            else:
                if st == "restored":
                    self.changed = True
                self.lbl_now.setText(f"{ev.get('index')}/{ev.get('total')} を処理中")
        elif kind in ("end", "undo_end"):
            self.last_counts = ev
        elif kind == "error":
            self.lbl_now.setText(ev.get("reason", "エラー"))

    def on_exited(self, code, err_tail):
        self.finished = True
        self.bar.setRange(0, 1)
        self.bar.setValue(1 if self.job is not None and not self.job.cancelled else 0)
        self.btn_close.setText("閉じる")
        self.btn_close.setEnabled(True)
        if self.list_file:
            try:
                import os
                os.remove(self.list_file)
            except OSError:
                pass
            self.list_file = None
        c = self.last_counts
        if self.job is not None and self.job.cancelled:
            msg = "キャンセルしました。ここまでの分は書き込み済みです（取り消せます）。"
        elif c.get("event") == "undo_end":
            msg = f"取り消し: 戻した {c.get('restored', 0)}枚・戻さなかった {c.get('skipped', 0)}枚・失敗 {c.get('failed', 0)}枚"
        elif c.get("event") == "end":
            msg = auto_batch.summarize(c)
        else:
            msg = "処理できませんでした。" + (err_tail.strip().splitlines()[-1] if err_tail.strip() else f"（終了コード {code}）")
        self.lbl_now.setText(msg)
        self.summary = msg
        can_undo = (not self.undo_only and not self.undo_running and self.undo_file is not None
                    and c.get("event") != "undo_end" and self.changed)
        self.btn_undo.setVisible(bool(can_undo))
        self.btn_start.setVisible(False)

    def on_close_clicked(self):
        if self.job is not None and self.job.running():
            self.job.cancel()          # 止めたあとの on_exited で結果を出す
            self.btn_close.setEnabled(False)
            return
        self.accept()

    def reject(self):
        if self.job is not None and self.job.running():
            self.job.cancel()
            return
        super().reject()
