# Production Security Hardening (Phase 12)

## Single-Operator Security Model

This deployment is designed for a **single authorized operator** running the backend locally on macOS. It is **not** a public multi-tenant service. Do not expose the dashboard or tunnel to anonymous public users.

## Controls Implemented in Phase 12

1. **Server-side API proxy (`frontend/app/api/proxy/[...path]/route.ts`):**
   - Browser never holds `BACKEND_API_TOKEN`, `APPROVAL_API_TOKEN`, `GEMINI_API_KEY`, `GITHUB_TOKEN`, or the tunnel URL.
   - Explicit regex allowlist of permitted paths and HTTP methods; rejects `..`, backslashes, and unlisted routes with HTTP `403`.
   - SSE streams pass through unbuffered without exposing tokens.
2. **Backend authentication (`backend/app/main.py`):**
   - When `BACKEND_API_TOKEN` is set (or `BACKEND_AUTH_REQUIRED=true`), **every** `/api/*` request requires a matching `X-Backend-Token` or `Authorization: Bearer` header verified via `hmac.compare_digest`.
   - Fails closed (`401`) if `BACKEND_AUTH_REQUIRED=true` and token is unset.
   - OpenAPI/Swagger (`/docs`, `/redoc`, `/openapi.json`) disabled when `APP_ENV=production`.
3. **Request size & rate limits:**
   - Rejects requests exceeding `MAX_REQUEST_BODY_BYTES` (default 2 MB) with HTTP `413`.
   - Lightweight per-client sliding-window rate limiter (`RATE_LIMIT_PER_MINUTE=120`) returning HTTP `429` with `Retry-After: 60`.
4. **Restricted CORS:**
   - Only explicitly listed `CORS_ORIGINS`, methods `GET, POST, OPTIONS`, and explicit auth/tracing headers are allowed.
5. **Network exposure:**
   - FastAPI binds strictly to `127.0.0.1` (`infrastructure/scripts/start_backend.sh`).
   - Ollama (`11434`) and Docker socket are never exposed via Cloudflare Tunnel.

## Residual Risks

- **No multi-user RBAC / login UI:** Anyone who can access the deployed Vercel URL can act through the server-side proxy using the configured operator tokens. **Enable Vercel Deployment Protection** or add user authentication before sharing the URL.
- **Docker sandbox:** Containers share the Linux VM kernel and are defense-in-depth, not a perfect boundary against hostile code.
- **Quick Tunnel URL rotation & availability:** Temporary `*.trycloudflare.com` URLs change on restart and have no SLA.
- **In-memory rate limiter:** Resets when the backend restarts (acceptable for single-process local execution).
