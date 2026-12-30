import json
import subprocess
from pathlib import Path
from typing import TypeVar

import pytest
from fastapi.testclient import TestClient
from pydantic import BaseModel

from app.config import get_settings
from app.database.models import Repository, TaskExecution
from app.database.session import get_session_factory, init_db, reset_engine
from app.main import create_app
from app.models.llm import LLMRequest, LLMResponse, ProviderHealthInfo, TokenUsage
from app.models.sandbox import ContainerSpec, DockerAvailability
from app.sandbox.docker_runner import (
    RawContainerResult,
    SubprocessDockerRunner,
    truncate_output,
)
from app.sandbox.policy import (
    SandboxPolicyError,
    build_container_spec,
    build_docker_run_argv,
    detect_test_framework,
    get_allowlisted_command,
)
from app.services import test_execution_service
from app.services.indexing_service import index_repository
from app.services.task_service import run_planning_task
from app.services.workspace_service import sha256_file

T = TypeVar("T", bound=BaseModel)


class FakeDockerRunner:
    """Deterministic mocked Docker runner verifying availability, specs, and cleanup."""

    def __init__(
        self,
        *,
        available: bool = True,
        image_present: bool = True,
        result: RawContainerResult | None = None,
    ) -> None:
        self.available = available
        self.image_present = image_present
        self.result = result or RawContainerResult(
            exit_code=0,
            stdout="1 passed in 0.05s\n",
            stderr="",
            duration_ms=55.0,
            container_id="devpilot-test-mock",
        )
        self.specs: list[ContainerSpec] = []
        self.cleaned_up: list[str] = []

    def check_availability(self) -> DockerAvailability:
        return DockerAvailability(
            enabled=True,
            available=self.available,
            version="27.4.0" if self.available else None,
            detail="ok" if self.available else "Docker daemon unavailable.",
        )

    def image_exists(self, _image: str) -> bool:
        return self.image_present

    def run(self, spec: ContainerSpec, max_output_bytes: int) -> RawContainerResult:
        self.specs.append(spec)
        self.cleanup(spec.container_name)
        return self.result

    def cleanup(self, container_name: str) -> None:
        self.cleaned_up.append(container_name)


