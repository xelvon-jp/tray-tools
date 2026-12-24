"""あっふの複写・移動で、反対窓に同じ名前があるときの「同名のファイルが存在しています」窓。

あふｗの同名確認(F 強制上書き / T 自分が新しければ上書き / U 末尾に _ を付けて複写 /
N 複写しない / R 改名して複写 / Shift+Enter で以後同一設定)と同じ選び方を、あっふの
複写(C→O)・移動(M)に付ける。Windows 標準の上書き確認の代わりに、転送を始める前に
同名を全部ここで決めてしまい、結果を「そのまま渡すもの」と「名前を決めて渡すもの」に分ける。

- 計画(plan_transfer)は Qt を使わない。窓は ask に渡された関数(テストでは差し替える)。
- フォルダ同士の同名は、中身の統合になる(シェルがファイルごとに確認する)ので、ここでは
  聞かない。ただし左右が同じフォルダのコピーで、フォルダ自身と同名になるときは聞く。
  Mac には任せられるシェルの確認が無いので、merge_folders=True で中のファイルまで見て、
  同名のファイルを1つずつ同じ窓で聞く(片方にしか無いものは残る・足される)。
"""
import os
import time
from dataclasses import dataclass, field

from PySide6.QtCore import Qt
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QDialog,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QRadioButton,
    QVBoxLayout,
)

import filer_core as core

ILLEGAL_NAME_CHARS = '\\/:*?"<>|'

# 処理の記号(あふｗと同じ)
FORCE = "F"      # 強制的に上書き
NEWER = "T"      # 自分が新しければ上書き
UNDERSCORE = "U"  # ファイル名末尾に _ を付加して複写
SKIP = "N"       # 複写しない
RENAME = "R"     # 改名して複写


def underscore_name(name: str, is_dir: bool = False) -> str:
    """末尾に _ を付けた名前("a.jpg" → "a_.jpg"。フォルダは名前の後ろ)。"""
    if is_dir:
        return name + "_"
    stem, ext = os.path.splitext(name)
    return f"{stem}_{ext}"


def free_name(directory: str, name: str, make, exists=os.path.lexists) -> str:
    """make(name) を、directory に無い名前になるまで繰り返した名前。"""
    candidate = make(name)
    for _ in range(1000):
        if not exists(os.path.join(directory, candidate)):
            return candidate
        candidate = make(candidate)
    return candidate


def valid_leaf(name: str) -> bool:
    return bool(name) and not any(c in name for c in ILLEGAL_NAME_CHARS)


def _same_item(a: str, b: str) -> bool:
    try:
        return os.path.samefile(a, b)
    except OSError:
        return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


def _stamp(mtime: float) -> str:
    return time.strftime("%Y/%m/%d %H:%M:%S", time.localtime(mtime))


@dataclass
class Collision:
    """1件の同名の材料。窓の「情報」欄と、選べる処理の判定に使う。"""
    src: str
    dest: str
    name: str
    is_dir: bool
    same: bool            # 元と先が同じもの(同じフォルダへの複写)
    newer: bool           # 自分のほうが新しい(許容誤差を超えて)
    src_line: str = ""
    dst_line: str = ""
    size_note: str = ""
    time_note: str = ""
    index: int = 0
    total: int = 0
    where: str = ""       # フォルダの統合のとき、送る項目から見た置き場所("資料/")

    @property
    def can_overwrite(self) -> bool:
        return not self.same

    @property
    def can_newer(self) -> bool:
        return not self.same and self.newer


def describe(src: str, dest: str, is_dir: bool, tolerance: float) -> Collision:
    name = os.path.basename(src.rstrip("\\/"))
    try:
        ss = os.stat(src)
        ds = os.stat(dest)
    except OSError:
        return Collision(src, dest, name, is_dir, _same_item(src, dest), False)
    if is_dir:
        src_line, dst_line = "自分  (フォルダ)  " + _stamp(ss.st_mtime), \
            "相手  (フォルダ)  " + _stamp(ds.st_mtime)
        size_note = ""
    else:
        src_line = f"自分  {ss.st_size:>13,} bytes {_stamp(ss.st_mtime)}"
        dst_line = f"相手  {ds.st_size:>13,} bytes {_stamp(ds.st_mtime)}"
        if ss.st_size == ds.st_size:
            size_note = "同じサイズ"
        elif ss.st_size > ds.st_size:
            size_note = "自分のほうが大きい"
        else:
            size_note = "相手のほうが大きい"
    delta = ss.st_mtime - ds.st_mtime
    if abs(delta) <= tolerance:
        time_note = "同じタイムスタンプ"
    elif delta > 0:
        time_note = "自分のほうが新しい"
    else:
        time_note = "相手のほうが新しい"
    return Collision(src, dest, name, is_dir, _same_item(src, dest), delta > tolerance,
                     src_line, dst_line, size_note, time_note)


