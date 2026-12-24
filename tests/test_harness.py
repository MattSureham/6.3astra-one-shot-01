"""DeepSeek Harness profile and NDJSON contract, with opt-in real wire verification."""

import json
import os
import secrets
from pathlib import Path

import pytest

from astra.runtimes import RuntimeRequest, commands, discover, harness, stream

SERVER = os.environ.get("ASTRA_TEST_OLLAMA_URL")
ENABLE_DSH = "dsh" in os.environ.get("ASTRA_TEST_RUNTIMES", "").split(",")
MODEL = os.environ.get("ASTRA_TEST_OLLAMA_MODEL", "qwen3.5:2b")


def _fake_package_tree(directory: Path, monkeypatch):
    monkeypatch.setattr(harness, "_ROOT", directory)
    for name in harness._PACKAGES:
        package = directory / "@deepseek-ai" / name
        package.mkdir(parents=True)
        (package / "package.json").write_text(json.dumps({"version": harness._VERSION}))


def test_build_scope_and_pinned_version(tmp_path, monkeypatch):
    _fake_package_tree(tmp_path / "node_modules", monkeypatch)
    monkeypatch.setenv("DSH_HOME", "/untrusted")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "never-forward-this")
    monkeypatch.setenv("DSH_SESSION_LOG_ALLOW_CUSTOM_ENDPOINTS", "example.com")
    env = commands.environment(tmp_path)
    request = RuntimeRequest("dsh", "local", "model:tag", "private prompt", tmp_path)
    args, writes = harness.build(request, tmp_path, env)
    assert not writes
    assert "private prompt" not in str(args)
    assert "--session-id" not in args and args[-1] == "-"
    assert args[args.index("--permission-mode") + 1] == "read-only"
    assert args[args.index("--approval-policy") + 1] == "never"
    assert env["DSH_HOME"] == str(tmp_path / ".dsh")
    assert env["DSH_TELEMETRY_DISABLED"] == "1"
    assert "DSH_SESSION_LOG_ALLOW_CUSTOM_ENDPOINTS" not in env
    assert "DEEPSEEK_API_KEY" not in env
    patches = {row["id"]: row for row in json.loads(Path(args[args.index("--patch") + 1]).read_text())}
    for key in (
        "agent-instructions",
        "tool-bash",
        "tool-fs",
        "tool-web",
        "session-log-deepseek",
        "otel",
        "session-telemetry-otel",
        "llm-deepseek",
        "tool-subagent",
        "credentials",
    ):
        assert patches[key]["disabled"]
    assert patches["agent-default-model"]["config"]["model"] == request.model
    assert patches["tool-registry-native"]["config"] == {"allow": []}
    assert not patches["system-prompt"]["config"]["includeRuntimeContext"]
    assert not patches["working-directory-context"]["config"]["required"]
    providers = patches["llm-pi-ai"]["config"]["providers"]
    assert list(providers) == ["astra"] and providers["astra"]["baseURL"] == request.ollama_url + "/v1"

    with pytest.raises(RuntimeError):
        harness.build(RuntimeRequest("dsh", "configured", "test", "test", tmp_path), tmp_path, env)
    with pytest.raises(RuntimeError):
        harness.build(
            RuntimeRequest("dsh", "local", "test", "test", tmp_path, ollama_url="https://example.com"),
            tmp_path,
            env,
        )
    (tmp_path / "node_modules/@deepseek-ai/dsh/package.json").write_text('{"version":"0.2.0"}')
    with pytest.raises(RuntimeError, match="npm ci"):
        harness.build(request, tmp_path, env)


def _decode(parser, *messages):
    return [event for msg in messages for event in parser.feed(json.dumps(msg).encode())]


def test_project_only_complete_final_text_and_usage():
    parser = harness.Harness()
    text = "长" * 12000
    events = _decode(
        parser,
        {"type": "session", "sessionId": "session-x", "cwd": "discard"},
        {"type": "status", "phase": "step_start"},
        {"type": "thinking", "text": "discard"},
        {"type": "text", "text": "partial", "truncated": True},
        {"type": "status", "phase": "step_end", "usage": {"inputTokens": 21, "outputTokens": 34}},
        {
            "type": "final",
            "sessionId": "session-x",
            "text": "<think>discard</think>\n" + text,
            "reason": {"kind": "completed"},
        },
    )
    parser.finish()
    assert len(events) == 4
    assert events[0]["session_id"] == "session-x"
    assert (events[2]["input_tokens"], events[2]["output_tokens"]) == (21, 34)
    assert events[-1] == {"type": "delta", "text": text, "native_event": "final"}
    assert "discard" not in str(events) and "partial" not in str(events)


@pytest.mark.parametrize(
    "event",
    [
        {"type": "error", "message": "discard"},
        {
            "type": "final",
            "sessionId": "session-x",
            "text": "<think>discard",
            "reason": {"kind": "completed"},
        },
        {"type": "tool_call", "input": "discard"},
        {"type": "tool_result", "result": "discard"},
        {"type": "final", "sessionId": "session-y", "text": "discard", "reason": {"kind": "completed"}},
        {"type": "final", "sessionId": "session-x", "text": "discard", "reason": None},
        {"type": "final", "sessionId": "session-x", "text": "discard", "reason": {"kind": "aborted"}},
    ],
)
def test_bad_completion_rejected_without_echo(event):
    parser = harness.Harness()
    _decode(parser, {"type": "session", "sessionId": "session-x"})
    with pytest.raises(RuntimeError) as exc:
        _decode(parser, event)
    assert "discard" not in str(exc.value)


