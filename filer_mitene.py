# filer_mitene.py
# あっふ の「みてねへ送る（QR）」（C → M、環境1のみ）の画面(PySide6)。
#
# スマホへ渡す仕掛けは「スマホへ送る」(filer_phone.py / photometa/phone.py)と同じ。
# 違うのは、QR・送る写真の内訳・印付け(★5 と みてね済)を1つの画面にまとめたこと。
#
# - 開いたらまず裏のスレッドで★と補正を読み、補正のある写真は当てた JPEG を作る。
#   終わってから QR を出す(当てられない写真を、黙って元のまま送らないため)。
# - 印は自動では付けない。PC に分かるのは「スマホで共有の操作が終わった」ところまでで、
#   みてねへのアップが成功したかは分からない。人が見て「印を付けて閉じる」を押す。
# - 書き込みはここではしない。writes() が「何をどれに書くか」を返し、filer.py が
#   サーバを止めた後で photo_write に渡す。
import os
import threading

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (QCheckBox, QDialog, QHBoxLayout, QLabel, QMessageBox,
                               QPushButton, QVBoxLayout)

from filer_phone import (AUTO_CLOSE_SECONDS, ShareServer, add_connection_notes,
                         frame_strip_gps, qr_pixmap, share_type)
from photometa import config as photo_config
from photometa import export as photo_export
from photometa import metacache, xmp

MITENE_LEVEL = "みてね用"


def has_keyword(meta, name) -> bool:
    return bool(name) and meta is not None and any(
        k.casefold() == name.casefold() for k in meta.keywords)


