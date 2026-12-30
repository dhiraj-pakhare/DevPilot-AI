import json
import os
from pathlib import Path
from typing import TypeVar

import pytest
from fastapi.testclient import TestClient
from pydantic import BaseModel

from app.agents.graph import build_planning_graph
from app.config import get_settings
from app.database.models import FileChange as FileChangeRow
from app.database.models import Repository
from app.database.session import get_session_factory, init_db, reset_engine
from app.main import create_app
from app.models.developer import FilePatch
from app.models.llm import (
    LLMRequest,
    LLMResponse,
    LLMUnavailableError,
    ProviderHealthInfo,
    TokenUsage,
)
from app.services.indexing_service import index_repository
from app.services.task_service import run_planning_task
from app.services.workspace_service import (
    WorkspaceSecurityError,
    apply_patches_atomic,
    create_task_workspace,
    resolve_safe_task_path,
    sha256_file,
    validate_patch,
)

T = TypeVar("T", bound=BaseModel)


class FakeDeveloperLLM:
    provider_name = "fake"
    model_name = "fake-dev-v1"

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
                latency_ms=8.0,
                usage=TokenUsage(prompt_tokens=80, completion_tokens=40, total_tokens=120),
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


def _issue_analysis() -> dict:
    return {
        "summary": "Invalid credentials return 500.",
        "problem_statement": "verify_password does not handle empty password.",
        "expected_behavior": "Return False safely for empty password.",
        "explicit_requirements": ["Return False on empty input"],
        "implicit_requirements": [],
        "ambiguities": [],
        "missing_information": [],
        "acceptance_criteria": ["Empty password returns False"],
        "needs_clarification": False,
    }


def _impl_plan() -> dict:
    return {
        "summary": "Guard verify_password against empty input and add test.",
        "steps": [
            {
                "step_number": 1,
                "title": "Guard empty password",
                "description": "Return False if raw or hashed is empty.",
                "files": ["auth.py"],
                "rationale": "Avoid unhandled error.",
            }
        ],
        "files_to_modify": [
            {
                "file_path": "auth.py",
                "action": "modify",
                "reason": "Contains verify_password.",
                "related_symbols": ["verify_password"],
            }
        ],
        "risks": [],
        "dependencies": [],
        "test_strategy": "Unit test auth.py",
        "validation_steps": ["Check verify_password('', 'abc') returns False"],
    }


@pytest.fixture()
def dev_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_path = tmp_path / "test_dev.db"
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


def _setup_repo(env: dict) -> tuple[int, Path]:
    repo_dir = env["workspace_dir"] / "acme__auth"
    repo_dir.mkdir(parents=True, exist_ok=True)
    (repo_dir / "auth.py").write_text(
        "def verify_password(raw: str, hashed: str) -> bool:\n"
        "    return raw == hashed\n",
        encoding="utf-8",
    )
    (repo_dir / "legacy.py").write_text("# obsolete\n", encoding="utf-8")

    session = get_session_factory()()
    try:
        repo = Repository(
            url="https://github.com/acme/auth",
            owner="acme",
            name="auth",
            local_path=str(repo_dir),
            languages={"Python": 2},
            primary_language="Python",
            total_files=2,
            status="ready",
        )
        session.add(repo)
        session.commit()
        session.refresh(repo)
        index_repository(session, repo, get_settings())
        return repo.id, repo_dir
    finally:
        session.close()


# --- Path Security & Protection Tests ---


@pytest.mark.parametrize(
    "unsafe_path",
    [
        "",
        "/etc/passwd",
        "C:/Windows/win.ini",
        "../escape.py",
        "src/../../escape.py",
        "src\\file.py",
        "file\x00.py",
        ".git/config",
        ".env",
        ".env.local",
        ".env.production",
        "keys/private.pem",
        "cert.key",
        ".ssh/id_rsa",
        "credentials.json",
        "service-account-prod.json",
    ],
)
def test_resolve_safe_task_path_rejects_unsafe_and_protected(tmp_path: Path, unsafe_path: str) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    with pytest.raises(WorkspaceSecurityError):
        resolve_safe_task_path(ws, unsafe_path)


def test_resolve_safe_task_path_rejects_symlink_escape(tmp_path: Path) -> None:
    outside = tmp_path / "outside.txt"
    outside.write_text("SECRET", encoding="utf-8")
    ws = tmp_path / "ws"
    ws.mkdir()
    link = ws / "escape.txt"
    os.symlink(outside, link)

    with pytest.raises(WorkspaceSecurityError, match="Symlink"):
        resolve_safe_task_path(ws, "escape.txt")


