"""Tools are validated here, independently of the CLI that proposed them."""

from __future__ import annotations

import asyncio
import json
from typing import TYPE_CHECKING

from . import memory, runs, tasks, workspace
from .db import Conn, Row, encode, event, get, require
from .items import (
    derived_from_request,
    digest,
    link,
    normalize,
    require_file_access,
    source_requirements,
)
from .permissions import allowed
from .projects import message, project
from .protocol import MAX_TOOL_CHARS, read_window
from .retrieval import Scope, agent_hits, budget_rows, can_access, estimate, stale_refs

if TYPE_CHECKING:
    from .engine import Engine


def string(data: Row, name: str, *, default: str | None = None, limit: int = 20000) -> str:
    result = data.get(name, default)
    require(
        isinstance(result, str) and len(result) <= limit and "\x00" not in result,
        f"工具参数 {name} 无效",
    )
    return result


class ApprovalBlocked(ValueError):
    def __init__(self, state: str, path: str, error: str):
        super().__init__(error)
        self.state, self.path = state, path


class Broker:
    def __init__(self, engine: Engine, run: Row, agent: Row, ctx: Row):
        self.engine = engine
        self.db = engine.db
        self.run, self.agent, self.ctx = run, agent, ctx
        self.pid, self.rid, self.sid = run["project_id"], run["id"], run["session_id"]
        self.scope = Scope(self.pid, agent, run["task_id"])
        self.parents = ctx["dependencies"]
        self.baselines: dict[str, str] = {}
        self.windows: dict[str, list[tuple[int, int]]] = {}
        self.file_ends: dict[str, int] = {}
        self.actions: set[str] = set()
        self.blocked_files: dict[str, ApprovalBlocked] = {}

    def ensure_fresh(self) -> None:
        with self.db.tx(write=True) as c:
            self._current(c)

    def _current(self, c: Conn) -> None:
        """Check freshness under the transaction that commits each tool action."""
        memory.expire(c, self.pid)
        require(
            not stale_refs(c, self.pid, self.parents),
            "执行中引用的证据已失效，请使用最新上下文重试。",
            409,
        )

    async def invoke(self, data: Row) -> Row:
        self.ensure_fresh()
        tool = string(data, "tool", limit=60)
        with self.db.tx(write=True) as c:
            event(c, self.pid, "tool.request", data, self.sid, self.rid)
        try:
            reply = await self._execute(tool, data)
            result = {"tool": tool, "ok": True, "result": reply}
        except ApprovalBlocked as exc:
            self.blocked_files[normalize(exc.path)] = exc
            result = {
                "tool": tool,
                "ok": False,
                "approval": exc.state,
                "path": exc.path,
                "error": str(exc)[:500],
            }
        except (ValueError, TypeError, KeyError) as exc:
            result = {"tool": tool, "ok": False, "error": str(exc)[:500]}
        with self.db.tx(write=True) as c:
            event(c, self.pid, "tool.result", result, self.sid, self.rid)
        return result

    async def _execute(self, tool: str, data: Row):
        require(allowed(self.agent.get("tool_scope", "all"), tool), "本次执行不允许此工具", 403)
        if self.ctx.get("conflicts"):
            require(
                tool in {"search", "list", "tasks", "grep", "read"},
                "待核实的冲突不得触发进一步写入或委派",
                409,
            )
        if tool in {"read", "grep", "list", "write", "edit"}:
            result = await self._file(tool, data)
            if not self.ctx.get("workspace_used"):
                with self.db.tx(write=True) as c:
                    self._current(c)
                    self.ctx["workspace_used"] = True
                    runs.mark_workspace(c, self.run)
                    self._persist(c)
            return result
        if tool == "search":
            return self._search(string(data, "query", limit=1000))
        if tool == "tasks":
            with self.db.tx(write=True) as c:
                self._current(c)
                items, result = [], []
                budget = min(self.agent["budget"], 1600)
                for row in tasks.tasks(c, self.scope, limit=24):
                    value = {k: row[k] for k in ("id", "agent_name", "title", "state", "parent_id")}
                    cost = estimate(encode(value)) + 1
                    if sum(t["tokens"] for t in items) + cost > budget:
                        break
                    items.append(
                        {
                            **value,
                            "text": row["title"],
                            "tokens": cost,
                            "type": "task",
                            "audience": row["audience"],
                            "reasons": ["主动查询任务"],
                        }
                    )
                    result.append(value)
                self._record(c, "任务列表", items, budget)
                return result
        signature = json.dumps(data, sort_keys=True)
        if tool == "remember":
            signature = "remember:" + normalize(string(data, "key", limit=160))
        require(signature not in self.actions, "重复操作已阻止。请根据已完成的工具结果直接答复。")
        self.actions.add(signature)
        if tool == "remember":
            return self._remember(data)
        if tool in {"create_task", "delegate"}:
            return await self._create(data, tool == "delegate")
        if tool == "set_task":
            with self.db.tx(write=True) as c:
                self._current(c)
                r = tasks.set_task(
                    c,
                    self.pid,
                    string(data, "id", limit=80),
                    string(data, "state", limit=20),
                    actor=self.agent["id"],
                )
                return {"id": r["id"], "state": r["state"]}
        if tool == "send":
            with self.db.tx(write=True) as c:
                self._current(c)
                target = tasks.resolve_agent(c, self.pid, string(data, "agent", limit=80))
                require(
                    not self.ctx.get("private_input")
                    and not self.ctx.get("conflicts")
                    and (not self.ctx.get("workspace_used") or target["access"] != "none")
                    and can_access(c, Scope(self.pid, target), self.parents),
                    "目标成员无权读取本轮的全部来源，不能转发",
                    403,
                )
                item = tasks.send(
                    c,
                    self.pid,
                    self.agent["id"],
                    target["id"],
                    string(data, "text"),
                    parents=self.parents,
                    task_id=self.run["task_id"],
                )
                derived_from_request(c, self.run, item["id"])
                return {"message_id": item["id"], "to": target["name"]}
        raise ValueError("不支持该工具，请检查名称")

    def _search(self, query: str) -> Row:
        require(query.strip(), "请提供检索关键词")
        with self.db.tx(write=True) as c:
            self._current(c)
            budget = min(1600, self.agent["budget"])
            for aliases in (True, False):
                rows, terms, required = agent_hits(
                    c, self.scope, query, exclude_id=self.run["input_id"], limit=20, aliases=aliases
                )
                items, _, content = budget_rows(
                    rows, budget, terms, self.sid, self.ctx["since"], max_items=8
                )
                if not required - {r["id"] for r in items}:
                    break
            self._record(c, query, items, budget)
            return {"evidence": content, "count": len(items)}

    def _record(self, c: Conn, query: str, items: list[Row], budget: int):
        workspace_used, restricted = source_requirements(c, self.pid, [r["id"] for r in items])
        if workspace_used:
            self.ctx["workspace_used"] = True
            runs.mark_workspace(c, self.run)
        if restricted:
            self.ctx["restricted"] = True
            runs.restrict_run(c, self.run)
        self.parents.extend(r["id"] for r in items if r["id"] not in self.parents)
        snapshot = {
            "query": query,
            "items": items,
            "budget": budget,
            "used": sum(i["tokens"] for i in items),
        }
        self.ctx["tool_context"].append(snapshot)
        self._persist(c)

    def _persist(self, c: Conn) -> None:
        link(c, self.pid, self.parents, self.run["input_id"])
        c.execute("UPDATE runs SET context=? WHERE id=?", (encode(self.ctx), self.rid))

    def _remember(self, data: Row) -> Row:
        with self.db.tx(write=True) as c:
            self._current(c)
            audience = runs.response_grants(self.run, self.ctx)
            source = message(
                c,
                self.pid,
                self.sid,
                "tool",
                encode(data),
                run=self.rid,
                task=self.run["task_id"],
                audience=audience,
                metadata={"tool": "remember"},
                parents=self.parents,
            )
            derived_from_request(c, self.run, source["id"])
            kind = string(data, "kind", default="unverified", limit=32)
            category = string(data, "category", default="note", limit=32)
            r = memory.remember(
                c,
                self.pid,
                key=string(data, "key", limit=160),
                text=string(data, "text"),
                category=category if category in memory.CATEGORIES else "note",
                kind=kind if kind in memory.KINDS else "unverified",
                reason=string(data, "reason", default="Agent 提交，等待用户核实", limit=4000),
                actor_id=self.agent["id"],
                source_id=source["id"],
                dependencies=self.parents,
            )
            if self.ctx.get("workspace_used") and r["outcome"] != "duplicate":
                require_file_access(c, r["id"])
            if r["state"] == "active":
                if r["id"] not in self.parents:
                    self.parents.append(r["id"])
            else:
                self.ctx["conflicts"].append(r["id"])
            self._persist(c)
            # The next CLI invocation starts fresh. It cannot infer what the
            # previous invocation chose from a record ID. Echo only its own
            # submission, never an existing winner or a different author's data.
            return {
                "id": r["id"],
                "status": r["outcome"],
                "kind": r["kind"],
                "confirmed": False,
                "key": data["key"].strip(),
                "text": data["text"].strip(),
            }

    async def _create(self, data: Row, delegate: bool) -> Row:
        with self.db.tx(write=True) as c:
            self._current(c)
            target = self.agent
            if delegate:
                require(self.agent["orchestrator"], "需要编排权限", 403)
                require(not self.ctx["restricted"], "此轮包含受限上下文，不能自动委派", 403)
                target = tasks.resolve_agent(c, self.pid, string(data, "agent", limit=80))
                require(target["id"] != self.agent["id"], "请将任务委派给另一位 Agent")
                require(
                    (not self.ctx.get("workspace_used") or target["access"] != "none")
                    and can_access(c, Scope(self.pid, target), self.parents),
                    "目标成员无权读取本轮来源，不能委派",
                    403,
                )
                require(
                    target["provider"] == "local",
                    "自动委派仅限本地模型。请用户直接运行使用外部服务的任务。",
                )
            work = tasks.create_task(
                c,
                self.pid,
                title=string(data, "title", limit=160),
                text=string(data, "text", default=""),
                agent_id=target["id"],
                parent_id=self.run["task_id"],
                requester_id=self.agent["id"],
                requester_session_id=self.sid,
                private=self.ctx["restricted"],
                file_scope=self.ctx.get("workspace_used", False),
                deliverable=string(data, "deliverable", default="", limit=4096),
                parents=self.parents,
            )
            derived_from_request(c, self.run, work["id"])
            if not delegate:
                return {"task_id": work["id"], "state": "open"}
            child = runs.queue(c, self.pid, work["session_id"], "", task_id=work["id"])
            event(
                c,
                self.pid,
                "delegated",
                {"task_id": work["id"], "run_id": child["id"], "agent": target["name"]},
                self.sid,
                self.rid,
            )
        # No inference slot or database lock is held while a child works.
        await self.engine.launch(child)
        with self.db.tx(write=True) as c:
            self._current(c)
            work = tasks.task(c, self.pid, work["id"])
            if work["result_id"]:
                output = get(c, "items", self.pid, work["result_id"])
                if not can_access(c, self.scope, [output["id"]]):
                    return {
                        "task_id": work["id"],
                        "state": work["state"],
                        "result": "结果受限，待用户查看",
                    }
                workspace_used, restricted = source_requirements(c, self.pid, [output["id"]])
                if workspace_used:
                    self.ctx["workspace_used"] = True
                    runs.mark_workspace(c, self.run)
                if restricted:
                    self.ctx["restricted"] = True
                    runs.restrict_run(c, self.run)
                self.parents.append(output["id"])
                self._persist(c)
                return {
                    "task_id": work["id"],
                    "state": work["state"],
                    "result": output["text"][:MAX_TOOL_CHARS],
                }
            return {"task_id": work["id"], "state": work["state"]}

    def _seen(self, path: str, start: int, end: int) -> bool:
        """Only count character ranges actually returned through read to this run."""
        for left, right in sorted(self.windows.get(path, [])):
            if left > start:
                break
            start = max(start, right)
            if start >= end:
                return True
        return False

    def _forget_file(self, path: str) -> None:
        self.baselines.pop(path, None)
        self.windows.pop(path, None)
        self.file_ends.pop(path, None)

    async def _file(self, tool: str, data: Row) -> Row | list:
        require(self.agent["access"] != "none", "此 Agent 未获工作区访问权限", 403)
        with self.db.tx() as c:
            root = project(c, self.pid)["root"]
        path = string(data, "path", default="", limit=4096)
        if tool == "list":
            return (await asyncio.to_thread(workspace.list_files, root, path))[:100]
        if tool == "grep":
            return await asyncio.to_thread(
                workspace.search_files, root, string(data, "query", limit=256), path, 25
            )
        if tool == "read":
            offset = data.get("offset", 0)
            require(type(offset) is int, "文件偏移量必须为整数")
            limit = data.get("limit", 4096)
            require(
                type(limit) is int and 1 <= limit <= MAX_TOOL_CHARS,
                f"读取长度需在 1–{MAX_TOOL_CHARS} 个字符之间",
            )
            info = await asyncio.to_thread(workspace.read_file, root, path, offset=offset)
            if path in self.baselines and self.baselines[path] != info["sha256"]:
                self._forget_file(path)
                if offset:
                    raise ValueError("分页读取时文件已变化，请从 offset=0 重新读取再处理冲突")
            self.baselines[path] = info["sha256"]
            info["offset"] = offset
            if len(info["text"]) > limit:
                info.update(
                    text=info["text"][:limit],
                    next_offset=offset + limit,
                    truncated=True,
                )
            info = read_window(info)
            self.windows.setdefault(path, []).append((offset, info["next_offset"]))
            if not info["truncated"]:
                self.file_ends[path] = info["next_offset"]
            return info
        require(self.agent["access"] == "review", "此 Agent 只有读取权限", 403)
        if blocked := self.blocked_files.get(normalize(path)):
            raise ApprovalBlocked(
                blocked.state, blocked.path, "这份提案已结束。如需重新编辑，请等待用户发起新一轮请求。"
            )
        if tool == "edit":
            require(path in self.baselines, "请先 read 读取要修改的片段")
            draft = await asyncio.to_thread(
                workspace.draft_edit,
                root,
                path,
                string(data, "old"),
                string(data, "new", limit=150000),
                self.baselines[path],
            )
            require(
                self._seen(path, draft["edit_start"], draft["edit_end"]),
                "edit 原文位于尚未读取的区间，请先使用 read 获取该段",
            )
        else:
            draft = await asyncio.to_thread(
                workspace.draft_write, root, path, string(data, "text", limit=180000)
            )
            if draft["base_sha256"]:
                require(path in self.baselines, "请先 read 读取已有文件，再申请替换")
                require(
                    path in self.file_ends and self._seen(path, 0, self.file_ends[path]),
                    "整文件替换前请先 read 所有页面。局部改动可使用 edit 仅替换已读片段。",
                )
        if path in self.baselines:
            require(
                self.baselines[path] == draft["base_sha256"], "读取后文件已变化，请重新读取并处理冲突"
            )
        if not draft["diff"]:
            return {"path": path, "status": "unchanged"}
        draft["restricted"] = self.ctx["restricted"]
        signature = "revision:" + digest(encode([path, draft["base_sha256"], draft["text"]]))
        require(signature not in self.actions, "本轮已处理了相同的文件提案，请勿重复提交")
        self.actions.add(signature)
        result = await self.engine.approval(self.run, draft)
        if result.get("sha256"):
            self._forget_file(path)
        return result
