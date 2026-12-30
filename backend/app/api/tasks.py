import asyncio
import json

from fastapi import APIRouter, Depends, Header, HTTPException, Request, status
from fastapi.responses import StreamingResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database.models import TaskExecution, TestRun
from app.database.session import get_db, get_session_factory
from app.models.agents import TaskCreateRequest, TaskCreateResponse, TaskDetailResponse
from app.models.developer import ApplyPatchRequest, TaskChangesResponse, TaskDiffResponse
from app.models.review import (
    CodeReviewResponse,
    DebugHistoryResponse,
    ExecutionReportResponse,
)
from app.models.sandbox import TestRunRequest, TestRunResponse
from app.services.task_service import (
    apply_task_patches,
    get_code_review,
    get_debug_history,
    get_execution_report,
    get_task_changes,
    get_task_diff,
    run_planning_task,
    to_task_detail,
)
from app.services.test_execution_service import (
    TestExecutionInProgressError,
    list_test_runs,
    run_tests_for_execution,
    to_test_run_response,
)
from app.services.workspace_service import WorkspaceSecurityError

router = APIRouter(prefix="/api/tasks", tags=["tasks"])


def _get_execution_or_404(db: Session, execution_id: str) -> TaskExecution:
    execution = db.get(TaskExecution, execution_id)
    if execution is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Task execution '{execution_id}' not found.",
        )
    return execution


@router.get("", response_model=list[TaskDetailResponse])
def list_tasks(
    db: Session = Depends(get_db),
) -> list[TaskDetailResponse]:
    """List persisted task executions ordered newest first."""
    rows = list(
        db.execute(select(TaskExecution).order_by(TaskExecution.created_at.desc())).scalars().all()
    )
    return [to_task_detail(r) for r in rows]


@router.post("", response_model=TaskCreateResponse, status_code=status.HTTP_201_CREATED)
def create_task(
    payload: TaskCreateRequest,
    db: Session = Depends(get_db),
) -> TaskCreateResponse:
    """Submit an engineering issue and run the configured LangGraph workflow."""
    settings = get_settings()
    try:
        execution = run_planning_task(
            db=db,
            session_factory=get_session_factory(),
            repository_id=payload.repository_id,
            issue_description=payload.issue_description,
            settings=settings,
            include_developer=payload.include_developer,
            include_test_runner=payload.include_test_runner,
            include_debug_review=payload.include_debug_review,
        )
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    return TaskCreateResponse(execution_id=execution.id, status=execution.status)  # type: ignore[arg-type]


_TERMINAL_EXECUTION_STATUSES = frozenset(
    {"completed", "failed", "blocked", "incomplete", "needs_review", "needs_clarification", "partial"}
)


