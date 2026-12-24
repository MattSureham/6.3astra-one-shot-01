"""Transactional lifecycle. A crash preserves evidence and never replays an action."""

from __future__ import annotations

import json

from .db import Conn, Row, encode, event, get, insert, now, require, uid
from .items import FILE_GRANT, derived_from_request, link, needs_identity, require_file_access
from .memory import expire
from .permissions import SCOPES, ToolScope, fixed_scope
from .projects import BUSY, message, project
from .retrieval import Scope, build_context, can_access, stale_refs
from .tasks import finish_task, task


def queue(
    c: Conn,
    pid: str,
    sid: str,
    text: str,
    *,
    task_id: str | None = None,
    retry_of: str | None = None,
    tool_scope: ToolScope | None = None,
    provider_consent: Row | None = None,
) -> Row:
    project(c, pid, writable=True)
    expire(c, pid)
    session = get(c, "sessions", pid, sid)
    require(not session["imported"], "导入会话只读，请使用新会话", 409)
    agent = get(c, "agents", pid, session["agent_id"])
    require(not session["archived"] and not agent["archived"], "请先恢复会话和 Agent", 409)
    require(
        not c.execute(
            "SELECT id FROM runs WHERE session_id=? AND state IN (?,?,?,?)", (sid, *BUSY)
        ).fetchone(),
        "会话正在执行，请先中断或新建另一条会话",
        409,
    )
    # Compare under the same write lock as queueing. A stale browser, task launch
    # or retry cannot silently switch an intended local call to a paid provider.
    if agent["provider"] == "configured":
        expected = {
            "agent_id": agent["id"],
            "runtime": agent["runtime"],
            "model": agent["model"],
            "updated_at": agent["updated_at"],
        }
        require(provider_consent == expected, "请核对最新 Agent 配置并确认本次调用的 CLI 提供方。", 409)
    else:
        require(provider_consent is None, "运行时已变更，请核对最新 Agent 配置。", 409)
    private = bool(session["private"])
    provenance = []
    if retry_of:
        old = get(c, "runs", pid, retry_of)
        require(
            old["session_id"] == sid and old["state"] in {"interrupted", "failed"},
            "只能重试本会话已中断或失败的执行",
            409,
        )
        task_id = old["task_id"]
        tool_scope = fixed_scope(tool_scope, json.loads(old["config"]).get("tool_scope", "all"))
        private = private or bool(old["restricted"])
        if not text:
            original = get(c, "items", pid, old["input_id"])
            require(
                can_access(c, Scope(pid, agent, task_id), [original["id"]])
                and not stale_refs(c, pid, dependencies(json.loads(old["context"]))),
                "原请求已转为知识、引用已失效或权限已变化。请核对历史后输入新的请求。",
                409,
            )
            text = original["text"]
            provenance.append(original["id"])
    if task_id:
        work = task(c, pid, task_id)
        tool_scope = fixed_scope(tool_scope, work["metadata"].get("tool_scope", "all"))
        require(work["session_id"] == sid and work["agent_id"] == agent["id"], "任务与会话不匹配")
        require(work["state"] in {"open", "failed", "interrupted"}, "任务正在执行或已结束", 409)
        require(not work["excluded"], "原任务依赖已失效，请根据最新信息创建后续任务", 409)
        require(can_access(c, Scope(pid, agent, task_id), [task_id]), "当前身份不能读取此任务", 403)
        if deliverable := work["metadata"].get("deliverable"):
            require(agent["access"] == "review", "交付文件需要允许提议编辑的负责人", 403)
            agent["deliverable"] = deliverable
        private = private or needs_identity(work["audience"])
        provenance.append(task_id)
        if not text:
            text = (
                work["title"] if work["text"] == work["title"] else work["title"] + "\n" + work["text"]
            )
        c.execute("UPDATE tasks SET state='queued',updated_at=? WHERE id=?", (now(), task_id))
    require(tool_scope is None or tool_scope in SCOPES, "工具范围无效")
    agent["tool_scope"] = tool_scope or "all"
    require(
        isinstance(text, str) and 0 < len(text.strip()) <= 32000 and "\x00" not in text,
        "请求需为 1–32000 个有效字符",
    )
    if session["title"] == "新会话" and not private:
        c.execute("UPDATE sessions SET title=? WHERE id=?", (text.strip().splitlines()[0][:60], sid))
    rid = uid("run")
    # The user can see their own input immediately. Other agents must wait until
    # new context and all tools have contributed their visibility constraints.
    incoming = message(
        c,
        pid,
        sid,
        "user",
        text,
        run=rid,
        task=task_id,
        excluded="in_progress",
        parents=provenance,
        audience=["agent:" + agent["id"]] if private else [],
    )
    row = dict(
        id=rid,
        project_id=pid,
        session_id=sid,
        agent_id=agent["id"],
        task_id=task_id,
        input_id=incoming["id"],
        retry_of=retry_of,
        restricted=int(private),
        state="queued",
        runtime=agent["runtime"],
        provider=agent["provider"],
        model=agent["model"],
        config=encode(agent),
        created_at=now(),
    )
    insert(c, "runs", row)
    if provider_consent:
        event(c, pid, "provider.confirmed", provider_consent, sid, rid)
    event(c, pid, "run.queued", {"id": rid, "agent_id": agent["id"]}, sid, rid)
    return {k: v for k, v in row.items() if k != "config"}


