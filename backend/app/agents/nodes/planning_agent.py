import time
from typing import Any

from app.agents.prompts.planning_prompts import (
    PLANNING_AGENT_SYSTEM_PROMPT,
    build_planning_prompt,
)
from app.models.agents import ImplementationPlan, WorkflowState
from app.models.llm import (
    LLMError,
    LLMMessage,
    LLMProvider,
    LLMRequest,
    LLMStructuredOutputError,
)


def make_planning_agent_node(
    llm_provider: LLMProvider,
    max_schema_retries: int = 1,
):
    """Create the Planning Agent LangGraph node."""

    def planning_agent(state: WorkflowState) -> dict[str, Any]:
        started = time.perf_counter()
        errors = list(state.get("errors") or [])
        metadata = dict(state.get("execution_metadata") or {})
        timings = dict(metadata.get("node_timings_ms") or {})
        llm_calls = list(metadata.get("llm_calls") or [])

        prompt = build_planning_prompt(
            issue_description=state["issue_description"],
            repository_metadata=state.get("repository_metadata") or {},
            retrieved_chunks=state.get("retrieved_chunks") or [],
            issue_analysis=state.get("issue_analysis") or {},
            acceptance_criteria=state.get("acceptance_criteria") or [],
        )
        request = LLMRequest(
            messages=[LLMMessage(role="user", content=prompt)],
            system_prompt=PLANNING_AGENT_SYSTEM_PROMPT,
            temperature=0.1,
            max_tokens=2048,
        )

        last_err: LLMError | None = None
        for attempt in range(max_schema_retries + 1):
            try:
                response, plan = llm_provider.generate_structured(request, ImplementationPlan)
                llm_calls.append(
                    {
                        "node": "planning_agent",
                        "provider": response.provider,
                        "model": response.model,
                        "latency_ms": response.latency_ms,
                        "total_tokens": response.usage.total_tokens,
                        "attempt": attempt + 1,
                    }
                )
                timings["planning_agent"] = round((time.perf_counter() - started) * 1000.0, 2)
                metadata["node_timings_ms"] = timings
                metadata["llm_calls"] = llm_calls
                return {
                    "current_node": "planning_agent",
                    "implementation_plan": plan.model_dump(),
                    "execution_status": "completed",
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
                "node": "planning_agent",
                "code": last_err.code,
                "message": last_err.message,
            }
        )
        timings["planning_agent"] = round((time.perf_counter() - started) * 1000.0, 2)
        metadata["node_timings_ms"] = timings
        metadata["llm_calls"] = llm_calls
        return {
            "current_node": "planning_agent",
            "execution_status": "failed",
            "errors": errors,
            "execution_metadata": metadata,
        }

    return planning_agent
