"""规则执行：把一条规则展开成具体的“清理单元”，扫描和清理共用同一套逻辑。"""
import fnmatch
import heapq
import os
import re
import time
from itertools import chain

from . import fsutil, paths
from .rules import AGE_STEPS, CODEX_PROTECTED_GLOBS, PROTECTED_NAMES, RULE_MAP, TOOL_PROTECTED_NAMES

# 名称-版本号：2.1.304、app-1.2.3、github.copilot-1.388.0、chromium-1140、win64-131.0.6778.204
_VERSION_RE = re.compile(r"^(?P<name>.*?)[-_@]?v?(?P<ver>\d+(?:\.\d+)+|\d{3,})(?P<suffix>[-_.+][A-Za-z0-9_.\-+]*)?$")
_PRERELEASE = re.compile(r"[-_.](?:alpha|beta|rc|pre|preview|dev|nightly|canary)(?=[-_.+\d]|$)", re.I)


def parse_version(name, *, sort_key=False):
    """默认保留 (名称, 数字元组) 接口；排序时只在同版本号内优先稳定版。"""
    m = _VERSION_RE.match(name)
    if not m:
        return None
    nums = tuple(map(int, m.group("ver").split(".")))
    suffix = (m.group("suffix") or "").partition("+")[0]
    key = (nums, not _PRERELEASE.search(suffix)) if sort_key else nums
    return m.group("name").lower(), key


def _match(name, patterns):
    return any(fnmatch.fnmatch(name.lower(), p.lower()) for p in patterns)


def is_codex_protected(path):
    """Codex 的数据库、认证、配置和记忆即使嵌套在快照中也必须保留。"""
    name = os.path.basename(path).lower()
    return name in ("auth.json", "config.toml") or _match(name, CODEX_PROTECTED_GLOBS)


def is_artifact_protected(path):
    return os.path.basename(path).lower() in PROTECTED_NAMES or is_codex_protected(path)


def is_brain_transcript(path):
    name = os.path.basename(path).lower()
    return name.startswith("transcript") and name.endswith(".jsonl")


def is_protected(rule, path):
    name = os.path.basename(path).lower()
    if name in TOOL_PROTECTED_NAMES.get(rule.tool, ()) or (rule.category == "session" and name in rule.exclude):
        return True
    if rule.category == "artifact":
        return is_artifact_protected(path) or (rule.tool == "antigravity" and is_brain_transcript(path))
    return name in PROTECTED_NAMES or (rule.tool == "codex" and is_codex_protected(path))


class Unit:
    """一个清理单元。kind: entry 整项 / files 逐个文件筛选 / keep 只统计不清理。"""
    __slots__ = ("path", "kind")

    def __init__(self, path, kind):
        self.path, self.kind = path, kind


def expand_roots(rule):
    roots = []
    seen = set()
    for pat in rule.paths:
        for p in paths.expand(pat):
            k = paths.norm_key(p)
            if k not in seen:
                seen.add(k)
                roots.append(p)
    return roots


def _old_revisions(roots):
    """通配符只划定覆盖范围；目录、非数字修订和无主文档时的最后一份都不能删。"""
    families = {}
    for path in roots:
        main, _, number = path.rpartition(".resolved.")
        if (main and number.isascii() and number.isdigit() and not is_artifact_protected(main)
                and not fsutil.is_link(path) and os.path.isfile(path)):
            families.setdefault(main, []).append((int(number), path))
    for main, versions in families.items():
        if fsutil.is_link(main) or not os.path.isfile(main):
            versions.remove(max(versions))
        for _, path in versions:
            yield path