class MiteneDialog(QDialog):
    """みてねへ送る。Accepted なら writes() の印を付ける。"""

    def __init__(self, parent, paths, config: dict, can_write: bool = True, **server_args):
        super().__init__(parent)
        self.setWindowTitle("みてねへ送る")
        self.rating = photo_config.level_min(config, MITENE_LEVEL) or 5
        self.keyword = photo_export.mitene_keyword(config)
        self.metas: dict = {}           # 番号 → PhotoMeta | None（写真だけ）
        self.edited: set = set()        # 補正を当てた JPEG を作った番号
        self.excluded: dict = {}        # 番号 → 送らない理由
        self.ready = False
        self._stopped = False
        self._cancel = threading.Event()
        self._prepared = 0
        self._prepare_done = False
        self.server = ShareServer(
            paths, edits_provider=self._edits_of, strip_gps=frame_strip_gps(),
            **server_args)
        self._index = {p: i for i, p in enumerate(self.server.files)}
        try:
            self._build(can_write)
        except Exception:
            self.server.stop()
            raise
        self._worker = threading.Thread(target=self._prepare, daemon=True,
                                        name="filer-mitene-prepare")
        self._worker.start()
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._poll)
        self._timer.start(200)
        # 15 分で自動的に閉じる(印は付けない)。受け取りがあれば数え直す
        self._auto_close = QTimer(self)
        self._auto_close.setSingleShot(True)
        self._auto_close.timeout.connect(self.reject)

    # --- 準備(裏のスレッド。Qt は触らない) ---
    def _edits_of(self, path):
        meta = self.metas.get(self._index[path])
        return meta.edits if meta else None

    def _prepare(self) -> None:
        files = self.server.files
        try:
            photos = [p for p in files if xmp.is_photo(p)]
            metas = metacache.read_metas(photos, cancel=self._cancel)[0]
            for i, path in enumerate(files):
                if self._cancel.is_set():
                    return
                if xmp.is_photo(path):
                    meta = metas.get(path)
                    self.metas[i] = meta
                    if meta is None:
                        self.excluded[i] = "読めない写真"
                    else:
                        result = self.server.prepare(i)
                        if result == "edited":
                            self.edited.add(i)
                        elif result == "failed":
                            self.excluded[i] = "補正を適用できない写真"
                if i not in self.excluded and i not in self.edited and not share_type(path):
                    self.excluded[i] = "みてねへ渡せない形式"
                self._prepared = i + 1
        except Exception as e:  # noqa: BLE001  画面に出す
            self._prepare_error = f"{type(e).__name__}: {e}"
        finally:
            self._prepare_done = True

    # --- 画面 ---
    def _build(self, can_write: bool) -> None:
        self._prepare_error = ""
        layout = QVBoxLayout(self)

        def label(text=""):
            w = QLabel(text)
            w.setWordWrap(True)
            layout.addWidget(w)
            return w

        self.summary = label()
        self.edit_note = label()
        self.warning = label()
        self.done_box = QCheckBox()
        self.reject_box = QCheckBox()
        for box in (self.done_box, self.reject_box):
            box.toggled.connect(self._selection_changed)
            box.hide()
            layout.addWidget(box)
        self.qr = QLabel("準備しています…")
        self.qr.setAlignment(Qt.AlignCenter)
        self.qr.setMinimumHeight(264)
        layout.addWidget(self.qr)
        # QR の部品(segno)が無ければ、ここで ImportError にして呼び出し側で案内する
        self._qr_pixmap = qr_pixmap(self.server.url)
        self.how = label("スマホのカメラで QR を読み、「まとめて写真に保存（共有）」から"
                         "みてねを選んでください（同じ Wi-Fi にいる必要があります）。")
        if self.server.ip.startswith("127."):
            label("⚠ LAN につながっていないようです"
                  "（スマホから届かないアドレスになっています）。")
        add_connection_notes(layout, self.server)
        self.status = label()

        row = QHBoxLayout()
        row.addWidget(QLabel("終わったら付ける:"))
        self.rating_box = QCheckBox(f"★{self.rating}（みてね）")
        self.keyword_box = QCheckBox(self.keyword or "")
        for box in (self.rating_box, self.keyword_box):
            box.setChecked(can_write)
            box.setEnabled(can_write)
            box.toggled.connect(self._refresh)
            row.addWidget(box)
        if not self.keyword:
            self.keyword_box.setChecked(False)
            self.keyword_box.hide()
        row.addStretch(1)
        layout.addLayout(row)
        if not can_write:
            label("ExifTool が見つからないので、印は付けられません。")

        buttons = QHBoxLayout()
        self.ok_button = QPushButton()
        self.ok_button.setDefault(True)
        self.ok_button.clicked.connect(self._finish)
        self.cancel_button = QPushButton("付けずに閉じる (Esc)")
        self.cancel_button.setAutoDefault(False)
        self.cancel_button.clicked.connect(self.reject)
        buttons.addWidget(self.ok_button)
        buttons.addWidget(self.cancel_button)
        layout.addLayout(buttons)
        self.setMinimumWidth(460)
        self._refresh()

    def _group(self, test) -> set:
        """送れるもののうち、★・キーワードが条件に合う番号。"""
        return {i for i, m in self.metas.items()
                if i not in self.excluded and m is not None and test(m)}

    def _done(self) -> set:
        return self._group(lambda m: has_keyword(m, self.keyword))

    def _rejected(self) -> set:
        return self._group(lambda m: m.rating < 0)

    def sending(self) -> list:
        """いま送る番号。"""
        return [i for i in range(len(self.server.files)) if i not in self.server.hidden]

    def progress(self) -> tuple:
        """(受け取られた件数, 送る件数)。"""
        sending = self.sending()
        return len(self.server.received.intersection(sending)), len(sending)

    def _apply_selection(self) -> None:
        hidden = set(self.excluded)
        if not self.done_box.isChecked():
            hidden |= self._done()
        if not self.reject_box.isChecked():
            hidden |= self._rejected()
        self.server.hidden = hidden

    def _selection_changed(self) -> None:
        self._apply_selection()
        self.how.setText("送る写真を変えました。スマホでもう開いているときは、"
                         "ページを読み直してください。")
        self._refresh()

    def _on_ready(self) -> None:
        self.ready = True
        done, rejected = self._done(), self._rejected()
        for box, group, text in (
                (self.done_box, done, f"{self.keyword}の {len(done)}枚も送る（いまは外しています）"),
                (self.reject_box, rejected,
                 f"❌ 削除候補の {len(rejected)}枚も送る（いまは外しています）")):
            box.setText(text)
            box.setVisible(bool(group))
        self._apply_selection()
        reasons = list(self.excluded.values())
        lines = [f"⚠ {reason} {reasons.count(reason)}件は送りません"
                 for reason in dict.fromkeys(reasons)]
        if self._prepare_error:
            lines.append(f"⚠ 準備の途中で失敗しました（{self._prepare_error}）")
        self.warning.setText("\n".join(lines))
        if not self._prepare_error:
            self.qr.setPixmap(self._qr_pixmap)
            self.server.start()
            self._auto_close.start(AUTO_CLOSE_SECONDS * 1000)
        else:
            self.server.hidden = set(range(len(self.server.files)))
            self.qr.setText("送れません")
        self._refresh()
        self.adjustSize()

    def _refresh(self) -> None:
        self.warning.setVisible(bool(self.warning.text()))
        self.edit_note.setVisible(self.ready)
        marking = self.rating_box.isChecked() or self.keyword_box.isChecked()
        self.ok_button.setText("印を付けて閉じる (Enter)" if marking else "閉じる (Enter)")
        if not self.ready:
            self.summary.setText(f"準備しています… {self._prepared}/{len(self.server.files)}件")
            self.ok_button.setEnabled(False)
            return
        sending = self.sending()
        photos = sum(1 for i in sending if i in self.metas)
        others = len(sending) - photos
        self.summary.setText("送るもの: 写真 " + str(photos) + "枚"
                             + (f"・動画など {others}件" if others else ""))
        edited = len(self.edited.intersection(sending))
        self.edit_note.setText(
            f"✂ 補正値のある {edited}枚は、補正を適用した画像（JPEG）を新しく作って送ります。"
            "元の写真は補正前のまま残ります。" if edited
            else "補正値のある写真はありません。元のファイルをそのまま送ります。")
        self.edit_note.setVisible(bool(photos))
        received, total = self.progress()
        self.ok_button.setEnabled(bool(total))
        self.status.setText(
            "送るものがありません。" if not total
            else f"スマホで受け取り済み: {received} / {total}件"
                 + (" ✓" if received == total else ""))

    def _poll(self) -> None:
        if not self.ready:
            if self._prepare_done:
                self._on_ready()
            else:
                self._refresh()
            return
        events = self.server.pop_events()
        if events:
            self._auto_close.start(AUTO_CLOSE_SECONDS * 1000)
            self._refresh()
        if any(kind == "ca" for kind, _name in events):
            self.status.setText("証明書を渡しました。iPhone の設定でインストールし、"
                                "証明書信頼設定でオンにしてください。")

    # --- 終わり ---
    def ask_partial(self, received: int, total: int):
        """全部は受け取られていないときの確認。"received" / "all" / None(戻る)。"""
        box = QMessageBox(self)
        box.setWindowTitle("みてねへ送る")
        box.setText(f"受け取りを確認できたのは {received} / {total}件です。\n"
                    "（画像の長押しで保存した分は数えられません）")
        some = (box.addButton(f"受け取った {received}件だけに付ける", QMessageBox.AcceptRole)
                if received else None)
        everything = box.addButton(f"{total}件すべてに付ける", QMessageBox.AcceptRole)
        back = box.addButton("戻る", QMessageBox.RejectRole)
        box.setDefaultButton(some or back)
        box.setEscapeButton(back)
        box.exec()
        clicked = box.clickedButton()
        if clicked is everything:
            return "all"
        return "received" if some is not None and clicked is some else None

    def _finish(self) -> None:
        targets = self.sending()
        if self.rating_box.isChecked() or self.keyword_box.isChecked():
            received, total = self.progress()
            if received < total:
                answer = self.ask_partial(received, total)
                if answer is None:
                    return
                if answer == "received":
                    targets = [i for i in targets if i in self.server.received]
        self._targets = targets
        self.accept()

    def writes(self) -> list:
        """付ける印 [(op, [パス])]。もう付いている写真と、写真でないもの(動画)は除く。"""
        out = []
        files = self.server.files
        photos = [i for i in getattr(self, "_targets", []) if self.metas.get(i) is not None]
        if self.rating_box.isChecked():
            paths = [files[i] for i in photos if self.metas[i].rating != self.rating]
            if paths:
                out.append((("rating", self.rating), paths))
        if self.keyword and self.keyword_box.isChecked():
            paths = [files[i] for i in photos if not has_keyword(self.metas[i], self.keyword)]
            if paths:
                out.append((("keyword", self.keyword, True), paths))
        return out

    def stop(self) -> None:
        """サーバを止める(何度呼んでもよい)。"""
        if self._stopped:
            return
        self._stopped = True
        self._cancel.set()
        self._timer.stop()
        self._auto_close.stop()
        self.server.stop()

    def done(self, result) -> None:  # noqa: D102 (Qt の流儀。閉じ方によらず止める)
        self.stop()
        super().done(result)
