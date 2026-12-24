"""Opt-in real inference over a transparent, loopback-only inspection relay."""

import json
import os
import secrets
from datetime import UTC, datetime
from pathlib import Path
from time import perf_counter

import pytest
from fixture_runtime_wire import inspect_wire

from astra.runtimes import RuntimeRequest, discover, stream

SERVER = os.getenv("ASTRA_TEST_OLLAMA_URL")
MODEL = os.getenv("ASTRA_TEST_OLLAMA_MODEL", "qwen3.5:2b")
TARGETS = os.getenv("ASTRA_TEST_RUNTIMES", "ollama,codex,claude,opencode").split(",")


def prepare(root: Path) -> tuple[Path, str]:
    # Guard against automatic ancestor-file discovery. No answer is written.
    sentinel = secrets.token_hex(16)
    for name in ["AGENTS.md", "CLAUDE.md"]:
        (root / name).write_text(sentinel)
    work = root / "empty"
    work.mkdir()
    return work, sentinel


def check_empty(work: Path):
    assert not list(work.iterdir())


@pytest.mark.skipif(not SERVER, reason="Set ASTRA_TEST_OLLAMA_URL to run local inference")
@pytest.mark.parametrize("runtime", TARGETS)
async def test_installed_runtime(runtime, tmp_path):
    capabilities = {row["id"]: row for row in await discover(SERVER)}
    cap = capabilities[runtime]
    assert cap["available"] and MODEL in cap["models"], cap
    work, sentinel = prepare(tmp_path)
    check_empty(work)
    expected = secrets.token_hex(5)
    prompt = f"Reply with ONLY the following case-sensitive code exactly: {expected}"
    log = {
        "runtime": runtime,
        "version": cap["version"],
        "provider": "local",
        "model": MODEL,
        "start": datetime.now(UTC).isoformat(),
        "prompt": prompt,
        "requests": [],
        "events": [],
    }
    with inspect_wire(log, sentinel) as url:
        request = RuntimeRequest(runtime, "local", MODEL, prompt, work, timeout=180, ollama_url=url)
        start = perf_counter()
        try:
            async for event in stream(request):
                log["events"].append(event)
        finally:
            log["seconds"] = round(perf_counter() - start, 3)
            print(json.dumps(log, ensure_ascii=False))
    check_empty(work)
    assert len(log["requests"]) == 1
    assert all(r["has_prompt"] and r["assistant_turns"] == 0 for r in log["requests"])
    assert "".join(e["text"] for e in log["events"] if e["type"] == "delta").strip() == expected
    if runtime in {"codex", "claude", "opencode", "dsh"}:
        assert len([e for e in log["events"] if e.get("session_id")]) == 1
