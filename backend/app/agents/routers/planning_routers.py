from typing import Literal

from app.models.agents import WorkflowState


def route_after_analysis(state: WorkflowState) -> Literal["issue_understanding", "end"]:
    """Route to issue understanding only when repository context was retrieved successfully."""
    if state.get("execution_status") == "failed":
        return "end"
    if not state.get("retrieved_chunks"):
        return "end"
    return "issue_understanding"


def route_after_issue_understanding(state: WorkflowState) -> Literal["planning_agent", "end"]:
    """Route to planner only when issue analysis succeeded and is sufficiently clear."""
    status = state.get("execution_status")
    if status in {"failed", "needs_clarification"}:
        return "end"
    if not state.get("issue_analysis"):
        return "end"
    return "planning_agent"


def route_after_planning(state: WorkflowState) -> Literal["developer_agent", "end"]:
    """Route to developer agent only when a valid implementation plan exists."""
    if state.get("execution_status") == "failed":
        return "end"
    plan = state.get("implementation_plan")
    if not plan or not plan.get("steps"):
        return "end"
    return "developer_agent"


def route_after_developer(state: WorkflowState) -> Literal["test_runner", "end"]:
    """Route to test runner only when an isolated workspace exists and patch succeeded/partial."""
    if state.get("execution_status") == "failed":
        return "end"
    if not state.get("workspace_path"):
        return "end"
    return "test_runner"


def route_after_test_runner(state: WorkflowState) -> Literal["code_reviewer", "debugger_agent"]:
    """Route passed/non-retryable/exhausted test outcomes to reviewer, else to debugger."""
    test_status = str(state.get("test_status") or "failed")
    if test_status in {"passed", "environment_error", "unsupported", "skipped", "timed_out"}:
        return "code_reviewer"

    debug_attempt = int(state.get("debug_attempt") or 0)
    max_debug = min(int(state.get("max_debug_attempts") or 3), 3)
    total_runs = int(state.get("total_test_runs") or 0)
    max_runs = min(int(state.get("max_total_test_runs") or 4), 4)

    if debug_attempt >= max_debug or total_runs >= max_runs:
        return "code_reviewer"
    if int(state.get("repeated_failure_count") or 0) > 0:
        return "code_reviewer"
    if state.get("repeated_patch_detected"):
        return "code_reviewer"
    return "debugger_agent"


def route_after_debugger(state: WorkflowState) -> Literal["developer_agent", "code_reviewer"]:
    """Retry developer only when debugger explicitly approves a bounded retry."""
    if state.get("should_retry"):
        return "developer_agent"
    return "code_reviewer"


def route_after_review(state: WorkflowState) -> Literal["developer_agent", "end"]:
    """Allow changes_requested back to developer only within retry budget and without repeated failures."""
    if state.get("review_verdict") != "changes_requested":
        return "end"
    if int(state.get("repeated_failure_count") or 0) > 0:
        return "end"
    if state.get("repeated_patch_detected"):
        return "end"
    if str(state.get("test_status") or "") in {"environment_error", "unsupported", "skipped", "timed_out"}:
        return "end"
    debug_attempt = int(state.get("debug_attempt") or 0)
    max_debug = min(int(state.get("max_debug_attempts") or 3), 3)
    total_runs = int(state.get("total_test_runs") or 0)
    max_runs = min(int(state.get("max_total_test_runs") or 4), 4)
    if debug_attempt < max_debug and total_runs < max_runs:
        return "developer_agent"
    return "end"
