"""Prune · AI 空间修剪 — 启动入口。

    python app.py            打开桌面窗口（需要 pywebview，否则自动用浏览器）
    python app.py --browser  用默认浏览器打开
    python app.py --report   只在终端输出扫描报告，不启动界面
    python app.py --clean --tool cursor  预览 Cursor 的安全清理项
    python app.py --artifacts ./output  只读检查指定目录中的旧版、备份与中间产物
    python app.py --sessions  列出跨工具会话与产物，不读聊天正文
    python app.py --serve --port 8765   只启动本地服务（开发调试用）
"""
import argparse
import errno
import json
import os
import sys
import time
import webbrowser

from aicleaner.fsutil import format_size as fmt


def _json(data):
    print(json.dumps(data, ensure_ascii=False))


def _output(data, style):
    from aicleaner import agent

    if style in ("agent", "json"):
        _json(data)
    else:
        print(agent.format_agent_markdown(data))


def report(args, filters):
    from aicleaner import agent
    from aicleaner.rules import PRIORITIES
    from aicleaner.scanner import TOOL_NAMES

    if args.format in ("agent", "agent-md"):
        return _output(agent.scan_caches(**filters, fast=args.fast, min_size=args.min_size,
                                         limit=args.limit, verbose=args.verbose), args.format)
    res = agent.scan_result(**filters, fast=args.fast)
    items = res["items"] = [i for i in res["items"] if i["total"] >= args.min_size]
    if args.format == "json":
        return _json(res)
    print(f"扫描用时 {res['elapsed']} 秒，共发现 {len(items)} 项，合计 {fmt(sum(i['total'] for i in items))}\n")
    for pri in sorted(PRIORITIES):
        group = [i for i in items if i["priority"] == pri]
        if not group:
            continue
        print(f"== {PRIORITIES[pri]['label']}（{fmt(sum(i['total'] for i in group))}）")
        for i in group:
            age = i.get("selected_age_days", i["default_age"]) if i["age_by"] else 0
            clean = agent.cleanable_size(i)
            tip = f"  可清理 {fmt(clean)}" + (f"（{age} 天前）" if age else "") if i["selectable"] else ""
            print(f"  {fmt(i['total']):>10}  {TOOL_NAMES.get(i['tool'], i['tool'])} / {i['name']}{tip}")
        print()


def clean(args, filters):
    from aicleaner import agent, engine, paths
    from aicleaner.cleaner import Cleaner
    from aicleaner.scanner import TOOL_NAMES

    requests = agent.select_requests(**filters, age_days=args.age, min_size=args.min_size)
    if args.save_plan or (not args.yes and args.format in ("agent", "agent-md")):
        preview = agent.create_plan(requests, args.mode) if args.save_plan else agent.preview_clean(requests, args.mode)
        if args.format in ("agent", "agent-md"):
            preview = agent.plan_view(preview, args.limit, args.verbose)
        return _output(preview, args.format)
    if not args.yes:
        preview = engine.preview_many(requests, limit=10 if args.format == "json" else 3)
        preview["items"] = [i for i in preview["items"] if i["count"] or i["blocked"]]
        if args.format == "json":
            return _json(dict(preview, dry_run=True, mode=args.mode))
        scope = "指定规则" if args.rule else "优先级 " + "、".join(map(str, args.priority or [1]))
        print(f"只读预览（dry-run，{scope}，{args.mode}），未删除任何内容。")
        for item in preview["items"]:
            print(f"{TOOL_NAMES[item['tool']]} / {item['name']} [{item['id']}]："
                  f"{item['count']} 项，{fmt(item['size'])}，拦截 {item['blocked']} 项")
            for sample in item["samples"]:
                print(f"  {fmt(sample['size']):>10}  {sample['path']}")
        print(f"合计 {preview['count']} 项，预计可释放 {fmt(preview['size'])}，"
              f"拦截 {preview['blocked']} 项。确认执行需显式传入 --yes。")
        return

    cleaner = Cleaner()
    items = cleaner.run(requests, args.mode)
    result = cleaner.status()["report"]
    blocked = sum(i["blocked"] for i in items)
    if args.format in ("agent", "agent-md"):
        _output(agent.receipt(result), args.format)
    elif args.format == "json":
        _json(dict(result, dry_run=False, blocked=blocked))
    else:
        for item in items:
            if item["removed"] or item["failed"] or item["blocked"]:
                print(f"{item['name']} [{item['id']}]：{fmt(item['freed'])}，"
                      f"失败 {item['failed']} 项，拦截 {item['blocked']} 项")
                for error in item["errors"]:
                    print(f"  {error}", file=sys.stderr)
        trash = "废纸篓" if paths.platform_name() == "macos" else "回收站"
        action = "已永久删除" if args.mode == "delete" else f"已移入{trash}（清空后释放空间）"
        print(f"{action} {fmt(result['freed'])}，失败 {result['failed']} 项，拦截 {blocked} 项。")
    return 1 if result["failed"] or blocked else 0


