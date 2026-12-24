"""Async, cancellable, one-process-group-per-turn CLI adapter."""

import asyncio
import os
import re
import shutil
import signal
import sys
import tempfile
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager, suppress
from pathlib import Path

from . import commands
from .base import Event, RuntimeRequest
from .protocols import Protocol

type Builder = Callable[[RuntimeRequest, Path, dict], tuple[list[str], tuple[Path, ...]]]


async def _stop_group(proc: asyncio.subprocess.Process) -> None:
    # CLI entrypoints are sometimes Node wrappers. Their descendants can hold
    # stdout open or outlive the entrypoint when cancelled.
    try:
        os.killpg(proc.pid, signal.SIGTERM)
        for _ in range(20):
            await asyncio.sleep(0.05)
            os.killpg(proc.pid, 0)
        os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    # A paused StreamReader can otherwise keep Process.wait() blocked after a
    # large malformed JSON line or a disconnect with unread output.
    if proc.stdout is not None:
        while await proc.stdout.read(65536):
            pass
    await proc.wait()


@asynccontextmanager
async def _spawn(
    argv: list[str], env: dict[str, str], cwd: Path
) -> AsyncIterator[asyncio.subprocess.Process]:
    try:
        proc = await asyncio.create_subprocess_exec(
            *argv,
            env=env,
            cwd=cwd,
            start_new_session=True,
            limit=2**21,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            # CLI diagnostics may include prompts, access keys and raw headers.
            stderr=asyncio.subprocess.DEVNULL,
        )
    except OSError:
        raise RuntimeError("无法启动运行时，请检查 CLI 安装、权限和工作目录") from None
    try:
        yield proc
    finally:
        # A timeout, an explicit stop and daemon shutdown can arrive in quick
        # succession. Finish reaping in a separate task even on a second cancel.
        cleanup = asyncio.create_task(_stop_group(proc))
        cancelled = False
        while not cleanup.done():
            try:
                await asyncio.shield(cleanup)
            except asyncio.CancelledError:
                cancelled = True
        cleanup.result()
        if cancelled:
            raise asyncio.CancelledError


async def version(program: str, url: str) -> str:
    executable = shutil.which(program)
    if not executable:
        return ""
    try:
        with tempfile.TemporaryDirectory(prefix="astra-probe-") as folder:
            home = Path(folder)
            command = [*commands.sandbox(home, url), executable, "--version"]
            async with asyncio.timeout(4), _spawn(command, commands.environment(home), home) as proc:
                stdout, _ = await proc.communicate()
                match = re.search(rb"\b[0-9]+\.[0-9]+(?:\.[0-9]+)?(?:-[a-zA-Z0-9.-]+)?", stdout)
                return match[0].decode() if match and proc.returncode == 0 else ""
    except (TimeoutError, RuntimeError, OSError):
        return ""


async def _send(stdin: asyncio.StreamWriter, prompt: str) -> None:
    try:
        stdin.write(prompt.encode())
        await stdin.drain()
    except (BrokenPipeError, ConnectionResetError):
        pass
    finally:
        stdin.close()


def cli(
    program: str, build: Builder, protocol: type[Protocol]
) -> Callable[[RuntimeRequest], AsyncIterator[Event]]:
    label = Path(program).name

    async def run(req: RuntimeRequest) -> AsyncIterator[Event]:
        executable = shutil.which(program)
        if not executable:
            raise RuntimeError(f"未找到 {label}，请安装并检查 PATH")
        with tempfile.TemporaryDirectory(prefix="astra-cli-", dir=req.cwd) as folder:
            home = Path(folder)
            work = home / "work"
            work.mkdir()
            env = commands.environment(home)
            args, writes = build(req, home, env)
            prefix = commands.sandbox(home, req.ollama_url if req.provider == "local" else None, writes)
            parser = protocol()
            guard = [
                sys.executable,
                "-I",
                "-S",
                str(Path(__file__).with_name("_supervise.py")),
                str(os.getpid()),
            ]
            async with _spawn([*guard, *prefix, executable, *args], env, work) as proc:
                # Send and receive concurrently so a long prompt cannot deadlock
                # against a full progress output pipe.
                writer = asyncio.create_task(_send(proc.stdin, req.prompt))
                try:
                    while True:
                        try:
                            line = await proc.stdout.readline()
                        except ValueError:
                            raise RuntimeError("运行时单条事件过大，已中止") from None
                        if not line:
                            break
                        for event in parser.feed(line):
                            yield event
                    if code := await proc.wait():
                        raise RuntimeError(f"{label} 退出码 {code}，请检查 CLI 版本、模型和登录状态")
                    await writer
                    parser.finish()
                finally:
                    writer.cancel()
                    with suppress(asyncio.CancelledError):
                        await writer

    return run
