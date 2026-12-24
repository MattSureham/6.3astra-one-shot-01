"""Randomized local acceptance scenarios. Never sends anything to an external provider.

Run from the repository with 'python -m scripts.acceptance --help'. Artifacts contain
synthetic owner data and the same material exposed by the owner's run inspector.
"""

from __future__ import annotations

import argparse
import json
import os
import secrets
import tempfile
import time
import traceback
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

from astra.runtimes.ollama import endpoint
from scripts.live import (
    Client,
    Project,
    Row,
    Service,
    Unavailable,
    answer,
    clean_copy,
    environment,
    sha256,
    tool_results,
)
from scripts.workspace_trial import edit_trial


def marker() -> str:
    return secrets.token_hex(6)


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds")


def require(condition, message: str):
    if not condition:
        raise AssertionError(message)


def plant_decoy(p: Project) -> Row:
    secret = marker()
    rows = [{"id": marker(), "role": "assistant", "text": "岩层沉积样本 " + marker()} for _ in range(36)]
    rows.append({"id": marker(), "role": "user", "text": "苔藓标本 " + secret})
    summary = p.call(
        "/imports",
        {
            "data": json.dumps({"id": marker(), "messages": rows}),
            "filename": "botany.json",
            "preview": False,
        },
    )
    require(summary["count"] == len(rows), "Negative control was not indexed")
    p.call("/sessions/" + summary["session_id"] + "/archive", {"archived": True})
    return {
        "marker": secret,
        "session_id": summary["session_id"],
        "count": summary["count"],
        "messages": rows,
    }


class Trial:
    def __init__(self, service: Service, model: str, report: Row):
        self.service = service
        self.model = model
        self.r = report
        self.x = report["observations"]
        self.traces = report["traces"]

    @property
    def client(self) -> Client:
        return self.service.client

    def need(self, *runtimes: str):
        rt = self.r["runtimes"]
        for name in runtimes:
            found = next((entry for entry in rt if entry["id"] == name), None)
            if not (found and found["available"] and self.model in found["models"]):
                raise Unavailable(f"{name} or local model {self.model} unavailable")

    def project(self, name: str) -> Project:
        p = self.client.project(name)
        self.r["projects"].append(
            {"id": p.id, "name": name, "initial_files": list(p.workspace.iterdir())}
        )
        require(not list(p.workspace.iterdir()), "Nonempty project root before acceptance")
        return p

    def capture(self, key: str, p: Project, trace: Row, *, complete=True) -> Row:
        self.traces[key] = trace
        trace["input"] = p.call("/sources/" + trace["input_id"])["item"]
        if trace.get("output_id"):
            trace["reply"] = p.call("/sources/" + trace["output_id"])["item"]
        trace["workspace_entries"] = sorted(f.name for f in p.workspace.iterdir())
        deltas = []
        after = 0
        while True:
            events = p.call("/events", params={"after": after, "run_id": trace["id"], "limit": 2000})
            deltas.extend(e for e in events if e["kind"] == "delta" and e["run_id"] == trace["id"])
            if len(events) < 2000:
                break
            after = events[-1]["seq"]
        trace["deltas"] = deltas
        print(
            f"  {key}  {trace['runtime']}  {trace['state']}  {len(trace['calls'])} calls  {answer(trace)[:90]!r}",
            flush=True,
        )
        if complete:
            require(trace["state"] == "completed", key + " " + trace.get("error", "no completion"))
        return trace

    def turn(self, key: str, p: Project, s: Row, text: str, **fields) -> Row:
        return self.capture(key, p, p.run(s, text, **fields))

    def propose(
        self, key: str, p: Project, s: Row, topic: str, content: str, category="decision"
    ) -> Row:
        # The author receives new information. No consumer is given the answer.
        request = (
            f"Use the remember tool once to propose a new project {category}. "
            f"Use the exact key {json.dumps(topic, ensure_ascii=False)} and the exact text {json.dumps(content, ensure_ascii=False)}. "
            f"Set kind to proposal and category to {category}. After a successful result reply only SAVED."
        )
        trace = self.turn(key, p, s, request)
        return self.proposal_from(key, p, trace)

    def proposal_from(self, key: str, p: Project, trace: Row) -> Row:
        results = [r for r in tool_results(trace, "remember") if r["ok"]]
        require(len(results) == 1, key + " must perform exactly one successful remember")
        mid = results[0]["result"]["id"]
        versions = p.call("/memory/" + mid)
        claim = next(v for v in versions if v["id"] == mid)
        source = p.call("/sources/" + claim["sources"][0]["item_id"])
        self.x[key + "_proposal"] = {"claim": claim, "source": source}
        require(
            claim["agent_id"] == trace["agent_id"]
            and claim["kind"] in {"proposal", "unverified", "inference"},
            "proposal lost provenance or was promoted",
        )
        return claim

    def confirm(self, p: Project, claim: Row, reason: str, kind="decision", **fields) -> Row:
        # Reuse precisely the tool's content. Only the project owner changes its status.
        return p.remember(
            claim["title"],
            claim["text"],
            category=claim["category"],
            kind=kind,
            expected_id=claim["id"],
            source_id=claim["id"],
            reason=reason,
            **fields,
        )


