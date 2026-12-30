from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.database.models import FileChange, Repository, TaskExecution, TestRun
from app.database.session import get_session_factory, init_db, reset_engine
from app.main import create_app
from app.services import github_pr_service
from app.services.approval_service import ApprovalBlockedError, assert_valid_approval
from app.services.github_pr_service import (
    GitBranchConflictError,
    GitHubAuthError,
    GitHubPRError,
    create_branch_commit_and_pr,
)

APPROVAL_TOKEN = "test-human-approval-token-123"
GH_TOKEN = "ghp_TESTTOKEN1234567890abcdef"


class FakeGitClient:
    def __init__(
        self,
        *,
        remote_url: str | None = None,
        branch_exists: bool = False,
        push_error: Exception | None = None,
    ) -> None:
        self.remote_url = remote_url
        self._branch_exists = branch_exists
        self._push_error = push_error
        self.created_branches: list[tuple[str, str]] = []
        self.commits: list[tuple[list[str], str]] = []
        self.pushes: list[str] = []

    def get_remote_url(self, _repo_path: Path) -> str:
        return self.remote_url or "https://github.com/acme/exec-pr-happy"

    def branch_exists(self, _repo_path: Path, _branch_name: str) -> bool:
        return self._branch_exists

    def create_branch(self, _repo_path: Path, branch_name: str, base_branch: str) -> None:
        self.created_branches.append((branch_name, base_branch))

    def stage_and_commit(self, _repo_path: Path, files: list[str], message: str) -> str:
        self.commits.append((files, message))
        return "deadbeef1234567890abcdef"

    def push_branch(self, _repo_path: Path, branch_name: str, token: str) -> None:
        if self._push_error is not None:
            raise self._push_error
        self.pushes.append(branch_name)


class FakeGitHubClient:
    def __init__(self, error: Exception | None = None) -> None:
        self._error = error
        self.calls: list[dict] = []

    def create_pull_request(
        self,
        *,
        owner: str,
        repo: str,
        title: str,
        body: str,
        head: str,
        base: str,
        draft: bool,
        token: str,
    ) -> tuple[int, str]:
        if self._error is not None:
            raise self._error
        self.calls.append(
            {
                "owner": owner,
                "repo": repo,
                "title": title,
                "body": body,
                "head": head,
                "base": base,
                "draft": draft,
            }
        )
        return 42, f"https://github.com/{owner}/{repo}/pull/42"


@pytest.fixture()
def pr_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_path = tmp_path / "test_pr.db"
    workspace_dir = tmp_path / "workspaces"
    workspace_dir.mkdir(parents=True, exist_ok=True)

    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_path}")
    monkeypatch.setenv("WORKSPACE_DIR", str(workspace_dir))
    monkeypatch.setenv("APPROVAL_API_TOKEN", APPROVAL_TOKEN)
    monkeypatch.setenv("GITHUB_TOKEN", GH_TOKEN)
    get_settings.cache_clear()
    reset_engine()
    init_db()

    yield {"tmp_path": tmp_path, "workspace_dir": workspace_dir, "db_path": db_path}

    reset_engine()
    get_settings.cache_clear()


def _seed_execution(
    env: dict,
    *,
    exec_id: str = "exec-1234-5678",
    status: str = "completed",
    test_status: str = "passed",
    review_verdict: str = "approved",
    findings: list[dict] | None = None,
) -> tuple[str, Path]:
    repo_dir = env["workspace_dir"] / "acme__demo"
    repo_dir.mkdir(parents=True, exist_ok=True)
    (repo_dir / "auth.py").write_text("def verify(x):\n    return bool(x)\n", encoding="utf-8")

    session = get_session_factory()()
    try:
        repo = Repository(
            url=f"https://github.com/acme/{exec_id}",
            owner="acme",
            name=exec_id,
            local_path=str(repo_dir),
            default_branch="main",
            status="ready",
        )
        session.add(repo)
        session.commit()
        session.refresh(repo)

        execution = TaskExecution(
            id=exec_id,
            repository_id=repo.id,
            issue_description="Fix verify returning True on whitespace.",
            status=status,
            test_status=test_status,
            review_verdict=review_verdict,
            review_data={"summary": "Looks clean.", "findings": findings or []},
            change_summary="Guard verify against whitespace.",
            implementation_plan={"summary": "Strip whitespace", "steps": []},
        )
        session.add(execution)
        session.flush()
        session.add(
            FileChange(
                execution_id=exec_id,
                file_path="auth.py",
                operation="modify",
                reason="Strip whitespace",
                new_content="def verify(x):\n    return bool(x.strip())\n",
                unified_diff="-    return bool(x)\n+    return bool(x.strip())\n",
                status="applied",
            )
        )
        session.add(
            TestRun(
                id=f"tr-{exec_id}",
                execution_id=exec_id,
                framework="pytest",
                command_id="python_pytest",
                status=test_status,
                exit_code=0 if test_status == "passed" else 1,
                stdout="1 passed" if test_status == "passed" else "1 failed",
                stderr="",
                duration_ms=25.0,
            )
        )
        session.commit()
        return exec_id, repo_dir
    finally:
        session.close()


