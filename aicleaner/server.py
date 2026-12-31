"""本地 HTTP 服务：提供界面和 JSON 接口，只监听 127.0.0.1，并用随机令牌防止其他网页调用。"""
import html
import json
import mimetypes
import os
import secrets
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote

from . import APP_NAME, REPORT_TITLE, agent, ai_review, artifacts, engine, fsutil, paths, sessions
from .cleaner import Cleaner
from .rules import RULE_MAP
from .scanner import Scanner


def web_dir():
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    return os.path.join(base, "web")


def _integer(value, field):
    if type(value) is not int or value < 0:
        raise ValueError(f"{field} 必须是非负整数")
    return value


def _invalid_constant(value):
    # json.loads 默认允许 JSON 标准以外的 NaN 和 Infinity。
    raise ValueError(value)


def _requests(data, single=False):
    items = [data] if single and "items" not in data else data.get("items")
    if not isinstance(items, list) or not items:
        raise ValueError("items 必须是非空数组")
    requests, seen = [], set()
    for item in items:
        if not isinstance(item, dict) or not isinstance(item.get("id"), str):
            raise ValueError("每项必须包含字符串 id")
        rule = RULE_MAP.get(item["id"])
        if rule is None or rule.priority > 3 or rule.id in seen:
            raise ValueError("规则不存在、不可清理或重复")
        seen.add(rule.id)
        requests.append({"id": rule.id, "age": _integer(item.get("age", rule.age), "age")})
    return requests


def _artifact_request(data, clean):
    allowed = {"directory", "min_age_days", "kinds"}
    allowed.update({"rel_paths", "mode", "fingerprints"} if clean else {"limit"})
    if data.keys() - allowed or not isinstance(data.get("directory"), str):
        raise ValueError("请指定目录，检查是否含未知参数")
    if not clean:
        return 200, artifacts.scan_artifacts(**data)

    # Web 仅回收显式勾选项，绝不能因前端漏传或传空而选中全部。
    selected = data.get("rel_paths")
    if not isinstance(selected, list) or not selected or data.get("mode", "recycle") != "recycle":
        raise ValueError("产物审计只支持回收，rel_paths 必须是非空数组")
    fingerprints = data.pop("fingerprints", None)
    if fingerprints is not None and not isinstance(fingerprints, dict):
        raise ValueError("fingerprints 必须是对象")
    plan = artifacts.create_artifact_plan(**data)
    if fingerprints is not None and fingerprints != {i["rel_path"]: i["fingerprint"] for i in plan["items"]}:
        return 409, {"error": "所选产物或保留版本已变化，请重新扫描"}
    return 200, agent.apply_plan(plan["plan_id"], plan["confirm_token"])


# Web 不能自行声明当前会话、传入目标路径、强制放行或选择永久删除。
_SESSION_FIELDS = {
    "/api/sessions/list": {"tools", "min_age_days", "limit", "min_size"},
    "/api/sessions/review": {"tools", "min_age_days", "limit", "session_keys",
                             "consent_read_transcripts", "max_excerpt_chars", "ai_provider", "ai_model",
                             "ai_base_url", "ai_api_key", "consent_send_to_ai"},
    "/api/sessions/clean": {"session_keys", "scope", "mode", "fingerprints"},
}


def _session_request(route, data):
    if data.keys() - _SESSION_FIELDS[route]:
        raise ValueError("未知会话参数")
    if "session_keys" in data or route.endswith("/clean"):
        keys = data.get("session_keys")
        if not isinstance(keys, list) or not keys or not all(isinstance(k, str) and k for k in keys):
            raise ValueError("session_keys 必须是非空字符串数组")
    if route.endswith("/list"):
        data.setdefault("limit", 0)
        return 200, sessions.list_sessions(**data)
    if route.endswith("/review"):
        return 200, sessions.review_sessions(**data)

    if data.get("mode", "recycle") != "recycle" or not isinstance(data.get("fingerprints", {}), dict):
        raise ValueError("会话只支持回收，fingerprints 必须是对象")
    fingerprints = data.pop("fingerprints", None)
    try:
        plan = sessions.create_session_plan(**data)
    except PermissionError as exc:
        return 403, sessions.permission_response(exc)
    if fingerprints is not None and fingerprints != {i["key"]: i["fingerprint"] for i in plan["items"]}:
        return 409, {"error": "所选会话已变化，请刷新后重新核对"}
    result = agent.apply_plan(plan["plan_id"], plan["confirm_token"])
    if "message" in result:
        # 运行中阻断的 CLI 重试命令包含令牌，不返回给 Web。
        return 409, {"error": result["message"], "message": result["message"], "status": result["status"],
                     "running_tools": result.get("running_tools", [])}
    return 200, result


