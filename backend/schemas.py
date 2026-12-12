import re
from pathlib import Path, PureWindowsPath
from typing import Annotated, Any, Dict, List, Literal, Optional

from artifact_service import DELIVERABLES_DIR
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator
from settings import LOCAL_RUN_COMMAND_MAX_CHARS

RuntimeId = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True,
        min_length=1,
        max_length=128,
        pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]*$",
    ),
]


CheckText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=512)]


class ArtifactCheck(BaseModel):
    model_config = ConfigDict(extra="forbid")
    path: CheckText

    @field_validator("path")
    @classmethod
    def artifact_path(cls, value: str) -> str:
        path = value.replace("\\", "/").removeprefix(f"{DELIVERABLES_DIR}/")
        if (
            PureWindowsPath(path).anchor
            or any(part in {"", ".", ".."} for part in path.split("/"))
            or re.search(r'[\x00-\x1f:<>|"?*]', path)
        ):
            raise ValueError("请使用 deliverables 内的相对文件路径")
        return path


class FileCheck(ArtifactCheck):
    kind: Literal["file_exists", "file_nonempty"]


class TableSpec(ArtifactCheck):
    columns: list[CheckText] = Field(min_length=1, max_length=128)

    @field_validator("path")
    @classmethod
    def table_format(cls, value: str) -> str:
        if Path(value).suffix.lower() not in {".csv", ".tsv", ".xlsx"}:
            raise ValueError("表格验收支持 CSV、TSV 和 XLSX")
        return value


class TableCheck(TableSpec):
    kind: Literal["table_columns"]


class TableDataCheck(TableSpec):
    kind: Literal["table_data"]
    min_rows: int = Field(default=1, strict=True, ge=1, le=100_000)
    unique_by: CheckText | None = None


class TestCheck(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["test_exit_code"]
    command: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=LOCAL_RUN_COMMAND_MAX_CHARS)]


AcceptanceCheck = Annotated[FileCheck | TableCheck | TableDataCheck | TestCheck, Field(discriminator="kind")]


class ChatRequest(BaseModel):
    message: str
    user_id: RuntimeId = "default_user"
    session_id: RuntimeId = "default_session"
    acceptance_checks: list[AcceptanceCheck] | None = Field(default=None, max_length=32)


class RetrievedChunk(BaseModel):
    filename: str
    file_type: Optional[str] = None
    page_number: Optional[str | int] = None
    text: Optional[str] = None
    score: Optional[float] = None
    rrf_rank: Optional[int] = None
    rerank_score: Optional[float] = None
    chunk_id: Optional[str] = None
    retrieval_source: Optional[str] = None


class RagTrace(BaseModel):
    tool_used: bool
    tool_name: str
    tool_call_id: Optional[str] = None
    tool_calls: Optional[List[Dict[str, Any]]] = None
    query: Optional[str] = None
    expanded_query: Optional[str] = None
    step_back_question: Optional[str] = None
    step_back_answer: Optional[str] = None
    expansion_type: Optional[str] = None
    hypothetical_doc: Optional[str] = None
    retrieval_stage: Optional[str] = None
    grade_model: Optional[str] = None
    grade_score: Optional[str] = None
    grade_route: Optional[str] = None
    grade_error: Optional[str] = None
    rewrite_needed: Optional[bool] = None
    rewrite_strategy: Optional[str] = None
    rewrite_query: Optional[str] = None
    rerank_enabled: Optional[bool] = None
    rerank_attempted: bool | None = None
    rerank_applied: Optional[bool] = None
    rerank_model: Optional[str] = None
    rerank_endpoint: Optional[str] = None
    rerank_error: Optional[str] = None
    retrieval_mode: Optional[str] = None
    retrieval_error: str | None = None
    retrieval_branches: list[dict[str, Any]] | None = None
    sparse_version: int | None = None
    candidate_k: Optional[int] = None
    candidate_count: Optional[int] = None
    leaf_retrieve_level: Optional[int] = None
    auto_merge_enabled: Optional[bool] = None
    auto_merge_applied: Optional[bool] = None
    auto_merge_threshold: Optional[int] = None
    auto_merge_replaced_chunks: Optional[int] = None
    auto_merge_steps: Optional[int] = None
    retrieved_chunks: Optional[List[RetrievedChunk]] = None
    initial_retrieved_chunks: Optional[List[RetrievedChunk]] = None
    expanded_retrieved_chunks: Optional[List[RetrievedChunk]] = None


