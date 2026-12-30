import hashlib
import hmac
import json
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings
from app.database.models import ApprovalDecision, FileChange, TaskExecution
from app.models.approval import (
    ApprovalRecordResponse,
    ApprovalSubmitRequest,
    ApprovalSummaryResponse,
)


class ApprovalError(Exception):
    """Base error for approval workflow violations."""


class ApprovalUnauthorizedError(ApprovalError):
    """Raised when human approval request lacks a valid authentication token."""


class ApprovalBlockedError(ApprovalError):
    """Raised when approval cannot be granted due to failed tests, review, or stale diff."""


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def verify_approval_auth(settings: Settings, provided_token: str | None) -> None:
    """Authenticate human approval actions using constant-time token comparison."""
    expected = (settings.approval_api_token or "").strip()
    if not expected:
        raise ApprovalUnauthorizedError(
            "APPROVAL_API_TOKEN is not configured. Approval actions are disabled until configured."
        )
    token = (provided_token or "").strip()
    if not token or not hmac.compare_digest(token, expected):
        raise ApprovalUnauthorizedError("Invalid or missing approval authentication token.")


def compute_execution_diff_sha256(db: Session, execution_id: str) -> tuple[str, str, list[str]]:
    """Compute canonical SHA-256 over the execution's current FileChange diffs."""
    rows = list(
        db.execute(
            select(FileChange)
            .where(FileChange.execution_id == execution_id)
            .order_by(FileChange.file_path.asc(), FileChange.id.asc())
        ).scalars().all()
    )
    payload = [
        {"file_path": r.file_path, "operation": r.operation, "unified_diff": r.unified_diff or ""}
        for r in rows
    ]
    digest = hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    combined_diff = "\n".join(r.unified_diff for r in rows if r.unified_diff)
    files = [r.file_path for r in rows]
    return digest, combined_diff, files


def _blocking_reasons_for_approval(execution: TaskExecution) -> tuple[list[str], int, list[dict]]:
    reasons: list[str] = []
    findings = list((execution.review_data or {}).get("findings") or [])
    blocking_findings = [f for f in findings if f.get("severity") in {"critical", "high"}]

    if execution.test_status != "passed":
        reasons.append(f"Tests have not passed (test_status='{execution.test_status}').")
    if execution.review_verdict in {None, "incomplete"}:
        reasons.append(f"Code review is incomplete (review_verdict='{execution.review_verdict}').")
    if execution.review_verdict == "rejected":
        reasons.append("Code review verdict is 'rejected'.")
    if blocking_findings:
        reasons.append(f"{len(blocking_findings)} unresolved critical/high review finding(s) remain.")
    if execution.status in {"blocked", "incomplete", "failed"}:
        reasons.append(f"Execution status '{execution.status}' cannot be approved for PR creation.")

    return reasons, len(blocking_findings), findings


def _load_history(db: Session, execution_id: str) -> list[ApprovalRecordResponse]:
    rows = list(
        db.execute(
            select(ApprovalDecision)
            .where(ApprovalDecision.execution_id == execution_id)
            .order_by(ApprovalDecision.id.desc())
        ).scalars().all()
    )
    return [ApprovalRecordResponse.model_validate(r) for r in rows]


def invalidate_if_diff_changed(db: Session, execution: TaskExecution) -> bool:
    """Invalidate a previous approval if the underlying diff SHA-256 changed."""
    if execution.approval_status != "approved":
        return False

    current_sha, _diff, _files = compute_execution_diff_sha256(db, execution.id)
    latest_approved = db.execute(
        select(ApprovalDecision)
        .where(
            ApprovalDecision.execution_id == execution.id,
            ApprovalDecision.decision == "approved",
        )
        .order_by(ApprovalDecision.id.desc())
    ).scalars().first()

    if latest_approved is not None and latest_approved.diff_sha256 != current_sha:
        execution.approval_status = "invalidated"
        db.add(
            ApprovalDecision(
                execution_id=execution.id,
                decision="invalidated",
                diff_sha256=current_sha,
                review_verdict=execution.review_verdict,
                test_status=execution.test_status,
                decided_by="system",
                comment=(
                    f"Approval invalidated because diff SHA-256 changed "
                    f"({latest_approved.diff_sha256[:12]} -> {current_sha[:12]})."
                ),
            )
        )
        db.commit()
        db.refresh(execution)
        return True
    return False


