# DevPilot AI

Autonomous AI Software Engineer built as a zero-cost, modular monorepo targeting Apple Silicon Macs (8 GB unified RAM).

DevPilot AI accepts a GitHub repository and an engineering task, analyzes the codebase, plans a minimal fix, modifies code, executes tests inside an isolated Docker container, debugs failures within strict retry limits, reviews the diff, and prepares a GitHub pull request for human approval.

## Architecture

- **Backend:** Python 3.12+ / FastAPI / LangGraph / Pydantic / SQLAlchemy (SQLite)
- **Frontend:** Next.js / TypeScript / Tailwind CSS / shadcn/ui / Monaco Editor (Phase 10)
- **Retrieval:** Tree-sitter + BM25 + FAISS (Phase 3)
- **Model Gateway:** Gemini API (free tier) & Ollama local (`qwen2.5-coder:1.5b`) (Phase 4)
- **Execution Sandbox:** Disposable, non-root, network-disabled Docker container (Phase 7)
- **Deployment:** Vercel Hobby (frontend) + local Mac backend via Cloudflare Tunnel (Phase 12)

## Current Status

**Phase 12 — Deployment & Production Integration**
- Phases 1–11 complete: monorepo, repo cloning/inspection, hybrid retrieval, Gemini/Ollama LLM gateway, LangGraph workflow, Developer Agent, Docker test runner, Debugger + bounded retry + Code Reviewer, authenticated Human Approval + draft GitHub PR automation, dark-first Next.js dashboard with SSE streaming, 40-case benchmark + observability + security audit
- Phase 12 implemented (zero-cost hybrid Vercel + Cloudflare Tunnel + local Mac):
  - Same-origin Next.js server-side proxy (`/api/proxy/[...path]`) keeping `BACKEND_API_TOKEN`, `APPROVAL_API_TOKEN`, and tunnel URLs strictly server-side
  - Explicit route/method allowlist and unbuffered SSE streaming through the proxy
  - Backend token auth (`BACKEND_API_TOKEN` / `BACKEND_AUTH_REQUIRED`), request size limit (`413`), sliding-window rate limit (`429`), restricted CORS, and prod OpenAPI disable
  - Operational scripts (`infrastructure/scripts/{start_backend,check_backend,start_tunnel}.sh`)
  - Deployment guides: [docs/deployment.md](docs/deployment.md), [docs/cloudflare-tunnel.md](docs/cloudflare-tunnel.md), [docs/vercel.md](docs/vercel.md), [docs/production-security.md](docs/production-security.md)

## Hardware & Resource Limits

Target machine: Apple Silicon (arm64), 8 GB unified RAM, macOS.
- One coding agent at a time
- One local LLM instance at a time (never run Ollama concurrently with heavy Docker tests)
- One Docker execution container at a time (max 1 GB RAM, 1 CPU, 64 PIDs)

## Prerequisites

- Python 3.12+ (installed via Homebrew at `/opt/homebrew/bin/python3.12`)
- Node.js & npm (for Phase 10 frontend)
- Git
- Docker Desktop for Apple Silicon (required from Phase 7)
- Ollama (optional, for local inference from Phase 4)

## Setup (Phase 1 — Backend)

```bash
# 1. Copy environment template
cp .env.example .env

# 2. Create and activate Python 3.12 virtual environment
/opt/homebrew/bin/python3.12 -m venv backend/.venv
source backend/.venv/bin/activate

# 3. Install Phase 1 dependencies
pip install --upgrade pip
pip install -r backend/requirements.txt

# 4. Run the FastAPI backend
cd backend
uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
```

Verify the health endpoint:

```bash
curl http://127.0.0.1:8000/api/health
```

Run tests:

```bash
cd backend
pytest -v
```

## API Endpoints

### Health (Phase 1)
- `GET /api/health` — Returns service status, version, environment, UTC timestamp, Python version, platform, and CLI tool availability (`git`, `docker`, `ollama`).

### Repositories (Phase 2)
- `POST /api/repositories/connect` — Validates a public GitHub HTTPS URL (`{"url": "https://github.com/owner/repo"}`), clones it shallowly with strict resource limits (1 clone at a time, 50 MB max repo, 5,000 max tracked files, 1 MB max individual file), detects languages, builds a directory tree excluding `.git`, `node_modules`, `.venv`, `vendor`, `dist`, `build`, binaries, symlinks, and sensitive files, and persists metadata to SQLite.
  - `201 Created` — Connected repository detail (including `directory_tree`)
  - `400 Bad Request` — Invalid URL, non-GitHub URL, or path traversal attempt
  - `409 Conflict` — Duplicate repository or another clone is already in progress
  - `413 Content Too Large` — Repository exceeds size or tracked file limits
  - `502 Bad Gateway` — Git clone failure or timeout
- `GET /api/repositories` — Lists all connected repositories (summary metadata, newest first).
- `GET /api/repositories/{repository_id}` — Returns full metadata and directory tree for a repository (`404` if not found).

