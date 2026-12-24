"""Bounded search, authorization before ranking, and inspectable context snapshots."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass

from . import glossary
from .db import Conn, Row, encode, get, now, require
from .items import FILE_GRANT, decode_item, normalize, source_requirements, tokens, visible_to
from .memory import timestamp
from .projects import project

SELECT = """
SELECT i.*, a.name agent_name, s.title session_title, s.imported, k.kind, k.category, k.version,
       k.state memory_state, k.pinned, k.previous_id, k.reason, t.state task_state
FROM items i
LEFT JOIN knowledge k ON k.id=i.id
LEFT JOIN sessions s ON s.id=i.session_id
LEFT JOIN agents a ON a.id=i.agent_id
LEFT JOIN tasks t ON t.id=i.id
"""
_WORDS = re.compile(r"[a-zA-Z]+|\d{1,3}|[\u3400-\u9fff]|[^\s]")


def estimate(text: str) -> int:
    # Local, deterministic proxy. Provider-reported usage is kept separately.
    return sum(
        math.ceil(len(w) / 4) if w.isascii() else (2 if ord(w[0]) > 65535 else 1)
        for w in _WORDS.findall(text)
    ) + text.count("\n")


@dataclass(frozen=True)
class Scope:
    pid: str
    actor: Row | None = None  # None means the local project owner.
    task: str | None = None

    def visibility(self) -> tuple[list[str], list]:
        conditions, args = ["i.project_id=?"], [self.pid]
        if self.actor is not None:
            require(self.actor["project_id"] == self.pid, "Agent 不属于此项目", 403)
            labels = visible_to(self.actor, self.task)
            conditions.append(
                "(i.audience='[]' OR EXISTS(SELECT 1 FROM json_each(i.audience) "
                "WHERE value IN (SELECT value FROM json_each(?))))"
            )
            conditions.append("""NOT EXISTS (
              SELECT 1 FROM inherited_rules v WHERE v.item_id=i.id AND NOT EXISTS (
                SELECT 1 FROM json_each(v.labels) WHERE value IN (SELECT value FROM json_each(?))
              ))""")
            args.extend([encode(labels), encode(labels)])
        return conditions, args

    def sql(self, include_history: bool = False) -> tuple[list[str], list]:
        conditions, args = self.visibility()
        if self.actor is not None or not include_history:
            conditions += ["i.excluded=''", "(i.expires_at IS NULL OR i.expires_at>?)"]
            args.append(now())
        return conditions, args


def can_access(c: Conn, scope: Scope, ids: list[str]) -> bool:
    if not ids:
        return True
    conditions, args = scope.sql()
    values = list(set(ids))
    n = c.execute(
        "SELECT COUNT(*) n FROM items i WHERE "
        + " AND ".join(conditions)
        + " AND i.id IN (SELECT value FROM json_each(?))",
        (*args, encode(values)),
    ).fetchone()["n"]
    return n == len(values)


def _excerpt(text: str, terms: list[str], size: int = 1100) -> str:
    if len(text) <= size:
        return text
    corpus = text.casefold()
    offsets = [corpus.find(t) for t in terms]
    match = min((idx for idx in offsets if idx >= 0), default=0)
    start = max(0, min(match - size // 5, len(text) - size))
    return (
        ("…" if start else "") + text[start : start + size] + ("…" if start + size < len(text) else "")
    )


def _result(row: Row, query_terms: list[str], signal: float, reasons: list[str]) -> Row:
    r = decode_item(row)
    if query_terms:
        match_set = set(query_terms)
        title_hits = match_set.intersection(tokens(r["title"]))
        corpus = _excerpt(r["text"], query_terms, 2200)
        hits = title_hits | match_set.intersection(tokens(corpus))
        signal += 3.2 * len(hits) / len(query_terms) + min(2, len(title_hits) * 0.65)
        if hits:
            reasons.append("命中 " + "、".join(t for t in query_terms if t in hits)[:64])
    if r["type"] == "memory":
        authority = r["kind"] in {"decision", "instruction", "fact"}
        signal += 3.4 if authority else 1.6
        reasons.append("用户确认" if authority else "尚未确认")
    elif r["task_state"]:
        signal += (
            2.2 if r["task_state"] in {"open", "running", "interrupted", "failed", "waiting"} else 0.8
        )
        reasons.append("任务记录")
    elif r["imported"]:
        reasons.append("导入的会话")
    return {**r, "score": round(signal, 3), "reasons": list(dict.fromkeys(reasons))}


def search(
    c: Conn,
    scope: Scope,
    q: str,
    *,
    agent_id: str | None = None,
    task_id: str | None = None,
    session_id: str | None = None,
    item_type: str | None = None,
    after: str | None = None,
    before: str | None = None,
    include_history: bool = False,
    limit: int = 30,
    offset: int = 0,
    exclude_id: str | None = None,
    compact: bool = False,
) -> list[Row]:
    conditions, args = scope.sql(include_history)
    for column, value in [
        ("agent_id", agent_id),
        ("task_id", task_id),
        ("session_id", session_id),
        ("type", item_type),
    ]:
        if value:
            conditions.append("i." + column + "=?")
            args.append(value)
    if after:
        conditions.append("i.created_at>=?")
        args.append(timestamp(after))
    if before:
        conditions.append("i.created_at<?")
        args.append(timestamp(before))
    if exclude_id:
        conditions.append("i.id<>?")
        args.append(exclude_id)
    if scope.actor is None and compact:
        q, _ = glossary.expand(c, scope, q)
    terms = tokens(q, query=True)
    order, sql = "i.seq DESC", SELECT
    if terms:
        sql = (
            sql.replace("SELECT i.*", "SELECT terms.rank lexical, i.*")
            + "JOIN terms ON terms.rowid=i.seq "
        )
        conditions.append("terms MATCH ?")
        args.append(" OR ".join('"' + t + '"' for t in terms))
        order = "terms.rank"
    elif q.strip():
        conditions.append("(instr(i.title,?) OR instr(i.text,?))")
        args.extend([q, q])
    pool = max(80, min(600, limit * 4)) + offset if terms else limit + offset
    sql += " WHERE " + " AND ".join(conditions)
    # Manual browsing is an exhaustive ordered view. Reranking a growing
    # candidate window on page N could duplicate or omit page N-1 results.
    # Let SQLite page a deterministic FTS order, bounding large payloads in Python.
    owner_page = scope.actor is None and compact
    if owner_page:
        if terms:
            order += ", i.seq DESC"
        rows = c.execute(
            sql + " ORDER BY " + order + " LIMIT ? OFFSET ?", (*args, limit, offset)
        ).fetchall()
    else:
        rows = c.execute(sql + " ORDER BY " + order + " LIMIT ?", (*args, pool)).fetchall()
    if terms and not item_type and not owner_page:
        # Ensure rare high-authority records compete even for very common keywords.
        # Limit both subqueries independently to keep noise from one source bounded.
        for kind in ("memory", "task"):
            rows.extend(
                c.execute(sql + " AND i.type=? ORDER BY terms.rank LIMIT 32", (*args, kind)).fetchall()
            )
    result = {}
    # A request to use JSON is not evidence that every turn of an imported
    # *.json transcript is relevant. Preserve filename lookup for the owner,
    # and keep matching stems or actual body mentions available to agents.
    transfer_formats = {"json", "jsonl", "ndjson"}.intersection(terms) if scope.actor else set()
    for pos, row in enumerate(rows):
        if row["id"] in result:
            continue
        if transfer_formats and row["imported"] and row["type"] == "message":
            stem, dot, suffix = normalize(row["title"]).rpartition(".")
            if (
                dot
                and suffix in transfer_formats
                and not set(terms).intersection(tokens(stem))
                and not set(terms).intersection(tokens(_excerpt(row["text"], terms, 2200)))
            ):
                continue
        signal = 0.0
        if terms:
            rank = offset + pos if owner_page else pos
            signal += min(6, math.log1p(-row["lexical"])) + 1.5 / (1 + rank / 9)
        obj = _result(row, terms, signal, [])
        if compact:
            obj["text"] = _excerpt(obj["text"], terms)
        result[row["id"]] = obj
    hits = list(result.values())
    if owner_page:
        return hits
    if terms:
        hits.sort(key=lambda x: (x["score"], x["seq"]), reverse=True)
    return hits[offset : offset + limit]


def _extra(c: Conn, scope: Scope, clause: str, args: tuple, limit: int) -> list[Row]:
    cond, params = scope.sql()
    return c.execute(
        SELECT + " WHERE " + " AND ".join([*cond, clause]) + " ORDER BY i.seq DESC LIMIT ?",
        (*params, *args, limit),
    ).fetchall()


def agent_hits(
    c: Conn, scope: Scope, query: str, *, exclude_id: str | None, limit: int, aliases: bool = True
) -> tuple[list[Row], list[str], set[str]]:
    """Every expanded search must also return the vocabulary it depended on."""
    expanded, matched = glossary.expand(c, scope, query) if aliases else (query, {})
    terms = tokens(expanded, query=True)
    rows = search(c, scope, expanded, exclude_id=exclude_id, limit=limit) if terms else []
    if not matched:
        return rows, terms, set()
    terms_added = set(terms) - set(tokens(query, query=True))
    definitions = []
    for row in _extra(
        c, scope, "i.id IN (SELECT value FROM json_each(?))", (encode(list(matched)),), len(matched)
    ):
        why = "匹配领域术语「" + matched[row["id"]] + "」"
        definition = _result(row, terms, 13, [why])
        definitions.append(definition)
    if len(definitions) != len(matched):
        # Fail closed if an expiry boundary fell between reads.
        return agent_hits(c, scope, query, exclude_id=exclude_id, limit=limit, aliases=False)
    more = []
    for row in rows:
        if row["id"] in matched:
            continue
        words = terms_added.intersection(tokens(row["title"] + " " + _excerpt(row["text"], terms, 2200)))
        if words:
            row["reasons"].append("术语扩展命中 " + "、".join(t for t in terms if t in words)[:64])
            row["score"] += min(4, len(words) * 1.5)
            # Bind an expanded hit to its exact vocabulary source. Do not imply
            # equivalence from a lone partial bigram or rewrite the stored text.
            row["_vocabulary"] = definitions
        more.append(row)
    more.sort(key=lambda x: (x["score"], x["seq"]), reverse=True)
    return (definitions + more)[:limit], terms, set(matched)


def diversify(rows: list[Row], terms: list[str], limit: int = 18) -> list[Row]:
    """Select complementary evidence instead of spending every slot on one subtopic.

    The initial score favors trustworthy material. During packet construction a
    document can also earn a bonus for each previously uncovered query term.
    Keep this separate from manual search so pagination stays deterministic.
    """
    if len(terms) < 2 or len(rows) < 2:
        return rows
    remaining = rows.copy()
    query = set(terms)
    matches = {
        r["id"]: query.intersection(tokens(r["title"] + " " + _excerpt(r["text"], terms, 2200)))
        for r in rows
    }
    covered: set[str] = set()
    selected = []

    def score(row: Row) -> float:
        gain = matches[row["id"]] - covered
        return row["score"] + min(len(gain), 10) * 2 + min(40, -row.get("lexical", 0)) * 0.15

    while remaining and len(selected) < limit:
        best = max(remaining, key=score)
        new = matches[best["id"]] - covered
        reasons = best["reasons"].copy()
        if covered and new:
            reasons.append("补足关键词 " + "、".join(t for t in terms if t in new)[:56])
        selected.append(
            {**best, "score": round(score(best), 3), "reasons": reasons, "_novel": bool(new)}
        )
        covered.update(new)
        remaining.remove(best)
    return selected + remaining


def _line(r: Row, text: str) -> str:
    # Do not serialize inspector-only annotations or unrelated metadata.
    if r["type"] == "memory":
        label = {
            "decision": "已确认决策",
            "instruction": "用户指令",
            "fact": "已确认事实",
            "inference": "推断·待核实",
            "proposal": "提案·待核实",
            "unverified": "待核实",
        }[r["kind"]]
        title = f"{label} v{r['version']} · {r['title']}"
    elif r["type"] == "task":
        title = f"任务 {r['task_state']} · {r['title']}"
    elif r["type"] == "workspace":
        title = r["title"]
    else:
        title = ("导入记录" if r["imported"] else "对话") + " · " + r["role"]
    if r.get("agent_name"):
        title += " · " + r["agent_name"]
    line = {"source": r["id"], "label": title, "content": text}
    if r["type"] == "memory" and (aliases := r.get("metadata", {}).get("aliases")):
        line.update(term=r["title"], aliases=aliases)
    if definitions := r.get("_vocabulary"):
        excerpt = normalize(text)
        for definition in definitions:
            names = [definition["title"], *definition["metadata"]["aliases"]]
            if any(glossary.matches(excerpt, normalize(n)) for n in names):
                line["also_known_as"] = names
                line["term_source"] = definition["id"]
                break
    return encode(line)


def budget_rows(
    rows: list[Row],
    budget: int,
    terms: list[str],
    session_id: str | None,
    cut: str | None,
    max_items: int = 18,
) -> tuple[list[Row], list[Row], str]:
    used = 0
    chosen, omitted, rendered, seen = [], [], [], set()
    for r in rows:
        text = r["text"]
        fingerprint = normalize(text)
        reason = ""
        if not fingerprint:
            continue
        if fingerprint in seen:
            reason = "重复内容"
        elif len(chosen) >= max_items:
            reason = "已达条目上限"
        if reason:
            omitted.append({"id": r["id"], "title": r["title"], "reason": reason})
            continue
        # Avoid a single source consuming the whole packet. Clip at a query match.
        ceiling = min(budget - used, max(136, int(budget * 0.45)))
        excerpt = _excerpt(text, terms, 2200)
        cost = estimate(_line(r, excerpt)) + (1 if chosen else 0)
        while cost > ceiling and len(excerpt) > 40:
            size = min(len(excerpt) - 8, int(len(excerpt) * (ceiling / max(cost, 1)) * 0.90))
            if size < 32:
                break
            excerpt = _excerpt(text, terms, size)
            cost = estimate(_line(r, excerpt)) + (1 if chosen else 0)
        if cost > ceiling:
            omitted.append({"id": r["id"], "title": r["title"], "reason": "上下文预算不足"})
            continue
        seen.add(fingerprint)
        entry = {
            k: r.get(k)
            for k in (
                "id",
                "title",
                "type",
                "role",
                "session_id",
                "session_title",
                "agent_id",
                "agent_name",
                "task_id",
                "kind",
                "version",
                "category",
                "score",
                "reasons",
                "created_at",
                "expires_at",
                "audience",
                "imported",
                "task_state",
                "previous_id",
            )
        }
        entry.update(
            text=excerpt,
            truncated=excerpt != text,
            tokens=cost,
            cross_session=bool(r.get("session_id") and r["session_id"] != session_id),
            updated=bool(cut and r["created_at"] > cut),
        )
        if names := r.get("metadata", {}).get("aliases"):
            entry["aliases"] = names
        chosen.append(entry)
        used += cost
        rendered.append(_line(r, excerpt))
    return chosen, omitted[:30], "\n".join(rendered)


def build_context(
    c: Conn,
    pid: str,
    sid: str,
    q: str,
    *,
    task_id: str | None = None,
    exclude_id: str | None = None,
    budget: int | None = None,
    _aliases: bool = True,
) -> Row:
    p = project(c, pid)
    session = get(c, "sessions", pid, sid)
    actor = get(c, "agents", pid, session["agent_id"])
    scope = Scope(pid, actor, task_id)
    task_request = None
    if task_id:
        task = get(c, "items", pid, task_id)
        require(
            task["type"] == "task" and task["agent_id"] == actor["id"], "任务未指派给当前 Agent", 403
        )
        require(can_access(c, scope, [task_id]), "此任务不可访问或引用的来源已失效", 403)
        task_request = (
            task["title"] if task["title"] == task["text"] else task["title"] + "\n" + task["text"]
        )
    tokens_limit = budget or actor["budget"]
    require(256 <= tokens_limit <= 32768, "上下文预算不在允许范围内")
    cut, at = session["last_context_at"], now()
    matching, terms, required = agent_hits(
        c, scope, q, limit=56, exclude_id=exclude_id, aliases=_aliases
    )
    entries: dict[str, Row] = {}

    def add(row: Row, base: float, why: str) -> None:
        if row["id"] == exclude_id:
            return
        if row["id"] not in entries:
            entries[row["id"]] = _result(row, terms, base, [why])
        else:
            entries[row["id"]]["reasons"].append(why)
            entries[row["id"]]["score"] += base

    for r in matching:
        entries[r["id"]] = r
    for r in _extra(c, scope, "k.pinned=1 AND k.state='active'", (), 16):
        add(r, 13, "项目置顶")
    if task_id:
        for r in _extra(c, scope, "(i.id=? OR i.task_id=?)", (task_id, task_id), 10):
            add(r, 13 if r["id"] == task_id else 5, "当前任务")
    for r in _extra(c, scope, "i.session_id=? AND i.type='message' AND i.role<>'tool'", (sid,), 7):
        add(r, 8 if r["role"] in {"agent", "result"} else 4, "同一会话的近期记录")
    if cut:
        for r in _extra(c, scope, "k.state='active' AND i.created_at>?", (cut,), 12):
            if r["id"] in entries or r["previous_id"] or r["kind"] == "instruction":
                add(
                    r,
                    12 if r["previous_id"] else 5,
                    "自上轮起已修订" if r["previous_id"] else "自上轮新增",
                )
    # Keep a thin task index even for a vague cold-start request.
    for r in _extra(c, scope, "t.state IN ('open','running','failed','interrupted','waiting')", (), 4):
        add(r, 4 if r["agent_id"] == actor["id"] else 1, "未完成的任务")
    if actor["access"] != "none" and p["files"]:
        entries["workspace"] = {
            "type": "workspace",
            "id": "workspace",
            "title": "工作区目录",
            "text": " · ".join(p["files"][:80]),
            "created_at": p["updated_at"],
            "audience": [FILE_GRANT],
            "score": 1.6,
            "reasons": ["项目结构 · 可用文件工具查看"],
        }
    # An earlier identical question has no additional evidence. It can otherwise
    # win every novelty bonus and displace the answer it was asking for.
    redundant = []
    query_normalized = normalize(q)
    for key, row in tuple(entries.items()):
        if key == task_id and task_request == q:
            redundant.append({"id": key, "title": row["title"], "reason": "任务全文已在本轮请求中"})
            del entries[key]
            continue
        if (
            row["type"] == "message"
            and row.get("role") == "user"
            and normalize(row["text"]) == query_normalized
        ):
            redundant.append({"id": key, "title": row["title"], "reason": "与本轮请求重复"})
            del entries[key]
    # An exact multi-term title match carries strong topical evidence even
    # when the same words already appeared in a previous turn or a task.
    query_set = set(terms)
    for row in entries.values():
        if row["type"] != "memory":
            continue
        title_terms = set(tokens(row["title"], query=True))
        if len(title_terms) >= 2 and title_terms.issubset(query_set):
            row["score"] += 5
            row["reasons"].append("完整命中知识标题")
            row["_title_match"] = True
    ranked = sorted(entries.values(), key=lambda r: (r["score"], r["created_at"]), reverse=True)
    ranked = diversify(ranked, terms)
    # A budget is a ceiling. Do not fill it with weak repeats when a small number
    # of items already covers the request. Always retain explicit structural ties.
    best = max((r["score"] for r in ranked if "lexical" in r), default=0)
    floor = min(14, best / 2)
    # Covering a keyword in a task description does not make a related
    # decision or failure redundant. Keep one strongly linked record per
    # facet when it shares most of a leading task's matched title.
    anchors = [
        query_set.intersection(tokens(r["title"]))
        for r in ranked[:4]
        if r["type"] == "task" and r.get("task_state") not in {"done", "cancelled"}
    ]
    useful, low = [], []
    matched_categories: set[str] = set()
    for row in ranked:
        linked = False
        if (
            anchors
            and row["type"] == "memory"
            and row.get("kind") in {"instruction", "decision", "fact"}
            and row.get("category") not in matched_categories
        ):
            title_terms = set(tokens(row["title"]))
            linked = any(len(a & title_terms) >= max(2, math.ceil(0.7 * len(a))) for a in anchors)
            if linked:
                matched_categories.add(row["category"])
                row["reasons"].append("与未完成任务的主题相符")
        structural = (
            row.get("pinned")
            or row["id"] in required
            or row.get("session_id") == sid
            or (task_id and row.get("task_id") == task_id)
            or (row["type"] == "task" and row.get("agent_id") == actor["id"])
            or row["type"] == "workspace"
            or (cut and row.get("previous_id") and row["created_at"] > cut)
        )
        if structural or linked or row.get("_title_match") or row.get("_novel") or row["score"] >= floor:
            useful.append(row)
        else:
            low.append({"id": row["id"], "title": row["title"], "reason": "关联较弱且未补充新关键词"})
    selected, omitted, rendered = budget_rows(useful, tokens_limit, terms, sid, cut)
    if required - {r["id"] for r in selected}:
        # No derived hints (including scores and reasons) may escape the
        # budget, audience or invalidation of their source vocabulary.
        return build_context(
            c, pid, sid, q, task_id=task_id, exclude_id=exclude_id, budget=budget, _aliases=False
        )
    omitted = (omitted + low + redundant)[:30]
    # The owner can inspect why old versions were excluded. Their bodies never
    # reach the generated prompt or an agent-facing search tool.
    conditions, args = scope.visibility()
    retired = c.execute(
        """SELECT i.id,i.title,k.state,k.version,k.changed_by,k.changed_at
        FROM knowledge k JOIN items i ON i.id=k.id WHERE """
        + " AND ".join(conditions)
        + " AND k.state<>'active' ORDER BY i.seq DESC LIMIT 12",
        args,
    ).fetchall()
    used = sum(r["tokens"] for r in selected)
    assert used <= tokens_limit
    inputs = [r["id"] for r in selected]
    workspace, restricted = source_requirements(c, pid, inputs + ([task_id] if task_id else []))
    return {
        "as_of": at,
        "since": cut,
        "query": q,
        "budget": tokens_limit,
        "used": used,
        "estimator": "astra-v1",
        "items": selected,
        "omitted": omitted,
        "retired": retired,
        "rendered": rendered,
        "workspace_used": workspace or "workspace" in inputs,
        "restricted": bool(session["private"] or restricted),
    }


def stale_refs(c: Conn, pid: str, ids: list[str]) -> list[Row]:
    if not ids:
        return []
    return c.execute(
        """SELECT i.id,i.title,i.excluded,k.state,k.changed_by FROM items i
        LEFT JOIN knowledge k ON k.id=i.id WHERE i.project_id=? AND i.id IN (SELECT value FROM json_each(?))
        AND (i.excluded<>'' OR i.expires_at<=?)""",
        (pid, encode(ids), now()),
    ).fetchall()
