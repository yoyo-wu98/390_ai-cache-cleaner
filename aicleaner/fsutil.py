"""文件系统工具：统计大小、安全删除、移到回收站。

所有遍历都不会跟随符号链接 / 目录联接（junction），删除时只删链接本身，
避免误删链接指向的其他盘数据。
"""
import ctypes
import os
import stat
import time
import uuid
from urllib.parse import quote_from_bytes

from . import paths

REPARSE = 0x400  # FILE_ATTRIBUTE_REPARSE_POINT


def format_size(n):
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(n) < 1024 or unit == "TB":
            return f"{n:.1f} {unit}" if unit != "B" else f"{n} B"
        n /= 1024


def _link_stat(st):
    return stat.S_ISLNK(st.st_mode) or bool(getattr(st, "st_file_attributes", 0) & REPARSE)


def is_link(entry_or_path):
    """是否为符号链接或目录联接。接受 os.DirEntry 或路径字符串。"""
    try:
        if isinstance(entry_or_path, os.DirEntry):
            if entry_or_path.is_symlink():
                return True
            st = entry_or_path.stat(follow_symlinks=False)
        else:
            st = os.lstat(entry_or_path)
        return _link_stat(st)
    except OSError:
        return True


class SkipPaths(frozenset):
    """可跨多次 walk 复用；只有直接父目录需要逐个比较子项。"""
    def __init__(self, keys):
        self.parents = {os.path.dirname(k) for k in self}


def walk(path, on_file=None, skip=None, on_dir=None, *, strict=False, exclude=None):
    """统计 path 的大小。返回 (字节数, 文件数, 最新修改时间)。

    on_file(path, size, mtime, depth)：每个文件的回调，depth 为相对 path 的层级（直接子文件为 1）。
    skip：路径键集合，命中的子路径整体跳过（不计入）。
    on_dir(path)：对子目录返回 False 时跳过该子树。
    strict：整项清理前遇到无法盘点的内容时抛出异常，避免遗漏保护项。
    exclude(name)：在获取元数据前排除受保护的子项。
    """
    path = os.path.abspath(path)
    try:
        st = os.lstat(path)
    except OSError:
        if strict:
            raise
        return 0, 0, 0
    if not stat.S_ISDIR(st.st_mode):
        if on_file:
            on_file(path, st.st_size, st.st_mtime, 0)
        return st.st_size, 1, st.st_mtime
    if _link_stat(st):
        return 0, 0, st.st_mtime
    if skip and not isinstance(skip, SkipPaths):
        skip = SkipPaths(skip)
    # 最新时间只看文件：目录时间会因为新建、复制而变化，不可靠；空目录才用目录自身的时间
    total, count, newest = 0, 0, 0
    stack = [(path, 0)]
    while stack:
        cur, depth = stack.pop()
        check_skip = skip and os.path.normcase(cur) in skip.parents
        try:
            it = os.scandir(cur)
        except OSError:
            if strict:
                raise
            continue
        with it:
            for e in it:
                if exclude and exclude(e.name):
                    continue
                if check_skip and os.path.normcase(e.path) in skip:
                    continue
                try:
                    if e.is_dir(follow_symlinks=False):
                        if os.name == "nt" and is_link(e):
                            continue
                        if on_dir and on_dir(e.path) is False:
                            continue
                        stack.append((e.path, depth + 1))
                    else:
                        s = e.stat(follow_symlinks=False)
                        total += s.st_size
                        count += 1
                        if s.st_mtime > newest:
                            newest = s.st_mtime
                        if on_file:
                            on_file(e.path, s.st_size, s.st_mtime, depth + 1)
                except OSError:
                    if strict:
                        raise
                    continue
    return total, count, newest if count else st.st_mtime


def list_dir(path):
    if is_link(path):
        return []
    try:
        with os.scandir(path) as it:
            return list(it)
    except OSError:
        return []


# ---------------------------------------------------------------- 删除

class Result:
    def __init__(self):
        self.freed = 0
        self.removed = 0
        self.failed = 0
        self.errors = []

    def error(self, path, exc):
        self.failed += 1
        if len(self.errors) < 8:
            self.errors.append(f"{path}: {exc.__class__.__name__} {getattr(exc, 'strerror', '') or exc}")


