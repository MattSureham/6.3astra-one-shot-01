"""Stable interface between the orchestrator and a single stateless model turn."""

import math
import re
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from pathlib import Path


@dataclass(frozen=True, slots=True)
class RuntimeRequest:
    runtime: str
    provider: str
    model: str
    prompt: str = field(repr=False)
    cwd: Path
    timeout: float = 600
    ollama_url: str = "http://127.0.0.1:11434"


type Event = dict[str, str | int]


@dataclass(frozen=True, slots=True)
class Adapter:
    name: str
    run: Callable[[RuntimeRequest], AsyncIterator[Event]]
    providers: tuple[str, ...]
    executable: str | None = None


def validate(req: RuntimeRequest, adapter: Adapter) -> None:
    if req.provider not in adapter.providers:
        raise RuntimeError(f"{adapter.name} 不支持所选提供方")
    if not valid_model(req.model):
        raise RuntimeError("模型名无效，需填写明确的模型 ID")
    if not req.prompt.strip() or "\x00" in req.prompt:
        raise RuntimeError("提示词为空或包含无效字符")
    if not math.isfinite(req.timeout) or req.timeout <= 0:
        raise RuntimeError("运行超时必须为正数")


def valid_model(name: str) -> bool:
    return bool(
        re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:@/+\-]{0,239}", name)
        and ".." not in name
        and "//" not in name
        and not name.endswith("/")
    )


def usage(native: str, input_tokens: object, output_tokens: object) -> Event | None:
    if type(input_tokens) is int and type(output_tokens) is int:
        return {
            "type": "usage",
            "native_event": native,
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "text": f"输入 {input_tokens:,} · 输出 {output_tokens:,} tokens",
        }
    return None


class VisibleText:
    """Strip leading literal reasoning wrappers even when split across chunks.

    Dedicated reasoning event types are already discarded by each adapter.
    Preserve tags in the body of normal answers, including code examples.
    """

    wrappers = {"<think>": "</think>", "<thinking>": "</thinking>", "<analysis>": "</analysis>"}

    def __init__(self):
        self.tail = ""
        self.closing = ""
        self.started = False
        self.stripped = False

    def push(self, text: str) -> str:
        if self.started:
            return text
        text, self.tail = self.tail + text, ""
        while True:
            if self.closing:
                index = text.find(self.closing)
                if index < 0:
                    # Retain only a possible split closing tag.
                    self.tail = text[1 - len(self.closing) :]
                    return ""
                text = text[index + len(self.closing) :]
                self.closing = ""
            candidate = text.lstrip()
            if not candidate:
                return ""
            for marker, closing in self.wrappers.items():
                if candidate.startswith(marker):
                    self.closing, self.stripped = closing, True
                    text = candidate[len(marker) :]
                    break
                if marker.startswith(candidate):
                    self.tail = candidate
                    return ""
            else:
                self.started = True
                return candidate if self.stripped else text

    def finish(self) -> None:
        if self.closing:
            raise RuntimeError("模型没有返回完整的可见正文")
