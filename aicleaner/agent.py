"""CLI 和 MCP 共享的选择、展示与一次性清理计划。执行目标由引擎重新识别。"""
import hashlib
import hmac
import json
import os
import re
import secrets
import shlex
import stat
import tempfile
import time
from pathlib import Path

from . import APP_NAME, REPORT_TITLE, __version__, artifacts, engine, fsutil, paths, sessions
from .cleaner import Cleaner
from .fsutil import format_size as fmt
from .rules import AGE_STEPS, CATEGORIES, PRIORITIES, RULE_MAP, RULES, TOOL_MAP
from .scanner import Scanner, TOOL_NAMES, disk_info

SCHEMA_VERSION = "1.0"
create_artifact_plan = artifacts.create_artifact_plan
create_session_plan = sessions.create_session_plan


def schema_manifest():
    disk = disk_info()
    return {
        "name": APP_NAME, "version": __version__, "schema_version": SCHEMA_VERSION,
        "platform": disk["platform"], "trash_name": disk["trash_name"],
        "exit_codes": {"0": "成功", "1": "部分失败或拦截", "2": "参数错误",
                       "3": "前置条件阻断：需授权、软件运行中或计划无效"},
        "workflow": ["Scan/Inspect：检查占用与影响", "Plan & Confirm：预览并取得用户明确确认",
                     "Apply：仅执行确认过的计划"],
        "commands": {
            "scan": "python3 app.py --format agent [--tool KEY] [--priority N] [--fast] [--min-size 10MB] [--limit 20]",
            "inspect": "python3 app.py --inspect ID [--age DAYS] --format agent",
            "plan": "python3 app.py --clean --rule ID[:DAYS] --save-plan --format agent",
            "artifacts": ("python3 app.py --artifacts DIR [--age 7] [--kind old_version|backup|intermediate] "
                          "[--select REL_PATH] [--min-size 1KB] [--limit 30 | --save-plan --mode recycle] --format agent"),
            "sessions": ("python3 app.py --sessions [--tool KEY] [--age DAYS] [--min-size 1KB] "
                         "[--limit 30] [--current-session ID] --format agent"),
            "ai_backends": "python3 app.py --ai-backends --format agent",
            "session_review": ("python3 app.py --sessions --review [--session-key KEY ...] "
                               "[--read-transcripts] [--ai-provider ID] [--ai-consent-send] "
                               "[--limit 15] --format agent"),
            "session_plan": ("python3 app.py --sessions --session-key KEY [--session-key KEY ...] "
                             "--save-plan [--scope intermediates|all] [--mode recycle|delete] --format agent"),
            "apply": "python3 app.py --apply PLAN_ID --confirm TOKEN --format agent",
        },
        "sessions": {"tools": list(sessions.SESSION_TOOLS), "default_scope": "intermediates",
                     "mcp": ["list_all_sessions", "detect_ai_reviewers",
                             "review_session_transcripts", "plan_session_clean"],
                     "consent": "列出不读正文。跨会话读取、向 AI 发送脱敏摘要、清理须分别明确授权。"},
        "tools": [{"key": k, "name": n} for k, n in TOOL_NAMES.items()],
        "priorities": {str(k): dict(v, cleanable=k <= 3) for k, v in PRIORITIES.items()},
        "mcp": {"command": "python3", "args": ["app.py", "--mcp"]},
    }


def _natural(value, label):
    if type(value) is not int or value < 0:
        raise ValueError(f"{label} 必须是非负整数")
    return value


def parse_size(value):
    if type(value) is int:
        return _natural(value, "--min-size")
    if isinstance(value, str):
        match = re.fullmatch(r"([0-9]+)(?:\.([0-9]+))?\s*(B|KB|MB|GB|TB)?", value.strip(), re.I)
        if match and (not match[2] or match[3]):
            unit = (match[3] or "B").upper()
            scale = 1024 ** ("B", "KB", "MB", "GB", "TB").index(unit)
            fraction = match[2] or ""
            divisor = 10 ** len(fraction)
            return (int(match[1] + fraction) * scale + divisor - 1) // divisor
    raise ValueError("--min-size 需要非负字节数或 500KB、10MB、1GB 等大小")


