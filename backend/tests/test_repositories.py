import subprocess
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.database.session import init_db, reset_engine
from app.main import create_app
from app.services import repository_service
from app.services.repository_service import (
    CloneInProgressError,
    InvalidRepositoryURLError,
    RepositoryLimitError,
    detect_language,
    inspect_repository,
    parse_github_url,
    resolve_safe_workspace_path,
)


@pytest.fixture()
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Provide an isolated SQLite DB and workspace directory per test."""
    db_path = tmp_path / "test_devpilot.db"
    workspace_dir = tmp_path / "workspaces"
    workspace_dir.mkdir(parents=True, exist_ok=True)

    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_path}")
    monkeypatch.setenv("WORKSPACE_DIR", str(workspace_dir))
    get_settings.cache_clear()
    reset_engine()
    init_db()

    yield {"db_path": db_path, "workspace_dir": workspace_dir, "tmp_path": tmp_path}

    reset_engine()
    get_settings.cache_clear()


def _create_sample_repo(base_dir: Path) -> Path:
    """Create a temporary sample repository directory with code, docs, exclusions, and secrets."""
    repo = base_dir / "sample_repo"
    (repo / "src").mkdir(parents=True)
    (repo / "node_modules" / "pkg").mkdir(parents=True)
    (repo / ".venv" / "lib").mkdir(parents=True)
    (repo / "vendor").mkdir(parents=True)
    (repo / "dist").mkdir(parents=True)
    (repo / "build").mkdir(parents=True)
    (repo / ".git").mkdir(parents=True)

    (repo / "src" / "main.py").write_text("def hello():\n    return 'world'\n", encoding="utf-8")
    (repo / "src" / "helper.py").write_text("VALUE = 42\n", encoding="utf-8")
    (repo / "src" / "app.ts").write_text("export const x: number = 1;\n", encoding="utf-8")
    (repo / "Dockerfile").write_text("FROM python:3.12-slim\n", encoding="utf-8")
    (repo / "README.md").write_text("# Sample Repo\n", encoding="utf-8")

    # Sensitive & excluded files
    (repo / ".env").write_text("SECRET_KEY=should-not-be-indexed\n", encoding="utf-8")
    (repo / ".env.local").write_text("API_KEY=hidden\n", encoding="utf-8")
    (repo / "private.pem").write_text("FAKE KEY\n", encoding="utf-8")
    (repo / "node_modules" / "pkg" / "index.js").write_text("module.exports = {};\n", encoding="utf-8")
    (repo / ".venv" / "lib" / "site.py").write_text("pass\n", encoding="utf-8")
    (repo / "vendor" / "dep.go").write_text("package dep\n", encoding="utf-8")
    (repo / "dist" / "bundle.js").write_text("console.log(1)\n", encoding="utf-8")
    (repo / "build" / "out.js").write_text("console.log(2)\n", encoding="utf-8")
    (repo / ".git" / "config").write_text("[core]\n", encoding="utf-8")

    # Binary files (extension and NUL byte content)
    (repo / "image.png").write_bytes(b"\x89PNG\r\n\x1a\n\x00\x00")
    (repo / "unknown.dat").write_bytes(b"header\x00binarypayload")

    return repo


def _collect_tree_names(node: dict) -> list[str]:
    names: list[str] = []
    if node.get("name"):
        names.append(node["name"])
    for child in node.get("children", []):
        names.extend(_collect_tree_names(child))
    return names


# --- URL Validation Tests ---


def test_parse_valid_github_urls() -> None:
    parsed = parse_github_url("https://github.com/fastapi/fastapi")
    assert parsed.owner == "fastapi"
    assert parsed.name == "fastapi"
    assert parsed.canonical_url == "https://github.com/fastapi/fastapi"

    parsed_git = parse_github_url("https://github.com/tiangolo/sqlmodel.git/")
    assert parsed_git.owner == "tiangolo"
    assert parsed_git.name == "sqlmodel"
    assert parsed_git.canonical_url == "https://github.com/tiangolo/sqlmodel"


@pytest.mark.parametrize(
    "bad_url",
    [
        "",
        "   ",
        "not-a-url",
        "https://github.com/",
        "https://github.com/only-owner",
        "https://github.com/owner/repo/tree/main",
        "https://github.com/owner/repo?tab=readme",
        "https://github.com/owner/repo#section",
        "https://user:pass@github.com/owner/repo",
        "https://github.com:8443/owner/repo",
    ],
)
def test_parse_invalid_github_urls(bad_url: str) -> None:
    with pytest.raises(InvalidRepositoryURLError):
        parse_github_url(bad_url)


@pytest.mark.parametrize(
    "non_github_url",
    [
        "https://gitlab.com/owner/repo",
        "https://bitbucket.org/owner/repo",
        "https://evil-github.com/owner/repo",
        "https://github.com.evil.com/owner/repo",
        "http://github.com/owner/repo",
        "file:///etc/passwd",
        "git://github.com/owner/repo.git",
        "ssh://git@github.com/owner/repo.git",
    ],
)
def test_parse_non_github_and_non_https_urls(non_github_url: str) -> None:
    with pytest.raises(InvalidRepositoryURLError):
        parse_github_url(non_github_url)


@pytest.mark.parametrize(
    "traversal_url",
    [
        "https://github.com/../etc",
        "https://github.com/owner/..",
        "https://github.com/owner/repo%2e%2e",
        "https://github.com/%2e%2e/secret",
        "https://github.com/owner/foo\\bar",
        "https://github.com/owner/foo..bar",
    ],
)
def test_parse_url_rejects_path_traversal(traversal_url: str) -> None:
    with pytest.raises(InvalidRepositoryURLError):
        parse_github_url(traversal_url)


def test_resolve_safe_workspace_path_blocks_traversal(tmp_path: Path) -> None:
    safe = resolve_safe_workspace_path(tmp_path, "acme", "demo-app")
    assert safe.parent == tmp_path.resolve()
    assert safe.name == "acme__demo-app"

    with pytest.raises(InvalidRepositoryURLError):
        resolve_safe_workspace_path(tmp_path, "..", "escape")

    with pytest.raises(InvalidRepositoryURLError):
        resolve_safe_workspace_path(tmp_path, "acme", "foo/bar")


# --- Inspection, Language Detection, Exclusions, and Limits ---


def test_detect_language() -> None:
    assert detect_language(Path("main.py")) == "Python"
    assert detect_language(Path("index.tsx")) == "TypeScript"
    assert detect_language(Path("Dockerfile")) == "Dockerfile"
    assert detect_language(Path("Makefile")) == "Makefile"
    assert detect_language(Path("README.md")) == "Markdown"
    assert detect_language(Path("random.unknown")) is None


def test_inspect_repository_exclusions_and_languages(tmp_path: Path) -> None:
    repo = _create_sample_repo(tmp_path)
    result = inspect_repository(repo)

    assert result.total_files == 5
    assert result.primary_language == "Python"
    assert result.languages == {
        "Python": 2,
        "TypeScript": 1,
        "Dockerfile": 1,
        "Markdown": 1,
    }

    names = _collect_tree_names(result.directory_tree)
    for included in ("main.py", "helper.py", "app.ts", "Dockerfile", "README.md"):
        assert included in names
    for excluded in (
        ".git",
        "node_modules",
        ".venv",
        "vendor",
        "dist",
        "build",
        ".env",
        ".env.local",
        "private.pem",
        "image.png",
        "unknown.dat",
    ):
        assert excluded not in names

    assert result.skipped_files_summary["excluded_dir"] == 6
    assert result.skipped_files_summary["sensitive_file"] == 3
    assert result.skipped_files_summary["binary_file"] == 2


def test_inspect_repository_file_size_limit(tmp_path: Path) -> None:
    repo = tmp_path / "size_limit_repo"
    repo.mkdir()
    (repo / "small.py").write_text("x = 1\n", encoding="utf-8")
    (repo / "huge.py").write_text("a" * (1025 * 1024), encoding="utf-8")

    result = inspect_repository(repo, max_repo_size_mb=50, max_file_size_kb=1024)
    assert result.total_files == 1
    assert result.skipped_files_summary["file_too_large"] == 1


def test_inspect_repository_tracked_file_limit(tmp_path: Path) -> None:
    repo = tmp_path / "many_files_repo"
    repo.mkdir()
    for i in range(6):
        (repo / f"file_{i}.py").write_text(f"v = {i}\n", encoding="utf-8")

    with pytest.raises(RepositoryLimitError, match="maximum tracked file limit"):
        inspect_repository(repo, max_tracked_files=5)


def test_inspect_repository_total_size_limit(tmp_path: Path) -> None:
    repo = tmp_path / "large_repo"
    repo.mkdir()
    (repo / "big.txt").write_bytes(b"a" * (2 * 1024 * 1024))

    with pytest.raises(RepositoryLimitError, match="exceeds limit of 1 MB"):
        inspect_repository(repo, max_repo_size_mb=1)


# --- API Endpoints & Persistence Tests ---


def _mock_git_clone_factory(sample_repo: Path):
    """Return a fake subprocess.run that copies sample_repo on git clone."""

    def _fake_run(cmd, **_kwargs):
        if "clone" in cmd:
            target = Path(cmd[-1])
            target.mkdir(parents=True, exist_ok=True)
            for item in sample_repo.iterdir():
                dest = target / item.name
                if item.is_dir():
                    import shutil

                    shutil.copytree(item, dest)
                else:
                    dest.write_bytes(item.read_bytes())
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        if "rev-parse" in cmd and "--abbrev-ref" in cmd:
            return subprocess.CompletedProcess(cmd, 0, stdout="main\n", stderr="")
        if "rev-parse" in cmd and "HEAD" in cmd:
            return subprocess.CompletedProcess(cmd, 0, stdout="abc123def456\n", stderr="")
        return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="unexpected command")

    return _fake_run


def test_connect_list_get_and_persistence_across_restart(
    isolated_env: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    sample_repo = _create_sample_repo(isolated_env["tmp_path"])
    monkeypatch.setattr(subprocess, "run", _mock_git_clone_factory(sample_repo))

    app = create_app()
    with TestClient(app) as client:
        resp = client.post(
            "/api/repositories/connect",
            json={"url": "https://github.com/acme/sample-repo.git"},
        )
        assert resp.status_code == 201
        created = resp.json()
        assert created["url"] == "https://github.com/acme/sample-repo"
        assert created["owner"] == "acme"
        assert created["name"] == "sample-repo"
        assert created["default_branch"] == "main"
        assert created["commit_sha"] == "abc123def456"
        assert created["primary_language"] == "Python"
        assert created["total_files"] == 5
        assert created["status"] == "ready"
        assert "directory_tree" in created
        repo_id = created["id"]

        # Duplicate repository must be rejected with 409.
        dup_resp = client.post(
            "/api/repositories/connect",
            json={"url": "https://github.com/acme/sample-repo"},
        )
        assert dup_resp.status_code == 409

    # Simulate backend restart: dispose engine, recreate app, verify persistence.
    reset_engine()
    restarted_app = create_app()
    with TestClient(restarted_app) as client:
        list_resp = client.get("/api/repositories")
        assert list_resp.status_code == 200
        repos = list_resp.json()
        assert len(repos) == 1
        assert repos[0]["id"] == repo_id
        assert repos[0]["owner"] == "acme"

        detail_resp = client.get(f"/api/repositories/{repo_id}")
        assert detail_resp.status_code == 200
        detail = detail_resp.json()
        assert detail["id"] == repo_id
        assert detail["languages"]["Python"] == 2
        assert detail["directory_tree"]["type"] == "directory"

        missing_resp = client.get("/api/repositories/9999")
        assert missing_resp.status_code == 404


def test_connect_rejects_invalid_and_non_github_urls(isolated_env: dict) -> None:
    app = create_app()
    with TestClient(app) as client:
        r1 = client.post("/api/repositories/connect", json={"url": "https://gitlab.com/a/b"})
        assert r1.status_code == 400

        r2 = client.post("/api/repositories/connect", json={"url": "https://github.com/../etc"})
        assert r2.status_code == 400

        r3 = client.post("/api/repositories/connect", json={"url": "not-a-url"})
        assert r3.status_code == 400


def test_connect_handles_clone_failure_and_cleans_up(
    isolated_env: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _failing_clone(cmd, **_kwargs):
        if "clone" in cmd:
            target = Path(cmd[-1])
            target.mkdir(parents=True, exist_ok=True)
            (target / "partial.txt").write_text("partial", encoding="utf-8")
            return subprocess.CompletedProcess(
                cmd, 128, stdout="", stderr="fatal: repository not found"
            )
        return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="unexpected")

    monkeypatch.setattr(subprocess, "run", _failing_clone)

    app = create_app()
    with TestClient(app) as client:
        resp = client.post(
            "/api/repositories/connect",
            json={"url": "https://github.com/acme/does-not-exist"},
        )
        assert resp.status_code == 502
        assert "repository not found" in resp.json()["detail"].lower()

        # No record should have been persisted, and partial clone dir must be cleaned up.
        assert client.get("/api/repositories").json() == []
        leftover = list(isolated_env["workspace_dir"].iterdir())
        assert leftover == []


def test_single_clone_lock_rejects_concurrent_clone(
    isolated_env: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    acquired = repository_service._CLONE_LOCK.acquire(blocking=False)
    assert acquired is True
    try:
        mock_run = MagicMock()
        monkeypatch.setattr(subprocess, "run", mock_run)

        app = create_app()
        with TestClient(app) as client:
            resp = client.post(
                "/api/repositories/connect",
                json={"url": "https://github.com/acme/concurrent-repo"},
            )
            assert resp.status_code == 409
            assert "already in progress" in resp.json()["detail"].lower()
            mock_run.assert_not_called()
    finally:
        repository_service._CLONE_LOCK.release()