# --- Patch Validation, Operations, Conflict, and Rollback ---


def test_create_modify_delete_and_unified_diff(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "mod.py").write_text("x = 1\n", encoding="utf-8")
    (ws / "del.py").write_text("y = 2\n", encoding="utf-8")

    patches = [
        FilePatch(
            file_path="new.py",
            operation="create",
            new_content="z = 3\n",
            reason="Add new module",
            plan_step=1,
        ),
        FilePatch(
            file_path="mod.py",
            operation="modify",
            expected_sha256=sha256_file(ws / "mod.py"),
            new_content="x = 42\n",
            reason="Update value",
            plan_step=2,
        ),
        FilePatch(
            file_path="del.py",
            operation="delete",
            expected_sha256=sha256_file(ws / "del.py"),
            reason="Remove obsolete file",
            plan_step=3,
        ),
    ]

    result = apply_patches_atomic(ws, patches)
    assert result.patch_status == "applied"
    assert result.rolled_back is False
    assert (ws / "new.py").read_text(encoding="utf-8") == "z = 3\n"
    assert (ws / "mod.py").read_text(encoding="utf-8") == "x = 42\n"
    assert not (ws / "del.py").exists()
    assert "+z = 3" in result.combined_diff
    assert "-x = 1" in result.combined_diff and "+x = 42" in result.combined_diff
    assert "-y = 2" in result.combined_diff


def test_invalid_patch_and_size_limit_rejected(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "a.py").write_text("a = 1\n", encoding="utf-8")

    missing_hash = validate_patch(
        ws,
        FilePatch(file_path="a.py", operation="modify", new_content="a = 2\n", reason="no hash"),
    )
    assert not missing_hash.valid

    oversized = validate_patch(
        ws,
        FilePatch(file_path="big.py", operation="create", new_content="x" * 2048, reason="too big"),
        max_file_bytes=1024,
    )
    assert not oversized.valid


