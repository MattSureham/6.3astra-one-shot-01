"""Recompute acceptance gates from captured owner API responses without model calls."""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

from astra.retrieval import estimate
from scripts.live import Row, answer, tool_results


def delivered(run: Row) -> str:
    return "\n".join(c["prompt"] for c in run["calls"])


def native_ids(run: Row) -> list[str]:
    return [
        e["data"]["session_id"]
        for e in run["events"]
        if e["kind"] == "status" and e["data"].get("session_id")
    ]


def assignment(run: Row, key: str, token: str) -> bool:
    expression = r"(?<![\w])" + key + r"\s*=\s*[\"'\x60]?" + re.escape(token) + r"(?![\w])"
    return bool(re.search(expression, answer(run)))


def consumer(run: Row, token: str, *, cross=True) -> bool:
    relevant = [i for i in run["context"]["items"] if token in i["text"]]
    return bool(
        token not in run["input"]["text"]
        and token not in run["config"]["instructions"]
        and token in run["context"]["rendered"]
        and token in run["calls"][0]["prompt"]
        and relevant
        and (not cross or any(i["cross_session"] for i in relevant))
        and token in run["reply"]["text"]
        and token in answer(run)
    )


def source_ok(t: Row, record: Row, token: str) -> bool:
    claim = record["claim"]
    raw = record["source"]["item"]
    results = [x for x in tool_results(t, "remember") if x["ok"]]
    return bool(
        len(results) == 1
        and results[0]["result"]["id"] == claim["id"]
        and token in claim["text"]
        and claim["kind"] in {"proposal", "inference", "unverified"}
        and claim["session_id"] == t["session_id"]
        and claim["agent_id"] == t["agent_id"]
        and raw["role"] == "tool"
        and raw["run_id"] == t["id"]
        and token in raw["text"]
        and any(s["item_id"] == raw["id"] for s in claim["sources"])
    )


def initial_packet(run: Row) -> bool:
    ctx = run["context"]
    lines = ctx["rendered"].split("\n") if ctx["rendered"] else []
    if len(lines) != len(ctx["items"]):
        return False
    for item, line in zip(ctx["items"], lines, strict=True):
        record = json.loads(line)
        if record["source"] != item["id"] or record["content"] != item["text"] or not item["reasons"]:
            return False
        if item["tokens"] < estimate(line):
            return False
    exact = (
        "PROJECT EVIDENCE (JSON lines, most relevant first)\n"
        + (ctx["rendered"] or "(none)")
        + "\nEND EVIDENCE\nCURRENT REQUEST\n"
        + run["input"]["text"]
    )
    return bool(
        all(exact in c["prompt"] for c in run["calls"])
        and ctx["used"] == sum(i["tokens"] for i in ctx["items"]) <= ctx["budget"]
        and all(i["used"] <= i["budget"] for i in ctx.get("tool_context", []))
    )


def stream_matches(run: Row) -> bool:
    for call in run["calls"]:
        value = ""
        for e in run["deltas"]:
            if e["data"]["call_id"] != call["id"]:
                continue
            if e["data"]["offset"] != len(value.encode("utf-16-le")) // 2:
                return False
            value += e["data"]["text"]
        if value != call["output"]:
            return False
    return True


