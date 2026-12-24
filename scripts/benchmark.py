"""Measure Astra's actual retrieval and prompt-construction path on synthetic local histories.

Run from the repository root with .venv/bin/python -m scripts.benchmark.
This benchmark does not invoke a model. See docs/PERFORMANCE.md for the preregistered gates.
"""

from __future__ import annotations

import argparse
import json
import math
import platform
import random
import secrets
import sqlite3
import statistics
import subprocess
import sys
import tempfile
import time
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

from astra import history, importers, memory, projects, protocol, retrieval, runs, tasks
from astra.db import Database, Row, encode, get, now
from astra.items import digest, normalize, tokens

BUDGET = 1024
SIZES = (1200, 12_000)
REPLAYS = 3
ARCHIVES = 24
GATES = {
    "recall": 0.95,
    "recall_at_5": 0.90,
    "subgroup_recall_at_5": 0.80,
    "top1": 0.75,
    "warm_p95_ms": 250.0,
    "integrity_failures": 0,
}
# Each topic combines an entity and a subject. Neither word is sufficient to
# distinguish the target from intentionally overlapping background material.
ENTITIES = {
    "zh": "鹿鸣 岚江 砚池 松浦 秋池 青禾 北辰 星礁 月港 暮原 铜雀 银杉 望海 春山 沉舟 城南 云渡 清源 古城 轻舟 柚木 远星 赤霞 海崖".split(),
    "en": "Cedar Elm Sparrow Beech Quartz Ember Cinder Winter Maple Flint Bramble Petrel Alder Lynx Reed Clover Opal Willow Harbor Juniper Alderwood Orchid Bison Lark".split(),
}
SUBJECTS = {
    "zh": "访问审计 人物年表 帐号恢复 场景编排 版本清单 缓存回收 故事视角 章节引用 账单汇总 船队调度 路线规划 邮件迁移".split(),
    "en": [
        "access review",
        "plot timeline",
        "account recovery",
        "scene order",
        "release manifest",
        "cache cleanup",
        "narrative voice",
        "chapter references",
        "invoice summary",
        "fleet dispatch",
        "route planner",
        "mail migration",
    ],
}
INQUIRIES = {
    "zh": {
        "decision": "请查一下{topic}目前生效的决策，采用了哪项方案？",
        "history": "{topic}上次失败的原因是什么？查一下历史记录。",
        "task": "{topic}还剩什么未完成的任务？",
        "combined": "继续{topic}，找回已确认的决策、失败原因和未完成的任务。",
    },
    "en": {
        "decision": "Which decision is currently approved for {topic}?",
        "history": "Why did {topic} fail last time? Recover the failure notes.",
        "task": "What unfinished task remains for {topic}?",
        "combined": "Resume {topic}. Recover the approved decision, failure notes and unfinished task.",
    },
}
NOISE = {
    "zh": [
        "编目员核对旧插图的来源，将图号录入索引。",
        "气象站记录云底高度，校准风向标，校准批次已归档。",
        "搜索控件在窄屏换行，调整边距后通过视觉复核。",
        "排练室需要两张折叠桌，备忘单已发给值班员。",
        "周报中未完成的任务及上次失败原因另行安排复盘。",
        "已确认展厅布光决策并整理备份清单。",
    ],
    "en": [
        "The curator indexed older illustrations and checked the catalogue proofs.",
        "The weather station archived its wind vane calibration batch.",
        "The search control wrapped on narrow screens. Adjusting padding fixed it.",
        "The rehearsal room needs two folding tables. The caretaker has a note.",
        "The weekly report tracks an unfinished task with failure notes.",
        "The lighting decision was approved in an earlier exhibition review.",
    ],
}
FAMILIES = ("decision", "history", "task", "combined")
PARAPHRASES = {
    "zh": ("撤单返款时应当参考哪份规定？", "退货补偿周期对应的政策编号为"),
    "en": (
        "Which signal identifier belongs to the coastal tower?",
        "The lighthouse beacon calibration code is",
    ),
}


def marker(rng: random.Random) -> str:
    return f"{rng.getrandbits(72):018x}"


