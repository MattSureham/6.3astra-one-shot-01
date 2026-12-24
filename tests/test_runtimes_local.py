"""Explicitly opted-in local CLI smoke test, separate from simulated protocol tests."""

import json
import os
import secrets
from datetime import UTC, datetime
from time import perf_counter

import pytest

from astra.runtimes import RuntimeRequest, discover, stream

SERVER = os.getenv("ASTRA_TEST_OLLAMA_URL")
MODEL = os.getenv("ASTRA_TEST_OLLAMA_MODEL", "qwen3.5:2b")
TARGETS = os.getenv("ASTRA_TEST_RUNTIMES", "ollama,codex,claude,opencode").split(",")


@pytest.mark.skipif(not SERVER, reason="Set ASTRA_TEST_OLLAMA_URL to run local inference")
@pytest.mark.parametrize("runtime", TARGETS)
async def test_installed_runtime(runtime, tmp_path):
    capabilities = {row["id"]: row for row in await discover(SERVER)}
    cap = capabilities[runtime]
    assert cap["available"] and MODEL in cap["models"], cap
    assert not list(tmp_path.iterdir())
    expected = secrets.token_hex(5)
    prompt = f"Reply with ONLY the following case-sensitive code exactly: {expected}"
    request = RuntimeRequest(runtime, "local", MODEL, prompt, tmp_path, timeout=180, ollama_url=SERVER)
    log = {
        "runtime": runtime,
        "version": cap["version"],
        "provider": "local",
        "model": MODEL,
        "start": datetime.now(UTC).isoformat(),
        "prompt": prompt,
        "events": [],
    }
    start = perf_counter()
    try:
        async for event in stream(request):
            log["events"].append(event)
    finally:
        log["seconds"] = round(perf_counter() - start, 3)
        print(json.dumps(log, ensure_ascii=False))
    assert not list(tmp_path.iterdir())
    assert "".join(e["text"] for e in log["events"] if e["type"] == "delta").strip() == expected
    if runtime in {"codex", "claude", "opencode"}:
        assert len([e for e in log["events"] if e.get("session_id")]) == 1
