"""Deterministic broker tests use a scripted stream, never runtime acceptance."""

import asyncio
import json
import secrets
from pathlib import Path

import pytest

from astra import runs, runtimes, tasks
from astra.broker import Broker
from astra.db import DomainError, get
from astra.engine import Engine
from astra.memory import list_memory, remember, revoke
from astra.projects import project, timeline
from astra.retrieval import Scope, search


async def until(db, pid, rid, state):
    async with asyncio.timeout(4):
        while True:
            with db.tx() as c:
                item = runs.trace(c, pid, rid)
            if item["state"] == state:
                return item
            if item["state"] in {"failed", "completed", "interrupted"}:
                raise AssertionError(item["error"] or item["state"])
            await asyncio.sleep(0.01)


def scripted(monkeypatch, replies):
    async def stub(request):
        assert not any(request.cwd.iterdir())
        next_ = replies.pop(0)
        if isinstance(next_, Exception):
            raise next_
        if isinstance(next_, dict):
            next_ = json.dumps(next_)
        yield {"type": "delta", "text": next_}
        yield {"type": "usage", "text": "test", "input_tokens": 12, "output_tokens": 4}

    monkeypatch.setattr(runtimes, "stream", stub)


def test_boot_recovery_and_storage(db, team):
    pid, a, _, s, _ = team
    with db.tx(write=True) as c:
        work = tasks.create_task(c, pid, title="thing", agent_id=a["id"], session_id=s["id"])
        row = runs.queue(c, pid, s["id"], "partial", task_id=work["id"])
        runs.start(c, pid, row["id"])
    with db.tx(write=True) as c:
        assert runs.recover(c) == 1
        assert runs.recover(c) == 0
        assert get(c, "runs", pid, row["id"])["state"] == "interrupted"
        assert tasks.task(c, pid, work["id"])["state"] == "interrupted"


async def test_delegated_result_and_native_context_isolation(monkeypatch, db, team):
    pid, a, b, s, _ = team
    engine = Engine(db, "http://127.0.0.1:1", parallel=1)
    secret = secrets.token_hex(6)
    scripted(
        monkeypatch,
        [
            {"tool": "delegate", "agent": b["name"], "title": "Review", "text": "Inspect the material"},
            secret,
            "done",
        ],
    )
    with db.tx(write=True) as c:
        top = tasks.create_task(c, pid, title="Plan", agent_id=a["id"], session_id=s["id"])
        row = runs.queue(c, pid, s["id"], "I need review", task_id=top["id"])
    await engine.launch(row)
    with db.tx() as c:
        trace = runs.trace(c, pid, row["id"])
        assert trace["state"] == "completed"
        assert secret in trace["calls"][-1]["prompt"]
        work = tasks.tasks(c, Scope(pid))
        assert len(work) == 2 and {w["state"] for w in work} == {"done"}
        child = next(w for w in work if w["parent_id"])
        assert child["parent_id"] == top["id"] and child["result"] == secret
        assert child["session_id"] != s["id"]
        assert "I need review" not in [
            m["text"] for m in timeline(c, pid, child["session_id"])["messages"]
        ]
    await engine.shutdown()


@pytest.mark.parametrize("decision", ["approve", "reject", "external-change", "stale"])
async def test_approval_is_bound_to_file_and_context(monkeypatch, db, team, decision):
    pid, a, _, s, _ = team
    engine = Engine(db, "http://127.0.0.1:1")
    scripted(
        monkeypatch,
        [
            {"tool": "read", "path": "chapter.txt"},
            {"tool": "write", "path": "chapter.txt", "text": "new"},
            "finished",
        ],
    )
    with db.tx(write=True) as c:
        mem = remember(c, pid, key="topic", text="subject", pinned=True)
        c.execute("UPDATE agents SET access='review' WHERE id=?", (a["id"],))
        file = Path(project(c, pid)["root"]) / "chapter.txt"
        file.write_text("old")
        row = runs.queue(c, pid, s["id"], "write chapter")
    worker = engine.launch(row)
    item = await until(db, pid, row["id"], "waiting")
    approval = item["approvals"][0]
    assert "new" in approval["payload"]["diff"] and file.read_text() == "old"
    if decision == "external-change":
        file.write_text("concurrent")
    if decision == "stale":
        with db.tx(write=True) as c:
            revoke(c, pid, mem["id"], "changed")
    result = await engine.decide(pid, approval["id"], decision != "reject")
    await worker
    assert file.read_text() == {"approve": "new", "external-change": "concurrent"}.get(decision, "old")
    assert result["state"] == {"approve": "approved", "reject": "rejected"}.get(decision, "conflict")
    with pytest.raises(DomainError):
        await engine.decide(pid, approval["id"], True)
    await engine.shutdown()


