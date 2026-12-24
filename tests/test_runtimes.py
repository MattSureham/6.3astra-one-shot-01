"""Protocol, failure and isolation tests. Uses synthetic events and subprocesses only."""

import asyncio
import json
import os
import secrets
import shlex
import sys
from dataclasses import replace
from pathlib import Path

import httpx
import pytest

from astra.runtimes import RuntimeRequest, commands, discover, ollama, process, protocols, stream
from astra.runtimes.base import valid_model


@pytest.fixture
def req(tmp_path):
    return RuntimeRequest("ollama", "local", "installed:latest", secrets.token_hex(8), tmp_path)


def feed(parser, **msg):
    return list(parser.feed(json.dumps(msg).encode()))


def test_codex_handles_metadata_warning_but_requires_turn_completion():
    parser = protocols.Codex()
    assert feed(parser, type="thread.started", thread_id="t-1")[0]["session_id"] == "t-1"
    assert feed(parser, type="item.completed", item={"type": "reasoning", "text": "private"}) == []
    warning = feed(
        parser, type="item.completed", item={"type": "error", "message": "Model metadata ..."}
    )[0]
    assert warning["type"] == "status"
    text = feed(parser, type="item.completed", item={"type": "agent_message", "text": "answer"})
    assert text[0]["text"] == "answer"
    with pytest.raises(RuntimeError, match="未正常结束"):
        parser.finish()
    stats = feed(parser, type="turn.completed", usage={"input_tokens": 23, "output_tokens": 12})[0]
    assert stats["input_tokens"] == 23 and stats["output_tokens"] == 12
    parser.finish()


def test_claude_no_duplicate_text_or_thinking():
    parser = protocols.Claude()
    feed(parser, type="system", subtype="init", session_id="session", tools=[])
    for label, content in [("thinking_delta", "hidden"), ("text_delta", "public")]:
        event = {"type": "content_block_delta", "delta": {"type": label, "text": content}}
        out = feed(parser, type="stream_event", event=event)
        if label == "thinking_delta":
            assert out == []
        else:
            assert [e["text"] for e in out] == ["public"]
    assert not feed(parser, type="assistant", message={"content": "public"})
    assert not feed(parser, type="result", subtype="success", result="public")
    parser.finish()


def test_claude_fallback_and_tool_guard():
    parser = protocols.Claude()
    with pytest.raises(RuntimeError):
        feed(parser, type="system", subtype="init", session_id="id", tools=["Read"])
    feed(parser, type="system", subtype="init", session_id="id")
    result = feed(parser, type="result", subtype="success", result="fallback")
    assert result[0]["text"] == "fallback"
    parser.finish()


def test_opencode_text_only_and_session_change():
    parser = protocols.OpenCode()
    feed(parser, type="step_start", sessionID="s1")
    assert feed(parser, type="reasoning", part={"type": "reasoning", "text": "hidden"}) == []
    with pytest.raises(RuntimeError, match="切换"):
        feed(parser, type="text", sessionID="s2", part={"type": "text", "text": "other"})
    feed(parser, type="text", sessionID="s1", part={"type": "text", "text": "value"})
    parser.finish()


@pytest.mark.parametrize(
    ("protocol", "event"),
    [
        (protocols.Codex, {"type": "turn.failed"}),
        (protocols.Codex, {"type": "item.started", "item": {"type": "command_execution"}}),
        (protocols.Claude, {"type": "result", "is_error": True}),
        (protocols.OpenCode, {"type": "error"}),
        (protocols.OpenCode, {"type": "tool_use"}),
    ],
)
def test_private_failure_details_stay_out_of_errors(protocol, event):
    secret = secrets.token_hex(12)
    with pytest.raises(RuntimeError) as exc:
        feed(protocol(), message=secret, **event)
    assert secret not in str(exc.value)
    with pytest.raises(RuntimeError) as malformed:
        list(protocol().feed(f"invalid {secret}".encode()))
    assert secret not in str(malformed.value)


@pytest.mark.parametrize(
    "url",
    [
        "http://elsewhere.example:11434",
        "https://127.0.0.1:11434",
        "http://127.0.0.1:11434@elsewhere.example:11434",
        "http://127.0.0.1:11434/path",
        "http://127.0.0.1:70000/",
        "http://127.0.0.1:0/",
        "http://localhost:1234\n",
    ],
)
def test_reject_non_loopback_and_url_injection(url):
    with pytest.raises(RuntimeError):
        ollama.endpoint(url)


