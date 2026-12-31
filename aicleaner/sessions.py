"""会话索引、经授权的本地 Review 和精选计划。只有 _review 会打开聊天记录。"""
import hashlib
import os
import re
import stat
import sys
import time
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote

from . import ai_review, artifacts, engine, fsutil, paths
from .fsutil import format_size as fmt
from .rules import RULE_MAP, TOOL_MAP, TOOL_PROTECTED_NAMES
from .scanner import disk_info
from .transcripts import read_digest, redact_text

_EDITORS = ("vscode", "cursor", "windsurf", "trae", "traecn", "traesolo", "traesolocn",
            "kiro", "qoder", "antigravity")
_PLUGINS = {"saoudrizwan.claude-dev": ("cline", "Cline"),
            "rooveterinaryinc.roo-cline": ("roo", "Roo Code"),
            "kilocode.kilo-code": ("kilo", "Kilo Code")}
_GENERIC_TOOLS = ("workbuddy", "doubao_work")
_FILE_TOOLS = ("dsh", "kimi", *_GENERIC_TOOLS)
SESSION_TOOLS = ("claude_code", "codex", *(k for k in _EDITORS if k in TOOL_MAP),
                 "cline", "roo", "kilo", *_FILE_TOOLS)
_JSONL = (".jsonl", ".jsonl.zst", ".jsonl.zstd")
_INTERMEDIATE_DIRS = {"tmp", "scratch", "logs"}
_GENERIC_DIRS = _INTERMEDIATE_DIRS | {"checkpoints"}
_BRAIN_DIRS = {"scratch", ".system_generated", ".tempmediaStorage", "browser_sandbox", "browser_evidence"}
_UUID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$", re.I)
_IMPORTANCE = {"low": "低（可优先清理）", "medium": "中（建议核对）", "high": "高（建议保留）"}


def _permission(path):
    home = paths.home()
    label = "~/" + os.path.relpath(path, home) if paths.is_within(path, home) else str(path)
    hint = {"macos": "请在「系统设置 → 隐私与安全性 → 文件与文件夹」核准该目录的访问权限",
            "windows": "请在文件夹属性的「安全」中核实当前账户的访问权限",
            "linux": "请联系目录所有者核准当前账户的目录访问权限"}[paths.platform_name()]
    return dict(access="permission_required", permission_reason=f"系统拒绝访问 {label}",
                grant_hint=f"{hint}；在受控沙盒中请向用户申请该路径的最小必要权限，再重试。")


def _checked(path):
    """检查从根到末级的每一段。不用吞掉 PermissionError 的 exists/is_dir/glob。"""
    p = Path(path)
    if sys.platform == "darwin" and p.parts[1:2] in (("tmp",), ("var",)):
        p = Path("/private", *p.parts[1:])  # 系统临时目录别名
    for part in (*reversed(p.parents), p):
        s = os.lstat(str(part))
        if fsutil._link_stat(s):
            raise FileNotFoundError("跳过链接")
    return s


def _names(folder):
    if not stat.S_ISDIR(_checked(folder).st_mode):
        return []
    with os.scandir(folder) as it:
        return sorted(e.name for e in it)


def _protected(name, tool=None):
    base, marker, _ = name.lower().partition(".resolved.")
    return (base == "memory" or base in TOOL_PROTECTED_NAMES.get(tool, ())
            or artifacts._protected(name) or bool(marker and artifacts._protected(base)))


def _chat_file(tool, name):
    name = name.lower()
    if name.endswith(_JSONL):
        return True
    return tool in _GENERIC_TOOLS and (name in ("messages.json", "chat.json", "history.json")
                                       or (name.startswith("transcript") and name.endswith(".json")))


@dataclass
class _Target:
    path: str
    stamp: tuple
    size: int
    children: tuple = ()

    def check(self, guard):
        if artifacts._stamp(_checked(self.path)) != self.stamp or not guard.allows(self.path):
            raise ValueError("目标已变化或越界")
        for child in self.children:
            child.check(guard)

    def delete(self, guard, result):
        # 不使用会在 PermissionError 时修改文件权限的删除路径；只处理盘点过的成员。
        if stat.S_ISDIR(self.stamp[2]):
            for child in self.children:
                child.delete(guard, result)
            if artifacts._stamp(_checked(self.path))[:3] != self.stamp[:3] or not guard.allows(self.path):
                raise ValueError("目录已变化")
            os.rmdir(self.path)
        else:
            self.check(guard)
            os.unlink(self.path)
            result.freed += self.size
        result.removed += 1