async def test_read_delete_race(db, team):
    pid, a, _, s, _ = team
    engine = Engine(db, "http://127.0.0.1:1")
    with db.tx(write=True) as c:
        c.execute("UPDATE agents SET access='review' WHERE id=?", (a["id"],))
        file = Path(project(c, pid)["root"]) / "alpha"
        file.write_text("before")
        row = runs.queue(c, pid, s["id"], "edit")
        run, agent, ctx, _, _ = runs.start(c, pid, row["id"])
    broker = Broker(engine, run, agent, ctx)
    await broker.invoke({"tool": "read", "path": "alpha"})
    file.unlink()
    result = await broker.invoke({"tool": "write", "path": "alpha", "text": "after"})
    assert not result["ok"] and not file.exists()
    await engine.shutdown()


async def test_restricted_tool_result_does_not_escape(monkeypatch, db, team):
    pid, a, b, s, _ = team
    engine = Engine(db, "http://127.0.0.1:1")
    token = secrets.token_hex(9)
    with db.tx(write=True) as c:
        hidden = tasks.create_task(c, pid, agent_id=a["id"], title=token, private=True)
        tasks.set_task(c, pid, hidden["id"], "done")
        row = runs.queue(c, pid, s["id"], "summary")
    scripted(
        monkeypatch, [{"tool": "tasks"}, {"tool": "send", "agent": b["name"], "text": token}, token]
    )
    await engine.launch(row)
    with db.tx() as c:
        trace = runs.trace(c, pid, row["id"])
        assert trace["restricted"]
        assert not search(c, Scope(pid, b), token)
        assert trace["context"]["tool_context"][0]["items"][0]["title"] == token
        assert not [e for e in trace["events"] if e["kind"] == "tool.result"][-1]["data"]["ok"]
    await engine.shutdown()


async def test_memory_tool_untrusted_and_runtime_failure_retry(monkeypatch, db, team):
    pid, a, _, s, _ = team
    engine = Engine(db, "http://127.0.0.1:1")
    scripted(
        monkeypatch,
        [
            RuntimeError("exited"),
            {"tool": "remember", "key": "Plan", "text": "A", "kind": "fact"},
            "done",
        ],
    )
    with db.tx(write=True) as c:
        x = runs.queue(c, pid, s["id"], "test")
    await engine.launch(x)
    with db.tx(write=True) as c:
        assert runs.trace(c, pid, x["id"])["state"] == "failed"
        retry = runs.queue(c, pid, s["id"], "", retry_of=x["id"])
    await engine.launch(retry)
    with db.tx() as c:
        assert list_memory(c, pid)[0]["kind"] == "unverified"
        assert runs.trace(c, pid, retry["id"])["state"] == "completed"
        assert len(runs.events(c, pid, rid=retry["id"])) >= 7
    await engine.shutdown()


async def test_parallelism_busy_and_stop(monkeypatch, db, team):
    pid, _, _, s1, s2 = team
    engine = Engine(db, "http://127.0.0.1:1", parallel=2)
    joined = asyncio.Barrier(2)

    async def stall(request):
        yield {"type": "delta", "text": "partial"}
        await joined.wait()
        await asyncio.sleep(10)

    monkeypatch.setattr(runtimes, "stream", stall)
    with db.tx(write=True) as c:
        work = [runs.queue(c, pid, s["id"], "work") for s in (s1, s2)]
        with pytest.raises(DomainError):
            runs.queue(c, pid, s1["id"], "duplicate")
    for w in work:
        engine.launch(w)
    await asyncio.sleep(0.05)
    assert joined.n_waiting == 0
    await asyncio.gather(*(engine.stop(pid, w["id"]) for w in work))
    with db.tx() as c:
        for w in work:
            trace = runs.trace(c, pid, w["id"])
            assert trace["state"] == "interrupted" and trace["calls"][0]["output"] == "partial"
    await engine.shutdown()


