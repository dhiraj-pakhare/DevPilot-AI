# Hybrid Deployment Guide (Phase 12)

## Architecture

DevPilot AI uses a **zero-cost hybrid deployment** where the public UI runs on Vercel Hobby and the execution engine runs locally on your Apple Silicon MacBook Air (8 GB unified RAM):

```text
Browser (User)
  │  (same-origin HTTPS, no secrets in browser JS)
  ▼
Vercel Hobby (Next.js 15 App Router)
  ├── Server-side proxy: /api/proxy/[...path]  (injects X-Backend-Token)
  └── Server-side approval routes: /api/tasks/[id]/{approval,reject,pull-request}
        (injects X-Backend-Token + X-Approval-Token)
  │  (HTTPS via Cloudflare Tunnel)
  ▼
Cloudflare Tunnel (exposes ONLY 127.0.0.1:8000)
  ▼
Local MacBook Air (FastAPI + LangGraph + SQLite + Docker Sandbox)
  ├── Gemini API (default) or optional native Ollama (127.0.0.1:11434, NOT exposed)
  └── Disposable Docker containers (read-only mount, network disabled, 1 GB RAM / 1 CPU)
```

> **Operating constraint:** Your Mac must remain powered on, awake, and connected to the internet for backend functionality. This is a hybrid deployment, **not** a fully cloud-hosted agent.

## Local Startup Procedure

1. Copy `.env.example` to `.env` (if not already present) and generate strong random tokens:
   ```bash
   python3 -c "import secrets; print(secrets.token_urlsafe(32))"
   ```
   Set `BACKEND_API_TOKEN` and `APPROVAL_API_TOKEN` in `.env` (use two distinct values).
2. Start the backend bound strictly to loopback:
   ```bash
   ./infrastructure/scripts/start_backend.sh
   ```
3. Verify health before starting the tunnel or frontend:
   ```bash
   BACKEND_API_TOKEN="<your-token>" ./infrastructure/scripts/check_backend.sh
   ```
4. Start the Cloudflare Quick Tunnel (see [cloudflare-tunnel.md](cloudflare-tunnel.md)):
   ```bash
   ./infrastructure/scripts/start_tunnel.sh
   ```
5. Configure server-side environment variables in Vercel (see [vercel.md](vercel.md)).

## Safe Shutdown

1. Stop `cloudflared` (`Ctrl+C`) to close external access immediately.
2. Stop the FastAPI server (`Ctrl+C`).
3. Confirm no stray disposable containers remain (`docker ps --filter "name=devpilot-test-"`).

## Deployment Smoke-Test Checklist

Status legend: **Passed** (genuinely executed), **Failed**, **Blocked** (missing creds/service/CLI), **Not tested**.

| # | Check | Status | Notes |
| --- | --- | --- | --- |
| 1 | Vercel frontend loads | Not tested | No live Vercel deployment requested in this session |
| 2 | Frontend communicates with backend via `/api/proxy` | Passed (unit) | Verified via Vitest allowlist tests and Next.js build |
| 3 | Unauthorized backend requests rejected (`401`) | Passed | Verified by `test_deployment_security.py` |
| 4 | Authenticated health check succeeds (`200`) | Passed | Verified by `test_deployment_security.py` |
| 5 | Repository connection works | Passed (mocked) | Live GitHub clone blocked/not run |
| 6 | Repository indexing works | Passed | Verified on temp fixtures |
| 7 | Hybrid retrieval returns relevant results | Passed | Verified on temp fixtures |
| 8 | Task creation works | Passed (mocked) | Live LLM run blocked (no `GEMINI_API_KEY`) |
| 9 | SSE updates appear through proxy | Passed (build/code) | End-to-end tunnel streaming not yet run live |
| 10 | Agent planning with live LLM | Blocked | No `GEMINI_API_KEY` or running Ollama with model |
| 11 | Isolated workspace edits generated | Passed (mocked) | Verified by Phase 6 test suite |
| 12 | Docker test execution works | Blocked | Sandbox denies `/var/run/docker.sock` |
| 13 | Debugging and code review work | Passed (mocked) | Verified by Phase 8 test suite |
| 14 | Approval requires valid token | Passed | Verified by Phase 9 & 12 tests |
| 15 | GitHub PR creation against live test repo | Blocked | No `GITHUB_TOKEN` or test repo configured |
