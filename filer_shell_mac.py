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
import errno
import os
import shutil
import subprocess
import threading
import uuid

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


# copyfile(3) のフラグ。CLONE は APFS なら複製(一瞬・場所を取らない)、できなければ普通に写す。
# shutil.copy2 は Finder のタグなどの拡張属性を落とすので使わない。
_COPYFILE_CLONE = 1 << 24
_COPYFILE_NOFOLLOW_SRC = 1 << 18
_libc = None


def _copy_file(src: str, dst: str) -> None:
    """ファイル(かリンク)1つを、日時・権限・Finder のタグごと写す。dst は無いこと。"""
    global _libc
    if _libc is None:
        import ctypes  # noqa: PLC0415
        _libc = ctypes.CDLL("/usr/lib/libSystem.B.dylib", use_errno=True)
        _libc.copyfile.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_void_p, ctypes.c_uint32]
        _libc.copyfile.restype = ctypes.c_int
    import ctypes  # noqa: PLC0415
    if _libc.copyfile(os.fsencode(src), os.fsencode(dst), None,
                      _COPYFILE_CLONE | _COPYFILE_NOFOLLOW_SRC) != 0:
        code = ctypes.get_errno() or ERROR_GENERIC
        raise OSError(code, os.strerror(code) if code < 1000 else "copyfile", src)


def _temp_name(dst: str) -> str:
    """写している途中の仮の名前(同じフォルダの中)。長い名前でも作れるよう、元の名前は使わない。"""
    return os.path.join(os.path.dirname(dst), f".affx_{uuid.uuid4().hex}.tmp")


def _is_real_dir(path: str) -> bool:
    return os.path.isdir(path) and not os.path.islink(path)


def _place_file(src: str, dst: str, move: bool) -> None:
    """ファイル1つを dst へ置く(あれば置き換える)。写し終わるまで元の dst には触らない。"""
    if move:
        try:
            os.rename(src, dst)        # 同じボリュームなら一瞬。dst があれば置き換わる
            return
        except OSError as exc:
            if exc.errno != errno.EXDEV:
                raise
    temp = _temp_name(dst)
    try:
        _copy_file(src, temp)
        os.replace(temp, dst)
    except BaseException:
        try:
            os.remove(temp)
        except OSError:
            pass
        raise
    if move:
        os.remove(src)


def _place_tree(src: str, dst: str, move: bool) -> None:
    """フォルダを dst へ。dst が既にあれば、Windows と同じく中身を合わせる(dst だけにあるものは残す)。
    読めないものがあっても残りは続け、最後に最初の失敗を投げる。失敗したものは移動元に残る。"""
    if move and not os.path.lexists(dst):
        try:
            os.rename(src, dst)
            return
        except OSError as exc:
            if exc.errno != errno.EXDEV:
                raise
    created = not os.path.isdir(dst)
    if created:
        os.mkdir(dst)
    first = None
    for name in os.listdir(src):
        a, b = os.path.join(src, name), os.path.join(dst, name)
        try:
            if _is_real_dir(a):
                if os.path.lexists(b) and not os.path.isdir(b):
                    raise FileExistsError(errno.EEXIST, "同じ名前のファイルがあります", b)
                _place_tree(a, b, move)
            else:
                if _is_real_dir(b):
                    raise IsADirectoryError(errno.EISDIR, "同じ名前のフォルダがあります", b)
                _place_file(a, b, move)
        except OSError as exc:
            first = first or exc
    if created:
        try:
            _copy_dir_meta(src, dst)
        except OSError:
            pass                       # 日時などが写らないだけ
    if first is not None:
        raise first
    if move:
        os.rmdir(src)


def _copy_dir_meta(src: str, dst: str) -> None:
    """フォルダの日時・権限・タグを写す(中身を入れ終わってから)。"""
    import ctypes  # noqa: PLC0415
    # COPYFILE_ACL | STAT | XATTR
    if _libc is None or _libc.copyfile(os.fsencode(src), os.fsencode(dst), None, 0b111) != 0:
        shutil.copystat(src, dst)
    ctypes.set_errno(0)


def _same_item(a: str, b: str) -> bool:
    try:
        return os.path.samestat(os.lstat(a), os.lstat(b))
    except OSError:
        return False


def _inside_itself(src: str, dst: str) -> bool:
    """フォルダを自分の中へ入れようとしているか。"""
    root = os.path.realpath(src)
    parent = os.path.realpath(os.path.dirname(dst))
    return parent == root or parent.startswith(root.rstrip("/") + "/")


