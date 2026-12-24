from __future__ import annotations

import json
import secrets

import pytest

from astra.db import DomainError, now
from astra.history import ingest
from astra.importers import parse_history
from astra.memory import remember
from astra.projects import ProjectInput, create_project, message, set_archived, source
from astra.retrieval import Scope, build_context, estimate, search


def test_bilingual_search_and_cold_start_visibility(db, team):
    pid, a, b, s1, s2 = team
    value, secret = secrets.token_hex(8), secrets.token_hex(8)
    with db.tx(write=True) as c:
        msg = message(c, pid, s1["id"], "assistant", "需求评审：认证模块改成 " + value)
        visible = remember(
            c, pid, key="认证模块 transport", text=value, kind="decision", source_id=msg["id"]
        )
        remember(
            c, pid, key="认证模块 private", text=secret, audience=["role:" + a["role"]], pinned=True
        )
        set_archived(c, pid, "sessions", s1["id"], True)
        context = build_context(c, pid, s2["id"], "继续之前未完成的认证模块")
        assert context["items"][0]["id"] == visible["id"]
        assert value in context["rendered"] and secret not in json.dumps(context)
        assert context["items"][0]["cross_session"]
        assert search(c, Scope(pid, b), secret, include_history=True) == []
        assert search(c, Scope(pid, a), secret)[0]["text"] == secret
        assert search(c, Scope(pid, b), "transport", agent_id=a["id"])[0]["text"] == value
        assert not search(c, Scope(pid, b), "transport", agent_id=b["id"])
        assert not search(c, Scope(pid, b), "transport", after="2100-01-01T00:00:00Z")
        assert not search(c, Scope(pid, b), "transport", before="2000-01-01T00:00:00Z")
        other = create_project(c, db.home, ProjectInput(name="Fixture"))
        assert not search(c, Scope(other["id"]), "认证模块")
        with pytest.raises(DomainError):
            search(c, Scope(other["id"], a), "认证模块")


def test_budget_long_content_corrections_and_incremental_fetch(db, team):
    pid, _, _, s1, s2 = team
    key = secrets.token_hex(8)
    v1, v2 = secrets.token_hex(8), secrets.token_hex(8)
    with db.tx(write=True) as c:
        original = remember(c, pid, key=key, text=v1)
        m1 = message(c, pid, s2["id"], "assistant", "quote " + v1, parents=[original["id"]])
        message(c, pid, s1["id"], "assistant", v1, parents=[m1["id"]])
        c.execute("UPDATE sessions SET last_context_at=? WHERE project_id=?", (now(), pid))
        remember(c, pid, key=key, text=v2, expected_id=original["id"], reason="correction")
        for i in range(12):
            message(c, pid, s2["id"], "assistant", f"{key} {i} " + ("Some text 示例 " * 500))
        for sid in (s1["id"], s2["id"]):
            context = build_context(c, pid, sid, key, budget=256)
            assert v1 not in context["rendered"] and v2 in context["rendered"]
            assert context["items"][0]["updated"]
            assert context["used"] == estimate(context["rendered"]) <= 256
            assert context["retired"][0]["id"] == original["id"]
        assert not search(c, Scope(pid), v1)
        assert search(c, Scope(pid), v1, include_history=True)


def test_import_preview_incremental_errors_and_trace(db, team):
    pid, _, _, _, s = team
    initial = {
        "id": secrets.token_hex(8),
        "title": "Meeting",
        "messages": [
            {"id": "a", "role": "assistant", "content": "Obsidian beta " + secrets.token_hex(6)}
        ],
    }
    original = parse_history(json.dumps(initial))
    with db.tx(write=True) as c:
        assert ingest(c, pid, original, "old.json", preview=True)["count"] == 1
        assert not search(c, Scope(pid), "Obsidian")
        first = ingest(c, pid, original, "old.json")
        assert first["count"] == 1
        assert ingest(c, pid, original, "renamed.json")["duplicates"] == 1
        initial["messages"].extend(
            [
                {"id": "b", "role": "user", "content": "retained"},
                {"id": "a", "role": "user", "content": "changed"},
            ]
        )
        result = ingest(c, pid, parse_history(json.dumps(initial)), "renamed.json")
        assert result["session_id"] == first["session_id"]
        assert result["count"] == result["error_count"] == result["duplicates"] == 1
        context = build_context(c, pid, s["id"], "Obsidian")
        evidence = context["items"][0]
        assert evidence["cross_session"] and evidence["imported"]
        details = source(c, pid, evidence["id"])
        assert details["origin"]["raw"]["content"] == initial["messages"][0]["content"]
        assert details["origin"]["line"] == 1
