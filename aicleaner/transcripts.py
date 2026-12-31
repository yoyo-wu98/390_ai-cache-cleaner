"""已获授权的聊天记录抽样。只接收调用方已验证、以二进制只读打开的文件。"""
import io
import json
import re


_BLOCK = 128 * 1024
_MASK = "[REDACTED]"
_PEM_END = r"-----END (?:[A-Z0-9 -]{1,64} )?PRIVATE KEY-----"
_PEM = re.compile(r"-----BEGIN (?:[A-Z0-9 -]{1,64} )?PRIVATE KEY-----.*?(?:" + _PEM_END + r"|\Z)",
                  re.I | re.S)
_CREDENTIAL = re.compile(
    r"sk-[\w-]{12,}|gh[pousr]_[\w-]{12,}|AIza[\w-]{20,}|Bearer\s+[\w./+=~-]{10,}"
    r"""|["'`]?(?:api[_-]?key|token|secret|password|passwd)(?:\\*["'`])?\s*[:=]\s*"""
    r"""(?:\\+["'][^\r\n]*|"(?:\\.|[^"\\])*"?|'(?:\\.|[^'\\])*'?|`[^`]*`?"""
    r"""|(?:Bearer\s+)?[^\s,'"]+)""",
    re.I | re.S,
)


def _redact(text, sensitive_values=()):
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\ud800-\udfff]", "", text)
    # 先移除整个密钥块，避免字段匹配先吞掉 BEGIN 标记。抽样遇到孤立 END 也不输出残片。
    text, blocks = _PEM.subn(_MASK, text)
    if re.search(_PEM_END, text, re.I):
        return _MASK, blocks + 1
    text, fields = _CREDENTIAL.subn(_MASK, text)
    # 自定义接口密钥不一定有可识别的前缀；在摘录截断之前匹配完整值。
    for value in sensitive_values:
        if value and value in text:
            fields += text.count(value)
            text = text.replace(value, _MASK)
    return text, blocks + fields


def redact_text(text, sensitive_values=()):
    return _redact(text, sensitive_values)[0]


def _zstd_head(stream):
    try:
        from compression import zstd
    except ImportError:
        return [], False, "需要 zstd 支持，已基于元数据评估"

    # 同时限制输入、窗口和输出，避免压缩比极高或大量空帧导致无界读取。
    raw = io.BytesIO(stream.read(_BLOCK))
    data = bytearray()
    options = {zstd.DecompressionParameter.window_log_max: 23}
    try:
        with zstd.ZstdFile(raw, options=options) as reader:
            while len(data) < _BLOCK:
                part = reader.read1(_BLOCK - len(data))
                if not part:
                    return [data], False, ""
                data.extend(part)
    except (zstd.ZstdError, EOFError):
        if not data:
            return [], True, "无法解压 zstd，已基于元数据评估"
    return [data], True, "仅抽样 zstd 头部，轮次为样本计数"


def _samples(stream, filename):
    if filename.endswith((".zst", ".zstd")):
        return _zstd_head(stream)
    size = stream.seek(0, io.SEEK_END)
    stream.seek(0)
    if size <= 2 * _BLOCK:
        return [stream.read(size)], False, ""
    head = stream.read(_BLOCK)
    stream.seek(-_BLOCK, io.SEEK_END)
    return [head, stream.read(_BLOCK)], True, "仅抽样首尾各 128 KiB，轮次为样本计数"


def _array_rows(text, tail):
    """从完整的 [ 或 ] 一端起算深度，只解码完整消息，不把内层对象当作消息。"""
    text = text.strip()
    if not text or not (text.endswith("]") if tail else text.startswith("[")):
        return
    opening, closing = ("]}", "[{") if tail else ("[{", "]}")
    indices = range(len(text) - 2, -1, -1) if tail else range(1, len(text))
    quoted = False
    depth = 0
    spans = []
    for i in indices:
        char = text[i]
        if char == '"':
            j = i
            while j and text[j - 1] == "\\":
                j -= 1
            if (i - j) % 2 == 0:
                quoted = not quoted
        elif not quoted and char in opening:
            if not depth:
                start = i
            depth += 1
        elif not quoted and char in closing:
            if not depth:
                break
            depth -= 1
            if not depth:
                spans.append((i, start) if tail else (start, i))
    for left, right in reversed(spans) if tail else spans:
        yield text[left:right + 1]


def _rows(chunks, filename):
    for i, block in enumerate(chunks):
        text = block.decode("utf-8-sig", "replace")
        if filename.endswith(".json"):
            lines = _array_rows(text, tail=bool(i))
        else:
            # 尾块首行可能来自截断的工具参数，不将其解释为独立消息。
            lines = (text.partition("\n")[2] if i else text).split("\n")
        for line in lines:
            if line.strip():
                try:
                    obj = json.loads(line)
                except (ValueError, RecursionError):
                    continue
                if isinstance(obj, dict):
                    yield obj


_USER = ("user", "human", "user_message", "user_input", "user_explicit", "task", "user_feedback")
_ASSISTANT = ("assistant", "assistant_message", "agent", "agent_message", "planner_response",
              "model", "model_response", "text", "completion_result", "followup", "plan_mode_response")