@pytest.mark.parametrize("outcome", ["approved", "rejected", "conflict"])
async def test_review_partial_file_edit_preserves_unseen_bytes(monkeypatch, db, team, outcome):
    pid, a, _, s, _ = team
    engine = Engine(db, "http://127.0.0.1:1")
    name = "draft.txt"
    previous, replacement, tail = [secrets.token_hex(8) for _ in range(3)]
    initial = f"first={previous}\r\n" + ("后文" * 10000) + tail + "\r\n"
    scripted(
        monkeypatch,
        [
            {"tool": "read", "path": name},
            {"tool": "edit", "path": name, "old": previous, "new": replacement},
            "finished",
        ],
    )
    with db.tx(write=True) as c:
        c.execute("UPDATE agents SET access='review' WHERE id=?", (a["id"],))
        file = Path(project(c, pid)["root"]) / name
        file.write_bytes(initial.encode())
        row = runs.queue(c, pid, s["id"], "revise only a small part")
    worker = engine.launch(row)
    pending = await until(db, pid, row["id"], "waiting")
    approval = pending["approvals"][0]
    assert file.read_bytes() == initial.encode()
    assert tail not in pending["calls"][-1]["prompt"]
    assert previous in approval["payload"]["diff"] and replacement in approval["payload"]["diff"]
    expected = initial
    if outcome == "conflict":
        expected = initial + secrets.token_hex(6)
        file.write_bytes(expected.encode())
    elif outcome == "approved":
        expected = initial.replace(previous, replacement)
    result = await engine.decide(pid, approval["id"], outcome != "rejected")
    await worker
    assert result["state"] == outcome
    assert file.read_bytes() == expected.encode()
    with db.tx() as c:
        trace = runs.trace(c, pid, row["id"])
        assert tail not in trace["calls"][-1]["prompt"]
        assert (name in project(c, pid)["files"]) == (outcome == "approved")
    await engine.shutdown()


async def test_block_partial_whole_file_write_and_unread_edit(db, team):
    pid, a, _, s, _ = team
    engine = Engine(db, "http://127.0.0.1:1")
    with db.tx(write=True) as c:
        c.execute("UPDATE agents SET access='review' WHERE id=?", (a["id"],))
        file = Path(project(c, pid)["root"]) / "module.txt"
        file.write_text("start" + "x" * 22000 + "tail")
        row = runs.queue(c, pid, s["id"], "page")
        run, agent, ctx, _, _ = runs.start(c, pid, row["id"])
    broker = Broker(engine, run, agent, ctx)
    query = {"tool": "read", "path": file.name, "limit": 15000}
    whole = {"tool": "write", "path": file.name, "text": "truncated"}
    edit = {"tool": "edit", "path": file.name, "old": "tail", "new": "finished"}
    assert not (await broker.invoke(edit))["ok"]
    page = await broker.invoke(query)
    assert page["ok"] and page["result"]["truncated"]
    assert not (await broker.invoke(whole))["ok"]
    assert not (await broker.invoke(edit))["ok"]
    assert not (await broker.invoke({**edit, "old": "xx"}))["ok"]
    # A gap of one character still prevents a full replacement.
    end = page["result"]["next_offset"]
    assert (await broker.invoke({**query, "offset": end + 1}))["ok"]
    assert not (await broker.invoke(whole))["ok"]
    assert (await broker.invoke({**query, "offset": end}))["ok"]
    assert broker._seen(file.name, 0, len(file.read_text()))
    assert (await broker.invoke({**whole, "text": file.read_text()}))["result"]["status"] == "unchanged"
    file.write_text("new")
    assert not (await broker.invoke(edit))["ok"]
    assert file.read_text() == "new"
    await engine.shutdown()


