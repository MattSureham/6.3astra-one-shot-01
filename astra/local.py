"""Optional foreground companion for local weights. Never pull models or use a remote endpoint."""

from __future__ import annotations

import contextlib
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import httpx

from .runtimes.ollama import endpoint

DEFAULT_URL = "http://127.0.0.1:11434"


def is_ready(base: str, path: str = "/api/version") -> bool:
    try:
        with httpx.Client(timeout=0.7, trust_env=False) as client:
            data = client.get(endpoint(base) + path).raise_for_status().json()
        return bool(isinstance(data, dict) and data.get("version"))
    except (httpx.HTTPError, ValueError):
        return False


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def _stop(process: subprocess.Popen) -> None:
    if process.poll() is None:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGTERM)
        try:
            process.wait(timeout=4)
        except subprocess.TimeoutExpired:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGKILL)
            process.wait()


@contextmanager
def local_provider(url: str | None = None, *, auto: bool = True) -> Iterator[str]:
    """Use an explicit endpoint, then an existing server, then an isolated sidecar."""
    if url or not auto:
        yield endpoint(url or DEFAULT_URL)
        return
    if is_ready(DEFAULT_URL):
        yield DEFAULT_URL
        return
    binary = shutil.which("ollama")
    models = Path(os.environ.get("OLLAMA_MODELS") or Path.home() / ".ollama/models").expanduser()
    if not binary or not (models / "manifests").is_dir():
        print("未检测到本地模型。工作台可用于项目管理、搜索和导入。", flush=True)
        yield DEFAULT_URL
        return
    with tempfile.TemporaryDirectory(prefix="astra-cli-model-") as tmp:
        home = Path(tmp)
        (home / "work").mkdir()
        address = f"127.0.0.1:{free_port()}"
        provider = "http://" + address
        env = {
            "HOME": tmp,
            "PATH": os.environ.get("PATH", os.defpath),
            "TMPDIR": tmp,
            "LANG": "en_US.UTF-8",
            "OLLAMA_HOST": address,
            "OLLAMA_MODELS": str(models.resolve()),
            "OLLAMA_NO_CLOUD": "1",
            "OLLAMA_NOPRUNE": "1",
            "OLLAMA_CONTEXT_LENGTH": os.environ.get("OLLAMA_CONTEXT_LENGTH", "32768"),
            "OLLAMA_NUM_PARALLEL": os.environ.get("OLLAMA_NUM_PARALLEL", "2"),
        }
        args = [
            sys.executable,
            "-I",
            "-S",
            str(Path(__file__).parent / "runtimes/_supervise.py"),
            str(os.getpid()),
            "--wait-on-term",
            binary,
            "serve",
        ]
        try:
            process = subprocess.Popen(
                args,
                env=env,
                cwd=home / "work",
                start_new_session=True,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except OSError:
            print("无法启动随附的 Ollama 进程，可手动启动后重新连接。", flush=True)
            yield DEFAULT_URL
            return
        try:
            deadline = time.monotonic() + 12
            while process.poll() is None and time.monotonic() < deadline:
                if is_ready(provider):
                    print(f"本机 Ollama 已就绪 {provider}，随 Astra 退出。", flush=True)
                    yield provider
                    return
                time.sleep(0.12)
            print("未能启动本地模型服务。工作台保留非推理功能。", flush=True)
            yield DEFAULT_URL
        finally:
            _stop(process)
