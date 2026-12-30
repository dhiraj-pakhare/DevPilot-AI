import difflib
import hashlib
import logging
import os
import shutil
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from app.models.developer import FileChange, FilePatch, PatchValidationResult

logger = logging.getLogger(__name__)

# Directories skipped when creating lightweight isolated task workspaces.
_WORKSPACE_COPY_IGNORE = frozenset({".git", ".venv", "venv", "node_modules", "__pycache__", ".pytest_cache"})

PROTECTED_EXACT_NAMES = frozenset(
    {
        ".git",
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

PROTECTED_DIRS = frozenset({".git", ".ssh", ".aws", ".gnupg"})
PROTECTED_EXTENSIONS = frozenset({".pem", ".key", ".p12", ".pfx", ".jks", ".keystore", ".secret"})
ALLOWED_ENV_TEMPLATES = frozenset({".env.example", ".env.sample", ".env.template"})


class WorkspaceSecurityError(Exception):
    """Raised when a path or patch violates workspace containment or protection rules."""


class PatchConflictError(Exception):
    """Raised when a file hash on disk no longer matches the patch's expected_sha256."""


@dataclass(frozen=True)
class BatchApplyResult:
    patch_status: str  # applied | partial | conflict | failed | rolled_back
    changes: list[FileChange]
    combined_diff: str
    errors: list[str]
    rolled_back: bool = False


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_text(text: str) -> str:
    return sha256_bytes(text.encode("utf-8"))


def sha256_file(path: Path) -> str:
    return sha256_bytes(path.read_bytes())


def _ignore_for_workspace_copy(_directory: str, names: list[str]) -> set[str]:
    return {n for n in names if n in _WORKSPACE_COPY_IGNORE}


def create_task_workspace(
    original_repo_path: str | Path,
    workspace_base_dir: str | Path,
    execution_id: str,
) -> Path:
    """Create an isolated working copy of the repository for a single task execution."""
    if not execution_id or "/" in execution_id or "\\" in execution_id or ".." in execution_id:
        raise WorkspaceSecurityError(f"Unsafe execution_id for workspace creation: '{execution_id}'.")

    source = Path(original_repo_path).resolve()
    if not source.exists() or not source.is_dir():
        raise FileNotFoundError(f"Original repository path does not exist: {original_repo_path}")

    tasks_root = (Path(workspace_base_dir).resolve() / "_tasks").resolve()
    tasks_root.mkdir(parents=True, exist_ok=True)

    target = (tasks_root / execution_id).resolve()
    try:
        target.relative_to(tasks_root)
    except ValueError as exc:
        raise WorkspaceSecurityError("Task workspace path escapes the _tasks root directory.") from exc

    if target.exists():
        shutil.rmtree(target)

    shutil.copytree(source, target, symlinks=False, ignore=_ignore_for_workspace_copy)
    return target


def is_protected_relative_path(rel_path: str) -> bool:
    """Return True if a relative path targets `.git`, `.env`, credentials, SSH keys, etc."""
    normalized = rel_path.replace("\\", "/")
    parts = [p for p in normalized.split("/") if p]
    if not parts:
        return True

    for part in parts:
        if part.lower() in PROTECTED_DIRS:
            return True

    leaf = parts[-1].lower()
    if leaf in PROTECTED_EXACT_NAMES:
        return True
    if leaf.startswith(".env.") and leaf not in ALLOWED_ENV_TEMPLATES:
        return True
    if leaf.startswith("id_rsa") or leaf.startswith("id_ed25519"):
        return True
    if leaf.startswith("service-account") and leaf.endswith(".json"):
        return True
    if Path(leaf).suffix in PROTECTED_EXTENSIONS:
        return True

    return False


def resolve_safe_task_path(workspace_root: Path, rel_path: str) -> Path:
    """Resolve a relative path safely inside workspace_root, rejecting traversal, absolutes, and symlinks."""
    if not rel_path or "\x00" in rel_path:
        raise WorkspaceSecurityError("File path must be a non-empty string without null bytes.")

    if "\\" in rel_path:
        raise WorkspaceSecurityError(f"Backslashes are not allowed in file paths: '{rel_path}'.")

    # Reject Windows drive letters (e.g. C:/foo) and POSIX absolute paths (/etc/passwd).
    if rel_path.startswith("/") or (len(rel_path) >= 2 and rel_path[1] == ":"):
        raise WorkspaceSecurityError(f"Absolute paths are not allowed: '{rel_path}'.")

    pure = PurePosixPath(rel_path)
    if pure.is_absolute():
        raise WorkspaceSecurityError(f"Absolute paths are not allowed: '{rel_path}'.")

    parts = pure.parts
    if not parts:
        raise WorkspaceSecurityError("File path must not be empty.")

    for part in parts:
        if part in {"", ".", ".."}:
            raise WorkspaceSecurityError(f"Path traversal or relative segment rejected: '{rel_path}'.")

    if is_protected_relative_path(rel_path):
        raise WorkspaceSecurityError(f"Modification of protected file is forbidden: '{rel_path}'.")

    root_resolved = workspace_root.resolve()

    # Check every existing intermediate and final component for symlinks before resolving.
    cursor = root_resolved
    for part in parts:
        cursor = cursor / part
        if cursor.is_symlink():
            raise WorkspaceSecurityError(f"Symlink paths are forbidden inside task workspace: '{rel_path}'.")

    resolved = cursor.resolve()
    try:
        resolved.relative_to(root_resolved)
    except ValueError as exc:
        raise WorkspaceSecurityError(f"Resolved path escapes task workspace: '{rel_path}'.") from exc

    if resolved == root_resolved:
        raise WorkspaceSecurityError("Target path cannot be the task workspace root.")

    return resolved


def read_workspace_file_with_hash(
    workspace_root: Path,
    rel_path: str,
    max_chars: int = 4000,
) -> tuple[str, str]:
    """Read a safe workspace file and return (content_truncated, sha256_of_full_file)."""
    target = resolve_safe_task_path(workspace_root, rel_path)
    if not target.exists() or not target.is_file():
        raise FileNotFoundError(f"File not found in task workspace: '{rel_path}'.")
    raw = target.read_bytes()
    file_hash = sha256_bytes(raw)
    text = raw.decode("utf-8", errors="replace")
    return text[:max_chars], file_hash


def generate_unified_diff(
    rel_path: str,
    original_text: str | None,
    modified_text: str | None,
) -> str:
    """Generate a standard unified diff string for create, modify, or delete operations."""
    from_lines = (original_text or "").splitlines(keepends=True)
    to_lines = (modified_text or "").splitlines(keepends=True)
    from_name = "/dev/null" if original_text is None else f"a/{rel_path}"
    to_name = "/dev/null" if modified_text is None else f"b/{rel_path}"
    diff_lines = difflib.unified_diff(from_lines, to_lines, fromfile=from_name, tofile=to_name)
    return "".join(diff_lines)


def validate_patch(
    workspace_root: Path,
    patch: FilePatch,
    max_file_bytes: int = 512 * 1024,
) -> PatchValidationResult:
    """Validate a single FilePatch against path security, size limits, and disk hash state."""
    errors: list[str] = []
    conflict = False

    try:
        target = resolve_safe_task_path(workspace_root, patch.file_path)
    except WorkspaceSecurityError as exc:
        return PatchValidationResult(
            file_path=patch.file_path,
            operation=patch.operation,
            valid=False,
            conflict=False,
            errors=[str(exc)],
        )

    if patch.operation == "create":
        if patch.expected_sha256 is not None:
            errors.append("create operation must not specify expected_sha256.")
        if patch.new_content is None:
            errors.append("create operation requires new_content.")
        elif len(patch.new_content.encode("utf-8")) > max_file_bytes:
            errors.append(f"new_content exceeds max file size limit ({max_file_bytes} bytes).")
        if target.exists():
            errors.append(f"Cannot create '{patch.file_path}': file already exists.")
            conflict = True

    elif patch.operation == "modify":
        if patch.new_content is None:
            errors.append("modify operation requires new_content.")
        elif len(patch.new_content.encode("utf-8")) > max_file_bytes:
            errors.append(f"new_content exceeds max file size limit ({max_file_bytes} bytes).")
        if not target.exists() or not target.is_file():
            errors.append(f"Cannot modify '{patch.file_path}': file does not exist.")
        else:
            if not patch.expected_sha256:
                errors.append("modify operation requires expected_sha256 for conflict detection.")
            else:
                current_hash = sha256_file(target)
                if current_hash != patch.expected_sha256:
                    errors.append(
                        f"Hash conflict for '{patch.file_path}': expected {patch.expected_sha256[:12]}..., "
                        f"found {current_hash[:12]}.... Regenerate patch against current file."
                    )
                    conflict = True

    elif patch.operation == "delete":
        if not target.exists() or not target.is_file():
            errors.append(f"Cannot delete '{patch.file_path}': file does not exist.")
        else:
            if not patch.expected_sha256:
                errors.append("delete operation requires expected_sha256 for conflict detection.")
            else:
                current_hash = sha256_file(target)
                if current_hash != patch.expected_sha256:
                    errors.append(
                        f"Hash conflict for '{patch.file_path}': expected {patch.expected_sha256[:12]}..., "
                        f"found {current_hash[:12]}.... Regenerate patch against current file."
                    )
                    conflict = True

    return PatchValidationResult(
        file_path=patch.file_path,
        operation=patch.operation,
        valid=len(errors) == 0,
        conflict=conflict,
        errors=errors,
    )


def apply_patches_atomic(
    workspace_root: Path,
    patches: list[FilePatch],
    max_file_bytes: int = 512 * 1024,
    max_total_patch_bytes: int = 2 * 1024 * 1024,
    max_files: int = 20,
    fault_inject_after: int | None = None,
) -> BatchApplyResult:
    """Validate all patches up front, apply inside workspace_root, and roll back on any failure."""
    if len(patches) > max_files:
        return BatchApplyResult(
            patch_status="failed",
            changes=[],
            combined_diff="",
            errors=[f"Patch count ({len(patches)}) exceeds max_files limit ({max_files})."],
        )

    total_bytes = sum(len((p.new_content or "").encode("utf-8")) for p in patches)
    if total_bytes > max_total_patch_bytes:
        return BatchApplyResult(
            patch_status="failed",
            changes=[],
            combined_diff="",
            errors=[
                f"Total patch size ({total_bytes} bytes) exceeds limit ({max_total_patch_bytes} bytes)."
            ],
        )

    # Check duplicate targets in the same batch.
    seen_paths: set[str] = set()
    for p in patches:
        if p.file_path in seen_paths:
            return BatchApplyResult(
                patch_status="failed",
                changes=[],
                combined_diff="",
                errors=[f"Duplicate patch target in batch: '{p.file_path}'."],
            )
        seen_paths.add(p.file_path)

    # Phase 1: Validate every patch before touching disk.
    validations = [validate_patch(workspace_root, p, max_file_bytes=max_file_bytes) for p in patches]
    failed_validations = [v for v in validations if not v.valid]
    if failed_validations:
        has_conflict = any(v.conflict for v in failed_validations)
        status = "conflict" if has_conflict else "failed"
        changes: list[FileChange] = []
        all_errors: list[str] = []
        for p, v in zip(patches, validations):
            err_text = "; ".join(v.errors) if v.errors else None
            all_errors.extend(v.errors)
            changes.append(
                FileChange(
                    file_path=p.file_path,
                    operation=p.operation,
                    plan_step=p.plan_step,
                    reason=p.reason,
                    original_sha256=p.expected_sha256,
                    status="conflict" if v.conflict else ("failed" if not v.valid else "planned"),
                    error_message=err_text,
                )
            )
        return BatchApplyResult(
            patch_status=status,
            changes=changes,
            combined_diff="",
            errors=all_errors,
            rolled_back=False,
        )

    if not patches:
        return BatchApplyResult(
            patch_status="applied",
            changes=[],
            combined_diff="",
            errors=[],
        )

    # Phase 2: Snapshot originals, apply sequentially, rollback on any error.
    snapshots: list[tuple[Path, bool, bytes | None]] = []
    applied_changes: list[FileChange] = []
    diffs: list[str] = []

    try:
        for idx, patch in enumerate(patches):
            if fault_inject_after is not None and idx == fault_inject_after:
                raise OSError("Injected write failure for rollback verification.")

            target = resolve_safe_task_path(workspace_root, patch.file_path)
            existed = target.exists()
            original_bytes: bytes | None = target.read_bytes() if existed else None
            original_text: str | None = (
                original_bytes.decode("utf-8", errors="replace") if original_bytes is not None else None
            )
            original_hash = sha256_bytes(original_bytes) if original_bytes is not None else None

            snapshots.append((target, existed, original_bytes))

            if patch.operation == "create":
                target.parent.mkdir(parents=True, exist_ok=True)
                content_bytes = (patch.new_content or "").encode("utf-8")
                target.write_bytes(content_bytes)
                modified_hash = sha256_bytes(content_bytes)
                diff = generate_unified_diff(patch.file_path, None, patch.new_content or "")
            elif patch.operation == "modify":
                content_bytes = (patch.new_content or "").encode("utf-8")
                target.write_bytes(content_bytes)
                modified_hash = sha256_bytes(content_bytes)
                diff = generate_unified_diff(patch.file_path, original_text, patch.new_content or "")
            else:  # delete
                os.unlink(target)
                modified_hash = None
                diff = generate_unified_diff(patch.file_path, original_text, None)

            diffs.append(diff)
            applied_changes.append(
                FileChange(
                    file_path=patch.file_path,
                    operation=patch.operation,
                    plan_step=patch.plan_step,
                    reason=patch.reason,
                    original_sha256=original_hash,
                    modified_sha256=modified_hash,
                    unified_diff=diff,
                    status="applied",
                )
            )
    except Exception as exc:
        logger.warning("Patch application failed; rolling back %d applied operation(s): %s", len(snapshots), exc)
        # Roll back in reverse order.
        for target, existed, original_bytes in reversed(snapshots):
            try:
                if existed and original_bytes is not None:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(original_bytes)
                elif not existed and target.exists():
                    target.unlink()
            except OSError as rb_exc:
                logger.error("Rollback failed for %s: %s", target, rb_exc)

        rolled_back_changes = [
            c.model_copy(update={"status": "rolled_back", "error_message": f"Rolled back due to error: {exc}"})
            for c in applied_changes
        ]
        return BatchApplyResult(
            patch_status="rolled_back",
            changes=rolled_back_changes,
            combined_diff="",
            errors=[f"Patch application failed and was rolled back: {exc}"],
            rolled_back=True,
        )

    return BatchApplyResult(
        patch_status="applied",
        changes=applied_changes,
        combined_diff="\n".join(diffs),
        errors=[],
        rolled_back=False,
    )
