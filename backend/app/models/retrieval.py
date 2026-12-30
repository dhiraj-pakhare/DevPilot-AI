from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field


class IndexRequest(BaseModel):
    """Optional options for triggering repository indexing."""

    force_reindex: bool = Field(
        default=False,
        description="If true, clear existing index data and rebuild from scratch.",
    )


class IndexStatusResponse(BaseModel):
    """Current indexing lifecycle status for a repository."""

    repository_id: int
    index_status: str
    index_error: str | None = None
    indexed_files_count: int = 0
    indexed_chunks_count: int = 0
    embedding_provider: str | None = None
    embedding_model: str | None = None
    last_indexed_at: datetime | None = None


class IndexRunResponse(IndexStatusResponse):
    """Detailed summary returned after an indexing run completes."""

    added_files: int = 0
    modified_files: int = 0
    removed_files: int = 0
    unchanged_files: int = 0
    parse_errors: int = 0
    duration_ms: float = 0.0


class SearchRequest(BaseModel):
    """Query payload for code retrieval."""

    query: str = Field(..., min_length=1, max_length=1000, description="Natural-language or symbol query")
    mode: Literal["hybrid", "bm25", "vector"] = Field(
        default="hybrid",
        description="Retrieval mode: hybrid (RRF), bm25 (lexical), or vector (FAISS).",
    )
    top_k: int = Field(default=10, ge=1, le=50, description="Maximum number of results to return")
    language: str | None = Field(default=None, max_length=64, description="Optional language filter")
    file_path: str | None = Field(
        default=None,
        max_length=512,
        description="Optional file-path substring filter",
    )


class SearchResultItem(BaseModel):
    """Single ranked code retrieval result with exact attribution."""

    chunk_id: int
    repository_id: int
    file_path: str
    language: str
    symbol_name: str
    symbol_type: str
    parent_symbol: str | None = None
    signature: str | None = None
    start_line: int
    end_line: int
    score: float
    retrieval_method: Literal["hybrid", "bm25", "vector"]
    bm25_rank: int | None = None
    vector_rank: int | None = None
    source_code: str


class SearchResponse(BaseModel):
    """Response wrapper for repository code search."""

    repository_id: int
    query: str
    mode: Literal["hybrid", "bm25", "vector"]
    total_results: int
    results: list[SearchResultItem]