def units(rule, roots=None):
    """返回 (units, covered)。covered 是本规则统计范围内的路径（用于避免重复统计）。"""
    out, covered = [], []
    excluded = {x.lower() for x in rule.exclude}
    if roots is None:
        roots = expand_roots(rule)
    if rule.id == "ag_artifact_revs":
        old = set(_old_revisions(roots))
        return [Unit(p, "entry" if p in old else "keep") for p in roots], roots
    for root in roots:
        is_dir = not fsutil.is_link(root) and os.path.isdir(root)
        protected = is_protected(rule, root)
        # DSH 的通配符也会直接命中平铺的普通附件；固定产物目录不能被文件或链接替代。
        if (rule.category == "artifact" and not is_dir
                and not (rule.id == "dsh_attachments" and not fsutil.is_link(root) and os.path.isfile(root))):
            protected = True
        if rule.mode == "whole" or not is_dir or protected:
            covered.append(root)
            out.append(Unit(root, "keep" if protected else "entry"))
        elif rule.mode == "contents":
            covered.append(root)
            for e in fsutil.list_dir(root):
                ok = not is_protected(rule, e.path) and e.name.lower() not in excluded
                if rule.tool == "workbuddy" and not ok:
                    continue
                if ok and rule.pattern:
                    ok = _match(e.name, rule.pattern)
                out.append(Unit(e.path, "entry" if ok else "keep"))
        elif rule.mode == "files":
            covered.append(root)
            out.append(Unit(root, "files"))
        elif rule.mode == "old_versions":
            groups = {}
            for e in fsutil.list_dir(root):
                v = parse_version(e.name, sort_key=True)
                if v is None:
                    continue
                try:
                    mtime = e.stat(follow_symlinks=False).st_mtime
                except OSError:
                    mtime = 0
                groups.setdefault(v[0], []).append((v[1], mtime, e.path))
            for items in groups.values():
                items.sort()
                for i, (_, _, p) in enumerate(items):
                    covered.append(p)
                    out.append(Unit(p, "keep" if i == len(items) - 1 else "entry"))
    return out, covered


def _walk_files(rule, unit, accept):
    """扫描和规划共用文件过滤；contents 的 pattern/exclude 已在划分单元时处理。"""
    by_name = unit.kind == "files"
    excluded = {x.lower() for x in rule.exclude} if by_name else set()

    def descend(p):
        return not is_protected(rule, p) and os.path.basename(p).lower() not in excluded

    def on_file(p, size, mtime, depth):
        if is_protected(rule, p):
            return
        if by_name:
            if rule.max_depth is not None and depth > rule.max_depth:
                return
            if rule.pattern and not _match(os.path.basename(p), rule.pattern):
                return
        accept(p, size, mtime)

    fsutil.walk(unit.path, on_file, on_dir=descend)


def _walk_tree(rule, unit, observe=None):
    """整项删除不能排除内部文件；发现受保护内容则保留整项。"""
    if rule.tool not in ("codex", "trae", "dsh", "kimi", "workbuddy", "doubao_work") and rule.category != "artifact":
        return (*fsutil.walk(unit.path, observe), False)
    protected = False

    def exclude(name):
        nonlocal protected
        if is_protected(rule, name):
            protected = True
            return True
        return False

    try:
        return (*fsutil.walk(unit.path, observe, strict=True, exclude=exclude), protected)
    except OSError:
        return 0, 0, 0, True


def _bucket_add(buckets, age, size):
    for i, step in enumerate(AGE_STEPS):
        if age >= step:
            buckets[i] += size
        else:
            break


def scan_rule(rule, now=None):
    """统计一条规则：总占用、可清理量（按时间分档）、最大的子项。"""
    now = now or time.time()
    roots = expand_roots(rule)
    us, covered = units(rule, roots)
    total = files = 0
    newest = 0
    buckets = [0] * len(AGE_STEPS)
    top = []

    def remember(size, name, cleanable, mtime):
        item = size, name, cleanable, mtime
        if len(top) < 10:
            heapq.heappush(top, item)
        else:
            heapq.heappushpop(top, item)

    for u in us:
        cleanable = u.kind != "keep"
        by_file = cleanable and (u.kind == "files" or rule.age_by == "file")
        # 单个整目录也利用原有遍历采样，不二次扫描；单独的版本仍显示版本名。
        detail = len(us) == 1 and cleanable and (by_file or rule.mode == "whole")

        def sample(p, s, m, depth=0):
            name = p[len(u.path) + 1:] if p != u.path else os.path.basename(p)
            remember(s, name, True, m)

        if by_file:
            size = count = mt = 0

            def collect(p, s, m):
                nonlocal size, count, mt
                size += s
                count += 1
                mt = max(mt, m)
                if rule.age_by:
                    _bucket_add(buckets, fsutil.age_days(m, now), s)
                else:
                    buckets[0] += s
                if detail:
                    sample(p, s, m)

            _walk_files(rule, u, collect)
        elif cleanable:
            size, count, mt, protected = _walk_tree(rule, u, sample if detail else None)
            if protected:
                cleanable = False
                if detail:
                    top.clear()
                    detail = False
            elif rule.age_by == "entry":
                _bucket_add(buckets, fsutil.age_days(mt, now), size)
            else:
                buckets[0] += size
        else:
            size, count, mt = fsutil.walk(u.path)
        total += size
        files += count
        newest = max(newest, mt)
        if not detail and size:
            remember(size, os.path.basename(u.path), cleanable, mt)
    if not rule.age_by:
        buckets = [buckets[0]] * len(AGE_STEPS)
    top.sort(reverse=True)
    return {
        "roots": roots,
        "covered": covered,
        "total": total,
        "files": files,
        "newest": newest,
        "buckets": buckets,
        "top": [{"name": n, "size": s, "cleanable": c, "mtime": m} for s, n, c, m in top],
    }


