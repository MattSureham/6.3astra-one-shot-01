"""Crash one disposable daemon on return from the real filesystem write, before SQLite commits."""

from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import signal
import sqlite3
import tempfile
import time
from pathlib import Path

import httpx

from scripts.live import Row, Service, Unavailable, clean_copy, environment, sha256

# Only the first boot of the disposable child installs this profile hook. It
# observes Python return events, without substituting a tool or its result.
# There is no crash flag, test route, or callback in the product.
PROBE = """
import json, os, signal, threading
from astra.__main__ import main
from astra.workspace import apply_write
from astra.engine import Engine
def observe(frame, event, value):
    if (event == 'return' and frame.f_code is apply_write.__code__
            and frame.f_back.f_code is Engine._apply.__code__ and isinstance(value, dict)
            and value.get('sha256') and value.get('path')):
        print('ASTRA_INSTALLED ' + json.dumps(value), flush=True)
        os.kill(os.getpid(), signal.SIGKILL)
threading.setprofile(observe)
main()
"""


class CrashService(Service):
    def entrypoint(self):
        return ["-c", PROBE] if not self.starts else super().entrypoint()


def require(ok, msg):
    if not ok:
        raise RuntimeError(msg)


def inspect_disk(file: Path):
    state = file.stat()
    return {
        "text": file.read_text(),
        "sha256": sha256(file.read_text()),
        "inode": state.st_ino,
        "mtime_ns": state.st_mtime_ns,
        "links": state.st_nlink,
        "entries": sorted(p.name for p in file.parent.iterdir()),
    }


def experiment(root: Path, url: str, model: str, report: Row):
    server = CrashService(root, url)
    report.update(servers=server.starts, probe_sha256=sha256(PROBE))
    with server:
        c = server.client
        runtime = next(r for r in c.call("/runtimes") if r["id"] == "ollama")
        if model not in runtime["models"]:
            raise Unavailable("local weight unavailable")
        p = c.project("Railway bulletin · file recovery")
        report["empty"] = not list(p.workspace.iterdir())
        require(report["empty"] and p.workspace.is_relative_to(server.home), "untrusted workspace")
        agent = p.agent("Publisher", model, access="review")
        token, name = secrets.token_hex(8), secrets.token_hex(6) + ".txt"
        file = p.workspace / name
        note = p.remember("Release identifier", token, kind="fact", pinned=True)
        work = p.call(
            "/tasks",
            {
                "agent_id": agent["id"],
                "title": "Publish release identifier",
                "text": f'Use the write tool once to create "{name}" with only the exact Release identifier '
                "from the confirmed project record. No spaces, quotes or newline in the file. "
                "After approval reply SAVED.",
                "tool_scope": "workspace",
                "start": True,
                "deliverable": name,
            },
        )
        rid = work["run"]["id"]
        report.update(model=model, token=token, file=name, note=note, task=work)
        before = report["before"] = c.wait(p, rid, until={"waiting"})
        require(before["state"] == "waiting" and len(before["approvals"]) == 1, "missing proposal")
        pending = before["approvals"][0]
        key = pending["id"]
        path = "/approvals/" + key
        report["before_disk"] = p.call(path + "/check")
        require(
            not file.exists()
            and not list(p.workspace.iterdir())
            and pending["state"] == "pending"
            and pending["operation"] == "write"
            and pending["payload"]["base_sha256"] == ""
            and pending["payload"]["path"] == name
            and pending["payload"]["text"] == token,
            "proposal is not the expected fresh random file",
        )
        print("Verified the real proposal, approving once in the isolated workspace.", flush=True)
        try:
            p.call(path, {"approve": True})
        except httpx.TransportError as exc:
            report["disconnected"] = type(exc).__name__
        require(server.child is not None and server.child.wait(15) == -signal.SIGKILL, "crash missed")
        installed = re.search(r"^ASTRA_INSTALLED (.*)$", (root / "service-0.log").read_text(), re.M)
        require(installed, "real apply_write return was not observed")
        report["installed"] = json.loads(installed[1])
        report["after_kill"] = inspect_disk(file)
        with sqlite3.connect((server.home / "astra.sqlite3").as_uri() + "?mode=ro", uri=True) as db:
            report["committed_at_crash"] = db.execute(
                "SELECT state FROM approvals WHERE project_id=? AND id=?", (p.id, key)
            ).fetchone()[0]

    def snapshot():
        return {
            "trace": p.call("/runs/" + rid),
            "task": p.call("/tasks/" + work["id"]),
            "approval": p.call(path),
            "disk": inspect_disk(file),
            "comparison": p.call(path + "/check"),
            "memory": p.call("/memory"),
            "timeline": p.call("/sessions/" + work["session_id"]),
            "pending": p.call("/state")["approvals"],
            "integrity": server.integrity(),
        }

    with server:
        p.client = server.client
        report["restored"] = snapshot()
        stale = p.client.http.post(p.path + path, json={"approve": True})
        report["old_status"] = stale.status_code
        require(stale.status_code == 409, "old approval unexpectedly accepted")
    with server:
        p.client = server.client
        report["restarted"] = snapshot()


