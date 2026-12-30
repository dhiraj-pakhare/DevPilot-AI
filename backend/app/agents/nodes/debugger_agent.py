import hashlib
import time
from typing import Any

from sqlalchemy.orm import Session, sessionmaker

from app.agents.prompts.debug_review_prompts import (
    DEBUGGER_SYSTEM_PROMPT,
    build_debugger_prompt,
)
from app.config import Settings
from app.database.models import DebugAttempt, TestRun
from app.models.agents import WorkflowState
from app.models.llm import (
    LLMError,
    LLMMessage,
    LLMProvider,
    LLMRequest,
    LLMStructuredOutputError,
)
from app.models.review import DebugDiagnosis

_NON_RETRYABLE_TEST_STATUSES = frozenset({"environment_error", "unsupported", "skipped", "timed_out"})


def compute_failure_fingerprint(
    status: str,
    exit_code: int | None,
    stderr: str,
    failure_summary: str | None,
) -> str:
    raw = f"{status}|{exit_code}|{(stderr or '')[:2000]}|{(failure_summary or '')[:500]}"
    return hashlib.sha256(raw.encode("utf-8", errors="replace")).hexdigest()


def make_debugger_agent_node(
    session_factory: sessionmaker[Session],
    llm_provider: LLMProvider,
    settings: Settings,
    max_schema_retries: int = 1,
):
    """Create the bounded Debugger Agent node."""

    def debugger_agent(state: WorkflowState) -> dict[str, Any]:
        started = time.perf_counter()
        errors = list(state.get("errors") or [])
        metadata = dict(state.get("execution_metadata") or {})
        timings = dict(metadata.get("node_timings_ms") or {})
        llm_calls = list(metadata.get("llm_calls") or [])

        debug_attempt = int(state.get("debug_attempt") or 0) + 1
        max_debug = min(int(state.get("max_debug_attempts") or settings.max_debug_attempts), 3)
        total_runs = int(state.get("total_test_runs") or 0)
        max_runs = min(int(state.get("max_total_test_runs") or settings.max_total_test_runs), 4)
        repeated_count = int(state.get("repeated_failure_count") or 0)
        seen_failures = list(state.get("failure_fingerprints") or [])
        seen_patches = list(state.get("patch_fingerprints") or [])
        prev_summaries = list(state.get("previous_attempt_summaries") or [])
        retry_history = list(state.get("retry_history") or [])
        test_status = str(state.get("test_status") or "failed")
        test_run_id = state.get("test_run_id")

        test_summary: dict[str, Any] = {"status": test_status}
        session = session_factory()
        try:
            if test_run_id:
                run = session.get(TestRun, test_run_id)
                if run is not None:
                    test_summary = {
                        "test_run_id": run.id,
                        "framework": run.framework,
                        "status": run.status,
                        "exit_code": run.exit_code,
                        "stdout": (run.stdout or "")[:2000],
                        "stderr": (run.stderr or "")[:2000],
                        "failure_summary": run.failure_summary,
                    }

            failure_fp = compute_failure_fingerprint(
                status=str(test_summary.get("status") or test_status),
                exit_code=test_summary.get("exit_code"),
                stderr=str(test_summary.get("stderr") or ""),
                failure_summary=test_summary.get("failure_summary"),
            )
            latest_patch_fp = seen_patches[-1] if seen_patches else None

            def _record_attempt(
                *,
                category: str,
                is_env: bool,
                root_cause: str,
                why_failed: str,
                corrective_plan: str,
                decision: str,
                affected_files: list[str] | None = None,
                affected_symbols: list[str] | None = None,
                evidence_refs: list[str] | None = None,
            ) -> None:
                session.add(
                    DebugAttempt(
                        execution_id=state["execution_id"],
                        attempt_number=debug_attempt,
                        test_run_id=test_run_id,
                        failure_category=category,
                        is_environment_failure=is_env,
                        root_cause=root_cause,
                        why_previous_failed=why_failed,
                        affected_files=affected_files or [],
                        affected_symbols=affected_symbols or [],
                        evidence_refs=evidence_refs or [],
                        corrective_plan=corrective_plan,
                        patch_fingerprint=latest_patch_fp,
                        failure_fingerprint=failure_fp,
                        decision=decision,
                    )
                )
                session.commit()

            # Immediate stop for non-code environment failures.
            if test_status in _NON_RETRYABLE_TEST_STATUSES:
                msg = f"Stopping retries because test status '{test_status}' is not repairable via code edits."
                _record_attempt(
                    category="timeout" if test_status == "timed_out" else "environment_error",
                    is_env=True,
                    root_cause=str(test_summary.get("failure_summary") or msg),
                    why_failed=msg,
                    corrective_plan="Resolve runtime environment or timeout issue before retrying.",
                    decision="stopped_environment",
                )
                retry_history.append(
                    {"attempt": debug_attempt, "decision": "stopped_environment", "test_status": test_status}
                )
                timings["debugger_agent"] = round((time.perf_counter() - started) * 1000.0, 2)
                metadata["node_timings_ms"] = timings
                return {
                    "current_node": "debugger_agent",
                    "debug_attempt": debug_attempt,
                    "failure_classification": "timeout" if test_status == "timed_out" else "environment_error",
                    "root_cause_analysis": str(test_summary.get("failure_summary") or msg),
                    "should_retry": False,
                    "retry_history": retry_history,
                    "final_test_status": test_status,
                    "execution_metadata": metadata,
                }

            # Detect repeated identical test failure.
            if failure_fp in seen_failures:
                repeated_count += 1
                msg = "Detected repeated identical test failure; halting retries."
                _record_attempt(
                    category="unknown",
                    is_env=False,
                    root_cause=str(test_summary.get("failure_summary") or msg),
                    why_failed=msg,
                    corrective_plan="Escalate to Code Review; repeated identical failure.",
                    decision="stopped_repeated",
                )
                retry_history.append(
                    {"attempt": debug_attempt, "decision": "stopped_repeated", "failure_fp": failure_fp[:12]}
                )
                errors.append({"node": "debugger_agent", "code": "repeated_failure", "message": msg})
                timings["debugger_agent"] = round((time.perf_counter() - started) * 1000.0, 2)
                metadata["node_timings_ms"] = timings
                return {
                    "current_node": "debugger_agent",
                    "debug_attempt": debug_attempt,
                    "repeated_failure_count": repeated_count,
                    "should_retry": False,
                    "retry_history": retry_history,
                    "final_test_status": test_status,
                    "errors": errors,
                    "execution_metadata": metadata,
                }

            seen_failures.append(failure_fp)

            prompt = build_debugger_prompt(
                issue_description=state["issue_description"],
                implementation_plan=state.get("implementation_plan"),
                file_changes=list(state.get("file_changes") or []),
                test_summary=test_summary,
                previous_summaries=prev_summaries,
            )
            request = LLMRequest(
                messages=[LLMMessage(role="user", content=prompt)],
                system_prompt=DEBUGGER_SYSTEM_PROMPT,
                temperature=0.1,
                max_tokens=1500,
            )

            diagnosis: DebugDiagnosis | None = None
            last_err: LLMError | None = None
            for attempt in range(max_schema_retries + 1):
                try:
                    response, diagnosis = llm_provider.generate_structured(request, DebugDiagnosis)
                    llm_calls.append(
                        {
                            "node": "debugger_agent",
                            "provider": response.provider,
                            "model": response.model,
                            "latency_ms": response.latency_ms,
                            "total_tokens": response.usage.total_tokens,
                            "attempt": attempt + 1,
                        }
                    )
                    break
                except LLMStructuredOutputError as exc:
                    last_err = exc
                    if attempt >= max_schema_retries:
                        break
                except LLMError as exc:
                    last_err = exc
                    break

            if diagnosis is None:
                assert last_err is not None
                _record_attempt(
                    category="unknown",
                    is_env=False,
                    root_cause=last_err.message,
                    why_failed="Debugger LLM call failed.",
                    corrective_plan="Cannot retry without valid diagnosis.",
                    decision="failed",
                )
                errors.append({"node": "debugger_agent", "code": last_err.code, "message": last_err.message})
                timings["debugger_agent"] = round((time.perf_counter() - started) * 1000.0, 2)
                metadata["node_timings_ms"] = timings
                metadata["llm_calls"] = llm_calls
                return {
                    "current_node": "debugger_agent",
                    "debug_attempt": debug_attempt,
                    "should_retry": False,
                    "failure_fingerprints": seen_failures,
                    "final_test_status": test_status,
                    "errors": errors,
                    "execution_metadata": metadata,
                }

            should_retry = True
            decision = "retry"
            if diagnosis.is_environment_failure:
                should_retry = False
                decision = "stopped_environment"
            elif debug_attempt >= max_debug or total_runs >= max_runs:
                should_retry = False
                decision = "stopped_exhausted"
            elif state.get("repeated_patch_detected"):
                should_retry = False
                decision = "stopped_repeated_patch"

            _record_attempt(
                category=diagnosis.failure_category,
                is_env=diagnosis.is_environment_failure,
                root_cause=diagnosis.root_cause,
                why_failed=diagnosis.why_previous_failed,
                corrective_plan=diagnosis.corrective_plan,
                decision=decision,
                affected_files=diagnosis.affected_files,
                affected_symbols=diagnosis.affected_symbols,
                evidence_refs=diagnosis.evidence_refs,
            )

            prev_summaries.append(
                f"Attempt {debug_attempt} ({diagnosis.failure_category}): {diagnosis.root_cause}"
            )
            retry_history.append(
                {
                    "attempt": debug_attempt,
                    "category": diagnosis.failure_category,
                    "decision": decision,
                    "is_environment_failure": diagnosis.is_environment_failure,
                }
            )
            timings["debugger_agent"] = round((time.perf_counter() - started) * 1000.0, 2)
            metadata["node_timings_ms"] = timings
            metadata["llm_calls"] = llm_calls

            return {
                "current_node": "debugger_agent",
                "debug_attempt": debug_attempt,
                "failure_classification": diagnosis.failure_category,
                "root_cause_analysis": diagnosis.root_cause,
                "debugging_plan": diagnosis.corrective_plan,
                "previous_attempt_summaries": prev_summaries,
                "failure_fingerprints": seen_failures,
                "retry_history": retry_history,
                "should_retry": should_retry,
                "final_test_status": test_status,
                "errors": errors,
                "execution_metadata": metadata,
            }
        finally:
            session.close()

    return debugger_agent
