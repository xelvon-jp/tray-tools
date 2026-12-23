# filer_shell.py
# あっふ(filer.py)が使う Win32 の呼び出し。ctypes だけで書き、COM は使わない。
#
# - ファイルのコピー/移動/削除 … SHFileOperationW。COM(IFileOperation)ではないので、
#   CLAUDE.md の「COM ポインタの寿命で落ちる」類の罠を持ち込まない。上書きの確認や
#   進捗の窓、ごみ箱・元に戻す(FOF_ALLOWUNDO)は Windows 標準のものがそのまま出る。
# - デスクトップのパス … SHGetKnownFolderPath(返ってきた文字列は CoTaskMemFree で返す)。
#   OneDrive にデスクトップを移している PC では %USERPROFILE%\Desktop ではないため。
# - ドライブ一覧 … GetLogicalDrives / GetDriveTypeW / GetVolumeInformationW。
#
# ctypes は argtypes / restype を必ず指定する(64bit でハンドルやポインタが int に
# 切り詰められて落ちる。CLAUDE.md)。
import ctypes
import os
import string
import threading
import time
from ctypes import wintypes

import filer_core


def is_network_path(path) -> bool:
    """ネットワークの場所(UNC、またはネットワークドライブ)かどうか。

    フォルダの自動監視の間隔を空ける判定に使う。ドライブ種別の取得は
    軽いが、呼び出し側ではドライブごとに覚えて毎回は呼ばないこと。"""
    try:
        if not path:
            return False
        if str(path).startswith("\\\\"):
            return True
        root = os.path.splitdrive(os.path.abspath(str(path)))[0] + "\\"
        if not root.strip("\\"):
            return False
        # 専用の WinDLL から取る(共有の関数オブジェクトに署名を書くと、
        # 他モジュールの同じ関数の署名と取り合いになるため)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.GetDriveTypeW.argtypes = [wintypes.LPCWSTR]
        kernel32.GetDriveTypeW.restype = ctypes.c_uint
        return kernel32.GetDriveTypeW(root) == 4  # DRIVE_REMOTE
    except Exception:  # noqa: BLE001  判定できなければローカルとして扱う
        return False

# ---------------------------------------------------------------
# SHFileOperationW
# ---------------------------------------------------------------
FO_MOVE = 0x0001
FO_COPY = 0x0002
FO_DELETE = 0x0003

FOF_MULTIDESTFILES = 0x0001
FOF_SILENT = 0x0004
FOF_RENAMEONCOLLISION = 0x0008
FOF_NOCONFIRMATION = 0x0010
FOF_ALLOWUNDO = 0x0040
FOF_NOCONFIRMMKDIR = 0x0200
FOF_NOERRORUI = 0x0400
FOF_WANTNUKEWARNING = 0x4000


class SHFILEOPSTRUCTW(ctypes.Structure):
    _fields_ = [
        ("hwnd", wintypes.HWND),
        ("wFunc", wintypes.UINT),
        # pFrom/pTo は NUL 区切り・末尾 NUL 2つの文字列。c_wchar_p だと最初の NUL で
        # 切れたものとして扱われかねないので、自前で確保したバッファを指す void* にする。
        ("pFrom", ctypes.c_void_p),
        ("pTo", ctypes.c_void_p),
        ("fFlags", wintypes.WORD),
        ("fAnyOperationsAborted", wintypes.BOOL),
        ("hNameMappings", ctypes.c_void_p),
        ("lpszProgressTitle", wintypes.LPCWSTR),
    ]


_shell32 = ctypes.WinDLL("shell32", use_last_error=True)
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_ole32 = ctypes.WinDLL("ole32")

_SHFileOperationW = _shell32.SHFileOperationW
_SHFileOperationW.argtypes = [ctypes.POINTER(SHFILEOPSTRUCTW)]
_SHFileOperationW.restype = ctypes.c_int


def _wide_buffer(text: str):
    """埋め込み NUL ごと UTF-16 のバッファへ写す(create_unicode_buffer に文字列を
    渡すと、作り方によっては最初の NUL で切れるので、長さを決めてから中身を入れる)。"""
    buf = ctypes.create_unicode_buffer(len(text) + 1)
    for index, ch in enumerate(text):
        buf[index] = ch
    return buf


