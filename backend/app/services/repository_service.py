import logging
import os
import re
import shutil
import subprocess
import threading
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

from app.config import Settings

logger = logging.getLogger(__name__)

# Strict single-clone lock to respect 8 GB RAM / single-agent constraints.
_CLONE_LOCK = threading.Lock()

# Strict GitHub owner / repo name patterns (no traversal, spaces, or shell metacharacters).
_SAFE_NAME_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9._-]{0,98}[A-Za-z0-9])?$")

EXCLUDED_DIRS: frozenset[str] = frozenset(
    {
        ".git",
        "node_modules",
        ".venv",
        "venv",
        "env",
        "vendor",
        "dist",
        "build",
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        ".next",
        "out",
        "coverage",
        ".idea",
        ".vscode",
        "target",
    }
)

SENSITIVE_FILENAMES: frozenset[str] = frozenset(
    {
        ".env",
        ".env.local",
        ".env.development",
        ".env.production",
        ".env.test",
        ".env.staging",
        ".netrc",
        ".npmrc",
        ".pypirc",
        "id_rsa",
        "id_ed25519",
        "id_ecdsa",
        "id_dsa",
        "credentials.json",
    }
)

SENSITIVE_EXTENSIONS: frozenset[str] = frozenset(
    {
        ".pem",
        ".key",
        ".p12",
        ".pfx",
        ".jks",
        ".keystore",
        ".secret",
    }
)

BINARY_EXTENSIONS: frozenset[str] = frozenset(
    {
        ".png",
        ".jpg",
        ".jpeg",
        ".gif",
        ".webp",
        ".ico",
        ".bmp",
        ".tiff",
        ".svgz",
        ".pdf",
        ".zip",
        ".tar",
        ".gz",
        ".tgz",
        ".bz2",
        ".xz",
        ".7z",
        ".rar",
        ".exe",
        ".dll",
        ".so",
        ".dylib",
        ".a",
        ".o",
        ".obj",
        ".class",
        ".jar",
        ".war",
        ".pyc",
        ".pyo",
        ".pyd",
        ".wasm",
        ".woff",
        ".woff2",
        ".ttf",
        ".otf",
        ".eot",
        ".mp3",
        ".mp4",
        ".mov",
        ".avi",
        ".mkv",
        ".wav",
        ".flac",
        ".sqlite",
        ".sqlite3",
        ".db",
        ".faiss",
        ".pkl",
        ".pickle",
        ".npy",
        ".npz",
        ".pt",
        ".pth",
        ".onnx",
        ".gguf",
        ".safetensors",
        ".bin",
    }
)

EXTENSION_LANGUAGE_MAP: dict[str, str] = {
    ".py": "Python",
    ".pyi": "Python",
    ".js": "JavaScript",
    ".mjs": "JavaScript",
    ".cjs": "JavaScript",
    ".jsx": "JavaScript",
    ".ts": "TypeScript",
    ".mts": "TypeScript",
    ".cts": "TypeScript",
    ".tsx": "TypeScript",
    ".go": "Go",
    ".rs": "Rust",
    ".java": "Java",
    ".kt": "Kotlin",
    ".kts": "Kotlin",
    ".c": "C",
    ".h": "C",
    ".cpp": "C++",
    ".cc": "C++",
    ".cxx": "C++",
    ".hpp": "C++",
    ".cs": "C#",
    ".rb": "Ruby",
    ".php": "PHP",
    ".swift": "Swift",
    ".scala": "Scala",
    ".r": "R",
    ".sql": "SQL",
    ".sh": "Shell",
    ".bash": "Shell",
    ".zsh": "Shell",
    ".html": "HTML",
    ".htm": "HTML",
    ".css": "CSS",
    ".scss": "SCSS",
    ".json": "JSON",
    ".yaml": "YAML",
    ".yml": "YAML",
    ".toml": "TOML",
    ".xml": "XML",
    ".md": "Markdown",
    ".rst": "reStructuredText",
    ".ini": "INI",
    ".cfg": "INI",
    ".tf": "Terraform",
    ".dockerfile": "Dockerfile",
}

