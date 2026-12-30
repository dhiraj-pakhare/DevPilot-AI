from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

FailureCategory = Literal[
    "assertion_failure",
    "import_error",
    "syntax_error",
    "type_error",
    "runtime_exception",
    "regression",
    "environment_error",
    "timeout",
    "dependency_config",
    "unknown",
]

ReviewSeverity = Literal["critical", "high", "medium", "low", "informational"]
ReviewVerdict = Literal["approved", "changes_requested", "rejected", "incomplete"]


class DebugDiagnosis(BaseModel):
    """Structured diagnosis returned by the Debugger Agent."""

    failure_category: FailureCategory
    is_environment_failure: bool = False
    root_cause: str = Field(..., min_length=1)
    why_previous_failed: str = Field(..., min_length=1)
    affected_files: list[str] = Field(default_factory=list)
    affected_symbols: list[str] = Field(default_factory=list)
    evidence_refs: list[str] = Field(default_factory=list)
    corrective_plan: str = Field(..., min_length=1)
    confidence: float = Field(default=0.5, ge=0.0, le=1.0)


class ReviewFinding(BaseModel):
    """Single review finding reported by the independent Code Review Agent."""

    severity: ReviewSeverity
    file_path: str | None = None
    line_number: int | None = Field(default=None, ge=1)
    title: str = Field(..., min_length=1)
    explanation: str = Field(..., min_length=1)
    suggested_correction: str = Field(..., min_length=1)


class CodeReviewResult(BaseModel):
    """Structured review output returned by the independent read-only reviewer."""

    verdict: ReviewVerdict
    summary: str = Field(..., min_length=1)
    findings: list[ReviewFinding] = Field(default_factory=list)
    test_evidence: str = Field(default="")
    confidence: float = Field(default=0.5, ge=0.0, le=1.0)


class DebugAttemptItem(BaseModel):
    """API representation of a persisted debugging attempt."""

    attempt_number: int
    test_run_id: str | None = None
    failure_category: str
    is_environment_failure: bool
    root_cause: str
    why_previous_failed: str
    affected_files: list[str] = Field(default_factory=list)
    affected_symbols: list[str] = Field(default_factory=list)
    evidence_refs: list[str] = Field(default_factory=list)
    corrective_plan: str
    decision: str
    created_at: datetime


class DebugHistoryResponse(BaseModel):
    """Response for GET /api/tasks/{execution_id}/debug-history."""

    execution_id: str
    debug_attempt: int
    max_debug_attempts: int
    repeated_failure_count: int
    attempts: list[DebugAttemptItem]


class CodeReviewResponse(BaseModel):
    """Response for GET /api/tasks/{execution_id}/review."""

    execution_id: str
    verdict: str | None = None
    review: dict[str, Any] | None = None


class ExecutionReportResponse(BaseModel):
    """Consolidated final report for GET /api/tasks/{execution_id}/report."""

    execution_id: str
    repository_id: int
    status: str
    current_node: str | None = None
    patch_status: str
    test_status: str
    review_verdict: str | None = None
    debug_attempt: int
    max_debug_attempts: int
    repeated_failure_count: int
    total_test_runs: int
    files_changed: list[str] = Field(default_factory=list)
    blocking_findings_count: int = 0
    errors: list[dict[str, Any]] = Field(default_factory=list)
    change_summary: str | None = None
    review_summary: str | None = None
    created_at: datetime
    completed_at: datetime | None = None