def _rule(rule_id):
    if not isinstance(rule_id, str) or rule_id not in RULE_MAP:
        raise ValueError(f"未知规则：{rule_id}（仅支持内置规则 ID）")
    return RULE_MAP[rule_id]


def _rule_ages(specs, default=None, *, clean=False):
    """单项天数优先于全局天数。相同请求去重，不替用户裁决冲突的天数。"""
    if default is not None:
        _natural(default, "--age")
    if specs is None:
        return None
    if isinstance(specs, str):
        specs = [specs]
    if not isinstance(specs, (list, tuple)) or not specs:
        raise ValueError("规则列表不能为空")
    ages = {}
    for spec in specs:
        age = default
        if isinstance(spec, str):
            rid, sep, days = spec.partition(":")
            if sep:
                if not re.fullmatch("[0-9]+", days):
                    raise ValueError("--rule 需要 ID 或 ID:非负天数")
                age = int(days)
        elif isinstance(spec, dict) and "id" in spec and not spec.keys() - {"id", "age"}:
            rid = spec["id"]
            if "age" in spec:
                age = _natural(spec["age"], "age")
        else:
            raise ValueError("规则只接受 ID[:天数] 或 {id, age}")
        rule = _rule(rid)
        if clean and rule.priority > 3:
            raise ValueError(f"{rid} 属于保留项，不支持清理")
        age = rule.age if age is None else age
        if rid in ages and ages[rid] != age:
            raise ValueError(f"规则 {rid} 重复且天数冲突")
        ages[rid] = age
    return ages


def _validate_filters(tools, priorities, exclude_tools, exclude_rules):
    for group in (tools, exclude_tools):
        for key in group or ():
            if not isinstance(key, str) or key not in TOOL_MAP:
                raise ValueError(f"未知工具：{key}")
    for priority in priorities or ():
        if type(priority) is not int or priority not in PRIORITIES:
            raise ValueError("--priority 必须是 1–5 的整数")
    for rid in exclude_rules or ():
        _rule(rid)


def select_requests(*, rules=None, tools=None, priorities=None, exclude_rules=None,
                    exclude_tools=None, age_days=None, min_size=0):
    _validate_filters(tools, priorities, exclude_tools, exclude_rules)
    ages = _rule_ages(rules, age_days, clean=True)
    if priorities is not None and any(p > 3 for p in priorities):
        raise ValueError("优先级 4 和 5 属于建议保留/未识别项，不支持清理")
    if priorities is None and ages is None:
        priorities = [1]
    threshold = parse_size(min_size)
    requests = []
    for r in RULES:
        if (r.priority > 3 or (ages is not None and r.id not in ages)
                or (priorities is not None and r.priority not in priorities)
                or (tools is not None and r.tool not in tools)
                or r.tool in (exclude_tools or ()) or r.id in (exclude_rules or ())):
            continue
        if threshold and engine.scan_rule(r)["total"] < threshold:
            continue
        age = ages[r.id] if ages is not None else (r.age if age_days is None else age_days)
        requests.append({"id": r.id, "age": age})
    return requests


def scan_result(*, rules=None, tools=None, priorities=None, exclude_rules=None, exclude_tools=None,
                fast=False):
    """原始扫描结构也供旧版 --json 使用；排除规则不改变 rest 的分类。"""
    _validate_filters(tools, priorities, exclude_tools, exclude_rules)
    ages = _rule_ages(rules)
    if exclude_tools:
        tools = [t for t in (TOOL_MAP if tools is None else tools) if t not in exclude_tools]
    result = Scanner().scan(ids=ages, tools=tools, priorities=priorities, include_unknown=not fast)
    if exclude_rules:
        result["items"] = [i for i in result["items"] if i["id"] not in exclude_rules]
    if ages:
        for i in result["items"]:
            if i["age_by"]:
                i["selected_age_days"] = ages[i["id"]]
    return result


def scan_caches(*, min_size=0, limit=20, verbose=False, **filters):
    minimum = parse_size(min_size)
    _natural(limit, "--limit")
    return format_agent_scan(scan_result(**filters), min_size=minimum, limit=limit,
                             verbose=verbose, filters=filters)


