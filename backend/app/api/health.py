import platform
import shutil
import sys
from datetime import datetime, timezone

from fastapi import APIRouter
from pydantic import BaseModel

from app.config import get_settings

router = APIRouter(prefix="/api", tags=["health"])


class ToolAvailability(BaseModel):
    git: bool
    docker: bool
    ollama: bool


class HealthResponse(BaseModel):
    status: str
    service: str
    version: str
    environment: str
    timestamp: str
    python_version: str
    platform: str
    tools: ToolAvailability


@router.get("/health", response_model=HealthResponse)
def health_check() -> HealthResponse:
    """Return service health, runtime metadata, and CLI tool availability."""
    settings = get_settings()
    return HealthResponse(
        status="ok",
        service=settings.app_name,
        version=settings.api_version,
        environment=settings.app_env,
        timestamp=datetime.now(timezone.utc).isoformat(),
        python_version=sys.version.split()[0],
        platform=f"{platform.system()} {platform.machine()}",
        tools=ToolAvailability(
            git=shutil.which("git") is not None,
            docker=shutil.which("docker") is not None,
            ollama=shutil.which("ollama") is not None,
        ),
    )
