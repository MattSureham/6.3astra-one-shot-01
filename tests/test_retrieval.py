from __future__ import annotations

import json
import secrets

import pytest

from astra.db import DomainError, now
from astra.history import ingest
from astra.importers import parse_history
from astra.memory import remember
from astra.projects import ProjectInput, create_project, create_session, message, set_archived, source
from astra.retrieval import Scope, build_context, estimate, search


@pytest.mark.parametrize("suffix", ["json", "jsonl", "ndjson"])
def test_file_format_alone_is_not_a_reason_to_inject_an_import(db, team, suffix):
    pid, _, reader, _, s2 = team
    unrelated = secrets.token_hex()
    relevant = secrets.token_hex()
    name = "alpine." + suffix
    with db.tx(write=True) as c:
        data = {
            "messages": [
                {"role": "assistant", "text": "botanical record " + unrelated},
                {"role": "assistant", "text": "Export using " + suffix.upper() + " " + relevant},
            ]
        }
        ingest(c, pid, parse_history(json.dumps(data)), name)
        query = "Make a " + suffix.upper() + " call to check the latest instruction"
        evidence = build_context(c, pid, s2["id"], query)
        assert unrelated not in evidence["rendered"] and relevant in evidence["rendered"]
        assert len(search(c, Scope(pid, reader), suffix)) == 1
        assert len(search(c, Scope(pid, reader), name)) == 2
        assert len(search(c, Scope(pid), suffix)) == 2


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


def test_topic_overlap_does_not_erase_distinct_knowledge_facets(db, team):
    from astra import tasks
    from astra.items import tokens

    pid, author, reader, _, _ = team
    for topic, heading, question in [
        ("认证模块", "继续完成认证模块", "继续完成之前未完成的认证模块。"),
        ("章节编排", "继续完成章节编排", "继续完成之前未完成的章节编排。"),
        ("channel routing", "channel routing", "Resume channel routing."),
    ]:
        with db.tx(write=True) as c:
            task = tasks.create_task(
                c, pid, agent_id=author["id"], title=heading, text=heading + " protocol"
            )
            code = secrets.token_hex()
            failure = secrets.token_hex()
            remember(c, pid, key=topic + " · format", text=code, category="decision", kind="decision")
            remember(c, pid, key=topic + " · issue", text=failure, category="failure", kind="fact")
            session = create_session(c, pid, reader["id"], "Fresh")
            for query in (
                question,
                question
                + "根据现有项目证据给出交接清单，写出协议代号、当前工单编号以及必须避免的失败方案代号。用中文逐项列出精确原值，无需使用工具。",
            ):
                packet = build_context(c, pid, session["id"], query)
                assert code in packet["rendered"] and failure in packet["rendered"]
                assert task["id"] in packet["rendered"]
    assert "协议" in tokens(
        "继续完成之前未完成的认证模块。根据现有项目证据给出交接清单，写出协议代号、当前工单编号以及必须避免的失败方案代号。用中文逐项列出精确原值，无需使用工具。",
        query=True,
    )
    assert len(tokens(" ".join(f"term{i}" for i in range(1000)), query=True)) <= 96


@pytest.mark.parametrize("repeat", ["", " Follow the current owner decision."])
def test_repeated_questions_do_not_crowd_out_the_current_answer(db, team, repeat):
    from astra.projects import AgentInput, save_agent

    pid, _, _, a, b = team
    q = "Which Tidewater chapter style tag is required now? Return the exact tag only. Do not call tools."
    code = secrets.token_hex()
    with db.tx(write=True) as c:
        decision = remember(
            c, pid, key="Tidewater chapter style tag", text="The current tag is " + code, kind="decision"
        )
        for sid in (a["id"], b["id"]):
            message(c, pid, sid, "user", q)
            message(c, pid, sid, "assistant", code, parents=[decision["id"]])
        member = save_agent(c, pid, AgentInput(name="Additional", access="none", budget=256))
        fresh = create_session(c, pid, member["id"], "Revision")
        packet = build_context(c, pid, fresh["id"], q + repeat)
        assert any(r["id"] == decision["id"] for r in packet["items"])
        assert code in packet["rendered"]
        if not repeat:
            assert q not in packet["rendered"]
            assert any(x["reason"] == "与本轮请求重复" for x in packet["omitted"])


def test_manual_pages_include_every_hit_once_even_under_rank_ties(db, team):
    pid, _, _, s1, _ = team
    text = "common rank " + secrets.token_hex(3)
    with db.tx(write=True) as c:
        ids = [message(c, pid, s1["id"], "user", text)["id"] for _ in range(201)]
        # A few memory rows share query words and differ in authority.
        for n in range(6):
            ids.append(remember(c, pid, key=f"Memo {n}", text=text + str(n))["id"])
        for query in ("", "common"):
            collected = []
            for offset in range(0, len(ids), 17):
                collected.extend(search(c, Scope(pid), query, offset=offset, limit=17, compact=True))
            assert len(collected) == len(ids)
            assert set(row["id"] for row in collected) == set(ids)
            assert collected == search(c, Scope(pid), query, limit=len(ids) + 1, compact=True)
            assert search(c, Scope(pid), query, offset=6000, compact=True) == []