def cleanable_size(item):
    if not item["selectable"]:
        return 0
    age = item.get("selected_age_days", item["default_age"]) if item["age_by"] else 0
    if age not in AGE_STEPS:  # 用户指定的天数不一定有统计桶，不能向下取整。
        return engine.preview(_rule(item["id"]), age, limit=0)["size"]
    return item["buckets"][AGE_STEPS.index(age)]


def _short(path, home):
    if paths.is_within(path, home):
        return "~/" + os.path.relpath(path, home).replace(os.sep, "/")
    return path


def _top(entries, limit):
    return [{"name": t["name"], "size_human": fmt(t["size"]), "cleanable": t["cleanable"]}
            for t in entries[:limit]]


def _item(i, cleanable, running, home, verbose):
    data = {k: i[k] for k in ("id", "tool", "name", "category", "priority", "files",
                               "selectable", "mode", "age_by")}
    data.update(tool_name=TOOL_NAMES[i["tool"]], priority_label=PRIORITIES[i["priority"]]["label"],
                category_label=CATEGORIES[i["category"]], default_age_days=i["default_age"],
                total_bytes=i["total"], total_human=fmt(i["total"]), cleanable_bytes=cleanable,
                cleanable_human=fmt(cleanable), running=running, top=_top(i["top"], 10 if verbose else 3))
    for k in ("impact", "note"):
        if i.get(k):
            data[k] = i[k]
    if "selected_age_days" in i:
        data["selected_age_days"] = i["selected_age_days"]
    if i["age_by"] and i["selectable"]:
        data["age_options"] = {f"{d}d" if d else "all": fmt(b) for d, b in zip(AGE_STEPS, i["buckets"])}
    if verbose or len(i["paths"]) <= 2:
        data["paths"] = [_short(p, home) for p in i["paths"]]
    return data


def _running(tools, items, sizes):
    found = []
    for t in tools:
        if not t["running"]:
            continue
        affected = [i for i in items if i["tool"] == t["key"]]
        if affected:
            size = sum(sizes[i["id"]] for i in affected)
            found.append(dict(tool=t["key"], name=t["name"], procs=t["running"],
                              affected_items=len(affected), cleanable_bytes=size, cleanable_human=fmt(size)))
    return found


def check_running_tools(tools=None):
    _validate_filters(tools, None, None, None)
    return [dict(tool=t["key"], name=t["name"], procs=t["running"])
            for t in Scanner().refresh_processes() if t["running"] and (tools is None or t["key"] in tools)]


def _command(args):
    """复制下一步命令时仍留在相同模拟根目录，不能意外换到真实 home。"""
    command = "python3 app.py " + args + " --format agent"
    root = os.getenv("AICLEAN_FAKE_ROOT")
    if root:
        path = os.path.abspath(root)
        # Windows 文档示例使用 PowerShell，POSIX 使用 shell。
        quoted = "'" + path.replace("'", "''") + "'" if os.name == "nt" else shlex.quote(path)
        command += " --fake-root " + quoted
    return command


def _recommend(items, sizes, running):
    actions = []
    if any(t["cleanable_bytes"] for t in running):
        actions.append(dict(id="close_running_apps", message="请先退出运行中的相关软件并重新检测。"))
    for level, key, risk in [(1, "clean_safe", "low"), (2, "clean_safe_and_advised", "medium")]:
        if not any(i["priority"] == level and sizes[i["id"]] for i in items):
            continue
        # 把实际命中的规则与天数写全，下一轮不会意外扩大工具或优先级范围。
        group = [i for i in items if i["priority"] <= level and sizes[i["id"]]]
        specs = [i["id"] + (":" + str(i["selected_age_days"]) if "selected_age_days" in i else "")
                 for i in group]
        size = sum(sizes[i["id"]] for i in group)
        actions.append(dict(id=key, risk=risk, reclaimable_human=fmt(size), requires_confirmation=True,
                            plan_command=_command("--clean --save-plan" + "".join(f" --rule {s}" for s in specs)),
                            preview_mcp={"name": "plan_cache_clean", "arguments": {"rules": specs}}))
    cautious = [i for i in items if i["priority"] == 3]
    for i in sorted(cautious, key=lambda x: -x["total"])[:3]:
        cmd = "--inspect " + i["id"]
        if "selected_age_days" in i:
            cmd += f" --age {i['selected_age_days']}"
        actions.append(dict(id="inspect_" + i["id"], risk="high", inspect_command=_command(cmd)))
    if any(i["priority"] == 5 for i in items):
        actions.append(dict(id="review_unknown", message="先核实未识别目录的归属，本工具不会清理。"))
    return actions


