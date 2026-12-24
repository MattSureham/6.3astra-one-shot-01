import secrets

import pytest

from astra.db import DomainError
from astra.memory import remember
from astra.projects import create_session, timeline
from astra.retrieval import Scope, build_context, search
from astra.tasks import create_task, send, set_task, task, tasks


def test_task_scope_respects_assignment(db, team):
    pid, a, b, s1, s2 = team
    with db.tx(write=True) as c:
        top = create_task(c, pid, title="第一章", agent_id=a["id"], session_id=s1["id"])
        child = create_task(
            c,
            pid,
            title="角色登场",
            agent_id=b["id"],
            requester_id=a["id"],
            requester_session_id=s1["id"],
            parent_id=top["id"],
        )
        hidden = secrets.token_hex()
        remember(c, pid, key="身份", text=hidden, audience=["task:" + child["id"]], pinned=True)
        assert (
            hidden in build_context(c, pid, child["session_id"], "身份", task_id=child["id"])["rendered"]
        )
        assert hidden not in build_context(c, pid, s2["id"], "身份")["rendered"]
        assert hidden not in build_context(c, pid, s1["id"], "身份", task_id=top["id"])["rendered"]
        with pytest.raises(DomainError):
            build_context(c, pid, s1["id"], "身份", task_id=child["id"])
        with pytest.raises(DomainError):
            create_task(
                c,
                pid,
                title="无权委派",
                agent_id=a["id"],
                requester_id=b["id"],
                requester_session_id=s2["id"],
            )
        assert len(tasks(c, Scope(pid, a))) == 2
        set_task(c, pid, child["id"], "done", actor=b["id"])
        assert task(c, pid, child["id"])["state"] == "done"


def test_peer_inbox_and_private_session(db, team):
    pid, a, b, s1, s2 = team
    with db.tx(write=True) as c:
        private = create_session(c, pid, b["id"], "Private", True)
        token = secrets.token_hex()
        event = send(c, pid, a["id"], b["id"], token)
        assert event["session_id"] != private["id"]
        assert timeline(c, pid, s2["id"])["messages"][-1]["text"] == token
        assert search(c, Scope(pid, a), token)
        assert search(c, Scope(pid, b), token)
