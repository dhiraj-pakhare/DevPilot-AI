import json
from pathlib import Path
from typing import TypeVar

import pytest
from fastapi.testclient import TestClient
from pydantic import BaseModel

from app.config import get_settings
from app.database.models import Repository
from app.database.session import get_session_factory, init_db, reset_engine
from app.main import create_app
from app.models.llm import (
    LLMRequest,
    LLMResponse,
    ProviderHealthInfo,
    TokenUsage,
)
from app.models.sandbox import ContainerSpec, DockerAvailability
from app.sandbox.docker_runner import RawContainerResult
from app.services.indexing_service import index_repository
from app.services.task_service import run_planning_task
from app.services.workspace_service import sha256_file

T = TypeVar("T", bound=BaseModel)


class SequenceDockerRunner:
    """Returns a scripted sequence of test outcomes."""

    def __init__(self, outcomes: list[RawContainerResult], *, available: bool = True) -> None:
        self._outcomes = list(outcomes)
        self._available = available
        self.run_count = 0

    def check_availability(self) -> DockerAvailability:
        return DockerAvailability(
            enabled=True,
            available=self._available,
            version="27.4.0" if self._available else None,
            detail="ok" if self._available else "Docker daemon unavailable",
        )

    def image_exists(self, _image: str) -> bool:
        return True

    def run(self, spec: ContainerSpec, max_output_bytes: int) -> RawContainerResult:
        self.run_count += 1
        return self._outcomes.pop(0) if self._outcomes else RawContainerResult(
            exit_code=1, stdout="fail", stderr="still failing", duration_ms=10.0
        )

    def cleanup(self, _container_name: str) -> None:
        pass


