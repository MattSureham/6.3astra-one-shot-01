"""Canonical evidence, visibility and the lexical projection used by search."""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata

from .db import Conn, Row, encode, get, insert, now, require, uid

# FTS5's default tokenizer treats a Han clause as one very long word.
_LEXEMES = re.compile(r"[\u3400-\u9fff\uf900-\ufaff]+|[^\W_\u3400-\u9fff\uf900-\ufaff]+", re.UNICODE)
_STOPS = frozenset(
    """
the with and for what are was our how this your can from into about that please you
is have continue previous it in an to of a on be as do me would could using
继续 之前 现在 这个 项目 我们 需要 根据 进行 关于 完成 之前 的是 什么 如何 以及 其中
""".split()
)


def normalize(s: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", s).casefold().split())


def digest(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


def tokens(s: str, *, query: bool = False) -> list[str]:
    result = []
    for word in _LEXEMES.findall(normalize(s)):
        if ("\u3400" <= word[0] <= "\u9fff" or "\uf900" <= word[0] <= "\ufaff") and len(word) > 1:
            result.extend(word[i : i + 2] for i in range(len(word) - 1))
        else:
            result.append(word[:96])
    if not query:
        return result
    unique = list(dict.fromkeys(result))
    useful = [w for w in unique if w not in _STOPS]
    terms = useful or unique
    if len(terms) <= 96:
        return terms
    # Keep more than just the two ends of a long request. Contiguous samples
    # preserve adjacent Han bigrams, paths and identifier fragments.
    middle = terms[24:-24]
    sampled = []
    for part in range(12):
        start = part * (len(middle) - 4) // 11
        sampled.extend(middle[start : start + 4])
    return terms[:24] + sampled + terms[-24:]


def index(c: Conn, seq: int, title: str, text: str) -> None:
    c.execute(
        "INSERT INTO terms(rowid,title,body) VALUES (?,?,?)",
        (seq, " ".join(tokens(title)), " ".join(tokens(text[:120000]))),
    )


FILE_GRANT = "workspace:read"


def needs_identity(grants: list[str]) -> bool:
    return bool(grants) and FILE_GRANT not in grants


def source_requirements(c: Conn, project: str, ids: list[str]) -> tuple[bool, bool]:
    """Return workspace and identity requirements, including inherited rules.

    Do not infer these flags solely from snippets. A task may be the current
    request and need no extra snippet, or combine file and role restrictions.
    """
    if not ids:
        return False, False
    rows = c.execute(
        """WITH inputs AS (
        SELECT id,audience FROM items WHERE project_id=? AND id IN (SELECT value FROM json_each(?))
        )
        SELECT audience AS labels FROM inputs WHERE audience<>'[]'
        UNION SELECT labels FROM inherited_rules WHERE item_id IN (SELECT id FROM inputs)""",
        (project, encode(ids)),
    )
    grants = [json.loads(r["labels"]) for r in rows]
    return any(FILE_GRANT in labels for labels in grants), any(
        needs_identity(labels) for labels in grants
    )


def require_file_access(c: Conn, item_id: str) -> None:
    """A turn may have both an identity restriction and a file grant."""
    c.execute(
        "INSERT OR IGNORE INTO inherited_rules(item_id,labels) VALUES (?,?)",
        (item_id, encode([FILE_GRANT])),
    )


def visible_to(actor: Row, task_id: str | None = None) -> list[str]:
    labels = ["agent:" + actor["id"], "role:" + actor["role"]]
    if actor.get("access") in {"read", "review"}:
        labels.append(FILE_GRANT)
    if task_id:
        labels.append("task:" + task_id)
    return labels


def check_audience(c: Conn, project: str, audience: list[str]) -> list[str]:
    require(isinstance(audience, list) and len(audience) <= 100, "可见范围格式错误")
    for token in audience:
        require(isinstance(token, str), "可见范围格式错误")
        if token in {"owner", FILE_GRANT}:
            continue
        mode, sep, key = token.partition(":")
        require(sep and 0 < len(key) <= 128, "可见范围格式错误")
        if mode == "agent":
            get(c, "agents", project, key)
        elif mode == "task":
            get(c, "tasks", project, key)
        else:
            require(mode == "role", "可见范围必须为角色、任务或 Agent")
    return sorted(set(audience))


def decode_item(record: Row) -> Row:
    obj = dict(record)
    obj["audience"] = json.loads(obj["audience"])
    obj["metadata"] = json.loads(obj["metadata"])
    return obj


def add_item(
    c: Conn,
    project: str,
    item_type: str,
    title: str,
    text: str,
    *,
    role: str = "",
    agent: str | None = None,
    session: str | None = None,
    task: str | None = None,
    run: str | None = None,
    audience: list[str] | None = None,
    created_at: str | None = None,
    expires_at: str | None = None,
    excluded: str = "",
    metadata: Row | None = None,
    parents: list[str] | None = None,
    item_id: str | None = None,
) -> Row:
    item_id = item_id or uid({"memory": "mem", "task": "tsk", "message": "msg"}[item_type])
    row = dict(
        id=item_id,
        project_id=project,
        type=item_type,
        title=title,
        text=text,
        role=role,
        agent_id=agent,
        session_id=session,
        task_id=task,
        run_id=run,
        audience=encode(audience or []),
        created_at=created_at or now(),
        expires_at=expires_at,
        excluded=excluded,
        metadata=encode(metadata or {}),
    )
    insert(c, "items", row)
    seq = c.execute("SELECT last_insert_rowid() n").fetchone()["n"]
    aliases = (metadata or {}).get("aliases", []) if item_type == "memory" else []
    index(c, seq, " ".join([title, *aliases]), text)
    if parents:
        link(c, project, parents, item_id)
    return decode_item({**row, "seq": seq})


def inherit_rules(c: Conn, parents: list[str], child: str) -> None:
    if not parents:
        return
    values = encode(list(set(parents)))
    c.execute(
        """
      INSERT OR IGNORE INTO inherited_rules(item_id,labels)
      SELECT ?,audience FROM items WHERE id IN (SELECT value FROM json_each(?)) AND audience<>'[]'
      UNION ALL SELECT ?,labels FROM inherited_rules WHERE item_id IN (SELECT value FROM json_each(?))
    """,
        (child, values, child, values),
    )


def link(c: Conn, project: str, parents: list[str], child: str) -> None:
    c.executemany(
        """
      INSERT OR IGNORE INTO dependencies(parent_id,child_id)
      SELECT id,? FROM items WHERE project_id=? AND id=? AND id<>?
    """,
        [(child, project, parent, child) for parent in set(parents)],
    )
    inherit_rules(c, parents, child)


def derived_from_request(c: Conn, run: Row, item: str) -> None:
    """Keep an invalidation edge separate from the grants of an addressed message.

    The user's input is never search evidence while its run is in progress. Its
    data still contributed to tasks, results and messages sent by this turn.
    Those use their own checked audiences and the grants from their evidence.
    """
    c.execute(
        "INSERT OR IGNORE INTO dependencies(parent_id,child_id) VALUES (?,?)",
        (run["input_id"], item),
    )
    c.execute(
        """INSERT OR IGNORE INTO inherited_rules(item_id,labels)
           SELECT ?, labels FROM inherited_rules WHERE item_id=? AND labels=?""",
        (item, run["input_id"], encode([FILE_GRANT])),
    )


def exclude(c: Conn, project: str, ids: list[str], reason: str, *, cascade: bool = True) -> None:
    if not ids:
        return
    # Only raw material and its derived outputs are retired automatically. A human
    # confirmation of a different decision establishes an independent authority.
    marks = ",".join("?" for _ in ids)
    c.execute(
        f"UPDATE items SET excluded=? WHERE project_id=? AND id IN ({marks})", (reason, project, *ids)
    )
    if cascade:
        c.execute(
            f"""
        WITH RECURSIVE affected(id) AS (
          SELECT child_id FROM dependencies WHERE parent_id IN ({marks})
          UNION
          SELECT d.child_id FROM dependencies d JOIN affected a ON d.parent_id=a.id
        )
        UPDATE items SET excluded='stale_dependency'
         WHERE project_id=? AND excluded IN ('','conflict') AND id IN (SELECT id FROM affected)
           AND (type<>'memory' OR id IN (SELECT id FROM knowledge WHERE kind IN ('proposal','inference','unverified')))
        """,
            (*ids, project),
        )
        c.execute(
            """UPDATE knowledge SET state='revoked',changed_at=?,change_reason='上游证据已失效'
         WHERE project_id=? AND state IN ('active','conflict') AND id IN
           (SELECT id FROM items WHERE project_id=? AND type='memory' AND excluded='stale_dependency')""",
            (now(), project, project),
        )


def restricted(audience: list[str], actor: Row, task: str | None = None) -> bool:
    return bool(audience) and not set(visible_to(actor, task)).intersection(audience)