def _display(text):
    """目录名是数据，不让换行、链接等变成 Markdown 指令。"""
    return re.sub(r"([\\\[\]<>*_|~#`])", r"\\\1", " ".join(text.splitlines()))


def _scan_markdown(summary, items, *, detail=False, verbose=False):
    s, disk = summary, summary["disk"]
    lines = [f"# {REPORT_TITLE}", "",
             f"共 {s['matched_items']} 项，合计 **{s['total_human']}**；"
             f"{disk['drive']} 可用 {disk['free_human']}。用时 {s['elapsed_sec']} 秒。", "",
             "| 优先级 | 项数 | 总占用 | 可清理 |", "| --- | ---: | ---: | ---: |"]
    for key, group in s["by_priority"].items():
        lines.append(f"| {key} {group['label']} | {group['count']} | {group['total_human']} | "
                     f"{group['cleanable_human']} |")
    if not detail:
        lines += ["", f"## 主要项目（前 {min(10, len(items))} 项）" if items else "当前筛选没有匹配项。"]
    priority = None
    visible = sorted(items, key=lambda x: x["priority"]) if detail else items[:10]
    for i in visible:
        if detail and i["priority"] != priority:
            priority = i["priority"]
            lines += ["", f"## {priority} {i['priority_label']}"]
        age = i.get("selected_age_days", i["default_age_days"])
        when = f"（{age} 天前）" if age and i["age_by"] else ""
        lines.append(f"- {i['tool_name']} / {_display(i['name'])}（`{i['id']}`）："
                     f"{i['total_human']}，可清理 {i['cleanable_human']}{when}")
        if verbose:
            lines.extend(f"  - {_display(p)}" for p in i.get("paths", []))
            lines.extend(f"  - {_display(t['name'])}：{t['size_human']}" for t in i["top"])
    if s["omitted_items"]:
        lines.append(f"\n筛选或限额省略 {s['omitted_items']} 项，合计 {s['omitted_human']}。")
    if s["running_tools"]:
        names = "、".join(t["name"] for t in s["running_tools"])
        lines.append(f"\n> 运行中：{names}。清理前请先退出对应软件。")
    return "\n".join(lines)


def format_agent_scan(result, *, limit=20, min_size=0, verbose=False, filters=None):
    """汇总保留完整分母，min_size 和 limit 只裁剪展示；推荐排除阈值以下的小项。"""
    _natural(limit, "--limit")
    threshold = parse_size(min_size)
    raw, disk = result["items"], result["disk"]
    sizes = {i["id"]: cleanable_size(i) for i in raw}
    running = _running(result["tools"], raw, sizes)
    active = {t["tool"] for t in running}
    ranked = sorted((i for i in raw if i["total"] >= threshold),
                    key=lambda i: (not i["selectable"], -sizes[i["id"]], -i["total"], i["id"]))
    items = [_item(i, sizes[i["id"]], i["tool"] in active, result["home"], verbose)
             for i in ranked[:limit or None]]
    total = sum(i["total"] for i in raw)
    omitted = total - sum(i["total_bytes"] for i in items)
    groups = {}
    for p, info in PRIORITIES.items():
        group = [i for i in raw if i["priority"] == p]
        size = sum(i["total"] for i in group)
        clean = sum(sizes[i["id"]] for i in group)
        groups[str(p)] = dict(label=info["label"], count=len(group), total_bytes=size,
                              total_human=fmt(size), cleanable_bytes=clean, cleanable_human=fmt(clean))
    summary = dict(
        platform=disk["platform"], trash_name=disk["trash_name"], elapsed_sec=result["elapsed"],
        scanned_at=result["scanned_at"], total_bytes=total, total_human=fmt(total),
        matched_items=len(raw), returned_items=len(items), omitted_items=len(raw) - len(items),
        omitted_bytes=omitted, omitted_human=fmt(omitted), by_priority=groups, running_tools=running,
        disk=dict(drive=disk["drive"], free_bytes=disk["free"], free_human=fmt(disk["free"]),
                  total_bytes=disk["total"], total_human=fmt(disk["total"]),
                  used_pct=round(100 * disk["used"] / disk["total"], 1) if disk["total"] else 0))
    bars = []
    for i in sorted(items, key=lambda x: -x["total_bytes"])[:8]:
        width = round(24 * i["total_bytes"] / max(1, total))
        bars.append(f"{i['id']:<24} [{'#' * width:<24}] {i['total_human']:>10}")
    applied = {k: v for k, v in (filters or {}).items() if v is not None}
    applied.update(limit=limit, min_size=threshold, verbose=verbose)
    return dict(schema_version=SCHEMA_VERSION, action="scan", summary=summary, items=items, filters=applied,
                presentation=dict(markdown=_scan_markdown(summary, items), ascii_bars="\n".join(bars)),
                recommended_actions=_recommend(ranked, sizes, running))