def file_operation(func: int, sources, dest: str = None, hwnd: int = 0, flags: int = 0,
                   dests=None):
    """SHFileOperationW を呼ぶ。(戻り値, ユーザーが中断したか) を返す。

    戻り値 0 が成功。0 以外は SHFileOperation 固有のエラーコード(DE_*)のことが多く、
    GetLastError とは別物なので、呼ぶ側では数値をそのまま見せる。
    sources は絶対パスの並び(相対パスは SHFileOperation がカレントで解決してしまう)。
    dests を渡すと FOF_MULTIDESTFILES: sources と1対1の宛先フルパスの並びで、
    名前を変えた複写ができる(dest より優先)。"""
    sources = [os.path.abspath(p) for p in sources]
    if not sources:
        return 0, False
    src_buf = _wide_buffer(filer_core.double_null_join(sources))
    if dests is not None:
        dst_buf = _wide_buffer(filer_core.double_null_join(
            [os.path.abspath(d) for d in dests]))
        flags |= FOF_MULTIDESTFILES
    else:
        dst_buf = _wide_buffer(filer_core.double_null_join([os.path.abspath(dest)])) if dest else None
    op = SHFILEOPSTRUCTW()
    op.hwnd = wintypes.HWND(hwnd or 0)
    op.wFunc = func
    op.pFrom = ctypes.cast(src_buf, ctypes.c_void_p)
    op.pTo = ctypes.cast(dst_buf, ctypes.c_void_p) if dst_buf is not None else None
    op.fFlags = flags
    result = _SHFileOperationW(ctypes.byref(op))
    return result, bool(op.fAnyOperationsAborted)


def copy_files(sources, dest: str, hwnd: int = 0, extra_flags: int = 0):
    """コピー。上書きの確認は Windows 標準のダイアログに任せる(FOF_NOCONFIRMATION を付けない)。"""
    return file_operation(FO_COPY, sources, dest, hwnd,
                          FOF_ALLOWUNDO | FOF_NOCONFIRMMKDIR | extra_flags)


def copy_files_named(sources, dests, hwnd: int = 0, extra_flags: int = 0):
    """名前を変えたコピー。dests は sources と1対1の宛先フルパス。
    衝突時の扱いは copy_files と同じく Windows 標準のダイアログに任せる。"""
    return file_operation(FO_COPY, sources, hwnd=hwnd,
                          flags=FOF_ALLOWUNDO | FOF_NOCONFIRMMKDIR | extra_flags,
                          dests=dests)


def move_files_named(sources, dests, hwnd: int = 0, extra_flags: int = 0):
    """名前を変えた移動。dests は sources と1対1の宛先フルパス。"""
    return file_operation(FO_MOVE, sources, hwnd=hwnd,
                          flags=FOF_ALLOWUNDO | FOF_NOCONFIRMMKDIR | extra_flags,
                          dests=dests)


def move_files(sources, dest: str, hwnd: int = 0, extra_flags: int = 0):
    return file_operation(FO_MOVE, sources, dest, hwnd,
                          FOF_ALLOWUNDO | FOF_NOCONFIRMMKDIR | extra_flags)


def delete_files(sources, hwnd: int = 0, permanent: bool = False, extra_flags: int = 0):
    """削除。確認はファイラ側で済ませているので、Windows 側の確認は出さない
    (FOF_NOCONFIRMATION。二度聞かれると、あふｗの指の流れが止まる)。

    ごみ箱へ送る(permanent=False)とき、ごみ箱が使えない場所(ネットワーク等)では
    Windows が黙って完全削除に切り替えうる。FOF_WANTNUKEWARNING でそのときだけ警告を出させる。"""
    flags = FOF_NOCONFIRMATION | extra_flags
    if not permanent:
        flags |= FOF_ALLOWUNDO | FOF_WANTNUKEWARNING
    return file_operation(FO_DELETE, sources, None, hwnd, flags)