### Code Intelligence & Retrieval (Phase 3)
- `POST /api/repositories/{repository_id}/index` — Runs incremental (or forced with `{"force_reindex": true}`) parsing, chunking, SQLite persistence, and FAISS index rebuild. Returns file/chunk counts and change stats (`404` missing repo, `409` another index running).
- `GET /api/repositories/{repository_id}/index-status` — Returns indexing status, chunk/file counts, embedding provider/model, and last indexed timestamp.
- `POST /api/repositories/{repository_id}/search` — Searches repository-scoped chunks with `{"query": "...", "mode": "hybrid"|"bm25"|"vector", "top_k": 10, "language": "...", "file_path": "..."}`. Returns ranked results with exact file path, 1-based line numbers, symbol name/type, score, and retrieval method (`409` if not yet indexed).

See [docs/retrieval.md](docs/retrieval.md) for architecture details and embedding limitations.

### LLM Provider Diagnostics (Phase 4)
- `GET /api/llm/providers` — Lists supported LLM providers (`gemini`, `ollama`), configuration state, selected model, availability, and safe error details (never exposes API keys or tokens).
- `GET /api/llm/health` — Returns health diagnostics for the active configured provider (`LLM_PROVIDER`) without making billable generation calls.

See [docs/llm.md](docs/llm.md) for Gemini/Ollama setup, free-tier quota notes, and provider switching.

### Tasks & LangGraph Planning (Phase 5)
- `POST /api/tasks` — Submits `{"repository_id": int, "issue_description": str}`, executes the read-only LangGraph workflow (`repository_analyzer` → `issue_understanding` → `planning_agent`), persists the result in SQLite, and returns `{"execution_id": str, "status": str}` (`201 Created`, `404` missing repository, `422` validation error).
- `GET /api/tasks/{execution_id}` — Returns execution status, current node, retrieved code references, issue analysis, acceptance criteria, implementation plan, errors, and timestamps (`404` if not found).
- `GET /api/tasks/{execution_id}/changes` — Returns recorded `file_changes`, `patch_status`, `workspace_path`, and `change_summary`.
- `GET /api/tasks/{execution_id}/diff` — Returns the combined unified diff for changed files.
- `POST /api/tasks/{execution_id}/apply` — Re-validates and atomically applies stored or explicit patches strictly inside the task's isolated workspace (`409` conflict, `400` unsafe path/validation failure).
- `POST /api/tasks/{execution_id}/test` — Executes allowlisted tests inside a disposable, hardened Docker container (`200`, `404` missing task, `409` concurrent execution).
- `GET /api/tasks/{execution_id}/test-runs` — Lists persisted sandbox test runs for a task (newest first).
- `GET /api/tasks/{execution_id}/test-runs/{test_run_id}` — Returns bounded stdout/stderr, exit code, status, and duration for a single test run.
- `GET /api/tasks/{execution_id}/debug-history` — Returns persisted bounded debugging attempts and root-cause analyses.
- `GET /api/tasks/{execution_id}/review` — Returns the independent read-only code review verdict and findings.
- `GET /api/tasks/{execution_id}/report` — Returns the consolidated final execution report.
- `GET /api/tasks/{execution_id}/approval` — Presents the evidence package, diff SHA-256, blocking reasons, and approval history.
- `POST /api/tasks/{execution_id}/approval` — Authenticated (`X-Approval-Token` or `Bearer`) human approval/changes-requested decision bound to exact diff hash.
- `POST /api/tasks/{execution_id}/reject` — Authenticated human rejection stopping Git/PR operations.
- `POST /api/tasks/{execution_id}/pull-request` — Authenticated branch creation, commit, push, and idempotent draft GitHub PR creation (requires valid approval).
- `GET /api/tasks/{execution_id}/pull-request` — Retrieves the persisted PR record for a task.
- `GET /api/pull-requests` — Lists all persisted pull requests.

See [docs/architecture.md](docs/architecture.md) for graph topology, state schema, and conditional routing.

## Project Layout

```text
devpilot-ai/
  backend/
    app/
      api/            # FastAPI routers
      agents/         # LangGraph nodes, prompts, routers
      models/         # Pydantic & model gateway schemas
      tools/          # Agent tools
      retrieval/      # Tree-sitter, BM25, FAISS indexing
      sandbox/        # Docker execution policy & runner
      database/       # SQLAlchemy models & session
      services/       # Core services
      observability/  # Logging & metrics
    tests/            # Automated pytest suite
    workspaces/       # Cloned target repositories (gitignored)
    requirements.txt
  frontend/           # Next.js dashboard (Phase 10)
  infrastructure/     # Docker & scripts
  evals/              # 40-task benchmark & runner (Phase 11)
  docs/               # Architecture, security, setup, evaluation docs
  .env.example
  .gitignore
  README.md
```

## Zero-Cost Constraints & Quotas

All components target ₹0 expenditure. External free-tier quotas (Gemini API free tier, GitHub REST API rate limits, Vercel Hobby) must be monitored and are never assumed unlimited.