def audit_artifacts(args):
    from aicleaner import artifacts

    filters = dict(min_age_days=7 if args.age is None else args.age, kinds=args.kind,
                   rel_paths=args.select, min_size=args.min_size)
    if args.save_plan:
        result = artifacts.create_artifact_plan(args.artifacts, mode=args.mode, **filters)
    else:
        result = artifacts.scan_artifacts(args.artifacts, limit=args.limit, **filters)
    return _output(result, args.format)


def audit_sessions(args):
    from aicleaner import sessions

    if args.save_plan:
        try:
            plan = sessions.create_session_plan(args.session_key, scope=args.scope or "intermediates",
                                                mode=args.mode, current_session=args.current_session)
        except PermissionError as exc:
            denied = sessions.permission_response(exc)
            if args.format in ("agent", "json"):
                _json(denied)
            else:
                print(denied["grant_hint"])
            return 3
        return _output(plan, args.format)
    filters = dict(tools=args.tool, min_age_days=args.age or 0, min_size=args.min_size,
                   current_session=args.current_session, limit=args.limit)
    if args.review:
        result = sessions.review_sessions(session_keys=args.session_key,
                                          consent_read_transcripts=args.read_transcripts,
                                          ai_provider=args.ai_provider, ai_model=args.ai_model,
                                          ai_base_url=args.ai_base_url,
                                          consent_send_to_ai=args.ai_consent_send, **filters)
    else:
        result = sessions.list_sessions(**filters)
    _output(result, args.format)
    return 3 if result.get("status") in ("consent_required", "ai_consent_required") else 0


def _session_options(ap, a):
    ai_options = a.ai_consent_send or any(v is not None for v in (a.ai_provider, a.ai_model, a.ai_base_url))
    if ai_options and not (a.sessions and a.review):
        ap.error("AI 评审选项仅用于 --sessions --review")
    if not a.sessions:
        if a.review or a.read_transcripts or a.session_key or a.scope or a.current_session is not None:
            ap.error("会话选项需配合 --sessions 使用")
        return
    if a.priority or a.rule or a.exclude_rule or a.exclude_tool or a.fast or a.verbose:
        ap.error("会话审计不接受缓存规则筛选、--fast 或 --verbose")
    if a.current_session is not None and not a.current_session.strip():
        ap.error("--current-session 不能为空")
    if any(not key.strip() for key in a.session_key or ()):
        ap.error("--session-key 不能为空")
    if a.read_transcripts and not a.review:
        ap.error("--read-transcripts 仅用于 --sessions --review")
    if a.save_plan:
        if a.review or not a.session_key:
            ap.error("会话计划必须用 --session-key 指定目标，不能同时 --review")
        if a.tool or a.age is not None or a.min_size is not None or a.limit is not None:
            ap.error("会话计划只接受明确的会话键，不能附加筛选或数量限制")
    elif a.scope or a.mode or (a.session_key and not a.review):
        ap.error("仅会话计划接受 --scope 和 --mode；--session-key 需配合 --review 或 --save-plan")