# ---------------------------------------------------------------
# ファイル情報の編集(R): 名前・更新日時・属性
# ---------------------------------------------------------------
_SetFileAttributesW = _kernel32.SetFileAttributesW
_SetFileAttributesW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD]
_SetFileAttributesW.restype = wintypes.BOOL


def set_attributes(path: str, attrs: int) -> None:
    """属性を設定する。失敗したら OSError。"""
    if not _SetFileAttributesW(path, attrs or filer_core.FILE_ATTRIBUTE_NORMAL):
        raise ctypes.WinError(ctypes.get_last_error())


def current_attributes(path: str) -> int:
    return int(getattr(os.stat(path, follow_symlinks=False), "st_file_attributes", 0))


def _rename(old_path: str, new_path: str) -> None:
    """改名。大文字小文字だけの違い(a.txt → A.TXT)も通す。

    Windows は大小を区別しないので「同じ名前」だが、MoveFileEx(os.rename)は大小だけの
    改名をそのまま受け付ける。念のため、受け付けたのに名前が変わっていなかったら、
    一時的な名前を経由してやり直す。"""
    os.rename(old_path, new_path)
    folder = os.path.dirname(new_path)
    wanted = os.path.basename(new_path)
    try:
        names = os.listdir(folder)
    except OSError:
        return
    if wanted in names:
        return
    temp = new_path + ".filer-rename"
    current = next((n for n in names if n.casefold() == wanted.casefold()), None)
    if current is None:
        return
    os.rename(os.path.join(folder, current), temp)
    os.rename(temp, new_path)


def apply_file_info(folder: str, plan: dict) -> str:
    """plan(filer_core.plan_file_info の形)を実際のファイルに当てる。新しいパスを返す。

    順番に意味がある。読み込み専用のファイルは日時を変えられない(名前は変えられるが、
    ネットワーク先では断られることがある)ので、先に読み込み専用を外し、名前・日時を
    変えてから、最後に属性を決める(元が読み込み専用で属性を変えないなら元に戻す)。
    失敗したら OSError(途中まで当たっている場合がある。呼ぶ側は読み直して見せる)。"""
    path = os.path.join(folder, plan["old"])
    attrs = current_attributes(path)
    readonly = bool(attrs & filer_core.ATTR_FLAGS["readonly"])
    needs_write = "new" in plan or "mtime" in plan
    final_attrs = plan.get("attrs")
    if readonly and needs_write:
        set_attributes(path, (attrs & filer_core.SETTABLE_ATTRS)
                       & ~filer_core.ATTR_FLAGS["readonly"])
        if final_attrs is None:
            final_attrs = attrs & filer_core.SETTABLE_ATTRS   # 読み込み専用を戻す
    try:
        if "new" in plan:
            new_path = os.path.join(folder, plan["new"])
            _rename(path, new_path)
            path = new_path
        if "mtime" in plan:
            # アクセス日時は今の値のまま、更新日時だけを変える。フォルダも同じ呼び方で通る。
            st = os.stat(path)
            os.utime(path, (st.st_atime, plan["mtime"]))
    except OSError:
        # 外した読み込み専用を戻してから知らせる(戻せなくても元の失敗を優先して伝える)。
        if readonly and needs_write:
            try:
                set_attributes(path, attrs & filer_core.SETTABLE_ATTRS)
            except OSError:
                pass
        raise
    if final_attrs is not None:
        set_attributes(path, final_attrs)
    return path


# ---------------------------------------------------------------
# 既知フォルダ(デスクトップ)
# ---------------------------------------------------------------
class GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]


def _guid(text: str) -> GUID:
    import uuid

    raw = uuid.UUID(text).bytes_le
    return GUID.from_buffer_copy(raw)


FOLDERID_DESKTOP = "{B4BFCC3A-DB2C-424C-B029-7FE99A87C641}"

_SHGetKnownFolderPath = _shell32.SHGetKnownFolderPath
_SHGetKnownFolderPath.argtypes = [
    ctypes.POINTER(GUID), wintypes.DWORD, wintypes.HANDLE, ctypes.POINTER(ctypes.c_void_p)]
