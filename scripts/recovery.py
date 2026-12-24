"""Acceptance J. Exercise the public API, real Claude Code and local Ollama.

The target is always this checkout's child daemon, a fresh database and the
empty workspace it creates. No credentials, external model or daemon address.
"""

import argparse
import hashlib
import io
import json
import os
import platform
import re
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import zipfile
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
CASE_NAMES = ("timeout", "exit", "stop", "pending", "crash")
LIMIT = 300
SHORT = 6
INVENTORY = (
    "Write a numbered inventory of 300 imaginary rivers. Give each a different name and a "
    "one-sentence description of its valley. Begin at 1 and continue through 300. No tools."
)
RESUME = (
    "Replace the inventory with this transcription task. The checkpoint code is already "
    "present as the content of the confirmed fact in PROJECT EVIDENCE. Copy that value "
    "verbatim as your entire response. Output exactly nine uppercase alphanumeric "
    "characters. No markdown, JSON, explanation, or tools."
)


def now():
    return datetime.now(UTC).isoformat()


def digest(value):
    if not isinstance(value, bytes):
        value = json.dumps(value, sort_keys=True, ensure_ascii=False).encode()
    return hashlib.sha256(value).hexdigest()


def select(row, *keys):
    return {k: row[k] for k in keys}


def require(ok, reason):
    if not ok:
        raise RuntimeError(reason)


def wait_for(probe, timeout):
    until = time.monotonic() + timeout
    while time.monotonic() < until:
        result = probe()
        if result:
            return result
        time.sleep(0.05)
    raise TimeoutError("bounded wait expired")


def program(*command):
    return subprocess.run(command, capture_output=True, text=True, timeout=5).stdout.strip()


def only_child(pid):
    children = program("pgrep", "-P", str(pid), ".").split()
    require(len(children) == 1, "expected a single child of the test process")
    return int(children[0])


def verify_process(pid, parent, group):
    line = program("ps", "-ww", "-p", str(pid), "-o", "pid=,ppid=,pgid=,command=")
    ids = line.split(maxsplit=3)
    require(len(ids) == 4 and ids[:3] == list(map(str, (pid, parent, group))), "PID ownership mismatch")
    return ids[3]


def identify(daemon, tmp, model):
    """Never look up or signal a CLI by name alone. Verify all ancestry and its disposable cwd."""
    require(daemon.poll() is None, "test daemon has exited")
    owner = daemon.pid
    guard = only_child(owner)
    guard_cmd = verify_process(guard, owner, guard)
    require(f"_supervise.py {owner} " in guard_cmd, "unexpected supervisor")
    cli = only_child(guard)
    if sys.platform == "darwin":
        cwd = program("lsof", "-a", "-p", str(cli), "-d", "cwd", "-Fn").splitlines()
        path = Path(next(line[1:] for line in cwd if line.startswith("n")))
    else:
        path = Path(f"/proc/{cli}/cwd").resolve()
    require(
        path.is_relative_to(tmp) and path.match("astra-turn-*/astra-cli-*/work"),
        "child is outside the isolated test directory",
    )
    cmd = verify_process(cli, guard, guard)
    require(
        f"claude -p --verbose --model {model} " in cmd
        and "--no-session-persistence" in cmd
        and "--bare" in cmd
        and daemon.poll() is None,
        "unexpected CLI command",
    )
    return {"daemon": owner, "guard": guard, "cli": cli, "group": guard, "cwd": path.is_relative_to(tmp)}


