"""Exercise versioned knowledge and the preview API in a disposable database, without inference."""

from __future__ import annotations

import json
import secrets
import tempfile
from pathlib import Path

from scripts.live import Client, Row, Service


def example(client: Client) -> Row:
    project = client.project("引航台 · API")
    agent = project.agent("归档人", "qwen3.5:9b", role="档案编辑", access="none")
    session = project.session(agent, "第一份交接清单")
    title = "引航台归档批次"
    original, updated = secrets.token_hex(6), secrets.token_hex(6)
    first = project.remember(title, original, kind="decision", reason="试行批次")
    request = {"session_id": session["id"], "query": title, "budget": 512}
    before = project.call("/preview", request)
    correction = project.remember(
        title,
        updated,
        kind="decision",
        expected_id=first["id"],
        source_id=first["id"],
        reason="试运行已结束，改用正式批次。",
    )
    if correction["outcome"] != "saved":
        raise RuntimeError("unexpected conflict")
    after = project.call("/preview", request)
    versions = project.call("/memory/" + first["id"])
    source = project.call("/sources/" + correction["id"])
    if not (
        any(v["id"] == first["id"] and v["text"] == original for v in before["items"])
        and any(v["id"] == correction["id"] and v["text"] == updated for v in after["items"])
        and all(original not in v["text"] for v in after["items"])
        and source["item"]["text"] == updated
        and 0 < after["used"] <= request["budget"]
        and not project.call("/sessions/" + session["id"])["messages"]
    ):
        raise RuntimeError("context or source did not match the revision")
    return {
        "before": original,
        "after": updated,
        "budget": request["budget"],
        "used": after["used"],
        "versions": [{"id": v["id"], "state": v["state"], "sources": v["sources"]} for v in versions],
    }


def main():
    with (
        tempfile.TemporaryDirectory(prefix="astra-example-") as folder,
        Service(Path(folder), "http://127.0.0.1:1") as service,
    ):
        print(json.dumps(example(service.client), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