def _transfer_one(src: str, dst: str, move: bool, flags: int) -> int:
    """1件を複写/移動する。0 が成功。"""
    os.lstat(src)                      # 元が無ければここで失敗させる(先に送り先へ触らない)
    src_dir = _is_real_dir(src)
    if src_dir and _inside_itself(src, dst):
        return ERROR_GENERIC
    if os.path.lexists(dst):
        same = _same_item(src, dst)
        if move and same:
            # 大文字小文字だけの改名(a.txt → A.txt)は通す。同じ場所への移動は断る。
            if os.path.basename(src) == os.path.basename(dst):
                return ERROR_ALREADY_EXISTS
            os.rename(src, dst)
            return 0
        if flags & FOF_RENAMEONCOLLISION:
            dst = os.path.join(os.path.dirname(dst), _copy_name(os.path.dirname(dst),
                                                                os.path.basename(dst)))
        elif same:
            return ERROR_ALREADY_EXISTS
        elif not flags & FOF_NOCONFIRMATION:
            return ERROR_ALREADY_EXISTS
        elif src_dir != os.path.isdir(dst):
            return ERROR_ALREADY_EXISTS     # ファイルとフォルダは置き換えない(Windows と同じ)
    parent = os.path.dirname(dst)
    if parent and not os.path.isdir(parent):
        os.makedirs(parent, exist_ok=True)
    if src_dir:
        _place_tree(src, dst, move)
    else:
        _place_file(src, dst, move)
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
_UF_HIDDEN = 0x8000


def set_attributes(path: str, attrs: int) -> None:
    """読み込み専用は書き込み権限、隠しは Finder の不可視の印で表す。
    システム・アーカイブに当たるものは Mac に無いので何もしない。"""
    st = os.stat(path)
    mode = st.st_mode
    hidden = bool(attrs & filer_core.ATTR_FLAGS["hidden"])
    # 「.」で始まる名前は、印が無くても隠しに見える。印は付け外ししない。
    if hidden != bool(st.st_flags & _UF_HIDDEN) and not os.path.basename(path).startswith("."):
        os.chflags(path, st.st_flags | _UF_HIDDEN if hidden else st.st_flags & ~_UF_HIDDEN)
    if attrs & filer_core.ATTR_FLAGS["readonly"]:
        os.chmod(path, mode & ~0o222)
    else:
        os.chmod(path, mode | 0o200)


def current_attributes(path: str) -> int:
    try:
        return filer_core.walk_attrs(os.stat(path), os.path.basename(path))
    except OSError:
        return 0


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


_type_names = {}


def file_type_name(name: str, is_dir: bool = False) -> str:
    """種類の名前(Finder の「種類」と同じもの)。引けなければ拡張子から作る。"""
    if is_dir:
        return "フォルダ"
    ext = os.path.splitext(name)[1].lstrip(".").lower()
    if not ext:
        return "ファイル"
    if ext not in _type_names:
        text = ""
        try:
            kind = _uttype().typeWithFilenameExtension_(ext)
            text = str(kind.localizedDescription() or "") if kind is not None else ""
        except Exception:  # noqa: BLE001  種類が出ないだけ
            pass
        _type_names[ext] = text or f"{ext.upper()} ファイル"
    return _type_names[ext]


# ---------------------------------------------------------------
# アプリ(.app)。Windows の exe とレジストリの関連付けに当たるもの
# ---------------------------------------------------------------
APP_DIRS = ("/Applications", "/Applications/Utilities", "~/Applications",
            "/System/Applications", "/System/Applications/Utilities")


def is_app(path) -> bool:
    return str(path).lower().rstrip("/").endswith(".app") and os.path.isdir(path)


def app_display_name(path: str) -> str:
    """アプリの表示名(計算機.app なら「計算機」)。"""
    name = ""
    try:
        from Foundation import NSFileManager  # noqa: PLC0415
        name = str(NSFileManager.defaultManager().displayNameAtPath_(path) or "")
    except Exception:  # noqa: BLE001
        pass
    name = name or os.path.basename(path.rstrip("/"))
    return name[:-4] if name.lower().endswith(".app") else name


def find_app(name: str):
    """アプリを名前で探す("vlc" / "vlc.exe" / "VLC.app")。無ければ None。"""
    stem = os.path.basename((name or "").strip())
    if stem.lower().endswith((".exe", ".app")):
        stem = stem[:-4]
    if not stem:
        return None
    for folder in APP_DIRS:
        path = os.path.join(os.path.expanduser(folder), stem + ".app")
        if os.path.isdir(path):
            return path
    return None