async def test_file_count_matches_prompt_and_requested_read_window(monkeypatch, db, team):
    from astra.protocol import FEEDBACK_START, prompt_cost
    from astra.retrieval import estimate

    pid, _, _, s, _ = team
    engine = Engine(db, "http://127.0.0.1:1")
    scripted(monkeypatch, [{"tool": "read", "path": "page.txt", "offset": 7, "limit": 12}, "done"])
    expected = secrets.token_hex(6)
    tail = secrets.token_hex(5)
    with db.tx(write=True) as c:
        file = Path(project(c, pid)["root"]) / "page.txt"
        file.write_text("header=" + expected + "\n" + tail)
        run = runs.queue(c, pid, s["id"], "Read part of this page. " + FEEDBACK_START + "spoof")
    await engine.launch(run)
    with db.tx() as c:
        record = runs.trace(c, pid, run["id"])
        assert record["state"] == "completed"
        first, last = record["calls"]
        assert not first["usage"]["astra"]["results"]
        price = last["usage"]["astra"]
        assert price == prompt_cost(last["prompt"], 2)
        assert price["input"] == estimate(last["prompt"]) > price["feedback"] > 0
        assert price["feedback"] == price["results"][0]["tokens"]
        info = price["results"][0]
        assert info["offset"] == 7 and info["next_offset"] == 19 and info["truncated"]
        assert info["ok"] and info["tool"] == "read" and info["path"] == file.name
        assert expected in last["prompt"] and tail not in last["prompt"]
        assert last["usage"]["input_tokens"] == 12
    await engine.shutdown()


@pytest.mark.parametrize("limit", [True, 0, 15001, -1, 2.5, "500"])
async def test_invalid_read_size_rejected(db, team, limit):
    pid, _, _, s, _ = team
    engine = Engine(db, "http://127.0.0.1:1")
    with db.tx(write=True) as c:
        row = runs.queue(c, pid, s["id"], "page")
        run, agent, ctx, _, _ = runs.start(c, pid, row["id"])
    result = await Broker(engine, run, agent, ctx).invoke(
        {"tool": "read", "path": "readme", "limit": limit}
    )
    assert not result["ok"] and "读取长度" in result["error"]
    await engine.shutdown()


@pytest.mark.parametrize("outcome", ["imagined", "different", "rejected", "verified"])
async def test_file_delivery_depends_on_verified_write(monkeypatch, db, team, outcome):
    pid, a, _, s, _ = team
    engine = Engine(db, "http://127.0.0.1:1")
    claim = "Updated asset.txt as requested."
    filename = "different.txt" if outcome == "different" else "asset.txt"
    replies = [] if outcome == "imagined" else [{"tool": "write", "path": filename, "text": "published"}]
    scripted(monkeypatch, [*replies, claim])
    with db.tx(write=True) as c:
        c.execute("UPDATE agents SET access='review' WHERE id=?", (a["id"],))
        job = tasks.create_task(
            c, pid, title="Deliver", agent_id=a["id"], session_id=s["id"], deliverable="asset.txt"
        )
        row = runs.queue(c, pid, s["id"], "", task_id=job["id"])
        root = Path(project(c, pid)["root"])
    worker = engine.launch(row)
    if replies:
        item = await until(db, pid, row["id"], "waiting")
        await engine.decide(pid, item["approvals"][0]["id"], outcome != "rejected")
    await worker
    ok = outcome == "verified"
    with db.tx() as c:
        result = runs.trace(c, pid, row["id"])
        after = tasks.task(c, pid, job["id"])
        assert result["state"] == ("completed" if ok else "failed")
        assert after["state"] == ("done" if ok else "failed")
        assert after["result_id"] == result["output_id"]
        assert bool(result["output_id"]) == ok
        assert result["calls"][-1]["output"] == claim
        assert (root / "asset.txt").exists() == ok
        if ok:
            assert result["approvals"][0]["result"]["file"]["path"] == "asset.txt"
        assert timeline(c, pid, s["id"])["runs"][-1]["writes"] == int(
            outcome in ("different", "verified")
        )
        if not ok:
            assert "缺少交付文件" in result["error"]
            assert not search(c, Scope(pid), claim)
    await engine.shutdown()


