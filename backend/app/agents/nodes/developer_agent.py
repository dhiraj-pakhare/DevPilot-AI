import time
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session, sessionmaker

from app.agents.prompts.developer_prompts import (
    DEVELOPER_AGENT_SYSTEM_PROMPT,
    build_developer_prompt,
)
from app.config import Settings
from app.database.models import Repository
from app.models.agents import WorkflowState
from app.models.developer import DeveloperResult
from app.models.llm import (
    LLMError,
    LLMMessage,
    LLMProvider,
    LLMRequest,
    LLMStructuredOutputError,
)
from app.services.workspace_service import (
    WorkspaceSecurityError,
    apply_patches_atomic,
    create_task_workspace,
    read_workspace_file_with_hash,
)

MAX_CONTEXT_FILES = 10
MAX_FILE_CHARS = 4000
MAX_TOTAL_CHARS = 16000


def _collect_candidate_paths(state: WorkflowState) -> list[str]:
    seen: set[str] = set()
    ordered: list[str] = []

    plan = state.get("implementation_plan") or {}
    for entry in plan.get("files_to_modify") or []:
        path = str(entry.get("file_path") or "").strip()
        if path and path not in seen:
            seen.add(path)
            ordered.append(path)

    for chunk in state.get("retrieved_chunks") or []:
        path = str(chunk.get("file_path") or "").strip()
        if path and path not in seen:
            seen.add(path)
            ordered.append(path)

    return ordered[:MAX_CONTEXT_FILES]


