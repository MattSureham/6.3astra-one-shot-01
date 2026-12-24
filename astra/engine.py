"""Async orchestration. SQLite is the source of truth; live tasks are disposable."""

from __future__ import annotations

import asyncio
import json
import logging
import tempfile
import time
from contextlib import aclosing
from pathlib import Path

from . import memory, runs, runtimes, workspace
from .broker import ApprovalBlocked, Broker
from .db import Database, Row, encode, event, get, insert, now, require, uid
from .projects import BUSY, project
from .protocol import MAX_CALLS, MAX_OUTPUT_CHARS, build_prompt, prompt_cost, tool_request
from .retrieval import stale_refs

log = logging.getLogger("astra.engine")


class Engine:
    def __init__(self, db: Database, ollama_url: str, *, parallel: int = 4, timeout: float = 600):
        self.db, self.ollama_url = db, ollama_url
        self.pool = asyncio.Semaphore(parallel)
        self.timeout = timeout
        self.workers: dict[str, asyncio.Task] = {}
        self.gates: dict[str, asyncio.Future] = {}
        self.commits: dict[str, asyncio.Task] = {}
        self.stopping: set[str] = set()
        self.closing = False

    def launch(self, row: Row) -> asyncio.Task:
        require(not self.closing, "服务正在关闭", 503)
        pid, rid = row["project_id"], row["id"]
        worker = asyncio.create_task(self._run(pid, rid), name=rid)
        self.workers[rid] = worker
        worker.add_done_callback(lambda _: self.workers.pop(rid, None))
        return worker

    async def stop(self, pid: str, rid: str) -> None:
        with self.db.tx() as c:
            get(c, "runs", pid, rid)
        self.stopping.add(rid)
        try:
            if rid in self.commits:
                await asyncio.shield(self.commits[rid])
            await self._stop_worker(pid, rid)
        finally:
            self.stopping.discard(rid)

    async def _stop_worker(self, pid: str, rid: str) -> None:
        with self.db.tx(write=True) as c:
            run = get(c, "runs", pid, rid)
            if run["state"] not in BUSY:
                return
            c.execute("UPDATE runs SET state='stopping' WHERE id=?", (rid,))
            event(c, pid, "run.stopping", {"id": rid}, run["session_id"], rid)
        worker = self.workers.get(rid)
        if worker and not worker.done():
            if not worker.cancelling():
                worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)
        # A just-created task might be cancelled before entering its try/finally.
        with self.db.tx(write=True) as c:
            runs.finish(c, pid, rid, "interrupted", error="已手动中断，执行记录已保存。")

    async def shutdown(self):
        self.closing = True
        await asyncio.gather(*list(self.commits.values()), return_exceptions=True)
        jobs = list(self.workers.values())
        for job in jobs:
            if not job.cancelling():
                job.cancel()
        await asyncio.gather(*jobs, return_exceptions=True)
        with self.db.tx(write=True) as c:
            runs.recover(c)

    async def _run(self, pid: str, rid: str) -> None:
        try:
            feedback = []
            for step in range(1, MAX_CALLS + 1):
                async with self.pool:
                    # A queued run has no prompt yet. Select knowledge only when
                    # inference can start, including changes made during the wait.
                    if step == 1:
                        with self.db.tx(write=True) as c:
                            run, agent, ctx, text, _ = runs.start(c, pid, rid)
                        broker = Broker(self, run, agent, ctx)
                    broker.ensure_fresh()
                    prompt = build_prompt(agent, ctx, text, feedback)
                    output = await self.invoke(run, step, prompt)
                # Plain answers may include literal JSON examples. In this mode
                # even a complete protocol-shaped response is just content.
                action = None if agent.get("tool_scope") == "answer" else tool_request(output)
                if not action:
                    with self.db.tx(write=True) as c:
                        runs.finish(c, pid, rid, "completed", text=output, parents=broker.parents)
                    return
                if step == MAX_CALLS:
                    raise RuntimeError("已达到本轮工具上限。请检查执行记录后继续。")
                feedback.append(await broker.invoke(action))
        except asyncio.CancelledError:
            if rid in self.commits:
                await asyncio.shield(self.commits[rid])
            with self.db.tx(write=True) as c:
                runs.finish(
                    c, pid, rid, "interrupted", error="已中断。保留上次请求与执行记录，可重新尝试。"
                )
            raise
        except Exception as exc:
            if isinstance(exc, (ValueError, RuntimeError)):
                error = str(exc)[:1800] or "运行失败"
            else:
                # No subprocess stderr, credentials or arbitrary prompts go to the UI.
                log.exception("Unexpected error on run %s", rid)
                error = f"内部执行错误 ({type(exc).__name__})，请检查本地服务日志。"
            with self.db.tx(write=True) as c:
                runs.finish(c, pid, rid, "failed", error=error)

    async def invoke(self, run: Row, step: int, prompt: str) -> str:
        rid, sid, pid = run["id"], run["session_id"], run["project_id"]
        call_id = uid("call")
        metrics = prompt_cost(prompt, step)
        with self.db.tx(write=True) as c:
            insert(
                c,
                "calls",
                dict(
                    id=call_id,
                    project_id=pid,
                    run_id=rid,
                    ordinal=step,
                    prompt=prompt,
                    usage=encode({"astra": metrics}),
                    created_at=now(),
                ),
            )
            event(c, pid, "call.started", {"id": call_id, "step": step}, sid, rid)
        output, pending, length = [], [], 0
        last = 0.0
        native_event = ""
        utf16_offset = 0

        def flush():
            nonlocal last, utf16_offset
            if not pending:
                return
            fragment = "".join(pending)
            with self.db.tx(write=True) as c:
                event(
                    c,
                    pid,
                    "delta",
                    {
                        "call_id": call_id,
                        "text": fragment,
                        "native_event": native_event,
                        "offset": utf16_offset,
                    },
                    sid,
                    rid,
                )
                c.execute("UPDATE calls SET output=output||? WHERE id=?", (fragment, call_id))
            utf16_offset += len(fragment.encode("utf-16-le")) // 2
            pending.clear()
            last = time.monotonic()

        # A CLI never runs in the project, in a sibling's HOME, or in the DB directory.
        with tempfile.TemporaryDirectory(prefix="astra-turn-") as scratch:
            request = runtimes.RuntimeRequest(
                runtime=run["runtime"],
                provider=run["provider"],
                model=run["model"],
                prompt=prompt,
                cwd=Path(scratch),
                timeout=self.timeout,
                ollama_url=self.ollama_url,
            )
            try:
                async with aclosing(runtimes.stream(request)) as stream:
                    async for part in stream:
                        kind = part["type"]
                        if kind == "delta":
                            length += len(part["text"])
                            if length > MAX_OUTPUT_CHARS:
                                raise RuntimeError("单次输出超过上限，已停止。")
                            output.append(part["text"])
                            pending.append(part["text"])
                            native_event = part.get("native_event", "")
                            if time.monotonic() - last > 0.075 or len(pending) > 128:
                                flush()
                            continue
                        flush()
                        with self.db.tx(write=True) as c:
                            event(c, pid, kind, {"call_id": call_id, **part}, sid, rid)
                            if kind == "usage":
                                c.execute(
                                    "UPDATE calls SET usage=? WHERE id=?",
                                    (encode({**part, "astra": metrics}), call_id),
                                )
            finally:
                flush()
                with self.db.tx(write=True) as c:
                    c.execute("UPDATE calls SET ended_at=? WHERE id=?", (now(), call_id))
        return "".join(output).strip()

    async def approval(self, run: Row, draft: Row) -> Row:
        pid, sid, rid = run["project_id"], run["session_id"], run["id"]
        key = uid("apr")
        gate = asyncio.get_running_loop().create_future()
        self.gates[key] = gate
        try:
            with self.db.tx(write=True) as c:
                require(get(c, "runs", pid, rid)["state"] == "running", "执行已停止", 409)
                insert(
                    c,
                    "approvals",
                    dict(
                        id=key,
                        project_id=pid,
                        run_id=rid,
                        agent_id=run["agent_id"],
                        operation="write",
                        payload=encode(draft),
                        state="pending",
                        created_at=now(),
                    ),
                )
                c.execute("UPDATE runs SET state='waiting' WHERE id=?", (rid,))
                if run["task_id"]:
                    c.execute(
                        "UPDATE tasks SET state='waiting',updated_at=? WHERE id=?",
                        (now(), run["task_id"]),
                    )
                event(
                    c,
                    pid,
                    "approval.pending",
                    {"id": key, "operation": "write", "path": draft["path"]},
                    sid,
                    rid,
                )
            result = await gate
            if not result["ok"]:
                if result["state"] in ("conflict", "rejected"):
                    raise ApprovalBlocked(result["state"], draft["path"], result["error"])
                raise ValueError(result["error"])
            return result["file"]
        finally:
            self.gates.pop(key, None)

    async def decide(self, pid: str, key: str, approve: bool) -> Row:
        with self.db.tx(write=True) as c:
            item = get(c, "approvals", pid, key)
            run = get(c, "runs", pid, item["run_id"])
            gate = self.gates.get(key)
            require(
                item["state"] == "pending" and run["state"] == "waiting" and gate and not gate.done(),
                "此审批已处理或执行已停止",
                409,
            )
            rid = run["id"]
            require(
                not self.closing and rid not in self.stopping and rid not in self.commits,
                "执行已停止或正在提交",
                409,
            )
            c.execute("UPDATE approvals SET state='applying' WHERE id=?", (key,))
        # Once the owner authorizes a change it has a point of no cancellation.
        # Disconnecting the browser cannot abandon the in-flight file operation.
        job = asyncio.create_task(self._commit(pid, key, rid, approve, gate))
        self.commits[rid] = job
        return await asyncio.shield(job)

    async def _commit(self, pid: str, key: str, rid: str, approve: bool, gate: asyncio.Future) -> Row:
        try:
            response = await asyncio.to_thread(self._apply, pid, key, approve)
        except Exception:
            log.exception("Uncertain file outcome on run %s", rid)
            response = {
                "id": key,
                "state": "uncertain",
                "ok": False,
                "error": "审批发生异常，请核对实际文件。",
            }
            with self.db.tx(write=True) as c:
                c.execute(
                    "UPDATE approvals SET state='uncertain',resolved_at=? WHERE id=?", (now(), key)
                )
                runs.finish(c, pid, rid, "failed", error=response["error"])
        finally:
            self.commits.pop(rid, None)
        if not gate.done() and not self.closing and rid not in self.stopping:
            if response["state"] == "uncertain":
                gate.set_exception(RuntimeError(response["error"]))
            else:
                gate.set_result(response)
        return response

    def _apply(self, pid: str, key: str, approve: bool) -> Row:
        # Serialize knowledge changes with the final permission check and local
        # file installation. The durable 'applying' marker survives abrupt death.
        with self.db.tx(write=True) as c:
            item = get(c, "approvals", pid, key)
            run = get(c, "runs", pid, item["run_id"])
            require(item["state"] == "applying" and run["state"] == "waiting", "审批状态已变化", 409)
            draft = json.loads(item["payload"])
            current = project(c, pid, writable=True)
            root = current["root"]
            memory.expire(c, pid)
            changed = stale_refs(c, pid, runs.dependencies(json.loads(run["context"])))
            state, result = "rejected", {"ok": False, "error": "用户拒绝写入。不要重新提交同一修改。"}
            if approve and changed:
                state, result = "conflict", {"ok": False, "error": "引用的知识已失效，本次未写入。"}
            elif approve:
                try:
                    file = workspace.apply_write(
                        root, draft["path"], draft["text"], draft["base_sha256"]
                    )
                    state, result = "approved", {"ok": True, "file": file}
                    # Make new files visible to subsequent agents immediately.
                    # Keep the critical section free of directory enumeration.
                    first, slash, _ = draft["path"].partition("/")
                    entry = first + slash
                    index = [entry, *(p for p in current["files"] if p != entry)][:80]
                    c.execute(
                        "UPDATE projects SET files=?,updated_at=? WHERE id=?",
                        (encode(index), now(), pid),
                    )
                except (OSError, ValueError) as exc:
                    state = "conflict" if isinstance(exc, workspace.WorkspaceConflict) else "failed"
                    result = {"ok": False, "error": str(exc)}
            c.execute(
                "UPDATE approvals SET state=?,result=?,resolved_at=? WHERE id=?",
                (state, encode(result), now(), key),
            )
            c.execute("UPDATE runs SET state='running' WHERE id=?", (run["id"],))
            if run["task_id"]:
                c.execute(
                    "UPDATE tasks SET state='running',updated_at=? WHERE id=?", (now(), run["task_id"])
                )
            event(c, pid, "approval." + state, {"id": key, **result}, run["session_id"], run["id"])
        return {"id": key, "state": state, **result}
