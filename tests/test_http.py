import asyncio
import json
import secrets

import httpx
import pytest

from astra.app import create_app


@pytest.fixture
async def client(tmp_path):
    app = create_app(tmp_path / "app", ollama_url="http://127.0.0.1:1")
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://127.0.0.1:5200",
            headers={"X-Astra": "1"},
        ) as http,
    ):
        yield http


async def test_host_and_request_origin_limits(client):
    assert (await client.get("/api/health")).status_code == 200
    for headers in [
        {"Host": "unrelated.test"},
        {"Origin": "http://127.0.0.1:3030"},
        {"Sec-Fetch-Site": "cross-site"},
    ]:
        assert (await client.get("/api/projects", headers=headers)).status_code == 403
    assert (
        await client.post("/api/projects", json={"name": "Schema"}, headers={"X-Astra": ""})
    ).status_code == 403
    assert (await client.post("/api/projects", json={"name": ""})).status_code == 422
    assert (await client.get("/api/projects")).json() == []


async def test_external_navigation_can_only_open_static_landing_page(tmp_path):
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text("site")
    app = create_app(tmp_path / "home", dist=dist)
    headers = {
        "Sec-Fetch-Site": "cross-site",
        "Sec-Fetch-Mode": "navigate",
        "Sec-Fetch-Dest": "document",
    }
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:4783", headers=headers
    ) as c:
        assert (await c.get("/?project=example&session=demo")).text == "site"
        assert (await c.get("/", headers={"Sec-Fetch-Dest": "iframe"})).status_code == 403
        assert (await c.get("/api/projects")).status_code == 403
        assert (await c.post("/api/projects", headers={"X-Astra": "1"})).status_code == 403


async def test_crud_archive_visibility_isolation_and_search(client):
    p = (await client.post("/api/projects", json={"name": "A"})).json()
    p2 = (await client.post("/api/projects", json={"name": "A"})).json()
    root = "/api/projects/" + p["id"]
    other = "/api/projects/" + p2["id"]
    a = (
        await client.post(root + "/agents", json={"name": "Forge", "role": "writer", "access": "none"})
    ).json()
    assert (await client.post(root + "/agents", json={"name": "Forge"})).status_code == 409
    assert (await client.post(other + "/sessions", json={"agent_id": a["id"]})).status_code == 404
    s = (await client.post(root + "/sessions", json={"agent_id": a["id"]})).json()
    token = secrets.token_hex()
    m = (
        await client.post(
            root + "/memory", json={"key": "history", "text": token, "audience": ["role:architect"]}
        )
    ).json()
    assert (await client.get(root + "/search", params={"q": token})).json()[0]["id"] == m["id"]
    assert (await client.get(other + "/search", params={"q": token})).json() == []
    assert (await client.get(other + "/sources/" + m["id"])).status_code == 404
    assert not (
        await client.post(root + "/preview", json={"session_id": s["id"], "query": token})
    ).json()["items"]
    assert (
        await client.post(root + "/sessions/" + s["id"] + "/archive", json={"archived": True})
    ).is_success
    assert (
        await client.post(root + "/sessions/" + s["id"] + "/runs", json={"text": "blocked"})
    ).status_code == 409
    assert (await client.get(root + "/state")).json()["sessions"][0]["archived"]
    assert (
        await client.post(root + "/memory/" + m["id"] + "/revoke", json={"reason": "changed"})
    ).is_success
    assert not (await client.get(root + "/memory")).json()
    assert (await client.get(root + "/memory/" + m["id"])).json()[0]["change_reason"] == "changed"
    assert (await client.post(root + "/archive", json={"archived": True})).is_success
    assert (
        await client.post(root + "/memory", json={"key": "edit", "text": "blocked"})
    ).status_code == 409