def get_approval_summary(db: Session, execution: TaskExecution) -> ApprovalSummaryResponse:
    invalidate_if_diff_changed(db, execution)
    diff_sha, combined_diff, files = compute_execution_diff_sha256(db, execution.id)
    reasons, blocking_count, findings = _blocking_reasons_for_approval(execution)
    history = _load_history(db, execution.id)

    return ApprovalSummaryResponse(
        execution_id=execution.id,
        repository_id=execution.repository_id,
        issue_description=execution.issue_description,
        execution_status=execution.status,
        approval_status=execution.approval_status,
        diff_sha256=diff_sha,
        unified_diff=combined_diff,
        files_changed=files,
        implementation_plan=execution.implementation_plan,
        test_status=execution.test_status,
        debug_attempts=execution.debug_attempt,
        review_verdict=execution.review_verdict,
        blocking_findings_count=blocking_count,
        unresolved_findings=findings,
        can_approve=len(reasons) == 0,
        blocking_reasons=reasons,
        latest_decision=history[0] if history else None,
        history=history,
    )


def submit_approval_decision(
    db: Session,
    execution: TaskExecution,
    payload: ApprovalSubmitRequest,
) -> ApprovalSummaryResponse:
    diff_sha, _diff, _files = compute_execution_diff_sha256(db, execution.id)

    if payload.decision == "approved":
        if payload.expected_diff_sha256 and payload.expected_diff_sha256 != diff_sha:
            raise ApprovalBlockedError(
                "Approval rejected: provided expected_diff_sha256 does not match the current diff."
            )
        reasons, _cnt, _findings = _blocking_reasons_for_approval(execution)
        if reasons:
            raise ApprovalBlockedError("Approval blocked: " + "; ".join(reasons))

    record = ApprovalDecision(
        execution_id=execution.id,
        decision=payload.decision,
        diff_sha256=diff_sha,
        review_verdict=execution.review_verdict,
        test_status=execution.test_status,
        decided_by=payload.decided_by.strip(),
        comment=payload.comment,
        created_at=_utcnow(),
    )
    execution.approval_status = payload.decision
    if payload.decision == "rejected":
        execution.status = "blocked"
    elif payload.decision == "changes_requested":
        execution.status = "needs_review"

    db.add(record)
    db.commit()
    db.refresh(execution)
    return get_approval_summary(db, execution)


def assert_valid_approval(db: Session, execution: TaskExecution) -> ApprovalDecision:
    """Verify an active, non-stale human approval exists before Git/PR operations."""
    if invalidate_if_diff_changed(db, execution):
        raise ApprovalBlockedError(
            "Previous approval was invalidated because the diff changed. A new approval is required."
        )
    if execution.approval_status != "approved":
        raise ApprovalBlockedError(
            f"Explicit human approval is required before Git/PR operations (status='{execution.approval_status}')."
        )
    reasons, _cnt, _findings = _blocking_reasons_for_approval(execution)
    if reasons:
        raise ApprovalBlockedError("Approval is no longer valid: " + "; ".join(reasons))

    latest = db.execute(
        select(ApprovalDecision)
        .where(
            ApprovalDecision.execution_id == execution.id,
            ApprovalDecision.decision == "approved",
        )
        .order_by(ApprovalDecision.id.desc())
    ).scalars().first()
    if latest is None:
        raise ApprovalBlockedError("No approval record found for this execution.")
    return latest
