from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database.models import Repository
from app.database.session import get_db
from app.models.retrieval import (
    IndexRequest,
    IndexRunResponse,
    IndexStatusResponse,
    SearchRequest,
    SearchResponse,
)
from app.services.indexing_service import (
    IndexInProgressError,
    IndexingError,
    RepositoryNotIndexedError,
    get_index_status,
    index_repository,
    search_repository,
)

router = APIRouter(prefix="/api/repositories", tags=["retrieval"])


def _get_repo_or_404(db: Session, repository_id: int) -> Repository:
    repo = db.get(Repository, repository_id)
    if repo is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Repository with id {repository_id} not found.",
        )
    return repo


@router.post("/{repository_id}/index", response_model=IndexRunResponse)
def trigger_repository_index(
    repository_id: int,
    payload: IndexRequest | None = None,
    db: Session = Depends(get_db),
) -> IndexRunResponse:
    """Parse, chunk, and index a connected repository (incremental by default)."""
    repo = _get_repo_or_404(db, repository_id)
    settings = get_settings()
    force = payload.force_reindex if payload is not None else False

    try:
        return index_repository(db=db, repo=repo, settings=settings, force_reindex=force)
    except IndexInProgressError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except IndexingError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(exc),
        ) from exc


@router.get("/{repository_id}/index-status", response_model=IndexStatusResponse)
def read_repository_index_status(
    repository_id: int,
    db: Session = Depends(get_db),
) -> IndexStatusResponse:
    """Return indexing status and chunk counts for a connected repository."""
    repo = _get_repo_or_404(db, repository_id)
    return get_index_status(repo)


@router.post("/{repository_id}/search", response_model=SearchResponse)
def search_repository_code(
    repository_id: int,
    payload: SearchRequest,
    db: Session = Depends(get_db),
) -> SearchResponse:
    """Search indexed code chunks via hybrid (RRF), BM25, or FAISS vector retrieval."""
    repo = _get_repo_or_404(db, repository_id)
    settings = get_settings()

    try:
        return search_repository(db=db, repo=repo, request=payload, settings=settings)
    except RepositoryNotIndexedError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
