import secrets
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from astra.db import DomainError, get
from astra.memory import expire, list_memory, memory, remember, revoke, versions
from astra.projects import ProjectInput, create_project, create_session, message, set_archived


def test_blind_writes_are_conflicts_and_duplicate_preserves_source(db, team):
    pid, a, b, first, second = team
    name = secrets.token_hex()
    with db.tx(write=True) as c:
        source = message(c, pid, first["id"], "assistant", "A test claim")
        other = message(c, pid, second["id"], "assistant", "independent observation")
        a1 = remember(c, pid, key=name, text="A", actor_id=a["id"], source_id=source["id"], kind="fact")
        assert a1["kind"] == "unverified"
        duplicate = remember(c, pid, key=name.upper(), text="A", actor_id=b["id"], source_id=other["id"])
        assert duplicate["id"] == a1["id"] and duplicate["source_count"] == 2
        proposal = remember(
            c, pid, key=name, text="B", kind="decision", actor_id=b["id"], source_id=other["id"]
        )
        assert proposal["outcome"] == "conflict" and proposal["excluded"]
        approved = remember(
            c,
            pid,
            key=name,
            text="B",
            expected_id=a1["id"],
            resolve_id=proposal["id"],
            reason="owner verified",
            kind="decision",
        )
        rows = versions(c, pid, approved["id"])
        assert [r["state"] for r in rows] == ["active", "superseded", "superseded"]
        assert {s["item_id"] for s in rows[-1]["sources"]} == {source["id"], other["id"]}
        assert rows[1]["change_reason"] == "owner verified" and rows[2]["changed_by"] == approved["id"]
        set_archived(c, pid, "sessions", first["id"], True)
        assert memory(c, pid, approved["id"])["state"] == "active"
        assert get(c, "items", pid, source["id"])["text"] == "A test claim"


def test_atomic_compare_and_swap_no_lost_changes(db, team):
    pid, *_ = team
    with db.tx(write=True) as c:
        old = remember(c, pid, key="Port", text="original")
    claims = [secrets.token_hex(5) for _ in range(12)]
    gate = Barrier(len(claims))

    def write(value):
        gate.wait(timeout=10)
        with db.tx(write=True) as c:
            return remember(c, pid, key="Port", text=value, expected_id=old["id"], reason="change")

    with ThreadPoolExecutor(max_workers=len(claims)) as pool:
        results = list(pool.map(write, claims))
    assert sum(r["outcome"] == "saved" for r in results) == 1
    with db.tx() as c:
        rows = versions(c, pid, old["id"])
        assert {r["text"] for r in rows} == set(claims + ["original"])
        assert {r["version"] for r in rows} == set(range(1, len(claims) + 2))
        assert sum(r["state"] == "conflict" for r in rows) == 11
        assert c.execute("PRAGMA integrity_check").fetchone()["integrity_check"] == "ok"
        assert not c.execute("PRAGMA foreign_key_check").fetchall()


def test_revocation_invalidates_derived_outputs(db, team):
    pid, a, _, s1, s2 = team
    with db.tx(write=True) as c:
        old = remember(c, pid, key="Notes", text="retire this")
        first = message(c, pid, s1["id"], "assistant", "retire this", parents=[old["id"]])
        next_ = message(c, pid, s2["id"], "assistant", "derived", parents=[first["id"]])
        revoke(c, pid, old["id"], "invalid")
        assert not list_memory(c, pid)
        assert get(c, "items", pid, next_["id"])["excluded"] == "stale_dependency"
        revived = remember(
            c, pid, key="Notes", text="retire this", actor_id=a["id"], source_id=first["id"]
        )
        assert revived["state"] == "conflict"


def test_expired_and_cross_project_evidence(db, team):
    pid, a, _, s, _ = team
    with db.tx(write=True) as c:
        m = remember(c, pid, key="Claim", text="test", expires_at="2100-01-01T00:00:00Z")
        c.execute("UPDATE items SET expires_at='2000-01-01T00:00:00Z' WHERE id=?", (m["id"],))
        assert expire(c, pid) == 1
        assert memory(c, pid, m["id"])["state"] == "expired"
        p2 = create_project(c, db.home, ProjectInput(name="Fixture"))["id"]
        for fn in (
            lambda: remember(c, p2, key="Title", text="Value", source_id=m["id"]),
            lambda: create_session(c, p2, a["id"]),
            lambda: remember(c, p2, key="Title", text="Value", audience=["agent:" + a["id"]]),
            lambda: message(c, p2, s["id"], "user", "message"),
        ):
            with pytest.raises(DomainError):
                fn()
        with pytest.raises(sqlite3.IntegrityError):
            c.execute("UPDATE sessions SET agent_id=?,project_id=? WHERE id=?", (a["id"], p2, s["id"]))
