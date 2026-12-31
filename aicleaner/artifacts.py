"""显式目录的产物审计。路径只作筛选键，清理目标必须从磁盘重新识别。"""
import hashlib
import os
import re
import stat
import sys
import time
from pathlib import Path

from . import engine, fsutil, paths
from .fsutil import format_size as fmt
from .scanner import disk_info

KINDS = {"old_version": "同族旧版", "backup": "备份残留", "intermediate": "中间产物"}
_SKIP = {".git", "node_modules", ".venv", "venv", ".hg", ".svn", ".trash", "$recycle.bin"}
_CACHES = {"__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".tox", ".nox",
           ".ipynb_checkpoints", "htmlcov"}
_SYSTEM = {"system", "usr", "bin", "sbin", "etc", "library", "applications", "dev", "proc",
           "sys", "lib", "lib64", "boot", "run", "windows", "program files", "program files (x86)",
           "programdata"}
# 版本号可能是源码模块或接口的一部分，不据此判断它们可以被替代。
_SOURCE = set((".py .pyi .js .mjs .cjs .ts .jsx .tsx .vue .svelte .css .scss .less .html .htm "
               ".c .cc .cpp .h .hpp .cs .rs .go .java .kt .swift .m .mm .sh .bash .zsh .bat "
               ".ps1 .php .rb .pl .lua .r .sql .scala .dart .ipynb .proto .yaml .yml .toml").split())
_REVISION = re.compile(r"(.+)\.resolved\.([0-9]+)", re.I)
_SUFFIX = re.compile(r"(.+?)(?:[_.-](?:v|ver|rev|r)([0-9]+(?:\.[0-9]+)*)"
                     r"| \(([0-9]+)\)|[_-](old|draft|wip))", re.I)
_BACKUP = re.compile(r"(?:\.(?:bak|orig|rej|tmp|temp|part|crdownload|swp|swo|backup(?:-.*)?)|~)$", re.I)


def _protected(name):
    # 逐层识别 auth.json.bak.tmp 等多重备份，不能让后缀遮住保护名。
    while True:
        if name.lower() in _SKIP or engine.is_artifact_protected(name):
            return True
        rev = _REVISION.fullmatch(name)
        base = rev[1] if rev else _BACKUP.sub("", name)
        if base == name:
            return False
        name = base


def _contains_home(root):
    for home in (paths.home(), Path.home()):
        home = os.path.realpath(home)
        if paths.is_within(home, root):
            return True
        # macOS 的 normcase 不折叠大小写，但卷可能不区分大小写。
        if os.path.isdir(home) and os.path.samefile(home, root):
            return True
    return False


def validate_root(directory):
    """规范化后检查系统边界与模拟根；拒绝中途经由链接进入的目录。"""
    if isinstance(directory, os.PathLike):
        directory = os.fspath(directory)
    if not isinstance(directory, str) or not directory.strip() or "\0" in directory:
        raise ValueError("directory 必须是明确的目录路径")
    if directory == "~" or directory.startswith(("~/", "~" + os.sep)):
        directory = paths.home() + directory[1:]
    absolute = os.path.abspath(directory)
    try:
        real = os.path.realpath(directory, strict=True)
        if not os.path.isdir(real) or fsutil.is_link(absolute):
            raise ValueError("请选择非链接的普通目录")
    except OSError as exc:
        raise ValueError("目录不存在或不可访问") from exc
    # macOS 的 /tmp、/var 是系统别名。允许这两个前缀，不允许项目内的重定向。
    lexical = Path(absolute)
    if sys.platform == "darwin" and lexical.parts[1:2] in (("tmp",), ("var",)):
        lexical = Path("/private", *lexical.parts[1:])
    if paths.norm_key(lexical) != paths.norm_key(real):
        raise ValueError("目录路径不能穿越链接")
    outputs = os.path.join(os.path.realpath(paths.home()), "WorkBuddy")
    if paths.is_within(real.casefold(), outputs.casefold()):
        raise ValueError("WorkBuddy 用户任务成果目录不参与产物审计")
    root = Path(real)
    parts = [p.lower() for p in root.parts[1:]]
    system_parts = parts[1:] if parts[:1] == ["private"] else parts
    if (not system_parts or system_parts[0] in _SYSTEM
            or (system_parts[0] == "var" and (len(system_parts) < 3 or system_parts[1] not in {"tmp", "folders"}))
            or (len(system_parts) == 1 and system_parts[0] in {"users", "home", "tmp", "volumes"})
            or any(_protected(p) for p in parts) or _contains_home(real)):
        raise ValueError("请指定独立项目或临时目录，不能扫描系统、主目录或受保护目录")
    fake = os.getenv("AICLEAN_FAKE_ROOT")
    if fake is not None:
        boundary = os.path.realpath(fake)
        if (not fake or fsutil.is_link(fake) or not paths.is_within(real, boundary)
                or paths.norm_key(real) == paths.norm_key(boundary)
                or paths.is_within(real, os.path.join(boundary, "Trash"))):
            raise ValueError("目标必须位于模拟根目录内，且不能是模拟回收站")
    return real