def _reveal(path):
    if not os.path.lexists(path):
        return False
    directory = not fsutil.is_link(path) and os.path.isdir(path)
    if os.name == "nt":
        args = ["explorer", path] if directory else ["explorer", "/select,", path]
    elif sys.platform == "darwin":
        args = ["open", path] if directory else ["open", "-R", path]
    else:
        args = ["xdg-open", path if directory else os.path.dirname(path)]
    try:
        subprocess.Popen(args)
    except OSError:
        return False
    return True


def _markdown(result):
    def cell(value):
        return html.escape(str(value)).replace("\\", "\\\\").replace("|", "\\|").replace(
            "\r", " ").replace("\n", " ")

    tools = {t["key"]: t["name"] for t in result["tools"]}
    items = result["items"]
    total = sum(i["total"] for i in items)
    lines = [f"# {REPORT_TITLE}", "",
             f"平台：{result['disk']['platform']} · {len(items)} 项 · 合计 {fsutil.format_size(total)}（{total} 字节）",
             "", "| 工具 | 项目 | 优先级 | 文件数 | 占用 | 占用（字节） | 路径 |",
             "| --- | --- | --- | ---: | ---: | ---: | --- |"]
    for item in items:
        fields = (tools.get(item["tool"], item["tool"]), item["name"],
                  result["priorities"][str(item["priority"])]["label"],
                  item["files"], fsutil.format_size(item["total"]), item["total"], "、".join(item["paths"]))
        lines.append("| " + " | ".join(map(cell, fields)) + " |")
    return "\n".join(lines) + "\n"


class App:
    def __init__(self):
        self.token = secrets.token_urlsafe(24)
        self.scanner = Scanner()
        self.cleaner = Cleaner()
        self.busy = threading.Lock()

    def start_scan(self, ids=None):
        if not self.busy.acquire(blocking=False):
            return False

        def job():
            try:
                self.scanner.scan(ids)
            finally:
                self.busy.release()
        threading.Thread(target=job, daemon=True).start()
        return True

    def start_clean(self, requests, mode):
        if not self.busy.acquire(blocking=False):
            return False

        def job():
            try:
                report = self.cleaner.run(requests, mode)
                self.scanner.scan([r["id"] for r in report])  # 清理后只重扫这些项
            finally:
                self.busy.release()
        threading.Thread(target=job, daemon=True).start()
        return True