# --- Approval Gate Tests ---


def test_approval_requires_auth_and_blocks_failed_or_critical(pr_env: dict) -> None:
    exec_ok, _ = _seed_execution(pr_env, exec_id="exec-auth-ok")
    app = create_app()

    with TestClient(app) as client:
        # Missing token -> 401
        r_unauth = client.post(
            f"/api/tasks/{exec_ok}/approval",
            json={"decision": "approved", "decided_by": "alice"},
        )
        assert r_unauth.status_code == 401

        # Wrong token -> 401
        r_bad = client.post(
            f"/api/tasks/{exec_ok}/approval",
            headers={"X-Approval-Token": "wrong"},
            json={"decision": "approved", "decided_by": "alice"},
        )
        assert r_bad.status_code == 401

    # Failed tests block approval.
    exec_fail, _ = _seed_execution(pr_env, exec_id="exec-fail-test", status="failed", test_status="failed")
    with TestClient(app) as client:
        r = client.post(
            f"/api/tasks/{exec_fail}/approval",
            headers={"X-Approval-Token": APPROVAL_TOKEN},
            json={"decision": "approved", "decided_by": "alice"},
        )
        assert r.status_code == 409

    # Critical finding blocks approval.
    exec_crit, _ = _seed_execution(
        pr_env,
        exec_id="exec-crit-finding",
        findings=[{"severity": "critical", "title": "SQLi"}],
    )
    with TestClient(app) as client:
        r = client.post(
            f"/api/tasks/{exec_crit}/approval",
            headers={"X-Approval-Token": APPROVAL_TOKEN},
            json={"decision": "approved", "decided_by": "alice"},
        )
        assert r.status_code == 409


def test_approval_invalidated_when_diff_changes(pr_env: dict) -> None:
    exec_id, _ = _seed_execution(pr_env, exec_id="exec-invalidate")
    app = create_app()
    with TestClient(app) as client:
        summary = client.get(f"/api/tasks/{exec_id}/approval").json()
        assert summary["can_approve"] is True
        orig_sha = summary["diff_sha256"]

        approved = client.post(
            f"/api/tasks/{exec_id}/approval",
            headers={"X-Approval-Token": APPROVAL_TOKEN},
            json={
                "decision": "approved",
                "decided_by": "alice",
                "expected_diff_sha256": orig_sha,
            },
        )
        assert approved.status_code == 200
        assert approved.json()["approval_status"] == "approved"

    # Mutate FileChange diff after approval.
    session = get_session_factory()()
    try:
        fc = session.query(FileChange).filter_by(execution_id=exec_id).one()
        fc.unified_diff = "+sneaky line\n"
        session.commit()

        execution = session.get(TaskExecution, exec_id)
        with pytest.raises(ApprovalBlockedError, match="invalidated"):
            assert_valid_approval(session, execution)
        assert execution.approval_status == "invalidated"
    finally:
        session.close()


def test_reject_endpoint_stops_pr_creation(pr_env: dict) -> None:
    exec_id, _ = _seed_execution(pr_env, exec_id="exec-reject")
    app = create_app()
    with TestClient(app) as client:
        rej = client.post(
            f"/api/tasks/{exec_id}/reject",
            headers={"X-Approval-Token": APPROVAL_TOKEN},
            json={"decided_by": "bob", "comment": "Need different approach"},
        )
        assert rej.status_code == 200
        assert rej.json()["approval_status"] == "rejected"

        pr_attempt = client.post(
            f"/api/tasks/{exec_id}/pull-request",
            headers={"X-Approval-Token": APPROVAL_TOKEN},
        )
        assert pr_attempt.status_code == 409


