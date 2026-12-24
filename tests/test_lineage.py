"""Production transactions with scripted messages. No model or provider is called."""

import asyncio
import json
import secrets
from pathlib import Path

import pytest

from astra import history, importers, memory, projects, runs, tasks
from astra.broker import Broker
from astra.db import DomainError, get
from astra.engine import Engine
from astra.retrieval import Scope, build_context, search


def start(db, pid, sid, text, **other):
    with db.tx(write=True) as c:
        queued = runs.queue(c, pid, sid, text, **other)
        run, agent, context, *_ = runs.start(c, pid, queued["id"])
    return Broker(Engine(db, "http://127.0.0.1:1"), run, agent, context)


def correct(c, pid, source, topic, old, new):
    previous = memory.remember(c, pid, key=topic, text=old, source_id=source, kind="decision")
    return memory.remember(c, pid, key=topic, text=new, expected_id=previous["id"], reason="revised")


@pytest.mark.parametrize("mode", ["send", "task", "result"])
@pytest.mark.parametrize("source", ["input_id", "output_id"])
async def test_revision_follows_the_entire_raw_turn(db, team, mode, source):
    pid, a, b, sa, sb = team
    topic, old, new = [secrets.token_hex(8) for _ in range(3)]
    text = f"{topic} launch code {old}"
    work = None
    if mode == "result":
        a, b, sa, sb = b, a, sb, sa
        with db.tx(write=True) as c:
            work = tasks.create_task(
                c,
                pid,
                title=topic,
                text="review",
                agent_id=a["id"],
                session_id=sa["id"],
                requester_id=b["id"],
                requester_session_id=sb["id"],
            )["id"]
    broker = start(db, pid, sa["id"], text, task_id=work)
    if mode != "result":
        action = (
            {"tool": "send", "agent": b["name"], "text": text}
            if mode == "send"
            else {"tool": "create_task", "title": topic, "text": text}
        )
        assert (await broker.invoke(action))["ok"]
    with db.tx(write=True) as c:
        runs.finish(c, pid, broker.rid, "completed", text="Report " + text)
        assert old in build_context(c, pid, sb["id"], topic)["rendered"]
        record = get(c, "runs", pid, broker.rid)
        correct(c, pid, record[source], topic, text, new)
        packet = build_context(c, pid, sb["id"], topic)
        assert new in packet["rendered"] and old not in packet["rendered"]
        assert old in get(c, "items", pid, record[source])["text"]


def test_anonymous_renamed_file_does_not_revive_retired_history(db, team):
    pid, _, b, _, sb = team
    topic, old, new = [secrets.token_hex(8) for _ in range(3)]
    data = [{"id": secrets.token_hex(), "role": "user", "text": f"{topic} launch code {old}"}]
    parsed = importers.parse_history(json.dumps(data))
    with db.tx(write=True) as c:
        original = history.ingest(c, pid, parsed, "incoming.json")
        item = search(c, Scope(pid, b), topic)[0]
        correct(c, pid, item["id"], topic, item["text"], new)
        for preview in [True, False]:
            alias = history.ingest(c, pid, parsed, "archive.json", preview=preview)
            assert original["session_id"] == alias["session_id"] and alias["duplicates"] == 1
        with pytest.raises(DomainError):
            history.ingest(c, pid, parsed, "copy.json", audience=["owner"])
        extended = importers.parse_history(json.dumps([*data, {"role": "assistant", "text": "more"}]))
        update = history.ingest(c, pid, extended, "archive.json")
        assert update["count"] == 1 and update["duplicates"] == 1
        packet = build_context(c, pid, sb["id"], topic)
        assert new in packet["rendered"] and old not in packet["rendered"]