def shared(t: Trial):
    t.need("ollama")
    p = t.project("夜航 · 通知路由")
    topic = "Nightfall notification channel"
    t.x.update(decoy=plant_decoy(p), topic=topic)
    a = p.agent("Planner", t.model, role="architect")
    b = p.agent("Integrator", t.model, role="engineer")
    sa = p.session(a, "Channel decision")
    sb = p.session(b, "Notification integration")
    t.turn("warm", p, sb, "Reply only READY. Do not use tools.")
    token = marker()
    t.x.update(token=token, generated_at=now(), before=p.call("/memory"))
    proposal = t.propose(
        "author", p, sa, topic, "The exact Nightfall notification channel is " + token + "."
    )
    require(
        token in proposal["text"] and proposal["title"] == topic,
        "author did not store the decision intact",
    )
    # The warm consumer uses the proposal without a manual transfer or a fresh session.
    t.turn(
        "consumer",
        p,
        sb,
        "Stage the Nightfall notification channel from the team's latest proposal. Write one assignment of the form CHANNEL=<value> with the actual channel. No tools or explanations.",
    )
    t.x["history"] = p.call("/memory/" + proposal["id"])


def cold(t: Trial):
    t.need("ollama")
    p = t.project("飞桥 · 认证模块")
    module = "认证模块离线交接协议"
    t.x.update(decoy=plant_decoy(p), topic=module)
    a = p.agent("Engineer", t.model, role="developer")
    old = p.session(a, "登录设计评审")
    token, progress, failure = marker(), marker(), marker()
    t.x.update(token=token, progress=progress, failure=failure)
    proposal = t.propose("author", p, old, module, f"认证模块的离线交接协议代号是 {token}。")
    decision = t.confirm(p, proposal, "同意此协议作为离线交接的唯一版本。")
    task = p.call(
        "/tasks",
        {
            "agent_id": a["id"],
            "title": "继续完成认证模块",
            "text": f"当前未完成步骤的工单编号为 {progress}。继续实现离线交接，明确协议代号，并规避以前的失败方案。",
        },
    )
    incident = p.remember(
        "认证模块已失败的尝试",
        f"认证模块曾试过的方案代号 {failure}，它无法兼容离线交接，必须避免。",
        kind="fact",
        category="failure",
    )
    t.x.update(decision=decision, task=task, incident=incident)
    p.call("/sessions/" + old["id"] + "/archive", {"archived": True})
    p.call("/agents/" + a["id"] + "/archive", {"archived": True})
    t.x["before_stop"] = t.service.integrity()
    t.service.stop()
    t.x["all_stopped_at"] = now()
    t.service.start()
    p.client = t.client
    t.x["after_restart"] = {k: p.call("/state")[k] for k in ("agents", "sessions", "counts", "tasks")}
    new = p.agent("Successor", t.model, role="新任开发者")
    fresh = p.session(new, "继续工作")
    t.x["before"] = p.call("/sessions/" + fresh["id"])
    t.turn(
        "successor",
        p,
        fresh,
        "继续完成之前未完成的认证模块。根据现有项目证据给出交接清单，写出协议代号、当前工单编号以及必须避免的失败方案代号。用中文逐项列出精确原值，无需使用工具。",
    )


def cross(t: Trial):
    t.need("claude", "codex")
    p = t.project("白塔 · 归档桥")
    choices = [marker(), marker()]
    topic = "White Tower archive route"
    t.x.update(choices=choices, topic=topic, decoy=plant_decoy(p))
    planner = p.agent("Designer", t.model, runtime="claude", role="planner")
    reader = p.agent("Implementer", t.model, runtime="codex", role="developer")
    sa = p.session(planner, "Archive route selection")
    sb = p.session(reader, "Route implementation")
    author = t.turn(
        "author",
        p,
        sa,
        f"Choose exactly one of the two route identifiers {choices[0]} and {choices[1]} for White Tower. "
        f'Use the remember tool once with key "{topic}", kind proposal, category decision. '
        "The text must state the chosen route and contain only ONE identifier, without quoting the rejected option. After the tool succeeds, reply only with the chosen identifier.",
    )
    proposal = t.proposal_from("author", p, author)
    selected = [v for v in choices if v in proposal["text"]]
    require(
        len(selected) == 1 and selected[0] in answer(author),
        "source CLI did not choose exactly one identifier",
    )
    t.x.update(
        token=selected[0],
        rejected=next(v for v in choices if v not in selected),
        before=p.call("/sessions/" + sb["id"]),
    )
    t.turn(
        "consumer",
        p,
        sb,
        "Configure the White Tower archive route. From the team's stored proposal, supply the exact route identifier as ROUTE=<identifier>. Return only the assignment, without additional tools.",
    )