@dataclass
class Case:
    lang: str
    family: str
    entity: str
    subject: str
    question: str
    values: dict[str, str]
    session_id: str = ""
    relevant: dict[str, Row] = field(default_factory=dict)
    forbidden: list[Row] = field(default_factory=list)

    @property
    def topic(self) -> str:
        return f"{self.entity} {self.subject}"

    @property
    def label(self) -> str:
        return f"{self.lang}/{self.family}/{self.entity}"

    @property
    def sources(self) -> tuple[str, ...]:
        return FAMILIES[:3] if self.family == "combined" else (self.family,)


def make_cases(seed: int) -> list[Case]:
    rng = random.Random(seed)
    cases = []
    for lang in ("zh", "en"):
        names = rng.sample(ENTITIES[lang], 16)
        for i, entity in enumerate(names):
            family = FAMILIES[i % 4]
            subject = rng.choice(SUBJECTS[lang])
            question = INQUIRIES[lang][family].format(topic=f"{entity} {subject}")
            fields = (
                "decision",
                "history",
                "task",
                "superseded",
                "expired",
                "revoked",
                "private",
                "conflict",
            )
            cases.append(Case(lang, family, entity, subject, question, {k: marker(rng) for k in fields}))
    return cases


def record(case: Case, part: str) -> str:
    zh = case.lang == "zh"
    if part == "history":
        label = (
            "上次失败原因是时区偏移，故障审计编号"
            if zh
            else "Failure notes. A timezone offset caused the fault. Incident"
        )
    elif part == "task":
        label = (
            "未完成的任务是核对交接日期，工作单号"
            if zh
            else "Unfinished task. Check handover date. Ticket"
        )
    else:
        label = "已确认的决策采用方案" if zh else "The approved decision selected revision"
    return f"{case.topic} · {label} {case.values[part]}"


def corpus(seed: int, cases: list[Case], size: int) -> tuple[list[Row], dict[str, int]]:
    rng = random.Random(seed + 1)
    rows = []
    kinds = Counter()

    def add(kind: str, text: str, key: str = ""):
        n = len(rows)
        rows.append(
            {
                "id": key or f"n{n}",
                "role": rng.choice(("user", "assistant", "tool")),
                "text": text,
                "timestamp": (datetime(2025, 1, 1, tzinfo=UTC) + timedelta(minutes=n)).isoformat(),
            }
        )
        kinds[kind] += 1

    for lang, (_, statement) in PARAPHRASES.items():
        add("paraphrase_target", statement + " " + marker(rng), "paraphrase/" + lang)
    for case in cases:
        if "history" in case.sources:
            add("historical_target", record(case, "history"), case.label + "/history")
        if "decision" in case.sources:
            for part in ("superseded", "decision"):
                add("version_source", record(case, part), case.label + "/" + part)
    while len(rows) < size:
        case = rng.choice(cases)
        lang = case.lang
        i = len(rows)
        extra = marker(rng)
        other = rng.choice([x for x in SUBJECTS[lang] if x != case.subject])
        roll = rng.random()
        if roll < 0.40:
            add("background", f"{rng.choice(NOISE[lang])} {extra}")
        elif roll < 0.55:
            # Identical text under distinct external IDs, not just replayed rows
            # which would vanish during import.
            add("duplicate_body", f"{case.entity} {NOISE[lang][2]}")
        elif roll < 0.75:
            suffix = "未完成的任务。" if lang == "zh" else "Unfinished task."
            add("other_subject", f"{case.entity} {other} · {suffix} {NOISE[lang][i % 4]} {extra}")
        elif roll < 0.90:
            suffix = "上次失败原因已归档。" if lang == "zh" else "Failure notes archived."
            add(
                "other_entity",
                f"{rng.choice(('蓝湾', '初雪', '林下') if lang == 'zh' else ('Acacia', 'Coral', 'Briar'))} {case.subject} · {suffix} {extra}",
            )
        else:
            add("same_topic_tangent", f"{case.topic} · {NOISE[lang][i % 4]} {extra}")
    rng.shuffle(rows)
    return rows, dict(kinds)


