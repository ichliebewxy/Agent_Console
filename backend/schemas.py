"""Public HTTP request and response models. Delivery contracts live in acceptance_schemas."""

from typing import Annotated, Any, Literal

# Preserve the original schema imports for API clients.
from acceptance_schemas import (  # noqa: F401
    AcceptanceCheck,
    ArtifactCheck,
    CheckText,
    FileCheck,
    TableCheck,
    TableDataCheck,
    TableSpec,
    TestCheck,
)
from pydantic import BaseModel, Field, StringConstraints

RuntimeId = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True,
        min_length=1,
        max_length=128,
        pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]*$",
    ),
]


class ChatRequest(BaseModel):
    message: str
    user_id: RuntimeId = "default_user"
    session_id: RuntimeId = "default_session"
    acceptance_checks: list[AcceptanceCheck] | None = Field(default=None, max_length=32)


class RetrievedChunk(BaseModel):
    filename: str
    file_type: str | None = None
    page_number: str | int | None = None
    text: str | None = None
    score: float | None = None
    rrf_rank: int | None = None
    rerank_score: float | None = None
    chunk_id: str | None = None
    retrieval_source: str | None = None


class RagTrace(BaseModel):
    tool_used: bool
    tool_name: str
    tool_call_id: str | None = None
    tool_calls: list[dict[str, Any]] | None = None
    query: str | None = None
    expanded_query: str | None = None
    step_back_question: str | None = None
    step_back_answer: str | None = None
    expansion_type: str | None = None
    hypothetical_doc: str | None = None
    retrieval_stage: str | None = None
    answer_status: Literal["answered", "abstained", "unavailable"] | None = None
    answer_reason: str | None = None
    citation_ids: list[int] | None = None
    followup_queries: list[str] | None = None
    grade_model: str | None = None
    grade_score: str | None = None
    grade_route: str | None = None
    grade_error: str | None = None
    rewrite_needed: bool | None = None
    rewrite_strategy: str | None = None
    rewrite_query: str | None = None
    rerank_enabled: bool | None = None
    rerank_attempted: bool | None = None
    rerank_applied: bool | None = None
    rerank_model: str | None = None
    rerank_endpoint: str | None = None
    rerank_error: str | None = None
    retrieval_mode: str | None = None
    retrieval_error: str | None = None
    retrieval_branches: list[dict[str, Any]] | None = None
    sparse_version: int | None = None
    candidate_k: int | None = None
    candidate_count: int | None = None
    leaf_retrieve_level: int | None = None
    auto_merge_enabled: bool | None = None
    auto_merge_applied: bool | None = None
    auto_merge_threshold: int | None = None
    auto_merge_replaced_chunks: int | None = None
    auto_merge_steps: int | None = None
    retrieved_chunks: list[RetrievedChunk] | None = None
    initial_retrieved_chunks: list[RetrievedChunk] | None = None
    expanded_retrieved_chunks: list[RetrievedChunk] | None = None


class ArtifactInfo(BaseModel):
    path: str
    name: str
    size: int
    updated_at: str
    mime_type: str
    download_url: str


class ArtifactListResponse(BaseModel):
    artifacts: list[ArtifactInfo] = Field(default_factory=list)


class ChatResponse(BaseModel):
    response: str
    metrics: dict[str, Any] | None = None
    memory_job_id: str | None = None
    rag_trace: RagTrace | None = None
    artifacts: list[ArtifactInfo] = Field(default_factory=list)
    plan: dict[str, Any] | None = None
    workflow: dict[str, Any] | None = None
    acceptance: dict[str, Any] | None = None


class MessageInfo(BaseModel):
    type: str
    metrics: dict[str, Any] | None = None
    content: str
    timestamp: str
    rag_trace: RagTrace | None = None
    artifacts: list[ArtifactInfo] = Field(default_factory=list)
    plan: dict[str, Any] | None = None
    workflow: dict[str, Any] | None = None
    acceptance: dict[str, Any] | None = None


