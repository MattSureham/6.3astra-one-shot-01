"""Owner-confirmed project vocabulary. Expand only a whole, authorized phrase."""

from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING

from .db import Conn, require
from .items import normalize, tokens

if TYPE_CHECKING:
    from .retrieval import Scope


def names(key: str, values: list[str]) -> list[str]:
    """Normalize for comparison, preserve spelling for the UI and the model."""
    require(isinstance(values, list) and len(values) <= 8, "每个术语最多添加 8 个别名")
    seen = {normalize(key)}
    found = []
    for value in values:
        require(
            isinstance(value, str)
            and 2 <= len(value.strip()) <= 64
            and not any(ord(ch) < 32 for ch in value),
            "术语别名需为 2–64 个可见字符",
        )
        alias = value.strip()
        normal = normalize(alias)
        require(len(normal) >= 2 and tokens(normal), "请使用可检索的词语作为别名")
        if normal not in seen:
            seen.add(normal)
            found.append(alias)
    return found


def matches(text: str, phrase: str) -> bool:
    # English identifiers must be whole names. Chinese words often occur inside
    # sentences without spaces, including directly next to English acronyms.
    if phrase not in text:
        return False
    before = r"(?<![a-z0-9_])" if phrase[0].isascii() and phrase[0].isalnum() else ""
    after = r"(?![a-z0-9_])" if phrase[-1].isascii() and phrase[-1].isalnum() else ""
    return re.search(before + re.escape(phrase) + after, text) is not None


def expand(c: Conn, scope: Scope, query: str) -> tuple[str, dict[str, str]]:
    """Use at most three unambiguous matches and never expand recursively.

    Active, confirmed term rows are indexed separately. Never expose other
    scopes through collisions, stale versions, or invisible project vocabulary.
    """
    text = normalize(query)
    if not text:
        return query, {}
    conditions, args = scope.sql()
    rows = c.execute(
        """SELECT i.id,i.title,i.metadata FROM knowledge k JOIN items i ON k.id=i.id
        WHERE k.project_id=? AND k.category='term' AND k.kind='fact' AND k.state='active'
        AND json_array_length(i.metadata,'$.aliases')>0 AND """
        + " AND ".join(conditions),
        (scope.pid, *args),
    )
    groups: dict[str, list[tuple[str, str, list[str]]]] = {}
    for row in rows:
        terms = [row["title"], *json.loads(row["metadata"])["aliases"]]
        for value in terms:
            phrase = normalize(value)
            if len(phrase) >= 2 and matches(text, phrase):
                groups.setdefault(phrase, []).append((row["id"], value, terms))
    result = {}
    extra = []
    for phrase, candidates in sorted(groups.items(), key=lambda e: (-len(e[0]), e[0])):
        if len(candidates) != 1:
            continue
        mid, value, terms = candidates[0]
        if mid in result:
            continue
        result[mid] = value
        extra.extend(t for t in terms if normalize(t) != phrase)
        if len(result) == 3:
            break
    return " ".join([query, *extra]), result
