"""Authorization and invalidation invariants for the broker and every generated item."""

import asyncio
import secrets
import threading
from pathlib import Path

import pytest

from astra import memory, runs, runtimes, tasks, workspace
from astra.broker import Broker
from astra.db import DomainError, encode, get
from astra.engine import Engine
from astra.projects import AgentInput, create_session, project, save_agent
from astra.retrieval import Scope, build_context, search


def test_edit_does_not_widen_or_promote_by_default(db, team):
    pid, a, _, _, _ = team
    with db.tx(write=True) as c:
        initial = memory.remember(
            c,
            pid,
            key="Plot",
            text="Plan",
            kind="inference",
            category="timeline",
            audience=["owner"],
            pinned=True,
            expires_at="2099-11-01T00:00:00Z",
        )
        token = secrets.token_hex()
        changed = memory.remember(
            c, pid, key="Plot", text=token, reason="typo", expected_id=initial["id"]
        )
        for field in ["kind", "category", "audience", "pinned", "expires_at"]:
            assert changed[field] == initial[field]
        assert not search(c, Scope(pid, a), token)
        published = memory.remember(
            c,
            pid,
            key="Plot",
            text=token,
            expected_id=changed["id"],
            reason="ready",
            audience=[],
            kind="fact",
            expires_at=None,
            pinned=False,
        )
        assert search(c, Scope(pid, a), token)[0]["id"] == published["id"]
        assert not published["pinned"] and not published["expires_at"]


@pytest.mark.parametrize("mode", ["role", "task", "both"])
def test_derived_messages_retain_each_scope(db, team, mode):
    pid, a, b, s, _ = team
    with db.tx(write=True) as c:
        secret = secrets.token_hex(6)
        markers = {"role": secrets.token_hex(6), "task": secrets.token_hex(6)}
        work = tasks.create_task(c, pid, title="private", agent_id=a["id"], session_id=s["id"])
        scopes = {"role": ["role:" + a["role"]], "task": ["task:" + work["id"]]}
        for rule, grants in scopes.items():
            if rule == mode or mode == "both":
                memory.remember(c, pid, key=rule, text=markers[rule], pinned=True, audience=grants)
        row = runs.queue(c, pid, s["id"], "explain", task_id=work["id"])
        _, _, ctx, _, _ = runs.start(c, pid, row["id"])
        for k, marker in markers.items():
            assert (marker in ctx["rendered"]) == (mode in (k, "both"))
        runs.finish(c, pid, row["id"], "completed", text=secret)
        assert search(c, Scope(pid, a, work["id"]), secret)[0]["text"] == secret
        fresh = create_session(c, pid, a["id"], "new")
        if mode != "role":
            outside = build_context(c, pid, fresh["id"], secret)["rendered"]
            assert secret not in outside and markers["task"] not in outside
        if mode != "task":
            save_agent(c, pid, AgentInput(name=a["name"], role="other"), a["id"])
            assert secret not in [
                r["text"]
                for r in build_context(c, pid, fresh["id"], secret, task_id=work["id"])["items"]
                if r["type"] == "message"
            ]
        assert not search(c, Scope(pid, b), secret)


def test_tiny_budget_private_task_in_public_session(db, team):
    pid, a, b, s, _ = team
    with db.tx(write=True) as c:
        token = secrets.token_hex()
        c.execute("UPDATE agents SET budget=256 WHERE id=?", (a["id"],))
        work = tasks.create_task(
            c, pid, title="密" * 150, text=token, private=True, agent_id=a["id"], session_id=s["id"]
        )
        row = runs.queue(c, pid, s["id"], "", task_id=work["id"])
        assert not search(c, Scope(pid, b), token)
        _, _, ctx, _, _ = runs.start(c, pid, row["id"])
        assert ctx["restricted"] and not ctx["items"]
        runs.finish(c, pid, row["id"], "completed", text="reveals " + token)
        assert not search(c, Scope(pid, b), token)


async def test_direct_reply_allowed_but_not_other_recipients(db, team):
    pid, a, b, s, _ = team
    with db.tx(write=True) as c:
        third = save_agent(c, pid, AgentInput(name="Outsider"))
        tasks.send(c, pid, b["id"], a["id"], "review please")
        row = runs.queue(c, pid, s["id"], "reply")
        run, actor, ctx, _, _ = runs.start(c, pid, row["id"])
    broker = Broker(Engine(db, "http://localhost:1"), run, actor, ctx)
    assert ctx["restricted"]
    assert (await broker.invoke({"tool": "send", "agent": b["name"], "text": "ack"}))["ok"]
    assert not (await broker.invoke({"tool": "send", "agent": third["name"], "text": "ack"}))["ok"]