def _remove(path, op):
    try:
        op(path)
    except PermissionError:
        st = os.lstat(path)
        if _link_stat(st):
            raise
        mode = st.st_mode | stat.S_IWUSR
        if os.chmod in os.supports_follow_symlinks:
            os.chmod(path, mode, follow_symlinks=False)
        else:
            os.chmod(path, mode)
        op(path)


def _unlink(path):
    _remove(path, os.unlink)


def _rmdir(path):
    _remove(path, os.rmdir)


def delete_file(path, size, res):
    try:
        _unlink(path)
        res.freed += size
        res.removed += 1
    except FileNotFoundError:
        pass
    except OSError as exc:
        res.error(path, exc)


def delete_tree(path, res):
    """永久删除文件或目录。链接只删除链接本身。"""
    if path:
        path = os.path.normpath(path)  # 末尾分隔符会令 POSIX lstat 跟随目录链接
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return
    except OSError as exc:
        res.error(path, exc)
        return
    if not stat.S_ISDIR(st.st_mode):  # 含 POSIX 文件链接和目录链接，始终 unlink
        delete_file(path, st.st_size, res)
        return
    if _link_stat(st):  # Windows junction 只能移除联接本身
        try:
            _rmdir(path)
            res.removed += 1
        except OSError as exc:
            res.error(path, exc)
        return
    # 后序遍历：先删内容，再删目录
    stack = [(path, False)]
    while stack:
        cur, visited = stack.pop()
        if visited:
            try:
                _rmdir(cur)
            except OSError as exc:
                if not isinstance(exc, FileNotFoundError) and not _nonempty(cur):
                    # 目录里还有被占用的文件时，里面的文件已经记过错，这里不再重复
                    res.error(cur, exc)
            continue
        stack.append((cur, True))
        for e in list_dir(cur):
            try:
                s = e.stat(follow_symlinks=False)
                if stat.S_ISDIR(s.st_mode):
                    if _link_stat(s):
                        _rmdir(e.path)
                        res.removed += 1
                    else:
                        stack.append((e.path, False))
                else:
                    delete_file(e.path, s.st_size, res)
            except OSError as exc:
                res.error(e.path, exc)


def _nonempty(path):
    try:
        with os.scandir(path) as it:
            return any(True for _ in it)
    except OSError:
        return False


def prune_empty_dirs(root, keep_root=True, preserve=None):
    """自底向上删除 root 下的空目录。"""
    if root:
        root = os.path.normpath(root)
    if is_link(root) or (preserve and preserve(root)):
        return
    dirs = []
    stack = [root]
    while stack:
        cur = stack.pop()
        dirs.append(cur)
        for e in list_dir(cur):
            if (e.is_dir(follow_symlinks=False) and not is_link(e)
                    and not (preserve and preserve(e.path))):
                stack.append(e.path)
    for d in reversed(dirs):
        if keep_root and d == root:
            continue
        try:
            os.rmdir(d)
        except OSError:
            pass


# ---------------------------------------------------------------- 回收站

if os.name == "nt":
    from ctypes import wintypes

    class _SHFILEOPSTRUCTW(ctypes.Structure):
        _fields_ = [
            ("hwnd", wintypes.HWND),
            ("wFunc", wintypes.UINT),
            ("pFrom", ctypes.c_void_p),
            ("pTo", ctypes.c_void_p),
            ("fFlags", ctypes.c_uint16),
            ("fAnyOperationsAborted", wintypes.BOOL),
            ("hNameMappings", ctypes.c_void_p),
            ("lpszProgressTitle", wintypes.LPCWSTR),
        ]

    _FO_DELETE = 3
    _FLAGS = 0x0040 | 0x0010 | 0x0004 | 0x0400 | 0x4000  # 可撤销|不确认|静默|不弹错误|放不进回收站时提醒
else:
    _libc = ctypes.CDLL(None, use_errno=True)
    if hasattr(_libc, "renamex_np"):
        _libc.renamex_np.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint]
        _libc.renamex_np.restype = ctypes.c_int
    if hasattr(_libc, "renameat2"):
        _libc.renameat2.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
        _libc.renameat2.restype = ctypes.c_int