def plan(rule, age, now=None):
    """计算实际要删除的内容。返回 (trees, files, prune_roots)：
    trees  [(path, size)] 整项删除
    files  [(path, size)] 逐个文件删除
    prune_roots 删完文件后需要清理空目录的根
    """
    now = now or time.time()
    age = age if rule.age_by else 0
    trees, files, prune = [], [], []
    us, _ = units(rule)
    for u in us:
        if u.kind == "keep":
            continue
        if u.kind == "files" or rule.age_by == "file":
            before = len(files)

            def collect(p, size, mtime):
                if not rule.age_by or fsutil.age_days(mtime, now) >= age:
                    files.append((p, size))

            _walk_files(rule, u, collect)
            if len(files) > before and not fsutil.is_link(u.path) and os.path.isdir(u.path):
                prune.append(u.path)
            continue
        size, _, mt, protected = _walk_tree(rule, u)
        if protected or (rule.age_by == "entry" and fsutil.age_days(mt, now) < age):
            continue
        trees.append((u.path, size))
    return trees, files, prune


class _TargetGuard:
    """一次计划只解析一次允许根；逐项验证父链，永不解析末级链接。"""

    def __init__(self):
        self.home = paths.norm_key(paths.home())
        self.bases = {paths.norm_key(b): paths.norm_key(os.path.realpath(b))
                      for b in paths.allowed_bases()}
        self.real_home = self.bases.get(self.home)
        self.fake_home_link = bool(os.getenv("AICLEAN_FAKE_ROOT")) and fsutil.is_link(self.home)

    def allows(self, path):
        p = paths.norm_key(path)
        if self.fake_home_link or p in self.bases:
            return False
        parent = os.path.dirname(p)
        real_parent = paths.norm_key(os.path.realpath(parent))
        target = os.path.join(real_parent, os.path.basename(p))
        if target in self.bases.values():
            return False
        # 同时命中用户主目录和缓存根时，两个边界都必须满足，不能退回较宽的根。
        matched = False
        for base, real_base in self.bases.items():
            if p.startswith(base + os.sep):
                matched = True
                if not paths.is_within(real_parent, real_base):
                    return False
        if parent == self.home or real_parent == self.real_home:
            if not fsutil.is_link(p) and os.path.isdir(p):
                return False
        return matched


def is_safe_target(path):
    """最后一道保险：只允许删除用户目录和应用数据根内足够深的路径。"""
    return _TargetGuard().allows(path)


def safe_plan(rule, age):
    """预览和执行使用同一份安全策略；被拦截的目录也不可参与清理空目录。"""
    trees, files, prune = plan(rule, age)
    count = len(trees) + len(files)
    if not count or rule.priority > 3:
        return [], [], [], count
    guard = _TargetGuard()
    trees = [(p, s) for p, s in trees if guard.allows(p)]
    files = [(p, s) for p, s in files if guard.allows(p)]
    blocked = count - len(trees) - len(files)
    # 若有拦截，避免仅因其他目录有合法文件而遍历、修剪含被拦截项的目录。
    if blocked:
        prune = []
    else:
        prune = [p for p in prune if guard.allows(p) and not fsutil.is_link(p)]
    return trees, files, prune, blocked


def preview(rule, age, limit=10):
    """只读：按实际清理单元计数，样本优先使用相对于用户主目录的可读路径。"""
    trees, files, _, blocked = safe_plan(rule, age)
    home = paths.home()
    samples = []
    for p, size in heapq.nlargest(max(0, limit), chain(trees, files), key=lambda x: x[1]):
        if paths.is_within(p, home):
            p = os.path.join("~", os.path.relpath(p, home))
        samples.append({"path": p, "size": size})
    return {
        "id": rule.id, "tool": rule.tool, "name": rule.name, "age": age,
        "count": len(trees) + len(files), "size": sum(s for _, s in chain(trees, files)),
        "blocked": blocked, "samples": samples,
    }


def preview_many(requests, limit=10):
    """输入为已校验的规则 id 与天数，汇总各项实际可清理量。"""
    items = [preview(RULE_MAP[r["id"]], r["age"], limit) for r in requests]
    return {"items": items, **{k: sum(i[k] for i in items) for k in ("count", "size", "blocked")}}