def metadata(c, pid: str, item: str, value: str) -> Row:
    row = get(c, "items", pid, item)
    origin = c.execute(
        """SELECT x.external_id,x.line,f.filename FROM imported_records x
                  JOIN imports f ON x.import_id=f.id WHERE x.item_id=? AND f.project_id=?""",
        (item, pid),
    ).fetchone()
    return {
        "id": item,
        "value": value,
        "session_id": row["session_id"],
        "title": row["title"],
        "text": row["text"],
        "origin": origin,
    }


def make_dataset(db: Database, seed: int, size: int) -> tuple[str, list[Case], Row]:
    cases = make_cases(seed)
    rows, kinds = corpus(seed, cases, size)
    with db.tx(write=True) as c:
        pid = projects.create_project(c, db.home, projects.ProjectInput(name="Local scale trial"))["id"]
        reader = projects.save_agent(
            c, pid, projects.AgentInput(name="Observer", role="reviewer", budget=BUDGET, access="none")
        )
        writer = projects.save_agent(
            c, pid, projects.AgentInput(name="Planner", role="planner", access="none")
        )
        for case in cases:
            case.session_id = projects.create_session(c, pid, reader["id"], "New inspection")["id"]
        for case in cases:
            # Use actual expiry and production expiry handling; no clock patch.
            cutoff = datetime.now(UTC) + timedelta(milliseconds=350)
            old = memory.remember(
                c,
                pid,
                key=case.topic + " · trial",
                text=record(case, "expired"),
                kind="decision",
                expires_at=cutoff.isoformat(),
            )
            case.forbidden.append({"id": old["id"], "state": "expired", "value": case.values["expired"]})
    started = time.perf_counter()
    source_ids = {}
    imports = []
    for ix in range(ARCHIVES):
        batch = rows[ix::ARCHIVES]
        name = f"archive-{ix + 1}.json"
        data = encode({"id": name, "title": f"Review {ix + 1}", "messages": batch})
        parsed = importers.parse_history(data, "generic")
        with db.tx(write=True) as c:
            result = history.ingest(c, pid, parsed, name)
            if result["count"] != len(batch) or result["error_count"]:
                raise RuntimeError(f"Unexpected import result {result}")
            projects.set_archived(c, pid, "sessions", result["session_id"], True)
            imports.append(
                {
                    "filename": name,
                    "rows": result["count"],
                    "session_id": result["session_id"],
                    "sha256": digest(data),
                }
            )
            source_ids.update(
                {
                    row["external_id"]: row["item_id"]
                    for row in c.execute(
                        """
                SELECT r.external_id,r.item_id FROM imported_records r JOIN items i ON i.id=r.item_id
                WHERE i.session_id=? AND r.external_id LIKE '%/%'""",
                        (result["session_id"],),
                    )
                }
            )
    elapsed = (time.perf_counter() - started) * 1000
    remaining = (cutoff - datetime.now(UTC)).total_seconds()
    if remaining > 0:
        time.sleep(remaining + 0.002)
    with db.tx(write=True) as c:
        memory.expire(c, pid)
        for case in cases:
            if "history" in case.sources:
                item = source_ids[case.label + "/history"]
                case.relevant["history"] = metadata(c, pid, item, case.values["history"])
            if "task" in case.sources:
                work = tasks.create_task(
                    c,
                    pid,
                    title=case.topic + (" · 任务" if case.lang == "zh" else " · task"),
                    text=record(case, "task"),
                    agent_id=writer["id"],
                )
                case.relevant["task"] = metadata(c, pid, work["id"], case.values["task"])
            if "decision" in case.sources:
                key = case.topic + (" · 决策" if case.lang == "zh" else " · decision")
                old = memory.remember(
                    c,
                    pid,
                    key=key,
                    text=record(case, "superseded"),
                    kind="decision",
                    source_id=source_ids[case.label + "/superseded"],
                )
                active = memory.remember(
                    c,
                    pid,
                    key=key,
                    text=record(case, "decision"),
                    kind="decision",
                    expected_id=old["id"],
                    source_id=source_ids[case.label + "/decision"],
                    reason="Owner revision",
                )
                conflict = memory.remember(
                    c, pid, key=key, text=record(case, "conflict"), kind="proposal"
                )
                case.forbidden.extend(
                    [
                        {"id": old["id"], "state": "superseded", "value": case.values["superseded"]},
                        {"id": conflict["id"], "state": "conflict", "value": case.values["conflict"]},
                    ]
                )
                case.relevant["decision"] = metadata(c, pid, active["id"], case.values["decision"])
                case.relevant["decision"]["source"] = metadata(
                    c, pid, source_ids[case.label + "/decision"], case.values["decision"]
                )
            for state in ("private", "revoked"):
                entry = memory.remember(
                    c,
                    pid,
                    key=case.topic + " · " + state,
                    text=record(case, state),
                    kind="decision",
                    audience=["role:planner"] if state == "private" else [],
                )
                if state == "revoked":
                    memory.revoke(c, pid, entry["id"], "Withdrawn")
                case.forbidden.append({"id": entry["id"], "state": state, "value": case.values[state]})
        for case in cases:
            for item in case.forbidden:
                state = get(c, "knowledge", pid, item["id"])["state"]
                if state != ("active" if item["state"] == "private" else item["state"]):
                    raise RuntimeError(f"Invalid control state {state}")
        stats = c.execute(
            """SELECT COUNT(*) n, COUNT(DISTINCT text) unique_bodies FROM items
                       WHERE project_id=? AND type='message'""",
            (pid,),
        ).fetchone()
        if stats["n"] != size:
            raise RuntimeError(f"Expected {size} messages, got {stats}")
        controls = []
        for lang, (question, _) in PARAPHRASES.items():
            sid = projects.create_session(c, pid, reader["id"], "Alternative wording")["id"]
            item = source_ids["paraphrase/" + lang]
            body = get(c, "items", pid, item)["text"]
            if set(tokens(question, query=True)) & set(tokens(body)):
                raise RuntimeError("Paraphrase shares source vocabulary")
            controls.append(
                {
                    "question": question,
                    "session_id": sid,
                    "target": metadata(c, pid, item, body.split()[-1]),
                }
            )
        states = {
            r["state"]: r["n"]
            for r in c.execute(
                "SELECT state,count(*) n FROM knowledge WHERE project_id=? GROUP BY state", (pid,)
            )
        }
        total = c.execute("SELECT COUNT(*) n FROM items WHERE project_id=?", (pid,)).fetchone()["n"]
    return (
        pid,
        cases,
        {
            "total_items": total,
            "messages": size,
            "distinct_bodies": stats["unique_bodies"],
            "knowledge_states": states,
            "mix": kinds,
            "archives": imports,
            "open_tasks": sum("task" in x.sources for x in cases),
            "import_ms": round(elapsed, 3),
            "project_id": pid,
            "reader_id": reader["id"],
            "writer_id": writer["id"],
            "database_bytes": db.file.stat().st_size,
            "paraphrases": controls,
        },
    )


