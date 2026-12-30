from dataclasses import dataclass

from rank_bm25 import BM25Okapi

from app.database.models import CodeChunk
from app.retrieval.embeddings import tokenize_code


@dataclass(frozen=True)
class RankedHit:
    chunk_id: int
    score: float
    rank: int


def build_chunk_index_text(chunk: CodeChunk) -> str:
    """Build enriched searchable text combining metadata and source code."""
    parts = [chunk.file_path, chunk.language, chunk.symbol_type, chunk.symbol_name]
    if chunk.parent_symbol:
        parts.append(chunk.parent_symbol)
    if chunk.signature:
        parts.append(chunk.signature)
    if chunk.docstring:
        parts.append(chunk.docstring)
    parts.append(chunk.source_code)
    return "\n".join(parts)


def search_bm25(
    chunks: list[CodeChunk],
    query: str,
    top_k: int = 10,
) -> list[RankedHit]:
    """Run BM25Okapi lexical ranking over repository-scoped code chunks."""
    if not chunks:
        return []

    query_tokens = tokenize_code(query)
    if not query_tokens:
        return []

    corpus = [tokenize_code(build_chunk_index_text(c)) for c in chunks]
    # Guard against empty token documents.
    non_empty_indices = [i for i, doc in enumerate(corpus) if doc]
    if not non_empty_indices:
        return []

    filtered_corpus = [corpus[i] for i in non_empty_indices]
    filtered_chunks = [chunks[i] for i in non_empty_indices]

    bm25 = BM25Okapi(filtered_corpus)
    scores = bm25.get_scores(query_tokens)

    scored = [
        (filtered_chunks[i].id, float(score))
        for i, score in enumerate(scores)
        if score > 0.0
    ]
    scored.sort(key=lambda item: item[1], reverse=True)

    return [
        RankedHit(chunk_id=cid, score=score, rank=rank)
        for rank, (cid, score) in enumerate(scored[:top_k], start=1)
    ]