def _parse(ap):
    from aicleaner import agent, ai_review, artifacts

    ap.add_argument("--browser", action="store_true", help="用浏览器打开界面")
    ap.add_argument("--serve", action="store_true", help="只启动本地服务，不打开窗口")
    ap.add_argument("--port", type=int)
    ap.add_argument("--fake-root", help="测试用：把用户目录指向这个文件夹")
    action = ap.add_mutually_exclusive_group()
    action.add_argument("--report", action="store_true", help="只输出扫描报告")
    action.add_argument("--clean", action="store_true", help="默认只预览优先级 1 的安全清理项")
    action.add_argument("--describe", action="store_true", help="输出 Agent 接口清单")
    action.add_argument("--inspect", metavar="RULE_ID", help="检视单条规则及精确预览")
    action.add_argument("--artifacts", metavar="DIR", help="只读审计指定目录的旧版、备份与中间产物")
    action.add_argument("--sessions", action="store_true", help="列出跨工具会话与产物，不读聊天正文")
    action.add_argument("--ai-backends", action="store_true", help="只读检测本地服务、API 环境变量和 AI CLI")
    action.add_argument("--apply", metavar="PLAN_ID", help="执行已确认计划")
    action.add_argument("--mcp", action="store_true", help="启动 MCP stdio 服务")
    ap.add_argument("--json", action="store_true", help="输出 JSON，单独使用时输出扫描报告")
    ap.add_argument("--format", choices=("text", "json", "agent", "agent-md"), help="输出格式")
    ap.add_argument("--tool", action="append", metavar="KEY", help="按工具筛选，可重复")
    ap.add_argument("--priority", action="append", type=int, help="指定级别 1–5，可重复")
    ap.add_argument("--rule", action="append", metavar="ID[:DAYS]", help="指定规则和可选天数，可重复")
    ap.add_argument("--exclude-rule", action="append", metavar="ID", help="排除规则，可重复")
    ap.add_argument("--exclude-tool", action="append", metavar="KEY", help="排除工具，可重复")
    ap.add_argument("--kind", action="append", choices=tuple(artifacts.KINDS), help="指定产物类型，可重复")
    ap.add_argument("--select", action="append", metavar="REL_PATH", help="按扫描返回的相对路径精选产物，可重复")
    ap.add_argument("--review", action="store_true", help="评估会话重要性，跨会话读取须先获授权")
    ap.add_argument("--read-transcripts", action="store_true", help="明确授权本次 Review 只读解析聊天记录并脱敏")
    ap.add_argument("--ai-provider", choices=ai_review.AI_PROVIDERS, help="评审引擎，默认 none（离线规则）")
    ap.add_argument("--ai-model", metavar="MODEL", help="指定 AI 评审模型")
    ap.add_argument("--ai-base-url", metavar="URL", help="OpenAI 兼容 API 地址；密钥仅从环境变量读取")
    ap.add_argument("--ai-consent-send", action="store_true", help="明确授权将本次脱敏摘要发送给所选 AI")
    ap.add_argument("--session-key", action="append", metavar="KEY", help="指定 Review 或计划的会话键，可重复")
    ap.add_argument("--current-session", metavar="ID", help="本会话真实 ID，默认取 AICLEAN_CURRENT_SESSION")
    ap.add_argument("--scope", choices=("intermediates", "all"), help="会话计划默认仅中间产物，all 还包含聊天记录")
    ap.add_argument("--min-size", help="按总占用筛选，如 500KB、10MB、1GB 或字节数")
    ap.add_argument("--limit", type=int, help="上限：Agent 默认 20，产物和会话默认 30，Review 默认 15，0 不限")
    ap.add_argument("--fast", action="store_true", help="跳过未识别目录")
    ap.add_argument("--verbose", action="store_true", help="Agent 扫描展示更多样本和路径")
    confirm = ap.add_mutually_exclusive_group()
    confirm.add_argument("--dry-run", action="store_true", help="只预览，不清理")
    confirm.add_argument("--yes", action="store_true", help="确认执行 --clean")
    ap.add_argument("--save-plan", action="store_true", help="只读预览并保存一次性计划")
    ap.add_argument("--confirm", metavar="TOKEN", help="确认执行 --apply 指定的计划")
    ap.add_argument("--allow-running", action="store_true", help="用户单独授权后允许软件运行时执行计划")
    ap.add_argument("--mode", choices=("recycle", "delete"), help="回收或永久删除，默认回收")
    ap.add_argument("--age", type=int, metavar="DAYS", help="天数阈值（目录产物默认 7，会话默认 0）")
    a = ap.parse_args()
    if a.port is not None and not 0 <= a.port <= 65535:
        ap.error("--port 必须在 0 到 65535 之间")
    if a.fake_root is not None:
        if not a.fake_root.strip():
            ap.error("--fake-root 不能为空")
        os.environ["AICLEAN_FAKE_ROOT"] = os.path.abspath(a.fake_root)
    audit = a.artifacts is not None
    _session_options(ap, a)
    if (a.kind or a.select) and not audit:
        ap.error("--kind、--select 仅用于 --artifacts")
    if a.age is not None and not (a.clean or a.inspect is not None or audit or a.sessions):
        ap.error("--age 需配合 --clean、--inspect、--artifacts 或 --sessions 使用")
    if not a.clean and (a.yes or a.dry_run):
        ap.error("--yes、--dry-run 仅用于 --clean")
    if not (a.clean or audit or a.sessions) and (a.save_plan or a.mode):
        ap.error("--save-plan、--mode 需配合 --clean、--artifacts 或 --sessions 使用")
    if audit and a.mode and not a.save_plan:
        ap.error("产物审计仅在 --save-plan 时指定 --mode")
    if a.yes and a.save_plan:
        ap.error("--save-plan 只能预览，不能与 --yes 一起使用")
    if (a.apply is None) != (a.confirm is None) or (a.allow_running and a.apply is None):
        ap.error("--apply 和 --confirm 必须同时提供，--allow-running 仅用于 --apply")
    if (a.mcp and (a.json or a.format)) or (a.describe and a.format not in (None, "json")):
        ap.error("--mcp 和 --describe 使用固定输出协议，不能指定其他格式")
    explicit = a.json or a.format
    if a.json and a.format not in ("agent", "agent-md"):
        a.format = "json"
    a.format = a.format or "text"
    special = (a.mcp or a.describe or a.apply is not None or a.inspect is not None
               or audit or a.sessions or a.ai_backends)
    a.report = a.report or bool(explicit and not special and not a.clean)
    if (a.browser or a.serve or a.port is not None) and (special or a.report or a.clean):
        ap.error("界面或端口选项不能与扫描、清理或协议命令一起使用")
    filters = dict(tools=a.tool, priorities=a.priority, rules=a.rule, exclude_tools=a.exclude_tool,
                   exclude_rules=a.exclude_rule)
    if audit:
        if any(filters.values()) or a.fast or a.verbose:
            ap.error("产物审计不接受缓存规则筛选、--fast 或 --verbose")
        if a.save_plan and a.limit:
            ap.error("产物计划须完整列出目标，--limit 仅限制扫描展示；请用 --select 精选目标")
    elif not (a.clean or a.report or a.sessions) and (any(filters.values()) or a.fast or a.min_size is not None):
        ap.error("筛选参数需配合 --report、--format、--json 或 --clean 使用")
    if not (audit or a.sessions) and (a.limit is not None or a.verbose):
        if a.format not in ("agent", "agent-md") or not (a.report or (a.clean and not a.yes)):
            ap.error("--limit、--verbose 仅用于 Agent 扫描或预览视图，不限制实际执行范围")
    if a.limit is not None and a.limit < 0:
        ap.error("--limit 必须是非负整数")
    if a.limit is None:
        a.limit = 15 if a.review else 30 if audit or a.sessions else 20
    a.min_size = agent.parse_size(a.min_size if a.min_size is not None else 0)
    a.mode = a.mode or "recycle"
    return a, filters


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        super().error("参数错误：" + message.replace("not allowed with argument", "不能同时使用")
                      .replace("expected one argument", "缺少参数值")
                      .replace("invalid choice", "无效选项").replace("invalid int value", "需要整数"))