_SHGetKnownFolderPath.restype = ctypes.c_long  # HRESULT

_CoTaskMemFree = _ole32.CoTaskMemFree
_CoTaskMemFree.argtypes = [ctypes.c_void_p]
_CoTaskMemFree.restype = None


def known_folder(folder_id: str = FOLDERID_DESKTOP):
    """既知フォルダのパス。取れなければ None。"""
    ptr = ctypes.c_void_p()
    guid = _guid(folder_id)
    hr = _SHGetKnownFolderPath(ctypes.byref(guid), 0, None, ctypes.byref(ptr))
    try:
        if hr != 0 or not ptr.value:
            return None
        return ctypes.wstring_at(ptr.value)
    finally:
        if ptr.value:
            _CoTaskMemFree(ptr)


def desktop_path() -> str:
    return known_folder(FOLDERID_DESKTOP) or os.path.join(os.path.expanduser("~"), "Desktop")


# ---------------------------------------------------------------
# ドライブ
# ---------------------------------------------------------------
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

_GetLogicalDrives = _kernel32.GetLogicalDrives
_GetLogicalDrives.argtypes = []
_GetLogicalDrives.restype = wintypes.DWORD

_GetDriveTypeW = _kernel32.GetDriveTypeW
_GetDriveTypeW.argtypes = [wintypes.LPCWSTR]
_GetDriveTypeW.restype = wintypes.UINT

_GetVolumeInformationW = _kernel32.GetVolumeInformationW
_GetVolumeInformationW.argtypes = [
    wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD,
    ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(wintypes.DWORD),
    ctypes.POINTER(wintypes.DWORD), wintypes.LPWSTR, wintypes.DWORD]
_GetVolumeInformationW.restype = wintypes.BOOL

# 「ディスクを挿入してください」の窓を出させない。媒体の無いドライブのラベルを
# 読みにいったときに、ファイラの操作がシステムのダイアログで止まるのを防ぐ。
SEM_FAILCRITICALERRORS = 0x0001
_SetThreadErrorMode = _kernel32.SetThreadErrorMode
_SetThreadErrorMode.argtypes = [wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
_SetThreadErrorMode.restype = wintypes.BOOL


def drive_type(root: str) -> int:
    return int(_GetDriveTypeW(root))


def _volume_label(root: str):
    old = wintypes.DWORD()
    _SetThreadErrorMode(SEM_FAILCRITICALERRORS, ctypes.byref(old))
    buf = ctypes.create_unicode_buffer(261)
    ok = _GetVolumeInformationW(root, buf, 261, None, None, None, None, 0)
    return buf.value if ok else None


_GetDiskFreeSpaceExW = _kernel32.GetDiskFreeSpaceExW
_GetDiskFreeSpaceExW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_ulonglong),
                                 ctypes.POINTER(ctypes.c_ulonglong),
                                 ctypes.POINTER(ctypes.c_ulonglong)]
_GetDiskFreeSpaceExW.restype = wintypes.BOOL


class SHFILEINFOW(ctypes.Structure):
    _fields_ = [
        ("hIcon", wintypes.HICON),
        ("iIcon", ctypes.c_int),
        ("dwAttributes", wintypes.DWORD),
        ("szDisplayName", wintypes.WCHAR * 260),
        ("szTypeName", wintypes.WCHAR * 80),
    ]


SHGFI_TYPENAME = 0x000000400
SHGFI_USEFILEATTRIBUTES = 0x000000010
_SHGetFileInfoW = _shell32.SHGetFileInfoW
_SHGetFileInfoW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(SHFILEINFOW),
                            wintypes.UINT, wintypes.UINT]
_SHGetFileInfoW.restype = ctypes.c_size_t


def file_type_name(name: str, is_dir: bool = False) -> str:
    """エクスプローラの「種類」の名前(テキスト ドキュメント など)。取れなければ ""。

    SHGFI_USEFILEATTRIBUTES で名前(拡張子)だけから引くので、ディスクにもネットワークにも
    触らない(速く、止まらない)。アイコンは取らないので COM の後始末も要らない。"""
    info = SHFILEINFOW()
    attrs = 0x10 if is_dir else 0x80
    try:
        ok = _SHGetFileInfoW(name, attrs, ctypes.byref(info), ctypes.sizeof(info),
                             SHGFI_TYPENAME | SHGFI_USEFILEATTRIBUTES)
    except OSError:
        return ""
    return info.szTypeName if ok else ""