def _version(number):
    # 按数字逐段比较，避免 v10 排在 v2 前面或把长文件名拼为浮点数。
    return tuple(int(part) for part in number.split("."))


def _versions(files):
    """只在同目录内推断。先选保留项，再按年龄/大小筛选，不能让过滤器改变赢家。"""
    groups, revisions = {}, {}
    reserved, replaced = set(), {}
    for name in files:
        rev = _REVISION.fullmatch(name)
        if rev:
            revisions.setdefault(rev[1], []).append((int(rev[2]), name))
            reserved.add(name)
            continue
        stem, ext = os.path.splitext(name)
        match = _SUFFIX.fullmatch(stem)
        if not match or not ext:
            continue
        reserved.add(name)
        base = match[1] + ext
        if ext.lower() in _SOURCE or _protected(base):
            continue
        # 显式版本 > 普通副本 > 草稿。无后缀的原件始终保留。
        rank = 2 if match[2] else 1 if match[3] else 0
        version = _version(match[2] or match[3] or "0")
        groups.setdefault(base, []).append((rank, version, files[name].st_mtime_ns, name))

    for base, members in groups.items():
        rank, _, newest, winner = max(members)
        if base in files:
            reserved.add(base)
            if not rank or (rank == 1 and files[base].st_mtime_ns >= newest):
                winner, rank = base, 2
        for _, _, mtime, name in members:
            if name != winner and (rank or mtime < newest):
                replaced[name] = winner
    for main, snapshots in revisions.items():
        if os.path.splitext(main)[1].lower() in _SOURCE or _protected(main):
            continue
        if main in files:
            reserved.add(main)
            winner = replaced.get(main, main)
        else:
            winner = max(snapshots, key=lambda x: (x[0], files[x[1]].st_mtime_ns, x[1]))[1]
        for _, name in snapshots:
            if name != winner:
                replaced[name] = winner
    # 同一文件不能既是保留证据又是其他族的清理对象。
    for winner in set(replaced.values()):
        replaced.pop(winner, None)
    return replaced, reserved


def _file_kind(name):
    lower = name.lower()
    if _BACKUP.search(name):
        return "backup", "临时备份或编辑器残留"
    if (lower.endswith((".pyc", ".pyo", ".log", ".patch"))
            or (lower.startswith("verification-record") and lower.endswith(".txt"))
            or lower in (".ds_store", "thumbs.db")):
        return "intermediate", "编译、日志、验证或系统临时文件"
    return None, None


def _stamp(st):
    return st.st_dev, st.st_ino, st.st_mode, st.st_size, st.st_mtime_ns, st.st_ctime_ns


def _entry_stat(entry):
    # Windows 的 DirEntry.stat 可能省略文件标识；和执行前的 lstat 使用同一个来源。
    return os.lstat(entry.path) if os.name == "nt" else entry.stat(follow_symlinks=False)


def _directory(path, st, digest):
    """整项目标必须能完整盘点；链接、保护项、不可读内容均使整个目录失去资格。"""
    total, latest = 0, None
    stack = [path]
    while stack:
        folder = stack.pop()
        if fsutil.is_link(folder):
            return None
        with os.scandir(folder) as it:
            for entry in sorted(it, key=lambda e: e.name):
                s = _entry_stat(entry)
                if fsutil.is_link(entry) or _protected(entry.name):
                    return None
                digest.update(repr((entry.path, _stamp(s))).encode())
                if stat.S_ISDIR(s.st_mode):
                    stack.append(entry.path)
                elif stat.S_ISREG(s.st_mode):
                    total += s.st_size
                    latest = s.st_mtime if latest is None else max(latest, s.st_mtime)
                else:
                    return None
    return total, latest if latest is not None else st.st_mtime


def _measure(path, st, winner=None):
    """指纹绑定目标、替代文件和目录树的身份及元数据，不读取文件内容。"""
    digest = hashlib.sha256(repr((path, _stamp(st), winner)).encode())
    if stat.S_ISDIR(st.st_mode):
        measured = _directory(path, st, digest)
        if measured is None:
            return None
        size, mtime = measured
    elif stat.S_ISREG(st.st_mode):
        size, mtime = st.st_size, st.st_mtime
    else:
        return None
    return size, mtime, digest.hexdigest()


