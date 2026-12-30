import hashlib
import logging
import os
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.config import Settings
from app.database.models import CodeChunk, IndexedFile, Repository
from app.models.retrieval import (
    IndexRunResponse,
    IndexStatusResponse,
    SearchRequest,
    SearchResponse,
    SearchResultItem,
)
from app.retrieval.bm25_index import build_chunk_index_text, search_bm25
from app.retrieval.embeddings import create_embedding_provider
from app.retrieval.faiss_index import (
    delete_repo_faiss_index,
    save_repo_faiss_index,
    search_faiss,
)
from app.retrieval.hybrid import reciprocal_rank_fusion
from app.retrieval.parser import PARSE_EXTENSION_MAP, parse_source_file
from app.services.repository_service import (
    EXCLUDED_DIRS,
    _is_binary_file,
    _is_sensitive_file,
)

logger = logging.getLogger(__name__)

# Strict single-index lock to protect unified RAM on Apple Silicon 8 GB Macs.
_INDEX_LOCK = threading.Lock()


class IndexingError(Exception):
    """Base error for repository indexing lifecycle failures."""


class IndexInProgressError(IndexingError):
    """Raised when another indexing operation is already running."""


class RepositoryNotIndexedError(IndexingError):
    """Raised when search is requested for a repository that has not been indexed."""


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(65536), b""):
            digest.update(block)
    return digest.hexdigest()


def _iter_indexable_files(
    repo_root: Path,
    max_file_size_kb: int,
) -> list[tuple[Path, str, str]]:
    """Incrementally discover supported, non-excluded source files."""
    max_bytes = max_file_size_kb * 1024
    discovered: list[tuple[Path, str, str]] = []

    for dirpath, dirnames, filenames in os.walk(repo_root, followlinks=False):
        dirnames[:] = sorted(d for d in dirnames if d not in EXCLUDED_DIRS)
        current = Path(dirpath)
        for fname in sorted(filenames):
            if _is_sensitive_file(fname):
                continue
            fpath = current / fname
            if fpath.is_symlink() or not fpath.is_file():
                continue
            lang = PARSE_EXTENSION_MAP.get(fpath.suffix.lower())
            if lang is None:
                continue
            try:
                if fpath.stat().st_size > max_bytes:
                    continue
            except OSError:
                continue
            if _is_binary_file(fpath):
                continue
            rel = fpath.relative_to(repo_root).as_posix()
            discovered.append((fpath, rel, lang))

    return discovered


def cleanup_repository_index(db: Session, repository_id: int, settings: Settings) -> None:
    """Remove all indexed chunks, file records, and FAISS artifacts for a repository."""
    db.execute(delete(CodeChunk).where(CodeChunk.repository_id == repository_id))
    db.execute(delete(IndexedFile).where(IndexedFile.repository_id == repository_id))
    delete_repo_faiss_index(settings.index_dir, repository_id)

    repo = db.get(Repository, repository_id)
    if repo is not None:
        repo.index_status = "not_indexed"
        repo.index_error = None
        repo.indexed_files_count = 0
        repo.indexed_chunks_count = 0
        repo.last_indexed_at = None
    db.commit()


def get_index_status(repo: Repository) -> IndexStatusResponse:
    """Build structured index status response from a Repository ORM row."""
    return IndexStatusResponse(
        repository_id=repo.id,
        index_status=repo.index_status,
        index_error=repo.index_error,
        indexed_files_count=repo.indexed_files_count,
        indexed_chunks_count=repo.indexed_chunks_count,
        embedding_provider=repo.index_embedding_provider,
        embedding_model=repo.index_embedding_model,
        last_indexed_at=repo.last_indexed_at,
    )