# --- Branch, Commit, Push & PR Creation Tests ---


def test_full_pr_creation_idempotency_and_restart_persistence(pr_env: dict) -> None:
    exec_id, repo_dir = _seed_execution(pr_env, exec_id="exec-pr-happy")
    git_client = FakeGitClient()
    gh_client = FakeGitHubClient()

    app = create_app()
    with TestClient(app) as client:
        r = client.post(
            f"/api/tasks/{exec_id}/approval",
            headers={"X-Approval-Token": APPROVAL_TOKEN},
            json={"decision": "approved", "decided_by": "alice"},
        )
        assert r.status_code == 200

    session = get_session_factory()()
    try:
        execution = session.get(TaskExecution, exec_id)
        pr1 = create_branch_commit_and_pr(
            session, execution, get_settings(), git_client=git_client, github_client=gh_client
        )
        assert pr1.status == "created"
        assert pr1.pr_number == 42
        assert pr1.is_draft is True
        assert pr1.branch_name.startswith("devpilot/fix-")
        assert pr1.commit_sha == "deadbeef1234567890abcdef"
        assert len(git_client.created_branches) == 1
        assert len(git_client.commits) == 1
        assert git_client.commits[0][0] == ["auth.py"]
        assert len(git_client.pushes) == 1
        assert len(gh_client.calls) == 1
        assert GH_TOKEN not in gh_client.calls[0]["body"]
        assert "passed" in gh_client.calls[0]["body"]

        # Calling again is idempotent — does NOT create a second PR or push again.
        pr2 = create_branch_commit_and_pr(
            session, execution, get_settings(), git_client=git_client, github_client=gh_client
        )
        assert pr2.id == pr1.id
        assert len(gh_client.calls) == 1
    finally:
        session.close()

    # Simulate backend restart and verify PR persisted.
    reset_engine()
    with TestClient(create_app()) as client:
        pr_get = client.get(f"/api/tasks/{exec_id}/pull-request")
        assert pr_get.status_code == 200
        assert pr_get.json()["pr_number"] == 42
        assert GH_TOKEN not in pr_get.text

        all_prs = client.get("/api/pull-requests").json()
        assert len(all_prs) == 1
        assert client.get("/api/tasks/missing/pull-request").status_code == 404


def test_pr_branch_conflict_push_failure_and_auth_error(
    pr_env: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    exec_id, _ = _seed_execution(pr_env, exec_id="exec-pr-errors")
    with TestClient(create_app()) as client:
        client.post(
            f"/api/tasks/{exec_id}/approval",
            headers={"X-Approval-Token": APPROVAL_TOKEN},
            json={"decision": "approved", "decided_by": "alice"},
        )

    session = get_session_factory()()
    try:
        execution = session.get(TaskExecution, exec_id)

        # Missing GITHUB_TOKEN -> GitHubAuthError
        monkeypatch.setenv("GITHUB_TOKEN", "")
        get_settings.cache_clear()
        with pytest.raises(GitHubAuthError):
            create_branch_commit_and_pr(
                session, execution, get_settings(), git_client=FakeGitClient(), github_client=FakeGitHubClient()
            )

        # Restore token, test branch conflict
        monkeypatch.setenv("GITHUB_TOKEN", GH_TOKEN)
        get_settings.cache_clear()
        with pytest.raises(GitBranchConflictError):
            create_branch_commit_and_pr(
                session,
                execution,
                get_settings(),
                git_client=FakeGitClient(remote_url="https://github.com/acme/exec-pr-errors", branch_exists=True),
                github_client=FakeGitHubClient(),
            )

        # Push failure redacts token
        with pytest.raises(GitHubPRError) as exc_info:
            create_branch_commit_and_pr(
                session,
                execution,
                get_settings(),
                git_client=FakeGitClient(
                    remote_url="https://github.com/acme/exec-pr-errors",
                    push_error=GitHubPRError(f"push failed with {GH_TOKEN}"),
                ),
                github_client=FakeGitHubClient(),
            )
        assert GH_TOKEN not in str(exc_info.value)

        # Remote URL mismatch rejected
        with pytest.raises(GitHubPRError, match="does not match"):
            create_branch_commit_and_pr(
                session,
                execution,
                get_settings(),
                git_client=FakeGitClient(remote_url="https://github.com/evil/other"),
                github_client=FakeGitHubClient(),
            )
    finally:
        session.close()