def make_handler(app, port_ref):
    class Handler(BaseHTTPRequestHandler):
        server_version = APP_NAME

        def log_message(self, *args):
            pass

        def _send(self, code, body, ctype="application/json; charset=utf-8", filename=None):
            if isinstance(body, (dict, list)):
                body = json.dumps(body, ensure_ascii=False).encode("utf-8", "backslashreplace")
            elif isinstance(body, str):
                body = body.encode("utf-8", "replace")
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            if ctype.startswith("text/html"):
                self.send_header("Content-Security-Policy",
                                 "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
                                 "img-src 'self' data:; object-src 'none'; base-uri 'none'; "
                                 "frame-ancestors 'none'; form-action 'none'")
            if filename:
                self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
            self.end_headers()
            self.wfile.write(body)

        def _host_ok(self):
            host = (self.headers.get("Host") or "").lower()
            return host in (f"127.0.0.1:{port_ref[0]}", f"localhost:{port_ref[0]}")

        def _auth_ok(self):
            token = self.headers.get("X-Token", "")
            return token.isascii() and secrets.compare_digest(token, app.token)

        def _json(self):
            lengths = self.headers.get_all("Content-Length", ["0"])
            raw = lengths[0].strip()
            if (self.headers.get("Transfer-Encoding") is not None or len(lengths) != 1
                    or not raw.isascii() or not raw.isdecimal() or len(raw) > 10):
                raise ValueError("Content-Length 无效")
            n = int(raw)
            if n > 1_000_000:
                raise ValueError("Content-Length 超过 1000000 字节")
            if not n:
                return {}
            try:
                self.connection.settimeout(5)
                body = self.rfile.read(n)
            except TimeoutError:
                raise ValueError("读取请求体超时") from None
            if len(body) != n:
                raise ValueError("Content-Length 与请求体长度不符")
            try:
                data = json.loads(body.decode("utf-8"), parse_constant=_invalid_constant)
            except (ValueError, RecursionError):
                raise ValueError("JSON 格式无效") from None
            if not isinstance(data, dict):
                raise ValueError("请求体必须是 JSON 对象")
            return data

        def do_GET(self):
            if not self._host_ok():
                return self._send(403, {"error": "forbidden"})
            route, _, query = self.path.partition("?")
            if route in ("/", "/index.html"):
                with open(os.path.join(web_dir(), "index.html"), encoding="utf-8") as f:
                    html = f.read().replace("__TOKEN__", app.token)
                return self._send(200, html, "text/html; charset=utf-8")
            if route.startswith("/assets/"):
                name = unquote(route[len("/assets/"):])
                root = web_dir()
                if name == "mark.svg":
                    root = os.path.join(os.path.dirname(root), "assets")
                full = os.path.normpath(os.path.join(root, name))
                if ("\0" in name or not paths.is_within(full, root)
                        or not paths.is_within(os.path.realpath(full), os.path.realpath(root))
                        or not os.path.isfile(full)):
                    return self._send(404, {"error": "not found"})
                ctype = mimetypes.guess_type(full)[0] or "application/octet-stream"
                if ctype.startswith("text/") or ctype.endswith("javascript"):
                    ctype += "; charset=utf-8"
                with open(full, "rb") as f:
                    return self._send(200, f.read(), ctype)
            if not self._auth_ok():
                return self._send(401, {"error": "unauthorized"})
            if route == "/api/sessions/ai-backends":
                return self._send(200, ai_review.detect_backends())
            if route == "/api/status":
                return self._send(200, {"scan": app.scanner.status(), "clean": app.cleaner.status(),
                                        "busy": app.busy.locked()})
            if route == "/api/result":
                return self._send(200, app.scanner.result or {})
            if route == "/api/export":
                fmt = parse_qs(query, keep_blank_values=True).get("format", ["json"])
                if fmt not in (["json"], ["md"]):
                    return self._send(400, {"error": "format 必须是 json 或 md"})
                result = app.scanner.result
                if result is None:
                    return self._send(409, {"error": "请先完成扫描"})
                if fmt == ["md"]:
                    return self._send(200, _markdown(result), "text/markdown; charset=utf-8", "prune-report.md")
                return self._send(200, result, filename="prune-report.json")
            return self._send(404, {"error": "not found"})

        def do_POST(self):
            if not self._host_ok() or not self._auth_ok():
                return self._send(403, {"error": "forbidden"})
            route = self.path.split("?", 1)[0]
            try:
                data = self._json()
                if route in ("/api/preview", "/api/clean"):
                    items = _requests(data, single=route == "/api/preview")
                if route == "/api/reveal":
                    if not isinstance(data.get("id"), str):
                        raise ValueError("id 必须是字符串")
                    idx = _integer(data.get("index", 0), "index")
            except ValueError as exc:
                return self._send(400, {"error": str(exc)})
            if route == "/api/scan":
                return self._send(200, {"ok": app.start_scan()})
            if route == "/api/processes":
                return self._send(200, {"tools": app.scanner.refresh_processes()})
            if route == "/api/sessions/review":
                if data.get("consent_read_transcripts") is not True:
                    prompt = "是否授权只读解析所选会话的本地聊天记录，并自动脱敏密钥？"
                    return self._send(403, {"status": "consent_required", "error": prompt, "consent_prompt": prompt})
                if data.get("ai_provider") not in (None, "none") and data.get("consent_send_to_ai") is not True:
                    prompt = "是否授权将所选会话的已脱敏摘要发送给所选 AI 进行语义评审？此操作可能使用外部接口。"
                    return self._send(403, {"status": "ai_consent_required", "error": prompt,
                                            "ai_consent_prompt": prompt})
            if route in ("/api/artifacts/scan", "/api/artifacts/clean") or route in _SESSION_FIELDS:
                if not app.busy.acquire(blocking=False):
                    return self._send(409, {"error": "正在扫描或清理"})
                try:
                    if route in _SESSION_FIELDS:
                        status, result = _session_request(route, data)
                    else:
                        status, result = _artifact_request(data, clean=route.endswith("/clean"))
                except (ValueError, OSError) as exc:
                    status, result = 400, {"error": str(exc)}
                finally:
                    app.busy.release()
                return self._send(status, result)
            if route == "/api/preview":
                if not app.busy.acquire(blocking=False):
                    return self._send(409, {"error": "正在扫描或清理"})
                try:
                    preview = engine.preview_many(items)
                finally:
                    app.busy.release()
                return self._send(200, preview)
            if route == "/api/clean":
                mode = data.get("mode", "recycle")
                if mode not in ("delete", "recycle"):
                    return self._send(400, {"error": "mode 必须是 recycle 或 delete"})
                return self._send(200, {"ok": app.start_clean(items, mode)})
            if route == "/api/reveal":
                ps = app.scanner.path_of(data["id"])
                return self._send(200, {"ok": idx < len(ps) and _reveal(ps[idx])})
            return self._send(404, {"error": "not found"})

    return Handler


def serve(port=0):
    app = App()
    port_ref = [port]
    httpd = ThreadingHTTPServer(("127.0.0.1", port), make_handler(app, port_ref))
    port_ref[0] = httpd.server_address[1]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return app, httpd, f"http://127.0.0.1:{port_ref[0]}/"


__all__ = ["serve", "App", "paths"]