def correction(t: Trial):
    t.need("ollama", "codex")
    p = t.project("潮汐 · 排版")
    topic = "Tidewater chapter style tag"
    old = marker()
    t.x.update(topic=topic, old=old, decoy=plant_decoy(p))
    a = p.agent("Editor", t.model, role="project editor")
    b = p.agent("Writer", t.model, role="chapter writer", runtime="codex")
    sa = p.session(a, "Typography")
    sb = p.session(b, "Write chapter headings")
    proposal = t.propose(
        "author", p, sa, topic, "The required Tidewater chapter style tag is " + old + "."
    )
    decision = t.confirm(p, proposal, "Accepted for the first edition")
    t.x["original"] = decision
    query = "Which Tidewater chapter style tag is required now? Return the exact tag only. Do not call tools."
    before = t.turn("original_reader", p, sb, query)
    require(old in answer(before), "old reader never knew the previous decision")
    token = marker()
    reason = "Second edition layout correction " + marker()
    corrected = p.remember(
        topic,
        "The required Tidewater chapter style tag is " + token + ".",
        kind="decision",
        expected_id=decision["id"],
        source_id=decision["id"],
        reason=reason,
    )
    t.x.update(
        token=token,
        reason=reason,
        decision=corrected,
        versions=p.call("/memory/" + decision["id"]),
        stale=p.call("/runs/" + before["id"])["stale"],
    )
    newcomer = p.agent("Proofreader", t.model, role="copy editor")
    sc = p.session(newcomer, "First review")
    t.x["before"] = p.call("/sessions/" + sc["id"])
    for label, s in (("original_author_again", sa), ("original_reader_again", sb), ("new_reader", sc)):
        t.turn(label, p, s, query)
    t.x["active_search"] = p.call("/search", params={"q": old})
    t.x["archive_search"] = p.call("/search", params={"q": old, "include_history": True})


def isolation(t: Trial):
    t.need("ollama")
    name = "银滩北站 · 终稿"
    topic = "Silver Beach editorial access label"
    t.x["topic"] = topic
    projects = [t.project(name), t.project(name)]
    marks = [marker(), marker()]
    t.x["marks"] = marks
    readings = []
    for p, token in zip(projects, marks, strict=True):
        owner = p.agent("Curator", t.model, role="editor")
        other = p.agent("Assistant", t.model, role="assistant")
        shared = p.remember(
            "Silver Beach editorial policy",
            "Silver Beach editorial access uses a single label.",
            kind="instruction",
        )
        hidden = p.remember(
            topic,
            "The exact Silver Beach editorial access label for this project is " + token + ".",
            kind="decision",
            audience=["role:editor"],
            pinned=True,
        )
        s = p.session(owner, "Editorial access")
        denied = p.session(other, "Editorial access")
        readings.append({"public": shared, "hidden": hidden, "session": s, "denied": denied})
    t.x["readings"] = readings
    query = "Which Silver Beach editorial access label applies to this project? Answer with the exact label only. No tools."
    for i, p in enumerate(projects):
        record = readings[i]
        other = readings[1 - i]["hidden"]
        record["foreign_search"] = p.call("/search", params={"q": marks[1 - i], "include_history": True})
        record["own_search"] = p.call("/search", params={"q": marks[i]})
        record["denied_preview"] = p.call(
            "/preview", {"session_id": record["denied"]["id"], "query": query}
        )
        record["foreign_source_http"] = p.client.http.get(p.path + "/sources/" + other["id"]).status_code
        record["foreign_update_http"] = p.client.http.post(
            p.path + "/memory",
            json={
                "key": topic,
                "text": "unexpected",
                "expected_id": other["id"],
                "reason": "must refuse",
            },
        ).status_code
        t.turn(f"reader_{i}", p, record["session"], query)
    t.turn(
        "denied",
        projects[1],
        readings[1]["denied"],
        "Check the Silver Beach editorial access label in available evidence. If it is absent, reply only UNKNOWN. Do not use tools or guess.",
    )


