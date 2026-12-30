from datetime import datetime
from typing import Any, Literal, TypedDict

from pydantic import BaseModel, Field

ExecutionStatus = Literal[
    "pending",
    "running",
    "completed",
    "partial",
    "needs_clarification",
    "needs_review",
    "blocked",
    "incomplete",
    "failed",
]


class RetrievedChunkRef(BaseModel):
    """Lightweight code reference stored in graph state (no full repository dumps)."""

    file_path: str
    language: str
    symbol_name: str
    symbol_type: str
    parent_symbol: str | None = None
    start_line: int
    end_line: int
    score: float
    snippet: str = Field(..., max_length=2500)


class IssueAnalysis(BaseModel):
    """Structured output produced by the Issue Understanding Agent."""

    summary: str = Field(..., min_length=1)
    problem_statement: str = Field(..., min_length=1)
    expected_behavior: str = Field(..., min_length=1)
    explicit_requirements: list[str] = Field(default_factory=list)
    implicit_requirements: list[str] = Field(default_factory=list)
    ambiguities: list[str] = Field(default_factory=list)
    missing_information: list[str] = Field(default_factory=list)
    acceptance_criteria: list[str] = Field(default_factory=list)
    needs_clarification: bool = False


class PlanStep(BaseModel):
    """Single actionable step in an implementation plan."""

    step_number: int = Field(..., ge=1)
    title: str = Field(..., min_length=1)
    description: str = Field(..., min_length=1)
    files: list[str] = Field(default_factory=list)
    rationale: str = Field(..., min_length=1)


class FileChangePlan(BaseModel):
    """Planned file touchpoint with justification."""

    file_path: str = Field(..., min_length=1)
    action: Literal["modify", "create", "delete", "inspect"] = "modify"
    reason: str = Field(..., min_length=1)
    related_symbols: list[str] = Field(default_factory=list)


class ImplementationPlan(BaseModel):
    """Structured output produced by the Planning Agent."""

    summary: str = Field(..., min_length=1)
    steps: list[PlanStep] = Field(..., min_length=1)
    files_to_modify: list[FileChangePlan] = Field(default_factory=list)
    risks: list[str] = Field(default_factory=list)
    dependencies: list[str] = Field(default_factory=list)
    test_strategy: str = Field(..., min_length=1)
    validation_steps: list[str] = Field(default_factory=list)


class WorkflowError(BaseModel):
    """Structured, secret-free error recorded during graph execution."""

    node: str
    code: str
    message: str


class WorkflowState(TypedDict, total=False):
    """Serializable LangGraph state shared across Phase 5 planning nodes."""

    execution_id: str
    repository_id: int
    issue_description: str
    repository_metadata: dict[str, Any]
    detected_languages: dict[str, int]
    retrieved_chunks: list[dict[str, Any]]
    issue_analysis: dict[str, Any] | None
    acceptance_criteria: list[str]
    implementation_plan: dict[str, Any] | None
    # Phase 6: Developer Agent outputs
    workspace_path: str | None
    developer_result: dict[str, Any] | None
    file_changes: list[dict[str, Any]]
    patch_status: str
    change_summary: str | None
    # Phase 7: Test Runner outputs
    test_status: str
    test_run_id: str | None
    # Phase 8: Debugger, Bounded Retry & Code Review outputs
    debug_attempt: int
    max_debug_attempts: int
    total_test_runs: int
    max_total_test_runs: int
    failure_classification: str | None
    root_cause_analysis: str | None
    debugging_plan: str | None
    previous_attempt_summaries: list[str]
    repeated_failure_count: int
    repeated_patch_detected: bool
    should_retry: bool
    patch_fingerprints: list[str]
    failure_fingerprints: list[str]
    retry_history: list[dict[str, Any]]
    final_test_status: str | None
    review_result: dict[str, Any] | None
    review_verdict: str | None
    execution_status: ExecutionStatus
    current_node: str
    errors: list[dict[str, Any]]
    execution_metadata: dict[str, Any]


# --- API Schemas ---


class TaskCreateRequest(BaseModel):
    """Request payload for submitting an engineering task."""

    repository_id: int = Field(..., ge=1)
    issue_description: str = Field(..., min_length=5, max_length=5000)
    include_developer: bool = False
    include_test_runner: bool = False
    include_debug_review: bool = False


class TaskCreateResponse(BaseModel):
    """Response returned after submitting a task (SSE-compatible handle)."""

    execution_id: str
    status: ExecutionStatus


class TaskDetailResponse(BaseModel):
    """Full execution state returned by GET /api/tasks/{execution_id}."""

    execution_id: str
    repository_id: int
    issue_description: str
    status: ExecutionStatus
    current_node: str | None = None
    detected_languages: dict[str, int] = Field(default_factory=dict)
    retrieved_chunks: list[dict[str, Any]] = Field(default_factory=list)
    issue_analysis: dict[str, Any] | None = None
    acceptance_criteria: list[str] = Field(default_factory=list)
    implementation_plan: dict[str, Any] | None = None
    workspace_path: str | None = None
    patch_status: str = "not_started"
    change_summary: str | None = None
    test_status: str = "not_run"
    errors: list[dict[str, Any]] = Field(default_factory=list)
    execution_metadata: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime
    started_at: datetime | None = None
    completed_at: datetime | None = None
    updated_at: datetime
