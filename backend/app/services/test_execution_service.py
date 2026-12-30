import logging
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings
from app.database.models import TaskExecution, TestRun
from app.models.llm import redact_secrets
from app.models.sandbox import TestRunResponse
from app.sandbox.docker_runner import (
    DockerRunnerProtocol,
    SubprocessDockerRunner,
    truncate_output,
)
from app.sandbox.policy import (
    SandboxPolicyError,
    build_container_spec,
    detect_test_framework,
    get_allowlisted_command,
)

logger = logging.getLogger(__name__)

# Strict single-container-at-a-time lock for 8 GB unified-RAM Apple Silicon Macs.
_DOCKER_EXEC_LOCK = threading.Lock()
_ACTIVE_EXECUTIONS_LOCK = threading.Lock()
_ACTIVE_EXECUTIONS: set[str] = set()


class TestExecutionInProgressError(Exception):
    """Raised when a Docker test execution is already running globally or for this task."""


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _secrets_to_redact(settings: Settings) -> list[str]:
    return [s for s in (settings.gemini_api_key, settings.github_token) if s]


def to_test_run_response(row: TestRun) -> TestRunResponse:
    return TestRunResponse(
        test_run_id=row.id,
        execution_id=row.execution_id,
        framework=row.framework,
        command_id=row.command_id,
        status=row.status,  # type: ignore[arg-type]
        exit_code=row.exit_code,
        stdout=row.stdout,
        stderr=row.stderr,
        duration_ms=row.duration_ms,
        container_id=row.container_id,
        failure_summary=row.failure_summary,
        started_at=row.started_at,
        completed_at=row.completed_at,
        created_at=row.created_at,
    )