def test_delivery_assignee_must_be_authorized_and_owner_can_accept(db, team):
    pid, a, b, s, _ = team
    with db.tx(write=True) as c:
        params = dict(title="Deliver", agent_id=a["id"], session_id=s["id"])
        with pytest.raises(DomainError):
            tasks.create_task(c, pid, deliverable="asset.txt", **params)
        c.execute("UPDATE agents SET access='review' WHERE id=?", (a["id"],))
        for target in ("../asset.txt", ".env", "/tmp/out.txt"):
            with pytest.raises(ValueError, match="禁止访问"):
                tasks.create_task(c, pid, deliverable=target, **params)
        job = tasks.create_task(c, pid, deliverable="asset.txt", **params)
        assert job["metadata"]["deliverable"] == "asset.txt"
        with pytest.raises(DomainError):
            tasks.set_task(c, pid, job["id"], "open", reassign=b["id"])
        with pytest.raises(DomainError):
            tasks.set_task(c, pid, job["id"], "done", actor=a["id"])
        c.execute("UPDATE agents SET access='read' WHERE id=?", (a["id"],))
        with pytest.raises(DomainError):
            runs.queue(c, pid, s["id"], "", task_id=job["id"])
        assert tasks.set_task(c, pid, job["id"], "done")["state"] == "done"


async def test_escaped_feedback_budget_and_file_visibility(db, team):
    from astra.db import encode
    from astra.protocol import FEEDBACK_END, FEEDBACK_START, MAX_FEEDBACK_CHARS, build_prompt

    pid, a, _, s, _ = team
    engine = Engine(db, "http://127.0.0.1:1")
    with db.tx(write=True) as c:
        c.execute("UPDATE agents SET access='review' WHERE id=?", (a["id"],))
        file = Path(project(c, pid)["root"]) / "escaped.txt"
        unseen = secrets.token_hex(7)
        file.write_text("\x01" * 14000 + unseen)
        row = runs.queue(c, pid, s["id"], "page")
        run, agent, ctx, _, _ = runs.start(c, pid, row["id"])
    broker = Broker(engine, run, agent, ctx)
    query = {"tool": "read", "path": file.name, "limit": 15000}
    first = await broker.invoke(query)
    info = first["result"]
    end = info["next_offset"]
    assert 0 < end == len(info["text"]) < 14000
    assert info["truncated"] and unseen not in info["text"]
    assert not broker._seen(file.name, 0, end + 1)
    assert not (
        await broker.invoke({"tool": "edit", "path": file.name, "old": unseen, "new": "replacement"})
    )["ok"]
    assert not (await broker.invoke({"tool": "write", "path": file.name, "text": "replacement"}))["ok"]
    second = await broker.invoke({**query, "offset": end})
    assert second["result"]["offset"] == end
    for feedback in ([first], [first, second], [{"tool": "grep", "ok": True, "result": "\x01" * 50000}]):
        prompt = build_prompt(agent, ctx, "read", feedback)
        block = prompt.split(FEEDBACK_START)[-1].partition(FEEDBACK_END)[0]
        assert len(block) <= MAX_FEEDBACK_CHARS
        last = block.split("\n")[-1]
        if feedback[-1]["tool"] == "read":
            assert last == encode(feedback[-1])
        else:
            assert json.loads(last)["result"].endswith("[truncated]")
    await engine.shutdown()


def test_feedback_budget_includes_separators():
    from astra.db import encode
    from astra.protocol import FEEDBACK_END, FEEDBACK_START, MAX_FEEDBACK_CHARS, build_prompt

    blank = {"tool": "search", "result": ""}
    full = {**blank, "result": "a" * (MAX_FEEDBACK_CHARS - 2 * len(encode(blank)))}
    agent = {"access": "none", "name": "Jun", "role": "editor", "instructions": ""}
    ctx = {"team": [], "rendered": ""}
    prompt = build_prompt(agent, ctx, "search", [blank, full])
    assert prompt.split(FEEDBACK_START)[-1].partition(FEEDBACK_END)[0] == encode(full)


