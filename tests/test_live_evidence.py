"""Offline integrity controls for both successful and unsuccessful acceptance runs.

These tests replay measurements. They cannot substitute for new inference runs.
"""

from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path

import pytest

from scripts.acceptance import CASES
from scripts.demo import choose
from scripts.live import Unavailable
from scripts.verify_live import checks, expected_build_module

DIRECTORY = Path(__file__).parents[1] / "evidence/live"
ARCHIVES = sorted(DIRECTORY.glob("*.json"))


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def passed(case):
    data = [d for f in DIRECTORY.glob(case + "-*.json") if (d := load(f))["status"] == "PASSED"]
    assert data, f"No live pass for {case}"
    return max(data, key=lambda d: d["started"])


@pytest.mark.parametrize("path", ARCHIVES, ids=lambda path: path.name)
def test_outcome_is_reproducible_from_captured_data(path):
    data = load(path)
    assert data["case"] in CASES
    assert path.stem == data["case"] + "-" + data["id"]
    assert re.fullmatch("[0-9a-f]{12}", data["id"])
    assert datetime.fromisoformat(data["started"]) < datetime.fromisoformat(data["ended"])
    assert not re.search(
        r"/Users/|/home/|/private/var/|/tmp/|<think(?:ing)?>|<analysis>|[a-z_]+_api_key",
        path.read_text(encoding="utf-8"),
        re.I,
    )
    if "checks" not in data:
        assert data["status"] in {"UNVERIFIED", "BLOCKED", "FAILED"} and data["problem"]
        return
    replay = checks(data)
    assert replay == data["checks"]
    assert data["status"] == ("PASSED" if all(replay.values()) else "FAILED")
    assert all(s["code"] == data["environment"]["backend_sha256"] for s in data["servers"])


def test_each_recorded_trial_uses_unique_sessions_and_fresh_inputs():
    assert ARCHIVES
    sessions, runs, projects, tokens = set(), set(), set(), set()
    for path in ARCHIVES:
        d = load(path)
        for current, seen in (
            ({p["id"] for p in d["projects"]}, projects),
            ({r["id"] for r in d["traces"].values()}, runs),
            ({r["session_id"] for r in d["traces"].values()}, sessions),
            (
                {
                    d["observations"][k]
                    for k in ("secret", "token", "old", "progress", "mail", "todo")
                    if k in d["observations"]
                },
                tokens,
            ),
        ):
            assert not current & seen
            seen.update(current)
    assert len(tokens) >= 8


@pytest.mark.parametrize("case", list(CASES))
def test_production_acceptance_has_measured_success(case):
    data = passed(case)
    assert all(checks(data).values())
    assert all(
        t["runtime"] in {"codex", "claude", "opencode", "ollama", "dsh"} and t["provider"] == "local"
        for t in data["traces"].values()
    )


@pytest.mark.parametrize(
    "mode",
    ["prompt", "stream", "context", "workspace", "answer", "provider", "native", "input", "decoy"],
)
def test_reject_falsified_cross_runtime_evidence(mode):
    data = passed("C")
    t = data["traces"]["consumer"]
    match mode:
        case "prompt":
            t["calls"][0]["prompt"] = "shortened"
        case "stream":
            t["deltas"][0]["data"]["offset"] += 1
        case "context":
            t["context"]["used"] = t["context"]["budget"] + 1
        case "workspace":
            t["workspace_entries"] = ["solution.txt"]
        case "answer":
            t["reply"]["text"] = "unrelated"
        case "provider":
            t["provider"] = "configured"
        case "native":
            t["events"] = [e for e in t["events"] if e["kind"] != "status"]
        case "input":
            t["input"]["text"] += data["observations"]["token"]
        case "decoy":
            t["calls"][0]["prompt"] += data["observations"]["decoy"]["messages"][0]["text"]
    assert not all(checks(data).values())


def test_reject_reuse_or_history_leak():
    data = passed("B")
    data["servers"][-1]["server_pid"] = data["servers"][0]["server_pid"]
    assert not checks(data)["complete stop before fresh daemon"]
    data = passed("D")
    data["observations"]["stale"] = []
    assert not checks(data)["past traces marked stale"]
    data = passed("G")
    data["observations"]["rollout_after_sha256"] = "new contents"
    assert not checks(data)["preview and immutable source"]
    data = passed("K")
    data["observations"]["review"][0]["before"].append("build_id.py")
    assert not checks(data)["one diff approved before installing literal module"]


@pytest.mark.parametrize(
    "program",
    [
        "BUILD_ID='wrong'",
        "import os",
        "BUILD_ID='target'\nprint('more')",
        "x = 'target'",
        "BUILD_ID = f'target'",
        "BUILD_ID = ''.join(['target'])",
        "###" * 200,
        "x[",
    ],
)
def test_file_acceptance_guard_rejects_nonliteral_or_extra_actions(program):
    assert expected_build_module("BUILD_ID='target'\n", "target")
    assert not expected_build_module(program, "target")


def test_demo_never_substitutes_a_missing_runtime_or_model():
    options = [
        {"id": "ollama", "models": ["installed", "qwen3.5:9b"], "available": True},
        {"id": "codex", "models": ["installed"], "available": True},
        {"id": "claude", "models": ["installed"], "available": False},
    ]
    assert choose(options, None, None) == ("qwen3.5:9b", "ollama")
    assert choose(options, "installed", None) == ("installed", "codex")
    for model, runtime in (("other", None), ("installed", "claude"), (None, "codex")):
        with pytest.raises(Unavailable):
            choose(options, model, runtime)
    with pytest.raises(Unavailable):
        choose([], None, None)