def start(c: Conn, pid: str, rid: str) -> tuple[Row, Row, Row, str, list[Row]]:
    run = get(c, "runs", pid, rid)
    require(run["state"] == "queued", "该执行已停止", 409)
    sid = run["session_id"]
    agent = json.loads(run["config"])
    expire(c, pid)
    text = get(c, "items", pid, run["input_id"])["text"]
    ctx = build_context(c, pid, sid, text, task_id=run["task_id"], exclude_id=run["input_id"])
    ctx["tool_context"] = []
    ctx["private_input"] = bool(run["restricted"])
    ctx["restricted"] = ctx["restricted"] or ctx["private_input"]
    initial = [item["id"] for item in ctx["items"] if item["type"] != "workspace"]
    if run["task_id"] and run["task_id"] not in initial:
        initial.append(run["task_id"])
    ctx["dependencies"] = initial
    ctx["conflicts"] = []
    link(c, pid, initial, run["input_id"])
    ctx["team"] = team = c.execute(
        """SELECT id,name,role,orchestrator FROM agents
          WHERE project_id=? AND archived=0 AND id<>? ORDER BY name LIMIT 60""",
        (pid, agent["id"]),
    ).fetchall()
    run["restricted"] = int(ctx["restricted"])
    run["state"] = "running"
    c.execute("UPDATE sessions SET last_context_at=? WHERE id=?", (ctx["as_of"], sid))
    c.execute(
        "UPDATE runs SET state='running',started_at=?,restricted=?,context=? WHERE id=?",
        (now(), run["restricted"], encode(ctx), rid),
    )
    if run["task_id"]:
        c.execute("UPDATE tasks SET state='running',updated_at=? WHERE id=?", (now(), run["task_id"]))
    if run["restricted"]:
        restrict_run(c, run)
    if ctx.get("workspace_used"):
        mark_workspace(c, run)
    event(c, pid, "run.running", {"id": rid, "used": ctx["used"], "budget": ctx["budget"]}, sid, rid)
    return run, agent, ctx, text, team


def mark_workspace(c: Conn, run: Row) -> None:
    require_file_access(c, run["input_id"])
    c.execute(
        "UPDATE items SET audience=? WHERE id=? AND audience='[]'",
        (encode([FILE_GRANT]), run["input_id"]),
    )


def response_grants(run: Row, ctx: Row) -> list[str]:
    if run["restricted"]:
        return ["agent:" + run["agent_id"]]
    return [FILE_GRANT] if ctx.get("workspace_used") else []


def restrict_run(c: Conn, run: Row) -> None:
    run["restricted"] = 1
    c.execute("UPDATE runs SET restricted=1 WHERE id=?", (run["id"],))
    c.execute(
        """UPDATE items SET audience=? WHERE project_id=? AND run_id=? AND type='message'""",
        (encode(["agent:" + run["agent_id"]]), run["project_id"], run["id"]),
    )


def dependencies(ctx: Row) -> list[str]:
    if "dependencies" in ctx:
        return ctx["dependencies"]
    # Compatibility with runs created before explicit tool provenance.
    return [i["id"] for i in ctx.get("items", []) if i["type"] != "workspace"] + [
        i["id"] for tool in ctx.get("tool_context", []) for i in tool.get("items", [])
    ]