def disk_space(root: str):
    """(総容量, 空き容量) をバイトで。読めなければ None。UNC の根(\\\\server\\share\\)も可。

    ネットワーク越しでは止まりうるので、UI スレッドからは呼ばないこと。空きは
    「このユーザーが使える空き」(クォータを考えた値。エクスプローラと同じ)。"""
    free_to_caller = ctypes.c_ulonglong()
    total = ctypes.c_ulonglong()
    free = ctypes.c_ulonglong()
    old = wintypes.DWORD()
    _SetThreadErrorMode(SEM_FAILCRITICALERRORS, ctypes.byref(old))
    if not _GetDiskFreeSpaceExW(root, ctypes.byref(free_to_caller), ctypes.byref(total),
                                ctypes.byref(free)):
        return None
    return int(total.value), int(free_to_caller.value)


_GetDiskFreeSpaceW = _kernel32.GetDiskFreeSpaceW
_GetDiskFreeSpaceW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(wintypes.DWORD),
                               ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(wintypes.DWORD),
                               ctypes.POINTER(wintypes.DWORD)]
_GetDiskFreeSpaceW.restype = wintypes.BOOL


def cluster_size(root: str):
    """ドライブのクラスタの大きさ(バイト。セクタ/クラスタ × バイト/セクタ)。読めなければ None。

    占有合計(I)で、ファイルのサイズをこの倍数に切り上げるのに使う。UNC の根も可。
    ネットワーク越しでは止まりうるので、UI スレッドからは呼ばないこと。"""
    sectors = wintypes.DWORD()
    per_sector = wintypes.DWORD()
    free_clusters = wintypes.DWORD()
    total_clusters = wintypes.DWORD()
    old = wintypes.DWORD()
    _SetThreadErrorMode(SEM_FAILCRITICALERRORS, ctypes.byref(old))
    if not _GetDiskFreeSpaceW(root, ctypes.byref(sectors), ctypes.byref(per_sector),
                              ctypes.byref(free_clusters), ctypes.byref(total_clusters)):
        return None
    size = int(sectors.value) * int(per_sector.value)
    return size if size > 0 else None


def drive_label(root: str) -> str:
    """窓の2行目に出すドライブの名前。ボリュームラベル、無ければ種別(ローカル等)。
    UNC なら "server\\share"。止まりうるので UI スレッドからは呼ばないこと。"""
    if root.startswith("\\\\"):
        return root.strip("\\")
    try:
        label = _volume_label(root)
    except OSError:
        label = None
    if label:
        return label
    return _DRIVE_KIND.get(drive_type(root), "")


def list_drives(label_timeout: float = 1.0) -> list:
    """[(ルート "C:\\", 表示名), ...]。表示名は「C:  ラベル  [種別]」。

    ラベルの読み取りは、切断されたネットワークドライブや媒体の無いドライブで止まりうる。
    1本ずつ別スレッドで読み、全体で label_timeout 秒待っても返らなかったものは
    ラベル無しで出す(ドライブ一覧が出ないより、ラベルが欠ける方がまし)。
    ネットワークドライブは最初から読みに行かない(止まりやすい上、名前は種別で足りる)。"""
    mask = int(_GetLogicalDrives())
    roots = [f"{letter}:\\" for i, letter in enumerate(string.ascii_uppercase) if mask & (1 << i)]
    kinds = {root: drive_type(root) for root in roots}
    labels = {}

    def worker(root):
        try:
            labels[root] = _volume_label(root)
        except OSError:
            labels[root] = None

    threads = []
    for root in roots:
        if kinds[root] == DRIVE_REMOTE:
            continue
        t = threading.Thread(target=worker, args=(root,), daemon=True)
        t.start()
        threads.append(t)
    deadline = time.monotonic() + label_timeout
    for t in threads:
        t.join(timeout=max(0.0, deadline - time.monotonic()))
    result = []
    for root in roots:
        parts = [root[:2]]
        label = labels.get(root)
        if label:
            parts.append(label)
        kind = _DRIVE_KIND.get(kinds[root])
        if kind:
            parts.append(f"[{kind}]")
        result.append((root, "  ".join(parts)))
    return result


