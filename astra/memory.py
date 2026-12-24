"""Versioned knowledge with conservative promotion and append-only evidence."""

from __future__ import annotations

import json
from datetime import UTC, datetime

from . import glossary
from .db import Conn, DomainError, Row, encode, event, get, insert, now, one, require, uid
from .items import add_item, check_audience, decode_item, digest, exclude, inherit_rules, link, normalize

KINDS = {"fact", "instruction", "decision", "proposal", "inference", "unverified"}
CATEGORIES = {
    "goal",
    "structure",
    "progress",
    "decision",
    "issue",
    "failure",
    "constraint",
    "consensus",
    "dispute",
    "file",
    "term",
    "character",
    "timeline",
    "event",
    "note",
}
MEMORY_SQL = """
SELECT i.*, k.key_norm, k.version, k.kind, k.category, k.state, k.reason, k.previous_id,
 k.changed_by, k.changed_at, k.change_reason, k.pinned, k.digest, a.name agent_name,
 s.title session_title, (SELECT COUNT(*) FROM sources x WHERE x.memory_id=i.id AND x.project_id=i.project_id) source_count
FROM items i JOIN knowledge k ON i.id=k.id
LEFT JOIN agents a ON i.agent_id=a.id LEFT JOIN sessions s ON i.session_id=s.id
"""