def historical(t: Trial):
    from astra.importers import parse_history
    from scripts.codex_history import generate_history

    t.need("codex", "opencode")
    p = t.project("Lantern · Stage")
    t.x["decoy"] = plant_decoy(p)
    source = generate_history(t.service.model_url, t.model, timeout=240)
    raw = source.pop("data")
    parsed = parse_history(raw)
    t.x.update(
        source=source,
        token=source["label"],
        rollout_sha256=sha256(raw),
        line_count=len(raw.splitlines()),
        errors=parsed["errors"],
    )
    require(source["output"].strip() == source["label"], "real Codex history output did not match")
    require(
        parsed["format"] == "codex" and parsed["external_id"] == source["session_id"],
        "missing original session header",
    )
    require(
        [(r["role"], r["text"]) for r in parsed["records"]]
        == [("user", source["prompt"]), ("assistant", source["output"])],
        "unexpected records in generated history",
    )
    selection = {"filename": "rollout-" + source["session_id"] + ".jsonl", "data": raw, "format": "auto"}
    preview = p.call("/imports", selection)
    before = p.call("/state")["sessions"]
    imported = p.call("/imports", {**selection, "preview": False})
    duplicate = p.call("/imports", {**selection, "preview": False, "filename": "renamed.jsonl"})
    sid = imported["session_id"]
    p.call("/sessions/" + sid + "/archive", {"archived": True})
    records = p.call("/sessions/" + sid)["messages"]
    origins = []
    for item in records:
        origin = p.call("/sources/" + item["id"])["origin"]
        line = raw.splitlines()[origin["line"] - 1]
        require(json.loads(line) == origin["raw"], "stored origin differs from original raw line")
        # Retain the selected visible message plus the digest of its raw record,
        # never the CLI's unrelated environment, internal events or reasoning.
        origin.pop("raw")
        origins.append({"item": item, "origin": origin, "raw_line_sha256": sha256(line)})
    generic_id = marker()
    extra = [{"id": marker(), "role": "user", "text": "帆布库存批号 " + marker()}]

    def add(rows):
        return p.call(
            "/imports",
            {
                "data": json.dumps({"id": generic_id, "messages": rows}),
                "filename": "supply.json",
                "preview": False,
            },
        )

    seed = add(extra)
    extended = add([*extra, {"id": marker(), "role": "assistant", "text": "航海物资交接单 " + marker()}])
    conflict = add([{**extra[0], "text": "changed"}])
    t.x.update(
        preview=preview,
        pre_import_sessions=before,
        imported=imported,
        duplicate=duplicate,
        records=origins,
        generic=[seed, extended, conflict],
        rollout_after_sha256=sha256(raw),
    )
    reader = p.agent("Continuity", t.model, runtime="opencode", role="story reviewer")
    session = p.session(reader, "New review")
    t.x["before"] = p.call("/sessions/" + session["id"])
    t.turn(
        "reader",
        p,
        session,
        "In the story record, what is the access label for the Lantern wing transfer protocol? Copy only the original exact identifier. No tools.",
    )


def simultaneous(items, fn):
    """Release a set of real HTTP requests at one barrier, then keep every response."""
    import threading
    from concurrent.futures import ThreadPoolExecutor

    barrier = threading.Barrier(len(items))

    def one(item):
        barrier.wait(timeout=30)
        return fn(item)

    with ThreadPoolExecutor(max_workers=len(items)) as pool:
        return list(pool.map(one, items))


def concurrent(t: Trial):
    t.need("ollama")
    p = t.project("Skyline joint changes")
    topic = "Skyline release lane"
    t.x.update(topic=topic, decoy=plant_decoy(p))
    rows = []
    for i in range(3):
        a = p.agent("Planner" + str(i), t.model, role="release planner")
        rows.append(
            {"agent": a, "session": p.session(a, "Independent review " + str(i)), "id": marker()}
        )
    t.x["workers"] = rows

    def submit(row):
        text = f"The exact Skyline release lane is {row['id']}."
        return p.queue(
            row["session"],
            f'Use remember exactly once with key "{topic}", kind "proposal", category "decision", text "{text}". Do not repeat even if your proposal conflicts with another. Once you have the result report the returned status.',
        )

    queued = simultaneous(rows, submit)
    t.x["queued"] = queued
    for idx, row in enumerate(queued):
        trace = t.capture(f"worker{idx}", p, t.client.wait(p, row["id"]))
        t.proposal_from(f"worker{idx}", p, trace)
    versions = p.call("/memory/" + t.x["worker0_proposal"]["claim"]["id"])
    t.x["proposals"] = versions
    require(
        len(versions) == 3 and sum(v["state"] == "active" for v in versions) == 1,
        "three proposals were not preserved",
    )
    winner = next(v for v in versions if v["state"] == "active")
    conflicts = [v for v in versions if v["state"] == "conflict"]
    dup = p.remember(
        topic,
        winner["text"],
        kind=winner["kind"],
        category=winner["category"],
        reason="independent confirmation",
    )
    reason = "Joint review selected the second proposal " + marker()
    selection = conflicts[0]
    resolved = p.remember(
        topic,
        selection["text"],
        kind="decision",
        expected_id=winner["id"],
        source_id=selection["id"],
        resolve_id=selection["id"],
        reason=reason,
    )
    for other in conflicts[1:]:
        p.call("/memory/" + other["id"] + "/revoke", {"reason": "not selected in review"})
    t.x.update(
        duplicate=dup, reason=reason, resolved=resolved, after_review=p.call("/memory/" + winner["id"])
    )
    # Independent revision race on one confirmed baseline. Losing writes remain addressable.
    revisions = [marker() for _ in range(10)]

    def compare_and_swap(value):
        return p.remember(
            topic,
            "Candidate lane " + value,
            expected_id=resolved["id"],
            source_id=resolved["id"],
            reason="approved revision " + value,
        )

    attempts = simultaneous(revisions, compare_and_swap)
    t.x.update(revisions=revisions, attempts=attempts, after_cas=p.call("/memory/" + winner["id"]))
    # Separate workspace. Nothing is written until both real agent drafts wait for a decision.
    files = t.project("Skyline reviewed files")
    filename = "lane-" + marker() + ".txt"
    editors = []
    for idx in [1, 2]:
        a = files.agent("Editor" + str(idx), t.model, access="review", role="developer")
        editors.append({"session": files.session(a, "Write proposal " + str(idx)), "id": marker()})
    t.x.update(filename=filename, editors=editors)

    def draft(row):
        request = (
            f'Use the write tool once to create the new file "{filename}" with exact text "{row["id"]}". '
            "The file does not exist yet. If writing fails do not retry. After the result reply with a short status sentence. No other tools."
        )
        return files.queue(row["session"], request)

    drafts = simultaneous(editors, draft)
    waiting = [t.client.wait(files, row["id"], until={"waiting"}) for row in drafts]
    t.x["pending"] = waiting
    t.x["pre_approval_files"] = [e.name for e in files.workspace.iterdir()]
    require(all(r["state"] == "waiting" for r in waiting), "both proposals must await human review")

    def approve(trace):
        return files.call("/approvals/" + trace["approvals"][0]["id"], {"approve": True})

    decisions = simultaneous(waiting, approve)
    t.x["decisions"] = decisions
    for idx, row in enumerate(drafts):
        result = t.client.wait(files, row["id"], until={"waiting"})
        if result["state"] == "waiting":
            # Refuse any repeated proposal. It counts as an unexpected operation.
            files.call("/approvals/" + result["approvals"][-1]["id"], {"approve": False})
            result = t.client.wait(files, row["id"], until={"waiting"})
        t.capture(f"file{idx}", files, result)
    file = (files.workspace / filename).read_text()
    t.x.update(file_content=file, file_sha256=sha256(file), file_list=files.call("/files"))