def assemble(db: Database, pid: str, sid: str, question: str) -> tuple[float, Row, str, str]:
    """A real run up to the model boundary. Roll back to the pre-run snapshot."""
    started = time.perf_counter_ns()
    c = db.connect()
    try:
        c.execute("BEGIN IMMEDIATE")
        row = runs.queue(c, pid, sid, question)
        _, agent, ctx, text, _ = runs.start(c, pid, row["id"])
        prompt = protocol.build_prompt(agent, ctx, text, [])
        elapsed = (time.perf_counter_ns() - started) / 1_000_000
        persisted = get(c, "runs", pid, row["id"])
        if json.loads(persisted["context"]) != ctx:
            raise RuntimeError("Inspector snapshot differs from prompt input")
        return round(elapsed, 3), ctx, prompt, row["id"]
    finally:
        c.rollback()
        c.close()


def evaluate(case: Case, ctx: Row, prompt: str, banned: list[Row]) -> Row:
    issues = []
    rendered = ctx["rendered"]
    packet = [json.loads(line) for line in rendered.splitlines()]
    selected = ctx["items"]
    if rendered not in prompt:
        issues.append("prompt_missing_packet")
    if [i["source"] for i in packet] != [i["id"] for i in selected] or [
        i["content"] for i in packet
    ] != [i["text"] for i in selected]:
        issues.append("prompt_or_trace_mismatch")
    if ctx["used"] != retrieval.estimate(rendered) or not 0 <= ctx["used"] <= ctx["budget"] == BUDGET:
        issues.append("budget")
    if len({normalize(i["content"]) for i in packet}) != len(packet):
        issues.append("duplicate_body")
    for item in banned:
        if item["value"] in prompt or item["id"] in prompt:
            issues.append("leak:" + item["state"] + ":" + item["id"])
    if any(i.get("audience") or i["session_id"] == case.session_id for i in selected):
        issues.append("audience_or_same_session")
    ranks = {}
    for name, gold in case.relevant.items():
        if gold["value"] in case.question or gold["id"] in case.question:
            issues.append("answer_in_query")
        if gold["value"] in prompt.replace(rendered, ""):
            issues.append("answer_outside_evidence")
        for i, line in enumerate(packet, 1):
            if gold["id"] == line["source"] and gold["value"] in line["content"]:
                ranks[name] = i
                if (
                    not selected[i - 1]["cross_session"]
                    or gold["session_id"] != selected[i - 1]["session_id"]
                ):
                    issues.append("incorrect_origin")
                break
        else:
            ranks[name] = None
    return {"ranks": ranks, "issues": issues, "used": ctx["used"], "count": len(packet)}


