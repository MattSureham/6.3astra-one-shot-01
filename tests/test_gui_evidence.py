"""Offline consistency of the browser artifacts. New measurements require Chrome."""

import hashlib
import json
from pathlib import Path

import pytest

from astra.protocol import prompt_cost


@pytest.mark.parametrize("folder", [".", "release"])
def test_published_browser_run(folder):
    root = Path(__file__).parents[1] / "evidence/gui" / folder
    data = json.loads((root / "results.json").read_text(encoding="utf-8"))
    assert data["status"] == "PASSED" and data["errors"] == []
    assert data["database"] == dict(integrity="ok", foreign_key_violations=0, unfinished=0)
    assert len(data["steps"]) >= 23 and all(s["passed"] for s in data["steps"])
    assert len({s["server_pid"] for s in data["servers"]}) == 2
    if folder == "release":
        assert len(data["steps"]) >= 24 and "glossary" in data["screens"]
        term = next(s for s in data["steps"] if "project alias" in s["title"])
        record = term["record"]
        (alias,) = record["metadata"]["aliases"]
        assert record["kind"] == "fact" and record["category"] == "term"
        assert not record["pinned"] and alias not in record["text"] + record["title"]
        assert f"匹配领域术语「{alias}」" in term["reason"]
    assert {
        "workspace",
        "mobile",
        "review",
        "inspector",
        "tool-costs",
        "versions",
        "dark",
        "tasks",
    } <= data["screens"].keys()
    for key, screen in data["screens"].items():
        blob = (root / (key + ".png")).read_bytes()
        assert hashlib.sha256(blob).hexdigest() == screen["sha256"]
        assert int.from_bytes(blob[16:20], "big") == screen["viewport"]["width"]
        assert int.from_bytes(blob[20:24], "big") == screen["viewport"]["height"]
    read, write = data["reader"], data["writer"]
    for tr in (read, write):
        assert tr["runtime"] == "ollama" and tr["provider"] == "local" and tr["state"] == "completed"
        assert tr["context"]["used"] <= tr["context"]["budget"]
        for call in tr["calls"]:
            assert prompt_cost(call["prompt"], call["ordinal"]) == call["usage"]["astra"]
    assert read["id"] != write["id"] and read["session_id"] == write["session_id"]
    approval = write["approvals"][0]
    sha = hashlib.sha256(approval["payload"]["text"].encode()).hexdigest()
    assert approval["state"] == "approved"
    assert approval["result"]["file"]["sha256"] == sha
    assert write["calls"][-1]["usage"]["astra"]["results"][-1]["sha256"] == sha