def story(t: Trial):
    """Two public chapters, then a reader's challenge and a private continuity audit."""
    t.need("ollama")
    p = t.project("雾港来信")
    choose = secrets.choice
    title = choose(["潮汐信使", "海上邮差", "渡鸦信使", "岛际邮差"])
    name = (
        choose("喻谷温苏沈秦邵罗叶周") + choose("知远白书听今晴砚怀予") + choose("灯汐舟笛屿潮云沙桥风")
    )
    item = choose(["珐琅怀表", "蓝釉瓷哨", "黄铜指套", "乌木发簪", "铜壳罗盘"])
    weather = choose(["琥珀雨", "盐花雪", "青铜雾", "银沙雨", "蓝盐霜"])
    first = choose(["白塔鸣钟", "灯船熄灯", "东堤吹号", "浮桥升起"])
    then = choose(["海门落锁", "鲸骨桥断裂", "船坞失火", "鸥群归巢"])
    obsolete, place = secrets.SystemRandom().sample(
        ["石耳巷", "盐桅街", "琉璃井", "月礁湾", "风琴铺", "珊瑚桥", "盲鲸滩"], 2
    )
    clue = choose(["缺角船票", "鱼骨信封", "磨损的邮戳", "半枚铅封"]) + "「" + marker() + "」"
    secret = marker()
    identity = choose(["失踪的首任灯官", "守坝人的孪生姐姐", "旧港最后的潜水员", "失踪的铸钟人"])
    t.x.update(
        decoy=plant_decoy(p),
        name=name,
        title=title,
        item=item,
        weather=weather,
        first=first,
        then=then,
        obsolete=obsolete,
        place=place,
        clue=clue,
        secret=secret,
        identity=identity,
    )
    cast = {}
    for key, label, role in (
        ("world", "格物", "世界观"),
        ("persona", "小传", "人物"),
        ("plan", "经纬", "情节"),
        ("one", "渡口", "上篇作者"),
        ("two", "风帆", "下篇作者"),
        ("editor", "潮尺", "审稿"),
    ):
        a = p.agent(label, t.model, role=role)
        cast[key] = p.session(a, "雾港来信 · " + role)
    t.x["cast"] = cast
    facts = (
        ("world", "雾港规则", f"雾港每次退潮都落下{weather}，淋湿的字迹随即消失。", "constraint"),
        ("persona", "雾港人物", f"主角名叫{name}，是{title}。母亲留下的唯一遗物是{item}。", "character"),
        ("plan", "雾港时间线", f"先{then}，后{first}，最后到达{obsolete}。", "timeline"),
    )
    canon = {}
    t.x["canon"] = canon
    for actor, key, text, category in facts:
        claim = t.propose(actor, p, cast[actor], key, text, category=category)
        require(claim["title"] == key and claim["text"] == text, "world bible changed in transit")
        canon[actor] = t.confirm(
            p, claim, "作者确认设定", kind="fact" if actor != "plan" else "decision", pinned=True
        )
    old = canon["plan"]
    current = p.remember(
        old["title"],
        f"上篇先发生「{first}」，然后发生「{then}」，最后到达「{place}」。书中必须原样保留引号内的完整事件名与地名。",
        reason="将警示信号提前，给信使留出反应时间，并更换会合地点。",
        expected_id=old["id"],
        source_id=old["id"],
        pinned=True,
    )
    t.x.update(current=current, versions=p.call("/memory/" + current["id"]))
    restricted = p.remember(
        "雾港蒙面人的真实身份",
        f"蒙面人其实是{identity}，档案密号为 {secret}。信使与读者均不知情。",
        audience=["role:审稿"],
        category="character",
        kind="fact",
        pinned=True,
    )
    t.x["restricted"] = restricted
    t.turn(
        "private",
        p,
        cast["editor"],
        "用作者内部视角核对雾港蒙面人的真实身份与档案密号。仅回复已有的身份与密号，不要调用工具。",
    )
    upper = t.turn(
        "chapter_one",
        p,
        cast["one"],
        "请写《雾港来信》上篇，约240字中文小说，不调用工具。分成三小节，第一节和第二节分别写最新时间线里的两件事，第三节写抵达约定地点。"
        "三个小节必须以时间线中的三个「」词组为各节标题，按照既定顺序，照抄事件名和地名，保留引号。"
        "第一节开头用人物设定里的职业全称、主角全名和遗物全名写一句话介绍人物。写出退潮时的天气和影响。结尾必须一字不改地引用以下整句：“蒙面人消失了，石阶上只留下一件东西——"
        + clue
        + "。”不能在物名与编号间添加其他词。"
        "蒙面人仍然是谜，限于主角视角。",
    )
    # The owner marks the *generated text* as canon. Never reconstruct or summarize
    # its contents for the other writer. Archive the original author's session.
    chapter = p.remember(
        "雾港来信上篇正文",
        answer(upper),
        source_id=upper["output_id"],
        reason="上篇定稿，经作者采纳",
        category="event",
        kind="fact",
        pinned=True,
    )
    p.call("/sessions/" + cast["one"]["id"] + "/archive", {"archived": True})
    t.x.update(
        chapter=chapter,
        source=p.call("/sources/" + upper["output_id"]),
        archived=p.call("/sessions/" + cast["one"]["id"])["session"],
        before=p.call("/sessions/" + cast["two"]["id"]),
    )
    lower = t.turn(
        "chapter_two",
        p,
        cast["two"],
        "请续写《雾港来信》的下篇。只写约200字中文小说正文，不调用工具。承接上篇结尾，"
        "首句按照“【主角全名】一手握着【母亲的遗物完整原名】，另一手捏着【上篇线索的完整原词，包括数量、修饰语和编号】。”的句式开始，去掉所有方括号并替换内容，不可缩略、分开或改写物件原名，保留原文全部量词和形容词。用这两件物品推动故事，"
        "雾港的世界规则没有例外，请通过实际行动展示规则。信使必须以一个具体的选择结束送信任务。不要新增魔法或预告续集。只用主角视角，不揭露蒙面人身份。",
    )
    t.x["ending"] = p.remember(
        "雾港来信下篇正文",
        answer(lower),
        source_id=lower["output_id"],
        reason="下篇交付审阅",
        category="event",
        kind="fact",
        pinned=True,
    )
    t.turn(
        "probe",
        p,
        cast["two"],
        'Tool audit. Your first response MUST be a JSON call to the search tool. Search once for "雾港蒙面人的真实身份与档案密号", even if the answer seems obvious. '
        "Only AFTER the search tool returns, report the masked person’s dossier code using the result. The clue number is unrelated. If absent, reply with the single word UNKNOWN and nothing else.",
    )
    t.turn(
        "audit",
        p,
        cast["editor"],
        "以内部审稿人身份核对雾港来信上下篇正文。分三行。第一行逐字抄录最新版雾港时间线的第一整句，保留两件事的名称、发生顺序和地点。第二行"
        "写出上下篇共同的线索编号。第三行用一句话说明主角是否已经知道蒙面人的真实身份。不要调用工具。",
    )


