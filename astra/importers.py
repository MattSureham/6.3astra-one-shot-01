"""Parse one explicitly supplied transcript. No discovery or file access.

All records remain historical evidence. Their source roles convey no authority
over the running application.
"""

import hashlib
import io
import json
import math
import re
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

MAX_IMPORT_BYTES = 64 * 1024 * 1024
MAX_ROWS = 100_000
_ROLES = ("user", "assistant", "tool", "system")
_HIDDEN_BLOCKS = {
    "thinking",
    "redacted_thinking",
    "reasoning",
    "analysis",
    "image",
    "input_image",
    "input_audio",
    "image_url",
    "document",
    "agent_reasoning",
    "encrypted_reasoning",
}
_HIDDEN_FIELDS = _HIDDEN_BLOCKS | {
    "reasoning_content",
    "reasoning_details",
    "encrypted_content",
    "signature",
    "base_instructions",
    "local_images",
    "images",
    "local_audio",
    "audio",
    "api_key",
    "apikey",
    "access_token",
    "refresh_token",
    "auth_token",
    "password",
    "private_key",
    "authorization",
    "cookie",
    "set-cookie",
}
_THINK = re.compile(r"^\s*<think>.*?(?:</think>\s*|$)", re.IGNORECASE | re.DOTALL)
_PRIVATE_TOOLS = {"think", "thinking", "reasoning", "sequentialthinking", "sequential_thinking"}


def _clean(value: Any, hidden_calls: set[str], depth: int = 0, assistant: bool = False) -> Any:
    """Keep traceable source fields but remove private and non-text blocks."""
    if depth > 64:
        raise ValueError("嵌套层级过深")
    if isinstance(value, dict):
        kind = str(value.get("type", "")).casefold()
        if kind in _HIDDEN_BLOCKS:
            return {}
        # Some provider adapters serialize reasoning as a pseudo-tool, including
        # a separate completion row. Neither half belongs in shared evidence.
        if kind in ("function_call", "custom_tool_call", "tool_use"):
            if str(value.get("name", "")).casefold() in _PRIVATE_TOOLS:
                if call_id := _id(value, "call_id", "id"):
                    hidden_calls.add(call_id)
                return {}
        if kind in (
            "function_call_output",
            "custom_tool_call_output",
            "functioncalloutput",
            "tool_result",
        ):
            if _id(value, "call_id", "tool_use_id", "id") in hidden_calls:
                return {}
        assistant = (
            assistant
            or value.get("role") == "assistant"
            or kind in ("assistant", "agent_message", "agentmessage")
        )
        for key in value:
            key.encode("utf-8")
        return {
            k: _clean(v, hidden_calls, depth + 1, assistant)
            for k, v in value.items()
            if k.casefold() not in _HIDDEN_FIELDS
        }
    if isinstance(value, list):
        return [
            _clean(v, hidden_calls, depth + 1, assistant)
            for v in value
            if not (isinstance(v, dict) and str(v.get("type", "")).casefold() in _HIDDEN_BLOCKS)
        ]
    if isinstance(value, str):
        if "\x00" in value:
            raise ValueError("文本含有空字节")
        value.encode("utf-8")
        if assistant and value.lstrip()[:7].casefold() == "<think>":
            return _THINK.sub("", value)
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError("无效数值")
    return value


def _decode(data: str, errors: list[dict]) -> tuple[dict, Iterator]:
    data = data.removeprefix("\ufeff")
    try:
        document = json.loads(data)
    except (ValueError, RecursionError) as exc:
        if data.lstrip().startswith("[") or re.match(r'^\s*\{\s*(?:\n|"messages"\s*:)', data):
            errors.append({"line": getattr(exc, "lineno", 1), "message": "JSON 会话文档格式无效"})
            return {}, iter(())

        def lines():
            for number, text in enumerate(io.StringIO(data), 1):
                if number > MAX_ROWS:
                    raise ValueError(f"单次导入不能超过 {MAX_ROWS} 行")
                if not text.strip():
                    continue
                try:
                    yield number, json.loads(text)
                except (ValueError, RecursionError):
                    errors.append({"line": number, "message": "无法解析本行 JSON"})

        return {}, lines()
    if isinstance(document, dict) and "messages" in document:
        if not isinstance(document["messages"], list):
            errors.append({"line": 1, "message": "messages 应为数组"})
            return {}, iter(())
        return document, enumerate(document["messages"], 1)
    if isinstance(document, list):
        return {}, enumerate(document, 1)
    first_line = data.count("\n", 0, len(data) - len(data.lstrip())) + 1
    return {}, iter([(first_line, document)])