class ArtifactInfo(BaseModel):
    path: str
    name: str
    size: int
    updated_at: str
    mime_type: str
    download_url: str


class ArtifactListResponse(BaseModel):
    artifacts: List[ArtifactInfo] = Field(default_factory=list)


class ChatResponse(BaseModel):
    response: str
    metrics: dict[str, Any] | None = None
    memory_job_id: Optional[str] = None
    rag_trace: Optional[RagTrace] = None
    artifacts: List[ArtifactInfo] = Field(default_factory=list)
    plan: Optional[Dict[str, Any]] = None
    workflow: Optional[Dict[str, Any]] = None
    acceptance: dict[str, Any] | None = None


class MessageInfo(BaseModel):
    type: str
    metrics: dict[str, Any] | None = None
    content: str
    timestamp: str
    rag_trace: Optional[RagTrace] = None
    artifacts: List[ArtifactInfo] = Field(default_factory=list)
    plan: Optional[Dict[str, Any]] = None
    workflow: Optional[Dict[str, Any]] = None
    acceptance: dict[str, Any] | None = None


class SessionMessagesResponse(BaseModel):
    messages: List[MessageInfo]


class SessionInfo(BaseModel):
    session_id: str
    updated_at: str
    message_count: int


class SessionListResponse(BaseModel):
    sessions: List[SessionInfo]


class SessionDeleteResponse(BaseModel):
    session_id: str
    message: str


class SessionResourcesRequest(BaseModel):
    project_id: Optional[RuntimeId] = None
    skills: Optional[List[RuntimeId]] = None
    memory_read_scopes: List[Literal["user", "project", "session"]] = Field(default_factory=lambda: ["user", "session"])
    memory_write_scope: Literal["user", "project", "session"] = "session"
    workspace_dir: Optional[str] = Field(default=None, max_length=4096)
    permission_mode: Literal["relaxed", "restricted", "sandbox"] = "relaxed"
    approve_local_tools: bool = Field(default=False, strict=True)


class WorkflowActionRequest(BaseModel):
    action: Literal["retry", "modify", "skip", "abort"] = "retry"
    title: Optional[str] = None
    detail: Optional[str] = None
    checkpoint_id: str | None = None


class WorkflowForkRequest(BaseModel):
    checkpoint_id: str
    patch: Dict[str, Any] = Field(default_factory=dict)
    continue_run: bool = False


class WorkflowStateResponse(BaseModel):
    state: Dict[str, Any]


class WorkflowHistoryResponse(BaseModel):
    checkpoints: List[Dict[str, Any]] = Field(default_factory=list)


class WorkflowRunListResponse(BaseModel):
    runs: List[Dict[str, Any]] = Field(default_factory=list)


class DocumentInfo(BaseModel):
    filename: str
    file_type: str
    chunk_count: int
    uploaded_at: Optional[str] = None


class DocumentListResponse(BaseModel):
    documents: List[DocumentInfo]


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
    args: List[str] = Field(default_factory=list)
    headers: Dict[str, str] = Field(default_factory=dict)
    env: Dict[str, str] = Field(default_factory=dict)
    enabled: bool = True


class SkillCreateRequest(BaseModel):
    name: str
    description: str
    instructions: str
    overwrite: bool = False


class RuntimeConfigResponse(BaseModel):
    config: Dict[str, Any]


class RuntimeRefreshResponse(BaseModel):
    skills: List[Dict[str, Any]] = Field(default_factory=list)
    skill_errors: List[Dict[str, str]] = Field(default_factory=list)
    mcp_server_count: int = 0
    mcp_tool_count: int = 0
    mcp_errors: Dict[str, str] = Field(default_factory=dict)


class MutationResponse(BaseModel):
    message: str


class MemoryInfo(BaseModel):
    id: str
    memory: str
    created_at: Optional[str] = None
    updated_at: Optional[str] = None
    metadata: Optional[Dict[str, Any]] = None


class MemoryListResponse(BaseModel):
    memories: List[MemoryInfo] = Field(default_factory=list)
    has_more: bool = False
    enabled: bool = True
    initialized: bool = True


class MemoryAddRequest(BaseModel):
    memory: str
    infer: bool = False


class MemoryAddResponse(BaseModel):
    message: str
    memory: Optional[str] = None
    results: List[Dict[str, Any]] = Field(default_factory=list)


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
    error: Optional[str] = None
