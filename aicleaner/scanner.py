"""扫描调度：并行执行所有规则，统计各工具的“其他数据”，发现未识别的 AI 目录。"""
import csv
import hashlib
import os
import shutil
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from . import engine, fsutil, paths
from .rules import (CATEGORIES, PRIORITIES, PROTECTED_NAMES, RULE_MAP, RULES, TOOLS,
                    TOOL_PROTECTED_NAMES, UNKNOWN_KEYWORDS, UNKNOWN_MIN_SIZE, UNKNOWN_SCAN_DIRS)


def running_processes():
    """只读进程名，不读取命令行参数；保留带和不带 .exe 的别名。"""
    windows = os.name == "nt"
    cmd = ["tasklist", "/fo", "csv", "/nh"] if windows else ["ps", "-A", "-o", "comm="]
    try:
        out = subprocess.run(cmd, capture_output=True, timeout=10, check=True,
                             text=True, errors="replace",
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
    except (OSError, subprocess.SubprocessError):
        return set()
    names = set()
    lines = os.fsdecode(out).splitlines()
    commands = (row[0] for row in csv.reader(lines) if row) if windows else lines
    for cmd in commands:
        path = cmd.strip().lower().replace("\\", "/")
        name = os.path.basename(path).removesuffix(".exe")
        if name:
            names.add(name)
        # macOS 的多个编辑器都以 Electron 为可执行文件名。
        bundle, sep, _ = path.partition(".app/contents/macos/")
        if sep:
            names.add(os.path.basename(bundle))
    return names | {name + ".exe" for name in names}


def _tool_status():
    procs = running_processes()
    return [{"key": t.key, "name": t.name, "color": t.color, "desc": t.desc,
             "running": sorted(p for p in t.procs if p.lower() in procs
                               or p.lower().removesuffix(".exe") in procs)}
            for t in TOOLS]


def disk_info():
    home = paths.home()
    platform = paths.platform_name()
    drive = os.path.splitdrive(home)[0] if platform == "windows" else ""
    info = {"drive": drive or {"windows": "Windows", "macos": "macOS", "linux": "Linux"}[platform],
            "platform": platform, "trash_name": "废纸篓" if platform == "macos" else "回收站",
            "total": 0, "used": 0, "free": 0}
    try:
        u = shutil.disk_usage(drive + os.sep if drive else home)
        info.update(total=u.total, used=u.used, free=u.free)
    except OSError:
        pass
    return info


def _item_from_rule(rule, stats):
    return {
        "id": rule.id, "tool": rule.tool, "name": rule.name, "category": rule.category,
        "priority": rule.priority, "desc": rule.desc, "impact": rule.impact, "note": rule.note,
        "mode": rule.mode, "age_by": rule.age_by, "default_age": rule.age,
        "paths": stats["roots"], "total": stats["total"], "files": stats["files"],
        "newest": stats["newest"], "buckets": stats["buckets"], "top": stats["top"],
        "selectable": rule.priority <= 3,
    }


class Scanner:
    def __init__(self):
        self.lock = threading.Lock()
        self.state = {"phase": "idle", "done": 0, "total": 0, "current": "", "started": 0}
        self.items = {}
        self.covered = {}  # rule id -> 覆盖路径
        self.result = None

    def status(self):
        with self.lock:
            return dict(self.state)

    def _set(self, **kw):
        with self.lock:
            self.state.update(kw)

    def _tick(self, name):
        with self.lock:
            self.state["done"] += 1
            self.state["current"] = name

    def refresh_processes(self):
        """仅更新进程状态；整表替换，避免并发读取时看到部分更新。"""
        tools = _tool_status()
        with self.lock:
            if self.result is not None:
                self.result["tools"] = tools
        return tools

    # ------------------------------------------------------------ 主流程

    def scan(self, ids=None, *, tools=None, priorities=None, include_rest=True, include_unknown=True):
        """按工具和级别生成新快照；显式传 ids 时仅增量重扫命中规则（清理后用）。"""
        tools = None if tools is None else set(tools)
        priorities = None if priorities is None else set(priorities)
        if ids is None:
            self.items.clear()
            self.covered.clear()
            candidates = RULES
        else:
            candidates = (RULE_MAP[i] for i in dict.fromkeys(ids) if i in RULE_MAP)
        rules = [r for r in candidates if (tools is None or r.tool in tools)
                 and (priorities is None or r.priority in priorities)]
        rest = (ids is None and include_rest and (priorities is None or 4 in priorities)
                and any(t.roots and (tools is None or t.key in tools) for t in TOOLS))
        unknown = (ids is None and include_unknown and (tools is None or "unknown" in tools)
                   and (priorities is None or 5 in priorities))
        self._set(phase="scanning", done=0, total=len(rules) + rest + unknown,
                  current="", started=time.time())
        now = time.time()

        def work(rule):
            stats = engine.scan_rule(rule, now)
            self._tick(rule.name)
            return rule, stats

        with ThreadPoolExecutor(max_workers=8) as pool:
            for rule, stats in pool.map(work, rules):
                self.covered[rule.id] = stats["covered"]
                if stats["total"] > 0:
                    self.items[rule.id] = _item_from_rule(rule, stats)
                else:
                    self.items.pop(rule.id, None)

        if rest:
            self._set(current="统计其他数据")
            self._scan_rest(tools)
            self._tick("其他数据")
        if unknown:
            self._set(current="查找未识别的 AI 目录")
            self._scan_unknown()
            self._tick("未识别目录")

        result = {
            "items": sorted(self.items.values(), key=lambda x: -x["total"]),
            "tools": [t for t in _tool_status() if tools is None or t["key"] in tools],
            "priorities": {str(k): v for k, v in PRIORITIES.items()},
            "categories": CATEGORIES,
            "disk": disk_info(),
            "home": paths.home(),
            "scanned_at": time.time(),
            "elapsed": round(time.time() - self.state["started"], 1),
        }
        with self.lock:
            self.result = result
            self.state.update(phase="done", current="")
        return result

    # ------------------------------------------------------------ 其他数据

    def _rule_keys(self, tools=None):
        """保留未选级别的覆盖边界，避免其数据混入“其他”或“未识别”。不递归扫描。"""
        keys = set()
        for rule in RULES:
            if tools is not None and rule.tool not in tools:
                continue
            cov = self.covered.get(rule.id)
            if cov is None:
                # 旧版本规则仅覆盖可解析版本的子项；其余模式覆盖根本身。
                cov = engine.units(rule)[1] if rule.mode == "old_versions" else engine.expand_roots(rule)
            keys.update(paths.norm_key(p) for p in cov)
        return keys

    def _scan_rest(self, tools=None):
        """各工具根目录中没有被任何规则覆盖的部分，归为“其他数据（建议保留）”。"""
        rule_keys = self._rule_keys(tools)
        # 仅展开所选工具的根；其他工具的嵌套根（如 Gemini 下的 Antigravity）
        # 只作字面路径排除，不访问其目录。
        selected = [t for t in TOOLS if t.roots and (tools is None or t.key in tools)]
        roots_by_tool = {t.key: [p for pat in t.roots for p in paths.expand(pat)] for t in selected}
        known = rule_keys | {paths.norm_key(p) for roots in roots_by_tool.values() for p in roots}
        for t in TOOLS:
            if t.key not in roots_by_tool:
                known.update(paths.norm_key(paths.expand_one(pat)) for pat in t.roots)
        skip = fsutil.SkipPaths(known)

        def work(tool):
            roots, total, files, newest, top = [], 0, 0, 0, []
            def private(name):
                return name.lower() in PROTECTED_NAMES or name.lower() in TOOL_PROTECTED_NAMES["workbuddy"]

            exclude = private if tool.key == "workbuddy" else None
            seen = set()
            for root in roots_by_tool[tool.key]:
                rk = paths.norm_key(root)
                if rk in seen or rk in rule_keys or any(rk.startswith(r + os.sep) for r in rule_keys):
                    continue
                seen.add(rk)
                roots.append(root)
                if not fsutil.is_link(root) and os.path.isdir(root):
                    for e in fsutil.list_dir(root):
                        if (exclude and exclude(e.name)) or os.path.normcase(e.path) in skip:
                            continue
                        s, c, m = fsutil.walk(e.path, skip=skip, exclude=exclude)
                        total += s
                        files += c
                        newest = max(newest, m)
                        if s:
                            top.append((s, e.name, m))
                else:
                    s, c, m = fsutil.walk(root)
                    total, files, newest = total + s, files + c, max(newest, m)
            return tool, roots, total, files, newest, top

        with ThreadPoolExecutor(max_workers=6) as pool:
            for tool, roots, total, files, newest, top in pool.map(work, selected):
                rid = f"{tool.key}__rest"
                if total <= 0:
                    self.items.pop(rid, None)
                    continue
                top.sort(reverse=True)
                self.items[rid] = {
                    "id": rid, "tool": tool.key, "name": "其他数据", "category": "data", "priority": 4,
                    "desc": "配置、登录信息、数据库、插件、记忆等未归类数据。",
                    "impact": "本工具不会清理这部分。如需处理，请在对应软件中操作。", "note": "",
                    "mode": "keep", "age_by": None, "default_age": 0, "paths": roots,
                    "total": total, "files": files, "newest": newest,
                    "buckets": [0] * 10, "selectable": False,
                    "top": [{"name": n, "size": s, "cleanable": False, "mtime": m}
                            for s, n, m in top[:10]],
                }

    # ------------------------------------------------------------ 未识别目录

    def _scan_unknown(self):
        known = self._rule_keys()
        home = paths.norm_key(paths.home())
        for tool in TOOLS:
            for pat in tool.roots:
                known.update(paths.norm_key(p) for p in paths.expand(pat))
        for k in [k for k in self.items if k.startswith("unk_")]:
            del self.items[k]
        candidates = []
        seen = set()
        bases = set()
        for pat in UNKNOWN_SCAN_DIRS:
            for base in paths.expand(pat):
                key = paths.norm_key(base)
                if key in bases or fsutil.is_link(base):
                    continue
                bases.add(key)
                for e in fsutil.list_dir(base):
                    name = e.name.lower()
                    if key == home and name == "workbuddy":  # 用户任务成果，不能当作未知应用目录统计
                        continue
                    if not any(kw in name for kw in UNKNOWN_KEYWORDS):
                        continue
                    k = paths.norm_key(e.path)
                    if k in seen:
                        continue
                    seen.add(k)
                    # 已知路径本身、已知路径内部、或包含已知路径的目录都跳过
                    if any(k == r or k.startswith(r + os.sep) or r.startswith(k + os.sep) for r in known):
                        continue
                    candidates.append(e.path)

        def work(p):
            return p, fsutil.walk(p)

        with ThreadPoolExecutor(max_workers=6) as pool:
            for p, (size, files, newest) in pool.map(work, candidates):
                if size < UNKNOWN_MIN_SIZE:
                    continue
                rid = "unk_" + hashlib.md5(os.fsencode(paths.norm_key(p))).hexdigest()[:10]
                self.items[rid] = {
                    "id": rid, "tool": "unknown", "name": os.path.basename(p), "category": "other",
                    "priority": 5, "desc": "名称疑似与 AI 工具相关，但不在内置规则中。",
                    "impact": "本工具不会清理。请确认是哪个软件的数据后，在该软件中清理或手动处理。",
                    "note": "", "mode": "keep", "age_by": None, "default_age": 0, "paths": [p],
                    "total": size, "files": files, "newest": newest, "buckets": [0] * 10,
                    "selectable": False, "top": [],
                }

    def path_of(self, item_id):
        it = self.items.get(item_id)
        return it["paths"] if it else []


TOOL_NAMES = {t.key: t.name for t in TOOLS}