@router.get("/{execution_id}/stream")
async def stream_task_events(
    execution_id: str,
    request: Request,
    last_event_id: str | None = Header(default=None, alias="Last-Event-ID"),
    db: Session = Depends(get_db),
) -> StreamingResponse:
    """Stream real persisted task execution state updates via Server-Sent Events."""
    _get_execution_or_404(db, execution_id)
    session_factory = get_session_factory()

    async def _event_generator():
        last_signature: str | None = last_event_id
        seq = 0
        try:
            while True:
                if await request.is_disconnected():
                    break

                session = session_factory()
                try:
                    row = session.get(TaskExecution, execution_id)
                    if row is None:
                        yield f"event: error\ndata: {json.dumps({'detail': 'execution_not_found'})}\n\n"
                        break

                    detail = to_task_detail(row).model_dump(mode="json")
                    signature = (
                        f"{row.status}:{row.current_node}:{row.patch_status}:"
                        f"{row.test_status}:{row.review_verdict}:{row.updated_at.isoformat()}"
                    )
                    if signature != last_signature:
                        seq += 1
                        last_signature = signature
                        yield f"id: {signature}\nevent: state\ndata: {json.dumps(detail)}\n\n"

                    if row.status in _TERMINAL_EXECUTION_STATUSES:
                        yield f"event: complete\ndata: {json.dumps({'execution_id': execution_id, 'status': row.status})}\n\n"
                        break
                finally:
                    session.close()

                await asyncio.sleep(1.5)
        except asyncio.CancelledError:
            return

    return StreamingResponse(
        _event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.get("/{execution_id}", response_model=TaskDetailResponse)
def get_task(
    execution_id: str,
    db: Session = Depends(get_db),
) -> TaskDetailResponse:
    """Retrieve persisted state, analysis, acceptance criteria, and plan for a task."""
    return to_task_detail(_get_execution_or_404(db, execution_id))


@router.get("/{execution_id}/changes", response_model=TaskChangesResponse)
def read_task_changes(
    execution_id: str,
    db: Session = Depends(get_db),
) -> TaskChangesResponse:
    """Return all recorded file changes and patch status for a task execution."""
    return get_task_changes(db, _get_execution_or_404(db, execution_id))


@router.get("/{execution_id}/diff", response_model=TaskDiffResponse)
def read_task_diff(
    execution_id: str,
    db: Session = Depends(get_db),
) -> TaskDiffResponse:
    """Return the combined unified diff for a task execution."""
    return get_task_diff(db, _get_execution_or_404(db, execution_id))


@router.post("/{execution_id}/apply", response_model=TaskChangesResponse)
def apply_task_changes(
    execution_id: str,
    payload: ApplyPatchRequest | None = None,
    db: Session = Depends(get_db),
) -> TaskChangesResponse:
    """Validate and atomically apply patches strictly inside the task's isolated workspace."""
    execution = _get_execution_or_404(db, execution_id)
    settings = get_settings()
    explicit = payload.patches if payload is not None else None

    try:
        result, errors = apply_task_patches(
            db=db,
            execution=execution,
            settings=settings,
            explicit_patches=explicit,
        )
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except WorkspaceSecurityError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    if result.patch_status == "conflict":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="; ".join(errors) or "Patch hash conflict detected.",
        )
    if result.patch_status in {"failed", "rolled_back"}:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="; ".join(errors) or "Patch validation or application failed.",
        )
    return result


@router.post("/{execution_id}/test", response_model=TestRunResponse)
def run_task_tests(
    execution_id: str,
    payload: TestRunRequest | None = None,
    db: Session = Depends(get_db),
) -> TestRunResponse:
    """Execute allowlisted tests in a disposable Docker sandbox for the task workspace."""
    execution = _get_execution_or_404(db, execution_id)
    settings = get_settings()
    command_id = payload.command_id if payload is not None else None

    try:
        test_run = run_tests_for_execution(
            db=db,
            execution=execution,
            settings=settings,
            command_id_override=command_id,
        )
    except TestExecutionInProgressError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc

    return to_test_run_response(test_run)


@router.get("/{execution_id}/test-runs", response_model=list[TestRunResponse])
def read_task_test_runs(
    execution_id: str,
    db: Session = Depends(get_db),
) -> list[TestRunResponse]:
    """List persisted sandbox test runs for a task execution (newest first)."""
    _get_execution_or_404(db, execution_id)
    rows = list_test_runs(db, execution_id)
    return [to_test_run_response(r) for r in rows]


@router.get("/{execution_id}/test-runs/{test_run_id}", response_model=TestRunResponse)
def read_task_test_run(
    execution_id: str,
    test_run_id: str,
    db: Session = Depends(get_db),
) -> TestRunResponse:
    """Retrieve a single persisted sandbox test run for a task execution."""
    _get_execution_or_404(db, execution_id)
    row = db.get(TestRun, test_run_id)
    if row is None or row.execution_id != execution_id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Test run '{test_run_id}' not found for task '{execution_id}'.",
        )
    return to_test_run_response(row)


@router.get("/{execution_id}/debug-history", response_model=DebugHistoryResponse)
def read_task_debug_history(
    execution_id: str,
    db: Session = Depends(get_db),
) -> DebugHistoryResponse:
    """Return bounded debugging attempts and root-cause history for a task."""
    return get_debug_history(db, _get_execution_or_404(db, execution_id))


@router.get("/{execution_id}/review", response_model=CodeReviewResponse)
def read_task_review(
    execution_id: str,
    db: Session = Depends(get_db),
) -> CodeReviewResponse:
    """Return the independent code review verdict and findings for a task."""
    return get_code_review(_get_execution_or_404(db, execution_id))


@router.get("/{execution_id}/report", response_model=ExecutionReportResponse)
def read_task_report(
    execution_id: str,
    db: Session = Depends(get_db),
) -> ExecutionReportResponse:
    """Return the consolidated final execution report for a task."""
    return get_execution_report(db, _get_execution_or_404(db, execution_id))