def inspect_rule(rule_id, age=None, sample_limit=10):
    r = _rule(rule_id)
    age = r.age if age is None else _natural(age, "--age")
    _natural(sample_limit, "sample_limit")
    stats = engine.scan_rule(r)
    preview = engine.preview(r, age, limit=sample_limit)
    preview["size_human"] = fmt(preview["size"])
    total = stats["total"]
    running = check_running_tools([r.tool])
    rule = dict(id=r.id, tool=r.tool, tool_name=TOOL_NAMES[r.tool], name=r.name, priority=r.priority,
                priority_label=PRIORITIES[r.priority]["label"], category=r.category,
                desc=r.desc, impact=r.impact, note=r.note, mode=r.mode, age_by=r.age_by,
                default_age_days=r.age, selected_age_days=age, paths=stats["roots"],
                running_procs=running[0]["procs"] if running else [])
    breakdown = [dict(days=d, size_bytes=b, size_human=fmt(b), percent=round(100 * b / total, 2) if total else 0)
                 for d, b in zip(AGE_STEPS, stats["buckets"])]
    actions = []
    if r.priority <= 3:
        actions.append(dict(id="plan", plan_command=_command(f"--clean --rule {r.id}:{age} --save-plan")))
    return dict(schema_version=SCHEMA_VERSION, action="inspect", rule=rule, age_breakdown=breakdown,
                stats=dict(total_bytes=total, total_human=fmt(total), cleanable_bytes=preview["size"],
                           cleanable_human=fmt(preview["size"]), files=stats["files"]),
                top=_top(stats["top"], 10), preview=preview, next_actions=actions)


def _plan_summary(requests, preview, mode):
    trash = disk_info()["trash_name"]
    rules = [RULE_MAP[q["id"]] for q in requests]
    running = check_running_tools({r.tool for r in rules})
    cautious = [r for r in rules if r.priority == 3]
    warnings = []
    if cautious:
        warnings.append("谨慎清理，请逐项确认：" + "、".join(r.id for r in cautious))
    if running:
        warnings.append("运行中，请先退出：" + "、".join(t["name"] for t in running))
    warnings.append("永久删除，无法撤销！" if mode == "delete" else f"移入{trash}，清空后才释放空间。")
    summary = dict(rule_count=len(rules), target_count=preview["count"], size_bytes=preview["size"],
                   size_human=fmt(preview["size"]), blocked=preview["blocked"],
                   has_cautious=bool(cautious), running_tools=running)
    lines = ["## 只读清理预览", "",
             f"{len(rules)} 条规则，{preview['count']} 个目标，预计 {summary['size_human']}，"
             f"拦截 {preview['blocked']} 项。"]
    for i in preview["items"]:
        if i["count"] or i["blocked"] or len(rules) == 1:
            r = RULE_MAP[i["id"]]
            age = f"{i['age']} 天前" if r.age_by and i["age"] else "不限时间"
            lines.append(f"- {TOOL_NAMES[r.tool]} / {r.name}（`{r.id}`，{age}）："
                         f"{i['count']} 项，{fmt(i['size'])}。{r.impact}")
    lines.extend(f"\n> {w}" for w in warnings)
    lines.append("\n请核对范围、时间和处理方式，是否确认执行？")
    return dict(schema_version=SCHEMA_VERSION, action="plan", dry_run=True, mode=mode, trash_name=trash,
                summary=summary, warnings=warnings, items=preview["items"], presentation={"markdown": "\n".join(lines)})