class ScriptedLLM:
    provider_name = "fake"
    model_name = "fake-debug-v1"

    def __init__(self, responses: list[object]) -> None:
        self._responses = list(responses)
        self.calls: list[str] = []

    def generate(self, request: LLMRequest) -> LLMResponse:
        raise NotImplementedError

    def generate_structured(self, request: LLMRequest, schema: type[T]) -> tuple[LLMResponse, T]:
        self.calls.append(schema.__name__)
        item = self._responses.pop(0)
        if callable(item):
            item = item(request)
        if isinstance(item, Exception):
            raise item
        validated = schema.model_validate(item)
        return (
            LLMResponse(
                provider=self.provider_name,
                model=self.model_name,
                content=json.dumps(validated.model_dump()),
                parsed=validated.model_dump(),
                latency_ms=4.0,
                usage=TokenUsage(prompt_tokens=30, completion_tokens=20, total_tokens=50),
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


def _issue_analysis() -> dict:
    return {
        "summary": "verify accepts invalid whitespace",
        "problem_statement": "whitespace returns True",
        "expected_behavior": "whitespace returns False",
        "explicit_requirements": [],
        "implicit_requirements": [],
        "ambiguities": [],
        "missing_information": [],
        "acceptance_criteria": ["whitespace returns False"],
        "needs_clarification": False,
    }


def _impl_plan() -> dict:
    return {
        "summary": "Fix verify()",
        "steps": [
            {
                "step_number": 1,
                "title": "Strip string",
                "description": "Reject whitespace-only values",
                "files": ["auth.py"],
                "rationale": "Bug fix",
            }
        ],
        "files_to_modify": [
            {
                "file_path": "auth.py",
                "action": "modify",
                "reason": "Contains verify",
                "related_symbols": ["verify"],
            }
        ],
        "risks": [],
        "dependencies": [],
        "test_strategy": "pytest",
        "validation_steps": ["Run pytest"],
    }


def _make_dev_patch(ws_file_path: Path, new_content: str, summary: str = "Updated auth.py"):
    def _build(_req):
        return {
            "summary": summary,
            "patches": [
                {
                    "file_path": "auth.py",
                    "operation": "modify",
                    "expected_sha256": sha256_file(ws_file_path),
                    "new_content": new_content,
                    "reason": summary,
                    "plan_step": 1,
                }
            ],
            "incomplete_items": [],
            "is_partial": False,
        }

    return _build


def _diagnosis(category: str = "assertion_failure", is_env: bool = False) -> dict:
    return {
        "failure_category": category,
        "is_environment_failure": is_env,
        "root_cause": f"Diagnosed {category} in auth.py:verify",
        "why_previous_failed": "Did not strip whitespace before truth check.",
        "affected_files": ["auth.py"],
        "affected_symbols": ["verify"],
        "evidence_refs": ["AssertionError: expected False"],
        "corrective_plan": "Strip whitespace and guard None values.",
        "confidence": 0.9,
    }


def _review(verdict: str = "approved", findings: list[dict] | None = None) -> dict:
    return {
        "verdict": verdict,
        "summary": f"Review completed with verdict={verdict}.",
        "findings": findings or [],
        "test_evidence": "Inspected latest TestRun output.",
        "confidence": 0.95,
    }


@pytest.fixture()
def dr_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_path = tmp_path / "test_dr.db"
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


def _setup_repo(env: dict, name: str = "repo") -> tuple[int, Path]:
    repo_dir = env["workspace_dir"] / f"acme__{name}"
    repo_dir.mkdir(parents=True, exist_ok=True)
    (repo_dir / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    (repo_dir / "auth.py").write_text("def verify(x):\n    return bool(x)\n", encoding="utf-8")

    session = get_session_factory()()
    try:
        repo = Repository(
            url=f"https://github.com/acme/{name}",
            owner="acme",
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
        return repo.id, repo_dir
    finally:
        session.close()


def _dynamic_ws_patch(new_content: str):
    """Build patch reading the current hash from the latest task workspace."""

    def _build(req: LLMRequest):
        prompt = req.messages[0].content
        marker = "--- File: auth.py (sha256: "
        idx = prompt.index(marker) + len(marker)
        current_sha = prompt[idx : idx + 64]
        return {
            "summary": f"Apply patch: {new_content.strip().splitlines()[-1]}",
            "patches": [
                {
                    "file_path": "auth.py",
                    "operation": "modify",
                    "expected_sha256": current_sha,
                    "new_content": new_content,
                    "reason": "Fix verify",
                    "plan_step": 1,
                }
            ],
            "incomplete_items": [],
            "is_partial": False,
        }

    return _build


# --- Core Phase 8 Scenarios ---


def test_first_run_pass_approved_and_api_report(dr_env: dict) -> None:
    repo_id, _repo_dir = _setup_repo(dr_env, "pass1")
    llm = ScriptedLLM(
        [
            _issue_analysis(),
            _impl_plan(),
            _dynamic_ws_patch("def verify(x):\n    return bool(x.strip())\n"),
            _review("approved"),
        ]
    )
    runner = SequenceDockerRunner([RawContainerResult(exit_code=0, stdout="1 passed", stderr="", duration_ms=10.0)])

    session = get_session_factory()()
    try:
        execution = run_planning_task(
            db=session,
            session_factory=get_session_factory(),
            repository_id=repo_id,
            issue_description="verify accepts whitespace",
            settings=get_settings(),
            llm_provider=llm,
            include_developer=True,
            include_test_runner=True,
            include_debug_review=True,
            docker_runner=runner,
        )
        exec_id = execution.id
        ws_auth = Path(execution.workspace_path) / "auth.py"
        before_review = ws_auth.read_text(encoding="utf-8")
    finally:
        session.close()

    assert execution.status == "completed"
    assert execution.debug_attempt == 0
    assert execution.review_verdict == "approved"
    assert runner.run_count == 1
    assert llm.calls == ["IssueAnalysis", "ImplementationPlan", "DeveloperResult", "CodeReviewResult"]
    # Reviewer is read-only.
    assert ws_auth.read_text(encoding="utf-8") == before_review

    app = create_app()
    with TestClient(app) as client:
        dh = client.get(f"/api/tasks/{exec_id}/debug-history").json()
        assert dh["debug_attempt"] == 0
        assert dh["attempts"] == []

        rev = client.get(f"/api/tasks/{exec_id}/review").json()
        assert rev["verdict"] == "approved"

        rep = client.get(f"/api/tasks/{exec_id}/report").json()
        assert rep["status"] == "completed"
        assert rep["test_status"] == "passed"
        assert rep["total_test_runs"] == 1
        assert rep["blocking_findings_count"] == 0
        assert client.get("/api/tasks/missing/report").status_code == 404


def test_fail_then_debug_then_pass(dr_env: dict) -> None:
    repo_id, _repo_dir = _setup_repo(dr_env, "retry_ok")
    llm = ScriptedLLM(
        [
            _issue_analysis(),
            _impl_plan(),
            _dynamic_ws_patch("def verify(x):\n    return bool(x)\n"),  # attempt 1: still buggy
            _diagnosis("assertion_failure"),
            _dynamic_ws_patch("def verify(x):\n    return bool(x and x.strip())\n"),  # attempt 2: fixed
            _review("approved"),
        ]
    )
    runner = SequenceDockerRunner(
        [
            RawContainerResult(exit_code=1, stdout="", stderr="AssertionError #1", duration_ms=12.0),
            RawContainerResult(exit_code=0, stdout="1 passed", stderr="", duration_ms=11.0),
        ]
    )

    session = get_session_factory()()
    try:
        execution = run_planning_task(
            db=session,
            session_factory=get_session_factory(),
            repository_id=repo_id,
            issue_description="verify accepts whitespace",
            settings=get_settings(),
            llm_provider=llm,
            include_developer=True,
            include_test_runner=True,
            include_debug_review=True,
            docker_runner=runner,
        )
        exec_id = execution.id
    finally:
        session.close()

    assert execution.status == "completed"
    assert execution.debug_attempt == 1
    assert execution.test_status == "passed"
    assert execution.review_verdict == "approved"
    assert runner.run_count == 2

    app = create_app()
    with TestClient(app) as client:
        dh = client.get(f"/api/tasks/{exec_id}/debug-history").json()
        assert len(dh["attempts"]) == 1
        assert dh["attempts"][0]["failure_category"] == "assertion_failure"
        assert dh["attempts"][0]["decision"] == "retry"


def test_retry_exhaustion_ends_failed(dr_env: dict) -> None:
    repo_id, _repo_dir = _setup_repo(dr_env, "exhaust")
    llm = ScriptedLLM(
        [
            _issue_analysis(),
            _impl_plan(),
            _dynamic_ws_patch("def verify(x):\n    return bool(x) #1\n"),
            _diagnosis("assertion_failure"),
            _dynamic_ws_patch("def verify(x):\n    return bool(x) #2\n"),
            _diagnosis("assertion_failure"),
            _dynamic_ws_patch("def verify(x):\n    return bool(x) #3\n"),
            _diagnosis("assertion_failure"),
            _review("approved"),
        ]
    )
    runner = SequenceDockerRunner(
        [
            RawContainerResult(exit_code=1, stdout="", stderr="err 1", duration_ms=5.0),
            RawContainerResult(exit_code=1, stdout="", stderr="err 2", duration_ms=5.0),
            RawContainerResult(exit_code=1, stdout="", stderr="err 3", duration_ms=5.0),
        ]
    )

    session = get_session_factory()()
    try:
        execution = run_planning_task(
            db=session,
            session_factory=get_session_factory(),
            repository_id=repo_id,
            issue_description="verify accepts whitespace",
            settings=get_settings(),
            llm_provider=llm,
            include_developer=True,
            include_test_runner=True,
            include_debug_review=True,
            docker_runner=runner,
        )
    finally:
        session.close()

    # Must NEVER report completed when tests are still failing!
    assert execution.status == "failed"
    assert execution.test_status == "failed"
    assert execution.debug_attempt == 3
    assert runner.run_count == 3


def test_repeated_identical_failure_halts_retries(dr_env: dict) -> None:
    repo_id, _repo_dir = _setup_repo(dr_env, "repeat_fail")
    llm = ScriptedLLM(
        [
            _issue_analysis(),
            _impl_plan(),
            _dynamic_ws_patch("def verify(x):\n    return bool(x) #a\n"),
            _diagnosis("assertion_failure"),
            _dynamic_ws_patch("def verify(x):\n    return bool(x) #b\n"),
            _review("changes_requested"),
        ]
    )
    same_fail = RawContainerResult(exit_code=1, stdout="", stderr="IDENTICAL ERROR", duration_ms=5.0)
    runner = SequenceDockerRunner([same_fail, same_fail])

    session = get_session_factory()()
    try:
        execution = run_planning_task(
            db=session,
            session_factory=get_session_factory(),
            repository_id=repo_id,
            issue_description="verify accepts whitespace",
            settings=get_settings(),
            llm_provider=llm,
            include_developer=True,
            include_test_runner=True,
            include_debug_review=True,
            docker_runner=runner,
        )
    finally:
        session.close()

    assert execution.status == "failed"
    assert execution.repeated_failure_count == 1
    assert runner.run_count == 2


def test_environment_failure_does_not_retry(dr_env: dict) -> None:
    repo_id, _repo_dir = _setup_repo(dr_env, "env_fail")
    llm = ScriptedLLM(
        [
            _issue_analysis(),
            _impl_plan(),
            _dynamic_ws_patch("def verify(x):\n    return bool(x.strip())\n"),
            _review("incomplete"),
        ]
    )
    runner = SequenceDockerRunner([], available=False)

    session = get_session_factory()()
    try:
        execution = run_planning_task(
            db=session,
            session_factory=get_session_factory(),
            repository_id=repo_id,
            issue_description="verify accepts whitespace",
            settings=get_settings(),
            llm_provider=llm,
            include_developer=True,
            include_test_runner=True,
            include_debug_review=True,
            docker_runner=runner,
        )
    finally:
        session.close()

    assert execution.test_status == "environment_error"
    assert execution.debug_attempt == 0
    assert execution.status == "incomplete"
    assert runner.run_count == 0


def test_critical_finding_overrides_approval_to_blocked(dr_env: dict) -> None:
    repo_id, _repo_dir = _setup_repo(dr_env, "crit")
    llm = ScriptedLLM(
        [
            _issue_analysis(),
            _impl_plan(),
            _dynamic_ws_patch("def verify(x):\n    return bool(x.strip())\n"),
            _review(
                "approved",
                findings=[
                    {
                        "severity": "critical",
                        "file_path": "auth.py",
                        "line_number": 1,
                        "title": "Hardcoded secret",
                        "explanation": "Secret token committed in code.",
                        "suggested_correction": "Move secret to environment variable.",
                    }
                ],
            ),
        ]
    )
    runner = SequenceDockerRunner([RawContainerResult(exit_code=0, stdout="1 passed", stderr="", duration_ms=5.0)])

    session = get_session_factory()()
    try:
        execution = run_planning_task(
            db=session,
            session_factory=get_session_factory(),
            repository_id=repo_id,
            issue_description="verify accepts whitespace",
            settings=get_settings(),
            llm_provider=llm,
            include_developer=True,
            include_test_runner=True,
            include_debug_review=True,
            docker_runner=runner,
        )
    finally:
        session.close()

    assert execution.review_verdict == "rejected"
    assert execution.status == "blocked"
