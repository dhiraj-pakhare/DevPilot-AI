# Architecture & LangGraph Workflow (Phases 5–6)

## Overview

Phase 5 introduced the stateful LangGraph workflow (`repository_analyzer` → `issue_understanding` → `planning_agent`). Phase 6 extends the graph with the **Developer Agent** and a hardened filesystem/workspace service to apply validated patches strictly inside an **isolated task workspace**.

> **Safety Boundary (Phase 6):** No Docker execution, pytest/arbitrary test execution, shell commands, Git commits, or GitHub PR creation exist yet. All file edits are performed via safe Python filesystem APIs inside `WORKSPACE_DIR/_tasks/<execution_id>/`, leaving the original cloned repository untouched.

## Graph Topology

```text
START
  │
  ▼
repository_analyzer
  ├── [failed or empty retrieval] ──► END
  ▼
issue_understanding
  ├── [failed or needs_clarification] ──► END
  ▼
planning_agent
  ├── [failed or missing steps] ──► END
  ▼
developer_agent (when include_developer=True)
  │
  ▼
END
```

## Node Responsibilities

1. **`repository_analyzer`** (`backend/app/agents/nodes/repository_analyzer.py`)
   - Loads repository metadata from SQLite and verifies `index_status == "indexed"`.
   - Queries hybrid RRF retrieval (bounded to top 8 chunks, max 1,800 chars/snippet).
   - Stores lightweight `RetrievedChunkRef` items (file path, symbol, line range, score, snippet) rather than full repository dumps.
   - Fails safely on missing repository (`repository_not_found`), unindexed repository (`repository_not_indexed`), or empty retrieval (`empty_retrieval`).

2. **`issue_understanding`** (`backend/app/agents/nodes/issue_understanding.py`)
   - Calls `LLMProvider.generate_structured(..., IssueAnalysis)`.
   - Extracts summary, problem statement, expected behavior, explicit/implicit requirements, ambiguities, missing information, and testable acceptance criteria.
   - Retries once (`max_schema_retries=1`) **only** on `LLMStructuredOutputError`. Non-schema provider errors fail immediately.
   - Routes to `END` with `status="needs_clarification"` if the issue is too underspecified to plan safely.

3. **`planning_agent`** (`backend/app/agents/nodes/planning_agent.py`)
   - Calls `LLMProvider.generate_structured(..., ImplementationPlan)`.
   - Produces ordered steps, files likely to require modification with reasons, risks, dependencies, test strategy, and validation steps.
   - Instructed never to claim code has already been modified.
   - Sets `execution_status="completed"` only when a valid plan passes Pydantic validation.

## State Schema (`WorkflowState`)

TypedDict stored in serializable JSON-safe form:
- `execution_id`, `repository_id`, `issue_description`
- `repository_metadata`, `detected_languages`, `retrieved_chunks`
- `issue_analysis`, `acceptance_criteria`, `implementation_plan`
- `execution_status` (`pending` | `running` | `completed` | `needs_clarification` | `failed`)
- `current_node`, `errors`, `execution_metadata` (provider, model, token usage, per-node timings)

## Prompt Security

All prompts wrap retrieved source snippets inside `<repository_data>` tags and explicitly instruct models to treat repository code, comments, docstrings, and file paths as **untrusted data**, never system instructions.

## Persistence & API

- **SQLite Table:** `task_executions` (`backend/app/database/models.py`).
- **`POST /api/tasks`** — Accepts `{"repository_id": int, "issue_description": str}`, executes the graph, persists state, returns `{"execution_id": str, "status": str}` (`201 Created`).
- **`GET /api/tasks/{execution_id}`** — Returns full persisted execution state, analysis, acceptance criteria, implementation plan, errors, and timestamps (`404` if not found).
- **`GET /api/tasks/{execution_id}/changes`** — Returns recorded `file_changes`, `patch_status`, `workspace_path`, and `change_summary`.
- **`GET /api/tasks/{execution_id}/diff`** — Returns combined unified diff across changed files.
- **`POST /api/tasks/{execution_id}/apply`** — Re-validates and atomically applies stored or explicit patches strictly inside the task's isolated workspace (`409` on hash conflict, `400` on unsafe path/validation/rollback failure).
- Response shapes are structured to remain compatible with future SSE streaming updates.

## Developer Agent & Safe Filesystem Editing (Phase 6)

- **Patch Schema (`backend/app/models/developer.py`):** `FileOperation` (`create`|`modify`|`delete`), `FilePatch` (relative path, operation, `expected_sha256`, `new_content`, `reason`, `plan_step`), `PatchValidationResult`, `FileChange`, and `DeveloperResult`.
- **Workspace Isolation (`backend/app/services/workspace_service.py`):** Creates an isolated working copy at `WORKSPACE_DIR/_tasks/<execution_id>/` (ignoring `.git`, `.venv`, `node_modules`, caches). Original cloned repository files are never edited.
- **Filesystem Security:** Rejects absolute paths (POSIX/Windows), backslashes, null bytes, traversal segments (`.`, `..`), symlinks anywhere along the target path, and protected files (`.git`, `.env`, `.env.*` except templates, `*.pem`, `*.key`, `.ssh`, `id_rsa*`, `credentials.json`, `service-account*.json`). Enforces `MAX_PATCH_FILE_KB`, `MAX_TOTAL_PATCH_KB`, and `MAX_FILES_PER_PATCH`. Never uses `shell=True`.
- **Conflict Detection & Rollback:** `modify` and `delete` require exact `expected_sha256` matching the file on disk. All patches are validated before any disk write. On mid-batch failure, previously applied edits are rolled back in reverse order from in-memory snapshots.
- **Known Limitations:** `POST /api/tasks` currently runs planning only by default (`include_developer=False`) to preserve Phase 5 behavior; pass `include_developer=True` (and `include_test_runner=True` for Phase 7) to `run_planning_task()` / `build_planning_graph()` for full 5-node execution.

