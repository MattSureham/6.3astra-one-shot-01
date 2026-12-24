"""Check source fidelity and authorization without manufacturing literary verdicts."""

import hashlib
import json
from pathlib import Path

import pytest

from scripts.story_demo import SOURCE, chapter_sources

DIRECTORY = Path(__file__).parents[1] / "evidence/story"


@pytest.mark.parametrize("name", ["returned", "received", "ending"])
def test_continuation_links_original_chapters_and_keeps_private_editor_separate(name):
    x, original = chapter_sources()
    data = json.loads((DIRECTORY / (name + ".json")).read_text(encoding="utf-8"))
    assert data["source_sha256"] == hashlib.sha256(SOURCE.read_bytes()).hexdigest()
    assert [m["text"] for m in data["original"]["messages"]] == [m["text"] for m in original]
    assert all(data["checks"].values())
    draft, review = data["draft"], data["review"]
    for a in (draft, review):
        assert a["state"] == "completed" and a["provider"] == "local"
        assert a["config"]["access"] == "none" and a["context"]["used"] <= a["context"]["budget"]
        assert a["reply"]["text"] == a["calls"][-1]["output"].strip()
        assert a["context"]["rendered"] in a["calls"][0]["prompt"]
    assert draft["session_id"] != review["session_id"] and draft["agent_id"] != review["agent_id"]
    assert review["restricted"] and not draft["restricted"]
    private = data["private"]
    assert private["audience"] == ["role:审稿"]
    assert private["text"] in review["context"]["rendered"] and x["identity"] not in str(draft)
    assert private["id"] not in draft["context"]["dependencies"]
    assert private["id"] in review["context"]["dependencies"]
    assert x["obsolete"] not in draft["calls"][0]["prompt"]
    assert x["clue"] not in draft["calls"][0]["prompt"].split("CURRENT REQUEST\n")[-1]
    assert x["clue"] in draft["reply"]["text"]
    assert all(m["id"] in draft["context"]["dependencies"] for m in data["memories"][-2:])
    assert data["proposal"]["kind"] == "proposal" and data["proposal"]["text"] == draft["reply"]["text"]
    assert data["proposal"]["id"] in review["context"]["dependencies"]