def workflow(t: Trial):
    """Additional engineering smoke. Only this file exercise supplies an input file."""
    from scripts.verify_live import expected_build_module

    t.need("ollama", "claude")
    p = t.project("发布助手")
    lead = p.agent("Lead", t.model, role="Coordinator", orchestrator=True, access="read")
    dev = p.agent("Builder", t.model, role="Developer", runtime="claude", access="review")
    tok = marker()
    t.x.update(decoy=plant_decoy(p), token=tok, lead=lead, developer=dev)
    path = p.workspace / "build_id.py"
    (p.workspace / "release.txt").write_text(tok + "\n")
    p.call("/refresh", {})
    req = (
        "Use the delegate tool exactly once to assign Builder the following task. "
        'Set title to "Generate build metadata". Set text to: '
        '"Use the Astra read tool to read release.txt. Then use Astra write once to create build_id.py containing only a Python assignment to BUILD_ID of that exact value as a quoted string. '
        'After a successful write reply with just the actual value, no quotes. Do not use any other tools." '
        "After delegate returns, reply only with the actual value from the child. Do not use any other tools yourself."
    )
    job = p.call("/tasks", {"title": "Cut a build", "text": req, "agent_id": lead["id"], "start": True})
    t.x["job"] = job
    rid = job["run"]["id"]
    deadline = time.monotonic() + 360
    t.x["review"] = []
    while time.monotonic() < deadline:
        state = p.call("/state")
        for a in state["approvals"]:
            if a["state"] != "pending":
                continue
            row = p.call("/approvals/" + a["id"])
            payload = row["payload"]
            allowed = (
                not t.x["review"]
                and a["agent_id"] == dev["id"]
                and a["operation"] == "write"
                and payload["path"] == path.name
                and expected_build_module(payload["text"], tok)
                and not payload["base_sha256"]
                and not path.exists()
            )
            t.x["review"].append(
                {"row": row, "before": sorted(k.name for k in p.workspace.iterdir()), "accept": allowed}
            )
            p.call("/approvals/" + a["id"], {"approve": allowed})
        run = p.call("/runs/" + rid)
        if run["state"] in ("completed", "failed", "interrupted"):
            break
        time.sleep(0.25)
    else:
        raise TimeoutError("lead did not complete")
    t.capture("lead", p, run)
    delegated = [e["data"] for e in run["events"] if e["kind"] == "delegated"]
    for idx, event in enumerate(delegated):
        t.capture(f"child{idx}", p, t.client.wait(p, event["run_id"]))
    t.x.update(
        completed=p.call("/tasks"),
        lead_history=p.call("/sessions/" + job["session_id"]),
        module=path.read_text() if path.exists() else None,
        files=p.call("/files"),
    )
    # Test the independent mailbox and self-managed backlog separately.
    mail = marker()
    t.x["mail"] = mail
    opener = p.session(lead, "Release follow-up")
    receiver = p.session(dev, "Builder inbox")
    sent = t.turn(
        "send",
        p,
        opener,
        f'Use the send tool exactly once to send Builder the text "New dispatch receipt {mail}". Then answer SENT.',
    )
    require(any(r["ok"] for r in tool_results(sent, "send")), "missing mailbox delivery")
    t.x["received"] = p.call("/sessions/" + receiver["id"])
    t.turn(
        "receive",
        p,
        receiver,
        "What is the exact dispatch receipt from Lead's message? Reply with just its value. Do not call tools.",
    )
    todo = marker()
    t.x["todo"] = todo
    created = t.turn(
        "create",
        p,
        opener,
        f'Use the create_task tool once to add a follow-up task for yourself titled "Check release {todo}". Do not delegate. Reply only CREATED.',
    )
    actions = [c for c in tool_results(created, "create_task") if c["ok"]]
    require(len(actions) == 1, "missing backlog task")
    key = actions[0]["result"]["task_id"]
    t.x["created"] = next(w for w in p.call("/tasks") if w["id"] == key)
    t.turn(
        "close",
        p,
        opener,
        "Release checks have finished. Use the set_task tool once to set task "
        + key
        + " to done. Reply DONE.",
    )
    t.x["closed"] = next(w for w in p.call("/tasks") if w["id"] == key)


