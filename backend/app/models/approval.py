from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

ApprovalDecisionType = Literal["approved", "rejected", "changes_requested"]


class ApprovalSubmitRequest(BaseModel):
    """Explicit human approval decision bound to the current diff hash."""

    decision: ApprovalDecisionType
    decided_by: str = Field(..., min_length=1, max_length=128)
    comment: str | None = Field(default=None, max_length=2000)
    expected_diff_sha256: str | None = Field(default=None, min_length=64, max_length=64)


class ApprovalRejectRequest(BaseModel):
    """Explicit human rejection payload."""

    decided_by: str = Field(..., min_length=1, max_length=128)
    comment: str | None = Field(default=None, max_length=2000)


class ApprovalRecordResponse(BaseModel):
    """Historical approval decision record."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    execution_id: str
    decision: str
    diff_sha256: str
    review_verdict: str | None = None
    test_status: str
    decided_by: str
    comment: str | None = None
    created_at: datetime


class ApprovalSummaryResponse(BaseModel):
    """Complete evidence package presented for human approval."""

    execution_id: str
    repository_id: int
    issue_description: str
    execution_status: str
    approval_status: str
    diff_sha256: str
    unified_diff: str
    files_changed: list[str]
    implementation_plan: dict[str, Any] | None = None
    test_status: str
    debug_attempts: int
    review_verdict: str | None = None
    blocking_findings_count: int
    unresolved_findings: list[dict[str, Any]]
    can_approve: bool
    blocking_reasons: list[str]
    latest_decision: ApprovalRecordResponse | None = None
    history: list[ApprovalRecordResponse] = Field(default_factory=list)


class PullRequestResponse(BaseModel):
    """Persisted Git branch, commit, and GitHub PR state."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    execution_id: str
    repository_id: int
    branch_name: str
    base_branch: str
    commit_sha: str | None = None
    pr_number: int | None = None
    pr_url: str | None = None
    is_draft: bool
    status: str
    error_message: str | None = None
    created_at: datetime
    updated_at: datetime