def test_hash_conflict_rejects_stale_patch_without_overwrite(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    target = ws / "auth.py"
    target.write_text("original\n", encoding="utf-8")
    stale_hash = sha256_file(target)

    # Simulate external modification after agent read the file.
    target.write_text("newer content\n", encoding="utf-8")

    result = apply_patches_atomic(
        ws,
        [
            FilePatch(
                file_path="auth.py",
                operation="modify",
                expected_sha256=stale_hash,
                new_content="agent stale write\n",
                reason="stale edit",
            )
        ],
    )
    assert result.patch_status == "conflict"
    assert target.read_text(encoding="utf-8") == "newer content\n"


def test_partial_application_rollback_restores_all_files(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "first.py").write_text("before\n", encoding="utf-8")
    first_hash = sha256_file(ws / "first.py")

    patches = [
        FilePatch(
            file_path="first.py",
            operation="modify",
            expected_sha256=first_hash,
            new_content="after\n",
            reason="step 1",
        ),
        FilePatch(
            file_path="second.py",
            operation="create",
            new_content="created\n",
            reason="step 2 (fails)",
        ),
    ]

    result = apply_patches_atomic(ws, patches, fault_inject_after=1)
    assert result.patch_status == "rolled_back"
    assert result.rolled_back is True
    assert (ws / "first.py").read_text(encoding="utf-8") == "before\n"
    assert not (ws / "second.py").exists()
    assert result.changes[0].status == "rolled_back"


# --- Full 4-Node Graph, Original Repo Preservation, Persistence & API ---


def test_full_developer_graph_preserves_original_and_persists_changes(dev_env: dict) -> None:
    repo_id, original_repo_dir = _setup_repo(dev_env)
    original_auth = (original_repo_dir / "auth.py").read_text(encoding="utf-8")
    original_hash = sha256_file(original_repo_dir / "auth.py")

    def _dev_response(_request):
        return {
            "summary": "Added empty credential guard in auth.py and unit test.",
            "patches": [
                {
                    "file_path": "auth.py",
                    "operation": "modify",
                    "expected_sha256": original_hash,
                    "new_content": (
                        "def verify_password(raw: str, hashed: str) -> bool:\n"
                        "    if not raw or not hashed:\n"
                        "        return False\n"
                        "    return raw == hashed\n"
                    ),
                    "reason": "Prevent invalid empty credentials from causing errors.",
                    "plan_step": 1,
                },
                {
                    "file_path": "test_auth.py",
                    "operation": "create",
                    "expected_sha256": None,
                    "new_content": "from auth import verify_password\n\ndef test_empty():\n    assert verify_password('', 'x') is False\n",
                    "reason": "Add regression test for empty password.",
                    "plan_step": 1,
                },
            ],
            "incomplete_items": [],
            "is_partial": False,
        }

    fake_llm = FakeDeveloperLLM([_issue_analysis(), _impl_plan(), _dev_response])
    session = get_session_factory()()
    try:
        execution = run_planning_task(
            db=session,
            session_factory=get_session_factory(),
            repository_id=repo_id,
            issue_description="verify_password fails on empty credentials.",
            settings=get_settings(),
            llm_provider=fake_llm,
            include_developer=True,
        )
        exec_id = execution.id
    finally:
        session.close()

    assert execution.status == "completed"
    assert execution.current_node == "developer_agent"
    assert execution.patch_status == "applied"
    assert execution.workspace_path is not None
    assert fake_llm.calls == ["IssueAnalysis", "ImplementationPlan", "DeveloperResult"]

    # Original cloned repository must remain completely unchanged!
    assert (original_repo_dir / "auth.py").read_text(encoding="utf-8") == original_auth

    # Isolated task workspace has the new edits.
    task_ws = Path(execution.workspace_path)
    assert "if not raw or not hashed:" in (task_ws / "auth.py").read_text(encoding="utf-8")
    assert (task_ws / "test_auth.py").exists()

    # Verify API endpoints for changes, diff, and apply (conflict & unsafe path).
    app = create_app()
    with TestClient(app) as client:
        changes_resp = client.get(f"/api/tasks/{exec_id}/changes")
        assert changes_resp.status_code == 200
        cdata = changes_resp.json()
        assert cdata["patch_status"] == "applied"
        assert cdata["total_changes"] == 2

        diff_resp = client.get(f"/api/tasks/{exec_id}/diff")
        assert diff_resp.status_code == 200
        ddata = diff_resp.json()
        assert "+    if not raw or not hashed:" in ddata["unified_diff"]
        assert "auth.py" in ddata["files_changed"]

        # Applying an unsafe path must return 400.
        bad_apply = client.post(
            f"/api/tasks/{exec_id}/apply",
            json={
                "patches": [
                    {
                        "file_path": "../escape.py",
                        "operation": "create",
                        "new_content": "bad",
                        "reason": "test",
                    }
                ]
            },
        )
        assert bad_apply.status_code == 400

        # Applying a stale hash must return 409 conflict.
        conflict_apply = client.post(
            f"/api/tasks/{exec_id}/apply",
            json={
                "patches": [
                    {
                        "file_path": "auth.py",
                        "operation": "modify",
                        "expected_sha256": "0" * 64,
                        "new_content": "stale",
                        "reason": "test conflict",
                    }
                ]
            },
        )
        assert conflict_apply.status_code == 409


def test_developer_agent_provider_failure_and_partial_flag(dev_env: dict) -> None:
    repo_id, _orig = _setup_repo(dev_env)

    # Provider unavailable during developer node.
    failing_llm = FakeDeveloperLLM(
        [_issue_analysis(), _impl_plan(), LLMUnavailableError("offline", provider="fake")]
    )
    graph = build_planning_graph(
        session_factory=get_session_factory(),
        llm_provider=failing_llm,
        settings=get_settings(),
        include_developer=True,
    )
    final_fail = graph.invoke(
        {
            "execution_id": "exec-dev-fail",
            "repository_id": repo_id,
            "issue_description": "verify_password fails on empty credentials.",
            "errors": [],
            "execution_metadata": {},
        }
    )
    assert final_fail["execution_status"] == "failed"
    assert final_fail["patch_status"] == "failed"
    assert final_fail["current_node"] == "developer_agent"

    # Partial implementation is reported honestly.
    partial_llm = FakeDeveloperLLM(
        [
            _issue_analysis(),
            _impl_plan(),
            {
                "summary": "Could not locate integration test harness.",
                "patches": [],
                "incomplete_items": ["Add integration test"],
                "is_partial": True,
            },
        ]
    )
    graph2 = build_planning_graph(
        session_factory=get_session_factory(),
        llm_provider=partial_llm,
        settings=get_settings(),
        include_developer=True,
    )
    final_partial = graph2.invoke(
        {
            "execution_id": "exec-dev-partial",
            "repository_id": repo_id,
            "issue_description": "verify_password fails on empty credentials.",
            "errors": [],
            "execution_metadata": {},
        }
    )
    assert final_partial["execution_status"] == "partial"
    assert final_partial["patch_status"] == "partial"