FILENAME_LANGUAGE_MAP: dict[str, str] = {
    "dockerfile": "Dockerfile",
    "makefile": "Makefile",
    "cmakelists.txt": "CMake",
    "jenkinsfile": "Groovy",
}

NON_CODE_LANGUAGES: frozenset[str] = frozenset(
    {"Markdown", "reStructuredText", "JSON", "YAML", "TOML", "XML", "INI"}
)


class RepositoryError(Exception):
    """Base exception for repository connection and inspection errors."""


class InvalidRepositoryURLError(RepositoryError):
    """Raised when a repository URL fails validation."""


class DuplicateRepositoryError(RepositoryError):
    """Raised when a repository URL is already connected."""


class CloneInProgressError(RepositoryError):
    """Raised when another clone operation is already running."""


class RepositoryCloneError(RepositoryError):
    """Raised when git clone fails or times out."""


class RepositoryLimitError(RepositoryError):
    """Raised when repository size or file-count limits are exceeded."""


class UnsafePathError(RepositoryError):
    """Raised when a path escapes the allowed workspace root."""


@dataclass(frozen=True)
class ParsedGitHubRepo:
    owner: str
    name: str
    canonical_url: str


@dataclass(frozen=True)
class RepositoryInspection:
    total_files: int
    total_size_bytes: int
    skipped_files_count: int
    skipped_files_summary: dict[str, int]
    languages: dict[str, int]
    primary_language: str | None
    directory_tree: dict[str, Any]


def _validate_safe_segment(segment: str, label: str) -> None:
    if not segment or segment in {".", ".."} or ".." in segment:
        raise InvalidRepositoryURLError(f"Invalid GitHub {label}: path traversal or empty segment.")
    if not _SAFE_NAME_RE.fullmatch(segment):
        raise InvalidRepositoryURLError(
            f"Invalid GitHub {label} '{segment}'. Only letters, numbers, '.', '_' and '-' are allowed."
        )


def parse_github_url(raw_url: str) -> ParsedGitHubRepo:
    """Validate and normalize a public GitHub HTTPS repository URL."""
    url = raw_url.strip()
    if not url:
        raise InvalidRepositoryURLError("Repository URL must not be empty.")

    # Reject encoded traversal sequences early.
    decoded = unquote(url)
    if "\\" in decoded or ".." in decoded.split("github.com")[-1].split("/"):
        raise InvalidRepositoryURLError("Repository URL contains unsafe path characters.")

    parsed = urlparse(url)
    if parsed.scheme != "https":
        raise InvalidRepositoryURLError("Only HTTPS GitHub repository URLs are supported.")

    if parsed.username or parsed.password:
        raise InvalidRepositoryURLError("Repository URL must not contain embedded credentials.")

    if parsed.hostname is None or parsed.hostname.lower() != "github.com":
        raise InvalidRepositoryURLError("Only github.com repository URLs are supported.")

    if parsed.port is not None:
        raise InvalidRepositoryURLError("Custom ports are not allowed in GitHub repository URLs.")

    if parsed.query or parsed.fragment:
        raise InvalidRepositoryURLError("Repository URL must not contain query parameters or fragments.")

    path = parsed.path.strip("/")
    parts = [p for p in path.split("/") if p]
    if len(parts) != 2:
        raise InvalidRepositoryURLError(
            "Repository URL must follow the format https://github.com/<owner>/<repository>."
        )

    owner, repo = parts[0], parts[1]
    if repo.endswith(".git"):
        repo = repo[:-4]

    _validate_safe_segment(owner, "owner")
    _validate_safe_segment(repo, "repository name")

    canonical_url = f"https://github.com/{owner}/{repo}"
    return ParsedGitHubRepo(owner=owner, name=repo, canonical_url=canonical_url)


