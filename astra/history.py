"""Explicit-file import only. No discovery, traversal or access to a CLI home."""

from __future__ import annotations

import hashlib
from pathlib import Path

from .db import Conn, Row, encode, event, insert, now, require, uid
from .items import add_item, check_audience, digest
from .memory import timestamp
from .projects import create_session, project


def ingest(
    c: Conn,
    pid: str,
    parsed: Row,
    filename: str,
    *,
    audience: list[str] | None = None,
    preview: bool = False,
) -> Row:
    project(c, pid, writable=True)
    name = Path(filename.replace("\\", "/")).name[:200] or "history.json"
    records = parsed["records"]
    errors = list(parsed["errors"])
    scope = check_audience(c, pid, audience or [])
    identity = parsed["external_id"] or "file:" + name
    fmt = parsed["format"]
    existing = c.execute(
        "SELECT * FROM imports WHERE project_id=? AND format=? AND identity=?", (pid, fmt, identity)
    ).fetchone()
    aliases = []
    if not parsed["external_id"] and records:
        # Stable across filenames, formatting changes and repeated previews.
        # Never merge a different runtime's sessions by coincidental text.
        fingerprint = hashlib.sha256()
        for record in records:
            identity_record = [record[k] for k in ("external_id", "role", "text", "timestamp")]
            fingerprint.update(encode(identity_record).encode("utf-8") + b"\n")
        aliases = ["content:" + fingerprint.hexdigest(), identity]
        matches = c.execute(
            """SELECT f.* FROM import_aliases a JOIN imports f ON f.id=a.import_id
            WHERE a.project_id=? AND f.project_id=? AND a.format=? AND a.alias IN (?,?)""",
            (pid, pid, fmt, *aliases),
        ).fetchall()
        for match in matches:
            require(
                not existing or existing["id"] == match["id"],
                "文件名与内容指向不同会话，请显式指定会话 ID",
                409,
            )
            existing = match
        if existing:
            identity = existing["identity"]
    title = (parsed["title"] or name)[:160]
    import_id, session_id = None, None
    imported = 0
    duplicates = 0
    seen = {}
    if existing:
        import_id, session_id = existing["id"], existing["session_id"]
        seen = {
            r["external_id"]: r["digest"]
            for r in c.execute(
                "SELECT external_id,digest FROM imported_records WHERE import_id=?", (import_id,)
            )
        }
        original = c.execute(
            "SELECT audience,title FROM items WHERE session_id=? LIMIT 1", (session_id,)
        ).fetchone()
        if original:
            require(original["audience"] == encode(scope), "增量导入请沿用此会话原有可见范围", 409)
            title = original["title"]
    elif records and not preview:
        import_id = uid("imp")
        session_id = create_session(c, pid, None, title, imported=True)["id"]
        insert(
            c,
            "imports",
            dict(
                id=import_id,
                project_id=pid,
                session_id=session_id,
                identity=identity,
                filename=name,
                format=fmt,
                created_at=now(),
            ),
        )
    for record in records:
        key = record["external_id"]
        checksum = digest(encode([record["role"], record["text"], record["timestamp"]]))
        if key in seen:
            if seen[key] == checksum:
                duplicates += 1
            else:
                errors.append(
                    {"line": record["line"], "message": "此原始 ID 对应的内容已改变，原记录已保留"}
                )
            continue
        seen[key] = checksum
        imported += 1
        if preview:
            continue
        item = add_item(
            c,
            pid,
            "message",
            title,
            record["text"],
            role=record["role"],
            session=session_id,
            audience=scope,
            created_at=timestamp(record["timestamp"]),
            metadata={"import_id": import_id, "format": fmt, "line": record["line"]},
        )
        insert(
            c,
            "imported_records",
            dict(
                import_id=import_id,
                item_id=item["id"],
                external_id=key,
                raw=encode(record["raw"]),
                line=record["line"],
                digest=checksum,
            ),
        )
    if aliases and import_id and not preview:
        c.executemany(
            "INSERT OR IGNORE INTO import_aliases(project_id,format,alias,import_id) VALUES (?,?,?,?)",
            [(pid, fmt, alias, import_id) for alias in aliases],
        )
    if imported and not preview:
        c.execute("UPDATE sessions SET updated_at=? WHERE id=?", (now(), session_id))
        event(
            c,
            pid,
            "history.imported",
            {"count": imported, "duplicates": duplicates, "format": fmt},
            session_id,
        )
    return {
        "preview": preview,
        "session_id": session_id,
        "title": title,
        "format": fmt,
        "identity": identity,
        "count": imported,
        "duplicates": duplicates,
        "skipped": parsed["skipped"],
        "errors": errors[:100],
        "error_count": len(errors),
        "total": len(records),
        "sample": [{"text": r["text"][:300], "role": r["role"], "line": r["line"]} for r in records[:3]],
    }
