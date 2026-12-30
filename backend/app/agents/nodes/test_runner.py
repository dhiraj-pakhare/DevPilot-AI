import time
from typing import Any

from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings
from app.database.models import TaskExecution
from app.models.agents import WorkflowState
from app.sandbox.docker_runner import DockerRunnerProtocol
from app.services.test_execution_service import (
    TestExecutionInProgressError,
    run_tests_for_execution,
)


def make_test_runner_node(
    session_factory: sessionmaker[Session],
    settings: Settings,
    runner: DockerRunnerProtocol | None = None,
):
    """Create the Phase 7 Test Runner node (runs tests without auto-repair or retries)."""

    def test_runner(state: WorkflowState) -> dict[str, Any]:
        started = time.perf_counter()
        errors = list(state.get("errors") or [])
        metadata = dict(state.get("execution_metadata") or {})
        timings = dict(metadata.get("node_timings_ms") or {})

        session = session_factory()
        try:
            execution = session.get(TaskExecution, state["execution_id"])
            if execution is None:
                errors.append(
                    {
                        "node": "test_runner",
                        "code": "execution_not_found",
                        "message": f"TaskExecution '{state['execution_id']}' not found.",
                    }
                )
                timings["test_runner"] = round((time.perf_counter() - started) * 1000.0, 2)
                metadata["node_timings_ms"] = timings
                return {
                    "current_node": "test_runner",
                    "test_status": "environment_error",
                    "execution_status": "failed",
                    "errors": errors,
                    "execution_metadata": metadata,
                }

            # Ensure workspace_path from Developer Agent state is visible before testing.
            if state.get("workspace_path") and not execution.workspace_path:
                execution.workspace_path = state["workspace_path"]
                session.commit()

            try:
                test_run = run_tests_for_execution(
                    db=session,
                    execution=execution,
                    settings=settings,
                    runner=runner,
                )
            except TestExecutionInProgressError as exc:
                errors.append(
                    {
                        "node": "test_runner",
                        "code": "test_in_progress",
                        "message": str(exc),
                    }
                )
                timings["test_runner"] = round((time.perf_counter() - started) * 1000.0, 2)
                metadata["node_timings_ms"] = timings
                return {
                    "current_node": "test_runner",
                    "test_status": "environment_error",
                    "execution_status": "failed",
                    "errors": errors,
                    "execution_metadata": metadata,
                }

            timings["test_runner"] = round((time.perf_counter() - started) * 1000.0, 2)
            metadata["node_timings_ms"] = timings
            metadata["test_run_id"] = test_run.id
            metadata["test_framework"] = test_run.framework
            metadata["test_exit_code"] = test_run.exit_code
            total_runs = int(state.get("total_test_runs") or 0) + 1
            metadata["total_test_runs"] = total_runs

            if test_run.status != "passed" and test_run.failure_summary:
                errors.append(
                    {
                        "node": "test_runner",
                        "code": f"test_{test_run.status}",
                        "message": test_run.failure_summary,
                    }
                )

            exec_status = "completed" if test_run.status == "passed" else "failed"
            return {
                "current_node": "test_runner",
                "test_status": test_run.status,
                "final_test_status": test_run.status,
                "test_run_id": test_run.id,
                "total_test_runs": total_runs,
                "execution_status": exec_status,
                "errors": errors,
                "execution_metadata": metadata,
            }
        finally:
            session.close()

    return test_runner
