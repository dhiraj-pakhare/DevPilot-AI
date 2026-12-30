import logging

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database.models import Repository
from app.database.session import get_db
from app.models.repository import (
    RepositoryConnectRequest,
    RepositoryDetailResponse,
    RepositorySummaryResponse,
)
from app.services.repository_service import (
    CloneInProgressError,
    DuplicateRepositoryError,
    InvalidRepositoryURLError,
    RepositoryCloneError,
    RepositoryLimitError,
    UnsafePathError,
    clone_and_inspect_repository,
    parse_github_url,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/repositories", tags=["repositories"])


@router.post(
    "/connect",
    response_model=RepositoryDetailResponse,
    status_code=status.HTTP_201_CREATED,
)
def connect_repository(
    payload: RepositoryConnectRequest,
    db: Session = Depends(get_db),
) -> Repository:
    """Validate, clone, inspect, and persist a public GitHub repository."""
    settings = get_settings()

    try:
        parsed = parse_github_url(payload.url)
    except InvalidRepositoryURLError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    existing = db.execute(
        select(Repository).where(Repository.url == parsed.canonical_url)
    ).scalar_one_or_none()
    if existing is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Repository '{parsed.canonical_url}' is already connected (id={existing.id}).",
        )

    try:
        target_path, branch, commit_sha, inspection = clone_and_inspect_repository(parsed, settings)
    except DuplicateRepositoryError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except CloneInProgressError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except UnsafePathError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except RepositoryLimitError as exc:
        raise HTTPException(status_code=status.HTTP_413_CONTENT_TOO_LARGE, detail=str(exc)) from exc
    except RepositoryCloneError as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc

    repo = Repository(
        url=parsed.canonical_url,
        owner=parsed.owner,
        name=parsed.name,
        local_path=str(target_path),
        default_branch=branch,
        commit_sha=commit_sha,
        status="ready",
        total_files=inspection.total_files,
        total_size_bytes=inspection.total_size_bytes,
        skipped_files_count=inspection.skipped_files_count,
        skipped_files_summary=inspection.skipped_files_summary,
        languages=inspection.languages,
        primary_language=inspection.primary_language,
        directory_tree=inspection.directory_tree,
    )
    db.add(repo)
    db.commit()
    db.refresh(repo)

    logger.info(
        "Connected repository %s/%s (id=%s, files=%s, primary_language=%s)",
        repo.owner,
        repo.name,
        repo.id,
        repo.total_files,
        repo.primary_language,
    )
    return repo


@router.get("", response_model=list[RepositorySummaryResponse])
def list_repositories(db: Session = Depends(get_db)) -> list[Repository]:
    """List all connected repositories ordered by most recently connected."""
    result = db.execute(select(Repository).order_by(Repository.created_at.desc()))
    return list(result.scalars().all())


@router.get("/{repository_id}", response_model=RepositoryDetailResponse)
def get_repository(repository_id: int, db: Session = Depends(get_db)) -> Repository:
    """Retrieve full metadata and directory tree for a connected repository."""
    repo = db.get(Repository, repository_id)
    if repo is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Repository with id {repository_id} not found.",
        )
    return repo