def _shell_delete(chunk):
    # create_unicode_buffer 另补一个 NUL；让 ctypes 按 UTF-16 计算非 BMP 字符的长度。
    buf = ctypes.create_unicode_buffer("\0".join(os.path.abspath(p) for p, _ in chunk) + "\0")
    op = _SHFILEOPSTRUCTW()
    op.wFunc = _FO_DELETE
    op.pFrom = ctypes.cast(buf, ctypes.c_void_p)
    op.fFlags = _FLAGS
    return ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))


def _recycle_windows(items, res, batch):
    for i in range(0, len(items), batch):
        chunk = items[i:i + batch]
        code = _shell_delete(chunk)
        for p, size in chunk:
            if not os.path.lexists(p):
                res.freed += size
                res.removed += 1
            elif len(chunk) > 1:
                _recycle_windows([(p, size)], res, 1)
            else:
                res.error(p, OSError(f"回收站操作未完成（代码 {code:#x}，可能文件被占用）"))


def _trash_dirs():
    fake = os.environ.get("AICLEAN_FAKE_ROOT")
    # 只有 Linux 需要 files/info 两层；模拟 Windows 时也只使用隔离目录。
    flat = paths.platform_name() != "linux"
    if fake:
        root = os.path.abspath(os.path.join(fake, "Trash"))
    else:
        root = paths.expand_one("~/.Trash" if flat else "%APP_LOCAL%/Trash")
    files = root if flat else os.path.join(root, "files")
    info = None if flat else os.path.join(root, "info")
    for d in (root,) if flat else (root, files, info):
        os.makedirs(d, mode=0o700, exist_ok=True)
        if is_link(d):
            raise OSError(f"回收站目录不能是链接：{d}")
    return files, info


def _rename_exclusive(src, dst):
    """不跟随链接，不覆盖重名项；跨卷或不支持安全重命名时保留源文件。"""
    if os.name == "nt":
        # Windows 的 rename 在目标已存在时直接失败，不会覆盖。
        return os.rename(src, dst)
    a, b = os.fsencode(src), os.fsencode(dst)
    if b"\0" in a or b"\0" in b:
        raise OSError("路径包含 NUL")
    if hasattr(_libc, "renamex_np"):
        rc = _libc.renamex_np(a, b, 0x4)  # macOS RENAME_EXCL
    elif hasattr(_libc, "renameat2"):
        rc = _libc.renameat2(-100, a, -100, b, 1)  # Linux AT_FDCWD, RENAME_NOREPLACE
    else:
        raise OSError("当前系统不支持防覆盖重命名")
    if rc:
        err = ctypes.get_errno()
        raise OSError(err, os.strerror(err), dst)


def _trash_one(src, files, info):
    # FreeDesktop Trash 1.0 §6：先独占创建 .trashinfo；移动失败只撤销本次创建的记录。
    original = os.path.basename(src)
    for attempt in range(10):
        name = original if not attempt else uuid.uuid4().hex[:12] + "-" + original
        if len(os.fsencode(name)) > 245:  # 给 .trashinfo 留出空间
            name = uuid.uuid4().hex
        if info:
            meta = os.path.join(info, name + ".trashinfo")
            try:
                stream = open(meta, "x", encoding="utf-8")
            except FileExistsError:
                continue
        try:
            if info:
                with stream:
                    path = quote_from_bytes(os.fsencode(src))
                    date = time.strftime("%Y-%m-%dT%H:%M:%S")
                    stream.write(f"[Trash Info]\nPath={path}\nDeletionDate={date}\n")
            _rename_exclusive(src, os.path.join(files, name))
            return
        except OSError as exc:
            if info:
                os.unlink(meta)
            if not isinstance(exc, FileExistsError):
                raise
    raise FileExistsError(f"回收站内无法分配唯一名称：{original}")


def recycle(items, res, batch=100):
    """把 [(path, size)] 移到回收站；失败不降级为永久删除。"""
    if not items:
        return
    if os.name == "nt" and not os.getenv("AICLEAN_FAKE_ROOT"):
        return _recycle_windows(items, res, batch)
    try:
        files, info = _trash_dirs()
    except OSError as exc:
        for p, _ in items:
            res.error(p, exc)
        return
    for p, size in items:
        try:
            _trash_one(os.path.abspath(p), files, info)
            res.freed += size
            res.removed += 1
        except OSError as exc:
            res.error(p, exc)


def age_days(mtime, now=None):
    return ((now or time.time()) - mtime) / 86400