def checks(d):
    a, b = d["restored"], d["restarted"]
    first = d["before"]
    disk = d["after_kill"]
    digest = sha256(d["token"])
    approved = first["approvals"][0]
    return {
        "real daemon exits and recovery counts": (
            [s["exit"] for s in d["servers"]] == [-signal.SIGKILL, 0, 0]
            and len({s["server_pid"] for s in d["servers"]}) == 3
            and [s["health"]["recovered"] for s in d["servers"]] == [0, 1, 0]
            and all(s["code"] == d["host"]["backend_sha256"] for s in d["servers"])
        ),
        "real application and injected fault": d["probe_sha256"] == sha256(PROBE)
        and d["committed_at_crash"] == "applying"
        and bool(d["disconnected"])
        and d["installed"] == {"path": d["file"], "sha256": digest},
        "answer came only from scoped memory": (
            d["empty"]
            and d["token"] not in d["task"]["text"] + d["task"]["title"]
            and d["token"] in first["context"]["rendered"]
            and d["token"] in first["calls"][0]["prompt"]
            and d["note"]["id"] in first["context"]["dependencies"]
            and d["note"]["text"] == d["token"]
            and first["context"]["used"] <= first["context"]["budget"]
        ),
        "one real local write proposal": (
            first["runtime"] == "ollama"
            and first["provider"] == "local"
            and first["config"]["tool_scope"] == "workspace"
            and first["state"] == "waiting"
            and len(first["calls"]) == 1
            and approved["state"] == "pending"
            and approved["payload"]["text"] == d["token"]
            and not d["before_disk"]["matches_proposal"]
            and d["before_disk"]["matches_baseline"]
            and [e["data"]["tool"] for e in first["events"] if e["kind"] == "tool.request"] == ["write"]
        ),
        "disk bytes and identity survived both boots": disk == a["disk"] == b["disk"]
        and disk["sha256"] == digest
        and disk["links"] == 1
        and disk["text"] == d["token"]
        and disk["entries"] == [d["file"]],
        "no stale approval, automatic replay or false completion": (
            d["old_status"] == 409
            and a["trace"] == b["trace"]
            and a["trace"]["state"] == a["task"]["state"] == b["task"]["state"] == "interrupted"
            and not a["trace"]["output_id"]
            and not a["task"]["result_id"]
            and a["approval"]["state"] == "uncertain"
            and a["approval"] == b["approval"]
            and a["approval"]["id"] == approved["id"]
            and a["approval"]["payload"] == approved["payload"]
            and not any(e["kind"] == "approval.approved" for e in b["trace"]["events"])
        ),
        "owner disk check is independent of the receipt": all(
            snap["comparison"]["state"] == "uncertain"
            and snap["comparison"]["matches_proposal"]
            and snap["comparison"]["current_sha256"] == snap["comparison"]["proposed_sha256"] == digest
            and not snap["comparison"]["matches_baseline"]
            and not snap["pending"]
            and snap["timeline"]["runs"][0]["uncertain"]
            and len(snap["timeline"]["runs"]) == 1
            and not snap["timeline"]["runs"][0]["writes"]
            for snap in (a, b)
        ),
        "memory, task and database consistent": all(
            snap["integrity"] == {"integrity": "ok", "foreign_key_violations": 0, "unfinished": 0}
            and [m["id"] for m in snap["memory"]] == [d["note"]["id"]]
            and snap["memory"][0]["text"] == d["token"]
            and snap["task"]["id"] == d["task"]["id"]
            for snap in (a, b)
        ),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", default="qwen3.5:9b")
    parser.add_argument(
        "--ollama-url", default=os.environ.get("ASTRA_OLLAMA_URL", "http://127.0.0.1:11434")
    )
    parser.add_argument("--out", type=Path, default=Path(".lab/cut"))
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    dest = args.out / (secrets.token_hex(8) + ".json")
    result = dict(host=environment(), started=time.time(), status="FAILED")
    try:
        with tempfile.TemporaryDirectory(prefix="astra-approval-gap-") as tmp:
            experiment(Path(tmp).resolve(), args.ollama_url, args.model, result)
        result["checks"] = checks(result)
        require(all(result["checks"].values()), "one or more gates failed")
        result["status"] = "PASSED"
    except Unavailable as e:
        result.update(status="UNVERIFIED", problem=str(e))
    except Exception as e:
        result["problem"] = type(e).__name__ + (" " + str(e) if isinstance(e, RuntimeError) else "")
        raise
    finally:
        result["elapsed"] = round(time.time() - result["started"], 3)
        with dest.open("x", encoding="utf-8") as out:
            json.dump(clean_copy(result), out, indent=2, ensure_ascii=False)
            out.write("\n")
        print(result["status"], dest)
    raise SystemExit(result["status"] != "PASSED")


if __name__ == "__main__":
    main()
