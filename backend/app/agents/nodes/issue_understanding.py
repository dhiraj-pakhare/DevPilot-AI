import time
from typing import Any

from app.agents.prompts.planning_prompts import (
    ISSUE_UNDERSTANDING_SYSTEM_PROMPT,
    build_issue_understanding_prompt,
)
from app.models.agents import IssueAnalysis, WorkflowState
from app.models.llm import (
    LLMError,
    LLMMessage,
    LLMProvider,
    LLMRequest,
    LLMStructuredOutputError,
)


def make_issue_understanding_node(
    llm_provider: LLMProvider,
    max_schema_retries: int = 1,
):
    """Create the Issue Understanding Agent LangGraph node."""

    def issue_understanding(state: WorkflowState) -> dict[str, Any]:
        started = time.perf_counter()
        errors = list(state.get("errors") or [])
        metadata = dict(state.get("execution_metadata") or {})
        timings = dict(metadata.get("node_timings_ms") or {})
        llm_calls = list(metadata.get("llm_calls") or [])

        prompt = build_issue_understanding_prompt(
            issue_description=state["issue_description"],
            repository_metadata=state.get("repository_metadata") or {},
            retrieved_chunks=state.get("retrieved_chunks") or [],
        )
        request = LLMRequest(
            messages=[LLMMessage(role="user", content=prompt)],
            system_prompt=ISSUE_UNDERSTANDING_SYSTEM_PROMPT,
            temperature=0.1,
            max_tokens=1500,
        )

        last_err: LLMError | None = None
        for attempt in range(max_schema_retries + 1):
            try:
                response, analysis = llm_provider.generate_structured(request, IssueAnalysis)
                llm_calls.append(
                    {
                        "node": "issue_understanding",
                        "provider": response.provider,
                        "model": response.model,
                        "latency_ms": response.latency_ms,
                        "total_tokens": response.usage.total_tokens,
                        "attempt": attempt + 1,
                    }
                )
                timings["issue_understanding"] = round((time.perf_counter() - started) * 1000.0, 2)
                metadata["node_timings_ms"] = timings
                metadata["llm_calls"] = llm_calls

                if analysis.needs_clarification:
                    errors.append(
                        {
                            "node": "issue_understanding",
                            "code": "unclear_issue",
                            "message": (
                                "Engineering issue requires clarification before planning: "
                                + ("; ".join(analysis.missing_information or analysis.ambiguities) or analysis.summary)
                            ),
                        }
                    )
                    return {
                        "current_node": "issue_understanding",
                        "issue_analysis": analysis.model_dump(),
                        "acceptance_criteria": analysis.acceptance_criteria,
                        "execution_status": "needs_clarification",
                        "errors": errors,
                        "execution_metadata": metadata,
                    }

                return {
                    "current_node": "issue_understanding",
                    "issue_analysis": analysis.model_dump(),
                    "acceptance_criteria": analysis.acceptance_criteria,
                    "execution_status": "running",
                    "errors": errors,
                    "execution_metadata": metadata,
                }
            except LLMStructuredOutputError as exc:
                last_err = exc
                if attempt >= max_schema_retries:
                    break
            except LLMError as exc:
                last_err = exc
                break

        assert last_err is not None
        errors.append(
            {
                "node": "issue_understanding",
                "code": last_err.code,
                "message": last_err.message,
            }
        )
        timings["issue_understanding"] = round((time.perf_counter() - started) * 1000.0, 2)
        metadata["node_timings_ms"] = timings
        metadata["llm_calls"] = llm_calls
        return {
            "current_node": "issue_understanding",
            "execution_status": "failed",
            "errors": errors,
            "execution_metadata": metadata,
        }

    return issue_understanding
