import logging
import os
import subprocess
from pathlib import Path
from typing import Protocol

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings
from app.database.models import DebugAttempt, FileChange, PullRequest, Repository, TaskExecution, TestRun
from app.models.llm import redact_secrets
from app.services.approval_service import ApprovalBlockedError, assert_valid_approval
from app.services.repository_service import parse_github_url
from app.services.workspace_service import is_protected_relative_path, resolve_safe_task_path

logger = logging.getLogger(__name__)


class GitHubPRError(Exception):
    """Base error for Git branch/commit/push or GitHub PR creation failures."""


class GitBranchConflictError(GitHubPRError):
    """Raised when the target feature branch already exists."""


class GitHubAuthError(GitHubPRError):
    """Raised when GitHub credentials are missing or rejected."""


class GitClientProtocol(Protocol):
    def get_remote_url(self, repo_path: Path) -> str: ...
    def branch_exists(self, repo_path: Path, branch_name: str) -> bool: ...
    def create_branch(self, repo_path: Path, branch_name: str, base_branch: str) -> None: ...
    def stage_and_commit(self, repo_path: Path, files: list[str], message: str) -> str: ...
    def push_branch(self, repo_path: Path, branch_name: str, token: str) -> None: ...


class GitHubClientProtocol(Protocol):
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
    ) -> tuple[int, str]: ...


def _safe_git_env() -> dict[str, str]:
    return {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin"),
        "HOME": os.environ.get("HOME", "/tmp"),
        "GIT_TERMINAL_PROMPT": "0",
        "LC_ALL": "C",
    }


class SubprocessGitClient:
    """Controlled local Git client (shell=False, never force-pushes, redacts secrets)."""

    def _run(self, repo_path: Path, args: list[str], secrets: list[str] | None = None) -> str:
        res = subprocess.run(
            ["git", "-C", str(repo_path), *args],
            capture_output=True,
            text=True,
            timeout=30,
            shell=False,
            env=_safe_git_env(),
        )
        if res.returncode != 0:
            err = redact_secrets((res.stderr or res.stdout or "").strip(), secrets)
            raise GitHubPRError(f"Git command failed ({args[0]}): {err}")
        return (res.stdout or "").strip()

    def get_remote_url(self, repo_path: Path) -> str:
        return self._run(repo_path, ["remote", "get-url", "origin"])

    def branch_exists(self, repo_path: Path, branch_name: str) -> bool:
        res = subprocess.run(
            ["git", "-C", str(repo_path), "show-ref", "--verify", f"refs/heads/{branch_name}"],
            capture_output=True,
            text=True,
            timeout=10,
            shell=False,
            env=_safe_git_env(),
        )
        return res.returncode == 0

    def create_branch(self, repo_path: Path, branch_name: str, base_branch: str) -> None:
        self._run(repo_path, ["checkout", "-b", branch_name, base_branch])

    def stage_and_commit(self, repo_path: Path, files: list[str], message: str) -> str:
        self._run(repo_path, ["add", "--", *files])
        self._run(repo_path, ["commit", "-m", message])
        return self._run(repo_path, ["rev-parse", "HEAD"])

    def push_branch(self, repo_path: Path, branch_name: str, token: str) -> None:
        # Never force-push; pass token via transient HTTP header config (not saved to git config).
        auth_header = f"http.https://github.com/.extraheader=AUTHORIZATION: bearer {token}"
        self._run(
            repo_path,
            ["-c", auth_header, "push", "-u", "origin", branch_name],
            secrets=[token],
        )


