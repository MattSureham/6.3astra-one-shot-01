"""Project each CLI's JSONL onto a deliberately small, safe event surface.

No raw stdout, stderr, hidden thinking blocks, credentials, CLI config or native
tool arguments pass through the projection. The broker owns tool execution.
"""

import json
import re
from collections.abc import Iterator

from .base import Event, VisibleText, usage


class Protocol:
    def __init__(self):
        self.done = False
        self.session_id = ""
        self.has_text = False
        self.visible = VisibleText()

    def feed(self, line: bytes) -> Iterator[Event]:
        if not line.strip():
            return
        try:
            message = json.loads(line)
            if self.done or not isinstance(message, dict):
                raise ValueError
            yield from self.decode(message)
        except (TypeError, ValueError, AttributeError, KeyError):
            raise RuntimeError("运行时的 JSON 事件不符合预期，请检查 CLI 版本") from None

    def decode(self, message: dict) -> Iterator[Event]:
        raise NotImplementedError

    def start(self, native: str, handle: str) -> Iterator[Event]:
        if not re.fullmatch(r"[a-zA-Z0-9_-]{1,150}", handle):
            raise ValueError
        if self.session_id and handle != self.session_id:
            raise RuntimeError("运行时在同一次调用中切换了会话")
        if not self.session_id:
            self.session_id = handle
            yield {
                "type": "status",
                "native_event": native,
                "session_id": handle,
                "text": "已创建独立的运行时会话",
            }

    def delta(self, native: str, text: str) -> Iterator[Event]:
        if not isinstance(text, str):
            raise ValueError
        text = self.visible.push(text)
        if self.done:
            self.visible.finish()
        if text:
            self.has_text = True
            yield {"type": "delta", "native_event": native, "text": text}

    def finish(self) -> None:
        self.visible.finish()
        if not self.done or not self.session_id:
            raise RuntimeError("运行时未正常结束，回复可能不完整")


class Codex(Protocol):
    def decode(self, msg: dict) -> Iterator[Event]:
        kind = msg["type"]
        if kind == "thread.started":
            yield from self.start(kind, msg["thread_id"])
        elif kind == "turn.failed":
            raise RuntimeError("Codex 执行失败，请检查模型、登录或服务状态")
        elif kind == "turn.completed":
            self.done = True
            counts = msg.get("usage", {})
            if event := usage(kind, counts.get("input_tokens"), counts.get("output_tokens")):
                yield event
        elif kind in ("item.started", "item.completed"):
            item = msg["item"]
            if item["type"] == "agent_message" and kind == "item.completed":
                yield from self.delta(kind, item["text"])
            elif item["type"] in {"command_execution", "file_change", "mcp_tool_call", "web_search"}:
                raise RuntimeError("Codex 尝试使用未授权的原生工具，已中止")
            elif item["type"] == "error" and "metadata" in item.get("message", ""):
                yield {"type": "status", "native_event": kind, "text": "Codex 正在使用默认模型参数"}
        elif kind == "error":
            if msg.get("message", "").startswith("Reconnecting"):
                yield {"type": "status", "native_event": kind, "text": "Codex 正在重连"}
            else:
                raise RuntimeError("Codex 请求失败，请检查模型、登录或服务状态")


class Claude(Protocol):
    def decode(self, msg: dict) -> Iterator[Event]:
        kind = msg["type"]
        if self.session_id and "session_id" in msg and msg["session_id"] != self.session_id:
            raise RuntimeError("Claude Code 在同一次调用中切换了会话")
        if kind == "system" and msg.get("subtype") == "init":
            if msg.get("tools") or msg.get("mcp_servers") or msg.get("plugins"):
                raise RuntimeError("Claude Code 启用了原生工具或扩展，已中止")
            yield from self.start("system.init", msg["session_id"])
        elif kind == "stream_event":
            block = msg["event"]
            if block["type"] == "content_block_delta" and block["delta"]["type"] == "text_delta":
                yield from self.delta(kind, block["delta"]["text"])
        elif kind == "result":
            if msg.get("is_error") or msg.get("subtype") != "success":
                raise RuntimeError("Claude Code 执行失败，请检查模型、登录或服务状态")
            if msg.get("stop_reason") in {
                "tool_use",
                "refusal",
                "pause_turn",
                "model_context_window_exceeded",
            }:
                raise RuntimeError("Claude Code 未返回正常结束的正文")
            if msg.get("stop_reason") == "max_tokens":
                raise RuntimeError("Claude Code 回复因模型长度限制而截断")
            # With --include-partial-messages, assistant and result normally
            # repeat the same text. Use result only on non-streaming providers.
            if not self.has_text:
                yield from self.delta(kind, msg.get("result", ""))
            self.done = True
            counts = msg.get("usage", {})
            if event := usage(kind, counts.get("input_tokens"), counts.get("output_tokens")):
                yield event


class OpenCode(Protocol):
    def decode(self, msg: dict) -> Iterator[Event]:
        kind = msg["type"]
        if kind == "error":
            raise RuntimeError("OpenCode 执行失败，请检查 provider/model 与登录状态")
        if kind == "tool_use":
            raise RuntimeError("OpenCode 尝试使用未授权的原生工具，已中止")
        if kind in {"step_start", "text", "step_finish"}:
            yield from self.start(kind, msg["sessionID"])
        if kind == "text" and msg["part"]["type"] == "text":
            yield from self.delta(kind, msg["part"]["text"])
        if kind == "step_finish":
            if msg["part"].get("reason") in {"error", "tool-calls", "content-filter"}:
                raise RuntimeError("OpenCode 未返回正常结束的正文")
            if msg["part"].get("reason") == "length":
                raise RuntimeError("OpenCode 回复因模型长度限制而截断")
            counts = msg["part"].get("tokens", {})
            if event := usage(kind, counts.get("input"), counts.get("output")):
                yield event

    def finish(self) -> None:
        # 1.14 can end with a text part and exit 0, without step_finish.
        self.done = self.has_text
        super().finish()