# ---------------------------------------------------------------
# タスクバーのピン留め情報(SHGetPropertyStoreForWindow)
# ---------------------------------------------------------------
# 実行中の窓をタスクバーにピン留めすると、Windows は窓のプロパティストアに
# ある Relaunch* を見て、起動コマンドとアイコンを決める。書いておかないと
# 実行ファイル(pythonw.exe)の汎用アイコンでピンが作られてしまう。
# IPropertyStore は COM だが、使うのは SetValue / Commit / Release だけで、
# ここでは vtable 経由の素通しに留める(寿命はこの呼び出しの中だけ)。
class _PROPERTYKEY(ctypes.Structure):
    # fmtid は既存の GUID(上の既知フォルダ用)を使う。_guid もそちらを使う
    # (同名の定義を足すと desktop_path 側が巻き込まれて壊れる)。
    _fields_ = [("fmtid", GUID), ("pid", wintypes.DWORD)]


_IID_IPROPERTYSTORE = "{886D8EEB-8CF2-4446-8D02-CDBA1DBDCF99}"
_APPUSERMODEL_FMTID = "{9F4C2855-9F79-4B39-A8D0-E1D42DE1D5F3}"
# System.AppUserModel の propID(Propkey.h / Microsoft Learn で確認)
_PID_RELAUNCH_COMMAND = 2
_PID_RELAUNCH_ICON = 3
_PID_RELAUNCH_NAME = 4
_PID_APP_ID = 5
_VT_LPWSTR = 31


def _vtable_func(store, index, restype, *argtypes):
    vtable = ctypes.cast(store, ctypes.POINTER(ctypes.c_void_p))[0]
    func_ptr = ctypes.cast(vtable, ctypes.POINTER(ctypes.c_void_p))[index]
    return ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)(func_ptr)


def _set_window_properties(hwnd: int, values) -> None:
    """窓のプロパティストアへ、System.AppUserModel の文字列の組
    ((propID, 文字列), ...)を書く。失敗したら例外を上げる
    (呼び出し側で握る)。"""
    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    shell32.SHGetPropertyStoreForWindow.argtypes = [
        wintypes.HWND, ctypes.c_void_p, ctypes.c_void_p]
    shell32.SHGetPropertyStoreForWindow.restype = ctypes.c_long
    iid = _guid(_IID_IPROPERTYSTORE)
    store = ctypes.c_void_p()
    hr = shell32.SHGetPropertyStoreForWindow(
        hwnd, ctypes.byref(iid), ctypes.byref(store))
    if hr != 0 or not store:
        raise OSError(f"SHGetPropertyStoreForWindow hr={hr:#x}")
    try:
        set_value = _vtable_func(
            store, 6, ctypes.c_long,
            ctypes.POINTER(_PROPERTYKEY), ctypes.c_void_p)
        commit = _vtable_func(store, 7, ctypes.c_long)
        fmtid = _guid(_APPUSERMODEL_FMTID)
        for pid, text in values:
            key = _PROPERTYKEY(fmtid, pid)
            buffer = ctypes.create_unicode_buffer(text)
            variant = (ctypes.c_ubyte * 24)()
            ctypes.cast(variant, ctypes.POINTER(wintypes.USHORT))[0] = _VT_LPWSTR
            ctypes.cast(ctypes.byref(variant, 8),
                        ctypes.POINTER(ctypes.c_void_p))[0] = \
                ctypes.addressof(buffer)
            set_value(store, ctypes.byref(key), variant)
        commit(store)
    finally:
        release = _vtable_func(store, 2, ctypes.c_ulong)
        release(store)


