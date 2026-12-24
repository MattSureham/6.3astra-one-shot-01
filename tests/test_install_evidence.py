"""Check preserved installation evidence without touching local weights or package caches."""

import json
import re
from pathlib import Path

import pytest

from astra.protocol import prompt_cost

BASE = Path(__file__).parents[1] / "evidence/install"


@pytest.mark.parametrize("source", sorted(BASE.glob("*.json")), ids=lambda p: p.stem)
def test_install_trace(source):
    data = json.loads(source.read_text())
    assert data["host"]["backend_sha256"] == data["archive_sha256"]
    assert re.fullmatch("[a-f0-9]{64}", data["archive_sha256"])
    assert data["uncached"] is True
    assert 0 < data["build_seconds"] < data["elapsed"]
    run = data["run"]
    assert run["runtime"] == "ollama" and run["provider"] == "local"
    assert run["state"] == "completed" and run["session_id"] == data["session"]
    assert run["project_id"] == data["project"]
    assert run["context"]["used"] <= run["context"]["budget"]
    evidence = next(m for m in run["context"]["items"] if m["id"] == data["source"])
    tag = data["tag"]
    assert re.fullmatch("[a-f0-9]{12}", tag)
    assert tag not in run["context"]["query"] and tag == evidence["text"]
    assert tag in run["calls"][0]["prompt"] and evidence["kind"] == "fact"
    for call in run["calls"]:
        assert prompt_cost(call["prompt"], call["ordinal"]) == call["usage"]["astra"]
    first, second = data["starts"]
    output = run["calls"][-1]["output"].strip()
    if source.stem == "clean":
        # The first trial hit both an incorrect format and a launcher cleanup race.
        assert data["status"] == "FAILED" and not first["companion_closed"] and not second
        assert output != tag and json.loads(output)["Activation"] == tag
        return
    assert data["status"] == "PASSED" and "error" not in data
    assert first["pid"] != second["pid"] and first["assets"] == second["assets"]
    assert {Path(f).suffix for f in first["assets"]} >= {".js", ".css"}
    assert all(re.fullmatch("[a-f0-9]{64}", sha) for sha in first["assets"].values())
    for boot in data["starts"]:
        assert boot["health"]["ok"] and boot["health"]["ui"]
        assert boot["exit"] == 0 and boot["port_closed"]
        assert boot["companion"] and boot["companion_closed"]
    msg = data["restored"]
    assert msg["role"] == "assistant" and msg["id"] == run["output_id"]
    assert msg["session_id"] == run["session_id"] and msg["run_id"] == run["id"]
    assert msg["text"].strip() == tag == output
