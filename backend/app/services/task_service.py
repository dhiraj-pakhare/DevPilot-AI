import logging
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.orm import Session, sessionmaker

from app.agents.graph import build_planning_graph
from app.config import Settings
from app.database.models import DebugAttempt, Repository, TaskExecution, TestRun
from app.database.models import FileChange as FileChangeRow
from app.models.agents import TaskDetailResponse, WorkflowState
from app.models.developer import (
    FileChange,
    FilePatch,
    TaskChangesResponse,
    TaskDiffResponse,
)
from app.models.llm import LLMConfigurationError, LLMProvider
from app.models.review import (
    CodeReviewResponse,
    DebugAttemptItem,
    DebugHistoryResponse,
    ExecutionReportResponse,
)
from app.sandbox.docker_runner import DockerRunnerProtocol
from app.services.llm_gateway import get_llm_provider
from app.services.workspace_service import (
    WorkspaceSecurityError,
    apply_patches_atomic,
    create_task_workspace,
)

logger = logging.getLogger(__name__)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def run_planning_task(
    db: Session,
    session_factory: sessionmaker[Session],
    repository_id: int,
    issue_description: str,
    settings: Settings,
    llm_provider: LLMProvider | None = None,
    include_developer: bool = False,
    include_test_runner: bool = False,
    include_debug_review: bool = False,
    docker_runner: DockerRunnerProtocol | None = None,
) -> TaskExecution:
    """Persist and run the LangGraph workflow (planning, developer, test, debug, review)."""
    repo = db.get(Repository, repository_id)
    if repo is None:
        raise LookupError(f"Repository with id {repository_id} not found.")

    execution_id = str(uuid.uuid4())
    started_at = _utcnow()

    execution = TaskExecution(
        id=execution_id,
        repository_id=repository_id,
        issue_description=issue_description.strip(),
        status="running",
        current_node="repository_analyzer",
        started_at=started_at,
        execution_metadata={"node_timings_ms": {}, "llm_calls": []},
    )
    db.add(execution)
    db.commit()

    # Resolve configured LLM provider without silent fallback.
    if llm_provider is None:
        try:
            llm_provider = get_llm_provider(settings)
        except LLMConfigurationError as exc:
            execution.status = "failed"
            execution.errors = [
                {
                    "node": "gateway",
                    "code": exc.code,
                    "message": exc.message,
                }
            ]
            execution.completed_at = _utcnow()
            db.commit()
            db.refresh(execution)
            return execution

    initial_state: WorkflowState = {
        "execution_id": execution_id,
        "repository_id": repository_id,
        "issue_description": issue_description.strip(),
        "repository_metadata": {},
        "detected_languages": {},
        "retrieved_chunks": [],
        "issue_analysis": None,
        "acceptance_criteria": [],
        "implementation_plan": None,
        "workspace_path": None,
        "developer_result": None,
        "file_changes": [],
        "patch_status": "not_started",
        "change_summary": None,
        "test_status": "not_run",
        "test_run_id": None,
        "debug_attempt": 0,
        "max_debug_attempts": min(settings.max_debug_attempts, 3),
        "total_test_runs": 0,
        "max_total_test_runs": min(settings.max_total_test_runs, 4),
        "failure_classification": None,
        "root_cause_analysis": None,
        "debugging_plan": None,
        "previous_attempt_summaries": [],
        "repeated_failure_count": 0,
        "repeated_patch_detected": False,
        "should_retry": False,
        "patch_fingerprints": [],
        "failure_fingerprints": [],
        "retry_history": [],
        "final_test_status": None,
        "review_result": None,
        "review_verdict": None,
        "execution_status": "running",
        "current_node": "repository_analyzer",
        "errors": [],
        "execution_metadata": {
            "provider": llm_provider.provider_name,
            "model": llm_provider.model_name,
            "node_timings_ms": {},
            "llm_calls": [],
        },
    }

    try:
        compiled = build_planning_graph(
            session_factory=session_factory,
            llm_provider=llm_provider,
            settings=settings,
            include_developer=include_developer,
            include_test_runner=include_test_runner,
            include_debug_review=include_debug_review,
            docker_runner=docker_runner,
        )
        final_state: dict[str, Any] = compiled.invoke(initial_state)

        execution.status = str(final_state.get("execution_status") or "failed")
        execution.current_node = final_state.get("current_node")
        execution.detected_languages = dict(final_state.get("detected_languages") or {})
        execution.retrieved_chunks = list(final_state.get("retrieved_chunks") or [])
        execution.issue_analysis = final_state.get("issue_analysis")
        execution.acceptance_criteria = list(final_state.get("acceptance_criteria") or [])
        execution.implementation_plan = final_state.get("implementation_plan")
        execution.workspace_path = final_state.get("workspace_path")
        execution.patch_status = str(final_state.get("patch_status") or "not_started")
        execution.change_summary = final_state.get("change_summary")
        if final_state.get("test_status"):
            execution.test_status = str(final_state["test_status"])
        execution.debug_attempt = int(final_state.get("debug_attempt") or 0)
        execution.max_debug_attempts = min(int(final_state.get("max_debug_attempts") or settings.max_debug_attempts), 3)
        execution.repeated_failure_count = int(final_state.get("repeated_failure_count") or 0)
        execution.review_verdict = final_state.get("review_verdict")
        execution.review_data = final_state.get("review_result")
        execution.errors = list(final_state.get("errors") or [])
        execution.execution_metadata = dict(final_state.get("execution_metadata") or {})
        execution.completed_at = _utcnow()

        raw_changes = list(final_state.get("file_changes") or [])
        if raw_changes:
            db.execute(delete(FileChangeRow).where(FileChangeRow.execution_id == execution_id))
            for ch in raw_changes:
                db.add(
                    FileChangeRow(
                        execution_id=execution_id,
                        file_path=ch["file_path"],
                        operation=ch["operation"],
                        plan_step=ch.get("plan_step"),
                        reason=ch["reason"],
                        original_sha256=ch.get("original_sha256"),
                        modified_sha256=ch.get("modified_sha256"),
                        new_content=ch.get("new_content"),
                        unified_diff=ch.get("unified_diff") or "",
                        status=ch.get("status") or "planned",
                        error_message=ch.get("error_message"),
                    )
                )

        db.commit()
        db.refresh(execution)
    except Exception as exc:
        logger.exception("Unexpected error during planning execution %s", execution_id)
        db.rollback()
        execution = db.get(TaskExecution, execution_id) or execution
        execution.status = "failed"
        execution.errors = [
            *list(execution.errors or []),
            {
                "node": execution.current_node or "workflow",
                "code": "unexpected_error",
                "message": str(exc)[:500],
            },
        ]
        execution.completed_at = _utcnow()
        db.commit()
        db.refresh(execution)

    return execution


