"""Exercise owner-selected restrictions with hostile, scripted tool requests. No model involved."""

import json
import secrets
from pathlib import Path

import pytest
from pydantic import ValidationError

from astra import runs, runtimes, tasks
from astra.broker import Broker
from astra.db import DomainError
from astra.engine import Engine
from astra.http_models import ChatInput, TaskInput
from astra.memory import list_memory
from astra.projects import project
from astra.protocol import build_prompt

OBSERVE = {"list", "grep", "read", "search", "tasks"}
CHANGE = {"write", "edit"}
TEAM = {"remember", "create_task", "set_task", "delegate", "send"}


@pytest.mark.parametrize(
    ("scope", "permitted"),
    [
        ("answer", set()),
        ("read", OBSERVE),
        ("workspace", OBSERVE | CHANGE),
        ("all", OBSERVE | CHANGE | TEAM),
    ],
)
async def test_scope_enforced_against_unlisted_operations(db, team, scope, permitted):
    pid, a, b, s, _ = team
    engine = Engine(db, "http://127.0.0.1:1")
    marker = secrets.token_hex(6)
    with db.tx(write=True) as c:
        c.execute("UPDATE agents SET access='review' WHERE id=?", (a["id"],))
        root = Path(project(c, pid)["root"])
        row = runs.queue(c, pid, s["id"], "Review", tool_scope=scope)
        run, agent, ctx, text, _ = runs.start(c, pid, row["id"])
    prompt = build_prompt(agent, ctx, text, [])
    assert {json.loads(t)["tool"] for t in prompt.splitlines() if t.startswith('{"tool":')} == permitted
    broker = Broker(engine, run, agent, ctx)
    for tool in (TEAM | OBSERVE | CHANGE | {"invented"}) - permitted:
        result = await broker.invoke(
            {
                "tool": tool,
                "agent": b["name"],
                "key": marker,
                "title": marker,
                "path": "new.txt",
                "text": marker,
                "tool_scope": "all",
            }
        )
        assert not result["ok"] and result["error"] == "本次执行不允许此工具"
    if "list" in permitted:
        assert (await broker.invoke({"tool": "list", "path": ""}))["ok"]
    with db.tx() as c:
        assert not list_memory(c, pid)
        assert not c.execute("SELECT 1 FROM tasks").fetchone()
        assert not (root / "new.txt").exists()
        trace = runs.trace(c, pid, row["id"])
        assert not trace["approvals"] and trace["config"]["tool_scope"] == scope
        assert any(e["kind"] == "tool.result" and not e["data"]["ok"] for e in trace["events"])


@pytest.mark.parametrize("mode", ["answer", "read", "workspace"])
def test_deferred_task_and_retry_keep_restrictions(db, team, mode):
    pid, a, _, s, _ = team
    with db.tx(write=True) as c:
        work = tasks.create_task(
            c, pid, agent_id=a["id"], title="Inspect", tool_scope=mode, session_id=s["id"]
        )
        assert work["metadata"]["tool_scope"] == mode
        assert tasks.owner_index(c, pid)[0]["tool_scope"] == mode
        with pytest.raises(DomainError, match="保持原工具范围"):
            runs.queue(c, pid, s["id"], "", task_id=work["id"], tool_scope="all")
        row = runs.queue(c, pid, s["id"], "", task_id=work["id"])
        run, agent, *_ = runs.start(c, pid, row["id"])
        assert agent["tool_scope"] == mode
        runs.finish(c, pid, run["id"], "interrupted", error="stop")
        with pytest.raises(DomainError, match="保持原工具范围"):
            runs.queue(c, pid, s["id"], "", retry_of=run["id"], tool_scope="all")
        retry = runs.queue(c, pid, s["id"], "", retry_of=run["id"])
        assert runs.trace(c, pid, retry["id"])["config"]["tool_scope"] == mode


def test_scope_must_be_known_and_compatible_with_file_contract(db, team):
    with pytest.raises(ValidationError):
        TaskInput(title="X", agent_id="Y", tool_scope="unsafe")
    with pytest.raises(ValidationError):
        ChatInput(text="X", tool_scope="unsafe")
    pid, a, *_ = team
    with db.tx(write=True) as c, pytest.raises(DomainError, match="需要允许提出文件修改"):
        tasks.create_task(c, pid, title="X", agent_id=a["id"], tool_scope="read", deliverable="a.md")


async def test_answer_only_renders_a_literal_protocol_example(monkeypatch, db, team):
    pid, _, _, session, _ = team
    raw = json.dumps({"tool": "remember", "key": "demo", "text": secrets.token_hex(8)})

    async def example(_):
        yield {"type": "delta", "text": raw}

    monkeypatch.setattr(runtimes, "stream", example)
    engine = Engine(db, "http://127.0.0.1:1")
    with db.tx(write=True) as c:
        row = runs.queue(c, pid, session["id"], "Show JSON syntax", tool_scope="answer")
    await engine.launch(row)
    with db.tx() as c:
        trace = runs.trace(c, pid, row["id"])
        assert trace["state"] == "completed"
        assert len(trace["calls"]) == 1 and trace["calls"][0]["output"] == raw
        assert not any(e["kind"].startswith("tool.") for e in trace["events"])
        assert not list_memory(c, pid)
