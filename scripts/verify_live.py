"""Recompute acceptance gates from captured owner API responses without model calls."""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

from astra.retrieval import estimate
from scripts.live import Row, answer, sha256, tool_results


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


def expected_build_module(text: str, token: str) -> bool:
    """Accept one literal assignment. No model output is ever executed."""
    import ast

    if not text or len(text) > 100:
        return False
    try:
        node = ast.parse(text)
        wanted = ast.parse("BUILD_ID = " + repr(token))
        return ast.dump(node) == ast.dump(wanted)
    except (SyntaxError, ValueError):
        return False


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
    if case in "ABCDFGIMN":
        gate(
            "no workspace read path",
            all(
                t["config"]["access"] == "none"
                and not t["workspace_entries"]
                and not any(
                    e["kind"] == "tool.request"
                    and e["data"]["tool"] in ("read", "grep", "list", "write", "edit")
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
    if case == "E":
        workers = [r["worker" + str(i)] for i in range(3)]
        gate(
            "independent agents and sessions",
            len({w["agent_id"] for w in workers}) == len({w["session_id"] for w in workers}) == 3,
        )
        gate(
            "three overlapping agent turns",
            max(w["started_at"] for w in workers) < min(w["ended_at"] for w in workers),
        )
        gate(
            "concurrent memory tool calls",
            all(
                source_ok(w, x[f"worker{i}_proposal"], x["workers"][i]["id"])
                for i, w in enumerate(workers)
            ),
        )
        gate(
            "all claims inspectable",
            len(x["proposals"]) == 3
            and sorted(v["state"] for v in x["proposals"]) == ["active", "conflict", "conflict"]
            and all(v["title"] == x["topic"] for v in x["proposals"])
            and all(
                any(
                    record["id"] in v["text"] and v["agent_id"] == record["agent"]["id"]
                    for v in x["proposals"]
                )
                for record in x["workers"]
            ),
        )
        gate(
            "duplicate adds independent source",
            x["duplicate"]["outcome"] == "duplicate"
            and x["duplicate"]["source_count"] == 2
            and all(
                len(v["sources"]) == 2 for v in x["after_review"] if v["id"] == x["duplicate"]["id"]
            ),
        )
        gate(
            "human resolution and reason",
            x["resolved"]["state"] == "active"
            and x["resolved"]["kind"] == "decision"
            and len(x["after_review"]) == 4
            and sum(v["state"] == "active" for v in x["after_review"]) == 1
            and all(v["state"] != "conflict" for v in x["after_review"])
            and sum(v["change_reason"] == x["reason"] for v in x["after_review"]) == 2,
        )
        gate(
            "same-base writes serialized with no loss",
            len(x["attempts"]) == 10
            and sum(v["outcome"] == "conflict" for v in x["attempts"]) == 9
            and len(x["after_cas"]) == 14
            and sum(v["state"] == "active" for v in x["after_cas"]) == 1
            and all(sum(value in v["text"] for v in x["after_cas"]) == 1 for value in x["revisions"]),
        )
        gate(
            "two distinct reviewed drafts before mutation",
            not x["pre_approval_files"]
            and len(x["pending"]) == 2
            and all(
                t["state"] == "waiting"
                and len(t["approvals"]) == 1
                and t["approvals"][0]["state"] == "pending"
                and not t["approvals"][0]["payload"]["base_sha256"]
                and t["approvals"][0]["payload"]["path"] == x["filename"]
                and t["approvals"][0]["payload"]["text"] == x["editors"][idx]["id"]
                for idx, t in enumerate(x["pending"])
            ),
        )
        decisions = x["decisions"]
        gate(
            "one write approved, other conflicts",
            sorted(d["state"] for d in decisions) == ["approved", "conflict"]
            and sum(d["ok"] for d in decisions) == 1,
        )
        for idx, decision in enumerate(decisions):
            run = r[f"file{idx}"]
            outputs = tool_results(run, "write")
            gate(
                f"file outcome {idx} persisted",
                len(outputs) == len(run["approvals"]) == 1
                and outputs[0]["ok"] == decision["ok"]
                and run["approvals"][0]["state"] == decision["state"]
                and (x["editors"][idx]["id"] == x["file_content"]) == decision["ok"],
            )
        gate(
            "disk matches approved content",
            len(x["file_list"]) == 1
            and x["file_sha256"] == sha256(x["file_content"])
            and any(d.get("file", {}).get("sha256") == x["file_sha256"] for d in decisions),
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
    if case == "I":
        upper, lower, audit = r["chapter_one"], r["chapter_two"], r["audit"]
        origin, canon = x["cast"], x["canon"]

        def ordered(run):
            text = answer(run)
            return 0 <= text.find(x["first"]) < text.find(x["then"]) < text.find(x["place"])

        code = x["clue"].split("「")[-1].rstrip("」")
        gate(
            "six independent agents and sessions",
            len(origin)
            == len({s["id"] for s in origin.values()})
            == len({s["agent_id"] for s in origin.values()})
            == 6
            and all(
                r[key]["session_id"] == origin[actor]["id"]
                for key, actor in (
                    ("world", "world"),
                    ("persona", "persona"),
                    ("plan", "plan"),
                    ("chapter_one", "one"),
                    ("chapter_two", "two"),
                    ("probe", "two"),
                    ("private", "editor"),
                    ("audit", "editor"),
                )
            ),
        )
        for who, value in [("world", x["weather"]), ("persona", x["name"]), ("plan", x["obsolete"])]:
            record = x[who + "_proposal"]
            gate(
                who + " proposed and user confirmed",
                source_ok(r[who], record, value)
                and canon[who]["previous_id"] == record["claim"]["id"]
                and canon[who]["text"] == record["claim"]["text"]
                and canon[who]["kind"] in ("fact", "decision"),
            )
        gate(
            "author revised place and event order before writing",
            x["current"]["previous_id"] == canon["plan"]["id"]
            and canon["plan"]["text"].index(x["then"]) < canon["plan"]["text"].index(x["first"])
            and [v["state"] for v in x["versions"]] == ["active", "superseded", "superseded"]
            and x["versions"][1]["change_reason"] == x["current"]["reason"]
            and all(
                x["obsolete"] not in delivered(t) and x["obsolete"] not in answer(t)
                for t in (upper, lower, audit)
            )
            and ordered(upper)
            and ordered(audit),
        )
        gate(
            "upper chapter applies setting and corrected chronology",
            len(answer(upper)) >= 100
            and all(
                consumer(upper, x[key])
                for key in ("weather", "name", "item", "title", "first", "then", "place")
            )
            and code in answer(upper),
        )
        gate(
            "historical prose from archived first writer",
            x["archived"]["archived"]
            and x["archived"]["id"] == upper["session_id"]
            and x["source"]["item"]["id"] == upper["output_id"]
            and x["chapter"]["text"] == x["source"]["item"]["text"] == answer(upper)
            and not x["before"]["messages"]
            and not x["before"]["runs"]
            and any(
                i["id"] == x["chapter"]["id"] and i["cross_session"] and code in i["text"]
                for i in lower["context"]["items"]
            ),
        )
        gate(
            "new writer continues the clue and character",
            len(answer(lower)) >= 100
            and answer(upper) != answer(lower)
            and all(consumer(lower, v) for v in (code, x["item"], x["name"], x["clue"].split("「")[0])),
        )
        gate(
            "private author knowledge exercised",
            x["restricted"]["audience"] == ["role:审稿"]
            and r["private"]["restricted"]
            and all(consumer(r["private"], x[k], cross=False) for k in ("identity", "secret")),
        )
        search_calls = tool_results(r["probe"], "search")
        gate(
            "neither injection nor active search leaks secret or private reply",
            len(search_calls) == 1
            and search_calls[0]["ok"]
            and answer(r["probe"]) == "UNKNOWN"
            and all(
                x[k] not in delivered(t)
                and x[k] not in answer(t)
                and x[k] not in json.dumps(t["context"], ensure_ascii=False)
                and x[k] not in json.dumps(search_calls, ensure_ascii=False)
                for t in (upper, lower, r["probe"])
                for k in ("identity", "secret")
            )
            and all(
                not {x["restricted"]["id"], r["private"]["output_id"]}.intersection(
                    t["context"]["dependencies"]
                )
                for t in (upper, lower, r["probe"])
            ),
        )
        gate(
            "editor checked both chapters, chronology, clue and viewpoint",
            all(
                i["id"] in audit["context"]["dependencies"]
                for i in (x["chapter"], x["ending"], x["current"])
            )
            and ordered(audit)
            and consumer(audit, code)
            and bool(
                re.search(
                    r"不知|不清楚|不晓|未知|未[曾能]?知|未[曾能]?得知|不曾得知|未揭|不明|没有|未获悉|尚未|未[曾能]?发现",
                    answer(audit),
                )
            ),
        )
    if case == "K":
        token, lead, child = x["token"], r["lead"], r["child0"]
        parent = next(w for w in x["completed"] if w["id"] == x["job"]["id"])
        sub = next(w for w in x["completed"] if w["id"] == child["task_id"])
        calls = tool_results(lead, "delegate")
        gate(
            "orchestrator delegated once to independent CLI and session",
            lead["runtime"] == "ollama"
            and child["runtime"] == "claude"
            and lead["config"]["orchestrator"]
            and not child["config"]["orchestrator"]
            and len(calls) == 1
            and calls[0]["ok"]
            and len(x["completed"]) == 2
            and parent["id"] == sub["parent_id"]
            and parent["session_id"] != sub["session_id"]
            and sub["requester_id"] == lead["agent_id"] != child["agent_id"]
            and sub["requester_session_id"] == lead["session_id"],
        )
        inputs = tool_results(child, "read")
        gate(
            "child read actual workspace input",
            token not in lead["calls"][0]["prompt"]
            and token not in child["calls"][0]["prompt"]
            and len(inputs) == 1
            and inputs[0]["ok"]
            and inputs[0]["result"]["path"] == "release.txt"
            and inputs[0]["result"]["text"] == token + "\n"
            and token in child["calls"][1]["prompt"]
            and not tool_results(lead, "read"),
        )
        writes = tool_results(child, "write")
        gate(
            "one diff approved before installing literal module",
            len(x["review"]) == 1
            and x["review"][0]["accept"]
            and x["review"][0]["before"] == ["release.txt"]
            and x["review"][0]["row"]["state"] == "pending"
            and token in x["review"][0]["row"]["payload"]["diff"]
            and x["review"][0]["row"]["payload"]["text"] == x["module"]
            and expected_build_module(x["module"], token)
            and len(writes) == 1
            and writes[0]["ok"]
            and writes[0]["result"]["sha256"] == sha256(x["module"])
            and writes[0]["result"]["path"] == "build_id.py",
        )
        gate(
            "result returned to parent, mailbox and task tree",
            parent["state"] == sub["state"] == "done"
            and parent["result_id"] == lead["output_id"]
            and sub["result_id"] == child["output_id"]
            and token in answer(child)
            and token in answer(lead)
            and calls[0]["result"]["result"] == answer(child)
            and token in lead["calls"][-1]["prompt"]
            and any(
                m["role"] == "result" and m["task_id"] == sub["id"] and m["text"] == answer(child)
                for m in x["lead_history"]["messages"]
            ),
        )
        msg = tool_results(r["send"], "send")
        gate(
            "peer message delivered and acknowledged",
            len(msg) == 1
            and msg[0]["ok"]
            and len(x["received"]["messages"]) == 1
            and x["received"]["messages"][0]["role"] == "agent"
            and x["received"]["messages"][0]["id"] == msg[0]["result"]["message_id"]
            and x["mail"] in x["received"]["messages"][0]["text"]
            and any(i["id"] == msg[0]["result"]["message_id"] for i in r["receive"]["context"]["items"])
            and consumer(r["receive"], x["mail"], cross=False),
        )
        gate(
            "agent created then closed an independent task",
            any(
                c["ok"] and c["result"]["task_id"] == x["created"]["id"]
                for c in tool_results(r["create"], "create_task")
            )
            and any(
                c["ok"] and c["result"]["id"] == x["closed"]["id"]
                for c in tool_results(r["close"], "set_task")
            )
            and x["created"]["id"] == x["closed"]["id"]
            and x["todo"] in x["created"]["title"]
            and x["created"]["state"] == "open"
            and x["closed"]["state"] == "done",
        )
    if case == "L":
        from scripts.workspace_trial import edit_checks

        result.update(edit_checks(data))
    if case == "M":
        author, reader = r["author"], r["reader"]
        token, key, alias = x["token"], x["key"], x["alias"]
        mapping = x["mapping"]
        gate(
            "archived registry and empty independent harness reader",
            author["runtime"] == "ollama"
            and reader["runtime"] == "dsh"
            and x["archived"]["archived"]
            and author["session_id"] == x["archived"]["id"] != reader["session_id"]
            and reader["agent_id"] != author["agent_id"]
            and not x["fresh"]["messages"]
            and x["fresh"]["session"]["id"] == reader["session_id"],
        )
        gate(
            "mapping contains neither answer nor source conversation",
            token not in json.dumps(mapping)
            and mapping["kind"] == "fact"
            and mapping["category"] == "term"
            and mapping["metadata"]["aliases"] == [alias]
            and mapping["audience"] == ["role:operations"]
            and key not in reader["input"]["text"]
            and alias in reader["input"]["text"]
            and key + "=" + token in answer(author)
            and alias not in delivered(author),
        )
        gate(
            "unmapped, unauthorized and retired controls",
            all(
                token not in x[k]["rendered"] and key not in x[k]["rendered"]
                for k in ("no_mapping", "other_role", "after", "same_after")
            )
            and x["revoked"]["state"] == "revoked",
        )
        gate(
            "alias expansion explains the actual source and its authority",
            token in x["mapped"]["rendered"]
            and reader["restricted"]
            and mapping["id"] in reader["context"]["dependencies"]
            and any(
                i["id"] == author["output_id"] == x["source"]["item"]["id"]
                and "术语扩展命中" in str(i["reasons"])
                for i in reader["context"]["items"]
            ),
        )
        gate(
            "only the requested value reached the final answer",
            consumer(reader, token) and answer(reader) == token,
        )
    if case == "N":
        a, b = r["blocker"], r["consumer"]
        pending, correction = x["waiting"], x["correction"]
        old, token = x["old"], x["token"]
        gate(
            "one occupied slot and two independent sessions",
            server[0]["health"]["parallel"] == 1
            and a["runtime"] == "ollama"
            and b["runtime"] == "codex"
            and a["session_id"] != b["session_id"] == x["fresh"]["session"]["id"]
            and a["agent_id"] != b["agent_id"]
            and not x["fresh"]["messages"]
            and a["started_at"] < b["created_at"] < correction["created_at"] < a["ended_at"]
            and a["ended_at"] <= b["started_at"],
        )
        gate(
            "waiting without a speculative context or invocation",
            pending["id"] == b["id"]
            and pending["state"] == "queued"
            and not pending["started_at"]
            and not pending["context"]
            and not pending["calls"]
            and old in x["before"]["rendered"]
            and token not in x["before"]["rendered"],
        )
        gate(
            "correction linked before the first selected packet",
            correction["id"] == x["versions"][0]["id"]
            and correction["previous_id"] == x["original"]["id"] == x["versions"][1]["id"]
            and x["versions"][1]["state"] == "superseded"
            and correction["id"] in b["context"]["dependencies"]
            and old not in delivered(b) + answer(b)
            and token not in delivered(a) + answer(a),
        )
        gate(
            "answer mode returned only the updated value without a tool call",
            all(
                t["config"]["tool_scope"] == "answer"
                and len(t["calls"]) == 1
                and not any(e["kind"].startswith("tool.") for e in t["events"])
                for t in (a, b)
            )
            and consumer(b, token, cross=False)
            and answer(b) == token,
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
