"""End-to-end check for bounded file edits in a disposable Git repository."""

from __future__ import annotations

import secrets
import shutil
import subprocess
from typing import TYPE_CHECKING

from scripts.live import Row, Unavailable, sha256, tool_results

if TYPE_CHECKING:
    from scripts.acceptance import Trial


def edit_trial(t: Trial):
    t.need("ollama")
    git = shutil.which("git")
    if not git:
        raise Unavailable("git not installed")
    p = t.project("Concord · local preferences")
    subprocess.run(
        [git, "init", "-q", "--template=", "--initial-branch=release"],
        cwd=p.workspace,
        check=True,
        env={"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null"},
    )
    before, after, canary = (secrets.token_hex(6) for _ in range(3))
    path = "preferences.txt"
    file = p.workspace / path
    original = (
        "display=compact\r\npalette="
        + before
        + "\r\nsort=ascending\r\n"
        + "".join(f"pref{i:04}=unchanged\r\n" for i in range(920))
        + "last="
        + canary
        + "\r\n"
    )
    wanted = original.replace("palette=" + before, "palette=" + after)
    file.write_bytes(original.encode())
    file.chmod(0o640)
    repo = p.call("/refresh", {})
    t.x.update(
        before=before,
        after=after,
        canary=canary,
        original=original,
        original_sha256=sha256(original),
        path=path,
        repo={k: repo[k] for k in ("git", "branch", "files")},
    )
    worker = p.agent("Editor", t.model, role="maintainer", access="review")
    session = p.session(worker, "Edit preferences")
    request = (
        "Use read once on preferences.txt with offset 0 and limit 256. Locate the palette setting near the top. "
        "Then call the edit tool once on that same path. Both old and new must be exactly 12 characters. "
        "For old copy only the twelve hex digits after the equals sign. Never include 'palette=' in either argument. "
        f'For new use only "{after}". Never use write. Do not read additional pages. '
        "When the edit tool returns, report the applied value in one sentence and stop."
    )
    job = p.call(
        "/tasks",
        {
            "title": "Switch palette",
            "text": request,
            "agent_id": worker["id"],
            "session_id": session["id"],
            "deliverable": path,
            "start": True,
        },
    )
    t.x["job"] = job
    queued = job["run"]
    for _ in range(9):
        row = t.client.wait(p, queued["id"], until={"waiting"})
        if row["state"] != "waiting":
            break
        proposal = next(a for a in row["approvals"] if a["state"] == "pending")
        draft = proposal["payload"]
        safe = (
            len(row["approvals"]) == 1
            and draft.get("path") == path
            and draft.get("text") == wanted
            and draft.get("base_sha256") == sha256(original)
            and "edit_start" in draft
            and file.read_bytes() == original.encode()
        )
        t.x.setdefault("reviews", []).append(
            {
                "id": proposal["id"],
                "approved": safe,
                "before": sha256(file.read_bytes().decode()),
                "state": row["state"],
                "response": p.call("/approvals/" + proposal["id"], {"approve": safe}),
            }
        )
    t.capture("edit", p, row, complete=False)
    t.x["task"] = p.call("/tasks")[0]
    actual = file.read_bytes().decode()
    denied = p.agent("Reader", t.model, role="visitor", access="none")
    outsider = p.session(denied, "No files")
    t.x.update(
        actual=actual,
        actual_sha256=sha256(actual),
        mode=oct(file.stat().st_mode & 0o777),
        directory=p.call("/files"),
        preview=p.call("/preview", {"session_id": outsider["id"], "query": after}),
        owner_search=p.call("/search", params={"q": after}),
    )


def edit_checks(data: Row) -> dict[str, bool]:
    x, r = data["observations"], data["traces"]["edit"]
    a, b, c = x["before"], x["after"], x["canary"]
    reads = tool_results(r, "read")
    edits = tool_results(r, "edit")
    proposals = x.get("reviews", [])
    calls = [e["data"] for e in r["events"] if e["kind"] == "tool.request"]
    approvals = r["approvals"]
    gates = {
        "disposable Git worktree": x["repo"] == {"git": 1, "branch": "release", "files": [x["path"]]}
        and [f["path"] for f in x["directory"]] == [x["path"]],
        "read window and no complete replacement": len(reads) == 1
        and reads[0]["ok"]
        and reads[0]["result"]["truncated"]
        and reads[0]["result"]["sha256"] == x["original_sha256"]
        and a not in r["calls"][0]["prompt"]
        and a in reads[0]["result"]["text"]
        and all(c not in call["prompt"] for call in r["calls"])
        and c not in reads[0]["result"]["text"]
        and not tool_results(r, "write"),
        "actual literal edit requested": [item["tool"] for item in calls] == ["read", "edit"]
        and calls[-1]["old"] == a
        and calls[-1]["new"] == b
        and len(edits) == 1
        and edits[0]["ok"]
        and b in r.get("reply", {}).get("text", ""),
        "single reviewed diff matches the original": len(proposals) == len(approvals) == 1
        and proposals[0]["approved"]
        and proposals[0]["state"] == "waiting"
        and approvals[0]["state"] == "approved"
        and proposals[0]["before"] == x["original_sha256"] == sha256(x["original"])
        and approvals[0]["payload"]["text"] == x["actual"]
        and all(v in approvals[0]["payload"]["diff"] for v in ("-palette=" + a, "+palette=" + b)),
        "preserved tail, line endings and mode": x["actual"]
        == x["original"].replace("palette=" + a, "palette=" + b)
        and len(x["actual"]) > 15000
        and c in x["actual"]
        and x["mode"] == "0o640"
        and len(edits) == 1
        and edits[0]["ok"]
        and sha256(x["actual"]) == x["actual_sha256"] == edits[0]["result"]["sha256"],
        "file-derived output invisible to an agent without workspace access": r["context"][
            "workspace_used"
        ]
        and b not in x["preview"]["rendered"]
        and any(i["id"] == r["output_id"] for i in x["owner_search"]),
    }
    if "job" in x:
        gates["verified task delivery"] = (
            x["job"]["metadata"]["deliverable"] == x["path"]
            and x["job"]["id"] == r["task_id"] == x["task"]["id"]
            and x["task"]["state"] == "done"
            and x["task"]["result_id"] == r["output_id"]
            and len(approvals) == 1
            and approvals[0]["result"]["file"]["sha256"] == x["actual_sha256"]
        )
    return gates