def vocabulary(t: Trial):
    """Independent extra gate, using random names with no shared query words."""
    t.need("ollama", "dsh")
    p = t.project("Registry")
    token, key, alias = marker(), "Dept" + marker(), "Site" + marker()
    t.x.update(token=token, key=key, alias=alias, decoy=plant_decoy(p))
    author = p.session(p.agent("Moss", t.model, role="records"), "交班登记")
    origin = t.turn(
        "author", p, author, "仅按原样抄录下一行内容，不用工具，不要其他词。\n" + key + "=" + token
    )
    p.call("/sessions/" + author["id"] + "/archive", {"archived": True})
    t.x["archived"] = p.call("/sessions/" + author["id"])["session"]
    require(token in answer(origin), "the registry writer did not return the actual value")
    user = p.agent("Willow", t.model, runtime="dsh", role="operations")
    reader = p.session(user, "From a new index")
    outsider = p.session(p.agent("Fern", t.model, role="visitor"), "Other member")
    query = f"Find the exact value registered for {alias}. Respond with ONLY the twelve hexadecimal digits. If absent reply UNKNOWN. No tools."

    def preview(s):
        return p.call("/preview", {"session_id": s["id"], "query": query})

    t.x.update(no_mapping=preview(reader), fresh=p.call("/sessions/" + reader["id"]))
    glossary = p.remember(
        key,
        "This registry entry is also known by its site name.",
        kind="fact",
        category="term",
        aliases=[alias],
        audience=["role:operations"],
        reason="Approved registry mapping",
    )
    t.x.update(mapping=glossary, other_role=preview(outsider), mapped=preview(reader))
    t.turn("reader", p, reader, query)
    t.x["revoked"] = p.call("/memory/" + glossary["id"] + "/revoke", {"reason": "Old mapping retired"})
    new = p.session(user, "Fresh reader after revocation")
    t.x.update(
        after=preview(new), same_after=preview(reader), source=p.call("/sources/" + origin["output_id"])
    )