@dataclass
class Plan:
    plain: list = field(default_factory=list)     # そのまま渡す元パス(同名なし・フォルダの統合)
    named: list = field(default_factory=list)     # (元パス, 先フルパス)。名前を決めて渡す
    overwrite: bool = False                       # named に上書きが含まれる(確認を出さない)
    skipped: int = 0
    cancelled: bool = False
    merged: list = field(default_factory=list)    # 中身を合わせたフォルダ(元。親が先)
    focus: str = ""                                # 転送後にカーソルを合わせる名前


def _real_dir(path: str) -> bool:
    return os.path.isdir(path) and not os.path.islink(path)


def _inside(path: str, folder: str) -> bool:
    path, folder = os.path.realpath(path), os.path.realpath(folder)
    return path == folder or path.startswith(folder.rstrip(os.sep) + os.sep)


FINDER_VIEW = ".DS_Store"      # Finder の表示の控え。同名でも聞かない


def _expand_folders(paths, dest_dir: str, merged: list):
    """(元, 先, 置き場所) の並び。両方にあるフォルダは中へ下りる(merge_folders 用)。"""
    items = []

    def visit(src, dest, where):
        if (_real_dir(src) and os.path.isdir(dest) and not _same_item(src, dest)
                and not _inside(dest, src)):
            names = sorted(os.listdir(src), key=core.fold_name)
            merged.append(src)
            for name in names:
                visit(os.path.join(src, name), os.path.join(dest, name),
                      f"{where}{os.path.basename(src)}/")
            return
        items.append((src, dest, where))

    for src in paths:
        visit(src, os.path.join(dest_dir, os.path.basename(src.rstrip("\\/"))), "")
    return items


def remove_emptied(folders) -> None:
    """移動で中身を合わせ終えた元フォルダを、空になっていれば消す(残りがあれば触らない)。"""
    for folder in reversed(folders):
        try:
            os.rmdir(folder)
        except OSError:
            pass


def plan_transfer(paths, dest_dir: str, ask, tolerance: float = core.DEFAULT_TIME_TOLERANCE,
                  merge_folders: bool = False, move: bool = False) -> Plan:
    """paths を dest_dir へ送る計画。同名があれば ask(Collision, suggestion) を呼んで決める。

    ask は (記号, 新しい名前 or None, 残りも同じにするか) か、取り消しなら None を返す。"""
    plan = Plan()
    if merge_folders:
        items = _expand_folders(paths, dest_dir, plan.merged)
        if plan.merged:
            plan.focus = os.path.basename(paths[0].rstrip("\\/"))
    else:
        items = [(p, os.path.join(dest_dir, os.path.basename(p.rstrip("\\/"))), "")
                 for p in paths]
    total = sum(1 for src, dest, _w in items
                if os.path.lexists(dest) and not (_w and os.path.basename(src) == FINDER_VIEW))
    sticky = None
    index = 0
    for src, dest, where in items:
        name = os.path.basename(src.rstrip("\\/"))
        folder = os.path.dirname(dest) if where else dest_dir
        if not os.path.lexists(dest):
            if where:
                plan.named.append((src, dest))
            else:
                plan.plain.append(src)
            continue
        if where and name == FINDER_VIEW:
            if move:
                plan.named.append((src, dest))
                plan.overwrite = True
            continue
        is_dir = os.path.isdir(src)
        # ファイルとフォルダ(リンクも)の取り違えは置き換えられないので、別名か見送りだけ
        mismatch = merge_folders and _real_dir(src) != os.path.isdir(dest)
        if is_dir and not mismatch and not _same_item(src, dest):
            plan.plain.append(src)     # フォルダ同士の統合はシェルの確認に任せる
            continue
        index += 1
        info = describe(src, dest, is_dir, tolerance)
        info.index, info.total, info.where = index, total, where
        if mismatch:
            info.same = True
        action, newname = sticky, None
        if action == FORCE and info.same:
            action = UNDERSCORE
        elif action == NEWER:
            action = FORCE if info.can_newer else SKIP
        if action is None:
            suggestion = free_name(folder, name,
                                   lambda n: core.cp_name(n) if not is_dir else n + "_cp")
            answer = ask(info, suggestion)
            if answer is None:
                plan.cancelled = True
                return plan
            action, newname, apply_all = answer
            if action == NEWER:
                action = FORCE
            if action == FORCE and info.same:
                action = UNDERSCORE      # 自分自身への上書きはしない
            if apply_all and action != RENAME:
                sticky = action
        if action == FORCE:
            plan.named.append((src, dest))
            plan.overwrite = True
        elif action == UNDERSCORE:
            leaf = free_name(folder, name, lambda n: underscore_name(n, is_dir))
            plan.named.append((src, os.path.join(folder, leaf)))
        elif action == RENAME and newname:
            plan.named.append((src, os.path.join(folder, newname)))
        else:
            plan.skipped += 1
    return plan