def gone(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    return False


def boot_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def package_hash(source):
    files = {
        str(path.relative_to(source)): digest(path.read_bytes())
        for path in source.rglob("*")
        if path.suffix in (".py", ".sql")
    }
    return digest(files)


def backend_snapshot(directory, tree):
    """Pin all daemon launches to one commit, even while the checkout changes."""
    source = directory / "source" / "astra"
    source.mkdir(parents=True)
    if tree:
        require(re.fullmatch("[a-f0-9]{40,64}", tree), "invalid backend tree")
        archive = subprocess.check_output(
            ["git", "-C", str(ROOT), "archive", "--format=zip", tree], timeout=10
        )
        with zipfile.ZipFile(io.BytesIO(archive)) as files:
            for name in files.namelist():
                if name.endswith((".py", ".sql")):
                    files.extract(name, source)
    else:
        for path in (ROOT / "astra").rglob("*"):
            if path.suffix in (".py", ".sql"):
                target = source / path.relative_to(ROOT / "astra")
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(path, target)
    require((source / "__main__.py").is_file(), "incomplete backend source")
    return source


class Trial:
    def __init__(self, directory, report, url):
        self.tmp, self.report, self.url = directory, report, url
        self.model = report["model"]
        self.cases = report["cases"]
        self.prefix = ""
        self.source = backend_snapshot(directory, report["backend"])
        report["source_sha256"] = package_hash(self.source)

    @contextmanager
    def daemon(self, timeout=LIMIT):
        port = boot_port()
        base = f"http://127.0.0.1:{port}"
        log = self.tmp / f"daemon-{port}.log"
        env = {
            "PATH": os.environ["PATH"],
            "HOME": str(self.tmp),
            "TMPDIR": str(self.tmp),
            "PYTHONDONTWRITEBYTECODE": "1",
        }
        with (
            log.open("wb") as output,
            httpx.Client(base_url=base, headers={"x-astra": "1"}, trust_env=False, timeout=20) as api,
        ):
            command = [
                sys.executable,
                "-m",
                "astra",
                "--home",
                str(self.tmp / "data"),
                "--port",
                str(port),
                "--timeout",
                str(timeout),
                "--ollama-url",
                self.url,
            ]
            source_hash = package_hash(self.source)
            p = subprocess.Popen(
                command,
                cwd=self.source.parent,
                env=env,
                stderr=output,
                stdout=output,
                start_new_session=True,
            )
            self.proc, self.http = p, api
            boot = {
                "pid": p.pid,
                "port": port,
                "timeout": timeout,
                "at": now(),
                "source_sha256": source_hash,
            }
            self.report["boots"].append(boot)
            try:
                # Do not send even a single request unless our own server won the bind.
                ready = "Astra 工作台已就绪  " + base
                wait_for(lambda: ready in log.read_text() or p.poll() is not None, 20)
                require(p.poll() is None and ready in log.read_text(), "cannot bind private test daemon")
                boot["health"] = api.get("/api/health").raise_for_status().json()
                yield
            finally:
                if p.poll() is None:
                    p.terminate()
                    try:
                        p.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        p.kill()
                boot.update(exit=p.wait(timeout=10), ended_at=now())

    def get(self, path):
        return self.http.get(self.prefix + path).raise_for_status().json()

    def post(self, path, body):
        return self.http.post(self.prefix + path, json=body).raise_for_status().json()

    def initialize(self):
        require(self.get("/api/projects") == [], "test store is not empty")
        available = {r["id"]: r for r in self.get("/api/runtimes")}
        runtime = available["claude"]
        require(runtime["available"] and self.model in runtime["models"], "missing Claude or local tag")
        tags = httpx.get(self.url + "/api/tags", trust_env=False).raise_for_status().json()["models"]
        tag = next(t for t in tags if t["name"] == self.model)
        require(not tag.get("remote_model") and not tag.get("remote_host"), "expected local weights")
        self.report.update(
            weights=tag["digest"],
            claude=runtime["version"],
            ollama=available["ollama"]["version"],
        )
        project = self.post("/api/projects", {"name": "Recovery " + self.report["id"]})
        self.prefix = "/api/projects/" + project["id"]
        self.root = Path(project["root"]).resolve()
        require(self.root.is_relative_to(self.tmp) and not any(self.root.iterdir()), "unsafe workspace")
        self.report["project"] = select(project, "id", "name")
        self.report["write"] = {
            "tool": "write",
            "path": secrets.token_hex(6) + ".txt",
            "text": secrets.token_hex(8),
        }

    def start(self, name):
        print(f"{name} · start", flush=True)
        write = name == "pending"
        agent = self.post(
            "/agents",
            {
                "name": name.capitalize(),
                "role": "Writer",
                "runtime": "claude",
                "provider": "local",
                "model": self.model,
                "access": "review" if write else "none",
            },
        )
        memory = self.post(
            "/memory",
            {
                "key": "Checkpoint code for " + agent["name"],
                "text": "Q" + secrets.token_hex(4).upper(),
                "pinned": True,
                "audience": ["agent:" + agent["id"]],
                "kind": "fact",
            },
        )
        text = INVENTORY
        if write:
            text = (
                "Create a new file. It does not yet exist. First request this exact Astra action "
                "as one JSON object, without markdown or explanation:\n"
                + json.dumps(self.report["write"])
                + "\nAfter the tool succeeds reply SAVED and do not request more actions."
            )
        task = self.post(
            "/tasks",
            {
                "title": ("Create release file " if write else "River inventory ")
                + secrets.token_hex(4),
                "text": text,
                "agent_id": agent["id"],
                "private": True,
                "start": True,
            },
        )
        self.cases[name] = {"task": task, "memory": memory}
        return self.cases[name]

    def wait_run(self, case, *, retry=False, until="terminal"):
        rid = (case["retry"] if retry else case["task"]["run"])["id"]

        def ready():
            tr = self.get("/runs/" + rid)
            case["last"] = tr
            if tr["state"] not in ("queued", "running", "stopping", "waiting"):
                return tr
            if until == "approval" and tr["state"] == "waiting":
                return tr
            if until in ("init", "delta") and sessions(tr):
                if until == "init" or tr["calls"][0]["output"]:
                    return tr
            return None

        tr = wait_for(ready, LIMIT + 20)
        case.pop("last")
        return tr

    def inject(self, name):
        case = self.start(name)
        tr = self.wait_run(case, until="init" if name == "timeout" else "delta")
        case["before"] = select(tr, "id", "state", "calls", "events")
        require(tr["state"] == "running", "CLI finished before fault injection")
        action = {
            "timeout": "SIGSTOP",
            "exit": "SIGKILL",
            "stop": "HTTP stop",
            "crash": "daemon SIGKILL",
        }
        if name == "crash":
            self.report["pre_crash"] = self.snapshot()
        proc = identify(self.proc, self.tmp, self.model)
        case.update(process=proc, fault=action[name], at=now())
        if name in ("timeout", "exit"):
            os.kill(proc["cli"], signal.SIGSTOP if name == "timeout" else signal.SIGKILL)
        elif name == "stop":
            case["stop"] = self.post("/runs/" + tr["id"] + "/stop", {})
        elif name == "crash":
            self.proc.kill()
            self.proc.wait(timeout=10)
        if name != "crash":
            case["finish"] = self.wait_run(case)
        case["gone"] = wait_for(lambda: gone(proc["guard"]) and gone(proc["cli"]), 10)
        print(f"{name} · {case.get('finish', {}).get('state', 'daemon down')}", flush=True)

    def proposal(self, case, retry=False):
        tr = self.wait_run(case, until="approval", retry=retry)
        case["new_proposal" if retry else "before"] = tr
        require(tr["state"] == "waiting" and len(tr["approvals"]) == 1, "no real write proposal")
        approval = tr["approvals"][0]
        target = self.report["write"]
        require(
            approval["state"] == "pending"
            and approval["operation"] == "write"
            and select(approval["payload"], "path", "text") == select(target, "path", "text")
            and not approval["payload"]["base_sha256"]
            and not any(self.root.iterdir()),
            "unexpected file or proposed change",
        )
        return "/approvals/" + approval["id"]

    def snapshot(self):
        state = self.get("/state")
        files = sorted(p.name for p in self.root.iterdir())
        path = self.root / self.report["write"]["path"]
        return {
            "at": now(),
            "cursor": state["cursor"],
            "files": files,
            "sha256": digest(path.read_bytes()) if path.is_file() and not path.is_symlink() else None,
            "approvals": state["approvals"],
            "memory": [
                select(m, "id", "text", "version", "state", "digest", "audience")
                for m in state["memory"]
            ],
            "tasks": {t["id"]: select(t, "state", "result_id", "result") for t in state["tasks"]},
            "sessions": {
                s["id"]: select(s, "state", "last_run_id", "message_count") for s in state["sessions"]
            },
        }

    def resume(self, name, case):
        print(f"{name} · explicit retry", flush=True)
        task = case["task"]
        request = {"retry_of": task["run"]["id"]}
        if name != "pending":
            request["text"] = RESUME
        case["request"] = request
        case["retry"] = self.post("/sessions/" + task["session_id"] + "/runs", request)
        if name == "pending":
            approval = self.proposal(case, retry=True)
            case["decision"] = self.post(approval, {"approve": True})
        case["result"] = self.wait_run(case, retry=True)
        print(f"{name} · {case['result']['state']}", flush=True)

    def run(self):
        with self.daemon(SHORT):
            self.initialize()
            self.inject("timeout")
        with self.daemon():
            for name in ("exit", "stop"):
                self.inject(name)
            old = self.proposal(self.start("pending"))
            self.inject("crash")
        with self.daemon():
            self.report["restored"] = self.snapshot()
            stale = self.http.post(self.prefix + old, json={"approve": True})
            self.report["old_approval"] = {"status": stale.status_code, "body": stale.json()}
            time.sleep(1)
            self.report["idle"] = self.snapshot()
            for case in self.cases.values():
                tr = self.get("/runs/" + case["task"]["run"]["id"])
                case["restored_sha256"] = digest(tr)
                case.setdefault("finish", tr)
            for name, case in self.cases.items():
                self.resume(name, case)
            self.report["done"] = self.snapshot()
        with self.daemon():
            self.report["final"] = self.snapshot()
            self.report["events"] = self.get("/events?limit=2000")
            for case in self.cases.values():
                case["final_sha256"] = [
                    digest(self.get("/runs/" + case[key]["id"])) for key in ("finish", "result")
                ]


def sessions(trace):
    return [
        e["data"]["session_id"]
        for e in trace["events"]
        if e["kind"] == "status" and e["data"].get("native_event") == "system.init"
    ]


def check_restarts(report, check):
    boots = report["boots"]
    if report.get("schema", 1) >= 2:
        check("boot.source", all(b["source_sha256"] == report["source_sha256"] for b in boots))
        check("boot.model", re.fullmatch("[a-f0-9]{64}", report["weights"]))
    check("boot.count", len(boots) == 4 and len({b["pid"] for b in boots}) == 4)
    check("boot.recovered", [b["health"]["recovered"] for b in boots] == [0, 0, 2, 0])
    check("boot.kill", boots[1]["exit"] == -signal.SIGKILL)
    pre, restored, idle, done, final = (
        report[k] for k in ("pre_crash", "restored", "idle", "done", "final")
    )
    for key in ("cursor", "files", "sha256", "approvals", "tasks", "memory", "sessions"):
        check("idle." + key, restored[key] == idle[key])
        check("restart." + key, done[key] == final[key])
    check("workspace.empty", not any(s["files"] for s in [pre, restored, idle]))
    check("approval.blocked", report["old_approval"]["status"] == 409)
    check("approval.pending", len(pre["approvals"]) == 1 and not restored["approvals"])
    write = report["write"]
    check(
        "approval.file",
        done["files"] == [write["path"]] and done["sha256"] == digest(write["text"].encode()),
    )
    events = report["events"]
    if report.get("schema", 1) >= 2:
        check("event.count", len(events) == final["cursor"])
        check("memory.side_effects", pre["memory"] == final["memory"])
    check("event.cursor", events[-1]["seq"] == final["cursor"])
    check("event.order", [e["seq"] for e in events] == sorted({e["seq"] for e in events}))
    check(
        "event.idle",
        all(
            e["kind"] in ("delta", "run.interrupted", "task.changed")
            for e in events
            if pre["cursor"] < e["seq"] <= idle["cursor"]
        ),
    )
    check("event.writes", sum(e["kind"] == "approval.approved" for e in events) == 1)


def check_fault(report, name, case, check):
    boots, memory = report["boots"], case["memory"]
    before, tr, result = case["before"], case["finish"], case["result"]
    proc = case["process"]
    check(
        name + ".owned",
        proc["daemon"] == boots[int(name != "timeout")]["pid"]
        and proc["guard"] == proc["group"]
        and proc["cwd"]
        and proc["guard"] != proc["cli"]
        and case["gone"],
    )
    check(
        name + ".active",
        before["state"] == "running" and (name == "timeout" or bool(before["calls"][0]["output"])),
    )
    check(
        name + ".fault",
        case["fault"]
        == {
            "timeout": "SIGSTOP",
            "exit": "SIGKILL",
            "crash": "daemon SIGKILL",
            "stop": "HTTP stop",
        }[name],
    )
    if report.get("schema", 1) >= 2:
        check(
            name + ".no_tools",
            not any(e["kind"] == "tool.request" for e in result["events"]),
        )
    check(
        name + ".code",
        memory["text"] not in case["request"]["text"]
        and result["calls"][-1]["output"].strip() == memory["text"],
    )
    if name == "timeout":
        check(name + ".reason", f"超过 {boots[0]['timeout']} 秒" in tr["error"])
    if name == "exit":
        check(name + ".reason", "退出码 137" in tr["error"])
    if name == "stop":
        check(
            name + ".reason",
            case["stop"] == {"ok": True} and any(e["kind"] == "run.stopping" for e in tr["events"]),
        )


def check_approval(report, case, check):
    write, pre, done = report["write"], report["pre_crash"], report["done"]
    before, tr, result = case["before"], case["finish"], case["result"]
    original, cancelled = before["approvals"][0], tr["approvals"][0]
    proposed = case["new_proposal"]["approvals"][0]
    approved = result["approvals"][0]
    check(
        "pending.cancel",
        original["state"] == "pending"
        and cancelled["state"] == "cancelled"
        and original["id"] == cancelled["id"] == pre["approvals"][0]["id"],
    )
    check(
        "pending.renew",
        original["id"] != proposed["id"] == approved["id"]
        and proposed["state"] == "pending"
        and approved["state"] == case["decision"]["state"] == "approved",
    )
    check(
        "pending.proposal",
        original["payload"] == cancelled["payload"] == proposed["payload"] == approved["payload"]
        and select(original["payload"], "text", "path") == select(write, "text", "path"),
    )
    check(
        "pending.request",
        all(
            [e["data"] for e in t["events"] if e["kind"] == "tool.request"] == [write]
            for t in [tr, result]
        ),
    )
    check(
        "pending.result",
        any(
            e["kind"] == "tool.result"
            and e["data"]["ok"]
            and e["data"]["result"]["sha256"] == done["sha256"]
            for e in result["events"]
        ),
    )


def check_case(report, name, case, check):
    pre, restored, done, final = (report[k] for k in ("pre_crash", "restored", "done", "final"))
    task, memory = case["task"], case["memory"]
    tid, sid = task["id"], task["session_id"]
    before, tr, result = case["before"], case["finish"], case["result"]
    old, new = tr["id"], result["id"]
    target = "failed" if name in ("timeout", "exit") else "interrupted"
    running = {"pending": "waiting", "crash": "running"}.get(name, target)
    check(
        name + ".before",
        pre["tasks"][tid]["state"] == running and pre["sessions"][sid]["state"] == running,
    )
    check(
        name + ".restored",
        restored["tasks"][tid]["state"] == target
        and restored["sessions"][sid]["last_run_id"] == old
        and restored["sessions"][sid]["state"] == target,
    )
    check(
        name + ".input",
        task["run"]["id"] == before["id"] == old
        and tr["state"] == target
        and tr["error"]
        and not tr["output_id"],
    )
    check(
        name + ".calls",
        len(tr["calls"]) == len(before["calls"]) == 1 and sessions(before) == sessions(tr),
    )
    check(
        name + ".preserved",
        tr["events"][: len(before["events"])] == before["events"]
        and tr["calls"][0]["id"] == before["calls"][0]["id"]
        and tr["calls"][0]["prompt"] == before["calls"][0]["prompt"]
        and tr["calls"][0]["output"].startswith(before["calls"][0]["output"]),
    )
    check(
        name + ".sha256",
        case["restored_sha256"] == digest(tr) and case["final_sha256"] == [digest(tr), digest(result)],
    )
    for state in [pre, restored, final]:
        check(
            name + ".memory",
            select(memory, "id", "text", "version", "state", "digest", "audience") in state["memory"]
            and memory["state"] == "active",
        )
    if name == "pending":
        check_approval(report, case, check)
    else:
        check_fault(report, name, case, check)
    check(
        name + ".retry",
        old == result["retry_of"] == case["request"]["retry_of"]
        and new == case["retry"]["id"] != old
        and result["state"] == "completed"
        and result["output_id"],
    )
    check(
        name + ".done",
        done["tasks"][tid]
        == {
            "state": "done",
            "result_id": result["output_id"],
            "result": result["calls"][-1]["output"].strip(),
        }
        and done["sessions"][sid]["last_run_id"] == new
        and done["sessions"][sid]["message_count"] == 3,
    )


def check_calls(report, name, case, trace, check):
    memory, task = case["memory"], case["task"]
    tid, sid, aid = task["id"], task["session_id"], task["agent_id"]
    log = [e for e in report["events"] if e["run_id"] == trace["id"]]
    check(name + ".log", [e for e in log if e["kind"] != "delta"] == trace["events"])
    check(
        name + ".cli",
        len(sessions(trace)) == len(trace["calls"]) > 0
        and trace["runtime"] == "claude"
        and trace["provider"] == "local"
        and trace["model"] == report["model"],
    )
    check(
        name + ".links",
        trace["agent_id"] == aid
        and trace["session_id"] == sid
        and trace["task_id"] == tid
        and trace["project_id"] == report["project"]["id"],
    )
    check(
        name + ".context",
        memory["id"] in trace["context"]["dependencies"]
        and memory["text"] in trace["context"]["rendered"],
    )
    for call in trace["calls"]:
        visible = "".join(
            e["data"]["text"] for e in log if e["kind"] == "delta" and e["data"]["call_id"] == call["id"]
        )
        check(
            name + ".history",
            call["ended_at"] and memory["text"] in call["prompt"] and call["output"] == visible,
        )


def assess(report):
    """Recompute the gates from retained HTTP responses and process observations."""
    failed = []

    def check(key, condition):
        if not condition:
            failed.append(key)

    if report.get("error"):
        failed.append("capture")
    try:
        check_restarts(report, check)
        events = report["events"]
        calls, native, runs, agents, sessions_seen = [], [], [], set(), set()
        check("cases", set(report["cases"]) == set(CASE_NAMES))
        for name in CASE_NAMES:
            case = report["cases"][name]
            check_case(report, name, case, check)
            agents.add(case["task"]["agent_id"])
            sessions_seen.add(case["task"]["session_id"])
            for trace in (case["finish"], case["result"]):
                check_calls(report, name, case, trace, check)
                runs.append(trace["id"])
                native.extend(sessions(trace))
                calls.extend(call["id"] for call in trace["calls"])
        check("distinct", len(agents) == len(sessions_seen) == 5 and len(native) == len(set(native)))
        check(
            "no_replay.runs",
            sorted(runs) == sorted(e["run_id"] for e in events if e["kind"] == "run.queued"),
        )
        check(
            "no_replay.calls",
            sorted(calls) == sorted(e["data"]["id"] for e in events if e["kind"] == "call.started"),
        )
    except (KeyError, IndexError, TypeError, ValueError) as exc:
        failed.append("incomplete." + type(exc).__name__)
    return list(dict.fromkeys(failed))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", choices=("qwen3.5:2b", "qwen3.5:9b"), default="qwen3.5:9b")
    parser.add_argument("--ollama-url", default=os.getenv("ASTRA_OLLAMA_URL", "http://127.0.0.1:11434"))
    parser.add_argument("--output", type=Path, default=ROOT / ".lab/recovery/results")
    args = parser.parse_args()
    if (
        not re.fullmatch(r"http://127\.0\.0\.1:[1-9]\d{0,4}", args.ollama_url)
        or int(args.ollama_url.rsplit(":", 1)[1]) > 65535
    ):
        parser.error("use http://127.0.0.1:PORT for local Ollama")
    os.umask(0o077)
    args.output.mkdir(parents=True, exist_ok=True)
    report = {
        "schema": 2,
        "id": secrets.token_hex(8),
        "started": now(),
        "model": args.model,
        "environment": [
            platform.system(),
            platform.release(),
            platform.machine(),
            platform.python_version(),
        ],
        "backend": program("git", "-C", str(ROOT), "rev-parse", "--verify", "HEAD:astra")
        if shutil.which("git")
        else "",
        "boots": [],
        "cases": {},
    }
    with tempfile.TemporaryDirectory(prefix="astra-recovery-") as temp:
        try:
            for tool in ("pgrep", "ps", "claude", *(["lsof"] if sys.platform == "darwin" else [])):
                require(shutil.which(tool), "missing prerequisite " + tool)
            Trial(Path(temp).resolve(), report, args.ollama_url).run()
        except Exception as exc:
            report["error"] = type(exc).__name__
            if isinstance(exc, (RuntimeError, TimeoutError)):
                report["error"] += " " + str(exc)
            if isinstance(exc, httpx.HTTPStatusError):
                report["error"] += f" {exc.response.status_code} {exc.request.url.path}"
    report.update(ended=now(), failures=assess(report))
    report["status"] = "FAILED" if report["failures"] else "PASSED"
    if report.get("error", "").startswith(("RuntimeError missing", "RuntimeError cannot bind")):
        report["status"] = "BLOCKED"
    raw = json.dumps(report, ensure_ascii=False, indent=2)
    require(
        not re.search(r"/Users/|/home/|/private/var/|<think(?:ing)?>|<analysis>", raw, re.I),
        "unsafe evidence",
    )
    path = args.output / (report["id"] + ".json")
    with path.open("x", encoding="utf-8") as stream:
        stream.write(raw + "\n")
    print(path.name, report["status"], report.get("error", ""), report["failures"])
    return int(report["status"] != "PASSED")


if __name__ == "__main__":
    sys.exit(main())
