import json
from pathlib import Path
from typing import TypeVar

import pytest
from fastapi.testclient import TestClient
from pydantic import BaseModel

from app.agents.graph import build_planning_graph
from app.config import get_settings
from app.database.models import Repository, TaskExecution
from app.database.session import get_session_factory, init_db, reset_engine
from app.main import create_app
from app.models.agents import ImplementationPlan, IssueAnalysis, WorkflowState
from app.models.llm import (
    LLMRequest,
    LLMResponse,
    LLMStructuredOutputError,
    LLMUnavailableError,
    ProviderHealthInfo,
    TokenUsage,
)
from app.models.retrieval import SearchResponse
from app.services.indexing_service import index_repository
from app.services.task_service import run_planning_task

T = TypeVar("T", bound=BaseModel)


class FakeLLMProvider:
    """Deterministic in-memory LLM provider for Phase 5 tests."""

    provider_name = "fake"
    model_name = "fake-planner-v1"

    def __init__(self, responses: list[object]) -> None:
        self._responses = list(responses)
        self.calls: list[str] = []

    def generate(self, request: LLMRequest) -> LLMResponse:
        raise NotImplementedError

    def generate_structured(self, request: LLMRequest, schema: type[T]) -> tuple[LLMResponse, T]:
        self.calls.append(schema.__name__)
        if not self._responses:
            raise AssertionError(f"Unexpected LLM call for schema {schema.__name__}")
        item = self._responses.pop(0)
        if isinstance(item, Exception):
            raise item
        validated = schema.model_validate(item)
        return (
            LLMResponse(
                provider=self.provider_name,
                model=self.model_name,
                content=json.dumps(validated.model_dump()),
                parsed=validated.model_dump(),
                latency_ms=12.5,
                usage=TokenUsage(prompt_tokens=100, completion_tokens=50, total_tokens=150),
                finish_reason="STOP",
            ),
            validated,
        )

    def health_check(self) -> ProviderHealthInfo:
        return ProviderHealthInfo(
            provider=self.provider_name,
            configured=True,
            available=True,
            selected_model=self.model_name,
            status="ok",
        )


def _sample_issue_analysis(*, needs_clarification: bool = False) -> dict:
    return {
        "summary": "Invalid credentials trigger an unhandled 500 error in auth endpoint.",
        "problem_statement": "verify_password fails on malformed/missing credentials instead of returning 401.",
        "expected_behavior": "Return HTTP 401 with a safe error message for invalid credentials.",
        "explicit_requirements": ["Return 401 instead of 500", "Add unit tests"],
        "implicit_requirements": ["Do not leak password hashes in responses"],
        "ambiguities": ["Exact error JSON field name"] if needs_clarification else [],
        "missing_information": ["Which auth endpoint path is failing?"] if needs_clarification else [],
        "acceptance_criteria": [
            "Invalid password returns 401",
            "Missing user returns 401",
            "Automated tests cover invalid credential paths",
        ],
        "needs_clarification": needs_clarification,
    }


def _sample_plan() -> dict:
    return {
        "summary": "Guard credential verification against None/empty inputs and return 401.",
        "steps": [
            {
                "step_number": 1,
                "title": "Handle invalid credential inputs",
                "description": "Validate non-empty credentials and catch missing user records cleanly.",
                "files": ["auth.py"],
                "rationale": "Prevents unhandled exceptions from propagating as HTTP 500.",
            },
            {
                "step_number": 2,
                "title": "Add authentication failure tests",
                "description": "Add tests asserting 401 responses for wrong password and unknown user.",
                "files": ["tests/test_auth.py"],
                "rationale": "Verifies the fix and prevents regressions.",
            },
        ],
        "files_to_modify": [
            {
                "file_path": "auth.py",
                "action": "modify",
                "reason": "Contains verify_password implementation.",
                "related_symbols": ["verify_password"],
            }
        ],
        "risks": ["Avoid revealing whether an email exists."],
        "dependencies": [],
        "test_strategy": "Run pytest on auth unit tests.",
        "validation_steps": ["Verify invalid password returns 401", "Verify valid password still succeeds"],
    }


@pytest.fixture()
def agent_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_path = tmp_path / "test_agents.db"
    workspace_dir = tmp_path / "workspaces"
    index_dir = tmp_path / "indexes"
    workspace_dir.mkdir(parents=True, exist_ok=True)
    index_dir.mkdir(parents=True, exist_ok=True)

    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_path}")
    monkeypatch.setenv("WORKSPACE_DIR", str(workspace_dir))
    monkeypatch.setenv("INDEX_DIR", str(index_dir))
    monkeypatch.setenv("EMBEDDING_PROVIDER", "hashing")
    get_settings.cache_clear()
    reset_engine()
    init_db()

    yield {"tmp_path": tmp_path, "workspace_dir": workspace_dir, "index_dir": index_dir}

    reset_engine()
    get_settings.cache_clear()