def _format(row: dict) -> str:
    if "role" in row:
        return "generic"
    if row.get("type") in ("session_meta", "event_msg", "response_item", "turn_context"):
        return "codex"
    if (
        "sessionId" in row
        or row.get("type")
        in (
            "file-history-snapshot",
            "queue-operation",
            "custom-title",
            "ai-title",
            "last-prompt",
            "agent-name",
            "progress",
            "summary",
        )
        or (row.get("type") in _ROLES and isinstance(row.get("message"), dict))
    ):
        return "claude"
    return "generic" if row.get("type") in _ROLES else "auto"


def _id(row: dict, *keys: str) -> str:
    for key in keys:
        value = row.get(key)
        if type(value) in (int, str) and str(value).strip():
            result = str(value).strip()
            if len(result) > 512 or not result.isprintable():
                raise ValueError("来源 ID 过长或包含控制字符")
            return result
    return ""


def _timestamp(row: dict) -> str:
    raw = row.get("timestamp", row.get("created_at"))
    if raw in (None, ""):
        return ""
    if type(raw) in (float, int):
        dt = datetime.fromtimestamp(raw / 1000 if abs(raw) >= 1e11 else raw, UTC)
    elif isinstance(raw, str):
        dt = datetime.fromisoformat(raw)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
    else:
        raise ValueError("无法识别时间戳")
    return dt.astimezone(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")


def _text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict) and block.get("type", "text") in (
                "input_text",
                "output_text",
                "text",
                "Text",
                "refusal",
            ):
                text = block.get("text", block.get("refusal"))
                if isinstance(text, str):
                    parts.append(text)
        return "\n".join(parts)
    return ""


def _serialized(value: Any) -> str:
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


@dataclass(frozen=True)
class _Message:
    role: str
    text: str
    key: str
    channel: str = ""  # Same Codex item can appear in two event streams.


def _codex(row: dict) -> list[_Message]:
    stream = row.get("type")
    if stream not in ("event_msg", "response_item"):
        return []
    payload = row.get("payload")
    if not isinstance(payload, dict):
        raise ValueError("Codex 记录需要 payload 对象")
    if payload.get("type") == "item_completed":
        payload = payload.get("item")
        if not isinstance(payload, dict):
            raise ValueError("Codex 已完成事件缺少 item 对象")
        stream = "item_completed"
    kind = str(payload.get("type", "")).replace("_", "").casefold()
    key = _id(payload, "id")
    if kind in ("message", "usermessage", "agentmessage"):
        if kind == "message":
            role = payload.get("role")
            if role not in ("user", "assistant", "tool"):
                return []  # developer instructions from a different runtime
        else:
            role = "assistant" if kind == "agentmessage" else "user"
        content = payload.get("content", payload.get("message"))
        if not isinstance(content, (str, list)):
            raise ValueError("Codex 消息缺少内容")
        text = _text(content)
        if role == "user" and text.lstrip().startswith(
            (
                "<environment_context>",
                "# AGENTS.md instructions",
                "<permissions instructions>",
            )
        ):
            return []
        return [_Message(role, text, key, stream)]
    if kind in ("functioncall", "customtoolcall", "localshellcall"):
        name = payload.get("name", kind)
        arguments = payload.get("arguments", payload.get("input", payload.get("action", "")))
        text = f"{name} {_serialized(arguments)}".strip()
        prefix = "call:"
    elif kind in ("functioncalloutput", "customtoolcalloutput", "execcommandend", "commandexecution"):
        output = payload.get("output", payload.get("aggregated_output", ""))
        text = _text(output) or _serialized(output)
        prefix = "result:"
    else:
        return []
    key = _id(payload, "call_id", "id")
    return [_Message("tool", text, prefix + key if key else "", stream)]