async def test_import_and_unavailable_local_provider(client):
    pid = (await client.post("/api/projects", json={"name": "Pilot"})).json()["id"]
    root = "/api/projects/" + pid
    a = (await client.post(root + "/agents", json={"name": "Reader"})).json()
    data = {"filename": "chat.json", "data": json.dumps([{"role": "user", "text": "Project source"}])}
    preview = (await client.post(root + "/imports", json=data)).json()
    assert preview["count"] == 1 and not preview["session_id"]
    result = (await client.post(root + "/imports", json={**data, "preview": False})).json()
    assert (await client.get(root + "/sessions/" + result["session_id"])).json()["messages"][0][
        "text"
    ] == "Project source"
    work = (
        await client.post(root + "/tasks", json={"title": "Build", "agent_id": a["id"], "start": True})
    ).json()
    rid = work["run"]["id"]
    async with asyncio.timeout(5):
        while True:
            run = (await client.get(root + "/runs/" + rid)).json()
            if run["state"] == "failed":
                break
            await asyncio.sleep(0.02)
    assert "Ollama" in run["error"] and len(run["calls"]) == 1
    assert (await client.get(root + "/tasks")).json()[0]["state"] == "failed"
    events = (await client.get(root + "/events", params={"run_id": rid})).json()
    assert [e["seq"] for e in events] == sorted({e["seq"] for e in events})


async def test_no_silent_provider_change_on_send_task_or_retry(client):
    pid = (await client.post("/api/projects", json={"name": "Consent"})).json()["id"]
    root = "/api/projects/" + pid
    cfg = {"name": "Opt-in", "provider": "configured", "runtime": "codex", "model": "example"}
    agent = (await client.post(root + "/agents", json=cfg)).json()
    aid = agent["id"]
    sid = (await client.post(root + "/sessions", json={"agent_id": aid})).json()["id"]
    send = root + "/sessions/" + sid + "/runs"
    stale = {**{key: agent[key] for key in ("runtime", "model", "updated_at")}, "agent_id": aid}
    edit = await client.put(root + "/agents/" + aid, json={**cfg, "model": "other"})
    assert edit.is_success
    for data in [{"text": "new"}, {"retry_of": "old"}, {"text": "new", "provider_consent": stale}]:
        assert (await client.post(send, json=data)).status_code == 409
    task = {"agent_id": aid, "title": "cost", "start": True}
    assert (await client.post(root + "/tasks", json=task)).status_code == 409
    assert (await client.get(root + "/tasks")).json() == []
    assert (await client.get(root + "/sessions/" + sid)).json()["runs"] == []


def test_configured_consent_matches_one_snapshot_inside_transaction(team, db):
    from astra import projects, runs

    pid, agent, _, s, _ = team
    with db.tx(write=True) as c:
        a = projects.save_agent(
            c,
            pid,
            projects.AgentInput(name="Read", runtime="claude", provider="configured"),
            agent["id"],
        )
        consent = {**{k: a[k] for k in ("runtime", "model", "updated_at")}, "agent_id": a["id"]}
        row = runs.queue(c, pid, s["id"], "consented", provider_consent=consent)
        trace = runs.trace(c, pid, row["id"])
        assert trace["provider"] == "configured"
        assert any(e["kind"] == "provider.confirmed" and e["data"] == consent for e in trace["events"])
        assert not trace["calls"]  # Test queue validation only. Never launch a configured runtime.


async def test_task_details_and_filter_pagination_are_project_bound(client):
    async def make():
        return (
            "/api/projects/" + (await client.post("/api/projects", json={"name": "Shared"})).json()["id"]
        )

    root, other = await make(), await make()
    a = (await client.post(root + "/agents", json={"name": "Agent"})).json()
    first = (
        await client.post(
            root + "/tasks", json={"title": "Documentation", "agent_id": a["id"], "text": "% literal"}
        )
    ).json()
    path = "/tasks/" + first["id"]
    assert (await client.get(root + path)).json()["text"] == "% literal"
    assert (await client.get(other + path)).status_code == 404
    assert (await client.get(root + "/tasks", params={"q": "%", "limit": 1})).json()[0]["id"] == first[
        "id"
    ]
    assert (await client.get(root + "/tasks", params={"offset": 1})).json() == []
    assert (await client.get(other + "/tasks", params={"agent_id": a["id"]})).json() == []
    compact = (await client.get(root + "/state?compact=true")).json()
    assert compact["tasks"][0]["agent_name"] == a["name"] and "text" not in compact["tasks"][0]
    assert (await client.patch(root + path, json={"state": "cancelled"})).json()["state"] == "cancelled"
    assert (await client.get(root + "/tasks?hide_cancelled=true")).json() == []
