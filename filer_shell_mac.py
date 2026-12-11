# filer_shell_mac.py
# あっふ(filer.py)が使う OS の呼び出しの Mac 版。filer_shell.py(Windows 版)と
# 同じ名前・同じ戻り値の形をそろえ、filer.py 側は import の1か所だけで切り替える
# (docs/mac-port.md「Windows 専用の処理は OS ごとに差し替えられる小さな口にまとめる」)。
#
# - ファイルのコピー/移動/削除 … shutil と、ごみ箱は NSFileManager(無ければ Finder)。
#   戻り値は SHFileOperationW と同じ (結果コード, 中断したか)。0 が成功。
#   同名の確認は filer_collision(ファイラ側の確認窓)で済ませてから呼ばれる前提。
#   ここで同名に当たったら、FOF_NOCONFIRMATION なら上書き、FOF_RENAMEONCOLLISION なら
#   「〜 のコピー」の名前で複製、どちらも無ければその1件を飛ばして失敗コードを返す。
# - ドライブ一覧 … "/" と /Volumes 配下。
import os
import shutil
import subprocess
import threading

import filer_core

# filer_shell.py と同じ値(呼ぶ側が filer_shell.FOF_* を足して渡すため)
FOF_MULTIDESTFILES = 0x0001
FOF_SILENT = 0x0004
FOF_RENAMEONCOLLISION = 0x0008
FOF_NOCONFIRMATION = 0x0010
FOF_ALLOWUNDO = 0x0040
FOF_NOCONFIRMMKDIR = 0x0200
FOF_NOERRORUI = 0x0400
FOF_WANTNUKEWARNING = 0x4000

DRIVE_REMOVABLE = 2
DRIVE_FIXED = 3
DRIVE_REMOTE = 4
DRIVE_CDROM = 5
DRIVE_RAMDISK = 6

_DRIVE_KIND = {
    DRIVE_REMOVABLE: "リムーバブル",
    DRIVE_FIXED: "ローカル",
    DRIVE_REMOTE: "ネットワーク",
    DRIVE_CDROM: "CD/DVD",
    DRIVE_RAMDISK: "RAM",
}

# SHFileOperation の結果コードに寄せた失敗の値(呼ぶ側は数値をそのまま見せる)
ERROR_ALREADY_EXISTS = 0xB7
ERROR_GENERIC = 0x80004005  # E_FAIL


# ---------------------------------------------------------------
# 場所の種類
# ---------------------------------------------------------------
_NETWORK_FS = {"smbfs", "afpfs", "nfs", "webdav", "cifs", "ftp"}


def _mount_table():
    """[(マウント先, ファイルシステム種別)]。mount コマンドの出力から作る。"""
    try:
        out = subprocess.run(["/sbin/mount"], capture_output=True, text=True, timeout=2).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    table = []
    for line in out.splitlines():
        # "/dev/disk3s1s1 on / (apfs, sealed, local, read-only, journaled)"
        if " on " not in line or " (" not in line:
            continue
        rest = line.split(" on ", 1)[1]
        mount_point, opts = rest.rsplit(" (", 1)
        fs = opts.split(",", 1)[0].strip(" )")
        table.append((mount_point, fs, "local" in opts))
    return table


def _mount_of(path: str):
    """path を含む一番深いマウント (マウント先, 種別, ローカルか)。"""
    path = os.path.abspath(path)
    best = ("/", "apfs", True)
    for mount_point, fs, local in _mount_table():
        if path == mount_point or path.startswith(mount_point.rstrip("/") + "/"):
            if len(mount_point) >= len(best[0]):
                best = (mount_point, fs, local)
    return best


def is_network_path(path) -> bool:
    try:
        if not path:
            return False
        _mp, fs, local = _mount_of(str(path))
        return fs in _NETWORK_FS or not local
    except Exception:  # noqa: BLE001  判定できなければローカルとして扱う
        return False


def drive_type(root: str) -> int:
    try:
        mount_point, fs, local = _mount_of(root)
    except Exception:  # noqa: BLE001
        return DRIVE_FIXED
    if fs in _NETWORK_FS or not local:
        return DRIVE_REMOTE
    if mount_point.startswith("/Volumes/"):
        return DRIVE_REMOVABLE
    return DRIVE_FIXED


# ---------------------------------------------------------------
# コピー / 移動 / 削除
# ---------------------------------------------------------------
def _copy_name(dest_dir: str, name: str) -> str:
    """Finder と同じ「名前 のコピー」「名前 のコピー 2」… で空いている名前。"""
    stem, ext = os.path.splitext(name)
    if os.path.isdir(os.path.join(dest_dir, name)):
        stem, ext = name, ""
    candidate = f"{stem} のコピー{ext}"
    n = 2
    while os.path.lexists(os.path.join(dest_dir, candidate)):
        candidate = f"{stem} のコピー {n}{ext}"
        n += 1
    return candidate


def _remove(path: str) -> None:
    if os.path.isdir(path) and not os.path.islink(path):
        shutil.rmtree(path)
    else:
        os.remove(path)


