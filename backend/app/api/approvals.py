from fastapi import APIRouter, Depends, Header, HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database.models import PullRequest, TaskExecution
from app.database.session import get_db
from app.models.approval import (
    ApprovalRejectRequest,
    ApprovalSubmitRequest,
    ApprovalSummaryResponse,
    PullRequestResponse,
)
from app.services.approval_service import (
    ApprovalBlockedError,
    ApprovalUnauthorizedError,
    get_approval_summary,
    submit_approval_decision,
    verify_approval_auth,
)
from app.services.github_pr_service import (
    GitBranchConflictError,
    GitHubAuthError,
    GitHubPRError,
    create_branch_commit_and_pr,
)

router = APIRouter(prefix="/api", tags=["approvals"])


def _get_execution_or_404(db: Session, execution_id: str) -> TaskExecution:
    execution = db.get(TaskExecution, execution_id)
    if execution is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Task execution '{execution_id}' not found.",
        )
    return execution


def _extract_auth_token(x_approval_token: str | None, authorization: str | None) -> str | None:
    if x_approval_token:
        return x_approval_token.strip()
    if authorization and authorization.lower().startswith("bearer "):
        return authorization[7:].strip()
    return None


@router.get("/tasks/{execution_id}/approval", response_model=ApprovalSummaryResponse)
def read_task_approval(
    execution_id: str,
    db: Session = Depends(get_db),
) -> ApprovalSummaryResponse:
    """Return the full evidence package and approval status for a task execution."""
    return get_approval_summary(db, _get_execution_or_404(db, execution_id))


@router.post("/tasks/{execution_id}/approval", response_model=ApprovalSummaryResponse)
def post_task_approval(
    execution_id: str,
    payload: ApprovalSubmitRequest,
    x_approval_token: str | None = Header(default=None),
    authorization: str | None = Header(default=None),
    db: Session = Depends(get_db),
) -> ApprovalSummaryResponse:
    """Record an authenticated explicit human approval decision bound to diff SHA-256."""
    settings = get_settings()
    try:
        verify_approval_auth(settings, _extract_auth_token(x_approval_token, authorization))
    except ApprovalUnauthorizedError as exc:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=str(exc)) from exc

    execution = _get_execution_or_404(db, execution_id)
    try:
        return submit_approval_decision(db, execution, payload)
    except ApprovalBlockedError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc


@router.post("/tasks/{execution_id}/reject", response_model=ApprovalSummaryResponse)
def post_task_reject(
    execution_id: str,
    payload: ApprovalRejectRequest,
    x_approval_token: str | None = Header(default=None),
    authorization: str | None = Header(default=None),
    db: Session = Depends(get_db),
) -> ApprovalSummaryResponse:
    """Record an authenticated explicit human rejection (stops Git/PR operations)."""
    settings = get_settings()
    try:
        verify_approval_auth(settings, _extract_auth_token(x_approval_token, authorization))
    except ApprovalUnauthorizedError as exc:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=str(exc)) from exc

    execution = _get_execution_or_404(db, execution_id)
    submit_payload = ApprovalSubmitRequest(
        decision="rejected",
        decided_by=payload.decided_by,
        comment=payload.comment,
    )
    return submit_approval_decision(db, execution, submit_payload)


@router.post("/tasks/{execution_id}/pull-request", response_model=PullRequestResponse)
def post_task_pull_request(
    execution_id: str,
    x_approval_token: str | None = Header(default=None),
    authorization: str | None = Header(default=None),
    db: Session = Depends(get_db),
) -> PullRequestResponse:
    """Create a branch, commit approved changes, push, and open a draft GitHub PR."""
    settings = get_settings()
    try:
        verify_approval_auth(settings, _extract_auth_token(x_approval_token, authorization))
    except ApprovalUnauthorizedError as exc:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=str(exc)) from exc

    execution = _get_execution_or_404(db, execution_id)
    try:
        pr = create_branch_commit_and_pr(db, execution, settings)
    except ApprovalBlockedError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except GitBranchConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except GitHubAuthError as exc:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=str(exc)) from exc
    except GitHubPRError as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc

    return PullRequestResponse.model_validate(pr)


@router.get("/tasks/{execution_id}/pull-request", response_model=PullRequestResponse)
def read_task_pull_request(
    execution_id: str,
    db: Session = Depends(get_db),
) -> PullRequestResponse:
    """Retrieve the persisted pull request record for a task execution."""
    _get_execution_or_404(db, execution_id)
    pr = db.execute(
        select(PullRequest).where(PullRequest.execution_id == execution_id)
    ).scalar_one_or_none()
    if pr is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"No pull request found for task '{execution_id}'.",
        )
    return PullRequestResponse.model_validate(pr)


@router.get("/pull-requests", response_model=list[PullRequestResponse])
def list_pull_requests(db: Session = Depends(get_db)) -> list[PullRequestResponse]:
    """List all persisted pull requests ordered newest first."""
    rows = list(
        db.execute(select(PullRequest).order_by(PullRequest.created_at.desc())).scalars().all()
    )
    return [PullRequestResponse.model_validate(r) for r in rows]