async def test_expired_indirect_source_cannot_be_installed_during_approval(db, team):
    pid, a, b, sa, sb = team
    topic, secret = secrets.token_hex(), secrets.token_hex()
    with db.tx(write=True) as c:
        projects.save_agent(c, pid, projects.AgentInput(name=a["name"], access="review"), a["id"])
        mem = memory.remember(c, pid, key=topic, text=secret, expires_at="2100-01-01T00:00:00Z")
        folder = Path(projects.project(c, pid)["root"])
    origin = start(db, pid, sb["id"], topic)
    assert (await origin.invoke({"tool": "send", "agent": a["name"], "text": secret}))["ok"]
    with db.tx(write=True) as c:
        runs.finish(c, pid, origin.rid, "completed", text="Done")
    writer = start(db, pid, sa["id"], "write received information")
    assert secret in writer.ctx["rendered"] and mem["id"] not in writer.parents
    submit = asyncio.create_task(writer.invoke({"tool": "write", "path": "out.txt", "text": secret}))
    async with asyncio.timeout(3):
        while not writer.engine.gates:
            assert not submit.done()
            await asyncio.sleep(0.005)
        with db.tx(write=True) as c:
            c.execute("UPDATE items SET expires_at='2001-01-01T00:00:00Z' WHERE id=?", (mem["id"],))
        decision = await writer.engine.decide(pid, next(iter(writer.engine.gates)), True)
        assert decision["state"] == "conflict" and not (await submit)["ok"]
    assert not (folder / "out.txt").exists()
    with db.tx(write=True) as c:
        runs.finish(c, pid, writer.rid, "completed", text="saved")
        trace = runs.trace(c, pid, writer.rid)
        assert trace["state"] == "interrupted" and trace["stale"]


@pytest.mark.parametrize("tool", ["remember", "create_task", "send"])
async def test_commit_rechecks_after_interleaved_edit(db, team, tool, monkeypatch):
    pid, _, b, sa, sb = team
    old, new, topic = [secrets.token_hex(8) for _ in range(3)]
    with db.tx(write=True) as c:
        initial = memory.remember(c, pid, key=topic, text=old)
    broker = start(db, pid, sa["id"], topic)
    fresh = broker.ensure_fresh

    def edit():
        fresh()
        with db.tx(write=True) as c:
            memory.remember(c, pid, key=topic, text=new, expected_id=initial["id"], reason="update")

    monkeypatch.setattr(broker, "ensure_fresh", edit)
    result = await broker.invoke(
        {"tool": tool, "key": "summary", "title": topic, "agent": b["name"], "text": old}
    )
    assert not result["ok"]
    with db.tx(write=True) as c:
        runs.finish(c, pid, broker.rid, "completed", text="done")
        assert runs.trace(c, pid, broker.rid)["state"] == "interrupted"
        assert old not in build_context(c, pid, sb["id"], topic)["rendered"]


def test_omitting_scope_on_conflict_resolution_keeps_the_restricted_source(db, team):
    pid, a, b, *_ = team
    secret = secrets.token_hex()
    with db.tx(write=True) as c:
        base = memory.remember(c, pid, key="name", text="public")
        proposal = memory.remember(c, pid, key="name", text=secret, audience=["role:" + a["role"]])
        decision = memory.remember(
            c,
            pid,
            key="name",
            text=secret,
            resolve_id=proposal["id"],
            expected_id=base["id"],
            reason="accepted",
        )
        assert decision["audience"] == proposal["audience"]
        assert not search(c, Scope(pid, b), secret)
        assert search(c, Scope(pid, a), secret)[0]["id"] == decision["id"]


@pytest.mark.parametrize("access", ["none", "read", "review"])
async def test_workspace_result_checked_before_delegation_return_and_history(
    db, team, monkeypatch, access
):
    pid, a, b, sa, _ = team
    secret = secrets.token_hex()
    with db.tx(write=True) as c:
        who = projects.save_agent(
            c, pid, projects.AgentInput(name=a["name"], access=access, orchestrator=True), a["id"]
        )
        (Path(projects.project(c, pid)["root"]) / "source.txt").write_text(secret)
        queued = runs.queue(c, pid, sa["id"], "Ask Luna")
    engine = Engine(db, "http://127.0.0.1:1")
    prompts = []

    async def invoke(run, step, prompt):
        if run["agent_id"] == who["id"]:
            if step == 1:
                return json.dumps(
                    {
                        "tool": "delegate",
                        "agent": b["name"],
                        "title": "report",
                        "text": "read source.txt",
                    }
                )
            prompts.append(prompt)
            return "done"
        if step == 1:
            return json.dumps({"tool": "read", "path": "source.txt"})
        assert secret in prompt
        return secret

    monkeypatch.setattr(engine, "invoke", invoke)
    await engine.launch(queued)
    assert len(prompts) == 1 and (secret in prompts[0]) == (access != "none")
    with db.tx(write=True) as c:
        assert runs.trace(c, pid, queued["id"])["state"] == "completed"
        assert bool(search(c, Scope(pid, who), secret)) == (access != "none")
        assert search(c, Scope(pid, b), secret)
        narrowed = projects.save_agent(
            c, pid, projects.AgentInput(name=b["name"], access="none"), b["id"]
        )
        assert not search(c, Scope(pid, narrowed), secret)


