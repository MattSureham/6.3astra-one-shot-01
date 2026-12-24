"""Vocabulary is authorized, versioned evidence, never an unrestricted synonym table."""

import secrets

import pytest

from astra import glossary, runs
from astra.broker import Broker
from astra.db import DomainError
from astra.engine import Engine
from astra.memory import list_memory, remember, revoke
from astra.projects import ProjectInput, create_project, create_session, message
from astra.retrieval import Scope, build_context, search


def term(c, pid, name, aliases, **opts):
    return remember(
        c, pid, key=name, aliases=aliases, category="term", text="Approved project vocabulary.", **opts
    )


@pytest.mark.parametrize(
    ("canonical", "alias", "query"),
    [
        ("归档归集", "报送回传", "请检查报送回传"),
        ("Gullwing", "South Pier", "Where did the SOUTH pier stop?"),
        ("降雨预报", "Rain Gauge", "Rain Gauge的读数"),
        ("seasonal migration", "迁徙", "迁徙记录"),
    ],
)
def test_public_alias_expansion_and_retirement(db, team, canonical, alias, query):
    pid, _, b, s1, s2 = team
    secret = secrets.token_hex()
    with db.tx(write=True) as c:
        earlier = message(c, pid, s1["id"], "agent", canonical + " " + secret)
        assert secret not in build_context(c, pid, s2["id"], query)["rendered"]
        approved = term(c, pid, canonical, [alias, alias, "  " + alias + "  ", canonical])
        assert approved["metadata"]["aliases"] == [alias]
        assert term(c, pid, canonical, [alias])["outcome"] == "duplicate"
        assert list_memory(c, pid, q=alias)[0]["id"] == approved["id"]
        ids = {r["id"] for r in search(c, Scope(pid), query, compact=True)}
        assert ids == {earlier["id"], approved["id"]}
        packet = build_context(c, pid, s2["id"], query)
        assert secret in packet["rendered"] and alias in packet["rendered"]
        assert {r["id"] for r in packet["items"]} == ids
        assert any("术语扩展" in str(i["reasons"]) for i in packet["items"])
        assert packet["used"] <= packet["budget"]
        assert glossary.expand(c, Scope(pid, b), canonical)[1] == {approved["id"]: canonical}
        other = create_project(c, db.home, ProjectInput(name="Test"))
        assert not glossary.expand(c, Scope(other["id"]), query)[1]
        newer = term(c, pid, canonical, ["Limehouse"], expected_id=approved["id"], reason="rename")
        assert newer["state"] == "active" and newer["version"] == 2
        assert secret not in build_context(c, pid, s2["id"], query)["rendered"]
        assert secret in build_context(c, pid, s2["id"], "Limehouse")["rendered"]
        revoke(c, pid, newer["id"], "no longer maps to this topic")
        assert secret not in build_context(c, pid, s2["id"], "Limehouse")["rendered"]


async def test_private_alias_tool_budget_and_dependency_closure(db, team):
    pid, a, b, s1, s2 = team
    keyword, value = "gabbro" + secrets.token_hex(2), secrets.token_hex()
    engine = Engine(db, "http://127.0.0.1:1")
    with db.tx(write=True) as c:
        message(c, pid, s1["id"], "agent", keyword + "=" + value)
        approved = term(c, pid, keyword, ["Hengist"], audience=["role:" + b["role"]])
        assert not glossary.expand(c, Scope(pid, a), "hengist")[1]
        outside = create_session(c, pid, a["id"], "Other")
        packet = build_context(c, pid, outside["id"], "Hengist")
        assert value not in str(packet) and keyword not in str(packet)
        inside = build_context(c, pid, s2["id"], "Hengist")
        assert value in inside["rendered"] and inside["restricted"]
        queued = runs.queue(c, pid, s2["id"], "Research a new topic")
        run, agent, ctx, _, _ = runs.start(c, pid, queued["id"])
    broker = Broker(engine, run, agent, ctx)
    result = await broker.invoke({"tool": "search", "query": "Hengist"})
    assert result["ok"] and value in result["result"]["evidence"]
    with db.tx(write=True) as c:
        record = runs.trace(c, pid, run["id"])
        assert record["restricted"] and approved["id"] in record["context"]["dependencies"]
        revoke(c, pid, approved["id"], "cancel")
    with pytest.raises(DomainError):
        broker.ensure_fresh()
    await engine.shutdown()


def test_ambiguous_substring_and_truncated_expansions(db, team):
    pid, _, b, s1, s2 = team
    secret = secrets.token_hex()
    with db.tx(write=True) as c:
        message(c, pid, s1["id"], "agent", "Periwinkle " + secret)
        aliases = ["Craft", *["雪" * 59 + str(n) for n in range(7)]]
        record = term(c, pid, "Periwinkle", aliases)
        scope = Scope(pid, b)
        assert glossary.expand(c, scope, "CRAFT")[1] == {record["id"]: "Craft"}
        for query in ["warcraft", "crafting", "mine_craft"]:
            assert not glossary.expand(c, scope, query)[1]
        packet = build_context(c, pid, s2["id"], "craft", budget=256)
        assert secret not in str(packet) and "术语扩展" not in str(packet)
        term(c, pid, "riverboat", ["Craft"])
        assert not glossary.expand(c, scope, "Craft")[1]
        assert secret not in build_context(c, pid, s2["id"], "Craft")["rendered"]


def test_only_confirmed_terms_can_expand_queries(db, team):
    pid, a, _, s1, _ = team
    with db.tx(write=True) as c:
        source = message(c, pid, s1["id"], "agent", "guess")
        for opts in [dict(kind="proposal"), dict(actor_id=a["id"], source_id=source["id"])]:
            with pytest.raises(DomainError):
                term(c, pid, "Bad", ["guess"], **opts)
        for invalid in (["!"], ["!!"], ["a" * 65], ["ab\ncd"], ["duplicate"] * 9):
            with pytest.raises(DomainError):
                term(c, pid, "Bad", invalid)
        term(c, pid, "Valid", ["Halcyon"])
        other = term(c, pid, "Valid", ["Astra"])
        assert other["state"] == "conflict" and not glossary.expand(c, Scope(pid), "Astra")[1]
