"""Public request models. Authority and actor identity are never client-supplied for model tools."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from .permissions import ToolScope
from .projects import Input


class SessionInput(Input):
    agent_id: str
    title: str = Field(default="", max_length=160)
    private: bool = False


class ArchiveInput(Input):
    archived: bool


class ProviderConsent(Input):
    """Snapshot accepted by the owner for one external run."""

    agent_id: str
    runtime: str
    model: str
    updated_at: str


class ChatInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(default="", max_length=32000)
    task_id: str | None = None
    retry_of: str | None = None
    tool_scope: ToolScope | None = None
    provider_consent: ProviderConsent | None = None


class KnowledgeInput(Input):
    aliases: list[str] | None = Field(default=None, max_length=8)
    key: str = Field(min_length=1, max_length=160)
    text: str = Field(min_length=1, max_length=20000)
    category: str = "note"
    kind: str = "fact"
    reason: str = Field(default="", max_length=4000)
    audience: list[str] | None = None
    expires_at: str | None = None
    pinned: bool = False
    expected_id: str | None = None
    source_id: str | None = None
    resolve_id: str | None = None


class RevokeInput(Input):
    reason: str = Field(min_length=1, max_length=4000)


class TaskInput(Input):
    title: str = Field(min_length=1, max_length=160)
    text: str = Field(default="", max_length=20000)
    agent_id: str
    parent_id: str | None = None
    session_id: str | None = None
    private: bool = False
    deliverable: str = Field(default="", max_length=4096)
    tool_scope: ToolScope = "all"
    start: bool = False
    provider_consent: ProviderConsent | None = None


class TaskUpdate(Input):
    state: Literal["open", "done", "cancelled"]
    reassign: str | None = None


class PeerInput(Input):
    sender: str
    recipient: str
    text: str = Field(min_length=1, max_length=20000)


class HistoryInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    filename: str = Field(min_length=1, max_length=300)
    format: Literal["auto", "codex", "claude", "generic"] = "auto"
    data: str = Field(min_length=1, max_length=64 * 1024 * 1024)
    audience: list[str] = Field(default_factory=list)
    preview: bool = True


class DecisionInput(Input):
    approve: bool


class PreviewInput(Input):
    session_id: str
    query: str = Field(default="", max_length=32000)
    task_id: str | None = None
    budget: int | None = Field(default=None, ge=256, le=32768)


class RenameInput(Input):
    name: str = Field(min_length=1, max_length=96)