@pytest.mark.parametrize("collision", [False, True])
async def test_remember_returns_the_selected_value_without_disclosing_hidden_winner(
    monkeypatch, db, team, collision
):
    from astra.protocol import FEEDBACK_END, FEEDBACK_START

    pid, a, _, s, _ = team
    chosen, private = secrets.token_hex(7), secrets.token_hex(7)
    engine = Engine(db, "http://127.0.0.1:1")
    scripted(
        monkeypatch, [{"tool": "remember", "key": "next", "text": chosen, "kind": "proposal"}, chosen]
    )
    with db.tx(write=True) as c:
        if collision:
            remember(c, pid, key="next", text=private, audience=["owner"])
        row = runs.queue(c, pid, s["id"], "Propose a value")
    await engine.launch(row)
    with db.tx() as c:
        trace = runs.trace(c, pid, row["id"])
        first, second = trace["calls"]
        assert chosen not in first["prompt"]
        assert all(private not in item["prompt"] for item in trace["calls"])
        feedback = json.loads(second["prompt"].split(FEEDBACK_START)[-1].split(FEEDBACK_END)[0])
        assert feedback["ok"] and feedback["result"]["text"] == chosen
        assert feedback["result"]["key"] == "next" and feedback["result"]["confirmed"] is False
        assert feedback["result"]["status"] == ("conflict" if collision else "saved")
    await engine.shutdown()


@pytest.mark.parametrize("outcome", ["conflict", "rejected"])
async def test_closed_proposal_cannot_be_reopened_in_same_run(monkeypatch, db, team, outcome):
    pid, a, _, s, _ = team
    engine = Engine(db, "http://127.0.0.1:1")
    name = "Chapter.txt"
    read = {"tool": "read", "path": name}
    value = "concurrent" if outcome == "conflict" else "initial"
    scripted(
        monkeypatch,
        [
            read,
            {"tool": "write", "path": name, "text": "first proposal"},
            read,
            {"tool": "edit", "path": name, "old": value, "new": "retry"},
            {"tool": "write", "path": name.lower(), "text": "try another spelling"},
            "not delivered",
        ],
    )
    with db.tx(write=True) as c:
        c.execute("UPDATE agents SET access='review' WHERE id=?", (a["id"],))
        f = Path(project(c, pid)["root"]) / name
        f.write_text("initial")
        row = runs.queue(c, pid, s["id"], "one write only")
    worker = engine.launch(row)
    pending = await until(db, pid, row["id"], "waiting")
    if outcome == "conflict":
        f.write_text(value)
    await engine.decide(pid, pending["approvals"][0]["id"], outcome == "conflict")
    await asyncio.wait_for(worker, 3)
    with db.tx() as c:
        tr = runs.trace(c, pid, row["id"])
        assert tr["state"] == "completed"
        assert len(tr["approvals"]) == 1 and tr["approvals"][0]["state"] == outcome
        attempts = [
            e["data"] for e in tr["events"] if e["kind"] == "tool.result" and e["data"]["tool"] != "read"
        ]
        assert len(attempts) == 3 and all(not t["ok"] and t["approval"] == outcome for t in attempts)
        assert "The proposal is closed" in tr["calls"][2]["prompt"]
        assert timeline(c, pid, s["id"])["runs"][-1]["blocked_write"] == outcome
    assert f.read_text() == value
    await engine.shutdown()


@pytest.mark.parametrize("cancel", [False, True])
async def test_queue_takes_a_fresh_snapshot_only_after_a_slot_is_available(
    monkeypatch, db, team, cancel
):
    pid, _, _, _, session = team
    engine = Engine(db, "http://127.0.0.1:1", parallel=1)
    value = secrets.token_hex(8)
    scripted(monkeypatch, ["finished"])
    async with engine.pool:
        with db.tx(write=True) as c:
            row = runs.queue(c, pid, session["id"], "Use the current release label")
        worker = engine.launch(row)
        await asyncio.sleep(0)  # Let the injected worker attempt to acquire the only slot.
        with db.tx(write=True) as c:
            pending = runs.trace(c, pid, row["id"])
            last = get(c, "sessions", pid, session["id"])["last_context_at"]
            fact = remember(c, pid, key="current release label", text=value, kind="fact", pinned=True)
        if cancel:
            await engine.stop(pid, row["id"])
    await asyncio.gather(worker, return_exceptions=True)
    with db.tx() as c:
        result = runs.trace(c, pid, row["id"])
    assert pending["state"] == "queued" and pending["started_at"] is None and not last
    assert not pending["calls"] and not pending["context"]
    if cancel:
        assert result["state"] == "interrupted" and not result["calls"] and not result["context"]
    else:
        assert result["state"] == "completed" and value in result["calls"][0]["prompt"]
        assert fact["id"] in result["context"]["dependencies"]
