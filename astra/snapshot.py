"""Read models for the owner UI. Never pass a project snapshot to a runtime."""

from __future__ import annotations

import json

from . import memory, projects, tasks
from .db import Conn, Row
from .retrieval import Scope


def list_projects(c: Conn) -> list[Row]:
    rows = c.execute(
        """SELECT p.id,p.name,p.root,p.git,p.branch,p.archived,p.created_at,p.updated_at,
        (SELECT COUNT(*) FROM agents a WHERE a.project_id=p.id AND a.archived=0) agent_count,
        (SELECT COUNT(*) FROM runs r WHERE r.project_id=p.id AND r.state IN (?,?,?,?)) running
        FROM projects p ORDER BY p.archived,p.updated_at DESC""",
        projects.BUSY,
    ).fetchall()
    return rows


def state(c: Conn, pid: str, *, compact: bool = False) -> Row:
    p = projects.project(c, pid)
    agents = c.execute(
        "SELECT * FROM agents WHERE project_id=? ORDER BY archived,created_at", (pid,)
    ).fetchall()
    sessions = c.execute(
        """SELECT s.*, r.id last_run_id,r.state,r.error,r.created_at last_run_at,
          (SELECT COUNT(*) FROM items i WHERE i.project_id=s.project_id AND i.session_id=s.id AND i.type='message') message_count
        FROM sessions s LEFT JOIN runs r ON r.id=(
          SELECT id FROM runs WHERE project_id=s.project_id AND session_id=s.id ORDER BY created_at DESC LIMIT 1)
        WHERE s.project_id=? ORDER BY s.archived,s.updated_at DESC""",
        (pid,),
    ).fetchall()
    approvals = c.execute(
        """SELECT id,run_id,agent_id,operation,created_at,state,
                json_extract(payload,'$.path') path FROM approvals
                WHERE project_id=? AND state IN ('pending','applying') ORDER BY created_at""",
        (pid,),
    ).fetchall()
    cursor = c.execute(
        "SELECT coalesce(max(seq),0) n FROM events WHERE project_id=?", (pid,)
    ).fetchone()["n"]
    counts = {
        r["state"]: r["n"]
        for r in c.execute(
            "SELECT state,count(*) n FROM knowledge WHERE project_id=? GROUP BY state", (pid,)
        )
    }
    memories = memory.list_memory(c, pid, limit=50)
    for m in memories:
        m["text"] = m["text"][:650]
    return {
        "project": p,
        "agents": agents,
        "sessions": sessions,
        "approvals": approvals,
        "cursor": cursor,
        "tasks": tasks.owner_index(c, pid) if compact else tasks.tasks(c, Scope(pid)),
        "memory": memories,
        "counts": counts,
    }


def approval(c: Conn, pid: str, key: str) -> Row:
    from .db import get

    row = get(c, "approvals", pid, key)
    row["payload"] = json.loads(row["payload"])
    row["result"] = json.loads(row["result"] or "null")
    return row