def _create_indexed_repo(env: dict, owner: str = "acme", name: str = "auth-api") -> int:
    repo_dir = env["workspace_dir"] / f"{owner}__{name}"
    repo_dir.mkdir(parents=True, exist_ok=True)
    (repo_dir / "auth.py").write_text(
        'def verify_password(raw: str, hashed: str) -> bool:\n'
        '    """Verify user credentials."""\n'
        '    return raw == hashed\n',
        encoding="utf-8",
    )
    session = get_session_factory()()
    try:
        repo = Repository(
            url=f"https://github.com/{owner}/{name}",
            owner=owner,
            name=name,
            local_path=str(repo_dir),
            languages={"Python": 1},
            primary_language="Python",
            total_files=1,
            status="ready",
        )
        session.add(repo)
        session.commit()
        session.refresh(repo)
        index_repository(session, repo, get_settings())
        return repo.id
    finally:
        session.close()


def _create_unindexed_repo(env: dict) -> int:
    repo_dir = env["workspace_dir"] / "acme__unindexed"
    repo_dir.mkdir(parents=True, exist_ok=True)
    session = get_session_factory()()
    try:
        repo = Repository(
            url="https://github.com/acme/unindexed",
            owner="acme",
            name="unindexed",
            local_path=str(repo_dir),
            status="ready",
            index_status="not_indexed",
        )
        session.add(repo)
        session.commit()
        session.refresh(repo)
        return repo.id
    finally:
        session.close()


def test_full_planning_graph_success_and_serializable_state(agent_env: dict) -> None:
    repo_id = _create_indexed_repo(agent_env)
    fake_llm = FakeLLMProvider([_sample_issue_analysis(), _sample_plan()])

    session = get_session_factory()()
    try:
        execution = run_planning_task(
            db=session,
            session_factory=get_session_factory(),
            repository_id=repo_id,
            issue_description="Authentication API returns 500 on invalid credentials in verify_password.",
            settings=get_settings(),
            llm_provider=fake_llm,
        )
    finally:
        session.close()

    assert execution.status == "completed"
    assert execution.current_node == "planning_agent"
    assert fake_llm.calls == ["IssueAnalysis", "ImplementationPlan"]
    assert execution.issue_analysis is not None
    assert len(execution.acceptance_criteria) == 3
    assert execution.implementation_plan is not None
    assert execution.implementation_plan["files_to_modify"][0]["file_path"] == "auth.py"
    assert execution.errors == []
    assert execution.started_at is not None
    assert execution.completed_at is not None
    assert len(execution.retrieved_chunks) >= 1
    assert execution.retrieved_chunks[0]["file_path"] == "auth.py"

    # Confirm state artifacts are fully JSON-serializable.
    serialized = json.dumps(
        {
            "issue_analysis": execution.issue_analysis,
            "acceptance_criteria": execution.acceptance_criteria,
            "implementation_plan": execution.implementation_plan,
            "retrieved_chunks": execution.retrieved_chunks,
            "execution_metadata": execution.execution_metadata,
        }
    )
    assert "verify_password" in serialized


def test_graph_missing_repository_routes_to_end(agent_env: dict) -> None:
    fake_llm = FakeLLMProvider([])
    graph = build_planning_graph(
        session_factory=get_session_factory(),
        llm_provider=fake_llm,
        settings=get_settings(),
    )
    final = graph.invoke(
        {
            "execution_id": "exec-missing",
            "repository_id": 9999,
            "issue_description": "Fix bug",
            "errors": [],
            "execution_metadata": {},
        }
    )
    assert final["execution_status"] == "failed"
    assert final["current_node"] == "repository_analyzer"
    assert final["errors"][0]["code"] == "repository_not_found"
    assert fake_llm.calls == []


def test_graph_unindexed_repository_routes_to_end(agent_env: dict) -> None:
    repo_id = _create_unindexed_repo(agent_env)
    fake_llm = FakeLLMProvider([])
    graph = build_planning_graph(
        session_factory=get_session_factory(),
        llm_provider=fake_llm,
        settings=get_settings(),
    )
    final = graph.invoke(
        {
            "execution_id": "exec-unindexed",
            "repository_id": repo_id,
            "issue_description": "Fix bug",
            "errors": [],
            "execution_metadata": {},
        }
    )
    assert final["execution_status"] == "failed"
    assert final["errors"][0]["code"] == "repository_not_indexed"
    assert fake_llm.calls == []


def test_graph_empty_retrieval_routes_to_end(agent_env: dict) -> None:
    repo_id = _create_indexed_repo(agent_env)
    fake_llm = FakeLLMProvider([])

    def _empty_search(_session, repo, req, _settings):
        return SearchResponse(
            repository_id=repo.id,
            query=req.query,
            mode=req.mode,
            total_results=0,
            results=[],
        )

    graph = build_planning_graph(
        session_factory=get_session_factory(),
        llm_provider=fake_llm,
        settings=get_settings(),
        search_fn=_empty_search,
    )
    final = graph.invoke(
        {
            "execution_id": "exec-empty",
            "repository_id": repo_id,
            "issue_description": "Unrelated nonexistent symbol",
            "errors": [],
            "execution_metadata": {},
        }
    )
    assert final["execution_status"] == "failed"
    assert final["errors"][0]["code"] == "empty_retrieval"
    assert fake_llm.calls == []