def _persist_test_run(
    db: Session,
    execution: TaskExecution,
    *,
    test_run_id: str,
    framework: str,
    command_id: str,
    status: str,
    exit_code: int | None = None,
    stdout: str = "",
    stderr: str = "",
    duration_ms: float = 0.0,
    container_id: str | None = None,
    failure_summary: str | None = None,
    started_at: datetime | None = None,
    completed_at: datetime | None = None,
) -> TestRun:
    row = TestRun(
        id=test_run_id,
        execution_id=execution.id,
        framework=framework,
        command_id=command_id,
        status=status,
        exit_code=exit_code,
        stdout=stdout,
        stderr=stderr,
        duration_ms=duration_ms,
        container_id=container_id,
        failure_summary=failure_summary,
        started_at=started_at,
        completed_at=completed_at or _utcnow(),
    )
    execution.test_status = status
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def run_tests_for_execution(
    db: Session,
    execution: TaskExecution,
    settings: Settings,
    *,
    command_id_override: str | None = None,
    runner: DockerRunnerProtocol | None = None,
) -> TestRun:
    """Execute allowlisted tests inside a disposable, hardened Docker container."""
    with _ACTIVE_EXECUTIONS_LOCK:
        if execution.id in _ACTIVE_EXECUTIONS:
            raise TestExecutionInProgressError(
                f"A test execution is already running for task '{execution.id}'."
            )
        _ACTIVE_EXECUTIONS.add(execution.id)

    lock_acquired = _DOCKER_EXEC_LOCK.acquire(blocking=False)
    if not lock_acquired:
        with _ACTIVE_EXECUTIONS_LOCK:
            _ACTIVE_EXECUTIONS.discard(execution.id)
        raise TestExecutionInProgressError(
            "Another Docker test execution is already running. Only one container is allowed at a time."
        )

    test_run_id = str(uuid.uuid4())
    started_at = _utcnow()
    secrets = _secrets_to_redact(settings)
    docker_runner = runner or SubprocessDockerRunner(settings)

    try:
        if not execution.workspace_path:
            return _persist_test_run(
                db,
                execution,
                test_run_id=test_run_id,
                framework="unknown",
                command_id="none",
                status="skipped",
                failure_summary="Task has no isolated workspace to test.",
                started_at=started_at,
            )

        ws_path = Path(execution.workspace_path).resolve()
        expected_root = (Path(settings.workspace_dir).resolve() / "_tasks").resolve()
        try:
            ws_path.relative_to(expected_root)
        except ValueError:
            return _persist_test_run(
                db,
                execution,
                test_run_id=test_run_id,
                framework="unknown",
                command_id="none",
                status="environment_error",
                failure_summary="Task workspace path escapes allowed _tasks directory.",
                started_at=started_at,
            )

        if not ws_path.exists() or not ws_path.is_dir():
            return _persist_test_run(
                db,
                execution,
                test_run_id=test_run_id,
                framework="unknown",
                command_id="none",
                status="environment_error",
                failure_summary=f"Task workspace directory does not exist: {ws_path}",
                started_at=started_at,
            )

        # Framework detection or explicit allowlisted command selection.
        try:
            if command_id_override is not None:
                detected = get_allowlisted_command(command_id_override, settings)
            else:
                detected = detect_test_framework(ws_path, settings)
        except SandboxPolicyError as exc:
            return _persist_test_run(
                db,
                execution,
                test_run_id=test_run_id,
                framework="unsupported",
                command_id=command_id_override or "unknown",
                status="unsupported",
                failure_summary=str(exc),
                started_at=started_at,
            )

        if detected is None:
            return _persist_test_run(
                db,
                execution,
                test_run_id=test_run_id,
                framework="none",
                command_id="none",
                status="unsupported",
                failure_summary="No supported test framework detected in task workspace.",
                started_at=started_at,
            )

        # Docker availability check (never installs Docker or pulls images automatically).
        availability = docker_runner.check_availability()
        if not availability.available:
            return _persist_test_run(
                db,
                execution,
                test_run_id=test_run_id,
                framework=detected.framework,
                command_id=detected.command_id,
                status="environment_error",
                failure_summary=availability.detail or "Docker daemon is unavailable.",
                started_at=started_at,
            )

        if not docker_runner.image_exists(detected.image):
            return _persist_test_run(
                db,
                execution,
                test_run_id=test_run_id,
                framework=detected.framework,
                command_id=detected.command_id,
                status="environment_error",
                failure_summary=(
                    f"Required container image '{detected.image}' is not present locally. "
                    f"Pull it manually with: docker pull {detected.image}"
                ),
                started_at=started_at,
            )

        container_name = f"devpilot-test-{test_run_id[:12]}"
        try:
            spec = build_container_spec(
                container_name=container_name,
                workspace_host_path=ws_path,
                detected=detected,
                settings=settings,
            )
        except SandboxPolicyError as exc:
            return _persist_test_run(
                db,
                execution,
                test_run_id=test_run_id,
                framework=detected.framework,
                command_id=detected.command_id,
                status="environment_error",
                failure_summary=str(exc),
                started_at=started_at,
            )

        raw = docker_runner.run(spec, max_output_bytes=settings.docker_max_output_bytes)
        safe_stdout = redact_secrets(truncate_output(raw.stdout, settings.docker_max_output_bytes), secrets)
        safe_stderr = redact_secrets(truncate_output(raw.stderr, settings.docker_max_output_bytes), secrets)

        if raw.environment_error:
            status = "environment_error"
            summary = redact_secrets(raw.environment_error, secrets)
        elif raw.timed_out:
            status = "timed_out"
            summary = f"Test execution timed out after {spec.timeout_seconds} seconds."
        elif raw.exit_code == 0:
            status = "passed"
            summary = None
        else:
            status = "failed"
            summary = f"Tests exited with code {raw.exit_code}."

        return _persist_test_run(
            db,
            execution,
            test_run_id=test_run_id,
            framework=detected.framework,
            command_id=detected.command_id,
            status=status,
            exit_code=raw.exit_code,
            stdout=safe_stdout,
            stderr=safe_stderr,
            duration_ms=raw.duration_ms,
            container_id=raw.container_id,
            failure_summary=summary,
            started_at=started_at,
            completed_at=_utcnow(),
        )
    finally:
        _DOCKER_EXEC_LOCK.release()
        with _ACTIVE_EXECUTIONS_LOCK:
            _ACTIVE_EXECUTIONS.discard(execution.id)


def list_test_runs(db: Session, execution_id: str) -> list[TestRun]:
    return list(
        db.execute(
            select(TestRun)
            .where(TestRun.execution_id == execution_id)
            .order_by(TestRun.created_at.desc())
        ).scalars().all()
    )