def test_only_local_installed_tags_and_unambiguous_names():
    tags = {
        "models": [
            {"name": "installed:latest"},
            {"name": "some-marker:cloud"},
            {"name": "large:1t-cloud"},
            {"name": "alias:latest", "remote_host": "https://elsewhere.example"},
            {"name": "other:latest", "remote_model": "elsewhere"},
            {"name": "--help"},
        ]
    }
    assert ollama.local_names(tags) == ["installed:latest"]
    assert ollama.endpoint("http://localhost:11434/") == "http://127.0.0.1:11434"
    for unsafe in ("../bin", "--root", "a b", "a; echo test", "model\x00", "https://fake", ""):
        assert not valid_model(unsafe)


@pytest.mark.parametrize("kind", ["codex", "claude", "opencode"])
def test_local_builders_discard_global_tokens_and_flags(req, monkeypatch, kind):
    secret = secrets.token_hex(16)
    for key in [
        "ANTHROPIC_AUTH_TOKEN",
        "OPENAI_API_KEY",
        "OPENCODE_CONFIG",
        "HTTP_PROXY",
        "NODE_OPTIONS",
    ]:
        monkeypatch.setenv(key, secret)
    env = commands.environment(req.cwd)
    args, writes = getattr(commands, kind)(replace(req, runtime=kind), req.cwd, env)
    assert not writes
    assert secret not in repr((args, env))
    assert req.prompt not in repr((args, env))
    assert not set(args) & {"resume", "--resume", "--continue", "--dangerously-skip-permissions"}
    if kind == "codex":
        assert {"--ephemeral", "--ignore-user-config", "shell_tool", "view_image", "read-only"} <= set(
            args
        )
    elif kind == "claude":
        assert args[args.index("--tools") + 1] == ""
        assert {"--bare", "--strict-mcp-config", "--no-session-persistence"} <= set(args)
        assert env["MAX_THINKING_TOKENS"] == "0"
        external = {}
        commands.claude(replace(req, provider="configured"), req.cwd, external)
        assert "MAX_THINKING_TOKENS" not in external
    else:
        assert "--pure" in args
        assert json.loads(env["OPENCODE_CONFIG_CONTENT"])["permission"] == {"*": "deny"}


def test_explicit_credentials_are_scoped_to_provider(req, monkeypatch):
    key = secrets.token_hex(10)
    monkeypatch.setenv("OPENAI_API_KEY", key)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "unrelated")
    auth = {"openai": {"type": "api", "key": key}, "other": {"type": "api", "key": "unrelated"}}
    monkeypatch.setenv("OPENCODE_AUTH_CONTENT", json.dumps(auth))
    env = commands.environment(req.cwd)
    args, _ = commands.opencode(
        replace(req, runtime="opencode", provider="configured", model="openai/custom"), req.cwd, env
    )
    assert env["OPENAI_API_KEY"] == key and key not in repr(args)
    assert "ANTHROPIC_API_KEY" not in env
    assert json.loads(env["OPENCODE_AUTH_CONTENT"]) == {"openai": auth["openai"]}
    assert req.prompt not in repr(req)