def test_graph_unclear_issue_stops_before_planning(agent_env: dict) -> None:
    repo_id = _create_indexed_repo(agent_env)
    fake_llm = FakeLLMProvider([_sample_issue_analysis(needs_clarification=True)])

    graph = build_planning_graph(
        session_factory=get_session_factory(),
        llm_provider=fake_llm,
        settings=get_settings(),
    )
    final = graph.invoke(
        {
            "execution_id": "exec-unclear",
            "repository_id": repo_id,
            "issue_description": "verify_password is broken please fix everything",
            "errors": [],
            "execution_metadata": {},
        }
    )
    assert final["execution_status"] == "needs_clarification"
    assert final["current_node"] == "issue_understanding"
    assert final["errors"][0]["code"] == "unclear_issue"
    assert fake_llm.calls == ["IssueAnalysis"]


def test_graph_bounded_retry_on_invalid_llm_output(agent_env: dict) -> None:
    repo_id = _create_indexed_repo(agent_env)
    fake_llm = FakeLLMProvider(
        [
            LLMStructuredOutputError("bad json 1", provider="fake", code="invalid_structured_output"),
            _sample_issue_analysis(),
            LLMStructuredOutputError("bad json 2", provider="fake", code="invalid_structured_output"),
            LLMStructuredOutputError("bad json 3", provider="fake", code="invalid_structured_output"),
        ]
    )

    graph = build_planning_graph(
        session_factory=get_session_factory(),
        llm_provider=fake_llm,
        settings=get_settings(),
        max_schema_retries=1,
    )
    final = graph.invoke(
        {
            "execution_id": "exec-retry",
            "repository_id": repo_id,
            "issue_description": "Fix verify_password returning 500 error.",
            "errors": [],
            "execution_metadata": {},
        }
    )
    # issue_understanding retried once and succeeded; planning_agent retried once and failed safely.
    assert final["execution_status"] == "failed"
    assert final["current_node"] == "planning_agent"
    assert final["errors"][0]["code"] == "invalid_structured_output"
    assert fake_llm.calls == [
        "IssueAnalysis",
        "IssueAnalysis",
        "ImplementationPlan",
        "ImplementationPlan",
    ]


def test_graph_provider_unavailable_fails_without_retry(agent_env: dict) -> None:
    repo_id = _create_indexed_repo(agent_env)
    fake_llm = FakeLLMProvider(
        [LLMUnavailableError("Provider offline", provider="fake", code="service_unavailable")]
    )
    graph = build_planning_graph(
        session_factory=get_session_factory(),
        llm_provider=fake_llm,
        settings=get_settings(),
        max_schema_retries=2,
    )
    final = graph.invoke(
        {
            "execution_id": "exec-unavail",
            "repository_id": repo_id,
            "issue_description": "Fix verify_password error.",
            "errors": [],
            "execution_metadata": {},
        }
    )
    assert final["execution_status"] == "failed"
    assert final["errors"][0]["code"] == "service_unavailable"
    assert fake_llm.calls == ["IssueAnalysis"]


def test_tasks_api_submit_retrieve_and_validate(agent_env: dict, monkeypatch: pytest.MonkeyPatch) -> None:
    repo_id = _create_indexed_repo(agent_env)
    fake_llm = FakeLLMProvider([_sample_issue_analysis(), _sample_plan()])
    monkeypatch.setattr("app.services.task_service.get_llm_provider", lambda _settings: fake_llm)

    app = create_app()
    with TestClient(app) as client:
        # Missing repo returns 404.
        missing = client.post(
            "/api/tasks",
            json={"repository_id": 9999, "issue_description": "Fix auth bug returning 500."},
        )
        assert missing.status_code == 404

        # Invalid payload returns 422.
        bad = client.post("/api/tasks", json={"repository_id": repo_id, "issue_description": "hi"})
        assert bad.status_code == 422

        # Submit valid task.
        create_resp = client.post(
            "/api/tasks",
            json={
                "repository_id": repo_id,
                "issue_description": "Authentication API verify_password returns 500 on invalid credentials.",
            },
        )
        assert create_resp.status_code == 201
        created = create_resp.json()
        assert created["status"] == "completed"
        exec_id = created["execution_id"]

        # Retrieve persisted task execution.
        get_resp = client.get(f"/api/tasks/{exec_id}")
        assert get_resp.status_code == 200
        detail = get_resp.json()
        assert detail["execution_id"] == exec_id
        assert detail["repository_id"] == repo_id
        assert detail["status"] == "completed"
        assert detail["current_node"] == "planning_agent"
        assert detail["issue_analysis"] is not None
        assert len(detail["acceptance_criteria"]) == 3
        assert detail["implementation_plan"] is not None
        assert detail["errors"] == []

        # Missing execution ID returns 404.
        assert client.get("/api/tasks/does-not-exist").status_code == 404