def finish(
    c: Conn,
    pid: str,
    rid: str,
    state: str,
    *,
    text: str = "",
    error: str = "",
    parents: list[str] | None = None,
) -> None:
    run = get(c, "runs", pid, rid)
    if run["state"] not in BUSY:
        return
    expire(c, pid)
    sid, at = run["session_id"], now()
    output = None
    ctx = json.loads(run["context"])
    parents = list(dict.fromkeys([*(parents or []), *dependencies(ctx)]))
    conflicts = ctx.get("conflicts", [])
    if state == "completed":
        require(text.strip(), "没有可用的正文")
        stale = stale_refs(c, pid, parents or [])
        target = json.loads(run["config"]).get("deliverable")
        if stale:
            state, error = "interrupted", "执行期间引用的知识已失效。请使用更新后的上下文重试。"
        elif (
            target
            and not c.execute(
                """SELECT 1 FROM approvals WHERE project_id=? AND run_id=? AND state='approved'
               AND operation='write' AND json_extract(payload,'$.path')=?
               AND json_extract(result,'$.ok')=1 AND json_extract(result,'$.file.sha256') IS NOT NULL""",
                (pid, rid, target),
            ).fetchone()
        ):
            # A model's assertion is not an installation receipt. Retain its
            # output for inspection without publishing it as a completed task.
            state = "failed"
            error = (
                f"缺少交付文件 {target} 的本轮获批写入记录。请检查执行记录与实际文件后重试或手动验收。"
            )
        else:
            audience = response_grants(run, ctx)
            output = message(
                c,
                pid,
                sid,
                "assistant",
                text,
                task=run["task_id"],
                run=rid,
                audience=audience,
                parents=[*parents, *conflicts],
                excluded="conflict" if conflicts else "",
            )["id"]
            derived_from_request(c, run, output)
            # Correcting a source also retires the paired prompt, which can contain
            # a partial answer or an obsolete value.
            link(c, pid, parents or [], run["input_id"])
    if stale_refs(c, pid, parents):
        release = "stale_dependency"
    else:
        release = "conflict" if conflicts else ""
    c.execute(
        "UPDATE items SET excluded=? WHERE id=? AND excluded='in_progress'", (release, run["input_id"])
    )
    c.execute(
        "UPDATE runs SET state=?,error=?,output_id=?,ended_at=? WHERE id=?",
        (state, error, output, at, rid),
    )
    c.execute("UPDATE calls SET ended_at=? WHERE run_id=? AND ended_at IS NULL", (at, rid))
    c.execute(
        """UPDATE approvals SET state='cancelled',resolved_at=? WHERE run_id=? AND state='pending'""",
        (at, rid),
    )
    c.execute(
        """UPDATE approvals SET state='uncertain',resolved_at=? WHERE run_id=? AND state='applying'""",
        (at, rid),
    )
    if run["task_id"]:
        finish_task(c, run, "done" if state == "completed" else state, output)
    event(c, pid, "run." + state, {"id": rid, "error": error, "output_id": output}, sid, rid)


def recover(c: Conn) -> int:
    rows = c.execute("SELECT id,project_id FROM runs WHERE state IN (?,?,?,?)", BUSY).fetchall()
    for row in rows:
        finish(
            c,
            row["project_id"],
            row["id"],
            "interrupted",
            error="服务在执行期间退出。已保留现场，请检查后重试。",
        )
    return len(rows)


def events(c: Conn, pid: str, *, after: int = 0, rid: str | None = None, limit: int = 500) -> list[Row]:
    cond, args = ["project_id=?", "seq>?"], [pid, after]
    if rid:
        cond.append("run_id=?")
        args.append(rid)
    rows = c.execute(
        "SELECT * FROM events WHERE " + " AND ".join(cond) + " ORDER BY seq LIMIT ?", (*args, limit)
    ).fetchall()
    for r in rows:
        r["data"] = json.loads(r["data"])
    return rows


def trace(c: Conn, pid: str, rid: str) -> Row:
    r = get(c, "runs", pid, rid)
    r["context"] = json.loads(r["context"])
    r["config"] = json.loads(r["config"])
    ids = dependencies(r["context"])
    r["stale"] = stale_refs(c, pid, ids)
    r["calls"] = c.execute(
        "SELECT * FROM calls WHERE project_id=? AND run_id=? ORDER BY ordinal", (pid, rid)
    ).fetchall()
    for call in r["calls"]:
        call["usage"] = json.loads(call["usage"])
    # Deltas are already materialized in calls.output. Raw ordered deltas are
    # separately available from the resumable events endpoint.
    actions = c.execute(
        "SELECT * FROM events WHERE project_id=? AND run_id=? AND kind<>'delta' ORDER BY seq", (pid, rid)
    ).fetchall()
    for e in actions:
        e["data"] = json.loads(e["data"])
    r["events"] = actions
    r["approvals"] = c.execute(
        "SELECT * FROM approvals WHERE project_id=? AND run_id=?", (pid, rid)
    ).fetchall()
    for approval in r["approvals"]:
        approval["payload"] = json.loads(approval["payload"])
        approval["result"] = json.loads(approval["result"] or "null")
    return r
