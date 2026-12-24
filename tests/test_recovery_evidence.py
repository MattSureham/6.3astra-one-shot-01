"""Validate recovery archives offline. Never launch a CLI or signal a PID from pytest."""

import json
import re
from datetime import datetime
from pathlib import Path

import pytest

from scripts.recovery import CASE_NAMES, assess, digest, sessions

ARCHIVES = sorted((Path(__file__).parents[1] / "evidence/recovery").glob("*.json"))


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def test_archived_recovery_runs_are_accounted_for():
    assert ARCHIVES
    ids = set()
    for path in ARCHIVES:
        report = load(path)
        assert path.stem == report["id"] and path.stem not in ids
        ids.add(path.stem)
        assert datetime.fromisoformat(report["started"]) < datetime.fromisoformat(report["ended"])
        assert not re.search(
            r"/Users/|/home/|/private/var/|/tmp/|<think(?:ing)?>|<analysis>|[a-z_]+_api_key",
            path.read_text(encoding="utf-8"),
            re.I,
        )
        assert report["failures"] == assess(report)
        assert report["status"] == ("FAILED" if report["failures"] else "PASSED")


@pytest.fixture
def passed():
    cases = [r for path in ARCHIVES if (r := load(path))["status"] == "PASSED"]
    assert cases
    return max(cases, key=lambda r: r["started"])


def test_raw_recovery_transcripts(passed):
    assert tuple(passed["cases"]) == CASE_NAMES
    codes = {case["memory"]["text"] for case in passed["cases"].values()}
    assert len(codes) == len(CASE_NAMES)
    evidence = []
    for name, case in passed["cases"].items():
        code = case["memory"]["text"]
        assert re.fullmatch("Q[0-9A-F]{8}", code)
        assert code not in case["task"]["text"] + case["task"]["title"]
        for run in (case["finish"], case["result"]):
            evidence.extend(sessions(run))
            assert not run["stale"]
            ctx = run["context"]
            for call in run["calls"]:
                assert ctx["rendered"] in call["prompt"]
                assert ctx["query"] in call["prompt"].split("\nCURRENT REQUEST\n", 1)[1]
                assert not any(secret in call["prompt"] for secret in codes - {code})
                assert datetime.fromisoformat(call["ended_at"]) >= datetime.fromisoformat(
                    call["created_at"]
                )
        if name != "pending":
            assert code not in case["request"]["text"]
            assert case["result"]["calls"][-1]["output"].strip() == code
    assert len(evidence) == len(set(evidence)) >= 11
    assert len(passed["events"]) == passed["final"]["cursor"]
    write = passed["cases"]["pending"]
    assert write["decision"]["file"]["sha256"] == digest(passed["write"]["text"].encode())
    assert write["new_proposal"]["approvals"][0]["id"] == write["decision"]["id"]
    assert write["before"]["approvals"][0]["id"] != write["decision"]["id"]


@pytest.mark.parametrize(
    "location,change,gate",
    [
        (("old_approval", "status"), 200, "approval.blocked"),
        (("boots", 2, "health", "recovered"), 1, "boot.recovered"),
        (("cases", "crash", "gone"), False, "crash.owned"),
        (("cases", "exit", "finish", "calls", 0, "output"), "", "exit.history"),
        (("cases", "stop", "stop", "ok"), False, "stop.reason"),
        (("cases", "pending", "finish", "approvals", 0, "state"), "approved", "pending.cancel"),
        (("cases", "timeout", "result", "calls", 0, "output"), "wrong", "timeout.code"),
        (("idle", "files"), ["early.txt"], "workspace.empty"),
        (("final", "memory"), [], "crash.memory"),
    ],
)
def test_reject_tampering(passed, location, change, gate):
    row = passed
    for key in location[:-1]:
        row = row[key]
    row[location[-1]] = change
    assert gate in assess(passed)


def test_reject_hidden_replay(passed):
    event = next(e for e in passed["events"] if e["kind"] == "call.started")
    passed["events"].append(event)
    assert "no_replay.calls" in assess(passed)


def test_source_manifest_detects_mutation(tmp_path):
    from scripts.recovery import backend_snapshot, package_hash

    local = backend_snapshot(tmp_path, "")
    original = package_hash(local)
    (local / "protocol.py").write_text("# changed\n", encoding="utf-8")
    assert original != package_hash(local)
    with pytest.raises(RuntimeError, match="invalid backend tree"):
        backend_snapshot(tmp_path / "other", "--help")


def test_locked_trial_proves_same_code_and_no_extra_actions(passed):
    assert passed["schema"] == 2
    assert re.fullmatch(r"[0-9a-f]{64}", passed["source_sha256"])
    assert {b["source_sha256"] for b in passed["boots"]} == {passed["source_sha256"]}
    assert passed["pre_crash"]["memory"] == passed["final"]["memory"]
    assert [e["data"]["tool"] for e in passed["events"] if e["kind"] == "tool.request"] == [
        "write",
        "write",
    ]
    assert len([e for e in passed["events"] if e["kind"] == "tool.result"]) == 1
    passed["boots"][2]["source_sha256"] = "changed"
    assert "boot.source" in assess(passed)


def test_recovery_cannot_hide_extra_knowledge(passed):
    passed["final"]["memory"].append(passed["final"]["memory"][0])
    assert "memory.side_effects" in assess(passed)