def timestamp(value: str | None) -> str | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value)
        require(dt.tzinfo is not None, "时间必须带时区")
        return dt.astimezone(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")
    except (ValueError, OverflowError) as exc:
        raise DomainError("请使用包含时区的 ISO 时间") from exc


def _source(
    c: Conn, project: str, target: str, source: Row | None, actor: str | None, note: str
) -> None:
    insert(
        c,
        "sources",
        dict(
            id=uid("src"),
            project_id=project,
            memory_id=target,
            item_id=source["id"] if source else None,
            actor_id=actor,
            note=note,
            created_at=now(),
        ),
    )
    if source and source["type"] == "message":
        # The original conversation is retained in the owner's archive. Retrieval
        # uses the controlled version instead, even for the originating session.
        ids = [source["id"]]
        if source["run_id"]:
            ids += [
                x["id"]
                for x in c.execute(
                    "SELECT id FROM items WHERE project_id=? AND run_id=? AND type='message'",
                    (project, source["run_id"]),
                )
            ]
        exclude(c, project, ids, "versioned_source", cascade=False)


def _retire(c: Conn, project: str, key: str, state: str, reason: str, by: str | None = None) -> None:
    c.execute(
        """UPDATE knowledge SET state=?,changed_by=?,changed_at=?,change_reason=?
                 WHERE project_id=? AND id=?""",
        (state, by, now(), reason, project, key),
    )
    exclude(c, project, [key], state)
    # A source may have been referenced independently before it became versioned.
    raw = [
        r["item_id"]
        for r in c.execute(
            """SELECT item_id FROM sources WHERE memory_id=? AND project_id=? AND item_id IS NOT NULL""",
            (key, project),
        )
    ]
    # A source controls the entire raw turn including its prompt, paired
    # replies and tool records. Those records can have different descendants.
    if raw:
        raw = [
            r["id"]
            for r in c.execute(
                """WITH originals AS (
                    SELECT id, run_id FROM items WHERE type='message' AND project_id=?
                    AND id IN (SELECT value FROM json_each(?))
                )
                SELECT id FROM items WHERE project_id=? AND type='message' AND
                 (id IN (SELECT id FROM originals) OR run_id IN (SELECT run_id FROM originals))""",
                (project, encode(raw), project),
            )
        ]
        exclude(c, project, raw, "versioned_source")


def expire(c: Conn, project: str) -> int:
    ids = [
        row["id"]
        for row in c.execute(
            """
    SELECT id FROM items WHERE project_id=? AND expires_at IS NOT NULL AND expires_at<=?
      AND type='memory' AND excluded IN ('','conflict')
    """,
            (project, now()),
        )
    ]
    for key in ids:
        _retire(c, project, key, "expired", "已到有效期")
    if ids:
        event(c, project, "memory.expired", {"ids": ids})
    return len(ids)


def memory(c: Conn, project: str, key: str) -> Row:
    return decode_item(one(c, MEMORY_SQL + " WHERE i.project_id=? AND i.id=?", (project, key)))


def versions(c: Conn, project: str, key: str) -> list[Row]:
    k = get(c, "knowledge", project, key)
    result = [
        decode_item(r)
        for r in c.execute(
            MEMORY_SQL
            + """
      WHERE i.project_id=? AND k.key_norm=? ORDER BY k.version DESC""",
            (project, k["key_norm"]),
        )
    ]
    for row in result:
        row["sources"] = c.execute(
            """SELECT x.*, a.name actor_name FROM sources x LEFT JOIN agents a
          ON a.id=x.actor_id WHERE x.project_id=? AND x.memory_id=? ORDER BY x.created_at""",
            (project, row["id"]),
        ).fetchall()
    return result


def list_memory(
    c: Conn, project: str, *, state: str = "current", offset: int = 0, limit: int = 200, q: str = ""
) -> list[Row]:
    conditions = ["i.project_id=?"]
    args = [project]
    if state == "current":
        conditions.append("k.state IN ('active','conflict')")
    elif state == "history":
        conditions.append("k.state NOT IN ('active','conflict')")
    elif state != "all":
        conditions.append("k.state=?")
        args.append(state)
    if q:
        conditions.append("""(instr(lower(i.title),lower(?))>0 OR instr(lower(i.text),lower(?))>0
            OR EXISTS (SELECT 1 FROM json_each(i.metadata,'$.aliases') WHERE instr(lower(value),lower(?))>0))""")
        args.extend([q, q, q])
    return [
        decode_item(r)
        for r in c.execute(
            MEMORY_SQL
            + " WHERE "
            + " AND ".join(conditions)
            + " ORDER BY (k.state='conflict') DESC, k.pinned DESC, i.seq DESC LIMIT ? OFFSET ?",
            (*args, limit, offset),
        )
    ]


_INHERIT = object()


def remember(
    c: Conn,
    project: str,
    *,
    key: str,
    text: str,
    category: str | None = None,
    aliases: list[str] | None = None,
    kind: str | None = None,
    reason: str = "",
    audience: list[str] | None = None,
    expires_at: str | None | object = _INHERIT,
    pinned: bool | None = None,
    expected_id: str | None = None,
    source_id: str | None = None,
    actor_id: str | None = None,
    dependencies: list[str] | None = None,
    resolve_id: str | None = None,
) -> Row:
    """Compare-and-swap. On contention the losing proposal is preserved, not overwritten."""
    require(isinstance(key, str) and 0 < len(key.strip()) <= 160, "知识标题需为 1–160 个字符")
    require(isinstance(text, str) and 0 < len(text.strip()) <= 20000, "知识内容需为 1–20000 个字符")
    require(isinstance(reason, str) and len(reason) <= 4000, "原因过长")
    expire(c, project)
    base = memory(c, project, expected_id) if expected_id and not actor_id else None
    if resolve_id and not source_id:
        source_id = resolve_id
    inherited = audience is None
    category = category if category is not None else (base["category"] if base else "note")
    kind = kind if kind is not None else (base["kind"] if base else "fact")
    require(kind in KINDS and category in CATEGORIES, "未知知识类型或分类")
    if expires_at is _INHERIT:
        expires_at = base["expires_at"] if base else None
    if pinned is None:
        pinned = bool(base and base["pinned"])
    key, text = key.strip(), text.strip()
    eligible = not actor_id and category == "term" and kind == "fact"
    require(eligible or not aliases, "只有项目所有者确认的领域术语可以配置别名")
    if aliases is None and base and eligible:
        aliases = base["metadata"].get("aliases")
    aliases = glossary.names(key, aliases or [])
    norm = normalize(key)
    source = get(c, "items", project, source_id) if source_id else None
    if actor_id:
        get(c, "agents", project, actor_id)
        require(source and source["agent_id"] == actor_id, "Agent 必须提供本项目来源")
        kind = kind if kind in {"inference", "proposal", "unverified"} else "unverified"
        pinned, expected_id, resolve_id = False, None, None
        audience = json.loads(source["audience"])
    # Unspecified visibility must cover both the original and any new source.
    # Multiple independent grants are ANDed by inherit_rules below.
    if audience is None:
        audience = (json.loads(source["audience"]) if source else []) or (
            base["audience"] if base else []
        )
    audience = check_audience(c, project, audience or [])
    require(expires_at is None or isinstance(expires_at, str), "无效有效期")
    until = timestamp(expires_at)
    if until:
        require(until > now(), "有效期必须晚于当前时间")
    active = c.execute(
        MEMORY_SQL + " WHERE k.project_id=? AND k.key_norm=? AND k.state='active'", (project, norm)
    ).fetchone()
    if expected_id:
        require(
            get(c, "knowledge", project, expected_id)["key_norm"] == norm, "不能用其他知识的版本更新"
        )
    if resolve_id:
        target = get(c, "knowledge", project, resolve_id)
        require(
            target["state"] == "conflict" and target["key_norm"] == norm, "冲突已解决或标题不匹配", 409
        )
        require(reason.strip(), "请记录解决分歧的理由")
    # Preserve digests of all earlier versions that had no aliases.
    parts = [text, kind, category, audience, until, bool(pinned)]
    if aliases:
        parts.append(sorted(map(normalize, aliases)))
    signature = digest(encode(parts))
    same = c.execute(
        MEMORY_SQL
        + """ WHERE k.project_id=? AND k.key_norm=? AND k.digest=?
          AND k.state IN ('active','conflict') ORDER BY (k.state='active') DESC LIMIT 1""",
        (project, norm, signature),
    ).fetchone()
    if same and not resolve_id and not (expected_id and same["state"] == "conflict"):
        _source(c, project, same["id"], source, actor_id, reason or "相同内容，追加来源")
        event(c, project, "memory.corroborated", {"id": same["id"]})
        return {**memory(c, project, same["id"]), "outcome": "duplicate"}

    current_id = active["id"] if active else None
    conflict = current_id != expected_id
    # Re-using a retired key is an explicit human decision. An agent may only
    # re-propose it as a conflict, never silently resurrect it.
    prev = c.execute(
        "SELECT id,version FROM knowledge WHERE project_id=? AND key_norm=? ORDER BY version DESC LIMIT 1",
        (project, norm),
    ).fetchone()
    if not active and prev and actor_id:
        conflict = True
    if active and not conflict:
        require(reason.strip(), "替换已有知识时请记录原因")
    new_id = uid("mem")
    state = "conflict" if conflict else "active"
    version = (prev["version"] if prev else 0) + 1
    if active and not conflict:
        _retire(c, project, active["id"], "superseded", reason, new_id)
    if resolve_id and not conflict:
        _retire(c, project, resolve_id, "superseded", reason, new_id)
    row = add_item(
        c,
        project,
        "memory",
        key,
        text,
        item_id=new_id,
        role=kind,
        agent=actor_id or (source or {}).get("agent_id"),
        session=(source or {}).get("session_id"),
        task=(source or {}).get("task_id"),
        run=(source or {}).get("run_id"),
        audience=audience,
        expires_at=until,
        excluded="conflict" if conflict else "",
        metadata={"category": category, "version": version, **({"aliases": aliases} if aliases else {})},
    )
    insert(
        c,
        "knowledge",
        dict(
            id=new_id,
            project_id=project,
            key_norm=norm,
            version=version,
            kind=kind,
            category=category,
            state=state,
            reason=reason,
            previous_id=expected_id or current_id or (prev or {}).get("id"),
            pinned=int(pinned),
            digest=signature,
        ),
    )
    _source(c, project, new_id, source, actor_id, reason or ("Agent 提交" if actor_id else "用户录入"))
    if dependencies and actor_id:
        link(c, project, dependencies, row["id"])
    if base and (inherited or audience == base["audience"]):
        inherit_rules(c, [base["id"]], new_id)
    if source and not actor_id and (inherited or audience == json.loads(source["audience"])):
        inherit_rules(c, [source["id"]], new_id)
    event(
        c,
        project,
        "memory." + state,
        {"id": new_id, "version": version},
        row["session_id"],
        row["run_id"],
    )
    return {**memory(c, project, new_id), "outcome": "conflict" if conflict else "saved"}


def revoke(c: Conn, project: str, key: str, reason: str) -> Row:
    require(reason.strip(), "请记录撤销原因")
    before = get(c, "knowledge", project, key)
    require(before["state"] in ("active", "conflict"), "此版本已失效", 409)
    _retire(c, project, key, "revoked", reason)
    event(c, project, "memory.revoked", {"id": key})
    return memory(c, project, key)