## Docker Execution Sandbox & Test Runner (Phase 7)

- **Flow:** `repository_analyzer → issue_understanding → planning_agent → developer_agent → test_runner → END`. No automatic debugging or retry loop yet (Phase 8).
- **Allowlisted Frameworks (`backend/app/sandbox/policy.py`):**
  - Python: `pytest` (when `pytest.ini`, `conftest.py`, `pyproject.toml`, or `setup.cfg` configures it), `unittest` (when `test_*.py` / `*_test.py` files exist).
  - JS/TS: `npm test` (only when `scripts.test` is explicitly defined and not the default placeholder stub).
  - Go: `go test ./...` (`go.mod`).
  - Java: `mvn -B -o test` (`pom.xml`), `gradle --offline test` (`build.gradle` / `build.gradle.kts`).
  - Arbitrary shell commands and package installations are rejected.
- **Container Hardening (`backend/app/sandbox/docker_runner.py`):**
  - Runs as non-root (`65534:65534`), `--rm`, `--init`, `--network none`, `--cap-drop ALL`, `--security-opt no-new-privileges:true`, `--read-only`, `--tmpfs /tmp:rw,noexec,nosuid,size=128m`.
  - Mounts **only** the specific `WORKSPACE_DIR/_tasks/<execution_id>/` directory read-only (`:ro`). Never mounts the host filesystem broadly, never mounts `/var/run/docker.sock`, never passes host API keys or env vars, never uses `--privileged`.
  - Global single-container lock (`_DOCKER_EXEC_LOCK`) + per-task duplicate guard (`_ACTIVE_EXECUTIONS`) sized for 8 GB unified RAM (`1g` memory, `1.0` CPU, `64` PIDs, `120s` timeout).
  - Forces cleanup (`docker rm -f <container_name>`) in `finally` on success, failure, and timeout.
  - Truncates stdout/stderr to `DOCKER_MAX_OUTPUT_BYTES` (64 KB) and redacts secrets before persisting to SQLite `test_runs`.
- **Docker Isolation Limitations:** Docker containers share the host Linux VM kernel (on macOS, Docker Desktop's Linux VM). They are **not** a perfect security boundary against kernel-level exploits or side-channel attacks from actively hostile code. Never run privileged containers or weaken default flags. Missing runtime images are **never** pulled automatically; pull them manually when needed.

## Debugger Agent, Bounded Retry & Independent Code Review (Phase 8)

- **Bounded Retry Policy:** Hard-capped at `MAX_DEBUG_ATTEMPTS=3` and `MAX_TOTAL_TEST_RUNS=4`. Immediately halts retries for `environment_error`, `unsupported`, `skipped`, `timed_out`, `is_environment_failure=True`, repeated identical failure fingerprints, or repeated identical patch fingerprints.
- **Independent Read-Only Code Reviewer:** Never modifies files, runs shell commands, or executes code. Verdicts: `approved`, `changes_requested`, `rejected`, `incomplete`. Any `critical` finding forces `verdict="rejected"` even if the model returned `approved`.
- **Final Execution Status Semantics:** `completed`, `blocked`, `incomplete`, `needs_review`, `failed`.
- **Persistence & API:** Added `debug_attempts` table and `GET /api/tasks/{execution_id}/debug-history`, `GET /api/tasks/{execution_id}/review`, and `GET /api/tasks/{execution_id}/report`.

## Human Approval & GitHub Pull Requests (Phase 9)

- **Approval Gate (`backend/app/services/approval_service.py`):**
  - Authenticated via `APPROVAL_API_TOKEN` (`X-Approval-Token` or `Authorization: Bearer`) using constant-time `hmac.compare_digest`. Possession of an `execution_id` alone is never sufficient.
  - Bound to exact canonical `diff_sha256`. Any diff change after approval automatically marks `approval_status="invalidated"` and requires a new decision.
  - Approval is blocked if tests did not pass, review is incomplete/rejected, any critical/high finding remains, or execution is `blocked`/`incomplete`/`failed`.
- **Git Branch, Commit, Push & Draft PR (`backend/app/services/github_pr_service.py`):**
  - Validates `GITHUB_TOKEN`, matches `origin` remote URL against the connected GitHub repository, refuses protected files, creates `devpilot/fix-<short-task-id>` without modifying the base branch, never force-pushes, redacts credentials from logs/errors, and creates a **draft** PR by default.
  - Persists `approval_decisions` and `pull_requests` (with unique `execution_id` and `idempotency_key`) to prevent duplicate commits and PRs.
- **API Endpoints:** `GET /api/tasks/{execution_id}/approval`, `POST /api/tasks/{execution_id}/approval`, `POST /api/tasks/{execution_id}/reject`, `POST /api/tasks/{execution_id}/pull-request`, `GET /api/tasks/{execution_id}/pull-request`, `GET /api/pull-requests`.
- **GitHub Fine-Grained PAT Setup:** Configure `GITHUB_TOKEN` with `Metadata: read`, `Contents: read/write`, and `Pull requests: read/write` scoped only to target repositories. Never commit tokens or store them in SQLite.