def assoc_app_name(name: str) -> str:
    """ファイル名の拡張子を、関連付けで開くアプリの名前(notepad.exe など)。
    exe が分からないストアアプリは表示名(フォト など)。決まっていなければ ''。"""
    ext = os.path.splitext(name)[1]
    if not ext:
        return ""
    query = ctypes.WinDLL("shlwapi").AssocQueryStringW
    query.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR,
                      wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
    query.restype = ctypes.c_long

    def ask(kind):
        size = wintypes.DWORD(1024)
        buffer = ctypes.create_unicode_buffer(size.value)
        return buffer.value if query(0, kind, ext, "open", buffer, ctypes.byref(size)) == 0 else ""

    exe = os.path.basename(ask(2))                  # ASSOCSTR_EXECUTABLE
    if exe.lower() == "openwith.exe":               # 「アプリを選んでください」の窓＝未設定
        return ""
    if exe.lower().endswith(".exe") and exe.lower() not in (
            "rundll32.exe", "dllhost.exe", "applicationframehost.exe"):
        return exe
    friendly = ask(4)                               # ASSOCSTR_FRIENDLYAPPNAME
    return friendly if "%" not in friendly else ""


def set_taskbar_identity(hwnd: int, app_id: str, command: str,
                         icon_path: str, display_name: str) -> None:
    """ピン留め用の再起動情報(アプリID・起動コマンド・アイコン・表示名)を
    窓に書く。失敗したら例外を上げる(呼び出し側で握る)。"""
    _set_window_properties(hwnd, (
        (_PID_APP_ID, app_id), (_PID_RELAUNCH_COMMAND, command),
        (_PID_RELAUNCH_ICON, f"{icon_path},0"),
        (_PID_RELAUNCH_NAME, display_name)))


def set_window_app_id(hwnd: int, app_id: str) -> None:
    """窓に AppUserModelID だけを書く。

    タスクバーはプロセスのアプリIDで窓をまとめるので、同じプロセスの
    別の窓を別アプリとして扱わせたいときに使う。
    Relaunch* は書かないので、ピン留めからの再起動は対象にしない
    (グループ分けだけが目的)。失敗したら例外を上げる(呼び出し側で握る)。"""
    _set_window_properties(hwnd, ((_PID_APP_ID, app_id),))


def _window_property(hwnd: int, pid: int) -> str:
    """窓のプロパティストアから System.AppUserModel の文字列を1つ読む。無ければ ''。
    COM の初期化は呼ぶ側で済ませておくこと(Qt のプロセスでは済んでいる)。"""
    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    shell32.SHGetPropertyStoreForWindow.argtypes = [
        wintypes.HWND, ctypes.c_void_p, ctypes.c_void_p]
    shell32.SHGetPropertyStoreForWindow.restype = ctypes.c_long
    iid = _guid(_IID_IPROPERTYSTORE)
    store = ctypes.c_void_p()
    if shell32.SHGetPropertyStoreForWindow(
            hwnd, ctypes.byref(iid), ctypes.byref(store)) != 0 or not store:
        return ""
    try:
        get_value = _vtable_func(
            store, 5, ctypes.c_long,
            ctypes.POINTER(_PROPERTYKEY), ctypes.c_void_p)
        key = _PROPERTYKEY(_guid(_APPUSERMODEL_FMTID), pid)
        variant = (ctypes.c_ubyte * 24)()
        if get_value(store, ctypes.byref(key), variant) != 0:
            return ""
        kind = ctypes.cast(variant, ctypes.POINTER(wintypes.USHORT))[0]
        text = ctypes.cast(ctypes.byref(variant, 8),
                           ctypes.POINTER(ctypes.c_void_p))[0]
        value = ctypes.wstring_at(text) if kind == _VT_LPWSTR and text else ""
        clear = ctypes.WinDLL("ole32").PropVariantClear
        clear.argtypes = [ctypes.c_void_p]
        clear(variant)
        return value
    finally:
        _vtable_func(store, 2, ctypes.c_ulong)(store)


def window_app_id(hwnd: int) -> str:
    """窓に付いている AppUserModelID。付いていなければ ''。"""
    return _window_property(hwnd, _PID_APP_ID)