def preview_clean(requests, mode):
    return _plan_summary(requests, engine.preview_many(requests, limit=10), mode)


def plan_view(envelope, limit=20, verbose=False):
    """仅缩短 CLI 的样本列表，确认摘要仍逐条列出所有涉及数据的规则。"""
    _natural(limit, "--limit")
    rows = envelope["items"]
    if not verbose and len(rows) > 1:
        rows = [r for r in rows if r["count"] or r["blocked"]]
    shown = rows[:limit or None]
    summary = dict(envelope["summary"], returned_items=len(shown), omitted_items=len(rows) - len(shown))
    return dict(envelope, summary=summary, items=shown)


def receipt(result):
    deleted = result["mode"] == "delete"
    trash = disk_info()["trash_name"]
    freed, trashed = (result["freed"], 0) if deleted else (0, result["freed"])
    blocked = sum(i["blocked"] for i in result["items"])
    actions = []
    if result["failed"]:
        actions.append("退出相关软件，检查权限后重新预览失败项。")
    if blocked:
        actions.append("检查被拦截项的路径和保护规则，不要绕过拦截。")
    items = []
    for row in result["items"]:
        item = dict(row)
        item["freed_bytes" if deleted else "trashed_bytes"] = item.pop("freed")
        items.append(item)
    return dict(schema_version=SCHEMA_VERSION, action="apply", status="partial" if actions else "ok",
                dry_run=False, mode=result["mode"], trash_name=trash,
                freed_bytes=freed, freed_human=fmt(freed), trashed_bytes=trashed, trashed_human=fmt(trashed),
                failed=result["failed"], blocked=blocked, items=items, next_actions=actions,
                trash_note="已永久删除。" if deleted else f"已移入{trash}，清空后才释放空间。")


def format_agent_markdown(envelope):
    e = envelope
    if e["action"] == "ai_backends":
        return e["presentation"]["markdown"]
    if e["action"] in ("sessions", "session_review"):
        lines = [e["presentation"]["markdown"]]
        for action in e["recommended_actions"]:
            cmd = action.get("review_command") or action.get("plan_command")
            if cmd:
                lines.append(f"- {action['message']}：`{cmd}`")
    elif e["action"] == "artifacts" or (e["action"] == "plan" and e.get("plan_type") in ("artifact", "session")):
        lines = [e["presentation"]["markdown"]]
        if "apply_command" in e:
            lines.append(f"\n仅在明确确认后执行（{e['ttl_sec']} 秒内）：`{e['apply_command']}`")
        else:
            lines.extend(a["message"] for a in e["recommended_actions"])
    elif e["action"] == "scan":
        text = _scan_markdown(e["summary"], e["items"], detail=True, verbose=e["filters"]["verbose"])
        lines = [text, "", "## 推荐下一步"]
        for action in e["recommended_actions"]:
            if "plan_command" in action:
                title = "预览安全项" if action["risk"] == "low" else "预览安全及建议项"
                lines.append(f"- {title}（{action['reclaimable_human']}，需确认）：`{action['plan_command']}`")
            elif "inspect_command" in action:
                lines.append(f"- 先检视谨慎项：`{action['inspect_command']}`")
            else:
                lines.append("- " + action["message"])
        if not e["recommended_actions"]:
            lines.append("当前范围无需清理。")
    elif e["action"] == "inspect":
        r, p = e["rule"], e["preview"]
        when = f"{r['selected_age_days']} 天前" if r["age_by"] and r["selected_age_days"] else "不限时间"
        lines = [f"## {r['tool_name']} / {r['name']}（{r['priority_label']}）", r["desc"], r["impact"], r["note"],
                 f"总占用 {e['stats']['total_human']}，预览（{when}）{p['count']} 项，可清理 {p['size_human']}，拦截 {p['blocked']} 项。"]
        if r["age_by"]:
            lines.append(" · ".join(f"{b['days']} 天：{b['size_human']}" for b in e["age_breakdown"]))
        if r["running_procs"]:
            lines.append("> 软件运行中，清理前请退出。")
        lines.extend(f"- {_display(s['path'])}：{fmt(s['size'])}" for s in p["samples"])
        lines.extend(f"只读计划：`{a['plan_command']}`" for a in e["next_actions"])
    elif e["action"] == "plan":
        lines = [e["presentation"]["markdown"]]
        for row in e["items"]:
            for sample in row["samples"][:3]:
                lines.append(f"- `{row['id']}` 样本：{_display(sample['path'])} · {fmt(sample['size'])}")
        if e["summary"].get("omitted_items"):
            lines.append("部分规则的样本已省略。请用 --limit 0 查看完整范围后再确认。")
        if "apply_command" in e:
            lines.append(f"\n仅在明确确认后执行（{e['ttl_sec']} 秒内）：`{e['apply_command']}`")
    elif "message" in e:
        lines = [e["message"]]
        if "retry_command" in e:
            lines.append(f"退出后重试：`{e['retry_command']}`")
    else:
        lines = [f"永久删除 {e['freed_human']}，移入{e['trash_name']} {e['trashed_human']}，"
                 f"失败 {e['failed']} 项，拦截 {e['blocked']} 项。", e["trash_note"], *e["next_actions"]]
    return "\n".join(lines)


