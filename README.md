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

**Phase 1 — Foundation & Health Check** (in progress/complete upon verification)
- Monorepo structure initialized
- Python 3.12 virtual environment (`backend/.venv`)
- Minimal Phase 1 FastAPI application with `GET /api/health`
- Unit/integration tests for health endpoint and config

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