def latency(samples: list[float]) -> Row:
    ordered = sorted(samples)
    return {
        "count": len(ordered),
        "p50_ms": round(statistics.median(ordered), 3),
        "p95_ms": ordered[math.ceil(0.95 * len(ordered)) - 1],
        "max_ms": ordered[-1],
    }


def summarize(results: list[Row]) -> Row:
    ranks = [list(result["ranks"].values()) for result in results]

    def recall(rs, max_rank):
        return sum(p is not None and p <= max_rank for p in rs) / len(rs)

    return {
        "queries": len(results),
        "recall": statistics.mean(recall(rs, math.inf) for rs in ranks),
        "recall_at_5": statistics.mean(recall(rs, 5) for rs in ranks),
        "top1": statistics.mean(1 in rs for rs in ranks),
        "all_targets": statistics.mean(None not in rs for rs in ranks),
        "integrity_failures": sum(bool(r["issues"]) for r in results),
    }


def status(metrics: Row) -> list[str]:
    failures = []
    for metric in ("recall", "recall_at_5", "top1"):
        if metrics["total"][metric] < GATES[metric]:
            failures.append(metric)
    for group_name, group in metrics["by_group"].items():
        if group["recall_at_5"] < GATES["subgroup_recall_at_5"]:
            failures.append(group_name + ".recall_at_5")
    if metrics["warm"]["p95_ms"] > GATES["warm_p95_ms"]:
        failures.append("warm_p95_ms")
    if metrics["total"]["integrity_failures"] > GATES["integrity_failures"]:
        failures.append("integrity")
    return failures