def make_developer_agent_node(
    session_factory: sessionmaker[Session],
    llm_provider: LLMProvider,
    settings: Settings,
    max_schema_retries: int = 1,
):
    """Create the Developer Agent node that edits an isolated task workspace safely."""

    def developer_agent(state: WorkflowState) -> dict[str, Any]:
        started = time.perf_counter()
        errors = list(state.get("errors") or [])
        metadata = dict(state.get("execution_metadata") or {})
        timings = dict(metadata.get("node_timings_ms") or {})
        llm_calls = list(metadata.get("llm_calls") or [])

        plan = state.get("implementation_plan")
        if not plan or not plan.get("steps"):
            errors.append(
                {
                    "node": "developer_agent",
                    "code": "invalid_implementation_plan",
                    "message": "Implementation plan is missing or contains no actionable steps.",
                }
            )
            timings["developer_agent"] = round((time.perf_counter() - started) * 1000.0, 2)
            metadata["node_timings_ms"] = timings
            return {
                "current_node": "developer_agent",
                "patch_status": "failed",
                "execution_status": "failed",
                "errors": errors,
                "execution_metadata": metadata,
            }

        session = session_factory()
        try:
            repo = session.get(Repository, state["repository_id"])
            if repo is None:
                errors.append(
                    {
                        "node": "developer_agent",
                        "code": "repository_not_found",
                        "message": f"Repository with id {state['repository_id']} not found.",
                    }
                )
                timings["developer_agent"] = round((time.perf_counter() - started) * 1000.0, 2)
                metadata["node_timings_ms"] = timings
                return {
                    "current_node": "developer_agent",
                    "patch_status": "failed",
                    "execution_status": "failed",
                    "errors": errors,
                    "execution_metadata": metadata,
                }
            original_repo_path = repo.local_path
        finally:
            session.close()

        # Create isolated working copy once; reuse it on bounded retry iterations.
        existing_ws = state.get("workspace_path")
        if existing_ws and Path(existing_ws).exists():
            workspace_path = Path(existing_ws)
        else:
            try:
                workspace_path = create_task_workspace(
                    original_repo_path=original_repo_path,
                    workspace_base_dir=settings.workspace_dir,
                    execution_id=state["execution_id"],
                )
            except (WorkspaceSecurityError, FileNotFoundError, OSError) as exc:
                errors.append(
                    {
                        "node": "developer_agent",
                        "code": "workspace_creation_failed",
                        "message": str(exc),
                    }
                )
                timings["developer_agent"] = round((time.perf_counter() - started) * 1000.0, 2)
                metadata["node_timings_ms"] = timings
                return {
                    "current_node": "developer_agent",
                    "patch_status": "failed",
                    "execution_status": "failed",
                    "errors": errors,
                    "execution_metadata": metadata,
                }

        # Read fresh file contents + SHA-256 hashes from the task workspace (bounded context).
        current_files: dict[str, dict[str, str]] = {}
        missing_files: list[str] = []
        used_chars = 0

        for rel_path in _collect_candidate_paths(state):
            if used_chars >= MAX_TOTAL_CHARS:
                break
            try:
                remaining = min(MAX_FILE_CHARS, MAX_TOTAL_CHARS - used_chars)
                content, file_hash = read_workspace_file_with_hash(
                    workspace_path, rel_path, max_chars=remaining
                )
                current_files[rel_path] = {"content": content, "sha256": file_hash}
                used_chars += len(content)
            except FileNotFoundError:
                missing_files.append(rel_path)
            except WorkspaceSecurityError as exc:
                errors.append(
                    {
                        "node": "developer_agent",
                        "code": "unsafe_source_path",
                        "message": str(exc),
                    }
                )

        prompt = build_developer_prompt(
            issue_description=state["issue_description"],
            implementation_plan=plan,
            acceptance_criteria=state.get("acceptance_criteria") or [],
            current_files=current_files,
            missing_files=missing_files,
        )
        if state.get("debugging_plan"):
            prompt = (
                f"{prompt}\n\nCorrective Debugging Plan (Attempt {state.get('debug_attempt', 0)}):\n"
                f"{state['debugging_plan']}\n"
            )
        request = LLMRequest(
            messages=[LLMMessage(role="user", content=prompt)],
            system_prompt=DEVELOPER_AGENT_SYSTEM_PROMPT,
            temperature=0.1,
            max_tokens=4096,
        )

        dev_result: DeveloperResult | None = None
        last_err: LLMError | None = None
        for attempt in range(max_schema_retries + 1):
            try:
                response, dev_result = llm_provider.generate_structured(request, DeveloperResult)
                llm_calls.append(
                    {
                        "node": "developer_agent",
                        "provider": response.provider,
                        "model": response.model,
                        "latency_ms": response.latency_ms,
                        "total_tokens": response.usage.total_tokens,
                        "attempt": attempt + 1,
                    }
                )
                break
            except LLMStructuredOutputError as exc:
                last_err = exc
                if attempt >= max_schema_retries:
                    break
            except LLMError as exc:
                last_err = exc
                break

        if dev_result is None:
            assert last_err is not None
            errors.append(
                {
                    "node": "developer_agent",
                    "code": last_err.code,
                    "message": last_err.message,
                }
            )
            timings["developer_agent"] = round((time.perf_counter() - started) * 1000.0, 2)
            metadata["node_timings_ms"] = timings
            metadata["llm_calls"] = llm_calls
            return {
                "current_node": "developer_agent",
                "workspace_path": str(workspace_path),
                "patch_status": "failed",
                "execution_status": "failed",
                "errors": errors,
                "execution_metadata": metadata,
            }

        # Validate & atomically apply patches inside the isolated task workspace.
        apply_outcome = apply_patches_atomic(
            workspace_root=Path(workspace_path),
            patches=dev_result.patches,
            max_file_bytes=settings.max_patch_file_kb * 1024,
            max_total_patch_bytes=settings.max_total_patch_kb * 1024,
            max_files=settings.max_files_per_patch,
        )

        for err_msg in apply_outcome.errors:
            errors.append(
                {
                    "node": "developer_agent",
                    "code": f"patch_{apply_outcome.patch_status}",
                    "message": err_msg,
                }
            )

        if apply_outcome.patch_status in {"failed", "conflict", "rolled_back"}:
            exec_status = "failed"
            patch_status = apply_outcome.patch_status
        elif dev_result.is_partial or dev_result.incomplete_items:
            exec_status = "partial"
            patch_status = "partial"
        else:
            exec_status = "completed"
            patch_status = apply_outcome.patch_status

        # Attach new_content only in a transient metadata key for DB persistence on FileChange rows
        # while keeping WorkflowState lightweight.
        patch_content_by_path = {p.file_path: p.new_content for p in dev_result.patches}
        serialized_changes = []
        for change in apply_outcome.changes:
            data = change.model_dump()
            data["new_content"] = patch_content_by_path.get(change.file_path)
            serialized_changes.append(data)

        # Compute patch fingerprint to detect repeated identical patches across retries.
        import hashlib
        import json as _json

        patch_fp = hashlib.sha256(
            _json.dumps(
                sorted(
                    (p.file_path, p.operation, p.new_content or "")
                    for p in dev_result.patches
                ),
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest()
        seen_patches = list(state.get("patch_fingerprints") or [])
        repeated_patch = patch_fp in seen_patches
        seen_patches.append(patch_fp)

        timings["developer_agent"] = round((time.perf_counter() - started) * 1000.0, 2)
        metadata["node_timings_ms"] = timings
        metadata["llm_calls"] = llm_calls
        metadata["patch_count"] = len(dev_result.patches)
        metadata["rolled_back"] = apply_outcome.rolled_back

        return {
            "current_node": "developer_agent",
            "workspace_path": str(workspace_path),
            "developer_result": {
                "summary": dev_result.summary,
                "incomplete_items": dev_result.incomplete_items,
                "is_partial": dev_result.is_partial,
                "patch_count": len(dev_result.patches),
            },
            "file_changes": serialized_changes,
            "patch_status": patch_status,
            "change_summary": dev_result.summary,
            "patch_fingerprints": seen_patches,
            "repeated_patch_detected": repeated_patch,
            "execution_status": exec_status,
            "errors": errors,
            "execution_metadata": metadata,
        }

    return developer_agent