class CollisionDialog(QDialog):
    """「同名のファイルが存在しています」。結果は action / newname / apply_all。"""

    def __init__(self, parent, info: Collision, suggestion: str, dest_dir: str):
        super().__init__(parent)
        self.setWindowTitle("同名のファイルが存在しています")
        self.info = info
        self.dest_dir = dest_dir
        self.action = None
        self.newname = None
        self.apply_all = False

        root = QVBoxLayout(self)
        head = info.where + info.name + (f"　（{info.index}/{info.total}）" if info.total > 1 else "")
        self.head_label = QLabel(head)
        self.head_label.setObjectName("collisionName")
        root.addWidget(self.head_label)

        box = QGroupBox("処理方法")
        box_layout = QVBoxLayout(box)
        hint = QLabel("SHIFT+ENTER : 以後同一設定")
        hint.setAlignment(Qt.AlignRight)
        hint.setObjectName("collisionHint")
        box_layout.addWidget(hint)
        self.radios = {}
        specs = (
            (FORCE, "F : 強制的に上書き", info.can_overwrite),
            (NEWER, "T : 自分が新しければ上書き", info.can_newer),
            (UNDERSCORE, "U : ファイル名末尾に _ を付加して複写", True),
            (SKIP, "N : 複写しない", True),
            (RENAME, "R : 改名して複写", True),
        )
        for key, text, enabled in specs:
            radio = QRadioButton(text)
            radio.setEnabled(enabled)
            radio.setObjectName(f"collision{key}")
            self.radios[key] = radio
            box_layout.addWidget(radio)
        self.edit = QLineEdit(suggestion)
        self.edit.setObjectName("collisionNewName")
        self.edit.textEdited.connect(lambda _t: self.radios[RENAME].setChecked(True))
        self.edit.installEventFilter(self)
        box_layout.addWidget(self.edit)
        self.error = QLabel("")
        self.error.setStyleSheet("color: #c00000;")
        box_layout.addWidget(self.error)
        root.addWidget(box)

        mono = QFont("MS Gothic")
        mono.setStyleHint(QFont.Monospace)
        details = QGroupBox("情報")
        details_layout = QVBoxLayout(details)
        for text in (info.src_line, info.dst_line):
            label = QLabel(text)
            label.setFont(mono)
            details_layout.addWidget(label)
        for text in (info.size_note, info.time_note):
            if text:
                label = QLabel(text)
                label.setAlignment(Qt.AlignHCenter)
                details_layout.addWidget(label)
        root.addWidget(details)

        # 既定は「改名して複写」(間違って上書きしないため)
        self.radios[RENAME].setChecked(True)
        self.edit.setFocus()
        self.edit.setSelection(0, core.rename_selection_length(suggestion, info.is_dir))

    # --- キー ---
    def eventFilter(self, obj, event):  # noqa: N802
        if obj is self.edit and event.type() == event.Type.KeyPress:
            if event.key() in (Qt.Key_Up, Qt.Key_Down):
                self._move_selection(-1 if event.key() == Qt.Key_Up else 1)
                self.radios[self._checked()].setFocus()
                return True
        return super().eventFilter(obj, event)

    def _enabled_keys(self):
        return [k for k, r in self.radios.items() if r.isEnabled()]

    def _checked(self):
        for key, radio in self.radios.items():
            if radio.isChecked():
                return key
        return RENAME

    def _move_selection(self, step: int) -> None:
        keys = self._enabled_keys()
        cur = keys.index(self._checked()) if self._checked() in keys else 0
        self.radios[keys[(cur + step) % len(keys)]].setChecked(True)

    def keyPressEvent(self, event):  # noqa: N802
        key = event.key()
        if key in (Qt.Key_Return, Qt.Key_Enter):
            self._confirm(bool(event.modifiers() & Qt.ShiftModifier))
            return
        letter = chr(key).upper() if 0x20 <= key < 0x7F else ""
        if letter in self.radios and not event.modifiers() & (Qt.ControlModifier | Qt.AltModifier):
            if self.radios[letter].isEnabled():
                self.radios[letter].setChecked(True)
                if letter == RENAME:
                    self.edit.setFocus()
                    self.edit.selectAll()
            return
        super().keyPressEvent(event)

    def _confirm(self, apply_all: bool) -> None:
        action = self._checked()
        newname = None
        if action == RENAME:
            apply_all = False      # 名前は1件ごとに決めるもの
            newname = self.edit.text().strip()
            if not valid_leaf(newname):
                self.error.setText("この名前は使えません")
                return
            if os.path.lexists(os.path.join(self.dest_dir, newname)):
                self.error.setText("その名前も既にあります")
                return
        self.action, self.newname, self.apply_all = action, newname, apply_all
        self.accept()