def main():
    from aicleaner import APP_NAME, APP_TITLE, __version__, agent

    ap = _Parser(description=APP_TITLE, allow_abbrev=False)
    ap.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    options = {value.partition("=")[0] for value in sys.argv[1:]}
    if "--ai-api-key" in options:
        # argparse 对未知参数会原样回显其值。
        ap.error("禁止传入 API 密钥参数，请使用环境变量")
    if options & {"--help", "-h", "--version"} and options & {"--mcp", "--describe", "--json", "--format"}:
        ap.error("帮助或版本信息不能与结构化输出一起使用")
    try:
        args, filters = _parse(ap)
        if args.mcp:
            from aicleaner.mcp_server import serve
            return serve()
        if hasattr(sys.stdout, "reconfigure"):
            sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")
        if args.describe:
            return _json(agent.schema_manifest())
        if args.inspect is not None:
            return _output(agent.inspect_rule(args.inspect, args.age), args.format)
        if args.artifacts is not None:
            return audit_artifacts(args)
        if args.sessions:
            return audit_sessions(args)
        if args.ai_backends:
            from aicleaner import ai_review
            return _output(ai_review.detect_backends(), args.format)
        if args.apply is not None:
            result = agent.apply_plan(args.apply, args.confirm, allow_running=args.allow_running)
            _output(result, args.format)
            return {"ok": 0, "partial": 1}.get(result["status"], 3)
        if args.clean:
            return clean(args, filters)
        if args.report:
            return report(args, filters)
    except ValueError as exc:
        ap.error(str(exc))
    except OSError as exc:
        print(f"系统操作失败：{exc}", file=sys.stderr)
        return 3

    from aicleaner.server import serve

    try:
        _, httpd, url = serve(args.port or 0)
    except OSError as exc:
        if exc.errno == errno.EADDRINUSE or getattr(exc, "winerror", None) == 10048:
            ap.error(f"端口 {args.port} 已被占用，请更换 --port 或使用 --port 0 自动选择空闲端口")
        raise
    webview = None
    if not args.browser and not args.serve:
        try:
            import webview
        except ImportError:
            webview = None
    if webview:
        webview.create_window(APP_TITLE, url, width=1360, height=880, min_size=(960, 640))
        webview.start()
    else:
        print(f"{APP_NAME} 已启动：{url}  （按 Ctrl+C 退出）", flush=True)
        if not args.serve:
            webbrowser.open(url)
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            pass
    httpd.shutdown()


if __name__ == "__main__":
    sys.exit(main())