class SessionMessagesResponse(BaseModel):
    messages: list[MessageInfo]


class SessionInfo(BaseModel):
    session_id: str
    updated_at: str
    message_count: int


class SessionListResponse(BaseModel):
    sessions: list[SessionInfo]


class SessionDeleteResponse(BaseModel):
    session_id: str
    message: str


class SessionResourcesRequest(BaseModel):
    project_id: RuntimeId | None = None
    skills: list[RuntimeId] | None = None
    memory_read_scopes: list[Literal["user", "project", "session"]] = Field(
        default_factory=lambda: ["user", "session"]
    )
    memory_write_scope: Literal["user", "project", "session"] = "session"
    workspace_dir: str | None = Field(default=None, max_length=4096)
    permission_mode: Literal["relaxed", "restricted", "sandbox"] = "relaxed"
    approve_local_tools: bool = Field(default=False, strict=True)


class WorkflowActionRequest(BaseModel):
    action: Literal["retry", "modify", "skip", "abort"] = "retry"
    title: str | None = None
    detail: str | None = None
    checkpoint_id: str | None = None


class WorkflowForkRequest(BaseModel):
    checkpoint_id: str
    patch: dict[str, Any] = Field(default_factory=dict)
    continue_run: bool = False


class WorkflowStateResponse(BaseModel):
    state: dict[str, Any]


class WorkflowHistoryResponse(BaseModel):
    checkpoints: list[dict[str, Any]] = Field(default_factory=list)


class WorkflowRunListResponse(BaseModel):
    runs: list[dict[str, Any]] = Field(default_factory=list)


class DocumentInfo(BaseModel):
    filename: str
    file_type: str
    chunk_count: int
    uploaded_at: str | None = None


class DocumentListResponse(BaseModel):
    documents: list[DocumentInfo]


class DocumentUploadResponse(BaseModel):
    filename: str
    chunks_processed: int
    message: str


class DocumentDeleteResponse(BaseModel):
    filename: str
    chunks_deleted: int
    message: str


class MCPServerUpsertRequest(BaseModel):
    name: RuntimeId
    transport: str = "streamable_http"
    url: str = ""
    command: str = ""
    args: list[str] = Field(default_factory=list)
    headers: dict[str, str] = Field(default_factory=dict)
    env: dict[str, str] = Field(default_factory=dict)
    enabled: bool = True


class SkillCreateRequest(BaseModel):
    name: str
    description: str
    instructions: str
    overwrite: bool = False


class RuntimeConfigResponse(BaseModel):
    config: dict[str, Any]


class RuntimeRefreshResponse(BaseModel):
    skills: list[dict[str, Any]] = Field(default_factory=list)
    skill_errors: list[dict[str, str]] = Field(default_factory=list)
    mcp_server_count: int = 0
    mcp_tool_count: int = 0
    mcp_errors: dict[str, str] = Field(default_factory=dict)


class MutationResponse(BaseModel):
    message: str


class MemoryInfo(BaseModel):
    id: str
    memory: str
    created_at: str | None = None
    updated_at: str | None = None
    metadata: dict[str, Any] | None = None


class MemoryListResponse(BaseModel):
    memories: list[MemoryInfo] = Field(default_factory=list)
    has_more: bool = False
    enabled: bool = True
    initialized: bool = True


class MemoryAddRequest(BaseModel):
    memory: str
    infer: bool = False


class MemoryAddResponse(BaseModel):
    message: str
    memory: str | None = None
    results: list[dict[str, Any]] = Field(default_factory=list)


class MemoryUpdateRequest(BaseModel):
    memory: str


class MemoryDeleteResponse(BaseModel):
    memory_id: str
    message: str


class MemoryStatusResponse(BaseModel):
    enabled: bool
    initialized: bool
    dir: str
    model: str
    error: str | None = None