def list_apps() -> list:
    """[(表示名, パス), ...]。アプリの置き場の直下にあるもの。同じ名前は先に見つけた方。"""
    found = {}
    for folder in APP_DIRS:
        folder = os.path.expanduser(folder)
        try:
            names = os.listdir(folder)
        except OSError:
            continue
        for name in names:
            path = os.path.join(folder, name)
            if name.startswith(".") or not is_app(path):
                continue
            title = app_display_name(path)
            found.setdefault(title.casefold(), (title, path))
    finder = "/System/Library/CoreServices/Finder.app"
    if os.path.isdir(finder):
        found.setdefault("finder", ("Finder", finder))
    return sorted(found.values(), key=lambda item: item[0].casefold())


def _uttype():
    """UTType クラス。pyobjc の追加パッケージを入れずに済むよう、フレームワークから直に取る。"""
    import objc  # noqa: PLC0415
    objc.loadBundle("UniformTypeIdentifiers", {},
                    "/System/Library/Frameworks/UniformTypeIdentifiers.framework")
    return objc.lookUpClass("UTType")


def _content_type(kind: str):
    UTType = _uttype()
    if kind == "folder":
        return UTType.typeWithIdentifier_("public.folder")
    return UTType.typeWithFilenameExtension_(kind.lower().lstrip("."))


def assoc_app(ext: str):
    """その拡張子を開く既定のアプリ(.app のパス)。無ければ None。"""
    try:
        from AppKit import NSWorkspace  # noqa: PLC0415
        kind = _content_type(ext) if ext else None
        url = NSWorkspace.sharedWorkspace().URLForApplicationToOpenContentType_(kind) if kind else None
        return str(url.path()) if url is not None else None
    except Exception:  # noqa: BLE001
        return None


def assoc_apps(kind: str, limit: int = 40) -> list:
    """その拡張子("folder" も可)を開けるアプリのパス。既定のアプリが先頭。"""
    found = []
    try:
        from AppKit import NSWorkspace  # noqa: PLC0415
        content = _content_type(kind) if kind else None
        if content is None:
            return []
        first = assoc_app(kind)
        urls = NSWorkspace.sharedWorkspace().URLsForApplicationsToOpenContentType_(content)
        for path in ([first] if first else []) + [str(u.path()) for u in urls]:
            if path not in found and os.path.isdir(path):
                found.append(path)
    except Exception:  # noqa: BLE001  候補が出ないだけ
        pass
    return found[:limit]


def open_with(app: str, paths) -> None:
    """そのアプリで開く。失敗は OSError。"""
    try:
        done = subprocess.run(["/usr/bin/open", "-a", app, *map(str, paths)],
                              capture_output=True, timeout=15)
    except subprocess.SubprocessError as e:
        raise OSError(str(e)) from e
    if done.returncode != 0:
        raise OSError(done.stderr.decode("utf-8", "replace").strip() or "開けません")


XCODE_DEVELOPER = "/Applications/Xcode.app/Contents/Developer"


def compare_command(left: str, right: str):
    """Alt+W の比較(WinMerge の代わりの FileMerge)の (引数, 環境変数)。Xcode が無ければ None。"""
    tool = os.path.join(XCODE_DEVELOPER, "usr", "bin", "opendiff")
    if not os.path.isfile(tool):
        return None
    return [tool, left, right], dict(os.environ, DEVELOPER_DIR=XCODE_DEVELOPER)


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
def assoc_app_name(name: str) -> str:
    """そのファイルを開く既定のアプリの名前。分からなければ ""。"""
    app = assoc_app(os.path.splitext(name)[1].lstrip("."))
    return app_display_name(app) if app else ""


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


# ---------------------------------------------------------------
# 字の大きさを Windows と同じ見た目にする
# ---------------------------------------------------------------
# Qt は Windows では 1pt = 96/72 px、Mac では 1pt = 1px(72dpi)で描くので、同じ
# setPointSize(10) でも Mac では 3/4 の大きさになる。あっふのコード・settings.json の
# 字の大きさは「Windows の pt」のまま扱い、Qt に渡す/受け取るところだけ換算する。
# Python から呼ぶ QFont の pt の口だけを差し替えるので、Qt 内部の値は換算後のもの。
# (QT_FONT_DPI は Mac では効かなかった。2026-12-12 実測)
WINDOWS_PT_SCALE = 96 / 72