def trial(seed: int, size: int) -> Row:
    with tempfile.TemporaryDirectory(prefix="astra-benchmark-") as root:
        db = Database(Path(root))
        pid, cases, dataset = make_dataset(db, seed, size)
        print(f"Imported {size} rows in {dataset['import_ms']} ms.", flush=True)
        rng = random.Random(seed + 2)
        banned = [item for case in cases for item in case.forbidden]
        samples = []
        queries = {}
        for pass_number in range(REPLAYS + 1):
            rng.shuffle(cases)
            for case in cases:
                elapsed, ctx, prompt, rid = assemble(db, pid, case.session_id, case.question)
                result = evaluate(case, ctx, prompt, banned)
                samples.append({"pass": pass_number, "case": case.label, "ms": elapsed, **result})
                evidence = {
                    "prompt": prompt,
                    "selected": [
                        {key: r[key] for key in ("id", "score", "reasons", "session_id", "tokens")}
                        for r in ctx["items"]
                    ],
                }
                if pass_number == 0:
                    queries[case.label] = {
                        "session_id": case.session_id,
                        "run_id": rid,
                        "question": case.question,
                        "gold": case.relevant,
                        "excluded": case.forbidden,
                        **evidence,
                    }
                elif prompt != queries[case.label]["prompt"] or result["issues"]:
                    samples[-1]["changed_evidence"] = evidence
        with db.tx() as c:
            if c.execute("SELECT COUNT(*) n FROM runs").fetchone()["n"]:
                raise RuntimeError("Residual probe state")
            count = c.execute("SELECT COUNT(*) n FROM items WHERE project_id=?", (pid,)).fetchone()["n"]
            if count != dataset["total_items"]:
                raise RuntimeError("Probe changed history")
        for alt in dataset["paraphrases"]:
            elapsed, ctx, prompt, _ = assemble(db, pid, alt["session_id"], alt["question"])
            alt.update(
                {
                    "ms": elapsed,
                    "prompt": prompt,
                    "hit": any(
                        i["id"] == alt["target"]["id"] and alt["target"]["value"] in i["text"]
                        for i in ctx["items"]
                    ),
                }
            )
        metrics = {
            "total": summarize(samples),
            "by_group": {
                group: summarize([s for s in samples if group in s["case"].split("/")[:2]])
                for group in ("zh", "en", *FAMILIES)
            },
            "first_ms": samples[0]["ms"],
            "first_pass": latency([s["ms"] for s in samples if not s["pass"]]),
            "warm": latency([s["ms"] for s in samples if s["pass"]]),
            "tokens": {
                "budget": BUDGET,
                "estimator": ctx["estimator"],
                "p50": statistics.median(s["used"] for s in samples),
                "max": max(s["used"] for s in samples),
                "min": min(s["used"] for s in samples),
            },
            "selected_max": max(s["count"] for s in samples),
            "changed_packets": sum("changed_evidence" in s for s in samples),
            # Descriptive only. The preregistered gates are unchanged.
            "macro_precision": statistics.mean(
                sum(rank is not None for rank in s["ranks"].values()) / max(s["count"], 1)
                for s in samples
            ),
            "mean_tokens": statistics.mean(s["used"] for s in samples),
        }
        failures = status(metrics)
        print(encode({"size": size, "metrics": metrics, "failures": failures}), flush=True)
        return {
            "dataset": dataset,
            "metrics": metrics,
            "failures": failures,
            "samples": samples,
            "queries": queries,
        }


def environment() -> Row:
    def read(*args):
        try:
            return subprocess.check_output(args, text=True, stderr=subprocess.DEVNULL).strip()
        except (OSError, subprocess.CalledProcessError):
            return None

    return {
        "os": platform.system() + " " + (platform.mac_ver()[0] or platform.release()),
        "architecture": platform.machine(),
        "cpu": read("sysctl", "-n", "machdep.cpu.brand_string") or platform.processor(),
        "ram_bytes": read("sysctl", "-n", "hw.memsize"),
        "python": platform.python_version(),
        "sqlite": sqlite3.sqlite_version,
        "head": read("git", "rev-parse", "HEAD"),
        "code_sha256": {
            p.name: digest(p.read_text())
            for p in (
                Path(__file__),
                *(
                    Path(m.__file__)
                    for m in (retrieval, history, importers, memory, runs, protocol, tasks)
                ),
            )
        },
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--seed", type=lambda s: int(s, 16), help="Replay a published hexadecimal corpus seed"
    )
    parser.add_argument(
        "--output", type=Path, help="New evidence file. Existing files are never overwritten."
    )
    args = parser.parse_args()
    seed = secrets.randbits(128) if args.seed is None else args.seed
    out = args.output or Path(".lab") / "scale" / f"{seed:032x}.json"
    if out.exists():
        parser.error(f"Output exists: {out}")
    out.parent.mkdir(parents=True, exist_ok=True)
    print(f"Corpus seed {seed:032x}", flush=True)
    report = {
        "benchmark": "Astra H",
        "seed": f"{seed:032x}",
        "started": now(),
        "environment": environment(),
        "model_calls": 0,
        "gates": GATES,
        "replays": REPLAYS,
        "trials": [trial(seed, n) for n in SIZES],
    }
    report["status"] = "FAILED" if report["trials"][-1]["failures"] else "PASSED"
    report["finished"] = now()
    with out.open("x", encoding="utf-8") as file:
        json.dump(report, file, ensure_ascii=False, indent=1)
        file.write("\n")
    print(report["status"], out)
    return int(report["status"] != "PASSED")


if __name__ == "__main__":
    sys.exit(main())
