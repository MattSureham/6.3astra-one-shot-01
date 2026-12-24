"""Small, synchronous client for reproducible black-box runs against the loopback API.

No direct writes to the application database. No credentials, shell actions, or external models.
Only a disposable test directory is passed to the daemon.
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import shutil
import sqlite3
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import httpx

from astra.local import free_port
from astra.runtimes.ollama import endpoint

ROOT = Path(__file__).resolve().parents[1]
Row = dict[str, Any]
TERMINAL = {"failed", "completed", "interrupted"}


def sha256(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def code_hash(folder: Path = ROOT) -> str:
    data = hashlib.sha256()
    for file in sorted((folder / "astra").rglob("*")):
        if file.suffix in {".py", ".sql"}:
            data.update(str(file.relative_to(folder)).encode() + b"\x00" + file.read_bytes())
    return data.hexdigest()


def revision() -> str:
    try:
        return subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=ROOT, stderr=subprocess.DEVNULL, text=True
        ).strip()
    except (OSError, subprocess.SubprocessError):
        return "archive"


def environment() -> Row:
    return {
        "platform": platform.system(),
        "os_version": platform.mac_ver()[0] or platform.release(),
        "arch": platform.machine(),
        "cpu_count": os.cpu_count(),
        "python": platform.python_version(),
        "sqlite": sqlite3.sqlite_version,
        "git": revision(),
        "backend_sha256": code_hash(),
    }


class Unavailable(Exception):
    """Missing prerequisite. This is not a passing test."""


class Client:
    def __init__(self, url: str):
        self.url = endpoint(url)
        self.http = httpx.Client(
            base_url=self.url + "/api",
            headers={"X-Astra": "1"},
            trust_env=False,
            follow_redirects=False,
            timeout=60,
        )

    def call(self, path: str, data: Row | None = None, *, method: str = "", params: Row | None = None):
        response = self.http.request(
            method or ("POST" if data is not None else "GET"), path, json=data, params=params
        )
        if not response.is_success:
            raise RuntimeError(f"HTTP {response.status_code} {path} {response.text[:500]}")
        return response.json()

    def close(self):
        self.http.close()

    def project(self, name: str, **fields) -> Project:
        return Project(self, self.call("/projects", {"name": name, **fields}))

    def wait(
        self, project: Project, run_id: str, *, until: set[str] = TERMINAL, timeout: int = 360
    ) -> Row:
        deadline = time.monotonic() + timeout
        while True:
            row = project.call("/runs/" + run_id)
            if row["state"] in until or row["state"] in TERMINAL:
                return row
            if time.monotonic() >= deadline:
                raise TimeoutError(f"{run_id} remained {row['state']}")
            time.sleep(0.16)


class Project:
    def __init__(self, client: Client, project: Row):
        self.client = client
        self.id = project["id"]
        self.workspace = Path(project["root"])
        self.path = "/projects/" + self.id

    def call(self, path: str, data: Row | None = None, **opts):
        return self.client.call(self.path + path, data, **opts)

    def agent(self, name: str, model: str, *, runtime: str = "ollama", access: str = "none", **fields):
        return self.call(
            "/agents",
            {
                "name": name,
                "model": model,
                "access": access,
                **fields,
                "runtime": runtime,
                "provider": "local",
            },
        )

    def session(self, agent: Row, title: str, **fields):
        return self.call("/sessions", {"agent_id": agent["id"], "title": title, **fields})

    def queue(self, session: Row, text: str, **fields):
        return self.call("/sessions/" + session["id"] + "/runs", {"text": text, **fields})

    def run(self, session: Row, text: str, **fields):
        return self.client.wait(self, self.queue(session, text, **fields)["id"])

    def remember(self, key: str, text: str, **fields):
        return self.call("/memory", {"key": key, "text": text, **fields})


class Service:
    """Run the installed backend in a child process with a fresh home and restartable DB."""

    def __init__(self, base: Path, model_url: str | None, *, frozen=True, parallel: int = 4):
        self.base = base.resolve()
        self.base.mkdir(parents=True, exist_ok=True)
        self.home = self.base / "store"
        self.model_url = endpoint(model_url) if model_url else None
        self.parallel = parallel
        self.source = ROOT
        if frozen:
            self.source = self.base / "code"
            shutil.copytree(
                ROOT / "astra", self.source / "astra", ignore=shutil.ignore_patterns("__pycache__")
            )
            # DeepSeek Harness locates only the optional, pinned local package.
            if (ROOT / "integrations" / "dsh").exists():
                (self.source / "integrations").symlink_to(
                    ROOT / "integrations", target_is_directory=True
                )
        self.hash = code_hash(self.source)
        self.starts: list[Row] = []
        self.child: subprocess.Popen | None = None
        self.client: Client

    def entrypoint(self) -> list[str]:
        return ["-m", "astra"]

    def start(self, *, port: int | None = None) -> Client:
        if self.child is not None:
            raise RuntimeError("Already running")
        port = port or free_port()
        url = f"http://127.0.0.1:{port}"
        self.client = Client(url)
        log = self.base / f"service-{len(self.starts)}.log"
        args = [
            sys.executable,
            "-B",
            *self.entrypoint(),
            "--home",
            str(self.home),
            "--port",
            str(port),
            "--timeout",
            "240",
            "--parallel",
            str(self.parallel),
        ]
        if self.model_url:
            args.extend(["--ollama-url", self.model_url])
        else:
            args.append("--auto-ollama")
        # Deliberately do not pass the test process's API keys, proxies or Python paths.
        env = {
            "PATH": os.environ.get("PATH", os.defpath),
            "HOME": str(Path.home()),
            "LANG": "en_US.UTF-8",
        }
        if os.environ.get("OLLAMA_MODELS"):
            env["OLLAMA_MODELS"] = os.environ["OLLAMA_MODELS"]
        if os.environ.get("TMPDIR"):
            env["TMPDIR"] = os.environ["TMPDIR"]
        with log.open("wb") as out:
            self.child = subprocess.Popen(
                args,
                env=env,
                cwd=self.source,
                stdin=subprocess.DEVNULL,
                stdout=out,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        deadline = time.monotonic() + 40
        while self.child.poll() is None and time.monotonic() < deadline:
            if "Astra 工作台已就绪  " + url not in log.read_text(encoding="utf-8", errors="replace"):
                time.sleep(0.04)
                continue
            try:
                health = self.client.call("/health")
                self.starts.append(
                    {
                        "server_pid": self.child.pid,
                        "port": port,
                        "health": health,
                        "code": code_hash(self.source),
                        "started": time.time(),
                    }
                )
                return self.client
            except (httpx.HTTPError, RuntimeError):
                time.sleep(0.09)
        self.stop()
        raise RuntimeError("The test service could not start. Check its private log.")

    def stop(self):
        process, self.child = self.child, None
        if not process:
            return
        self.client.close()
        if process.poll() is None:
            process.terminate()
        try:
            process.wait(timeout=16)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
            raise RuntimeError("Graceful shutdown timed out") from None
        if self.starts and self.starts[-1]["server_pid"] == process.pid:
            self.starts[-1].update(exit=process.returncode, stopped=time.time())

    def integrity(self) -> Row:
        with sqlite3.connect((self.home / "astra.sqlite3").as_uri() + "?mode=ro", uri=True) as db:
            return {
                "integrity": db.execute("PRAGMA integrity_check").fetchall()[0][0],
                "foreign_key_violations": len(db.execute("PRAGMA foreign_key_check").fetchall()),
                "unfinished": db.execute(
                    "SELECT COUNT(*) FROM runs WHERE state IN ('running','waiting','queued','stopping')"
                ).fetchone()[0],
            }

    def __enter__(self):
        self.start()
        return self

    def __exit__(self, *_):
        self.stop()


def answer(trace: Row) -> str:
    return trace["calls"][-1]["output"].strip() if trace.get("calls") else ""


def tool_results(trace: Row, tool: str) -> list[Row]:
    return [
        event["data"]
        for event in trace["events"]
        if event["kind"] == "tool.result" and event["data"]["tool"] == tool
    ]


def clean_copy(value: Row) -> Row:
    # Only synthetic conversation values are passed here. Do not copy CLI homes,
    # stderr or rollout metadata to reports. Guard against machine paths as well.
    serialized = json.dumps(value, ensure_ascii=False, allow_nan=False)
    return json.loads(serialized.replace(str(Path.home()), "[user-home]"))
