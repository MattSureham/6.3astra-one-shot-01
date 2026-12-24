"""Same-origin loopback HTTP API, SSE replay and compiled workbench."""

from __future__ import annotations

import asyncio
import fcntl
import re
import sqlite3
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from . import history, importers, memory, projects, runs, runtimes, snapshot, tasks, workspace
from . import http_models as m
from .db import Database, encode, event, get, now, require
from .engine import Engine
from .retrieval import Scope, build_context, search
from .runtimes.ollama import endpoint

DIST = Path(__file__).resolve().parents[1] / "web" / "dist"
PROJECT = "/api/projects/{pid}"


class Loopback:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        headers = dict(scope["headers"])
        host = headers.get(b"host", b"")
        bad_host = not re.fullmatch(rb"(?:127\.0\.0\.1|localhost|\[::1\])(?::[0-9]{1,5})?", host)
        origin = headers.get(b"origin")
        # A bookmark or an external link may open the static shell only. The
        # API and EventSource still require a local same-origin caller.
        landing = (
            scope["method"] == "GET"
            and scope["path"] == "/"
            and headers.get(b"sec-fetch-mode") == b"navigate"
            and headers.get(b"sec-fetch-dest") == b"document"
        )
        forbidden = (
            bad_host
            or (origin is not None and origin != b"http://" + host)
            or (not landing and headers.get(b"sec-fetch-site") in (b"cross-site", b"same-site"))
            or (scope["method"] not in ("GET", "HEAD") and headers.get(b"x-astra") != b"1")
        )
        if forbidden:
            return await JSONResponse({"detail": "仅接受本机同源工作台的请求"}, status_code=403)(
                scope, receive, send
            )
        if int(headers.get(b"content-length", b"0")) > 80 * 1024 * 1024:
            return await JSONResponse({"detail": "请求内容过大"}, status_code=413)(scope, receive, send)

        async def secure(message):
            if message["type"] == "http.response.start":
                extra = [
                    (b"x-content-type-options", b"nosniff"),
                    (b"x-frame-options", b"DENY"),
                    (b"referrer-policy", b"no-referrer"),
                    (
                        b"content-security-policy",
                        b"default-src 'self'; connect-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'",
                    ),
                ]
                if scope["path"].startswith("/api/"):
                    extra.append((b"cache-control", b"no-store"))
                message["headers"] = [*message["headers"], *extra]
            await send(message)

        return await self.app(scope, receive, secure)