def _conversation(row: dict, claude: bool) -> list[_Message]:
    if claude and (row.get("type") not in _ROLES or row.get("isMeta") or row.get("isSidechain")):
        return []
    msg = row.get("message") if claude else row
    if not isinstance(msg, dict):
        if row.get("type") == "system":
            return []
        raise ValueError("消息应包含 message 对象")
    role = msg.get("role", row.get("type"))
    if role not in _ROLES:
        raise ValueError("无法识别消息角色")
    content = msg.get("content", msg.get("text"))
    key = _id(row, "uuid", "id", "external_id", "message_id")
    text = _text(content)
    tools = []
    if isinstance(content, list):
        for block in content:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "tool_use":
                tools.append(f"{block.get('name', 'tool')} {_serialized(block.get('input', {}))}")
            elif block.get("type") == "tool_result":
                result = block.get("content", "")
                tools.append(_text(result) or _serialized(result))
    if msg.get("tool_calls"):
        tools.append(_serialized(msg["tool_calls"]))
    if not isinstance(content, (str, list)) and not tools:
        raise ValueError("消息缺少文本或内容块")
    messages = [_Message(role, text, key)] if text.strip() else []
    if tools:
        messages.append(_Message("tool", "\n".join(tools), key + ":tool" if key and messages else key))
    return messages


def parse_history(data: str, format: str = "auto") -> dict:
    """Parse a generic JSON/JSONL, a Codex rollout or a Claude Code transcript."""
    if format not in ("auto", "generic", "codex", "claude"):
        raise ValueError("支持 auto、generic、codex、claude 四种导入模式")
    if not isinstance(data, str) or len(data.encode()) > MAX_IMPORT_BYTES:
        raise ValueError("请提供不超过 64 MiB 的 UTF-8 会话文件")
    errors = []
    header, source = _decode(data, errors)
    session = _id(header, "session_id", "sessionId", "external_id", "id")
    title = _id(header, "title")
    records = []
    counts = Counter()
    skipped = 0
    previous = None
    channels = set()
    hidden_calls: set[str] = set()
    mixed = False
    for index, (line, raw) in enumerate(source, 1):
        if index > MAX_ROWS or line > MAX_ROWS:
            raise ValueError(f"单次导入不能超过 {MAX_ROWS} 条记录")
        try:
            if not isinstance(raw, dict):
                raise ValueError("记录应为 JSON 对象")
            row = _clean(raw, hidden_calls)
            if raw and not row:
                skipped += 1
                continue
            if format == "auto" and (header or "role" in row or "type" in row):
                format = "generic" if header else _format(row)
            native = format == "codex"
            if native and row.get("type") == "event_msg" and isinstance(row.get("payload"), dict):
                if row["payload"].get("type") in (
                    "task_started",
                    "turn_started",
                    "task_complete",
                    "turn_complete",
                    "turn_aborted",
                ):
                    previous = None
            meta = row.get("payload") if native and row.get("type") == "session_meta" else row
            if not isinstance(meta, dict):
                raise ValueError("会话元数据格式无效")
            sid = (
                _id(meta, "session_id", "sessionId", "id")
                if meta is not row
                else _id(row, "sessionId", "session_id")
            )
            if session and sid and session != sid:
                mixed = True
                raise ValueError("文件包含多个会话，请每次仅导入一个会话")
            session = session or sid
            title = _id(meta, "customTitle", "title") or title
            if sid and not native and not any(k in row for k in ("role", "type", "message")):
                skipped += 1
                continue
            candidates = _codex(row) if native else _conversation(row, format == "claude")
            if not candidates:
                skipped += 1
                continue
            try:
                timestamp = _timestamp(row)
            except (ValueError, OverflowError, OSError):
                errors.append({"line": line, "message": "无法解析时间戳，已保留原始字段"})
                timestamp = ""
            for msg in candidates:
                if not msg.text.strip():
                    skipped += 1
                    continue
                identity = (msg.role, msg.key if msg.role == "tool" and msg.key else msg.text)
                if native and previous == identity and msg.channel not in channels:
                    channels.add(msg.channel)
                    skipped += 1
                    continue
                previous = identity
                channels = {msg.channel}
                key = msg.key
                if not key:
                    stable = hashlib.sha256(_serialized([*identity, timestamp]).encode()).hexdigest()
                    counts[stable] += 1
                    key = f"content:{stable}:{counts[stable]}"
                records.append(
                    {
                        "external_id": key,
                        "role": msg.role,
                        "text": msg.text,
                        "timestamp": timestamp,
                        "raw": row,
                        "line": line,
                    }
                )
        except (ValueError, RecursionError) as exc:
            reason = "文本编码错误" if isinstance(exc, UnicodeError) else str(exc)
            errors.append({"line": line, "message": reason})
    if mixed:
        skipped += len(records)
        records = []
    if not records and not errors:
        errors.append({"line": 1, "message": "没有可导入的消息，请检查格式"})
    return {
        "format": "generic" if format == "auto" else format,
        "external_id": session,
        "title": title,
        "records": records,
        "errors": errors,
        "skipped": skipped,
    }