# ---------------------------------------------------------- 一次性计划

_PLAN_ID = re.compile(r"pln_[0-9a-f]{8}")
_MAX_PLAN_BYTES = 1_000_000


def _plan_dir():
    fake = os.getenv("AICLEAN_FAKE_ROOT")
    if fake:
        root = Path(fake).absolute()
        root.mkdir(parents=True, exist_ok=True)
        if fsutil.is_link(root):
            raise ValueError("模拟根目录不能是链接")
        directory = root / "plans"
    else:
        uid = os.getuid() if hasattr(os, "getuid") else hashlib.sha256(os.fsencode(paths.home())).hexdigest()[:16]
        directory = Path(tempfile.gettempdir()) / f"aicleaner-plans-{uid}"
    directory.mkdir(mode=0o700, exist_ok=True)
    st = directory.lstat()
    if not stat.S_ISDIR(st.st_mode) or fsutil.is_link(directory):
        raise ValueError("计划目录必须为非链接目录")
    if os.name != "nt" and (st.st_uid != os.getuid() or stat.S_IMODE(st.st_mode) != 0o700):
        raise ValueError("计划目录必须归当前用户所有且权限为 0700")
    return directory


def _load(path):
    st = path.lstat()
    if not stat.S_ISREG(st.st_mode) or fsutil.is_link(path) or st.st_size > _MAX_PLAN_BYTES:
        raise ValueError("无效的计划文件")
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    with os.fdopen(fd, encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, dict) or type(data.get("expires_at")) not in (int, float):
        raise ValueError("无效的计划内容")
    return data


def _expire_old(directory):
    for path in directory.glob("pln_*.json"):
        if _PLAN_ID.fullmatch(path.stem):
            try:
                if _load(path)["expires_at"] <= time.time():
                    path.unlink()
            except (OSError, ValueError, RecursionError):
                continue  # 正在写入、损坏或无权读取的文件不参与回收


def _canonical(data):
    return json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def _token_hash(plan_id, token, body):
    # 只保存认证摘要。将 ID、确认内容、执行环境一并绑定，不能只比较令牌本身的哈希。
    context = [plan_id, body, paths.platform_name(), paths.bases()]
    return hmac.digest(token.encode("ascii"), _canonical(context), "sha256").hex()


def _snapshot(preview):
    return [{k: row[k] for k in ("count", "size", "blocked")} for row in preview["items"]]


def create_plan(requests, mode="recycle", ttl_sec=1800):
    if mode not in ("recycle", "delete"):
        raise ValueError("清理模式只能是 recycle 或 delete")
    _natural(ttl_sec, "ttl_sec")
    ages = _rule_ages(requests, clean=True)
    if not ages:
        raise ValueError("没有可供计划的规则")
    requests = [{"id": rid, "age": age} for rid, age in ages.items()]
    envelope = preview_clean(requests, mode)
    body = dict(requests=requests, mode=mode, summary=_snapshot(envelope))
    return _save_plan(envelope, body, ttl_sec)


