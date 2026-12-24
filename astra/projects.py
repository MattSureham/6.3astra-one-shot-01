"""Configuration, sessions and user-visible project state."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from . import workspace
from .db import Conn, DomainError, Row, encode, event, get, insert, now, one, require, uid
from .items import add_item, decode_item
from .memory import remember
from .runtimes.base import valid_model

BUSY = ("queued", "running", "waiting", "stopping")


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class ProjectInput(Input):
    name: str = Field(min_length=1, max_length=96)
    root: str = Field(default="", max_length=4096)
    description: str = Field(default="", max_length=4000)


class AgentInput(Input):
    name: str = Field(min_length=1, max_length=48)
    role: str = Field(default="协作者", min_length=1, max_length=80)
    instructions: str = Field(default="", max_length=12000)
    runtime: Literal["ollama", "codex", "claude", "opencode", "dsh"] = "ollama"
    provider: Literal["local", "configured"] = "local"
    model: str = Field(default="qwen3.5:2b", max_length=160)
    access: Literal["none", "read", "review"] = "read"
    budget: int = Field(default=3200, ge=256, le=32768)
    orchestrator: bool = False

    @model_validator(mode="after")
    def check_model(self):
        if self.provider == "local":
            if not self.model or "cloud" in self.model.lower():
                raise ValueError("本地推理需要已安装的非云端模型")
        elif self.runtime in ("ollama", "dsh"):
            raise ValueError("此运行时仅支持本地模型")
        if not valid_model(self.model):
            raise ValueError("模型名称包含无效字符")
        return self


def project(c: Conn, pid: str, *, writable: bool = False) -> Row:
    row = one(c, "SELECT * FROM projects WHERE id=?", (pid,), "项目不存在")
    if writable:
        require(not row["archived"], "请先恢复已归档的项目", 409)
    row["files"] = json.loads(row["files"])
    return row


def _overlap(root: Path, home: Path) -> bool:
    """Compare inode identities, including APFS case and Unicode aliases."""
    try:
        a, b = root.stat(), home.stat()
        return (
            os.path.samestat(a, b)
            or any(os.path.samestat(p.stat(), b) for p in root.parents)
            or any(os.path.samestat(p.stat(), a) for p in home.parents)
        )
    except OSError as exc:
        raise ValueError("项目目录不存在或不可访问") from exc


def create_project(c: Conn, home: Path, values: ProjectInput) -> Row:
    pid, at = uid("prj"), now()
    if values.root:
        root = Path(values.root).expanduser()
        require(root.is_absolute(), "请选择工作区的绝对路径")
        root = root.resolve()
        require(
            not _overlap(root, home),
            "工作区与应用数据目录不能重叠",
        )
    else:
        root = home / "workspaces" / pid
        root.mkdir(mode=0o700, parents=True)
    info = workspace.inspect_root(str(root))
    insert(
        c,
        "projects",
        dict(
            id=pid,
            name=values.name,
            description=values.description,
            root=info["path"],
            git=int(info["git"]),
            branch=info["branch"],
            files=encode(info["files"]),
            created_at=at,
            updated_at=at,
        ),
    )
    if values.description:
        remember(
            c,
            pid,
            key="项目目标",
            text=values.description,
            category="goal",
            kind="instruction",
            reason="创建项目时设定",
            pinned=True,
        )
    event(c, pid, "project.created", {"id": pid})
    return project(c, pid)


def set_archived(c: Conn, pid: str, table: str, key: str, archived: bool) -> None:
    project(c, pid, writable=table != "projects")
    if table == "projects":
        cond, args = "project_id=?", (pid,)
        require(key == pid, "项目不匹配")
    else:
        require(table in {"agents", "sessions"}, "未知对象")
        get(c, table, pid, key)
        column = "agent_id" if table == "agents" else "session_id"
        cond, args = f"project_id=? AND {column}=?", (pid, key)
    if archived:
        active = c.execute(
            f"SELECT 1 FROM runs WHERE {cond} AND state IN (?,?,?,?)", (*args, *BUSY)
        ).fetchone()
        require(not active, "请先中断正在执行的任务", 409)
    c.execute(f"UPDATE {table} SET archived=?,updated_at=? WHERE id=?", (int(archived), now(), key))
    event(c, pid, "archive", {"object": table, "id": key, "archived": archived})


def save_agent(c: Conn, pid: str, values: AgentInput, key: str | None = None) -> Row:
    project(c, pid, writable=True)
    at = now()
    other = c.execute(
        "SELECT id FROM agents WHERE project_id=? AND name=? COLLATE NOCASE", (pid, values.name)
    ).fetchone()
    require(not other or other["id"] == key, "此项目已有同名 Agent", 409)
    fields = values.model_dump()
    if key:
        get(c, "agents", pid, key)
        require(
            not c.execute(
                "SELECT 1 FROM runs WHERE agent_id=? AND state IN (?,?,?,?)", (key, *BUSY)
            ).fetchone(),
            "请等待此 Agent 运行结束后再修改配置",
            409,
        )
        c.execute(
            "UPDATE agents SET "
            + ", ".join(f"{field}=?" for field in fields)
            + ", updated_at=? WHERE id=?",
            (*fields.values(), at, key),
        )
    else:
        key = uid("agt")
        insert(c, "agents", dict(id=key, project_id=pid, created_at=at, updated_at=at, **fields))
    event(c, pid, "agent.saved", {"id": key})
    return get(c, "agents", pid, key)


def create_session(
    c: Conn,
    pid: str,
    agent_id: str | None,
    title: str = "",
    private: bool = False,
    *,
    imported: bool = False,
) -> Row:
    project(c, pid, writable=True)
    if not imported:
        require(agent_id, "请选择 Agent")
        agent = get(c, "agents", pid, agent_id)
        require(not agent["archived"], "此 Agent 已归档", 409)
    at = now()
    row = dict(
        id=uid("ses"),
        project_id=pid,
        agent_id=agent_id,
        title=title.strip()[:160] or "新会话",
        private=int(private),
        created_at=at,
        updated_at=at,
        imported=int(imported),
    )
    insert(c, "sessions", row)
    event(c, pid, "session.created", {"id": row["id"]}, row["id"])
    return get(c, "sessions", pid, row["id"])


def message(
    c: Conn,
    pid: str,
    sid: str,
    role: str,
    text: str,
    *,
    task: str | None = None,
    run: str | None = None,
    audience: list[str] | None = None,
    parents: list[str] | None = None,
    agent: str | None = None,
    metadata: Row | None = None,
    excluded: str = "",
) -> Row:
    session = get(c, "sessions", pid, sid)
    require(not session["imported"], "导入的历史会话只读")
    if session["private"]:
        audience = ["agent:" + session["agent_id"]]
    row = add_item(
        c,
        pid,
        "message",
        session["title"],
        text,
        role=role,
        agent=agent or session["agent_id"],
        session=sid,
        run=run,
        task=task,
        parents=parents,
        audience=audience,
        excluded=excluded,
        metadata=metadata,
    )
    c.execute("UPDATE sessions SET updated_at=? WHERE id=?", (row["created_at"], sid))
    event(c, pid, "message", {"id": row["id"], "role": role}, sid, run)
    return row


def timeline(c: Conn, pid: str, sid: str, before: int | None = None, limit: int = 80) -> Row:
    session = get(c, "sessions", pid, sid)
    rows = c.execute(
        """SELECT i.*,a.name agent_name FROM items i LEFT JOIN agents a ON a.id=i.agent_id
         WHERE i.project_id=? AND i.session_id=? AND i.type='message' AND i.seq<?
         ORDER BY i.seq DESC LIMIT ?""",
        (pid, sid, before or 2**62, limit + 1),
    ).fetchall()
    messages = [decode_item(r) for r in reversed(rows[:limit])]
    run_ids = list({m["run_id"] for m in messages if m["run_id"]})
    runs = []
    if run_ids:
        marks = ",".join("?" for _ in run_ids)
        runs = c.execute(
            f"""SELECT id,agent_id,session_id,task_id,runtime,provider,model,state,error,
          input_id,output_id,created_at,ended_at,restricted,json_extract(context,'$.used') used,
          json_extract(context,'$.budget') budget,
          CASE WHEN json_extract(config,'$.access')='review' THEN
            (SELECT count(*) FROM approvals ap WHERE ap.run_id=runs.id AND ap.state='approved')
          END AS writes,
          (SELECT state FROM approvals ap WHERE ap.run_id=runs.id AND state IN ('conflict','rejected','failed')
           ORDER BY resolved_at DESC LIMIT 1) blocked_write,
          EXISTS(SELECT 1 FROM approvals ap WHERE ap.run_id=runs.id AND ap.state='uncertain') uncertain
          FROM runs WHERE project_id=? AND id IN ({marks})
          ORDER BY created_at""",
            (pid, *run_ids),
        ).fetchall()
    return {"session": session, "messages": messages, "has_more": len(rows) > limit, "runs": runs}


def source(c: Conn, pid: str, item_id: str) -> Row:
    item = decode_item(get(c, "items", pid, item_id))
    raw = c.execute(
        """SELECT r.external_id,r.line,r.raw,f.filename,f.format,f.identity FROM imported_records r
        JOIN imports f ON f.id=r.import_id WHERE f.project_id=? AND r.item_id=?""",
        (pid, item_id),
    ).fetchone()
    if raw:
        raw["raw"] = json.loads(raw["raw"])
    session = get(c, "sessions", pid, item["session_id"]) if item["session_id"] else None
    refs = c.execute(
        """SELECT i.id,i.type,i.title,i.role,i.excluded FROM items i JOIN dependencies d ON d.parent_id=i.id
          WHERE i.project_id=? AND d.child_id=?""",
        (pid, item_id),
    ).fetchall()
    return {"item": item, "origin": raw, "session": session, "parents": refs}


def latest_session(c: Conn, pid: str, agent_id: str, *, project_only: bool = False) -> Row:
    who = get(c, "agents", pid, agent_id)
    if who["archived"]:
        raise DomainError("目标 Agent 已归档", 409)
    clause = "AND private=0" if project_only else ""
    session = c.execute(
        f"""SELECT * FROM sessions WHERE project_id=? AND agent_id=? AND archived=0
        {clause} ORDER BY updated_at DESC LIMIT 1""",
        (pid, agent_id),
    ).fetchone()
    return session or create_session(c, pid, agent_id, "团队消息")
