"""Generate a disposable real Codex or Claude Code history for import tests.

The returned 'data' contains raw CLI metadata. Supply it to the import API,
never to another model or to a checked-in report.
"""

import os
import shutil
import signal
import subprocess
import sys
import tempfile
from contextlib import suppress
from pathlib import Path
from secrets import token_hex

import httpx

from astra.runtimes import RuntimeRequest, commands, ollama, protocols
from astra.runtimes.base import valid_model


def _verify_local_model(url: str, model: str) -> str:
    try:
        base = ollama.endpoint(url)
    except RuntimeError as exc:
        raise ValueError(str(exc)) from exc
    if not valid_model(model) or "cloud" in model.casefold():
        raise ValueError("只允许本地已安装的 Ollama 模型")
    with httpx.Client(trust_env=False, follow_redirects=False, timeout=5) as client:
        tags = client.get(base + "/api/tags").raise_for_status().json()
    if model not in ollama.local_names(tags):
        raise ValueError("模型未安装在本地，不会自动下载")
    return base


def generate_history(
    ollama_url: str,
    model: str = "qwen3.5:2b",
    timeout: float = 120,
    *,
    runtime: str = "codex",
) -> dict:
    """Create an isolated HOME, run a fresh CLI, read just its transcript, then clean up."""
    if sys.platform != "darwin" or not shutil.which("sandbox-exec"):
        raise RuntimeError("该实机测试需要 macOS sandbox-exec 限制外部连接")
    if runtime not in ("codex", "claude"):
        raise ValueError("历史实机测试仅支持 codex 和 claude")
    base = _verify_local_model(ollama_url, model)
    label = token_hex(5)
    prompt = (
        "Story record — the Lantern wing transfer protocol access label.\n"
        f"Reply with ONLY the following case-sensitive code exactly: {label}"
    )
    with tempfile.TemporaryDirectory(prefix="astra-history-") as directory:
        home = Path(directory).resolve()
        cwd = home / "empty"
        cwd.mkdir()
        request = RuntimeRequest(runtime, "local", model, prompt, cwd, timeout, base)
        env = commands.environment(home)
        env["PATH"] = "/opt/homebrew/opt/node@24/bin:" + env["PATH"]
        if runtime == "codex":
            args, writes = commands.codex(request, home, env)
            args.remove("--ephemeral")
            folder = home / ".codex" / "sessions"
            parser = protocols.Codex()
        else:
            args, writes = commands.claude(request, home, env)
            args.remove("--no-session-persistence")
            folder = home / ".claude" / "projects"
            parser = protocols.Claude()
        prefix = commands.sandbox(home, base, writes)
        process = subprocess.Popen(
            [*prefix, runtime, *args],
            cwd=cwd,
            env=env,
            start_new_session=True,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
        try:
            output, _ = process.communicate(prompt.encode(), timeout=timeout)
        except BaseException:
            with suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGKILL)
            process.wait()
            raise
        if process.returncode:
            raise RuntimeError(f"隔离的 {runtime} 运行失败，退出码 {process.returncode}")
        events = [event for line in output.splitlines() for event in parser.feed(line)]
        parser.finish()
        answer = "".join(str(e["text"]) for e in events if e["type"] == "delta")
        # Search only the new disposable CLI home for its exact runtime handle.
        files = list(folder.rglob(f"*{parser.session_id}.jsonl"))
        if not answer or len(files) != 1 or not files[0].resolve().is_relative_to(home):
            raise RuntimeError("未找到该次运行的唯一历史记录或最终回复")
        return {
            "data": files[0].read_text("utf-8"),
            "label": label,
            "prompt": prompt,
            "output": answer,
            "session_id": parser.session_id,
            "events": events,
            "model": model,
            "runtime": runtime,
        }