class _Session:
    """私有目标与可序列化的公开元信息分开，计划文件不保存任何操作路径。"""

    def __init__(self, tool, sid, key, *, project=None, plugin=None):
        name = TOOL_MAP[tool].name
        if plugin:
            name += " / " + plugin
        self.row = dict(key=key, tool=tool, tool_name=name, session_id=sid, project=project,
                        access="ok", permission_reason="", grant_hint="", intermediates=[],
                        deliverables=[], transcript_paths=[])
        self.targets = []
        self.transcripts = []
        self.sizes = Counter()
        self.latest = self.fallback = 0
        self.hash = hashlib.sha256(key.encode("utf-8"))

    def denied(self, path):
        self.row.update(_permission(path))

    def children(self, folder):
        try:
            self.fallback = _checked(folder).st_mtime
            return _names(folder)
        except PermissionError:
            self.denied(folder)
        except OSError:
            pass
        return []

    def add(self, path, rel, role):
        """按顶层项展示；混合目录拆分成安全子树，绝不把聊天文件随日志整目录移走。"""
        try:
            st = _checked(path)
            is_dir = stat.S_ISDIR(st.st_mode)
            brain = role == "brain"
            if brain:
                if (is_dir and rel in _BRAIN_DIRS) or (not is_dir and ".resolved." in rel):
                    role = "intermediate"
                elif not is_dir and engine.is_brain_transcript(rel):
                    role = "transcript"
                else:
                    role = "deliverable"
            before = self.sizes[role]
            targets = self._visit(path, rel, role, st, brain)
        except PermissionError as exc:
            self.denied(exc.filename or path)
            return
        except (OSError, RecursionError):
            return  # 不完整的树不能整项清理
        self.targets.extend(targets)
        size = self.sizes[role] - before
        item = dict(name=os.path.basename(path), size_bytes=size, size_human=fmt(size))
        if role == "intermediate" and targets:
            self.row["intermediates"].append(dict(item, rel_path=rel, is_dir=is_dir))
        elif role == "deliverable" and (size or (stat.S_ISREG(st.st_mode) and st.st_nlink == 1)):
            self.row["deliverables"].append(item)

    def _visit(self, path, rel, role, st, brain):
        name = os.path.basename(path)
        if fsutil._link_stat(st):
            return []
        stamp = artifacts._stamp(st)
        self.hash.update(repr((path, stamp)).encode())
        tool = self.row["tool"]
        if _protected(name, tool) and (role != "deliverable" or tool in _FILE_TOOLS):
            return []
        if stat.S_ISDIR(st.st_mode):
            if name.lower() == "memory" or role == "transcript":
                return []
            self.fallback = max(self.fallback, st.st_mtime)
            children, whole = [], role == "intermediate"
            for child in _names(path):
                if tool in _FILE_TOOLS and _protected(child, tool):
                    whole = False
                    continue
                sub = os.path.join(path, child)
                parts = self._visit(sub, rel + "/" + child, role, os.lstat(sub), brain)
                if len(parts) != 1 or parts[0].path != sub:
                    whole = False
                children.extend(parts)
            if whole:
                return [_Target(path, stamp, sum(c.size for c in children), tuple(children))]
            return children
        if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
            return []
        if brain and role == "intermediate" and engine.is_brain_transcript(name):
            role = "transcript"
        if tool in _FILE_TOOLS and role == "intermediate":
            # 即使日志目录混有聊天或状态文件，默认计划也不能整目录带走。
            if _chat_file(tool, name):
                role = "transcript"
            elif tool == "kimi" and name.lower() == "state.json":
                role = "deliverable"
        self.latest = max(self.latest, st.st_mtime)
        self.sizes[role] += st.st_size
        entry = _Target(path, stamp, st.st_size)
        if role == "transcript":
            self.transcripts.append((rel, entry))
        return [entry] if role == "intermediate" else []

    def finish(self, current, now):
        row = self.row
        row["transcript_paths"] = [rel for rel, _ in self.transcripts]
        own = bool(current and current == row["session_id"])
        latest = self.latest or self.fallback
        row.update(is_own_session=own, has_transcript=bool(self.transcripts),
                   transcript_consent_required=bool(self.transcripts) and not own,
                   last_active=latest, age_days=max(0, int((now - latest) // 86400)) if latest else 0,
                   fingerprint=self.hash.hexdigest())
        self.sizes["total"] = sum(self.sizes.values())
        for role in ("intermediate", "deliverable", "transcript", "total"):
            row[role + "_bytes"] = self.sizes[role]
            row[role + "_human"] = fmt(self.sizes[role])

    def selected(self, scope):
        return self.targets + ([entry for _, entry in self.transcripts] if scope == "all" else [])


def _entries(folder, tool, denied, *, session=None):
    """只枚举固定根，拒绝访问的根或子路径也是一条可展示的记录。"""
    def report(path):
        if session is not None:
            session.denied(path)
            return
        key = "permission:" + tool + ":" + hashlib.sha256(os.fsencode(path)).hexdigest()[:20]
        item = _Session(tool, "", key)
        item.denied(path)
        denied[key] = item

    try:
        for name in _names(folder):
            if tool in _FILE_TOOLS and _protected(name, tool):
                continue
            p = os.path.join(folder, name)
            try:
                st = os.lstat(p)
            except PermissionError:
                report(p)
                continue
            except OSError:
                continue
            if not fsutil._link_stat(st) and (stat.S_ISDIR(st.st_mode) or stat.S_ISREG(st.st_mode)):
                yield name, p, stat.S_ISDIR(st.st_mode)
    except PermissionError:
        report(folder)
    except OSError:
        pass


def _brain(denied):
    root = paths.expand_one("~/.gemini/antigravity/brain")
    for sid, folder, directory in _entries(root, "antigravity", denied):
        if not directory or _protected(sid):
            continue
        item = _Session("antigravity", sid, "antigravity:" + quote(sid))
        for name in item.children(folder):
            item.add(os.path.join(folder, name), name, "brain")
        item.transcripts.sort(key=lambda t: t[0] != ".system_generated/logs/transcript.jsonl")
        if not item.transcripts:
            item.row["summary_paths"] = [i["name"] for i in item.row["deliverables"]
                                         if i["name"].lower().endswith(".md")]
        yield item


def _associate(items, tool, folders, denied):
    """每个快照目录只列一次。完整 ID 或分隔符边界；重名、归属不明不选。"""
    index = defaultdict(list)
    for item in items:
        index[item.row["session_id"]].append(item)
    if not index:
        return
    for folder, exact in folders:
        root = paths.expand_one(folder)
        for name, path, _ in _entries(root, tool, denied):
            matches = [name] if name in index else []
            if not exact:
                matches.extend(name[:m.start()] for m in re.finditer(r"[-_.]", name) if name[:m.start()] in index)
            if len(matches) == 1 and len(index[matches[0]]) == 1:
                index[matches[0]][0].add(path, folder.rsplit("/", 1)[1] + "/" + name, "intermediate")


def _claude(denied):
    items = []
    root = paths.expand_one("~/.claude/projects")
    for project, folder, directory in _entries(root, "claude_code", denied):
        if not directory or _protected(project):
            continue
        names = {name: is_dir for name, _, is_dir in _entries(folder, "claude_code", denied)}
        ids = {n[:-6] for n, d in names.items() if not d and n.endswith(".jsonl")}
        ids.update(n for n, d in names.items() if d and _UUID.fullmatch(n))
        for sid in sorted(ids):
            if sid in ("", ".", "..") or _protected(sid):
                continue
            key = "claude_code:" + quote(project) + ":" + quote(sid)
            item = _Session("claude_code", sid, key, project=project)
            if names.get(sid + ".jsonl") is False:
                item.add(os.path.join(folder, sid + ".jsonl"), sid + ".jsonl", "transcript")
            if names.get(sid):
                item.add(os.path.join(folder, sid), sid, "intermediate")
            items.append(item)
    _associate(items, "claude_code", [("~/.claude/file-history", True), ("~/.claude/todos", False)], denied)
    return items


def _codex(denied):
    items = []
    base = paths.expand_one("~/.codex")
    for sub in ("sessions", "archived_sessions"):
        stack = [os.path.join(base, sub)]
        while stack:
            for name, path, directory in _entries(stack.pop(), "codex", denied):
                if _protected(name):
                    continue
                if directory:
                    if sub == "sessions":
                        stack.append(path)
                elif name.endswith((".jsonl", ".jsonl.zst")):
                    stem = name.removesuffix(".zst").removesuffix(".jsonl")
                    match = _UUID.search(stem)
                    sid = match[0] if match else stem
                    if sid in ("", ".", ".."):
                        continue
                    rel = os.path.relpath(path, base).replace(os.sep, "/")
                    item = _Session("codex", sid, "codex:" + quote(rel))
                    item.add(path, rel, "transcript")
                    items.append(item)
    _associate(items, "codex", [("~/.codex/turn-diff-snapshots", False),
                                ("~/.codex/shell_snapshots", False)], denied)
    return items


def _session_members(item, entries, denied, prefix=""):
    """只在会话根识别中间目录；Kimi 额外识别 agents/<代理>/wire.jsonl。"""
    tool = item.row["tool"]
    dirs = _GENERIC_DIRS if tool in _GENERIC_TOOLS else _INTERMEDIATE_DIRS
    for name, path, directory in entries:
        rel = prefix + name
        if directory and tool == "kimi" and (rel == "agents" or prefix == "agents/"):
            children = _entries(path, tool, denied, session=item)
            _session_members(item, children, denied, rel + "/")
        elif directory and not prefix and name.lower() in dirs:
            item.add(path, rel, "intermediate")
        elif not directory and (name == "wire.jsonl" if prefix else _chat_file(tool, name)):
            item.add(path, rel, "transcript")
        else:
            item.add(path, rel, "deliverable")


def _file_sessions(tool, source, root, denied):
    """同一来源按项目和 ID 定位；同 ID 的平铺记录及其压缩副本共用一个键。"""
    prefix = tool + ":" + (quote(source) + ":" if source else "")
    generic = tool in _GENERIC_TOOLS
    suffixes = _JSONL + (".json",) if generic else _JSONL
    flat = {}

    def standalone(sid):
        if sid not in flat:
            flat[sid] = _Session(tool, sid, prefix + quote(sid))
        return flat[sid]

    for name, path, directory in _entries(paths.expand_one(root), tool, denied):
        if not directory:
            suffix = next((s for s in suffixes if name.lower().endswith(s)), None)
            if tool == "kimi" or not suffix:
                continue
            sid = name[:-len(suffix)]
            if sid in ("", ".", "..") or _protected(sid, tool):
                continue
            standalone(sid).add(path, name, "transcript")
            continue

        # WorkBuddy 和豆包同时存在 <sid>/、<project>/<sid>/ 两种布局。
        if generic:
            item = flat.get(name) or _Session(tool, name, prefix + quote(name))
            children = list(_entries(path, tool, denied, session=item))
            markers = any(n.lower() in _GENERIC_DIRS if d else _chat_file(tool, n) for n, _, d in children)
            if item.row["access"] != "ok" or markers or not any(d for _, _, d in children):
                _session_members(item, children, denied)
                flat[name] = item
                continue
        else:
            children = _entries(path, tool, denied)
        for sid, folder, is_dir in children:
            if not is_dir:
                continue
            key = prefix + quote(name) + ":" + quote(sid)
            item = _Session(tool, sid, key, project=name)
            _session_members(item, _entries(folder, tool, denied, session=item), denied)
            if tool == "kimi":
                item.transcripts.sort(key=lambda t: (t[0] != "agents/main/wire.jsonl", t[0] != "wire.jsonl"))
            elif tool == "dsh":
                item.transcripts.sort(key=lambda t: not (t[0].startswith("session") and t[0].endswith(_JSONL)))
            yield item
    yield from flat.values()


def _dsh(denied):
    return _file_sessions("dsh", None, "~/.dsh/sessions", denied)


def _kimi(denied):
    for source in ("kimi-code", "kimi"):
        yield from _file_sessions("kimi", source, f"~/.{source}/sessions", denied)


def _generic_sessions(tool, sources, denied):
    for source, root in sources:
        yield from _file_sessions(tool, source, root, denied)


def _workbuddy(denied):
    return _generic_sessions("workbuddy", [("workbuddy", "~/.workbuddy/sessions"),
                                          ("workbuddy-ai", "~/.workbuddy-ai/sessions"),
                                          ("codebuddy", "~/.codebuddy/sessions")], denied)


def _doubao_work(denied):
    return _generic_sessions("doubao_work", [("doubaowork", "~/.doubaowork/sessions"),
                                            ("doubao-work", "~/.doubao-work/sessions"),
                                            ("doubao", "~/.doubao/sessions")], denied)


def _editors(tools, denied):
    for editor in _EDITORS:
        tool = RULE_MAP[editor + "_agent_tasks"].tool
        for pattern in RULE_MAP[editor + "_agent_tasks"].paths:
            ext = pattern.split("/")[-2]
            plugin, title = _PLUGINS[ext]
            if tools and tool not in tools and plugin not in tools:
                continue
            tasks = paths.expand_one(pattern)
            for sid, folder, directory in _entries(tasks, tool, denied):
                if not directory or _protected(sid):
                    continue
                item = _Session(tool, sid, f"{editor}:{plugin}:{quote(sid)}", plugin=title)
                names = item.children(folder)
                chats = ("ui_messages.json", "api_conversation_history.json")
                for name in sorted(names, key=lambda n: n != chats[0]):
                    item.add(os.path.join(folder, name), name, "transcript" if name in chats else "deliverable")
                checkpoint = os.path.join(os.path.dirname(tasks), "checkpoints", sid)
                item.add(checkpoint, "checkpoints/" + sid, "intermediate")
                yield item


def _keys(keys):
    if not isinstance(keys, (list, tuple)) or not keys or not all(isinstance(k, str) and k.strip() for k in keys):
        raise ValueError("session_keys 必须是非空会话键列表")
    return list(dict.fromkeys(keys))


def _discover(tools=None, current_session=None):
    if tools is not None and (not isinstance(tools, (list, tuple, set)) or not tools
                              or any(t not in SESSION_TOOLS for t in tools)):
        raise ValueError("tools 必须是有效的会话工具列表")
    if current_session is not None and not isinstance(current_session, str):
        raise ValueError("current_session 必须为字符串")
    if os.getenv("AICLEAN_FAKE_ROOT") == "":
        raise ValueError("模拟根目录不能为空")
    current = current_session or os.getenv("AICLEAN_CURRENT_SESSION")
    denied, items = {}, []
    for tool, scan in (("antigravity", _brain), ("claude_code", _claude), ("codex", _codex),
                       ("dsh", _dsh), ("kimi", _kimi), ("workbuddy", _workbuddy), ("doubao_work", _doubao_work)):
        if not tools or tool in tools:
            found = scan(denied)
            if tool in _FILE_TOOLS:
                # 不把空目录、仅含链接或保护文件的目录误报为会话。
                found = (s for s in found if s.sizes or s.targets or s.row["access"] != "ok")
            items.extend(found)
    items.extend(_editors(tools, denied))
    items.extend(denied.values())
    now = time.time()
    for item in items:
        item.finish(current, now)
    return items


def _select(tools, current, age, size, limit, keys=None, include_errors=True):
    from . import agent

    agent._natural(age, "min_age_days")
    agent._natural(limit, "limit")
    threshold = agent.parse_size(size)
    if type(include_errors) is not bool:
        raise ValueError("include_permission_errors 必须是布尔值")
    selected = None if keys is None else set(_keys(keys))
    items = _discover(tools, current)
    if selected is not None:
        missing = selected - {s.row["key"] for s in items}
        if missing and not any(s.row["access"] != "ok" for s in items):
            raise ValueError("会话键不存在或与工具筛选不符，请重新列出会话")
        items = [s for s in items if s.row["key"] in selected or (missing and s.row["access"] != "ok")]
    good = [s for s in items if s.row["access"] == "ok" and s.row["age_days"] >= age
            and s.row["total_bytes"] >= threshold]
    good.sort(key=lambda s: (-s.row["intermediate_bytes"], -s.row["total_bytes"], s.row["key"]))
    errors = [s for s in items if s.row["access"] != "ok"] if include_errors else []
    return good[:limit or None] + errors, max(0, len(good) - limit) if limit else 0


def _action(row, review=False):
    from .agent import _command

    if row["access"] != "ok":
        return dict(id="grant_permission", key=row["key"], message=row["grant_hint"])
    args = "--sessions --session-key " + row["key"]  # 键的可变部分已百分号编码
    if not review and row["has_transcript"]:
        return dict(id="review_session_transcripts", key=row["key"],
                    message="仅在同意读取后 Review", review_command=_command(args + " --review --read-transcripts"))
    rec = row.get("recommendation", "clean_intermediates")
    if rec == "keep" or (rec != "clean_all" and not row["intermediates"]):
        return None
    scope = "all" if rec == "clean_all" else "intermediates"
    return dict(id="plan_session_clean", key=row["key"], scope=scope, requires_confirmation=True,
                message="高风险：包含聊天记录，仅在明确要求时预览" if scope == "all" else "仅预览中间产物",
                plan_command=_command(args + " --save-plan --scope " + scope))


def _envelope(items, omitted, *, review=False, pending=None):
    from .agent import SCHEMA_VERSION, _display

    rows = [s.row for s in items]
    denied = [r for r in rows if r["access"] != "ok"]
    summary = dict(returned_sessions=len(rows), omitted_sessions=omitted, permission_required=len(denied))
    for role in ("total", "intermediate", "deliverable", "transcript"):
        size = sum(r[role + "_bytes"] for r in rows)
        summary[role + "_bytes"] = size
        summary[role + "_human"] = fmt(size)
    result = dict(schema_version=SCHEMA_VERSION, action="session_review" if review else "sessions",
                  status="consent_required" if pending else "ok", sessions=rows, summary=summary,
                  permission_required_items=denied, recommended_actions=[])
    title = "会话重要性评估" if review else "全部会话产物（未读聊天正文）"
    lines = ["## " + title, f"列出 {len(rows)} 项，中间产物 {summary['intermediate_human']}，"
             f"总计 {summary['total_human']}；省略 {omitted} 项。"]
    if review:
        summary["by_importance"] = dict(Counter(r["importance"] for r in rows if "importance" in r))
        summary["by_recommendation"] = dict(Counter(r["recommendation"] for r in rows if "recommendation" in r))
    if pending:
        prompt = (f"是否授权只读解析以下 {len(pending)} 个其他会话的本地聊天记录？"
                  "输出前会脱敏常见密钥和密码。授权仅限本次 Review，不代表同意清理。")
        result.update(pending_consent_sessions=pending, consent_prompt=prompt)
        lines.extend(["", prompt, "同意后才可添加 --read-transcripts。"])
    lines += ["", "| 工具 / 会话键 | 中间产物 / 总量 | 未活动 | 权限或评估 |",
              "| --- | ---: | ---: | --- |"]
    details = []
    for r in rows:
        key = _display(r["key"])
        if r["access"] != "ok":
            state = "无系统权限：" + _display(r["permission_reason"] + "；" + r["grant_hint"])
        elif "importance" in r:
            r["importance_label"] = _IMPORTANCE[r["importance"]]
            ai = r.get("ai_review", {})
            tag = f"[AI·{_display(ai['model'] or ai['provider'])}]" if r["scoring_source"] == "ai" else "[规则初筛]"
            state = tag + " " + r["importance_label"] + " " + _display("；".join(r["reasons"]))
            digest = r["digest"]
            details.append(f"\n- {key} · {digest['turns']} 轮 · 脱敏 {digest['redacted_count']} 处 " + r["note"])
            if ai.get("summary"):
                details.append("  - AI 摘要：" + _display(ai["summary"]))
            elif ai.get("status") == "error":
                details.append("  - " + _display(ai["error"]) + "，已回退规则初筛。")
            for name, field in (("首条需求", "first_request"), ("最近需求", "last_request"), ("最近回复", "last_reply")):
                if digest[field]:
                    details.append(f"  - {name}：{_display(digest[field])}")
        else:
            state = "需授权" if r["transcript_consent_required"] else "当前会话" if r["is_own_session"] else "无聊天记录"
            for label, entries in (("中间产物", r["intermediates"]), ("保留成果", r["deliverables"])):
                if entries:
                    names = "、".join(f"{e.get('rel_path', e['name'])} ({e['size_human']})" for e in entries)
                    details.append(f"- {key} · {label}：{_display(names)}")
        lines.append(f"| {r['tool_name']} / {key} | {r['intermediate_human']} / {r['total_human']} "
                     f"| {r['age_days']} 天 | {state} |")
        action = _action(r, review and not pending)
        if action:
            result["recommended_actions"].append(action)
    result["presentation"] = {"markdown": "\n".join(lines + details)}
    return result


def list_sessions(*, tools=None, min_age_days=0, min_size=0, limit=30, current_session=None,
                  include_permission_errors=True):
    """全程仅用文件系统元数据。受限项单列，不因大小、年龄或分页被隐藏。"""
    items, omitted = _select(tools, current_session, min_age_days, min_size, limit,
                             include_errors=include_permission_errors)
    return _envelope(items, omitted)


def _score(row):
    d = row["digest"]
    age, turns = row["age_days"], d["turns"]
    docs = len(row["deliverables"])
    ratio = round(100 * row["intermediate_bytes"] / max(1, row["total_bytes"]))
    reasons = [f"{age} 天未活动，识别到 {turns} 轮需求、{d['tool_calls']} 次工具调用，{docs} 项最终成果"]
    keep = [reason for applies, reason in (
        (row["is_own_session"], "当前会话"), (age <= 3 and docs, "近 3 天活跃且有最终成果"),
        (docs >= 2, "有多份最终成果"), (turns >= 10, "多轮工作记录")) if applies]
    if keep:
        importance, rec = "high", "keep"
        reasons.append("、".join(keep) + "，建议保留")
    elif age >= 30 and not docs and 0 < turns <= 2 and not d["truncated"] and not row["note"]:
        importance, rec = "low", "clean_intermediates" if row["intermediates"] else "clean_all"
        reasons.append("仅少量短对话且无最终成果；清理聊天记录仍须单独确认")
    else:
        importance = "low" if ratio >= 80 and age >= 14 and not docs else "medium"
        rec = "clean_intermediates" if row["intermediates"] and age >= 3 else "keep"
        reasons.append("请先核对会话用途和留存需要")
    if rec == "clean_intermediates":
        reasons.append(f"中间产物占 {ratio}%，可仅清理中间产物，保留聊天记录和最终成果")
    row.update(importance=importance, recommendation=rec, reasons=reasons, scoring_source="heuristic",
               heuristic_importance=importance, heuristic_recommendation=rec)


def _review(item, max_chars, sensitive_values=()):
    row = item.row
    digest = dict(first_request="", last_request="", last_reply="", turns=0, tool_calls=0,
                  redacted_count=0, truncated=False)
    note = "无聊天记录，仅按成果名称、时间和大小评估"
    if item.transcripts and row["access"] == "ok":
        rel, entry = item.transcripts[0]
        try:
            if artifacts._stamp(_checked(entry.path)) != entry.stamp:
                raise ValueError("记录已变化")
            flags = (os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
                     | getattr(os, "O_NONBLOCK", 0))
            with os.fdopen(os.open(entry.path, flags), "rb") as stream:
                if artifacts._stamp(os.fstat(stream.fileno())) != entry.stamp:
                    raise ValueError("记录已变化")
                digest, note = read_digest(stream, os.path.basename(rel), max_chars, sensitive_values=sensitive_values)
        except PermissionError:
            item.denied(entry.path)
        except (OSError, ValueError, RecursionError):
            note = "记录已变化或无法解析，仅按元数据评估，请刷新后重试"
    if row["access"] != "ok":
        row.update(review_status="permission_required", recommendation="grant_permission", scoring_source="heuristic",
                   heuristic_importance=None, heuristic_recommendation="grant_permission",
                   reasons=[row["grant_hint"]])
        return
    digest.update(deliverables=[redact_text(i["name"], sensitive_values) for i in row["deliverables"]],
                  intermediate_names=[redact_text(i["rel_path"], sensitive_values) for i in row["intermediates"]])
    row.update(digest=digest, note=note, review_status="metadata_only" if note and not digest["turns"] else "ok")
    _score(row)


def review_sessions(*, session_keys=None, tools=None, min_age_days=0, limit=15, consent_read_transcripts=False,
                    current_session=None, max_excerpt_chars=240, min_size=0, ai_provider=None, ai_model=None,
                    ai_base_url=None, ai_api_key=None, consent_send_to_ai=False):
    from .agent import _display, _natural

    if type(consent_read_transcripts) is not bool:
        raise ValueError("consent_read_transcripts 必须是布尔值")
    if type(consent_send_to_ai) is not bool:
        raise ValueError("consent_send_to_ai 必须是布尔值")
    if ai_provider is not None and ai_provider not in ai_review.AI_PROVIDERS:
        raise ValueError("ai_provider 无效")
    _natural(max_excerpt_chars, "max_excerpt_chars")
    items, omitted = _select(tools, current_session, min_age_days, min_size, limit, session_keys)
    pending = []
    if not consent_read_transcripts:
        pending = [s.row for s in items if not s.row["is_own_session"] and s.row["access"] == "ok"]
    target = None
    if not pending and ai_provider not in (None, "none"):
        target = ai_review.resolve_target(ai_provider, ai_model, ai_base_url, ai_api_key)
    sensitive_values = ai_review.sensitive_values(target.api_key) if target else ()
    # 整批闸门：混合请求在确认前连当前会话也不打开。
    for item in items:
        if pending and item.row["access"] == "ok":
            item.row["review_status"] = "deferred" if item.row["is_own_session"] else "consent_required"
        else:
            _review(item, max_excerpt_chars, sensitive_values)
    rows = [item.row for item in items if item.row["access"] == "ok"]
    stats = ai_review.evaluate_sessions(rows, target) if target and consent_send_to_ai else None
    result = _envelope(items, omitted, review=True, pending=pending)
    if stats:
        result["summary"]["ai_review"] = stats
    elif target:
        info = target.descriptor()
        locality = "本地离线" if target.locality == "local" else "外部接口"
        prompt = (f"是否授权将以下 {len(rows)} 个会话的已脱敏摘要发送给 {target.label} "
                  f"{target.model}（{locality}：{info['base_url_or_cmd']}）进行语义重要性评估？"
                  "绝不发送原始未脱敏聊天记录、密钥或本机绝对路径。")
        result.update(status="ai_consent_required", ai_target=info, ai_consent_prompt=prompt)
        hint = "明确同意后才可添加 --ai-consent-send。"
        if ai_provider == "auto":
            hint += f"重试请用 --ai-provider {target.provider} 并指定上述模型，以固定授权目标。"
        result["presentation"]["markdown"] = _display(prompt) + "\n" + hint + "\n\n" + result["presentation"]["markdown"]
    return result


def permission_response(exc):
    hint = str(exc) if str(exc).startswith("permission_required：") else "请向用户申请目录权限后重试。"
    return dict(status="permission_required", error=hint, grant_hint=hint, message=hint)


def create_session_plan(session_keys, *, scope="intermediates", mode="recycle", ttl_sec=1800, current_session=None):
    from . import agent

    if scope not in ("intermediates", "all") or mode not in ("recycle", "delete"):
        raise ValueError("scope 仅支持 intermediates/all，mode 仅支持 recycle/delete")
    keys = _keys(session_keys)
    agent._natural(ttl_sec, "ttl_sec")
    found = {s.row["key"]: s for s in _discover(current_session=current_session)}
    guard = engine._TargetGuard()
    rows = []
    for key in keys:
        item = found.get(key)
        if item is None:
            tool = key.partition(":")[0]
            item = next((s for s in found.values() if s.row["tool"] == tool and s.row["access"] != "ok"), None)
            if item is None:
                raise ValueError("会话键不在当前清单中，请重新扫描")
        row = item.row
        if row["access"] != "ok":
            raise PermissionError("permission_required：" + row["permission_reason"] + "。" + row["grant_hint"])
        targets = item.selected(scope)
        if not targets:
            raise ValueError("所选会话在该范围内没有可清理目标，请重新核对")
        for entry in targets:
            entry.check(guard)
        size = sum(t.size for t in targets)
        rows.append(dict(key=key, tool=row["tool"], fingerprint=row["fingerprint"], size_bytes=size,
                         size_human=fmt(size), count=len(targets), intermediates=row["intermediates"],
                         transcript_paths=row["transcript_paths"] if scope == "all" else []))
    running = agent.check_running_tools({r["tool"] for r in rows})
    trash = disk_info()["trash_name"]
    warnings = ["高风险：含聊天记录，仍保留成果和受保护内容。" if scope == "all"
                else "仅清理中间产物，保留聊天记录和最终成果。"]
    if running:
        warnings.append("请先退出：" + "、".join(t["name"] for t in running))
    warnings.append("永久删除，无法撤销！" if mode == "delete" else f"移入{trash}，清空后才释放空间。")
    total = sum(r["size_bytes"] for r in rows)
    summary = dict(size_bytes=total, size_human=fmt(total), target_count=sum(r["count"] for r in rows),
                   session_count=len(rows), running_tools=running, blocked=0)
    lines = [f"## 会话清理预览 · {len(rows)} 个会话 / {fmt(total)}", *warnings]
    for r in rows:
        names = [i["rel_path"] for i in r["intermediates"]] + r["transcript_paths"]
        lines.append(f"- {agent._display(r['key'])} · {r['size_human']}：" + agent._display("、".join(names)))
    lines.append("请核对范围、目标和模式，是否确认执行？")
    envelope = dict(schema_version=agent.SCHEMA_VERSION, action="plan", plan_type="session", dry_run=True,
                    scope=scope, mode=mode, session_keys=keys, summary=summary, items=rows, warnings=warnings,
                    trash_name=trash, presentation={"markdown": "\n".join(lines)})
    expected = {r["key"]: {k: r[k] for k in ("tool", "fingerprint", "count")} for r in rows}
    return agent._save_plan(envelope, dict(plan_type="session", expected=expected, mode=mode, scope=scope), ttl_sec)


def revalidate(body):
    tools = {r["tool"] for r in body["expected"].values()}
    return {s.row["key"]: s for s in _discover(tools)
            if s.row["key"] in body["expected"] or s.row["access"] != "ok"}


class _SessionResult(fsutil.Result):
    """回收站操作会把 OSError 交给 Result.error；保留显式授权状态。"""

    def __init__(self):
        super().__init__()
        self.permission = {}

    def error(self, path, exc):
        if isinstance(exc, PermissionError):
            self.permission = _permission(path)
        super().error(path, exc)


def execute(body, current):
    """只使用重扫所得的目标。整会话身份变化时拒绝扩张，逐项目标在操作前再检查。"""
    mode, items, guard = body["mode"], [], engine._TargetGuard()
    for key, expected in body["expected"].items():
        item = current.get(key)
        res, blocked = _SessionResult(), 0
        row = dict(id=key, key=key)
        if (not item or item.row["access"] != "ok" or item.row["fingerprint"] != expected["fingerprint"]
                or len(item.selected(body["scope"])) != expected["count"]):
            blocked = expected["count"]
            if not item:
                item = next((s for s in current.values() if s.row["tool"] == expected["tool"]
                             and s.row["access"] != "ok"), None)
            if item and item.row["access"] != "ok":
                row.update({k: item.row[k] for k in ("access", "permission_reason", "grant_hint")})
        else:
            for entry in item.selected(body["scope"]):
                try:
                    entry.check(guard)
                except PermissionError:
                    row.update(_permission(entry.path))
                    blocked += 1
                    continue
                except (ValueError, OSError):
                    blocked += 1
                    continue
                try:
                    if mode == "recycle":
                        fsutil.recycle([(entry.path, entry.size)], res)
                    else:
                        entry.delete(guard, res)
                except OSError as exc:
                    res.error(entry.path, exc)
                except ValueError:
                    blocked += 1
            row.update(res.permission)
        items.append(dict(row, freed=res.freed, removed=res.removed, failed=res.failed,
                          blocked=blocked, errors=res.errors))
    return dict(mode=mode, items=items, freed=sum(i["freed"] for i in items),
                failed=sum(i["failed"] for i in items))