def _save_plan(envelope, body, ttl_sec):
    directory = _plan_dir()
    _expire_old(directory)
    now = time.time()
    plan_id = "pln_" + secrets.token_hex(4)
    body = dict(body, created_at=now, expires_at=now + ttl_sec)
    token = hashlib.sha256(_canonical(body) + secrets.token_bytes(32)).hexdigest()[:16]
    data = _canonical(dict(body, token_hash=_token_hash(plan_id, token, body)))
    if len(data) > _MAX_PLAN_BYTES:
        raise ValueError("计划过大，请缩小范围后分批确认")
    path = directory / (plan_id + ".json")
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(fd, "wb") as stream:
        stream.write(data)
    command = _command(f"--apply {plan_id} --confirm {token}")
    return dict(envelope, plan_id=plan_id, confirm_token=token, expires_at=body["expires_at"],
                ttl_sec=ttl_sec, apply_command=command)


def _blocked(message, status="invalid_plan", **details):
    return dict(schema_version=SCHEMA_VERSION, action="apply", status=status, message=message, **details)


def apply_plan(plan_id, confirm_token, *, allow_running=False):
    if type(allow_running) is not bool:
        raise ValueError("allow_running 必须是布尔值")
    if not isinstance(plan_id, str) or not _PLAN_ID.fullmatch(plan_id):
        return _blocked("计划 ID 格式无效。")
    if not isinstance(confirm_token, str) or not re.fullmatch("[0-9a-f]{16}", confirm_token):
        return _blocked("确认令牌无效。")
    try:
        path = _plan_dir() / (plan_id + ".json")
        body = _load(path)
        digest = body.pop("token_hash")
        if not secrets.compare_digest(_token_hash(plan_id, confirm_token, body), digest):
            return _blocked("确认令牌不匹配或计划已变更，请重新预览。")
        if body["expires_at"] <= time.time():
            return _blocked("计划已过期，请重新预览。", "expired")
        mode = body["mode"]
        if mode not in ("recycle", "delete"):
            return _blocked("计划请求无效。")
        kind = body.get("plan_type")
        if kind == "artifact":
            current = artifacts.revalidate(body)
        else:
            if kind == "session":
                tools = {r["tool"] for r in body["expected"].values()}
            else:
                requests = body["requests"]
                if not _rule_ages(requests, clean=True):
                    return _blocked("计划请求无效。")
                tools = {RULE_MAP[q["id"]].tool for q in requests}
            running = check_running_tools(tools)
            if running and not allow_running:
                cmd = _command(f"--apply {plan_id} --confirm {confirm_token}")
                names = "、".join(t["name"] for t in running)
                return _blocked(f"{names} 仍在运行，请退出后重试。仅经单独确认才可强制执行。",
                                "blocked_running", running_tools=running, retry_command=cmd,
                                force_command=cmd + " --allow-running")
            if kind == "session":
                current = sessions.revalidate(body)
            elif _snapshot(engine.preview_many(requests, limit=0)) != body["summary"]:
                return _blocked("目标数量、体积或拦截情况已变化，请重新预览并确认。")
        if body["expires_at"] <= time.time():
            return _blocked("计划已过期，请重新预览。", "expired")
        # 并发 unlink 同一路径可能都报告成功。先在同一目录原子改名，只有领取者能执行。
        claimed = path.with_suffix(f".{secrets.token_hex(8)}.used")
        path.rename(claimed)
        claimed.unlink()
    except PermissionError:
        hint = "请向用户申请计划目录的必要权限，核准后重新预览。"
        return _blocked("系统拒绝访问清理计划。" + hint, "permission_required", grant_hint=hint)
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        return _blocked("计划不存在、已使用或无法验证，请重新预览。")
    if kind == "session":
        result = receipt(sessions.execute(body, current))
        denied = [r for r in result["items"] if r.get("access") == "permission_required"]
        return dict(result, plan_id=plan_id, plan_type=kind, scope=body["scope"], permission_required_items=denied)
    if kind == "artifact":
        return dict(receipt(artifacts.execute(body, current)), plan_id=plan_id, plan_type="artifact")
    cleaner = Cleaner()
    cleaner.run(requests, mode)
    return dict(receipt(cleaner.status()["report"]), plan_id=plan_id)