def _transfer_one(src: str, dst: str, move: bool, flags: int) -> int:
    """1件を複写/移動する。0 が成功。"""
    if os.path.lexists(dst):
        if os.path.samefile(src, dst) if os.path.exists(dst) else False:
            if move:
                return ERROR_ALREADY_EXISTS
            if not flags & FOF_RENAMEONCOLLISION:
                return ERROR_ALREADY_EXISTS
        if flags & FOF_RENAMEONCOLLISION:
            dst = os.path.join(os.path.dirname(dst), _copy_name(os.path.dirname(dst),
                                                                os.path.basename(dst)))
        elif flags & FOF_NOCONFIRMATION:
            _remove(dst)
        else:
            return ERROR_ALREADY_EXISTS
    parent = os.path.dirname(dst)
    if parent and not os.path.isdir(parent):
        os.makedirs(parent, exist_ok=True)
    if move:
        shutil.move(src, dst)
    elif os.path.isdir(src) and not os.path.islink(src):
        shutil.copytree(src, dst, symlinks=True)
    else:
        shutil.copy2(src, dst, follow_symlinks=False)
    return 0


def _run(pairs, move: bool, flags: int):
    result = 0
    for src, dst in pairs:
        try:
            code = _transfer_one(src, dst, move, flags)
        except OSError as exc:
            code = exc.errno or ERROR_GENERIC
        if code and not result:
            result = code
    return result, False


def file_operation(func: int, sources, dest: str = None, hwnd: int = 0, flags: int = 0,
                   dests=None):
    """filer_shell.file_operation と同じ口。func は FO_MOVE(1) / FO_COPY(2) / FO_DELETE(3)。"""
    sources = [os.path.abspath(p) for p in sources]
    if not sources:
        return 0, False
    if func == 3:
        return delete_files(sources, hwnd, permanent=not flags & FOF_ALLOWUNDO,
                            extra_flags=flags)
    if dests is not None:
        pairs = list(zip(sources, [os.path.abspath(d) for d in dests]))
    else:
        dest = os.path.abspath(dest)
        pairs = [(s, os.path.join(dest, os.path.basename(s.rstrip("/")))) for s in sources]
    return _run(pairs, func == 1, flags)


def copy_files(sources, dest: str, hwnd: int = 0, extra_flags: int = 0):
    return file_operation(2, sources, dest, hwnd, extra_flags)


def copy_files_named(sources, dests, hwnd: int = 0, extra_flags: int = 0):
    return file_operation(2, sources, hwnd=hwnd, flags=extra_flags, dests=dests)


def move_files(sources, dest: str, hwnd: int = 0, extra_flags: int = 0):
    return file_operation(1, sources, dest, hwnd, extra_flags)


def move_files_named(sources, dests, hwnd: int = 0, extra_flags: int = 0):
    return file_operation(1, sources, hwnd=hwnd, flags=extra_flags, dests=dests)


def _trash(path: str) -> None:
    """ごみ箱へ送る。NSFileManager が使えれば使い、無ければ Finder に頼む。"""
    try:
        from Foundation import NSFileManager, NSURL  # noqa: PLC0415  使うときだけ読む
    except ImportError:
        script = f'tell application "Finder" to delete POSIX file "{path}"'
        subprocess.run(["osascript", "-e", script], check=True, capture_output=True)
        return
    url = NSURL.fileURLWithPath_(path)
    ok, _result_url, error = NSFileManager.defaultManager().trashItemAtURL_resultingItemURL_error_(
        url, None, None)
    if not ok:
        raise OSError(str(error) if error else f"ごみ箱へ送れませんでした: {path}")


def delete_files(sources, hwnd: int = 0, permanent: bool = False, extra_flags: int = 0):
    """削除。確認はファイラ側で済ませている(filer_shell.delete_files と同じ)。"""
    result = 0
    for path in [os.path.abspath(p) for p in sources]:
        try:
            if permanent:
                _remove(path)
            else:
                _trash(path)
        except (OSError, subprocess.SubprocessError) as exc:
            if not result:
                result = getattr(exc, "errno", None) or ERROR_GENERIC
    return result, False


# ---------------------------------------------------------------
# ファイル情報の編集(R): 名前・更新日時
# ---------------------------------------------------------------
def set_attributes(path: str, attrs: int) -> None:
    """Windows の属性(読み込み専用・隠し・システム)は Mac には無いので、
    読み込み専用だけを書き込み権限で表す。隠し・システムは何もしない。"""
    mode = os.stat(path).st_mode
    if attrs & filer_core.ATTR_FLAGS["readonly"]:
        os.chmod(path, mode & ~0o222)
    else:
        os.chmod(path, mode | 0o200)


def current_attributes(path: str) -> int:
    attrs = 0
    try:
        if not os.access(path, os.W_OK):
            attrs |= filer_core.ATTR_FLAGS["readonly"]
    except OSError:
        pass
    return attrs