def _entries(root, kinds, depth):
    stack = [(root, 0)]
    while stack:
        folder, level = stack.pop()
        if fsutil.is_link(folder):
            continue
        files = {}
        for e in fsutil.list_dir(folder):
            if _protected(e.name) or fsutil.is_link(e):
                continue
            try:
                st = _entry_stat(e)
            except OSError:
                continue
            if stat.S_ISREG(st.st_mode):
                files[e.name] = st
            elif stat.S_ISDIR(st.st_mode) and level < depth:
                if e.name.lower() in _CACHES:
                    if "intermediate" in kinds:
                        yield e.path, st, "intermediate", "整项缓存，按最新文件计龄", None
                else:
                    stack.append((e.path, level + 1))
        replaced, reserved = _versions(files)
        for name, st in files.items():
            winner = replaced.get(name)
            if winner:
                kind, reason = "old_version", f"已有更新版本 {winner}"
            elif name not in reserved:
                kind, reason = _file_kind(name)
            else:
                continue
            if kind in kinds:
                evidence = (os.path.join(folder, winner), _stamp(files[winner])) if winner else None
                yield os.path.join(folder, name), st, kind, reason, evidence


def _relative(path, root):
    return os.path.relpath(path, root).replace(os.sep, "/")


def _summary(items):
    def group(rows):
        total = sum(i["size_bytes"] for i in rows)
        return dict(count=len(rows), total_bytes=total, total_human=fmt(total))

    groups = {key: group([i for i in items if i["kind"] == key]) for key in KINDS}
    return dict(total_items=len(items), by_kind=groups, **group(items))


def _markdown(result):
    from .agent import _display

    s = result["summary"]
    lines = ["## 产物审计 · " + _display(result["root"]),
             f"共 {s['total_items']} 项，{s['total_human']}。按文件名和时间识别，请核实用途。"]
    for row in result["items"]:
        lines.append(f"- [{row['kind_label']}] {_display(row['rel_path'])} · {row['size_human']}"
                     f" · {row['age_days']} 天 · {_display(row['reason'])}")
    if result["omitted_items"]:
        lines.append(f"省略 {result['omitted_items']} 项；用 --limit 0 查看全部。")
    return "\n".join(lines)


