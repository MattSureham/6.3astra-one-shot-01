"""Durable work tree, assignment, mailbox delivery and explicit completion."""

from __future__ import annotations

from .db import Conn, Row, encode, event, get, insert, now, one, require, uid
from .items import FILE_GRANT, add_item, decode_item, needs_identity, require_file_access
from .permissions import SCOPES, ToolScope, allowed
from .projects import BUSY, create_session, latest_session, message, project
from .retrieval import Scope, can_access
from .workspace import check_file_path

TASK_SQL = """
SELECT i.*, t.parent_id,t.requester_id,t.requester_session_id,t.state,t.result_id,t.updated_at,
       a.name agent_name, b.name requester_name, substr(r.text,1,1500) result,
       r.excluded result_excluded
  FROM tasks t JOIN items i ON t.id=i.id LEFT JOIN agents a ON i.agent_id=a.id
  LEFT JOIN agents b ON t.requester_id=b.id LEFT JOIN items r ON t.result_id=r.id
"""


def task(c: Conn, pid: str, key: str) -> Row:
    return decode_item(one(c, TASK_SQL + " WHERE i.project_id=? AND i.id=?", (pid, key)))


def owner_index(c: Conn, pid: str) -> list[Row]:
    """Small owner-only rows for the complete task tree, selectors and counts."""
    return c.execute(
        """SELECT i.id, i.title, i.agent_id, i.session_id, a.name agent_name, t.parent_id, t.state,
           COALESCE(json_extract(i.metadata,'$.tool_scope'),'all') tool_scope
           FROM tasks t JOIN items i ON i.id=t.id JOIN agents a ON a.id=i.agent_id
           WHERE t.project_id=? ORDER BY t.updated_at DESC, i.seq DESC""",
        (pid,),
    ).fetchall()


def tasks(
    c: Conn,
    scope: Scope,
    *,
    limit: int = 250,
    offset: int = 0,
    agent_id: str | None = None,
    hide_cancelled: bool = False,
    query: str = "",
) -> list[Row]:
    cond, args = scope.visibility() if not scope.actor else scope.sql()
    if agent_id:
        cond.append("i.agent_id=?")
        args.append(agent_id)
    if hide_cancelled:
        cond.append("t.state <> 'cancelled'")
    if query.strip():
        cond.append("(instr(lower(i.title),lower(?)) OR instr(lower(i.text),lower(?)))")
        args.extend([query.strip()] * 2)
    result = [
        decode_item(r)
        for r in c.execute(
            TASK_SQL
            + " WHERE "
            + " AND ".join(cond)
            + " ORDER BY t.updated_at DESC, i.seq DESC LIMIT ? OFFSET ?",
            (*args, limit, offset),
        )
    ]
    if scope.actor:
        # Result text may carry a stricter audience than its original task.
        for row in result:
            row.pop("result", None)
    return result


def resolve_agent(c: Conn, pid: str, name: str) -> Row:
    require(name, "请指定目标 Agent")
    return one(
        c,
        "SELECT * FROM agents WHERE project_id=? AND (name=? COLLATE NOCASE OR id=?) AND archived=0",
        (pid, name, name),
        "目标 Agent 不存在或已归档",
    )


def create_task(
    c: Conn,
    pid: str,
    *,
    title: str,
    text: str = "",
    agent_id: str,
    parent_id: str | None = None,
    session_id: str | None = None,
    requester_id: str | None = None,
    requester_session_id: str | None = None,
    private: bool = False,
    file_scope: bool = False,
    deliverable: str = "",
    tool_scope: ToolScope = "all",
    parents: list[str] | None = None,
) -> Row:
    project(c, pid, writable=True)
    require(isinstance(title, str) and 0 < len(title.strip()) <= 160, "请提供简短的任务标题")
    require(isinstance(text, str) and len(text) <= 20000, "任务详情过长")
    who = get(c, "agents", pid, agent_id)
    require(not who["archived"], "不能向已归档的 Agent 分配任务")
    require(tool_scope in SCOPES, "工具范围无效")
    metadata = {} if tool_scope == "all" else {"tool_scope": tool_scope}
    if deliverable:
        require(allowed(tool_scope, "write"), "指定交付文件需要允许提出文件修改")
        metadata["deliverable"] = deliverable
        check_file_path(deliverable)
        require(who["access"] == "review", "指定交付文件需要允许该 Agent 提议编辑", 403)
        file_scope = True
    if requester_id:
        requester = get(c, "agents", pid, requester_id)
        require(
            requester["orchestrator"] or requester_id == agent_id, "委派给其他 Agent 需要编排权限", 403
        )
        require(
            get(c, "sessions", pid, requester_session_id)["agent_id"] == requester_id, "委派来源不符"
        )
    if parent_id:
        parent = task(c, pid, parent_id)
        require(not requester_id or parent["agent_id"] == requester_id, "只能分解自己负责的任务")
        private = private or needs_identity(parent["audience"])
        file_scope = file_scope or FILE_GRANT in parent["audience"]
        depth = 1
        while parent["parent_id"]:
            parent = task(c, pid, parent["parent_id"])
            depth += 1
            require(depth <= 4, "最多支持四层子任务")
        count = c.execute(
            """WITH RECURSIVE family(id) AS (SELECT ? UNION
             SELECT tasks.id FROM tasks JOIN family f ON f.id=tasks.parent_id)
             SELECT count(*) n FROM family""",
            (parent["id"],),
        ).fetchone()["n"]
        require(count < 25, "一个任务树最多包含 25 项任务")
    require(not file_scope or who["access"] != "none", "该任务需要工作区读取权限", 403)
    if session_id:
        session = get(c, "sessions", pid, session_id)
        require(session["agent_id"] == agent_id and not session["archived"], "请选择负责人的活动会话")
        private = private or bool(session["private"])
    else:
        session = create_session(c, pid, agent_id, title, private)
    key = uid("tsk")
    item = add_item(
        c,
        pid,
        "task",
        title.strip(),
        text.strip() or title.strip(),
        task=key,
        agent=agent_id,
        session=session["id"],
        audience=["agent:" + agent_id] if private else ([FILE_GRANT] if file_scope else []),
        item_id=key,
        parents=parents,
        metadata=metadata,
    )
    if file_scope:
        require_file_access(c, key)
    insert(
        c,
        "tasks",
        dict(
            id=key,
            project_id=pid,
            parent_id=parent_id,
            requester_id=requester_id,
            requester_session_id=requester_session_id,
            state="open",
            updated_at=item["created_at"],
        ),
    )
    event(c, pid, "task.created", {"id": key, "agent_id": agent_id}, session["id"])
    return task(c, pid, key)