_TOOL = ("tool", "tool_use", "tool_call", "tool.use", "tool.call", "toolcall",
         "function_call", "custom_tool_call", "command", "use_mcp_server")


def _text_part(part):
    if isinstance(part, dict) and part.get("type") == "text" and isinstance(part.get("text"), str):
        return {"role": "assistant", "text": part["text"]}
    return {}


def _event(row):
    """把 Kimi wire 事件投影为普通消息；拆开 data 前先排除工具内容和推理。"""
    event = row.get("event")
    kind = row.get("type") or event
    kind = kind.lower() if isinstance(kind, str) else ""
    if kind == "turn.prompt" or event == "turn.prompt":
        origin = row.get("origin")
        if "origin" in row and not (isinstance(origin, dict) and origin.get("kind") == "user"):
            return {}
        return {"role": "user", "content": row.get("input") or row.get("content") or row.get("text")}
    if kind == "context.append_loop_event":
        if not isinstance(event, dict):
            return {}
        if event.get("type") == "content.part":
            return _text_part(event.get("part"))
        tag = event.get("type")
        return {"role": "tool_call"} if isinstance(tag, str) and tag.lower() in _TOOL else {}

    # 旧版 TurnBegin / ContentPart / ToolCall 常包在 message.payload 中。
    if kind in ("turnbegin", "contentpart"):
        payload = row.get("payload") or row.get("data") or row
        if not isinstance(payload, dict):
            return {}
        if kind == "turnbegin":
            return {"role": "user", "content": payload.get("user_input")}
        return _text_part(payload.get("part", payload))
    # 外层可能同时有 type="event" 和 event="tool_result"，不能把结果里的 role 当成对话。
    for label in (row.get("type"), event, row.get("role")):
        if not isinstance(label, str):
            continue
        tag = label.lower()
        if tag in _TOOL:
            return {"role": "tool_call"}
        if any(marker in tag for marker in ("think", "reasoning", "tool", "function_call")):
            return {}
    return row


def _message(row):
    """只投影对话文本；工具参数、返回值、推理及未知事件不作为聊天摘录。"""
    if row.get("type") in ("response_item", "event_msg") and isinstance(row.get("payload"), dict):
        row = row["payload"]
    if isinstance(row.get("step"), dict):
        row = row["step"]
    row = _event(row)
    if "role" not in row and isinstance(row.get("data"), dict):
        row = _event({"type": row.get("type"), **row["data"]})
    msg = _event(row["message"]) if isinstance(row.get("message"), dict) else row
    kind = (msg.get("role") or row.get("role") or row.get("say") or row.get("ask")
            or row.get("type") or row.get("source"))
    kind = kind.lower() if isinstance(kind, str) else ""
    if kind in ("message", "step"):
        kind = row["source"].lower() if isinstance(row.get("source"), str) else ""
    role = "user" if kind in _USER else "assistant" if kind in _ASSISTANT else ""
    tools = msg.get("tool_calls")
    calls = len(tools) if isinstance(tools, list) else int(kind in _TOOL)
    if not role:
        return "", "", calls
    body = (msg.get("content") or msg.get("parts") or msg.get("text") or msg.get("message")
            or msg.get("summary") or msg.get("step_summary"))
    if not body and isinstance(msg.get(kind), dict):
        details = msg[kind]
        body = details.get("items") or details.get("response") or details.get("text")
    if isinstance(body, list):
        pieces = []
        for part in body:
            if isinstance(part, str):
                pieces.append(part)
            elif isinstance(part, dict):
                tag = part.get("type", "text")
                if tag in _TOOL:
                    calls += 1
                elif tag in ("input_text", "output_text", "text") and isinstance(part.get("text"), str):
                    pieces.append(part["text"])
        body = "\n".join(pieces)
    return role, body.strip() if isinstance(body, str) else "", calls


def read_digest(stream, filename, max_excerpt_chars, *, sensitive_values=()):
    filename = filename.lower()
    chunks, sampled, note = _samples(stream, filename)
    digest = dict(turns=0, first_request="", last_request="", last_reply="", redacted_count=0,
                  truncated=sampled, tool_calls=0)

    def excerpt(text):
        safe, count = _redact(text, sensitive_values)
        digest["redacted_count"] += count
        digest["truncated"] |= len(safe) > max_excerpt_chars
        return safe[:max_excerpt_chars]

    # Codex 常同时写入 event_msg 和 response_item，同一角色优先使用后者，避免重复计数。
    events, messages = {}, {}
    for row in _rows(chunks, filename):
        role, text, calls = _message(row)
        digest["tool_calls"] += calls
        if text:
            source = events if row.get("type") == "event_msg" else messages
            source.setdefault(role, []).append(text)
    requests = messages.get("user") or events.get("user", [])
    replies = messages.get("assistant") or events.get("assistant", [])
    digest["turns"] = len(requests)
    if requests:
        digest["first_request"] = excerpt(requests[0])
        digest["last_request"] = excerpt(requests[-1]) if len(requests) > 1 else digest["first_request"]
    if replies:
        digest["last_reply"] = excerpt(replies[-1])
    if not requests and not replies and not note:
        note = "未识别有效对话，已基于元数据评估"
    return digest, note