def apply_file_info(folder: str, plan: dict) -> str:
    """plan(filer_core.plan_file_info の形)を当てる。新しいパスを返す。失敗したら OSError。"""
    path = os.path.join(folder, plan["old"])
    if "new" in plan:
        new_path = os.path.join(folder, plan["new"])
        os.rename(path, new_path)
        path = new_path
    if "mtime" in plan:
        st = os.stat(path)
        os.utime(path, (st.st_atime, plan["mtime"]))
    if plan.get("attrs") is not None:
        set_attributes(path, plan["attrs"])
    return path


# ---------------------------------------------------------------
# 既知フォルダ・ドライブ
# ---------------------------------------------------------------
def desktop_path() -> str:
    return os.path.join(os.path.expanduser("~"), "Desktop")


def file_type_name(name: str, is_dir: bool = False) -> str:
    """種類の名前。Mac では拡張子から作る(Finder の「種類」は引かない)。"""
    if is_dir:
        return "フォルダ"
    ext = os.path.splitext(name)[1].lstrip(".")
    return f"{ext.upper()} ファイル" if ext else "ファイル"


def disk_space(root: str):
    """(総容量, 空き容量)。読めなければ None。"""
    try:
        usage = shutil.disk_usage(root)
    except OSError:
        return None
    return int(usage.total), int(usage.free)


def cluster_size(root: str):
    try:
        size = os.statvfs(root).f_frsize
    except OSError:
        return None
    return size if size > 0 else None


def drive_label(root: str) -> str:
    """窓の2行目の名前。/Volumes/名前 ならその名前、"/" は起動ディスクの名前。"""
    root = root.rstrip("/") or "/"
    if root.startswith("/Volumes/"):
        return root.split("/", 3)[2]
    if root == "/":
        try:
            for name in os.listdir("/Volumes"):
                p = os.path.join("/Volumes", name)
                if os.path.islink(p) and os.path.realpath(p) == "/":
                    return name
        except OSError:
            pass
        return _DRIVE_KIND[DRIVE_FIXED]
    return _DRIVE_KIND.get(drive_type(root), "")


def list_drives(label_timeout: float = 1.0) -> list:
    """[(ルート, 表示名), ...]。"/" と /Volumes 配下(起動ディスクの別名は除く)。"""
    roots = ["/"]
    try:
        for name in sorted(os.listdir("/Volumes")):
            p = os.path.join("/Volumes", name)
            if os.path.islink(p) and os.path.realpath(p) == "/":
                continue
            if os.path.isdir(p):
                roots.append(p + "/")
    except OSError:
        pass
    kinds = {}
    done = threading.Event()

    def worker():
        for root in roots:
            kinds[root] = drive_type(root)
        done.set()

    threading.Thread(target=worker, daemon=True).start()
    done.wait(timeout=label_timeout)
    result = []
    for root in roots:
        parts = [drive_label(root)]
        kind = _DRIVE_KIND.get(kinds.get(root))
        if kind:
            parts.append(f"[{kind}]")
        result.append((root, "  ".join(parts)))
    return result


# ---------------------------------------------------------------
# タスクバー(Windows 専用。Mac では何もしない)
# ---------------------------------------------------------------
def set_taskbar_identity(hwnd: int, app_id: str, command: str, *args, **kwargs) -> None:
    return None


def set_window_app_id(hwnd: int, app_id: str) -> None:
    return None



# ---------------------------------------------------------------
# 単一起動の判定(Windows の名前付きミューテックスの代わり)
# ---------------------------------------------------------------
# flock はプロセスが死ねば OS が必ず手放すので、ミューテックスと同じく
# クラッシュ後に起動できなくなる問題は起きない。作成と判定も1回の呼び出しで済む。
_lock_fd = None


def _lock_path(name: str) -> str:
    folder = os.path.join(os.path.expanduser("~"), "Library", "Application Support", "traytools")
    os.makedirs(folder, exist_ok=True)
    safe = "".join(c if c.isalnum() or c in "._-" else "_" for c in name)
    return os.path.join(folder, f"{safe}.lock")


def acquire_single_instance(name: str) -> bool:
    """先着なら True。既に開いていれば False。判定できなければ True(起動を通す)。"""
    import fcntl  # noqa: PLC0415  Mac/Unix 専用

    global _lock_fd
    try:
        fd = os.open(_lock_path(name), os.O_RDWR | os.O_CREAT, 0o600)
    except OSError:
        return True
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        return False
    except OSError:
        os.close(fd)
        return True
    _lock_fd = fd
    return True


def release_single_instance() -> None:
    global _lock_fd
    if _lock_fd is None:
        return
    try:
        os.close(_lock_fd)   # 閉じればロックも外れる
    except OSError:
        pass
    _lock_fd = None


# ---------------------------------------------------------------
# 前面化(Windows の SetForegroundWindow の代わり)
# ---------------------------------------------------------------
def bring_app_to_front() -> None:
    """このアプリを前面に出す。Qt の activateWindow だけでは、他のアプリが
    前面にあると出てこないことがあるため。PyObjC が無ければ何もしない。"""
    try:
        from AppKit import NSApplication  # noqa: PLC0415  使うときだけ読む
        app = NSApplication.sharedApplication()
        if app is not None:
            app.activateIgnoringOtherApps_(True)
    except Exception:  # noqa: BLE001  前面に出せなくても窓は使える
        pass
