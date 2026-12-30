import statistics
from collections import Counter

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.database.models import DebugAttempt, PullRequest, Repository, TaskExecution, TestRun
from app.database.session import get_db

router = APIRouter(prefix="/api", tags=["metrics"])


class MetricsResponse(BaseModel):
    total_repositories: int
    total_tasks: int
    total_pull_requests: int
    total_test_runs: int
    total_debug_attempts: int
    task_status_counts: dict[str, int]
    test_status_counts: dict[str, int]
    failure_category_counts: dict[str, int]
    provider_usage_counts: dict[str, int]
    total_tokens_consumed: int
    avg_execution_duration_ms: float | None
    avg_debug_attempts_per_task: float | None
    benchmark_status: str = "not_run"


@router.get("/metrics", response_model=MetricsResponse)
def read_metrics(db: Session = Depends(get_db)) -> MetricsResponse:
    """Return real persisted platform observability metrics (never fabricated)."""
    repos = list(db.execute(select(Repository.id)).scalars().all())
    tasks = list(db.execute(select(TaskExecution)).scalars().all())
    prs = list(db.execute(select(PullRequest.id)).scalars().all())
    test_runs = list(db.execute(select(TestRun.status)).scalars().all())
    debug_rows = list(db.execute(select(DebugAttempt.failure_category)).scalars().all())

    task_statuses = Counter(t.status for t in tasks)
    test_statuses = Counter(test_runs)
    failure_categories = Counter(debug_rows)
    provider_counts: Counter[str] = Counter()
    total_tokens = 0
    durations: list[float] = []

    for task in tasks:
        if task.started_at and task.completed_at:
            delta_ms = (task.completed_at - task.started_at).total_seconds() * 1000.0
            if delta_ms >= 0:
                durations.append(delta_ms)
        meta = task.execution_metadata or {}
        for call in meta.get("llm_calls") or []:
            if isinstance(call, dict):
                provider = str(call.get("provider") or "unknown")
                provider_counts[provider] += 1
                tok = call.get("total_tokens")
                if isinstance(tok, int):
                    total_tokens += tok

    return MetricsResponse(
        total_repositories=len(repos),
        total_tasks=len(tasks),
        total_pull_requests=len(prs),
        total_test_runs=len(test_runs),
        total_debug_attempts=len(debug_rows),
        task_status_counts=dict(task_statuses),
        test_status_counts=dict(test_statuses),
        failure_category_counts=dict(failure_categories),
        provider_usage_counts=dict(provider_counts),
        total_tokens_consumed=total_tokens,
        avg_execution_duration_ms=round(statistics.fmean(durations), 2) if durations else None,
        avg_debug_attempts_per_task=(
            round(len(debug_rows) / len(tasks), 2) if tasks else None
        ),
        benchmark_status="not_run",
    )