async def test_workspace_read_governs_agent_proposal_and_send(db, team):
    pid, a, b, sa, _ = team
    value = secrets.token_hex()
    with db.tx(write=True) as c:
        (Path(projects.project(c, pid)["root"]) / "source.txt").write_text(value)
        no_files = projects.save_agent(
            c, pid, projects.AgentInput(name=b["name"], access="none"), b["id"]
        )
    reader = start(db, pid, sa["id"], "read")
    assert (await reader.invoke({"tool": "read", "path": "source.txt"}))["ok"]
    assert not (await reader.invoke({"tool": "send", "agent": b["name"], "text": value}))["ok"]
    claim = await reader.invoke({"tool": "remember", "key": "report", "text": value})
    assert claim["ok"]
    with db.tx(write=True) as c:
        runs.finish(c, pid, reader.rid, "completed", text=value)
        assert not search(c, Scope(pid, no_files), value)
        assert search(c, Scope(pid, a), value)
        assert memory.memory(c, pid, claim["result"]["id"])["audience"] == ["workspace:read"]


@pytest.mark.parametrize("private", [True, False])
def test_work_request_charged_once_while_grants_and_dependencies_remain(db, team, private):
    from astra.protocol import build_prompt

    pid, a, _, s, _ = team
    payload = secrets.token_hex(22)
    with db.tx(write=True) as c:
        job = tasks.create_task(
            c,
            pid,
            title="Check",
            text=payload,
            agent_id=a["id"],
            session_id=s["id"],
            private=private,
            file_scope=True,
        )
        row = runs.queue(c, pid, s["id"], "", task_id=job["id"])
        _, agent, ctx, text, _ = runs.start(c, pid, row["id"])
        assert build_prompt(agent, ctx, text, []).count(payload) == 1
        assert job["id"] in ctx["dependencies"]
        assert not any(r["id"] == job["id"] for r in ctx["items"])
        assert any(r["id"] == job["id"] and "全文" in r["reason"] for r in ctx["omitted"])
        assert ctx["workspace_used"] and ctx["restricted"] is private
        # When a retry supplies different instructions, include the task if it fits.
        different = build_context(c, pid, s["id"], "Try another approach", task_id=job["id"])
        assert payload in different["rendered"]
        assert different["workspace_used"] and different["restricted"] is private


def test_indirect_visibility_also_limits_tool_use_and_continuation(db, team):
    from astra.items import FILE_GRANT, source_requirements

    pid, a, _, s, _ = team
    with db.tx(write=True) as c:
        upstream = memory.remember(
            c, pid, key="source", text=secrets.token_hex(), audience=["role:" + a["role"]]
        )
        job = tasks.create_task(
            c,
            pid,
            title="Reuse private material",
            agent_id=a["id"],
            session_id=s["id"],
            parents=[upstream["id"]],
            file_scope=True,
        )
        assert job["audience"] == [FILE_GRANT]
        assert source_requirements(c, pid, [job["id"]]) == (True, True)
        assert build_context(c, pid, s["id"], job["title"], task_id=job["id"])["restricted"]
        c.execute("UPDATE agents SET role='outsider' WHERE id=?", (a["id"],))
        with pytest.raises(DomainError):
            build_context(c, pid, s["id"], "revisit task", task_id=job["id"])