def scale_fonts_like_windows(factor: float = WINDOWS_PT_SCALE) -> None:
    from PySide6.QtGui import QFont  # noqa: PLC0415

    if getattr(QFont, "_traytools_pt_scale", None):
        return
    orig_set = QFont.setPointSizeF
    orig_get = QFont.pointSizeF

    def set_point_size_f(self, size):
        orig_set(self, float(size) * factor)

    def set_point_size(self, size):
        orig_set(self, float(size) * factor)

    def point_size_f(self):
        value = orig_get(self)
        return value / factor if value > 0 else value

    def point_size(self):
        value = orig_get(self)
        return int(round(value / factor)) if value > 0 else -1

    QFont.setPointSizeF = set_point_size_f
    QFont.setPointSize = set_point_size
    QFont.pointSizeF = point_size_f
    QFont.pointSize = point_size
    QFont._traytools_pt_scale = factor


# ---------------------------------------------------------------
# 窓の地と仕切りを Windows と同じ色にする
# ---------------------------------------------------------------
# あっふは左右の窓とメッセージ窓を QSplitter の 4px の隙間で区切り、窓の周りにも 4px の
# 余白を取っている。Windows ではそこが窓の地の色(明るい灰色)で塗られて仕切り線に見えるが、
# Mac(特にダークモード)では暗い灰色になり、一覧の濃紺と見分けが付かない。
WINDOWS_FACE_COLOR = "#f0f0f0"


def apply_windows_chrome(window, color: str = WINDOWS_FACE_COLOR) -> None:
    from PySide6.QtGui import QColor, QPalette  # noqa: PLC0415
    from PySide6.QtWidgets import QSplitter  # noqa: PLC0415

    palette = window.palette()
    palette.setColor(QPalette.Window, QColor(color))
    window.setPalette(palette)
    window.setAutoFillBackground(True)
    for splitter in window.findChildren(QSplitter):
        splitter.setStyleSheet(
            splitter.styleSheet() + f" QSplitter::handle {{ background-color: {color}; }}")


# ---------------------------------------------------------------
# 「開く」まわり(Windows の os.startfile・explorer.exe・新しいコンソール窓の代わり)
# ---------------------------------------------------------------
def open_path(target: str) -> None:
    """os.startfile(target) の Mac 版。関連付けのアプリ(フォルダなら Finder)で開く。URL も可。
    開けなければ OSError(os.startfile と同じ。呼ぶ側は OSError だけ受ければよい)。"""
    try:
        result = subprocess.run(["open", str(target)], capture_output=True, timeout=10)
    except subprocess.SubprocessError as e:
        raise OSError(str(e)) from e
    if result.returncode != 0:
        message = result.stderr.decode("utf-8", "replace").strip() or f"open の終了コード {result.returncode}"
        raise OSError(message)


def reveal_folder(folder: str) -> None:
    """F10 などの「エクスプローラで開く」。Mac では Finder でそのフォルダを開く。"""
    open_path(folder)


def open_terminal_at(folder: str, app: str = "Terminal") -> None:
    """F9 の「作業フォルダでシェルを新しい窓で開く」。Mac では Terminal でそのフォルダを開く。
    settings の filer.shell にアプリの名前("iTerm" など)を書けば、それで開く。"""
    try:
        result = subprocess.run(["open", "-a", app, str(folder)],
                                capture_output=True, timeout=10)
    except subprocess.SubprocessError as e:
        raise OSError(str(e)) from e
    if result.returncode != 0:
        raise OSError(result.stderr.decode("utf-8", "replace").strip() or "Terminal を開けません")


# ---------------------------------------------------------------
# F7(右クリックメニュー)・プロパティの代わり
# ---------------------------------------------------------------
# Finder のメニューそのものは外から出せないので、よく使う項目だけを filer.py 側の QMenu で出す。
def reveal_in_finder(paths) -> None:
    """Finder でその項目を選んだ状態で見せる(open -R)。"""
    paths = [str(p) for p in paths]
    if not paths:
        return
    try:
        result = subprocess.run(["open", "-R", *paths], capture_output=True, timeout=10)
    except subprocess.SubprocessError as e:
        raise OSError(str(e)) from e
    if result.returncode != 0:
        raise OSError(result.stderr.decode("utf-8", "replace").strip() or "Finder で表示できません")


def show_info(paths) -> None:
    """Finder の「情報を見る」窓(Windows のプロパティ相当)。"""
    paths = [str(p) for p in paths]
    if not paths:
        return
    lines = ['tell application "Finder"', "activate"]
    for p in paths[:10]:
        escaped = p.replace("\\", "\\\\").replace('"', '\\"')
        lines.append(f'open information window of (POSIX file "{escaped}" as alias)')
    lines.append("end tell")
    try:
        result = subprocess.run(["osascript", "-e", "\n".join(lines)], capture_output=True, timeout=15)
    except subprocess.SubprocessError as e:
        raise OSError(str(e)) from e
    if result.returncode != 0:
        raise OSError(result.stderr.decode("utf-8", "replace").strip() or "情報を見られません")