class HttpxGitHubClient:
    """GitHub REST API client using httpx (trust_env=True for external HTTPS)."""

    def __init__(self, base_url: str = "https://api.github.com", timeout_seconds: float = 20.0) -> None:
        self._base_url = base_url.rstrip("/")
        self._timeout = timeout_seconds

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
        url = f"{self._base_url}/repos/{owner}/{repo}/pulls"
        headers = {
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        payload = {
            "title": title,
            "body": body,
            "head": head,
            "base": base,
            "draft": draft,
        }
        try:
            with httpx.Client(timeout=self._timeout) as client:
                resp = client.post(url, json=payload, headers=headers)
        except httpx.HTTPError as exc:
            raise GitHubPRError(
                redact_secrets(f"GitHub API network error: {exc}", [token])
            ) from exc

        if resp.status_code in {401, 403}:
            raise GitHubAuthError(
                redact_secrets(
                    f"GitHub authentication or permission error ({resp.status_code}). "
                    "Verify GITHUB_TOKEN scopes (Metadata read, Contents rw, Pull requests rw).",
                    [token],
                )
            )
        if resp.status_code == 404:
            raise GitHubPRError(f"GitHub repository '{owner}/{repo}' not found or inaccessible.")
        if resp.status_code == 422:
            raise GitHubPRError(
                redact_secrets(f"GitHub rejected PR creation (422): {resp.text[:300]}", [token])
            )
        if resp.status_code == 429:
            raise GitHubPRError("GitHub API rate limit exceeded (429). Please retry later.")
        if resp.status_code >= 300:
            raise GitHubPRError(
                redact_secrets(f"GitHub API error ({resp.status_code}): {resp.text[:300]}", [token])
            )

        data = resp.json()
        return int(data["number"]), str(data["html_url"])


def build_pr_description(
    execution: TaskExecution,
    changes: list[FileChange],
    test_runs: list[TestRun],
    debug_attempts: list[DebugAttempt],
) -> str:
    """Build a structured PR body grounded solely in persisted execution evidence."""
    issue_summary = (execution.issue_analysis or {}).get("summary") or execution.issue_description
    root_cause = (
        debug_attempts[-1].root_cause
        if debug_attempts
        else (execution.issue_analysis or {}).get("problem_statement") or "See issue description."
    )
    latest_test = test_runs[0] if test_runs else None
    test_line = (
        f"- Status: **{latest_test.status}** (`{latest_test.framework}`, exit code `{latest_test.exit_code}`, "
        f"{latest_test.duration_ms:.1f} ms)"
        if latest_test
        else "- No test runs recorded."
    )
    files_md = "\n".join(f"- `{c.file_path}` ({c.operation})" for c in changes) or "- (none)"
    review_summary = (execution.review_data or {}).get("summary") or "No review summary recorded."

    return (
        "## Problem Summary\n"
        f"{issue_summary}\n\n"
        "## Root Cause\n"
        f"{root_cause}\n\n"
        "## Implementation Summary\n"
        f"{execution.change_summary or 'Approved workspace changes.'}\n\n"
        "## Files Changed\n"
        f"{files_md}\n\n"
        "## Test Results\n"
        f"{test_line}\n\n"
        "## Debugging Attempts\n"
        f"- Total attempts: {len(debug_attempts)}\n\n"
        "## Code Review Summary\n"
        f"- Verdict: **{execution.review_verdict}**\n"
        f"- {review_summary}\n\n"
        "## Known Limitations\n"
        "- Generated as a **draft** pull request by DevPilot AI; human verification is required before merging.\n"
    )


def create_branch_commit_and_pr(
    db: Session,
    execution: TaskExecution,
    settings: Settings,
    *,
    git_client: GitClientProtocol | None = None,
    github_client: GitHubClientProtocol | None = None,
) -> PullRequest:
    """Create feature branch, commit approved changes, push, and open draft PR idempotently."""
    # 1. Idempotency check: never create duplicate PRs for the same execution.
    existing_pr = db.execute(
        select(PullRequest).where(PullRequest.execution_id == execution.id)
    ).scalar_one_or_none()
    if existing_pr is not None and existing_pr.status == "created" and existing_pr.pr_url:
        return existing_pr

    # 2. Enforce explicit, non-stale human approval.
    approval = assert_valid_approval(db, execution)

    # 3. Validate GitHub credentials and repository metadata.
    token = (settings.github_token or "").strip()
    if not token:
        raise GitHubAuthError("GITHUB_TOKEN is not configured. Set it in .env to push and open PRs.")

    repo = db.get(Repository, execution.repository_id)
    if repo is None:
        raise GitHubPRError(f"Repository with id {execution.repository_id} not found.")

    parsed_repo = parse_github_url(repo.url)
    repo_path = Path(repo.local_path).resolve()
    base_branch = repo.default_branch or "main"
    short_id = execution.id.replace("-", "")[:8]
    branch_name = f"devpilot/fix-{short_id}"
    idempotency_key = f"{execution.id}:{approval.diff_sha256[:16]}"

    git = git_client or SubprocessGitClient()
    gh = github_client or HttpxGitHubClient(
        base_url=settings.github_api_base_url,
        timeout_seconds=settings.github_timeout_seconds,
    )

    # Validate origin remote matches the connected GitHub repository URL.
    remote_url = git.get_remote_url(repo_path)
    parsed_remote = parse_github_url(remote_url)
    if parsed_remote.canonical_url != parsed_repo.canonical_url:
        raise GitHubPRError(
            f"Git remote URL '{parsed_remote.canonical_url}' does not match connected repository "
            f"'{parsed_repo.canonical_url}'."
        )

    changes = list(
        db.execute(
            select(FileChange)
            .where(FileChange.execution_id == execution.id)
            .order_by(FileChange.id.asc())
        ).scalars().all()
    )
    if not changes:
        raise GitHubPRError("No approved file changes exist to commit.")

    # Never stage protected files.
    for ch in changes:
        if is_protected_relative_path(ch.file_path):
            raise GitHubPRError(f"Refusing to commit protected file: '{ch.file_path}'.")

    pr_row = existing_pr or PullRequest(
        execution_id=execution.id,
        repository_id=repo.id,
        idempotency_key=idempotency_key,
        branch_name=branch_name,
        base_branch=base_branch,
        is_draft=settings.github_pr_draft,
        status="pending",
    )
    if existing_pr is None:
        db.add(pr_row)
    else:
        pr_row.error_message = None
        if pr_row.status == "failed":
            # Resume cleanly from the last confirmed step.
            if pr_row.commit_sha:
                pr_row.status = "committed"
            else:
                pr_row.status = "pending"
    db.commit()
    db.refresh(pr_row)

    try:
        # 4. Create unique feature branch (reject branch conflicts).
        if pr_row.status == "pending":
            if git.branch_exists(repo_path, branch_name):
                raise GitBranchConflictError(f"Branch '{branch_name}' already exists in repository.")
            git.create_branch(repo_path, branch_name, base_branch)
            pr_row.status = "branch_created"
            db.commit()

        # 5. Copy ONLY approved changes from task workspace into repo working tree & commit.
        if pr_row.status == "branch_created":
            approved_files: list[str] = []
            for ch in changes:
                target = resolve_safe_task_path(repo_path, ch.file_path)
                if ch.operation == "delete":
                    if target.exists():
                        target.unlink()
                else:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    if ch.new_content is not None:
                        target.write_text(ch.new_content, encoding="utf-8")
                approved_files.append(ch.file_path)

            summary = (execution.change_summary or "Apply approved fix").splitlines()[0][:72]
            commit_msg = f"fix: {summary} (DevPilot {short_id})"
            commit_sha = git.stage_and_commit(repo_path, approved_files, commit_msg)
            pr_row.commit_sha = commit_sha
            pr_row.status = "committed"
            db.commit()

        # 6. Push branch (never force-push).
        if pr_row.status == "committed":
            git.push_branch(repo_path, branch_name, token)
            pr_row.status = "pushed"
            db.commit()

        # 7. Create GitHub Pull Request (draft by default).
        if pr_row.status == "pushed":
            test_runs = list(
                db.execute(
                    select(TestRun)
                    .where(TestRun.execution_id == execution.id)
                    .order_by(TestRun.created_at.desc())
                ).scalars().all()
            )
            debug_attempts = list(
                db.execute(
                    select(DebugAttempt)
                    .where(DebugAttempt.execution_id == execution.id)
                    .order_by(DebugAttempt.attempt_number.asc())
                ).scalars().all()
            )
            title = f"[DevPilot] {(execution.issue_analysis or {}).get('summary') or execution.issue_description}"[:120]
            body = build_pr_description(execution, changes, test_runs, debug_attempts)
            pr_number, pr_url = gh.create_pull_request(
                owner=parsed_repo.owner,
                repo=parsed_repo.name,
                title=title,
                body=body,
                head=branch_name,
                base=base_branch,
                draft=settings.github_pr_draft,
                token=token,
            )
            pr_row.pr_number = pr_number
            pr_row.pr_url = pr_url
            pr_row.status = "created"
            pr_row.error_message = None
            db.commit()
            db.refresh(pr_row)

        return pr_row
    except (ApprovalBlockedError, GitBranchConflictError, GitHubAuthError, GitHubPRError) as exc:
        safe_msg = redact_secrets(str(exc), [token])
        pr_row.status = "failed"
        pr_row.error_message = safe_msg
        db.commit()
        raise type(exc)(safe_msg) from exc
    except Exception as exc:
        safe_msg = redact_secrets(str(exc), [token])
        pr_row.status = "failed"
        pr_row.error_message = safe_msg
        db.commit()
        raise GitHubPRError(safe_msg) from exc
