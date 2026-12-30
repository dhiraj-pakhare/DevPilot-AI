import time
from typing import Any

from sqlalchemy.orm import Session, sessionmaker

from app.agents.prompts.debug_review_prompts import (
    CODE_REVIEWER_SYSTEM_PROMPT,
    build_reviewer_prompt,
)
from app.database.models import TestRun
from app.models.agents import WorkflowState
from app.models.llm import (
    LLMError,
    LLMMessage,
    LLMProvider,
    LLMRequest,
    LLMStructuredOutputError,
)
from app.models.review import CodeReviewResult


def make_code_reviewer_node(
    session_factory: sessionmaker[Session],
    llm_provider: LLMProvider,
    max_schema_retries: int = 1,
):
    """Create the independent, strictly read-only Code Review Agent node."""

    def code_reviewer(state: WorkflowState) -> dict[str, Any]:
        started = time.perf_counter()
        errors = list(state.get("errors") or [])
        metadata = dict(state.get("execution_metadata") or {})
        timings = dict(metadata.get("node_timings_ms") or {})
        llm_calls = list(metadata.get("llm_calls") or [])

        file_changes = list(state.get("file_changes") or [])
        combined_diff = "\n".join(str(c.get("unified_diff") or "") for c in file_changes)
        test_status = str(state.get("test_status") or state.get("final_test_status") or "not_run")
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
                        "stdout": (run.stdout or "")[:1500],
                        "stderr": (run.stderr or "")[:1500],
                        "failure_summary": run.failure_summary,
                    }
        finally:
            session.close()

        prompt = build_reviewer_prompt(
            issue_description=state["issue_description"],
            implementation_plan=state.get("implementation_plan"),
            acceptance_criteria=list(state.get("acceptance_criteria") or []),
            combined_diff=combined_diff,
            test_summary=test_summary,
            retry_history=list(state.get("retry_history") or []),
        )
        request = LLMRequest(
            messages=[LLMMessage(role="user", content=prompt)],
            system_prompt=CODE_REVIEWER_SYSTEM_PROMPT,
            temperature=0.0,
            max_tokens=2000,
        )

        review: CodeReviewResult | None = None
        last_err: LLMError | None = None
        for attempt in range(max_schema_retries + 1):
            try:
                response, review = llm_provider.generate_structured(request, CodeReviewResult)
                llm_calls.append(
                    {
                        "node": "code_reviewer",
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

        timings["code_reviewer"] = round((time.perf_counter() - started) * 1000.0, 2)
        metadata["node_timings_ms"] = timings
        metadata["llm_calls"] = llm_calls

        if review is None:
            assert last_err is not None
            errors.append({"node": "code_reviewer", "code": last_err.code, "message": last_err.message})
            return {
                "current_node": "code_reviewer",
                "review_verdict": "incomplete",
                "review_result": None,
                "final_test_status": test_status,
                "execution_status": "incomplete",
                "errors": errors,
                "execution_metadata": metadata,
            }

        has_critical = any(f.severity == "critical" for f in review.findings)
        verdict = review.verdict
        # Never allow approval when a critical finding exists.
        if has_critical and verdict == "approved":
            verdict = "rejected"
            errors.append(
                {
                    "node": "code_reviewer",
                    "code": "critical_finding_override",
                    "message": "Review verdict overridden to 'rejected' due to critical security/correctness finding.",
                }
            )
            review = review.model_copy(update={"verdict": verdict})

        has_blocking = has_critical or any(f.severity == "high" for f in review.findings)
        tests_passed = test_status == "passed"

        if verdict == "rejected" or has_critical:
            final_status = "blocked"
        elif verdict == "incomplete":
            final_status = "incomplete"
        elif not tests_passed:
            final_status = "failed"
        elif verdict == "approved" and not has_blocking:
            final_status = "completed"
        else:
            final_status = "needs_review"

        return {
            "current_node": "code_reviewer",
            "review_verdict": verdict,
            "review_result": review.model_dump(),
            "final_test_status": test_status,
            "execution_status": final_status,
            "errors": errors,
            "execution_metadata": metadata,
        }

    return code_reviewer