def create_app(
    home: Path,
    ollama_url: str = "http://127.0.0.1:11434",
    *,
    timeout: float = 600,
    parallel: int = 4,
    dist: Path = DIST,
) -> FastAPI:
    db = Database(home)
    engine = Engine(db, endpoint(ollama_url), parallel=parallel, timeout=timeout)

    @asynccontextmanager
    async def lifespan(app):
        with (db.home / "daemon.lock").open("a+") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise RuntimeError("此数据目录已有 Astra 服务在运行，请打开已有工作台。") from exc
            with db.tx(write=True) as c:
                app.state.recovered = runs.recover(c)
            engine.closing = False
            try:
                yield
            finally:
                await engine.shutdown()

    api = FastAPI(
        title="Astra",
        version="0.1.0",
        docs_url=None,
        redoc_url=None,
        openapi_url="/api/schema",
        lifespan=lifespan,
    )
    api.state.db = db
    api.state.engine = engine
    api.add_middleware(Loopback)

    @api.exception_handler(ValueError)
    async def invalid(_, exc):
        return JSONResponse({"detail": str(exc)}, status_code=getattr(exc, "code", 400))

    @api.exception_handler(RequestValidationError)
    async def validation(_, exc):
        errors = [
            ".".join(str(k) for k in e["loc"][1:]) + " " + str(e.get("msg", "格式有误"))
            for e in exc.errors()[:6]
        ]
        return JSONResponse({"detail": "，".join(errors)}, status_code=422)

    @api.exception_handler(sqlite3.IntegrityError)
    async def conflict(_, exc):
        return JSONResponse({"detail": "记录重复或状态已变化，请刷新后重试。"}, status_code=409)

    @api.get("/api/health")
    def health():
        return {
            "ok": True,
            "version": api.version,
            "recovered": api.state.recovered,
            "parallel": parallel,
            "directory_picker": sys.platform == "darwin",
            "ui": (dist / "index.html").exists(),
        }

    @api.get("/api/runtimes")
    async def runtime_list():
        return await runtimes.discover(engine.ollama_url)

    @api.post("/api/pick-directory")
    async def pick_directory():
        require(sys.platform == "darwin", "请粘贴绝对路径")
        proc = await asyncio.create_subprocess_exec(
            "/usr/bin/osascript",
            "-e",
            'POSIX path of (choose folder with prompt "选择 Astra 的项目工作区")',
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        try:
            async with asyncio.timeout(180):
                out, _ = await proc.communicate()
        except TimeoutError:
            return {"path": ""}
        finally:
            if proc.returncode is None:
                proc.kill()
                await proc.wait()
        return {"path": out.decode().strip() if not proc.returncode else ""}

    @api.get("/api/projects")
    def projects_list():
        with db.tx() as c:
            return snapshot.list_projects(c)

    @api.post("/api/projects")
    def new_project(body: projects.ProjectInput):
        with db.tx(write=True) as c:
            return projects.create_project(c, db.home, body)

    @api.get(PROJECT + "/state")
    def get_state(pid: str, compact: bool = False):
        with db.tx(write=True) as c:
            memory.expire(c, pid)
        with db.tx() as c:
            return snapshot.state(c, pid, compact=compact)

    @api.patch(PROJECT)
    def rename_project(pid: str, body: m.RenameInput):
        with db.tx(write=True) as c:
            projects.project(c, pid, writable=True)
            c.execute("UPDATE projects SET name=? WHERE id=?", (body.name, pid))
            event(c, pid, "project.renamed", {"name": body.name})
            return projects.project(c, pid)

    @api.post(PROJECT + "/archive")
    def archive_project(pid: str, body: m.ArchiveInput):
        with db.tx(write=True) as c:
            projects.set_archived(c, pid, "projects", pid, body.archived)
            return {"ok": True}

    @api.post(PROJECT + "/{table}/{key}/archive")
    def archive_entity(pid: str, table: Literal["agents", "sessions"], key: str, body: m.ArchiveInput):
        with db.tx(write=True) as c:
            projects.set_archived(c, pid, table, key, body.archived)
            return {"ok": True}

    @api.post(PROJECT + "/agents")
    def new_agent(pid: str, body: projects.AgentInput):
        with db.tx(write=True) as c:
            return projects.save_agent(c, pid, body)

    @api.put(PROJECT + "/agents/{key}")
    def edit_agent(pid: str, key: str, body: projects.AgentInput):
        with db.tx(write=True) as c:
            return projects.save_agent(c, pid, body, key)

    @api.post(PROJECT + "/sessions")
    def new_session(pid: str, body: m.SessionInput):
        with db.tx(write=True) as c:
            return projects.create_session(c, pid, **body.model_dump())

    @api.patch(PROJECT + "/sessions/{sid}")
    def rename_session(pid: str, sid: str, body: m.RenameInput):
        with db.tx(write=True) as c:
            projects.project(c, pid, writable=True)
            session = get(c, "sessions", pid, sid)
            require(not session["imported"], "已导入会话只读")
            c.execute("UPDATE sessions SET title=?,updated_at=? WHERE id=?", (body.name, now(), sid))
            event(c, pid, "session.renamed", {"title": body.name}, sid)
            return get(c, "sessions", pid, sid)

    @api.get(PROJECT + "/sessions/{sid}")
    def messages(pid: str, sid: str, before: int | None = None, limit: int = Query(80, ge=1, le=200)):
        with db.tx() as c:
            return projects.timeline(c, pid, sid, before, limit)

    @api.post(PROJECT + "/sessions/{sid}/runs")
    async def submit(pid: str, sid: str, body: m.ChatInput):
        with db.tx(write=True) as c:
            row = runs.queue(c, pid, sid, **body.model_dump())
        engine.launch(row)
        return row

    @api.get(PROJECT + "/runs/{rid}")
    def inspect_run(pid: str, rid: str):
        with db.tx() as c:
            return runs.trace(c, pid, rid)

    @api.post(PROJECT + "/runs/{rid}/stop")
    async def stop_run(pid: str, rid: str):
        await engine.stop(pid, rid)
        return {"ok": True}

    @api.get(PROJECT + "/approvals/{key}")
    def get_approval(pid: str, key: str):
        with db.tx() as c:
            return snapshot.approval(c, pid, key)

    @api.get(PROJECT + "/approvals/{key}/check")
    def compare_approval(pid: str, key: str):
        with db.tx() as c:
            approval = snapshot.approval(c, pid, key)
            root = projects.project(c, pid)["root"]
        comparison = workspace.compare_write(root, approval["payload"])
        return {**comparison, "id": key, "state": approval["state"], "checked_at": now()}

    @api.post(PROJECT + "/approvals/{key}")
    async def answer(pid: str, key: str, body: m.DecisionInput):
        return await engine.decide(pid, key, body.approve)

    @api.get(PROJECT + "/events")
    def event_list(
        pid: str, after: int = 0, run_id: str | None = None, limit: int = Query(500, ge=1, le=2000)
    ):
        with db.tx() as c:
            return runs.events(c, pid, after=after, rid=run_id, limit=limit)

    @api.get(PROJECT + "/stream")
    async def stream(pid: str, request: Request, after: int = 0):
        with db.tx() as c:
            projects.project(c, pid)
        since = max(after, int(request.headers.get("last-event-id", "0")))

        async def generate():
            cursor = since
            idle = 0
            while not engine.closing and not await request.is_disconnected():
                with db.tx() as c:
                    batch = runs.events(c, pid, after=cursor, limit=100)
                if not batch:
                    idle += 1
                    if idle % 60 == 0:
                        yield ": heartbeat\n\n"
                    await asyncio.sleep(0.15 if engine.workers else 0.45)
                    continue
                for item in batch:
                    cursor = item["seq"]
                    yield f"id: {cursor}\ndata: {encode(item)}\n\n"

        return StreamingResponse(
            generate(), media_type="text/event-stream", headers={"X-Accel-Buffering": "no"}
        )

    @api.post(PROJECT + "/messages")
    def peer_message(pid: str, body: m.PeerInput):
        with db.tx(write=True) as c:
            return tasks.send(c, pid, **body.model_dump())

    @api.get(PROJECT + "/tasks")
    def task_list(
        pid: str,
        offset: int = Query(0, ge=0, le=2**31 - 1),
        limit: int = Query(200, ge=1, le=500),
        agent_id: str | None = None,
        hide_cancelled: bool = False,
        q: str = Query("", max_length=256),
    ):
        with db.tx() as c:
            return tasks.tasks(
                c,
                Scope(pid),
                limit=limit,
                offset=offset,
                agent_id=agent_id,
                hide_cancelled=hide_cancelled,
                query=q,
            )

    @api.get(PROJECT + "/tasks/{key}")
    def get_task(pid: str, key: str):
        with db.tx() as c:
            return tasks.task(c, pid, key)

    @api.post(PROJECT + "/tasks")
    async def new_task(pid: str, body: m.TaskInput):
        with db.tx(write=True) as c:
            work = tasks.create_task(c, pid, **body.model_dump(exclude={"start", "provider_consent"}))
            row = (
                runs.queue(
                    c,
                    pid,
                    work["session_id"],
                    "",
                    task_id=work["id"],
                    provider_consent=body.provider_consent.model_dump()
                    if body.provider_consent
                    else None,
                )
                if body.start
                else None
            )
            work = tasks.task(c, pid, work["id"])
        if row:
            engine.launch(row)
        return {**work, "run": row}

    @api.patch(PROJECT + "/tasks/{key}")
    def change_task(pid: str, key: str, body: m.TaskUpdate):
        with db.tx(write=True) as c:
            return tasks.set_task(c, pid, key, **body.model_dump())

    @api.get(PROJECT + "/memory")
    def knowledge_list(
        pid: str,
        state: str = "current",
        q: str = "",
        limit: int = Query(100, ge=1, le=500),
        offset: int = Query(0, ge=0),
    ):
        with db.tx(write=True) as c:
            memory.expire(c, pid)
        with db.tx() as c:
            return memory.list_memory(c, pid, state=state, limit=limit, offset=offset, q=q)

    @api.post(PROJECT + "/memory")
    def write_knowledge(pid: str, body: m.KnowledgeInput):
        with db.tx(write=True) as c:
            projects.project(c, pid, writable=True)
            return memory.remember(c, pid, **body.model_dump(exclude_unset=True))

    @api.get(PROJECT + "/memory/{key}")
    def read_knowledge(pid: str, key: str):
        with db.tx() as c:
            return memory.versions(c, pid, key)

    @api.post(PROJECT + "/memory/{key}/revoke")
    def revoke(pid: str, key: str, body: m.RevokeInput):
        with db.tx(write=True) as c:
            projects.project(c, pid, writable=True)
            return memory.revoke(c, pid, key, body.reason)

    @api.get(PROJECT + "/sources/{key}")
    def get_source(pid: str, key: str):
        with db.tx() as c:
            return projects.source(c, pid, key)

    @api.get(PROJECT + "/search")
    def search_history(
        pid: str,
        q: str = Query("", max_length=2000),
        agent_id: str | None = None,
        task_id: str | None = None,
        session_id: str | None = None,
        item_type: str | None = None,
        after: str | None = None,
        before: str | None = None,
        include_history: bool = False,
        offset: int = Query(0, ge=0, le=2**31 - 1),
        limit: int = Query(50, ge=1, le=200),
    ):
        with db.tx(write=True) as c:
            memory.expire(c, pid)
        with db.tx() as c:
            return search(
                c,
                Scope(pid),
                q,
                agent_id=agent_id,
                task_id=task_id,
                session_id=session_id,
                item_type=item_type,
                after=after,
                before=before,
                include_history=include_history,
                limit=limit,
                offset=offset,
                compact=True,
            )

    @api.post(PROJECT + "/preview")
    def preview(pid: str, body: m.PreviewInput):
        with db.tx(write=True) as c:
            memory.expire(c, pid)
        with db.tx() as c:
            return build_context(
                c, pid, body.session_id, body.query, task_id=body.task_id, budget=body.budget
            )

    @api.post(PROJECT + "/imports")
    def import_session(pid: str, body: m.HistoryInput):
        parsed = importers.parse_history(body.data, body.format)
        with db.tx(write=not body.preview) as c:
            return history.ingest(
                c, pid, parsed, body.filename, audience=body.audience, preview=body.preview
            )

    @api.get(PROJECT + "/files")
    def files(pid: str, path: str = "", read: bool = False, offset: int = 0):
        with db.tx() as c:
            root = projects.project(c, pid)["root"]
        if read:
            return workspace.read_file(root, path, offset=offset)
        return workspace.list_files(root, path)

    @api.post(PROJECT + "/refresh")
    def refresh_files(pid: str):
        with db.tx() as c:
            p = projects.project(c, pid, writable=True)
        info = workspace.inspect_root(p["root"])
        with db.tx(write=True) as c:
            c.execute(
                "UPDATE projects SET files=?,git=?,branch=? WHERE id=?",
                (encode(info["files"]), int(info["git"]), info["branch"], pid),
            )
            event(c, pid, "workspace.refreshed", {"id": pid})
            return projects.project(c, pid)

    if (dist / "index.html").is_file():
        api.mount("/", StaticFiles(directory=dist, html=True), name="workbench")
    return api