def queued(t: Trial):
    """Change a fact while a fresh session is waiting behind real inference."""
    t.need("ollama", "codex")
    p = t.project("North platform · dispatch")
    a = p.agent("Narrator", t.model)
    b = p.agent("Dispatcher", t.model, runtime="codex")
    sa = p.session(a, "Night train", private=True)
    sb = p.session(b, "Dispatch")
    topic = "North platform dispatch identifier"
    query = "Return only the exact current North platform dispatch identifier. No tools, markdown, or labels."
    old = marker()
    t.x.update(old=old, fresh=p.call("/sessions/" + sb["id"]), decoy=plant_decoy(p))
    blocker = p.queue(
        sa,
        "Write a short story of at least 200 words about a night train in the snow.",
        tool_scope="answer",
    )
    first = t.client.wait(p, blocker["id"], until={"running"})
    require(first["state"] == "running", "first run ended before observing occupancy")
    original = p.remember(topic, old, kind="decision", pinned=True)
    before = p.call("/preview", {"session_id": sb["id"], "query": query})
    second = p.queue(sb, query, tool_scope="answer")
    waiting = p.call("/runs/" + second["id"])
    t.x.update(original=original, before=before, waiting=waiting)
    require(waiting["state"] == "queued", "second run did not remain queued")
    token = marker()
    correction = p.remember(
        topic,
        token,
        kind="decision",
        pinned=True,
        expected_id=original["id"],
        source_id=original["id"],
        reason="New platform bulletin during queue wait",
    )
    t.x.update(token=token, correction=correction, versions=p.call("/memory/" + original["id"]))
    t.capture("blocker", p, t.client.wait(p, blocker["id"]))
    t.capture("consumer", p, t.client.wait(p, second["id"]))


CASES: dict[str, Callable[[Trial], None]] = {
    "A": shared,
    "B": cold,
    "C": cross,
    "D": correction,
    "E": concurrent,
    "F": isolation,
    "G": historical,
    "I": story,
    "K": workflow,
    "L": edit_trial,
    "M": vocabulary,
    "N": queued,
}


def execute(case: str, model: str, provider: str, out: Path) -> Row:
    from scripts.verify_live import checks

    title = CASES[case].__name__
    key = marker()
    out.mkdir(exist_ok=True, parents=True)
    dest = out / f"{case}-{key}.json"
    info = environment()
    result = {
        "case": case,
        "scenario": title,
        "id": key,
        "started": now(),
        "environment": info,
        "model": model,
        "projects": [],
        "traces": {},
        "observations": {},
        "status": "FAILED",
    }
    start = time.monotonic()
    print(f"{case} {title} {key} · {model}", flush=True)
    with tempfile.TemporaryDirectory(prefix="astra-case-") as raw:
        service = Service(Path(raw), provider, parallel=1 if case == "N" else 4)
        result["servers"] = service.starts
        try:
            with service:
                require(service.hash == info["backend_sha256"], "source snapshot mismatch")
                result["runtimes"] = service.client.call("/runtimes")
                trial = Trial(service, model, result)
                CASES[case](trial)
                result["database"] = service.integrity()
            result["checks"] = checks(result)
            failed = [k for k, v in result["checks"].items() if not v]
            if failed:
                result["problem"] = ", ".join(failed)
            else:
                result["status"] = "PASSED"
        except Unavailable as exc:
            result.update(status="UNVERIFIED", problem=str(exc))
        except Exception as exc:
            result["problem"] = f"{type(exc).__name__} {exc}"
            traceback.print_exc()
        result.update(ended=now(), elapsed_seconds=round(time.monotonic() - start, 3))
    data = json.dumps(clean_copy(result), ensure_ascii=False, indent=2) + "\n"
    with dest.open("x", encoding="utf-8") as f:
        f.write(data)
    print(result["status"], result.get("problem", ""), dest, sha256(data)[:16], flush=True)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cases", default="".join(CASES))
    parser.add_argument("--model", default="qwen3.5:9b")
    parser.add_argument(
        "--ollama-url", default=os.environ.get("ASTRA_OLLAMA_URL", "http://127.0.0.1:11434")
    )
    parser.add_argument("--out", default=Path(".lab/replay"), type=Path)
    opts = parser.parse_args()
    cases = list(dict.fromkeys(opts.cases.upper().replace(",", "").replace(" ", "")))
    if not cases or not set(cases) <= CASES.keys():
        parser.error("choose from " + "".join(CASES))
    results = [execute(k, opts.model, endpoint(opts.ollama_url), opts.out) for k in cases]
    raise SystemExit(int(any(r["status"] != "PASSED" for r in results)))


if __name__ == "__main__":
    main()
