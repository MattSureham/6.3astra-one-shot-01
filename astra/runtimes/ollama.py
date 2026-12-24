"""Strictly loopback-only Ollama provider and /api/chat runtime."""

import asyncio
import json
import re
from collections.abc import AsyncIterator

import httpx

from .base import Event, RuntimeRequest, VisibleText, usage, valid_model


def endpoint(url: str) -> str:
    match = re.fullmatch(r"http://(localhost|127\.0\.0\.1|\[::1\]):([0-9]{1,5})/?", url)
    if not match or not 0 < int(match[2]) <= 65535:
        raise RuntimeError("Ollama 地址须为 http://127.0.0.1:端口 或本机回环地址")
    host = "127.0.0.1" if match[1] == "localhost" else match[1]
    return f"http://{host}:{int(match[2])}"


def local_names(tags: dict) -> list[str]:
    """Cloud aliases can look just like downloaded weights. Exclude both forms."""
    names = []
    for row in tags["models"]:
        name = row["name"]
        if (
            valid_model(name)
            and not re.search(r"(^|[:/-])cloud($|[:/-])", name.lower())
            and not row.get("remote_model")
            and not row.get("remote_host")
        ):
            names.append(name)
    return sorted(set(names))


async def catalog(url: str) -> tuple[list[str], str]:
    base = endpoint(url)
    try:
        async with (
            asyncio.timeout(3),
            httpx.AsyncClient(trust_env=False, follow_redirects=False) as client,
        ):
            tags = await client.get(base + "/api/tags")
            names = local_names(tags.raise_for_status().json())
            version = await client.get(base + "/api/version")
            value = version.json().get("version", "") if version.is_success else ""
            return names, value if re.fullmatch(r"[0-9A-Za-z.+-]{1,50}", value) else ""
    except (TimeoutError, httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError):
        raise RuntimeError("未连接本地 Ollama，请启动 ollama serve 并检查服务地址") from None


async def require_local_model(req: RuntimeRequest) -> None:
    # Never trigger a CLI's automatic download or silently resolve a remote tag.
    names, _ = await catalog(req.ollama_url)
    if req.model not in names:
        raise RuntimeError("请从本机 Ollama 已安装的非云端模型中选择，需包含完整标签")


async def run(req: RuntimeRequest) -> AsyncIterator[Event]:
    url = endpoint(req.ollama_url) + "/api/chat"
    visible = VisibleText()
    body = {
        "model": req.model,
        "messages": [{"role": "user", "content": req.prompt}],
        "stream": True,
        "think": False,
        "options": {"temperature": 0.2},
    }
    try:
        async with (
            httpx.AsyncClient(trust_env=False, timeout=None, follow_redirects=False) as client,
            client.stream("POST", url, json=body) as response,
        ):
            if response.status_code != 200:
                raise RuntimeError(f"Ollama 返回 HTTP {response.status_code}，请检查模型及可用内存")
            async for line in response.aiter_lines():
                if not line.strip():
                    continue
                chunk = json.loads(line)
                if chunk.get("error"):
                    raise RuntimeError("Ollama 推理失败，请检查本地服务日志")
                text = chunk.get("message", {}).get("content")
                if isinstance(text, str) and (part := visible.push(text)):
                    yield {"type": "delta", "text": part, "native_event": "chat.chunk"}
                if chunk.get("done") is True:
                    visible.finish()
                    if event := usage(
                        "chat.done", chunk.get("prompt_eval_count"), chunk.get("eval_count")
                    ):
                        yield event
                    if chunk.get("done_reason") == "length":
                        raise RuntimeError("回复因模型长度限制而截断")
                    return
    except httpx.HTTPError:
        raise RuntimeError("与 Ollama 的连接已中断") from None
    except (ValueError, TypeError, AttributeError):
        raise RuntimeError("Ollama 返回了无效的流式数据") from None
    raise RuntimeError("Ollama 在发送完成标记前断开了连接")