def scan_artifacts(directory, *, min_age_days=7, kinds=None, min_size=0, limit=30, max_depth=6,
                   rel_paths=None):
    from . import agent

    root = validate_root(directory)
    for value, label in ((min_age_days, "min_age_days"), (limit, "limit"), (max_depth, "max_depth")):
        agent._natural(value, label)
    minimum = agent.parse_size(min_size)
    if kinds is None:
        kinds = list(KINDS)
    if (not isinstance(kinds, (tuple, list, set)) or not kinds
            or not all(isinstance(k, str) and k in KINDS for k in kinds)):
        raise ValueError("kinds 必须是非空产物分类列表")
    if rel_paths is not None and (not isinstance(rel_paths, (list, tuple)) or not rel_paths
                                  or not all(isinstance(p, str) and p for p in rel_paths)):
        raise ValueError("rel_paths 必须是非空相对路径列表")
    selected = None if rel_paths is None else set(rel_paths)
    items, now = [], time.time()
    for path, st, kind, reason, evidence in _entries(root, kinds, max_depth):
        rel = _relative(path, root)
        if selected is not None and rel not in selected:
            continue
        try:
            measured = _measure(path, st, evidence)
        except OSError:
            continue
        if measured is None:
            continue
        size, mtime, fingerprint = measured
        age = int((now - mtime) // 86400)
        floor = {".log": 3, ".patch": 7}.get(os.path.splitext(path)[1].lower(), 0)
        if age < max(min_age_days, floor) or size < minimum:
            continue
        items.append(dict(rel_path=rel, kind=kind, kind_label=KINDS[kind], size_bytes=size,
                          size_human=fmt(size), age_days=age, mtime=mtime, is_dir=stat.S_ISDIR(st.st_mode),
                          superseded_by=_relative(evidence[0], root) if evidence else None,
                          reason=reason, fingerprint=fingerprint))
    if selected is not None and len(selected) != len(items):
        raise ValueError("所选相对路径不在当前候选集中，请重新扫描")
    items.sort(key=lambda i: (-i["size_bytes"], i["rel_path"]))
    shown = items[:limit or None]
    result = dict(schema_version=agent.SCHEMA_VERSION, action="artifacts", root=root,
                  filters=dict(min_age_days=min_age_days, kinds=sorted(set(kinds)), min_size=minimum,
                               max_depth=max_depth, limit=limit),
                  summary=_summary(items), items=shown, omitted_items=len(items) - len(shown),
                  recommended_actions=[dict(id="plan_artifact_clean", requires_confirmation=True,
                                            message="复核替代文件和用途，仅为选中的相对路径生成计划。")]
                  if items else [])
    result["presentation"] = {"markdown": _markdown(result)}
    return result


def create_artifact_plan(directory, *, min_age_days=7, kinds=None, rel_paths=None, mode="recycle",
                         ttl_sec=1800, min_size=0):
    from . import agent

    if mode not in ("recycle", "delete"):
        raise ValueError("清理模式只能是 recycle 或 delete")
    agent._natural(ttl_sec, "ttl_sec")
    result = scan_artifacts(directory, min_age_days=min_age_days, kinds=kinds, min_size=min_size,
                            rel_paths=rel_paths, limit=0)
    if not result["items"]:
        raise ValueError("没有可供计划的产物")
    expected = {i["rel_path"]: {k: i[k] for k in ("kind", "fingerprint", "superseded_by")}
                for i in result["items"]}
    trash = disk_info()["trash_name"]
    warning = "永久删除，无法撤销！" if mode == "delete" else f"移入{trash}，清空后才释放空间。"
    result.update(action="plan", plan_type="artifact", dry_run=True, mode=mode, trash_name=trash,
                  warnings=[warning], rel_paths=list(expected), recommended_actions=[])
    summary = result["summary"]
    summary.update(target_count=len(expected), size_bytes=summary["total_bytes"],
                   size_human=summary["total_human"], blocked=0)
    result["presentation"]["markdown"] += f"\n\n只读计划：{warning} 请逐项核对，是否确认执行？"
    body = dict(plan_type="artifact", root=result["root"], filters=result["filters"], mode=mode,
                rel_paths=list(expected), expected=expected)
    return agent._save_plan(result, body, ttl_sec)


def revalidate(body):
    """执行前重算全部候选，逐项拦截已失效的选择，不把新出现的项加入计划。"""
    try:
        fresh = scan_artifacts(body["root"], **body["filters"])
    except (OSError, ValueError):
        return {}
    return {i["rel_path"]: i for i in fresh["items"]}


def _confirmed_path(root, row):
    """只拼接重扫结果；在每次操作前再检查父链、目标、保留证据和整项目录内容。"""
    try:
        path = os.path.join(root, *row["rel_path"].split("/"))
        parent = os.path.dirname(path)
        real_parent = os.path.realpath(parent, strict=True)
        if (not paths.is_within(real_parent, root) or fsutil.is_link(root)
                or paths.norm_key(real_parent) != paths.norm_key(parent)):
            return None
        cursor = root
        for p in Path(path).relative_to(root).parts:
            cursor = os.path.join(cursor, p)
            if _protected(p) or fsutil.is_link(cursor):
                return None
        st = os.lstat(path)
        evidence = None
        if row["kind"] == "old_version":
            winner = os.path.join(root, *row["superseded_by"].split("/"))
            if os.path.dirname(winner) != parent or winner == path or fsutil.is_link(winner):
                return None
            kept = os.lstat(winner)
            if not stat.S_ISREG(kept.st_mode):
                return None
            evidence = winner, _stamp(kept)
        measured = _measure(path, st, evidence)
        if measured and measured[2] == row["fingerprint"]:
            return path
    except (OSError, ValueError):
        return None


def execute(body, current):
    mode, items = body["mode"], []
    for rel in body["rel_paths"]:
        row, expected = current.get(rel), body["expected"][rel]
        res, path = fsutil.Result(), None
        if row and all(row[k] == v for k, v in expected.items()):
            path = _confirmed_path(body["root"], row)
        if path:
            if mode == "recycle":
                fsutil.recycle([(path, row["size_bytes"])], res)
            elif row["is_dir"]:
                fsutil.delete_tree(path, res)
            else:
                fsutil.delete_file(path, row["size_bytes"], res)
        items.append(dict(id=expected["kind"], name=rel, rel_path=rel, freed=res.freed, removed=res.removed,
                          failed=res.failed, blocked=int(not path), errors=res.errors))
    return dict(mode=mode, items=items, freed=sum(i["freed"] for i in items),
                failed=sum(i["failed"] for i in items))
