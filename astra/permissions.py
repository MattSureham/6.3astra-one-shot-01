"""Owner-selected limits for one run, in addition to identity and file access checks."""

from typing import Literal

from .db import require

ToolScope = Literal["all", "workspace", "read", "answer"]
READ_TOOLS = frozenset({"tasks", "search", "list", "read", "grep"})
FILE_CHANGES = frozenset({"write", "edit"})
SCOPES = {
    "answer": frozenset(),
    "read": READ_TOOLS,
    "workspace": READ_TOOLS | FILE_CHANGES,
    "all": READ_TOOLS | FILE_CHANGES | {"remember", "create_task", "set_task", "send", "delegate"},
}


def allowed(scope: str, tool: str) -> bool:
    return tool in SCOPES.get(scope, ())


def fixed_scope(requested: ToolScope | None, stored: ToolScope) -> ToolScope:
    """A retry or a later start of a task must not silently relax the original choice."""
    require(requested is None or requested == stored, "任务或重试需要保持原工具范围", 409)
    require(stored in SCOPES, "无法识别原工具范围", 409)
    return stored
