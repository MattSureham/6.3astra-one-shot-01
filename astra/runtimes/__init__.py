"""Local-first, stateless runtime dispatch. See docs/RUNTIMES.md."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import aclosing

from . import commands, harness, ollama, process, protocols
from .base import Adapter, Event, RuntimeRequest, validate

__all__ = ["RuntimeRequest", "discover", "stream"]

_CLI_PROVIDERS = ("local", "configured")
ADAPTERS = {
    "ollama": Adapter("Ollama", ollama.run, ("local",)),
    "codex": Adapter(
        "Codex CLI", process.cli("codex", commands.codex, protocols.Codex), _CLI_PROVIDERS, "codex"
    ),
    "claude": Adapter(
        "Claude Code", process.cli("claude", commands.claude, protocols.Claude), _CLI_PROVIDERS, "claude"
    ),
    "opencode": Adapter(
        "OpenCode",
        process.cli("opencode", commands.opencode, protocols.OpenCode),
        _CLI_PROVIDERS,
        "opencode",
    ),
    "dsh": Adapter(
        "DeepSeek Harness",
        process.cli(harness.executable(), harness.build, harness.Harness),
        ("local",),
        harness.executable(),
    ),
}


async def discover(ollama_url: str = "http://127.0.0.1:11434") -> list[dict]:
    """Inspect local capabilities. Never call a remote provider or probe user credentials."""

    async def inspect(adapter: Adapter) -> str:
        return await process.version(adapter.executable, ollama_url) if adapter.executable else ""

    async def local() -> tuple[list[str], str, str]:
        try:
            names, version = await ollama.catalog(ollama_url)
            return names, version, ""
        except RuntimeError as error:
            return [], "", str(error)

    (models, version, problem), *versions = await asyncio.gather(
        local(), *(inspect(adapter) for adapter in ADAPTERS.values())
    )
    rows = []
    for (key, adapter), found in zip(ADAPTERS.items(), versions, strict=True):
        installed = bool(found) if adapter.executable else not problem
        if adapter.executable and not installed:
            detail = f"未检测到可用的 {adapter.name}"
        elif problem:
            detail = problem
        elif not models:
            detail = "本机暂无可用的 Ollama 模型"
        else:
            detail = f"可选 {len(models)} 个本地模型"
        rows.append(
            {
                "id": key,
                "name": adapter.name,
                "available": installed,
                "version": found if adapter.executable else version,
                "providers": list(adapter.providers),
                "models": list(models),
                "detail": detail,
            }
        )
    return rows


async def stream(request: RuntimeRequest) -> AsyncIterator[Event]:
    """Yield only normalized events. The caller should close the iterator if stopping early."""
    adapter = ADAPTERS.get(request.runtime)
    if not adapter:
        raise RuntimeError("未知的 Agent Runtime")
    validate(request, adapter)
    deadline = asyncio.get_running_loop().time() + request.timeout
    seen_text = False
    try:
        if request.provider == "local":
            async with asyncio.timeout_at(deadline):
                await ollama.require_local_model(request)
        async with aclosing(adapter.run(request)) as events:
            while True:
                try:
                    async with asyncio.timeout_at(deadline):
                        event = await anext(events)
                except StopAsyncIteration:
                    break
                if event["type"] == "delta" and str(event["text"]).strip():
                    seen_text = True
                yield event
    except TimeoutError:
        raise RuntimeError(f"{adapter.name} 运行超过 {request.timeout:g} 秒，已中止") from None
    except OSError:
        raise RuntimeError(f"{adapter.name} 无法访问临时工作目录或程序文件") from None
    if not seen_text:
        raise RuntimeError(f"{adapter.name} 没有返回可用的正文")