class FakeWorkflowLLM:
    provider_name = "fake"
    model_name = "fake-v1"

    def __init__(self, responses: list[object]) -> None:
        self._responses = list(responses)

    def generate(self, request: LLMRequest) -> LLMResponse:
        raise NotImplementedError

    def generate_structured(self, request: LLMRequest, schema: type[T]) -> tuple[LLMResponse, T]:
        item = self._responses.pop(0)
        if callable(item):
            item = item(request)
        validated = schema.model_validate(item)
        return (
            LLMResponse(
                provider=self.provider_name,
                model=self.model_name,
                content=json.dumps(validated.model_dump()),
                parsed=validated.model_dump(),
                latency_ms=5.0,
                usage=TokenUsage(prompt_tokens=20, completion_tokens=10, total_tokens=30),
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


@pytest.fixture()
def sandbox_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_path = tmp_path / "test_sandbox.db"
    workspace_dir = tmp_path / "workspaces"
    index_dir = tmp_path / "indexes"
    workspace_dir.mkdir(parents=True, exist_ok=True)
    index_dir.mkdir(parents=True, exist_ok=True)

    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_path}")
    monkeypatch.setenv("WORKSPACE_DIR", str(workspace_dir))
    monkeypatch.setenv("INDEX_DIR", str(index_dir))
    monkeypatch.setenv("EMBEDDING_PROVIDER", "hashing")
    monkeypatch.setenv("GEMINI_API_KEY", "AIzaSySecretKeyShouldBeRedacted123456")
    get_settings.cache_clear()
    reset_engine()
    init_db()

    yield {"tmp_path": tmp_path, "workspace_dir": workspace_dir, "index_dir": index_dir}

    reset_engine()
    get_settings.cache_clear()


def _create_task_with_workspace(env: dict, files: dict[str, str]) -> tuple[str, Path]:
    repo_dir = env["workspace_dir"] / "acme__demo"
    repo_dir.mkdir(parents=True, exist_ok=True)
    ws_dir = env["workspace_dir"] / "_tasks" / "exec-1"
    ws_dir.mkdir(parents=True, exist_ok=True)
    for rel, content in files.items():
        (repo_dir / rel).write_text(content, encoding="utf-8")
        (ws_dir / rel).write_text(content, encoding="utf-8")

    session = get_session_factory()()
    try:
        repo = Repository(
            url="https://github.com/acme/demo",
            owner="acme",
            name="demo",
            local_path=str(repo_dir),
            status="ready",
        )
        session.add(repo)
        session.commit()
        session.refresh(repo)

        execution = TaskExecution(
            id="exec-1",
            repository_id=repo.id,
            issue_description="Test issue",
            status="completed",
            workspace_path=str(ws_dir),
            patch_status="applied",
        )
        session.add(execution)
        session.commit()
        return execution.id, ws_dir
    finally:
        session.close()


# --- Security Policy & Framework Detection Tests ---


def test_docker_run_argv_enforces_hardened_security(sandbox_env: dict) -> None:
    ws = sandbox_env["workspace_dir"] / "_tasks" / "sec-1"
    ws.mkdir(parents=True)
    settings = get_settings()
    detected = get_allowlisted_command("python_pytest", settings)
    spec = build_container_spec(
        container_name="devpilot-test-sec",
        workspace_host_path=ws,
        detected=detected,
        settings=settings,
    )
    argv = build_docker_run_argv(spec)

    assert "--rm" in argv
    assert "--user" in argv and "65534:65534" in argv
    assert "--network" in argv and "none" in argv
    assert "--cap-drop" in argv and "ALL" in argv
    assert "--security-opt" in argv and "no-new-privileges:true" in argv
    assert "--read-only" in argv
    assert "--memory" in argv and settings.docker_memory_limit in argv
    assert "--cpus" in argv and str(settings.docker_cpu_limit) in argv
    assert "--pids-limit" in argv and str(settings.docker_pids_limit) in argv
    assert f"{ws.resolve()}:/workspace:ro" in argv
    assert "/var/run/docker.sock" not in " ".join(argv)
    assert "AIzaSySecretKeyShouldBeRedacted123456" not in " ".join(argv)
    assert "--privileged" not in argv


def test_container_spec_rejects_outside_workspace(sandbox_env: dict) -> None:
    outside = sandbox_env["tmp_path"] / "not_a_task_ws"
    outside.mkdir()
    settings = get_settings()
    detected = get_allowlisted_command("python_pytest", settings)

    with pytest.raises(SandboxPolicyError, match="_tasks"):
        build_container_spec(
            container_name="devpilot-test-bad",
            workspace_host_path=outside,
            detected=detected,
            settings=settings,
        )


def test_framework_detection_and_command_allowlist(tmp_path: Path) -> None:
    settings = get_settings()

    # pytest via pytest.ini
    py_dir = tmp_path / "py"
    py_dir.mkdir()
    (py_dir / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    assert detect_test_framework(py_dir, settings).command_id == "python_pytest"

    # unittest via test_*.py
    ut_dir = tmp_path / "ut"
    ut_dir.mkdir()
    (ut_dir / "test_math.py").write_text("import unittest\n", encoding="utf-8")
    assert detect_test_framework(ut_dir, settings).command_id == "python_unittest"

    # npm test only when explicitly configured (default stub ignored)
    js_stub = tmp_path / "js_stub"
    js_stub.mkdir()
    (js_stub / "package.json").write_text(
        json.dumps({"scripts": {"test": 'echo "Error: no test specified" && exit 1'}}),
        encoding="utf-8",
    )
    assert detect_test_framework(js_stub, settings) is None

    js_real = tmp_path / "js_real"
    js_real.mkdir()
    (js_real / "package.json").write_text(
        json.dumps({"scripts": {"test": "node --test"}}),
        encoding="utf-8",
    )
    assert detect_test_framework(js_real, settings).command_id == "node_npm_test"

    # Go
    go_dir = tmp_path / "go"
    go_dir.mkdir()
    (go_dir / "go.mod").write_text("module example.com/app\n", encoding="utf-8")
    assert detect_test_framework(go_dir, settings).command_id == "go_test"

    # Maven & Gradle
    mvn_dir = tmp_path / "mvn"
    mvn_dir.mkdir()
    (mvn_dir / "pom.xml").write_text("<project/>", encoding="utf-8")
    assert detect_test_framework(mvn_dir, settings).command_id == "java_maven_test"

    grd_dir = tmp_path / "grd"
    grd_dir.mkdir()
    (grd_dir / "build.gradle").write_text("", encoding="utf-8")
    assert detect_test_framework(grd_dir, settings).command_id == "java_gradle_test"

    # Arbitrary command rejected
    with pytest.raises(SandboxPolicyError, match="Unsupported or disallowed"):
        get_allowlisted_command("rm -rf /", settings)


def test_output_truncation() -> None:
    text = "A" * 200
    truncated = truncate_output(text, 64)
    assert len(truncated.encode("utf-8")) <= 64
    assert "[truncated]" in truncated


# --- Test Execution Service & Subprocess Cleanup ---


def test_subprocess_runner_cleans_up_on_success_and_timeout(
    sandbox_env: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = sandbox_env["workspace_dir"] / "_tasks" / "sub-1"
    ws.mkdir(parents=True)
    settings = get_settings()
    spec = build_container_spec(
        container_name="devpilot-test-clean",
        workspace_host_path=ws,
        detected=get_allowlisted_command("python_pytest", settings),
        settings=settings,
    )

    calls: list[list[str]] = []

    def _fake_run(cmd, **_kwargs):
        calls.append(cmd)
        if cmd[:2] == ["docker", "run"]:
            raise subprocess.TimeoutExpired(cmd=cmd, timeout=5, output="partial out", stderr="partial err")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", _fake_run)
    runner = SubprocessDockerRunner(settings)
    raw = runner.run(spec, max_output_bytes=1024)

    assert raw.timed_out is True
    assert raw.exit_code is None
    assert "partial out" in raw.stdout
    assert any(c[:3] == ["docker", "rm", "-f"] and "devpilot-test-clean" in c for c in calls)


def test_test_execution_docker_unavailable_and_missing_image(sandbox_env: dict) -> None:
    exec_id, _ws = _create_task_with_workspace(sandbox_env, {"pytest.ini": "[pytest]\n"})
    session = get_session_factory()()
    try:
        execution = session.get(TaskExecution, exec_id)
        unavail = test_execution_service.run_tests_for_execution(
            session, execution, get_settings(), runner=FakeDockerRunner(available=False)
        )
        assert unavail.status == "environment_error"
        assert "unavailable" in (unavail.failure_summary or "").lower()

        no_img = test_execution_service.run_tests_for_execution(
            session, execution, get_settings(), runner=FakeDockerRunner(available=True, image_present=False)
        )
        assert no_img.status == "environment_error"
        assert "docker pull" in (no_img.failure_summary or "").lower()
    finally:
        session.close()


def test_test_execution_passed_failed_timeout_and_redaction(sandbox_env: dict) -> None:
    exec_id, _ws = _create_task_with_workspace(sandbox_env, {"pytest.ini": "[pytest]\n"})
    session = get_session_factory()()
    try:
        execution = session.get(TaskExecution, exec_id)

        passed_runner = FakeDockerRunner(
            result=RawContainerResult(
                exit_code=0,
                stdout="ok AIzaSySecretKeyShouldBeRedacted123456\n",
                stderr="",
                duration_ms=42.0,
                container_id="devpilot-test-ok",
            )
        )
        passed = test_execution_service.run_tests_for_execution(
            session, execution, get_settings(), runner=passed_runner
        )
        assert passed.status == "passed"
        assert passed.exit_code == 0
        assert "AIzaSySecretKeyShouldBeRedacted123456" not in passed.stdout
        assert len(passed_runner.cleaned_up) == 1

        failed = test_execution_service.run_tests_for_execution(
            session,
            execution,
            get_settings(),
            runner=FakeDockerRunner(
                result=RawContainerResult(exit_code=1, stdout="1 failed", stderr="AssertionError", duration_ms=50.0)
            ),
        )
        assert failed.status == "failed"
        assert failed.exit_code == 1

        timed_out = test_execution_service.run_tests_for_execution(
            session,
            execution,
            get_settings(),
            runner=FakeDockerRunner(
                result=RawContainerResult(exit_code=None, stdout="", stderr="", duration_ms=120000.0, timed_out=True)
            ),
        )
        assert timed_out.status == "timed_out"
        assert timed_out.exit_code is None
    finally:
        session.close()


# --- API Endpoints, Concurrent Rejection & Full 5-Node Graph ---


def test_test_runs_api_and_concurrent_rejection(sandbox_env: dict, monkeypatch: pytest.MonkeyPatch) -> None:
    exec_id, _ws = _create_task_with_workspace(sandbox_env, {"pytest.ini": "[pytest]\n"})
    fake_runner = FakeDockerRunner()
    monkeypatch.setattr(test_execution_service, "SubprocessDockerRunner", lambda _s: fake_runner)

    app = create_app()
    with TestClient(app) as client:
        # Execute tests.
        run_resp = client.post(f"/api/tasks/{exec_id}/test")
        assert run_resp.status_code == 200
        run_data = run_resp.json()
        assert run_data["status"] == "passed"
        assert run_data["framework"] == "pytest"
        run_id = run_data["test_run_id"]

        # List test runs.
        list_resp = client.get(f"/api/tasks/{exec_id}/test-runs")
        assert list_resp.status_code == 200
        assert len(list_resp.json()) == 1

        # Fetch single test run.
        detail_resp = client.get(f"/api/tasks/{exec_id}/test-runs/{run_id}")
        assert detail_resp.status_code == 200
        assert detail_resp.json()["test_run_id"] == run_id

        # Missing test run / missing task -> 404.
        assert client.get(f"/api/tasks/{exec_id}/test-runs/missing").status_code == 404
        assert client.post("/api/tasks/missing/test").status_code == 404

        # Disallowed command_id -> unsupported status (never runs container).
        bad_cmd = client.post(f"/api/tasks/{exec_id}/test", json={"command_id": "bash -c id"})
        assert bad_cmd.status_code == 200
        assert bad_cmd.json()["status"] == "unsupported"

        # Concurrent execution rejection -> 409 Conflict.
        test_execution_service._DOCKER_EXEC_LOCK.acquire()
        try:
            busy = client.post(f"/api/tasks/{exec_id}/test")
            assert busy.status_code == 409
        finally:
            test_execution_service._DOCKER_EXEC_LOCK.release()


def test_full_five_node_graph_preserves_original_repo(sandbox_env: dict) -> None:
    repo_dir = sandbox_env["workspace_dir"] / "acme__five"
    repo_dir.mkdir(parents=True)
    (repo_dir / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    (repo_dir / "auth.py").write_text("def verify(x):\n    return bool(x)\n", encoding="utf-8")
    orig_content = (repo_dir / "auth.py").read_text(encoding="utf-8")
    orig_hash = sha256_file(repo_dir / "auth.py")

    session = get_session_factory()()
    try:
        repo = Repository(
            url="https://github.com/acme/five",
            owner="acme",
            name="five",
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

        fake_llm = FakeWorkflowLLM(
            [
                {
                    "summary": "Fix verify",
                    "problem_statement": "verify needs string strip",
                    "expected_behavior": "Reject whitespace-only",
                    "explicit_requirements": [],
                    "implicit_requirements": [],
                    "ambiguities": [],
                    "missing_information": [],
                    "acceptance_criteria": ["Whitespace returns False"],
                    "needs_clarification": False,
                },
                {
                    "summary": "Strip input",
                    "steps": [
                        {
                            "step_number": 1,
                            "title": "Strip string",
                            "description": "Strip before bool check",
                            "files": ["auth.py"],
                            "rationale": "Reject whitespace",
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
                },
                {
                    "summary": "Updated verify to strip whitespace.",
                    "patches": [
                        {
                            "file_path": "auth.py",
                            "operation": "modify",
                            "expected_sha256": orig_hash,
                            "new_content": "def verify(x):\n    return bool(x.strip())\n",
                            "reason": "Reject whitespace-only input.",
                            "plan_step": 1,
                        }
                    ],
                    "incomplete_items": [],
                    "is_partial": False,
                },
            ]
        )

        fake_runner = FakeDockerRunner()
        execution = run_planning_task(
            db=session,
            session_factory=get_session_factory(),
            repository_id=repo.id,
            issue_description="verify accepts whitespace strings",
            settings=get_settings(),
            llm_provider=fake_llm,
            include_developer=True,
            include_test_runner=True,
            docker_runner=fake_runner,
        )
    finally:
        session.close()

    assert execution.status == "completed"
    assert execution.current_node == "test_runner"
    assert execution.patch_status == "applied"
    assert len(fake_runner.specs) == 1
    assert len(fake_runner.cleaned_up) == 1
    # Original repo remains untouched.
    assert (repo_dir / "auth.py").read_text(encoding="utf-8") == orig_content