def get_task_changes(db: Session, execution: TaskExecution) -> TaskChangesResponse:
    rows = list(
        db.execute(
            select(FileChangeRow)
            .where(FileChangeRow.execution_id == execution.id)
            .order_by(FileChangeRow.id.asc())
        ).scalars().all()
    )
    changes = [
        FileChange(
            file_path=r.file_path,
            operation=r.operation,  # type: ignore[arg-type]
            plan_step=r.plan_step,
            reason=r.reason,
            original_sha256=r.original_sha256,
            modified_sha256=r.modified_sha256,
            unified_diff=r.unified_diff or "",
            status=r.status,  # type: ignore[arg-type]
            error_message=r.error_message,
        )
        for r in rows
    ]
    return TaskChangesResponse(
        execution_id=execution.id,
        workspace_path=execution.workspace_path,
        patch_status=execution.patch_status,
        change_summary=execution.change_summary,
        total_changes=len(changes),
        changes=changes,
    )


def get_task_diff(db: Session, execution: TaskExecution) -> TaskDiffResponse:
    rows = list(
        db.execute(
            select(FileChangeRow)
            .where(FileChangeRow.execution_id == execution.id)
            .order_by(FileChangeRow.id.asc())
        ).scalars().all()
    )
    diffs = [r.unified_diff for r in rows if r.unified_diff]
    files = [r.file_path for r in rows]
    return TaskDiffResponse(
        execution_id=execution.id,
        patch_status=execution.patch_status,
        unified_diff="\n".join(diffs),
        files_changed=files,
    )


def apply_task_patches(
    db: Session,
    execution: TaskExecution,
    settings: Settings,
    explicit_patches: list[FilePatch] | None = None,
) -> tuple[TaskChangesResponse, list[str]]:
    """Validate and atomically apply patches strictly inside the task's isolated workspace."""
    repo = db.get(Repository, execution.repository_id)
    if repo is None:
        raise LookupError(f"Repository with id {execution.repository_id} not found.")

    if not execution.workspace_path:
        ws_path = create_task_workspace(
            original_repo_path=repo.local_path,
            workspace_base_dir=settings.workspace_dir,
            execution_id=execution.id,
        )
        execution.workspace_path = str(ws_path)
    else:
        ws_path = Path(execution.workspace_path).resolve()
        expected_root = (Path(settings.workspace_dir).resolve() / "_tasks").resolve()
        try:
            ws_path.relative_to(expected_root)
        except ValueError as exc:
            raise WorkspaceSecurityError("Task workspace path escapes allowed _tasks directory.") from exc
        if not ws_path.exists():
            ws_path = create_task_workspace(
                original_repo_path=repo.local_path,
                workspace_base_dir=settings.workspace_dir,
                execution_id=execution.id,
            )
            execution.workspace_path = str(ws_path)

    patches_to_apply: list[FilePatch]
    if explicit_patches is not None:
        patches_to_apply = explicit_patches
    else:
        stored = list(
            db.execute(
                select(FileChangeRow)
                .where(FileChangeRow.execution_id == execution.id)
                .order_by(FileChangeRow.id.asc())
            ).scalars().all()
        )
        patches_to_apply = [
            FilePatch(
                file_path=r.file_path,
                operation=r.operation,  # type: ignore[arg-type]
                expected_sha256=r.original_sha256 if r.operation != "create" else None,
                new_content=r.new_content,
                reason=r.reason,
                plan_step=r.plan_step,
            )
            for r in stored
        ]

    outcome = apply_patches_atomic(
        workspace_root=ws_path,
        patches=patches_to_apply,
        max_file_bytes=settings.max_patch_file_kb * 1024,
        max_total_patch_bytes=settings.max_total_patch_kb * 1024,
        max_files=settings.max_files_per_patch,
    )

    execution.patch_status = outcome.patch_status
    if outcome.patch_status in {"failed", "conflict", "rolled_back"}:
        execution.status = "failed"
    elif outcome.patch_status == "applied":
        execution.status = "completed"

    patch_content_by_path = {p.file_path: p.new_content for p in patches_to_apply}
    db.execute(delete(FileChangeRow).where(FileChangeRow.execution_id == execution.id))
    for ch in outcome.changes:
        db.add(
            FileChangeRow(
                execution_id=execution.id,
                file_path=ch.file_path,
                operation=ch.operation,
                plan_step=ch.plan_step,
                reason=ch.reason,
                original_sha256=ch.original_sha256,
                modified_sha256=ch.modified_sha256,
                new_content=patch_content_by_path.get(ch.file_path),
                unified_diff=ch.unified_diff,
                status=ch.status,
                error_message=ch.error_message,
            )
        )

    db.commit()
    db.refresh(execution)
    return get_task_changes(db, execution), outcome.errors