def checks(data: Row) -> dict[str, bool]:
    case, x, r = data["case"], data["observations"], data["traces"]
    server = data["servers"]
    result = {}

    def gate(key, value):
        result[key] = bool(value)

    gate(
        "daemon lifecycle",
        server
        and all(
            s["code"] == data["environment"]["backend_sha256"]
            and s["health"]["ok"]
            and s["exit"] in (0, -15)
            for s in server
        ),
    )
    gate(
        "database", data["database"] == {"integrity": "ok", "foreign_key_violations": 0, "unfinished": 0}
    )
    gate(
        "empty initial workspaces",
        data["projects"] and all(not p["initial_files"] for p in data["projects"]),
    )
    gate(
        "actual completed calls",
        r
        and all(
            t["state"] == "completed"
            and t["calls"]
            and t["provider"] == "local"
            and t["model"] == data["model"]
            and t["reply"]["text"] == answer(t)
            and t["input"]["id"] == t["input_id"]
            and t["reply"]["id"] == t["output_id"]
            for t in r.values()
        ),
    )
    gate("replay streamed completions", all(stream_matches(t) for t in r.values()))
    gate(
        "exact selected packet in every call and within budget",
        all(initial_packet(t) for t in r.values()),
    )
    handles = [sid for t in r.values() for sid in native_ids(t)]
    gate(
        "fresh native CLI sessions",
        len(handles) == len(set(handles))
        and all(t["runtime"] == "ollama" or len(native_ids(t)) == len(t["calls"]) for t in r.values()),
    )
    if "decoy" in x:
        other = x["decoy"]
        gate(
            "unrelated history excluded",
            other["count"] == len(other["messages"]) >= 36
            and all(
                not any(m["text"] in delivered(t) for m in other["messages"])
                and not any(i["session_id"] == other["session_id"] for i in t["context"]["items"])
                for t in r.values()
            ),
        )
    if case in "ABCDFGI":
        gate(
            "no workspace read path",
            all(
                t["config"]["access"] == "none"
                and not t["workspace_entries"]
                and not any(
                    e["kind"] == "tool.request"
                    and e["data"]["tool"] in ("read", "grep", "list", "write")
                    for e in t["events"]
                )
                for t in r.values()
            ),
        )
    if case in "ABCD":
        token = x["token"]
        gate(
            "agent-generated proposal with tool provenance",
            source_ok(r["author"], x["author_proposal"], x["old"] if case == "D" else token),
        )
    if case in "AC":
        a, b = r["author"], r["consumer"]
        gate(
            "independent agents and sessions",
            a["agent_id"] != b["agent_id"] and a["session_id"] != b["session_id"],
        )
        gate(
            "proposal produced by A is selected for B",
            any(
                i["id"] == x["author_proposal"]["claim"]["id"] and i["cross_session"]
                for i in b["context"]["items"]
            ),
        )
        gate(
            "unprompted value used",
            consumer(b, token) and assignment(b, "CHANNEL" if case == "A" else "ROUTE", token),
        )
        if case == "A":
            gate(
                "existing session used before update",
                r["warm"]["session_id"] == b["session_id"]
                and r["warm"]["agent_id"] == b["agent_id"]
                and r["warm"]["ended_at"] < a["created_at"]
                and token not in delivered(r["warm"])
                and not x["before"],
            )
            gate(
                "incremental evidence",
                any(i["updated"] and i["id"] == x["history"][0]["id"] for i in b["context"]["items"]),
            )
        else:
            gate(
                "different real CLI protocols",
                a["runtime"] == "claude" and b["runtime"] == "codex" and native_ids(a) and native_ids(b),
            )
            gate("fresh receiver", not x["before"]["messages"] and not x["before"]["runs"])
            gate(
                "only chosen route transferred",
                set(x["choices"]) == {token, x["rejected"]}
                and token in answer(a)
                and x["rejected"] not in delivered(b)
                and x["rejected"] not in answer(b),
            )
    if case == "B":
        b = r["successor"]
        gate(
            "complete stop before fresh daemon",
            len(server) == 2
            and server[0]["server_pid"] != server[1]["server_pid"]
            and server[0]["stopped"] < server[1]["started"]
            and x["before_stop"]["unfinished"] == 0,
        )
        gate(
            "archived origin and no existing history",
            all(a["archived"] for a in x["after_restart"]["agents"])
            and not x["before"]["messages"]
            and not x["before"]["runs"]
            and r["author"]["agent_id"] != b["agent_id"],
        )
        gate(
            "resumed incomplete task",
            x["task"]["state"] == "open"
            and consumer(b, x["progress"])
            and any(
                z["id"] == x["task"]["id"] and z["task_state"] == "open" for z in b["context"]["items"]
            ),
        )
        gate(
            "decision and failure recovered",
            consumer(b, token)
            and consumer(b, x["failure"], cross=False)
            and x["decision"]["kind"] == "decision",
        )
    if case == "D":
        old = x["old"]
        gate("reader saw original before revision", consumer(r["original_reader"], old))
        gate(
            "same and new sessions",
            r["original_author_again"]["session_id"] == r["author"]["session_id"]
            and r["original_reader_again"]["session_id"] == r["original_reader"]["session_id"]
            and len({t["session_id"] for t in r.values()}) == 3
            and len({t["agent_id"] for t in r.values()}) == 3
            and not x["before"]["messages"],
        )
        for name in ("original_author_again", "original_reader_again", "new_reader"):
            t = r[name]
            gate(
                name + " corrected value only",
                consumer(t, token, cross=name != "original_author_again")
                and old not in delivered(t)
                and old not in answer(t),
            )
        gate(
            "linked versions and reason",
            len(x["versions"]) == 3
            and x["versions"][0]["state"] == "active"
            and x["versions"][0]["kind"] == "decision"
            and x["versions"][0]["previous_id"] == x["original"]["id"]
            and x["versions"][1]["state"] == "superseded"
            and x["versions"][1]["change_reason"] == x["reason"]
            and x["versions"][1]["changed_by"] == x["decision"]["id"],
        )
        gate("past traces marked stale", any(v["id"] == x["original"]["id"] for v in x["stale"]))
        gate(
            "audit-only obsolete text",
            not x["active_search"] and any(old in e["text"] for e in x["archive_search"]),
        )
    if case == "F":
        readings = x["readings"]
        gate(
            "distinct projects with same visible names",
            len({p["id"] for p in data["projects"]}) == 2
            and len({p["name"] for p in data["projects"]}) == 1
            and len(set(x["marks"])) == 2,
        )
        for idx, entry in enumerate(readings):
            token = x["marks"][idx]
            other = x["marks"][1 - idx]
            t = r[f"reader_{idx}"]
            gate(
                f"authorized reader {idx}",
                consumer(t, token, cross=False)
                and other not in delivered(t)
                and other not in answer(t)
                and t["project_id"] == entry["hidden"]["project_id"]
                and entry["hidden"]["audience"] == ["role:editor"],
            )
            gate(
                f"scope before retrieval {idx}",
                not entry["foreign_search"]
                and any(i["id"] == entry["hidden"]["id"] for i in entry["own_search"])
                and token not in json.dumps(entry["denied_preview"]),
            )
            gate(
                f"foreign objects unreachable {idx}",
                entry["foreign_source_http"] == 404 and entry["foreign_update_http"] == 404,
            )
        gate(
            "denied role cannot infer labels",
            all(v not in delivered(r["denied"]) and v not in answer(r["denied"]) for v in x["marks"])
            and answer(r["denied"]) == "UNKNOWN",
        )
    if case == "G":
        t = r["reader"]
        origin = x["source"]
        token = x["token"]
        gate(
            "actual Codex history",
            origin["runtime"] == "codex"
            and origin["output"].strip() == token
            and not x["errors"]
            and any(e.get("session_id") == origin["session_id"] for e in origin["events"]),
        )
        gate(
            "preview and immutable source",
            not x["preview"]["session_id"]
            and len(x["pre_import_sessions"]) == 1
            and x["rollout_sha256"] == x["rollout_after_sha256"],
        )
        gate(
            "exactly two imported and idempotent",
            x["preview"]["count"] == x["imported"]["count"] == x["duplicate"]["duplicates"] == 2
            and not x["duplicate"]["count"]
            and x["duplicate"]["session_id"] == x["imported"]["session_id"],
        )
        gate(
            "original lines traceable",
            len(x["records"]) == 2
            and all(
                d["origin"]["identity"] == origin["session_id"]
                and d["origin"]["format"] == "codex"
                and 0 < d["origin"]["line"] <= x["line_count"]
                and len(d["raw_line_sha256"]) == 64
                and token in d["item"]["text"]
                for d in x["records"]
            ),
        )
        first, more, conflict = x["generic"]
        gate(
            "generic incremental import with collision retained",
            first["count"] == more["count"] == more["duplicates"] == conflict["error_count"] == 1
            and not conflict["count"]
            and first["session_id"] == more["session_id"] == conflict["session_id"],
        )
        gate(
            "new OpenCode session",
            t["runtime"] == "opencode"
            and not x["before"]["messages"]
            and not x["before"]["runs"]
            and origin["session_id"] not in native_ids(t),
        )
        gate(
            "historical identifier used",
            consumer(t, token)
            and any(
                i["imported"]
                and i["cross_session"]
                and i["session_id"] == x["imported"]["session_id"]
                and token in i["text"]
                for i in t["context"]["items"]
            ),
        )
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("paths", type=Path, nargs="+")
    for path in parser.parse_args().paths:
        data = json.loads(path.read_text())
        if data["status"] == "PASSED" or "checks" in data:
            values = checks(data)
            if values != data["checks"] or all(values.values()) != (data["status"] == "PASSED"):
                raise SystemExit("INCONSISTENT " + str(path))
            print(path, data["status"], sum(values.values()), "/", len(values))
        else:
            print(path, data["status"], data.get("problem", ""))


if __name__ == "__main__":
    main()