def resolve_safe_workspace_path(workspace_dir: str | Path, owner: str, name: str) -> Path:
    """Resolve destination path safely inside the configured workspace directory."""
    _validate_safe_segment(owner, "owner")
    _validate_safe_segment(name, "repository name")

    workspace_root = Path(workspace_dir).resolve()
    workspace_root.mkdir(parents=True, exist_ok=True)

    candidate = (workspace_root / f"{owner}__{name}").resolve()
    try:
        candidate.relative_to(workspace_root)
    except ValueError as exc:
        raise UnsafePathError("Resolved repository path escapes the workspace directory.") from exc

    if candidate == workspace_root:
        raise UnsafePathError("Resolved repository path cannot be the workspace root.")

    return candidate


def _is_sensitive_file(filename: str) -> bool:
    lower = filename.lower()
    if lower in SENSITIVE_FILENAMES:
        return True
    if lower.startswith(".env.") and lower not in {".env.example", ".env.sample", ".env.template"}:
        return True
    if lower.startswith("service-account") and lower.endswith(".json"):
        return True
    ext = Path(lower).suffix
    return ext in SENSITIVE_EXTENSIONS


def _is_binary_file(file_path: Path) -> bool:
    ext = file_path.suffix.lower()
    if ext in BINARY_EXTENSIONS:
        return True
    try:
        with file_path.open("rb") as f:
            chunk = f.read(4096)
        return b"\x00" in chunk
    except OSError:
        return True


def detect_language(file_path: Path) -> str | None:
    """Detect programming or markup language from filename/extension."""
    name_lower = file_path.name.lower()
    if name_lower in FILENAME_LANGUAGE_MAP:
        return FILENAME_LANGUAGE_MAP[name_lower]
    return EXTENSION_LANGUAGE_MAP.get(file_path.suffix.lower())


def _select_primary_language(languages: dict[str, int]) -> str | None:
    if not languages:
        return None
    for lang in languages:
        if lang not in NON_CODE_LANGUAGES:
            return lang
    return next(iter(languages))


def _directory_size_bytes(root: Path) -> int:
    total = 0
    for dirpath, _dirnames, filenames in os.walk(root, followlinks=False):
        for fname in filenames:
            fpath = Path(dirpath) / fname
            try:
                if not fpath.is_symlink():
                    total += fpath.stat().st_size
            except OSError:
                continue
    return total


def inspect_repository(
    repo_path: Path,
    max_repo_size_mb: int = 50,
    max_tracked_files: int = 5000,
    max_file_size_kb: int = 1024,
) -> RepositoryInspection:
    """Inspect a cloned repository, enforce limits, detect languages, and build a directory tree."""
    root = repo_path.resolve()
    max_repo_bytes = max_repo_size_mb * 1024 * 1024
    max_file_bytes = max_file_size_kb * 1024

    total_disk_bytes = _directory_size_bytes(root)
    if total_disk_bytes > max_repo_bytes:
        raise RepositoryLimitError(
            f"Repository size ({total_disk_bytes / (1024 * 1024):.1f} MB) exceeds limit of {max_repo_size_mb} MB."
        )

    lang_counts: Counter[str] = Counter()
    skipped_reasons: Counter[str] = Counter()
    total_files = 0
    total_included_bytes = 0

    def _walk(current: Path) -> dict[str, Any]:
        nonlocal total_files, total_included_bytes
        node: dict[str, Any] = {
            "name": current.name if current != root else "",
            "type": "directory",
            "children": [],
        }

        try:
            entries = sorted(current.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))
        except OSError:
            return node

        for entry in entries:
            if entry.is_symlink():
                skipped_reasons["symlink"] += 1
                continue

            if entry.is_dir():
                if entry.name in EXCLUDED_DIRS:
                    skipped_reasons["excluded_dir"] += 1
                    continue
                child_node = _walk(entry)
                node["children"].append(child_node)
                continue

            if not entry.is_file():
                continue

            if _is_sensitive_file(entry.name):
                skipped_reasons["sensitive_file"] += 1
                continue

            try:
                file_size = entry.stat().st_size
            except OSError:
                skipped_reasons["unreadable"] += 1
                continue

            if file_size > max_file_bytes:
                skipped_reasons["file_too_large"] += 1
                continue

            if _is_binary_file(entry):
                skipped_reasons["binary_file"] += 1
                continue

            total_files += 1
            if total_files > max_tracked_files:
                raise RepositoryLimitError(
                    f"Repository exceeds maximum tracked file limit of {max_tracked_files}."
                )

            total_included_bytes += file_size
            lang = detect_language(entry)
            if lang:
                lang_counts[lang] += 1

            node["children"].append(
                {
                    "name": entry.name,
                    "type": "file",
                    "size_bytes": file_size,
                    "language": lang,
                }
            )

        return node

    tree = _walk(root)
    sorted_languages = dict(lang_counts.most_common())
    primary_language = _select_primary_language(sorted_languages)

    return RepositoryInspection(
        total_files=total_files,
        total_size_bytes=total_included_bytes,
        skipped_files_count=sum(skipped_reasons.values()),
        skipped_files_summary=dict(skipped_reasons),
        languages=sorted_languages,
        primary_language=primary_language,
        directory_tree=tree,
    )