async def test_blind_retry_cannot_resurrect_and_conflict_does_not_spread(db, team):
    pid, _, b, s, _ = team
    engine = Engine(db, "http://127.0.0.1:1")
    for conflict in [False, True]:
        token = secrets.token_hex()
        with db.tx(write=True) as c:
            row = runs.queue(c, pid, s["id"], "save " + token)
            run, actor, ctx, _, _ = runs.start(c, pid, row["id"])
        broker = Broker(engine, run, actor, ctx)
        response = await broker.invoke({"tool": "remember", "key": "decision", "text": token})
        with db.tx(write=True) as c:
            mid = response["result"]["id"]
            if conflict:
                assert response["result"]["status"] == "conflict"
                runs.finish(c, pid, row["id"], "completed", text=token, parents=broker.parents)
                memory.revoke(c, pid, mid, "reject")
            else:
                runs.finish(c, pid, row["id"], "failed", error="broken")
                memory.remember(
                    c, pid, key="decision", text="updated", reason="changed", expected_id=mid
                )
                with pytest.raises(DomainError):
                    runs.queue(c, pid, s["id"], "", retry_of=row["id"])
            assert not search(c, Scope(pid, b), token)


@pytest.mark.parametrize("mode", ["revoked", "disconnect", "stop"])
async def test_approval_transaction(monkeypatch, db, team, mode):
    pid, a, _, s, _ = team
    engine = Engine(db, "http://127.0.0.1:1")
    token = secrets.token_hex()
    replies = [
        encode({"tool": "remember", "key": "choice", "text": token}),
        encode({"tool": "write", "path": "plan.txt", "text": token}),
        "end",
    ]

    async def scripted(_):
        yield {"type": "delta", "text": replies.pop(0)}

    monkeypatch.setattr(runtimes, "stream", scripted)
    with db.tx(write=True) as c:
        c.execute("UPDATE agents SET access='review' WHERE id=?", (a["id"],))
        row = runs.queue(c, pid, s["id"], "save")
        file = Path(project(c, pid)["root"]) / "plan.txt"
    worker = engine.launch(row)
    async with asyncio.timeout(3):
        while not engine.gates:
            assert not worker.done()
            await asyncio.sleep(0.01)
    key = next(iter(engine.gates))
    if mode == "revoked":
        with db.tx(write=True) as c:
            mem = memory.list_memory(c, pid)[0]
            memory.revoke(c, pid, mem["id"], "new information")
        assert (await engine.decide(pid, key, True))["state"] == "conflict"
        await worker
        assert not file.exists()
        with db.tx() as c:
            assert runs.trace(c, pid, row["id"])["stale"]
    else:
        entered, release = threading.Event(), threading.Event()
        real_write = workspace.apply_write

        def delayed(*args):
            entered.set()
            assert release.wait(4)
            return real_write(*args)

        monkeypatch.setattr(workspace, "apply_write", delayed)
        call = asyncio.create_task(engine.decide(pid, key, True))
        assert await asyncio.to_thread(entered.wait, 2)
        if mode == "stop":
            stop = asyncio.create_task(engine.stop(pid, row["id"]))
            await asyncio.sleep(0.05)
            assert not stop.done()
        else:
            call.cancel()
        release.set()
        if mode == "stop":
            await stop
        await asyncio.gather(call, worker, return_exceptions=True)
        assert file.read_text() == token
        with db.tx() as c:
            assert get(c, "approvals", pid, key)["state"] == "approved"
            assert get(c, "runs", pid, row["id"])["state"] == (
                "interrupted" if mode == "stop" else "completed"
            )
    await engine.shutdown()


def test_real_directory_identity_for_application_home(db, team, monkeypatch):
    from astra.projects import ProjectInput, create_project

    pid = team[0]
    with db.tx(write=True) as c:
        root = Path(project(c, pid)["root"])
        for target in (db.home, db.home.parent, root):
            alias = target.parent / target.name.swapcase()
            if alias.exists() and alias.samefile(target):
                with pytest.raises(ValueError, match="重叠"):
                    create_project(c, db.home, ProjectInput(name="alias", root=str(alias)))
            with pytest.raises(ValueError, match="重叠"):
                create_project(c, db.home, ProjectInput(name="same", root=str(target)))
        monkeypatch.setenv("HOME", str(root))
        with pytest.raises(ValueError, match="具体项目"):
            workspace.inspect_root(str(root))


async def test_paged_file_read_cannot_replace_prior_revision(db, team):
    pid, a, _, s, _ = team
    with db.tx(write=True) as c:
        save_agent(c, pid, AgentInput(name=a["name"], access="review"), a["id"])
        root = Path(project(c, pid)["root"])
        row = runs.queue(c, pid, s["id"], "edit")
        run, agent, ctx, *_ = runs.start(c, pid, row["id"])
    broker = Broker(Engine(db, "http://127.0.0.1:1"), run, agent, ctx)
    path = root / "chapter.txt"
    path.write_text("A" * 16000)
    read = {"tool": "read", "path": path.name}
    page = (await broker.invoke(read))["result"]
    assert page["truncated"]
    path.write_text("B" + "A" * 15999)
    result = await broker.invoke({**read, "offset": page["next_offset"]})
    assert not result["ok"] and "已变化" in result["error"]
    draft = await broker.invoke({"tool": "write", "path": path.name, "text": "old"})
    assert not draft["ok"] and path.read_text().startswith("B")
    assert path.name not in broker.baselines
    assert (await broker.invoke(read))["result"]["text"].startswith("B")
