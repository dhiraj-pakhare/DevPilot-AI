from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class RepositoryConnectRequest(BaseModel):
    """Request body for connecting a public GitHub repository."""

    url: str = Field(..., min_length=1, max_length=512, description="Public GitHub HTTPS repository URL")


class RepositorySummaryResponse(BaseModel):
    """Lightweight repository representation for list views."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    url: str
    owner: str
    name: str
    default_branch: str | None
    commit_sha: str | None
    status: str
    primary_language: str | None
    languages: dict[str, int]
    total_files: int
    total_size_bytes: int
    skipped_files_count: int
    created_at: datetime
    updated_at: datetime


class RepositoryDetailResponse(RepositorySummaryResponse):
    """Detailed repository representation including directory tree metadata."""

    local_path: str
    error_message: str | None
    skipped_files_summary: dict[str, int]
    directory_tree: dict[str, Any]
