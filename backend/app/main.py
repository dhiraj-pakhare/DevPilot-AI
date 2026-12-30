from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
import logging

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware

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


def create_app() -> FastAPI:
    """Create and configure the DevPilot AI FastAPI application."""
    settings = get_settings()

    logging.basicConfig(
        level=logging.DEBUG if settings.app_debug else logging.INFO,
        format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    )

    app = FastAPI(
        title=settings.app_name,
        version=settings.api_version,
        description="Autonomous AI Software Engineer backend API.",
        docs_url="/docs",
        redoc_url="/redoc",
        lifespan=lifespan,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origin_list,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.middleware("http")
    async def correlation_id_middleware(request: Request, call_next):
        cid = set_correlation_id(request.headers.get("X-Correlation-ID"))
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