def index_repository(
    db: Session,
    repo: Repository,
    settings: Settings,
    force_reindex: bool = False,
) -> IndexRunResponse:
    """Parse, chunk, persist, and index a repository using incremental change detection."""
    if not _INDEX_LOCK.acquire(blocking=False):
        raise IndexInProgressError(
            "Another repository indexing operation is already in progress. Please retry shortly."
        )

    started = time.perf_counter()
    try:
        repo_root = Path(repo.local_path).resolve()
        if not repo_root.exists() or not repo_root.is_dir():
            raise IndexingError(f"Repository workspace path does not exist: {repo.local_path}")

        provider = create_embedding_provider(settings)

        repo.index_status = "indexing"
        repo.index_error = None
        db.commit()

        existing_files: dict[str, IndexedFile] = {}
        if force_reindex:
            db.execute(delete(CodeChunk).where(CodeChunk.repository_id == repo.id))
            db.execute(delete(IndexedFile).where(IndexedFile.repository_id == repo.id))
            delete_repo_faiss_index(settings.index_dir, repo.id)
            db.commit()
        else:
            rows = db.execute(
                select(IndexedFile).where(IndexedFile.repository_id == repo.id)
            ).scalars().all()
            existing_files = {row.file_path: row for row in rows}

        discovered = _iter_indexable_files(repo_root, settings.max_file_size_kb)
        current_paths = {rel for _, rel, _ in discovered}

        # Remove stale files that no longer exist on disk.
        removed_paths = set(existing_files.keys()) - current_paths
        for rel in removed_paths:
            db.execute(
                delete(CodeChunk).where(
                    CodeChunk.repository_id == repo.id,
                    CodeChunk.file_path == rel,
                )
            )
            db.delete(existing_files[rel])

        added_files = 0
        modified_files = 0
        unchanged_files = 0
        parse_errors = 0

        for abs_path, rel_path, language in discovered:
            try:
                file_hash = _sha256_file(abs_path)
            except OSError:
                parse_errors += 1
                continue

            existing = existing_files.get(rel_path)
            if existing is not None and existing.sha256 == file_hash and not force_reindex:
                unchanged_files += 1
                continue

            parsed = parse_source_file(
                abs_path=abs_path,
                rel_path=rel_path,
                language=language,
                max_chunk_lines=settings.max_chunk_lines,
                overlap_lines=settings.chunk_overlap_lines,
            )
            if parsed.parse_error:
                parse_errors += 1

            if existing is None:
                added_files += 1
                db.add(
                    IndexedFile(
                        repository_id=repo.id,
                        file_path=rel_path,
                        language=language,
                        sha256=parsed.sha256,
                        size_bytes=parsed.size_bytes,
                        parse_error=parsed.parse_error,
                        imports=parsed.imports,
                    )
                )
            else:
                modified_files += 1
                db.execute(
                    delete(CodeChunk).where(
                        CodeChunk.repository_id == repo.id,
                        CodeChunk.file_path == rel_path,
                    )
                )
                existing.language = language
                existing.sha256 = parsed.sha256
                existing.size_bytes = parsed.size_bytes
                existing.parse_error = parsed.parse_error
                existing.imports = parsed.imports

            for chunk in parsed.chunks:
                db.add(
                    CodeChunk(
                        repository_id=repo.id,
                        file_path=chunk.file_path,
                        language=chunk.language,
                        symbol_name=chunk.symbol_name,
                        symbol_type=chunk.symbol_type,
                        parent_symbol=chunk.parent_symbol,
                        signature=chunk.signature,
                        docstring=chunk.docstring,
                        start_line=chunk.start_line,
                        end_line=chunk.end_line,
                        content_hash=chunk.content_hash,
                        source_code=chunk.source_code,
                    )
                )

        db.commit()

        # Rebuild FAISS index cleanly from active SQLite chunks so stale vectors cannot remain.
        all_chunks = list(
            db.execute(
                select(CodeChunk)
                .where(CodeChunk.repository_id == repo.id)
                .order_by(CodeChunk.id.asc())
            ).scalars().all()
        )
        chunk_ids = [c.id for c in all_chunks]
        texts = [build_chunk_index_text(c) for c in all_chunks]
        save_repo_faiss_index(
            base_index_dir=settings.index_dir,
            repository_id=repo.id,
            chunk_ids=chunk_ids,
            texts=texts,
            provider=provider,
        )

        repo.index_status = "indexed"
        repo.index_error = None
        repo.indexed_files_count = len(discovered)
        repo.indexed_chunks_count = len(all_chunks)
        repo.index_embedding_provider = provider.provider_name
        repo.index_embedding_model = provider.model_name
        repo.last_indexed_at = datetime.now(timezone.utc)
        db.commit()
        db.refresh(repo)

        duration_ms = round((time.perf_counter() - started) * 1000.0, 2)
        logger.info(
            "Indexed repo %s: files=%s chunks=%s added=%s modified=%s removed=%s unchanged=%s errors=%s (%.1fms)",
            repo.id,
            repo.indexed_files_count,
            repo.indexed_chunks_count,
            added_files,
            modified_files,
            len(removed_paths),
            unchanged_files,
            parse_errors,
            duration_ms,
        )

        return IndexRunResponse(
            repository_id=repo.id,
            index_status=repo.index_status,
            index_error=repo.index_error,
            indexed_files_count=repo.indexed_files_count,
            indexed_chunks_count=repo.indexed_chunks_count,
            embedding_provider=repo.index_embedding_provider,
            embedding_model=repo.index_embedding_model,
            last_indexed_at=repo.last_indexed_at,
            added_files=added_files,
            modified_files=modified_files,
            removed_files=len(removed_paths),
            unchanged_files=unchanged_files,
            parse_errors=parse_errors,
            duration_ms=duration_ms,
        )
    except Exception as exc:
        db.rollback()
        try:
            repo.index_status = "failed"
            repo.index_error = str(exc)[:1000]
            db.commit()
        except Exception:
            db.rollback()
        if isinstance(exc, IndexingError):
            raise
        raise IndexingError(f"Repository indexing failed: {exc}") from exc
    finally:
        _INDEX_LOCK.release()