def mock_provider(monkeypatch, rows):
    seen = []

    def handler(request):
        assert request.url.host == "127.0.0.1"
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": "installed:latest"}]})
        if request.url.path == "/api/version":
            return httpx.Response(200, json={"version": "1.2.3"})
        assert request.url.path == "/api/chat"
        seen.append(json.loads(request.content))
        return httpx.Response(200, text="\n".join(json.dumps(row) for row in rows))

    client = httpx.AsyncClient

    def local_only(**kwargs):
        assert not kwargs["trust_env"] and not kwargs["follow_redirects"]
        return client(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", local_only)
    return seen


async def test_local_controls_and_stream(req, monkeypatch):
    seen = mock_provider(
        monkeypatch,
        [
            {"message": {"thinking": "secret", "content": "文"}},
            {"message": {"content": "本"}},
            {"done": True, "prompt_eval_count": 10, "eval_count": 2},
        ],
    )
    events = [event async for event in stream(req)]
    assert [event["text"] for event in events[:2]] == ["文", "本"]
    assert "secret" not in repr(events)
    assert events[-1]["input_tokens"] == 10 and events[-1]["output_tokens"] == 2
    assert seen[0]["messages"] == [{"role": "user", "content": req.prompt}]
    with pytest.raises(RuntimeError):
        _ = [event async for event in stream(replace(req, model="unknown:latest"))]
    assert len(seen) == 1


async def test_discovery_without_clis(req, monkeypatch):
    mock_provider(monkeypatch, [])
    monkeypatch.setattr(process.shutil, "which", lambda _: None)
    result = {row["id"]: row for row in await discover(req.ollama_url)}
    assert result["ollama"]["models"] == ["installed:latest"]
    assert result["ollama"]["version"] == "1.2.3"
    assert not result["codex"]["available"]


@pytest.mark.parametrize(
    "rows",
    [
        [{"message": {"content": "incomplete"}}],
        [{"done": True}],
        [{"message": {"content": "partial"}, "done": True, "done_reason": "length"}],
        [{"error": "internal credentials"}],
    ],
)
async def test_incomplete_or_errored_output_is_failure(req, monkeypatch, rows):
    mock_provider(monkeypatch, rows)
    with pytest.raises(RuntimeError) as exc:
        _ = [event async for event in stream(req)]
    assert "credentials" not in str(exc.value)


@pytest.fixture
def scripted_cli(req, monkeypatch):
    """Replace just the binary in a private PATH. Still exercise real OS process handling."""
    mock_provider(monkeypatch, [])
    binary = req.cwd / "claude"
    script = req.cwd / "script.py"
    binary.write_text(
        f'#!/bin/sh\nexec {shlex.quote(sys.executable)} -I {shlex.quote(str(script))} "$@"\n'
    )
    binary.chmod(0o700)
    monkeypatch.setenv("PATH", str(req.cwd) + os.pathsep + os.defpath)

    def make(body: str):
        script.write_text("import sys, os, time, json, signal, subprocess\n" + body)
        return replace(req, runtime="claude", timeout=8)

    return make


def assert_no_child_or_home(root: Path, *pids: int):
    assert not list(root.glob("astra-cli-*"))
    for pid in pids:
        with pytest.raises(ProcessLookupError):
            os.kill(pid, 0)


@pytest.mark.parametrize("mode", ["timeout", "cancel", "double-cancel", "close"])
async def test_process_tree_cleanup(mode, scripted_cli):
    request = scripted_cli(
        """
child = subprocess.Popen([sys.executable, "-I", "-c", "import time; time.sleep(60)"])
signal.signal(signal.SIGTERM, signal.SIG_IGN)
sid = f"{os.getpid()}-{child.pid}"
print(json.dumps({"type": "system", "subtype":"init", "session_id": sid}), flush=True)
time.sleep(60)
"""
    )
    if mode == "timeout":
        request = replace(request, timeout=1.0)
    iterator = stream(request)
    event = await anext(iterator)
    pids = [int(pid) for pid in event["session_id"].split("-")]
    async with asyncio.timeout(5):
        if mode == "timeout":
            with pytest.raises(RuntimeError, match="超过"):
                await anext(iterator)
        elif mode in {"cancel", "double-cancel"}:
            task = asyncio.create_task(anext(iterator))
            await asyncio.sleep(0)
            task.cancel()
            if mode == "double-cancel":
                await asyncio.sleep(0.15)
                task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        else:
            await iterator.aclose()
    assert_no_child_or_home(request.cwd, *pids)


async def test_exit_status_does_not_disclose_stderr(scripted_cli):
    req = scripted_cli("print(sys.stdin.read(), file=sys.stderr)\nsys.exit(37)\n")
    with pytest.raises(RuntimeError, match="37") as exc:
        _ = [event async for event in stream(req)]
    assert req.prompt not in str(exc.value)
    assert_no_child_or_home(req.cwd)


async def test_streamed_prompt_and_empty_cwd(scripted_cli):
    req = scripted_cli(
        """
assert not os.listdir(".")
body=sys.stdin.read()
assert body and body not in sys.argv
assert "--no-session-persistence" in sys.argv
print(json.dumps({"type": "system", "subtype": "init", "session_id": "test"}))
print(json.dumps({"type": "result", "subtype": "success", "result": str(len(body))}))
"""
    )
    req = replace(req, prompt=secrets.token_hex(120_000))
    events = [event async for event in stream(req)]
    assert events[-1]["text"] == str(len(req.prompt))
    assert_no_child_or_home(req.cwd)


async def test_huge_bad_json_line_does_not_hang(scripted_cli):
    req = scripted_cli('sys.stdout.write("x" * 8_000_000)')
    async with asyncio.timeout(6):
        with pytest.raises(RuntimeError, match="过大"):
            _ = [event async for event in stream(req)]
    assert_no_child_or_home(req.cwd)


async def test_daemon_sigkill_does_not_orphan_cli(scripted_cli):
    request = scripted_cli(
        """
child = subprocess.Popen([sys.executable, "-I", "-c", "import time; time.sleep(60)"])
signal.signal(signal.SIGTERM, signal.SIG_IGN)
sid = f"{os.getpid()}-{child.pid}"
print(json.dumps({"type": "system", "subtype":"init", "session_id": sid}), flush=True)
time.sleep(60)
"""
    )
    runner = """
import asyncio, sys
from pathlib import Path
from astra.runtimes import ADAPTERS, RuntimeRequest

async def invoke():
    req = RuntimeRequest("claude", "local", "synthetic", "test", Path(sys.argv[1]))
    async for event in ADAPTERS["claude"].run(req):
        print(event["session_id"], flush=True)

asyncio.run(invoke())
"""
    daemon = await asyncio.create_subprocess_exec(
        sys.executable, "-c", runner, str(request.cwd), stdout=asyncio.subprocess.PIPE
    )
    try:
        async with asyncio.timeout(5):
            line = await daemon.stdout.readline()
            assert line
            pids = [int(pid) for pid in line.split(b"-")]
    finally:
        if daemon.returncode is None:
            daemon.kill()
        await daemon.wait()
    async with asyncio.timeout(5):
        while True:
            try:
                assert_no_child_or_home(request.cwd, *pids)
                break
            except (AssertionError, pytest.fail.Exception):
                await asyncio.sleep(0.1)


def test_private_wrapper_chunk_boundaries_and_examples():
    public = "Output example: <think>this is an HTML example</think>."
    full = "\n<think>discard</think> <thinking>still private</thinking>\n" + public
    for split in range(len(full) + 1):
        parser = protocols.Codex()
        feed(parser, type="thread.started", thread_id="t-1")
        out = []
        for chunk in (full[:split], full[split:]):
            out.extend(
                feed(parser, type="item.completed", item={"type": "agent_message", "text": chunk})
            )
        feed(parser, type="turn.completed")
        parser.finish()
        assert "".join(e["text"] for e in out) == public


async def test_provider_streamed_private_prefix(req, monkeypatch):
    mock_provider(
        monkeypatch,
        [
            {"message": {"content": "<th"}},
            {"message": {"content": "ink>discard</thi"}},
            {"message": {"content": "nk>\nanswer"}},
            {"done": True},
        ],
    )
    events = [event async for event in stream(req)]
    assert [e["text"] for e in events] == ["answer"]


def test_unclosed_private_prefix_fails_without_emitting_any_content():
    parser = protocols.Codex()
    feed(parser, type="thread.started", thread_id="t-1")
    text = "<think>" + "x" * 100000
    assert feed(parser, type="item.completed", item={"type": "agent_message", "text": text}) == []
    assert len(parser.visible.tail) < 20
    feed(parser, type="turn.completed")
    with pytest.raises(RuntimeError, match="可见正文"):
        parser.finish()


def test_claude_rejects_mismatched_native_session():
    parser = protocols.Claude()
    feed(parser, type="system", subtype="init", session_id="first")
    with pytest.raises(RuntimeError, match="切换"):
        feed(parser, type="result", subtype="success", result="other", session_id="second")


@pytest.mark.parametrize("unsafe", ["", ".", "../state", "/", "~", "/tmp"])
def test_configured_codex_rejects_overbroad_write_exception(monkeypatch, req, unsafe):
    for key in ["CODEX_API_KEY", "OPENAI_API_KEY"]:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("CODEX_HOME", unsafe)
    with pytest.raises(RuntimeError):
        commands.codex(replace(req, provider="configured"), req.cwd, {})


def test_configured_key_needs_no_codex_home_exception(monkeypatch, req):
    monkeypatch.setenv("CODEX_API_KEY", "synthetic")
    monkeypatch.setenv("CODEX_HOME", "")
    env = {}
    _, paths = commands.codex(replace(req, provider="configured"), req.cwd, env)
    assert not paths and Path(env["CODEX_HOME"]).parent == req.cwd


def test_runtime_error_finish_is_not_a_success():
    with pytest.raises(RuntimeError, match="正常结束"):
        feed(
            protocols.Claude(),
            type="result",
            subtype="success",
            result="incomplete",
            stop_reason="tool_use",
        )
    with pytest.raises(RuntimeError, match="正常结束"):
        feed(protocols.OpenCode(), type="step_finish", sessionID="s", part={"reason": "error"})


def test_codex_home_must_not_be_cwd_under_an_alias(req, monkeypatch, tmp_path):
    for key in ["CODEX_API_KEY", "OPENAI_API_KEY"]:
        monkeypatch.delenv(key, raising=False)
    folder = tmp_path / "CODEX"
    folder.mkdir()
    monkeypatch.chdir(folder)
    alias = tmp_path / "codex"
    if not alias.exists():
        alias.symlink_to(folder, target_is_directory=True)
    monkeypatch.setenv("CODEX_HOME", str(alias))
    with pytest.raises(RuntimeError):
        commands.codex(replace(req, provider="configured"), req.cwd, {})
