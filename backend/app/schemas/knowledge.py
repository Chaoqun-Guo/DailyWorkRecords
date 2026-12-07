"""Knowledge base and Tag Pydantic schemas."""

from typing import Literal
from pydantic import BaseModel, Field

KnowledgeType = Literal["memory", "article"]
ReadingStatus = Literal["unread", "reading", "read"]
EntityNodeType = Literal["record", "knowledge", "problem", "project"]


class TagCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=64)
    color: str = Field(default="#607D8B", pattern=r"^#[0-9A-Fa-f]{6}$")


class TagUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=64)
    color: str | None = Field(default=None, pattern=r"^#[0-9A-Fa-f]{6}$")


class KnowledgeCreate(BaseModel):
    type: KnowledgeType = "article"
    title: str = Field(..., min_length=1)
    content: str = ""
    source_url: str = ""
    project_id: str | None = None
    reading_status: ReadingStatus = "unread"
    tags: list[str] = Field(default_factory=list)


class KnowledgeUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=1)
    content: str | None = None
    source_url: str | None = None
    project_id: str | None = None
    reading_status: ReadingStatus | None = None
    tags: list[str] | None = None


class ManualLinkCreate(BaseModel):
    target_type: EntityNodeType | None = None
    target_id: str | None = None
    target_title: str = Field(default="", max_length=300)


class LLMAssistRequest(BaseModel):
    action: Literal["suggest_tags", "summarize"]
    content: str = Field(..., min_length=1)


class RagMessage(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(..., min_length=1, max_length=2000)


class RagAskRequest(BaseModel):
    question: str = Field(..., min_length=1, max_length=2000)
    history: list[RagMessage] = Field(default_factory=list)
    project_id: str | None = None
    types: str | None = None
    top_k: int = Field(default=6, ge=1, le=10)


class GraphNode(BaseModel):
    id: str
    entity_type: EntityNodeType
    entity_id: str
    title: str
    subtitle: str = ""
    project_id: str | None = None
    degree: int = 0


class GraphEdge(BaseModel):
    source: str
    target: str
    kind: Literal["wikilink", "project"]


class GraphStats(BaseModel):
    total_nodes: int
    total_edges: int
    isolated_count: int
    truncated: bool = False


class KnowledgeGraphResponse(BaseModel):
    nodes: list[GraphNode]
    edges: list[GraphEdge]
    stats: GraphStats


class LinkSuggestItem(BaseModel):
    entity_type: EntityNodeType
    entity_id: str
    title: str
    subtitle: str = ""
    insert_text: str