def search_repository(
    db: Session,
    repo: Repository,
    request: SearchRequest,
    settings: Settings,
) -> SearchResponse:
    """Execute BM25, FAISS vector, or RRF hybrid retrieval scoped to a single repository."""
    if repo.index_status != "indexed":
        raise RepositoryNotIndexedError(
            f"Repository {repo.id} is not indexed (status='{repo.index_status}'). Run /index first."
        )

    stmt = select(CodeChunk).where(CodeChunk.repository_id == repo.id)
    if request.language:
        stmt = stmt.where(CodeChunk.language.ilike(request.language.strip()))

    chunks = list(db.execute(stmt).scalars().all())

    if request.file_path:
        path_filter = request.file_path.strip().lower()
        chunks = [c for c in chunks if path_filter in c.file_path.lower()]

    if not chunks:
        return SearchResponse(
            repository_id=repo.id,
            query=request.query,
            mode=request.mode,
            total_results=0,
            results=[],
        )

    chunk_map = {c.id: c for c in chunks}
    allowed_ids = set(chunk_map.keys()) if (request.language or request.file_path) else None
    results: list[SearchResultItem] = []

    if request.mode == "bm25":
        hits = search_bm25(chunks, request.query, top_k=request.top_k)
        for hit in hits:
            c = chunk_map[hit.chunk_id]
            results.append(
                SearchResultItem(
                    chunk_id=c.id,
                    repository_id=c.repository_id,
                    file_path=c.file_path,
                    language=c.language,
                    symbol_name=c.symbol_name,
                    symbol_type=c.symbol_type,
                    parent_symbol=c.parent_symbol,
                    signature=c.signature,
                    start_line=c.start_line,
                    end_line=c.end_line,
                    score=round(hit.score, 6),
                    retrieval_method="bm25",
                    bm25_rank=hit.rank,
                    source_code=c.source_code,
                )
            )
    elif request.mode == "vector":
        provider = create_embedding_provider(settings)
        hits = search_faiss(
            base_index_dir=settings.index_dir,
            repository_id=repo.id,
            query=request.query,
            provider=provider,
            top_k=request.top_k,
            allowed_chunk_ids=allowed_ids,
        )
        for hit in hits:
            c = chunk_map.get(hit.chunk_id)
            if c is None:
                continue
            results.append(
                SearchResultItem(
                    chunk_id=c.id,
                    repository_id=c.repository_id,
                    file_path=c.file_path,
                    language=c.language,
                    symbol_name=c.symbol_name,
                    symbol_type=c.symbol_type,
                    parent_symbol=c.parent_symbol,
                    signature=c.signature,
                    start_line=c.start_line,
                    end_line=c.end_line,
                    score=round(hit.score, 6),
                    retrieval_method="vector",
                    vector_rank=hit.rank,
                    source_code=c.source_code,
                )
            )
    else:
        provider = create_embedding_provider(settings)
        candidate_k = max(request.top_k * 2, 20)
        bm25_hits = search_bm25(chunks, request.query, top_k=candidate_k)
        vector_hits = search_faiss(
            base_index_dir=settings.index_dir,
            repository_id=repo.id,
            query=request.query,
            provider=provider,
            top_k=candidate_k,
            allowed_chunk_ids=allowed_ids,
        )
        fused = reciprocal_rank_fusion(
            bm25_hits=bm25_hits,
            vector_hits=vector_hits,
            rrf_k=settings.rrf_k,
            top_k=request.top_k,
        )
        for item in fused:
            c = chunk_map.get(item.chunk_id)
            if c is None:
                continue
            results.append(
                SearchResultItem(
                    chunk_id=c.id,
                    repository_id=c.repository_id,
                    file_path=c.file_path,
                    language=c.language,
                    symbol_name=c.symbol_name,
                    symbol_type=c.symbol_type,
                    parent_symbol=c.parent_symbol,
                    signature=c.signature,
                    start_line=c.start_line,
                    end_line=c.end_line,
                    score=round(item.score, 6),
                    retrieval_method="hybrid",
                    bm25_rank=item.bm25_rank,
                    vector_rank=item.vector_rank,
                    source_code=c.source_code,
                )
            )

    return SearchResponse(
        repository_id=repo.id,
        query=request.query,
        mode=request.mode,
        total_results=len(results),
        results=results,
    )