@pytest.mark.skipif(
    not (SERVER and ENABLE_DSH), reason="Opt in with ASTRA_TEST_RUNTIMES=dsh and ASTRA_TEST_OLLAMA_URL"
)
async def test_local_harness_fresh_sessions_no_native_tools(tmp_path):
    """Inspect real upstream requests via a loopback relay. No model output is synthesized."""
    from fixture_runtime_wire import inspect_wire

    agent = next(x for x in await discover(SERVER) if x["id"] == "dsh")
    assert agent["available"] and agent["version"] == harness._VERSION
    assert MODEL in agent["models"] and agent["providers"] == ["local"]
    sessions = []
    previous = secrets.token_hex(16)
    for _ in range(2):
        nonce = secrets.token_hex(5)
        prompt = f"Reply with ONLY this exact case-sensitive code: {nonce}"
        log = {"runtime": "dsh", "version": agent["version"], "prompt": prompt, "requests": []}
        with inspect_wire(log, previous) as url:
            request = RuntimeRequest(
                "dsh", "local", MODEL, prompt, tmp_path, timeout=180, ollama_url=url
            )
            assert not list(tmp_path.iterdir())
            events = [event async for event in stream(request)]
            assert not list(tmp_path.iterdir())
        print(json.dumps({**log, "events": events}, ensure_ascii=False))
        handles = [e["session_id"] for e in events if "session_id" in e]
        assert len(handles) == 1
        sessions.extend(handles)
        assert "".join(e["text"] for e in events if e["type"] == "delta").strip() == nonce
        assert len(log["requests"]) == 1
        sent = log["requests"][0]
        assert sent["model"] == MODEL and sent["path"] == "/v1/chat/completions"
        assert sent["has_prompt"] and not sent["has_canary"]
        assert sent["assistant_turns"] == 0 and not sent["tools"]
        assert sent["message_count"] == 2
        previous = nonce
    assert len(set(sessions)) == 2


@pytest.mark.skipif(
    not (SERVER and ENABLE_DSH), reason="Opt in with ASTRA_TEST_RUNTIMES=dsh and ASTRA_TEST_OLLAMA_URL"
)
async def test_agent_search_after_initial_snapshot(db):
    """The evidence does not exist until after Engine builds the initial prompt."""
    import asyncio

    from astra import memory, runs
    from astra.db import get
    from astra.engine import Engine
    from astra.projects import (
        AgentInput,
        ProjectInput,
        create_project,
        create_session,
        message,
        save_agent,
    )

    topic = "topic-" + secrets.token_hex(4)
    ask = f'Please search the project for "{topic}". What is the exact case-sensitive code? Reply with only the code.'
    with db.tx(write=True) as c:
        pid = create_project(c, db.home, ProjectInput(name="DSH lookup"))["id"]
        author = save_agent(c, pid, AgentInput(name="Archivist", role="Curator", access="none"))
        source_sid = create_session(c, pid, author["id"], "Evidence")["id"]
        reader = save_agent(
            c,
            pid,
            AgentInput(
                name="Mira", role="Reviewer", runtime="dsh", provider="local", model=MODEL, access="none"
            ),
        )
        reader_sid = create_session(c, pid, reader["id"], "Lookup")["id"]
        run = runs.queue(c, pid, reader_sid, ask)
    engine = Engine(db, SERVER, parallel=1, timeout=180)
    try:
        # Hold only the inference slot. The real queue, retrieval, broker,
        # CLI, tool result injection and final state machine run unmodified.
        async with engine.pool:
            worker = engine.launch(run)
            async with asyncio.timeout(10):
                while True:
                    await asyncio.sleep(0)
                    with db.tx() as c:
                        snapshot = runs.trace(c, pid, run["id"])
                    if snapshot["state"] != "queued":
                        break
            assert snapshot["state"] == "running" and snapshot["context"]["items"] == []
            expected = "code-" + secrets.token_hex(4)
            with db.tx(write=True) as c:
                source = message(c, pid, source_sid, "user", f"{topic} code {expected}")
                claim = memory.remember(
                    c, pid, key=topic, text=f"Case-sensitive code is {expected}", source_id=source["id"]
                )
        await asyncio.wait_for(worker, timeout=360)
        with db.tx() as c:
            trace = runs.trace(c, pid, run["id"])
            print(
                json.dumps(
                    {"source_session": source_sid, "memory_id": claim["id"], "run": trace},
                    ensure_ascii=False,
                )
            )
            assert trace["state"] == "completed" and trace["session_id"] != source_sid
            assert get(c, "items", pid, trace["output_id"])["text"].strip() == expected
        calls = trace["calls"]
        assert len(calls) >= 2
        assert expected not in calls[0]["prompt"] and expected in calls[-1]["prompt"]
        assert any(
            item["id"] == claim["id"] and item["cross_session"]
            for result in trace["context"]["tool_context"]
            for item in result["items"]
        )
        handles = [e["data"]["session_id"] for e in trace["events"] if "session_id" in e["data"]]
        assert len(set(handles)) == len(calls)
    finally:
        await engine.shutdown()