def set_task(
    c: Conn, pid: str, key: str, state: str, *, actor: str | None = None, reassign: str | None = None
) -> Row:
    project(c, pid, writable=True)
    previous = task(c, pid, key)
    require(state in {"open", "done", "cancelled"}, "未知任务状态")
    deliverable = previous["metadata"].get("deliverable")
    require(
        actor is None or actor in (previous["agent_id"], previous["requester_id"]),
        "无权限变更该任务",
        403,
    )
    if deliverable and actor and state == "done":
        require(previous["state"] == "done", "指定文件的任务需要通过真实写入或由用户手动验收", 403)
    require(
        not c.execute(
            "SELECT id FROM runs WHERE project_id=? AND task_id=? AND state IN (?,?,?,?)",
            (pid, key, *BUSY),
        ).fetchone(),
        "需要先停止当前执行",
        409,
    )
    if reassign:
        require(not actor, "只有用户可以更换负责人", 403)
        new = get(c, "agents", pid, reassign)
        require(not new["archived"], "Agent 已经归档")
        if deliverable:
            require(new["access"] == "review", "交付文件需要允许提议编辑的负责人", 403)
        if new["access"] == "none":
            require(
                not c.execute(
                    "SELECT 1 FROM inherited_rules WHERE item_id=? AND labels=?",
                    (key, encode([FILE_GRANT])),
                ).fetchone(),
                "此任务需要工作区读取权限",
                403,
            )
        audience = (
            ["agent:" + reassign] if needs_identity(previous["audience"]) else previous["audience"]
        )
        sid = create_session(c, pid, reassign, previous["title"], needs_identity(audience))["id"]
        c.execute(
            "UPDATE items SET agent_id=?,session_id=?,audience=? WHERE project_id=? AND id=?",
            (reassign, sid, encode(audience), pid, key),
        )
        state = "open"
    c.execute("UPDATE tasks SET state=?,updated_at=? WHERE id=?", (state, now(), key))
    if state != "done":
        c.execute("UPDATE tasks SET result_id=NULL WHERE id=?", (key,))
    event(c, pid, "task.changed", {"id": key, "state": state, "actor": actor or "user"})
    return task(c, pid, key)


def send(
    c: Conn,
    pid: str,
    sender: str,
    recipient: str,
    text: str,
    *,
    parents: list[str] | None = None,
    task_id: str | None = None,
) -> Row:
    project(c, pid, writable=True)
    require(isinstance(text, str) and 0 < len(text.strip()) <= 20000, "请输入有效消息")
    who = get(c, "agents", pid, sender)
    require(sender != recipient and not who["archived"], "请选择其他 Agent")
    to = latest_session(c, pid, recipient, project_only=True)
    return message(
        c,
        pid,
        to["id"],
        "agent",
        text,
        agent=sender,
        task=task_id,
        parents=parents,
        audience=["agent:" + sender, "agent:" + recipient],
        metadata={"from": who["name"], "to": recipient},
    )


def finish_task(c: Conn, run: Row, state: str, result_id: str | None) -> None:
    pid, key = run["project_id"], run["task_id"]
    record = task(c, pid, key)
    c.execute(
        "UPDATE tasks SET state=?,result_id=?,updated_at=? WHERE id=?", (state, result_id, now(), key)
    )
    event(c, pid, "task.changed", {"id": key, "state": state}, run["session_id"], run["id"])
    if record["requester_session_id"]:
        result = get(c, "items", pid, result_id) if result_id else None
        requester = get(c, "agents", pid, record["requester_id"])
        if result and not can_access(c, Scope(pid, requester, record["parent_id"]), [result_id]):
            body = "结果受可见范围保护，仅项目所有者可以批准共享。"
        else:
            body = result["text"] if result else state
        message(
            c,
            pid,
            record["requester_session_id"],
            "result",
            body,
            task=key,
            agent=run["agent_id"],
            audience=["agent:" + record["requester_id"]],
            parents=[result_id] if result_id else [],
            metadata={"state": state, "title": record["title"]},
        )
