from collections import defaultdict, deque
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
import hmac
import logging
import time

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.api.approvals import router as approvals_router
from app.api.health import router as health_router
from app.api.llm import router as llm_router
from app.api.metrics import router as metrics_router
from app.api.repositories import router as repositories_router
from app.api.retrieval import router as retrieval_router
from app.api.tasks import router as tasks_router
from app.config import get_settings
from app.database.session import init_db
from app.observability.tracing import set_correlation_id


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    init_db()
    yield


def _extract_backend_token(request: Request) -> str:
    header_tok = (request.headers.get("X-Backend-Token") or "").strip()
    if header_tok:
        return header_tok
    auth_header = (request.headers.get("Authorization") or "").strip()
    if auth_header.lower().startswith("bearer "):
        return auth_header[7:].strip()
    return ""


def create_app() -> FastAPI:
    """Create and configure the DevPilot AI FastAPI application."""
    settings = get_settings()
    is_prod = settings.app_env.strip().lower() == "production"

    logging.basicConfig(
        level=logging.DEBUG if settings.app_debug else logging.INFO,
        format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    )

    app = FastAPI(
        title=settings.app_name,
        version=settings.api_version,
        description="Autonomous AI Software Engineer backend API.",
        docs_url=None if is_prod else "/docs",
        redoc_url=None if is_prod else "/redoc",
        openapi_url=None if is_prod else "/openapi.json",
        lifespan=lifespan,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origin_list,
        allow_credentials=True,
        allow_methods=["GET", "POST", "OPTIONS"],
        allow_headers=[
            "Content-Type",
            "Authorization",
            "X-Backend-Token",
            "X-Approval-Token",
            "X-Correlation-ID",
            "Last-Event-ID",
        ],
    )

    # Lightweight in-memory sliding-window rate limiter (zero external infra).
    rate_buckets: dict[str, deque[float]] = defaultdict(deque)

    @app.middleware("http")
    async def security_and_tracing_middleware(request: Request, call_next):
        cid = set_correlation_id(request.headers.get("X-Correlation-ID"))
        current_settings = get_settings()

        # 1. Request body size limit (Content-Length check).
        content_length = request.headers.get("content-length")
        if content_length is not None:
            try:
                if int(content_length) > current_settings.max_request_body_bytes:
                    resp = JSONResponse(
                        status_code=413,
                        content={"detail": "Request body exceeds maximum allowed size."},
                    )
                    resp.headers["X-Correlation-ID"] = cid
                    return resp
            except ValueError:
                pass

        # 2. Backend API token auth (enforced when BACKEND_API_TOKEN is set or BACKEND_AUTH_REQUIRED=true).
        if request.url.path.startswith("/api/") and request.method != "OPTIONS":
            expected_token = (current_settings.backend_api_token or "").strip()
            auth_required = bool(expected_token) or current_settings.backend_auth_required
            if auth_required:
                if not expected_token:
                    resp = JSONResponse(
                        status_code=401,
                        content={
                            "detail": "BACKEND_AUTH_REQUIRED is enabled but BACKEND_API_TOKEN is not configured."
                        },
                    )
                    resp.headers["X-Correlation-ID"] = cid
                    return resp
                provided_token = _extract_backend_token(request)
                if not provided_token or not hmac.compare_digest(provided_token, expected_token):
                    resp = JSONResponse(
                        status_code=401,
                        content={"detail": "Invalid or missing backend authentication token."},
                    )
                    resp.headers["X-Correlation-ID"] = cid
                    return resp

        # 3. Lightweight per-client rate limiting.
        limit = current_settings.rate_limit_per_minute
        if limit > 0 and request.url.path.startswith("/api/"):
            now = time.monotonic()
            client_key = request.headers.get("CF-Connecting-IP") or (
                request.client.host if request.client else "unknown"
            )
            bucket = rate_buckets[client_key]
            cutoff = now - 60.0
            while bucket and bucket[0] < cutoff:
                bucket.popleft()
            if len(bucket) >= limit:
                resp = JSONResponse(
                    status_code=429,
                    content={"detail": "Rate limit exceeded. Please retry shortly."},
                )
                resp.headers["X-Correlation-ID"] = cid
                resp.headers["Retry-After"] = "60"
                return resp
            bucket.append(now)

        response = await call_next(request)
        response.headers["X-Correlation-ID"] = cid
        return response

    app.include_router(approvals_router)
    app.include_router(health_router)
    app.include_router(llm_router)
    app.include_router(metrics_router)
    app.include_router(repositories_router)
    app.include_router(retrieval_router)
    app.include_router(tasks_router)
    return app


app = create_app()