def _safe_git_env() -> dict[str, str]:
    """Minimal environment for git subprocesses without leaking API keys."""
    return {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin"),
        "HOME": os.environ.get("HOME", "/tmp"),
        "GIT_TERMINAL_PROMPT": "0",
        "LC_ALL": "C",
    }


def _read_git_metadata(repo_path: Path) -> tuple[str | None, str | None]:
    env = _safe_git_env()
    branch: str | None = None
    commit_sha: str | None = None

    try:
        res_branch = subprocess.run(
            ["git", "-C", str(repo_path), "rev-parse", "--abbrev-ref", "HEAD"],
            capture_output=True,
            text=True,
            timeout=10,
            shell=False,
            env=env,
        )
        if res_branch.returncode == 0:
            branch = res_branch.stdout.strip() or None

        res_sha = subprocess.run(
            ["git", "-C", str(repo_path), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            timeout=10,
            shell=False,
            env=env,
        )
        if res_sha.returncode == 0:
            commit_sha = res_sha.stdout.strip() or None
    except (subprocess.SubprocessError, OSError) as exc:
        logger.warning("Failed to read git metadata for %s: %s", repo_path, exc)

    return branch, commit_sha


def clone_and_inspect_repository(
    parsed: ParsedGitHubRepo,
    settings: Settings,
) -> tuple[Path, str | None, str | None, RepositoryInspection]:
    """Clone a public repository with strict limits and inspect its contents."""
    if not _CLONE_LOCK.acquire(blocking=False):
        raise CloneInProgressError(
            "Another repository clone operation is already in progress. Please retry shortly."
        )

    target_path = resolve_safe_workspace_path(settings.workspace_dir, parsed.owner, parsed.name)

    try:
        if target_path.exists():
            shutil.rmtree(target_path)

        cmd = [
            "git",
            "-c",
            "core.symlinks=false",
            "clone",
            "--depth",
            "1",
            "--single-branch",
            "--no-tags",
            "--",
            parsed.canonical_url,
            str(target_path),
        ]

        try:
            result = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=settings.git_clone_timeout_seconds,
                shell=False,
                env=_safe_git_env(),
            )
        except subprocess.TimeoutExpired as exc:
            raise RepositoryCloneError(
                f"Git clone timed out after {settings.git_clone_timeout_seconds} seconds."
            ) from exc
        except OSError as exc:
            raise RepositoryCloneError(f"Failed to execute git: {exc}") from exc

        if result.returncode != 0:
            stderr = (result.stderr or "").strip()
            raise RepositoryCloneError(f"Git clone failed: {stderr or 'unknown error'}")

        branch, commit_sha = _read_git_metadata(target_path)
        inspection = inspect_repository(
            repo_path=target_path,
            max_repo_size_mb=settings.max_repo_size_mb,
            max_tracked_files=settings.max_tracked_files,
            max_file_size_kb=settings.max_file_size_kb,
        )
        return target_path, branch, commit_sha, inspection
    except Exception:
        if target_path.exists():
            shutil.rmtree(target_path, ignore_errors=True)
        raise
    finally:
        _CLONE_LOCK.release()
