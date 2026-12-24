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
