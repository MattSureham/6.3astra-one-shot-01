"""Opt-in import of a freshly generated real rollout, never personal history."""

import json
import os

import pytest

from astra.history import ingest
from astra.importers import parse_history
from astra.projects import create_session
from astra.projects import source as provenance
from astra.retrieval import build_context
from scripts.codex_history import _verify_local_model, generate_history

SERVER = os.getenv("ASTRA_TEST_OLLAMA_URL")
MODEL = os.getenv("ASTRA_TEST_OLLAMA_MODEL", "qwen3.5:2b")


@pytest.mark.skipif(not SERVER, reason="Set ASTRA_TEST_OLLAMA_URL to test fresh isolated CLI sessions")
@pytest.mark.parametrize("runtime", ["codex", "claude"])
def test_real_isolated_history(runtime, db, team):
    source = generate_history(SERVER, MODEL, runtime=runtime)
    parsed = parse_history(source["data"])
    report = {
        "events": source["events"],
        "model": source["model"],
        "runtime": runtime,
        "skipped": parsed["skipped"],
        "source_lines": len(source["data"].splitlines()),
        "records": [{k: v for k, v in r.items() if k != "raw"} for r in parsed["records"]],
    }
    print(json.dumps(report, ensure_ascii=False))
    assert not parsed["errors"]
    assert parsed["format"] == runtime
    assert parsed["external_id"] == source["session_id"]
    assert source["output"].strip() == source["label"]
    assert [(r["role"], r["text"]) for r in parsed["records"]] == [
        ("user", source["prompt"]),
        ("assistant", source["output"]),
    ]
    assert parsed == parse_history(source["data"])

    pid, _, reader, outsider_session, _ = team
    audience = ["agent:" + reader["id"]]
    query = "What label is used for the Lantern wing transfer protocol?"
    with db.tx(write=True) as c:
        filename = runtime + ".jsonl"
        first = ingest(c, pid, parsed, filename, audience=audience)
        repeat = ingest(c, pid, parsed, filename, audience=audience)
        assert first["count"] == repeat["duplicates"] == 2
        assert not repeat["count"] and not repeat["error_count"]
        session = create_session(c, pid, reader["id"])
        assert session["id"] != first["session_id"]
        context = build_context(c, pid, session["id"], query)
        assert source["label"] in context["rendered"] and context["restricted"]
        denied = build_context(c, pid, outsider_session["id"], query)
        assert source["label"] not in json.dumps(denied)
        hit = context["items"][0]
        assert hit["cross_session"] and hit["imported"]
        record = provenance(c, pid, hit["id"])["origin"]
        assert record["identity"] == source["session_id"] and record["format"] == runtime
        assert source["label"] in source["data"].splitlines()[record["line"] - 1]
        assert source["label"] in json.dumps(record["raw"])
        print(
            json.dumps(
                {
                    "reader": session["id"],
                    "source": first["session_id"],
                    "injected": context["rendered"],
                    "tokens": context["used"],
                    "denied": denied["rendered"],
                },
                ensure_ascii=False,
            )
        )


@pytest.mark.parametrize(
    "url",
    [
        "https://example.com",
        "http://0.0.0.0:11434",
        "http://localhost:11434/v1",
        "http://user@localhost:123",
    ],
)
def test_history_generator_refuses_nonlocal_endpoints(url):
    with pytest.raises(ValueError):
        _verify_local_model(url, "qwen3.5:2b")


def test_history_generator_refuses_cloud_tags():
    with pytest.raises(ValueError):
        _verify_local_model("http://127.0.0.1:11434", "example-cloud")
