"""Exercise the checked-in launcher from an isolated source archive and empty data store."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import secrets
import signal
import socket
import subprocess
import tarfile
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

import httpx

from scripts.live import ROOT, Client, Row, Unavailable, clean_copy, code_hash, environment, free_port


def check(ok: object, problem: str):
    if not ok:
        raise RuntimeError(problem)


def bound(port: int) -> bool:
    with socket.socket() as s:
        s.settimeout(0.2)
        return s.connect_ex(("127.0.0.1", port)) == 0


@contextmanager
def serve(root: Path, env: dict[str, str], info: Row):
    port = free_port()
    base = f"http://127.0.0.1:{port}"
    log = root.parent / f"server-{port}.log"
    started = time.monotonic()
    with log.open("wb") as out:
        process = subprocess.Popen(
            ["./start", "--home", str(root.parent / "store"), "--port", str(port)],
            cwd=root,
            stdout=out,
            stderr=out,
            env=env,
            stdin=subprocess.DEVNULL,
            start_new_session=True,
        )
        client = Client(base)
        companion = None
        try:
            while time.monotonic() - started < 45 and process.poll() is None:
                content = log.read_text(encoding="utf-8", errors="ignore")
                if "Astra 工作台已就绪  " + base in content:
                    break
                time.sleep(0.06)
            else:
                raise RuntimeError("launcher failed to bind its private port")
            match = re.search(r"本机 Ollama 已就绪 http://127\.0\.0\.1:(\d+)", content)
            companion = int(match.group(1)) if match else None
            if companion:
                check(bound(companion), "automatic model service is not listening")
            info.update(
                pid=process.pid,
                port=port,
                companion=companion,
                health=client.call("/health"),
                ready_seconds=round(time.monotonic() - started, 3),
            )
            check(info["health"]["ok"] and info["health"]["ui"], "installed GUI unavailable")
            with httpx.Client(base_url=base, trust_env=False) as http:
                landing = http.get("/").raise_for_status().text
                assets = re.findall(r'(?:src|href)="(/assets/[^"]+)"', landing)
                check({Path(a).suffix for a in assets} >= {".css", ".js"}, "missing application bundle")
                info["assets"] = {
                    a: hashlib.sha256(http.get(a).raise_for_status().content).hexdigest() for a in assets
                }
            yield client
        except Exception as e:
            info["run_failure"] = type(e).__name__ + (
                " " + str(e) if isinstance(e, RuntimeError) else ""
            )
            raise
        finally:
            client.close()
            if process.poll() is None:
                process.terminate()
            try:
                info["exit"] = process.wait(16)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(8)
                raise RuntimeError("graceful stop exceeded deadline") from None
            check(info["exit"] in (0, -signal.SIGTERM), "launcher failed")
            info["port_closed"] = not bound(port)
            info["companion_closed"] = not bound(companion) if companion else None
            check(info["port_closed"] and info["companion_closed"] is not False, "port remained open")


def trial(folder: Path, report: Row, model: str, uncached: bool):
    git = report["host"]["git"]
    if not re.fullmatch(r"[a-f0-9]{40,64}", git):
        raise Unavailable("needs local Git checkout")
    archive = folder / "source.tar"
    root = folder / "product"
    subprocess.run(["git", "archive", "--format=tar", "-o", str(archive), git], check=True, cwd=ROOT)
    with tarfile.open(archive) as t:
        t.extractall(root, filter="data")
    check(
        not any(
            (root / name).exists() for name in (".venv", "web/node_modules", "web/dist", ".runtime")
        ),
        "dirty archive",
    )
    report["archive_sha256"] = code_hash(root)
    check(report["archive_sha256"] == report["host"]["backend_sha256"], "uncommitted backend edits")
    env = {
        k: v for k, v in os.environ.items() if k in {"HOME", "PATH", "LANG", "TMPDIR", "OLLAMA_MODELS"}
    }
    if uncached:
        env.update(
            UV_CACHE_DIR=str(folder / "uv-cache"),
            npm_config_cache=str(folder / "npm-cache"),
            PIP_CACHE_DIR=str(folder / "pip-cache"),
        )
    start = time.monotonic()
    with (folder / "build.log").open("wb") as out:
        subprocess.run(
            ["./start", "--build-only"],
            cwd=root,
            env=env,
            check=True,
            timeout=420,
            stdout=out,
            stderr=out,
        )
    report["build_seconds"] = round(time.monotonic() - start, 3)
    report["versions"] = json.loads(
        subprocess.check_output(
            [
                ".venv/bin/python",
                "-c",
                "import sqlite3,platform,json; print(json.dumps(dict(python=platform.python_version(),sqlite=sqlite3.sqlite_version)))",
            ],
            cwd=root,
            env=env,
            text=True,
        )
    )
    print("Fresh build", report["build_seconds"], report["versions"], flush=True)
    first, second = {}, {}
    report["starts"] = [first, second]
    with serve(root, env, first) as c:
        check(c.call("/projects") == [], "unexpected projects")
        rt = next(a for a in c.call("/runtimes") if a["id"] == "ollama")
        if model not in rt["models"]:
            raise Unavailable("required local model is not installed")
        p = c.project("Clean room")
        a = p.agent("Aster", model)
        s = p.session(a, "Check")
        tag = secrets.token_hex(6)
        claim = p.remember("Activation", tag, pinned=True, kind="fact")
        report.update(tag=tag, project=p.id, session=s["id"], source=claim["id"])
        r = p.run(
            s,
            "Transcribe the twelve lowercase hexadecimal characters in the confirmed Activation "
            "record. Output the value alone, without quotes, Markdown or JSON. No other words or tools.",
        )
        report["run"] = r
        check(
            r["state"] == "completed"
            and r["calls"][-1]["output"].strip() == tag
            and tag not in r["context"]["query"]
            and tag in r["calls"][0]["prompt"],
            "real local answer mismatch",
        )
    with serve(root, env, second) as c:
        state = c.call(p.path + "/sessions/" + s["id"])
        report["restored"] = state["messages"][-1]
        check(
            report["restored"]["id"] == r["output_id"] and report["restored"]["text"].strip() == tag,
            "durable message mismatch",
        )
        check(first["assets"] == second["assets"], "bundle changed unexpectedly")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", default="qwen3.5:2b")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument(
        "--uncached", action="store_true", help="start with fresh uv, npm and pip caches"
    )
    args = parser.parse_args()
    if args.output.exists():
        parser.error("choose a new output file")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    report = dict(host=environment(), uncached=args.uncached, started=time.time(), status="FAILED")
    try:
        with tempfile.TemporaryDirectory(prefix="astra-install-") as name:
            trial(Path(name), report, args.model, args.uncached)
        report["status"] = "PASSED"
    except Unavailable as e:
        report.update(status="UNVERIFIED", error=str(e))
    except Exception as e:
        report["error"] = type(e).__name__ + (" " + str(e) if isinstance(e, RuntimeError) else "")
        raise
    finally:
        report["elapsed"] = round(time.time() - report["started"], 3)
        with args.output.open("x", encoding="utf-8") as file:
            json.dump(clean_copy(report), file, ensure_ascii=False, indent=2)
            file.write("\n")
        print(report["status"], args.output)
    raise SystemExit(report["status"] != "PASSED")


if __name__ == "__main__":
    main()