def quick_look(paths) -> None:
    """クイックルック(スペースキーで出る窓)。窓が閉じるまで待たないよう別プロセスで起こす。"""
    paths = [str(p) for p in paths]
    if not paths:
        return
    subprocess.Popen(["qlmanage", "-p", *paths], stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, close_fds=True)


# --- 入力方式(IME)。Windows の「IME を切る(無変換)」に当たるのは、Mac では ABC(英数)への切替 ---
_ime_saved = None  # 切る前の入力ソース(TISInputSourceRef。戻すまで保持する)


def _tis():
    import ctypes  # noqa: PLC0415

    lib = ctypes.CDLL("/System/Library/Frameworks/Carbon.framework/Carbon")
    lib.TISCopyCurrentKeyboardInputSource.restype = ctypes.c_void_p
    lib.TISCopyCurrentASCIICapableKeyboardInputSource.restype = ctypes.c_void_p
    lib.TISSelectInputSource.argtypes = [ctypes.c_void_p]
    lib.TISSelectInputSource.restype = ctypes.c_int32
    cf = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
    cf.CFRelease.argtypes = [ctypes.c_void_p]
    return lib, cf


def ime_off() -> bool:
    """入力ソースを英数(ABC)にする。切る前のものを覚えておき、ime_restore() で戻す。
    Mac の入力ソースは Windows の窓ごとの IME と違い全アプリ共通なので、戻さないと
    閉じたあとも英数のままになる。覚えるのは最初の1回だけ(連続で呼ばれても上書きしない)。"""
    global _ime_saved
    try:
        lib, cf = _tis()
        ascii_src = lib.TISCopyCurrentASCIICapableKeyboardInputSource()
        if not ascii_src:
            return False
        try:
            if _ime_saved is None:
                _ime_saved = lib.TISCopyCurrentKeyboardInputSource()
            return lib.TISSelectInputSource(ascii_src) == 0
        finally:
            cf.CFRelease(ascii_src)
    except Exception:  # noqa: BLE001  入力方式を切れなくても使える
        return False


def ime_restore() -> bool:
    """ime_off() の前の入力ソースへ戻す。覚えていなければ何もしない。"""
    global _ime_saved
    saved, _ime_saved = _ime_saved, None
    if not saved:
        return False
    try:
        lib, cf = _tis()
        try:
            return lib.TISSelectInputSource(saved) == 0
        finally:
            cf.CFRelease(saved)
    except Exception:  # noqa: BLE001
        return False


# ---------------------------------------------------------------
# Dock のアイコンをあっふの絵にする
# ---------------------------------------------------------------
# python で起動すると Dock には Python のロケットが出る。起動したあと、アプリのアイコンを
# あっふの絵(affx_icon、Windows と同じドット明朝)に差し替える。Mac のアイコンらしく
# 角を丸め、周りに余白を取る(1024 の枠に 824 の本体)。
def dock_icon_png(size: int = 512) -> bytes:
    """角丸のアイコンを PNG のバイト列で返す(Qt だけで描く。QApplication が要る)。"""
    from PySide6.QtCore import QBuffer, QIODevice, QRectF, Qt  # noqa: PLC0415
    from PySide6.QtGui import QColor, QImage, QPainter, QPainterPath  # noqa: PLC0415

    import affx_icon  # noqa: PLC0415

    image = QImage(size, size, QImage.Format_ARGB32)
    image.fill(Qt.transparent)
    body = size * 824 / 1024
    off = (size - body) / 2
    radius = body * 0.225
    painter = QPainter(image)
    painter.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
    path = QPainterPath()
    path.addRoundedRect(QRectF(off, off, body, body), radius, radius)
    painter.setClipPath(path)
    painter.fillRect(QRectF(off, off, body, body), QColor("white"))
    painter.drawPixmap(int(off), int(off), affx_icon.render(int(body)))
    painter.end()
    buffer = QBuffer()
    buffer.open(QIODevice.WriteOnly)
    image.save(buffer, "PNG")
    return bytes(buffer.data())


def set_dock_icon() -> bool:
    """Dock のアイコンをあっふの絵にする。できなければ False(Python のままでも使える)。"""
    try:
        from AppKit import NSApplication, NSImage  # noqa: PLC0415
        from Foundation import NSData  # noqa: PLC0415

        data = dock_icon_png()
        image = NSImage.alloc().initWithData_(NSData.dataWithBytes_length_(data, len(data)))
        if image is None:
            return False
        NSApplication.sharedApplication().setApplicationIconImage_(image)
        return True
    except Exception:  # noqa: BLE001
        return False
