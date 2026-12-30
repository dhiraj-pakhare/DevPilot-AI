import json
import logging
import shutil
from pathlib import Path

import faiss
import numpy as np

from app.retrieval.bm25_index import RankedHit
from app.retrieval.embeddings import EmbeddingProvider

logger = logging.getLogger(__name__)


def repo_index_dir(base_index_dir: str | Path, repository_id: int) -> Path:
    """Return the local directory storing FAISS index artifacts for a repository."""
    return Path(base_index_dir).resolve() / f"repo_{repository_id}"


def _index_paths(base_index_dir: str | Path, repository_id: int) -> tuple[Path, Path, Path]:
    directory = repo_index_dir(base_index_dir, repository_id)
    return directory / "chunks.faiss", directory / "chunk_ids.json", directory / "meta.json"


def delete_repo_faiss_index(base_index_dir: str | Path, repository_id: int) -> None:
    """Remove persisted FAISS index files for a repository."""
    directory = repo_index_dir(base_index_dir, repository_id)
    if directory.exists():
        shutil.rmtree(directory, ignore_errors=True)


def save_repo_faiss_index(
    base_index_dir: str | Path,
    repository_id: int,
    chunk_ids: list[int],
    texts: list[str],
    provider: EmbeddingProvider,
    batch_size: int = 64,
) -> int:
    """Embed texts incrementally in small batches and persist a FAISS IndexFlatIP index."""
    directory = repo_index_dir(base_index_dir, repository_id)
    directory.mkdir(parents=True, exist_ok=True)
    index_path, ids_path, meta_path = _index_paths(base_index_dir, repository_id)

    index = faiss.IndexFlatIP(provider.dimension)

    for start in range(0, len(texts), batch_size):
        batch_texts = texts[start : start + batch_size]
        vectors = provider.embed(batch_texts)
        if vectors.size > 0:
            index.add(np.ascontiguousarray(vectors, dtype=np.float32))

    # Write atomically via temp files to avoid corrupt indexes on interruption.
    tmp_index = index_path.with_suffix(".faiss.tmp")
    tmp_ids = ids_path.with_suffix(".json.tmp")
    tmp_meta = meta_path.with_suffix(".json.tmp")

    faiss.write_index(index, str(tmp_index))
    tmp_ids.write_text(json.dumps(chunk_ids), encoding="utf-8")
    tmp_meta.write_text(
        json.dumps(
            {
                "repository_id": repository_id,
                "provider": provider.provider_name,
                "model": provider.model_name,
                "dimension": provider.dimension,
                "vector_count": len(chunk_ids),
            }
        ),
        encoding="utf-8",
    )

    tmp_index.replace(index_path)
    tmp_ids.replace(ids_path)
    tmp_meta.replace(meta_path)
    return len(chunk_ids)


def search_faiss(
    base_index_dir: str | Path,
    repository_id: int,
    query: str,
    provider: EmbeddingProvider,
    top_k: int = 10,
    allowed_chunk_ids: set[int] | None = None,
) -> list[RankedHit]:
    """Query a repository's persisted FAISS index with optional chunk-ID filtering."""
    index_path, ids_path, meta_path = _index_paths(base_index_dir, repository_id)
    if not index_path.exists() or not ids_path.exists():
        return []

    if meta_path.exists():
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            if meta.get("dimension") != provider.dimension:
                logger.warning(
                    "FAISS dimension mismatch for repo %s (index=%s, provider=%s); rebuild required.",
                    repository_id,
                    meta.get("dimension"),
                    provider.dimension,
                )
                return []
        except (OSError, json.JSONDecodeError):
            pass

    chunk_ids: list[int] = json.loads(ids_path.read_text(encoding="utf-8"))
    if not chunk_ids:
        return []

    index = faiss.read_index(str(index_path))
    if index.ntotal == 0 or index.ntotal != len(chunk_ids):
        logger.warning(
            "FAISS index/metadata length mismatch for repo %s (ntotal=%s, ids=%s).",
            repository_id,
            index.ntotal,
            len(chunk_ids),
        )
        return []

    query_vec = provider.embed([query])
    if query_vec.size == 0 or float(np.linalg.norm(query_vec)) == 0.0:
        return []

    # Over-fetch when filtering by language/file_path so top_k stays full.
    fetch_k = index.ntotal if allowed_chunk_ids is not None else min(top_k, index.ntotal)
    fetch_k = max(1, min(fetch_k, index.ntotal))
    scores, indices = index.search(np.ascontiguousarray(query_vec, dtype=np.float32), fetch_k)

    hits: list[RankedHit] = []
    rank = 1
    for score, row_idx in zip(scores[0], indices[0]):
        if row_idx < 0 or row_idx >= len(chunk_ids):
            continue
        cid = chunk_ids[row_idx]
        if allowed_chunk_ids is not None and cid not in allowed_chunk_ids:
            continue
        hits.append(RankedHit(chunk_id=cid, score=float(score), rank=rank))
        rank += 1
        if len(hits) >= top_k:
            break

    return hits