def get_debug_history(db: Session, execution: TaskExecution) -> DebugHistoryResponse:
    rows = list(
        db.execute(
            select(DebugAttempt)
            .where(DebugAttempt.execution_id == execution.id)
            .order_by(DebugAttempt.attempt_number.asc())
        ).scalars().all()
    )
    items = [
        DebugAttemptItem(
            attempt_number=r.attempt_number,
            test_run_id=r.test_run_id,
            failure_category=r.failure_category,
            is_environment_failure=r.is_environment_failure,
            root_cause=r.root_cause,
            why_previous_failed=r.why_previous_failed,
            affected_files=list(r.affected_files or []),
            affected_symbols=list(r.affected_symbols or []),
            evidence_refs=list(r.evidence_refs or []),
            corrective_plan=r.corrective_plan,
            decision=r.decision,
            created_at=r.created_at,
        )
        for r in rows
    ]
    return DebugHistoryResponse(
        execution_id=execution.id,
        debug_attempt=execution.debug_attempt,
        max_debug_attempts=execution.max_debug_attempts,
        repeated_failure_count=execution.repeated_failure_count,
        attempts=items,
    )


def get_code_review(execution: TaskExecution) -> CodeReviewResponse:
    return CodeReviewResponse(
        execution_id=execution.id,
        verdict=execution.review_verdict,
        review=execution.review_data,
    )


def get_execution_report(db: Session, execution: TaskExecution) -> ExecutionReportResponse:
    changes = list(
        db.execute(
            select(FileChangeRow.file_path).where(FileChangeRow.execution_id == execution.id)
        ).scalars().all()
    )
    test_count = len(
        list(
            db.execute(select(TestRun.id).where(TestRun.execution_id == execution.id)).scalars().all()
        )
    )
    findings = (execution.review_data or {}).get("findings") or []
    blocking = sum(1 for f in findings if f.get("severity") in {"critical", "high"})
    review_summary = (execution.review_data or {}).get("summary")

    return ExecutionReportResponse(
        execution_id=execution.id,
        repository_id=execution.repository_id,
        status=execution.status,
        current_node=execution.current_node,
        patch_status=execution.patch_status,
        test_status=execution.test_status,
        review_verdict=execution.review_verdict,
        debug_attempt=execution.debug_attempt,
        max_debug_attempts=execution.max_debug_attempts,
        repeated_failure_count=execution.repeated_failure_count,
        total_test_runs=test_count,
        files_changed=sorted(set(changes)),
        blocking_findings_count=blocking,
        errors=list(execution.errors or []),
        change_summary=execution.change_summary,
        review_summary=review_summary,
        created_at=execution.created_at,
        completed_at=execution.completed_at,
    )


def to_task_detail(execution: TaskExecution) -> TaskDetailResponse:
    return TaskDetailResponse(
        execution_id=execution.id,
        repository_id=execution.repository_id,
        issue_description=execution.issue_description,
        status=execution.status,  # type: ignore[arg-type]
        current_node=execution.current_node,
        detected_languages=dict(execution.detected_languages or {}),
        retrieved_chunks=list(execution.retrieved_chunks or []),
        issue_analysis=execution.issue_analysis,
        acceptance_criteria=list(execution.acceptance_criteria or []),
        implementation_plan=execution.implementation_plan,
        workspace_path=execution.workspace_path,
        patch_status=execution.patch_status,
        change_summary=execution.change_summary,
        test_status=execution.test_status,
        errors=list(execution.errors or []),
        execution_metadata=dict(execution.execution_metadata or {}),
        created_at=execution.created_at,
        started_at=execution.started_at,
        completed_at=execution.completed_at,
        updated_at=execution.updated_at,
    )
