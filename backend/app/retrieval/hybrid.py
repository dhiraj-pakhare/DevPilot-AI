from dataclasses import dataclass

from app.retrieval.bm25_index import RankedHit


@dataclass(frozen=True)
class FusedHit:
    chunk_id: int
    score: float
    bm25_rank: int | None
    vector_rank: int | None


def reciprocal_rank_fusion(
    bm25_hits: list[RankedHit],
    vector_hits: list[RankedHit],
    rrf_k: int = 60,
    top_k: int = 10,
) -> list[FusedHit]:
    """Combine lexical (BM25) and vector (FAISS) rankings using Reciprocal Rank Fusion."""
    scores: dict[int, float] = {}
    bm25_ranks: dict[int, int] = {}
    vector_ranks: dict[int, int] = {}

    for hit in bm25_hits:
        bm25_ranks[hit.chunk_id] = hit.rank
        scores[hit.chunk_id] = scores.get(hit.chunk_id, 0.0) + 1.0 / (rrf_k + hit.rank)

    for hit in vector_hits:
        vector_ranks[hit.chunk_id] = hit.rank
        scores[hit.chunk_id] = scores.get(hit.chunk_id, 0.0) + 1.0 / (rrf_k + hit.rank)

    ordered = sorted(
        scores.items(),
        key=lambda item: (
            -item[1],
            min(bm25_ranks.get(item[0], 10**9), vector_ranks.get(item[0], 10**9)),
            item[0],
        ),
    )

    return [
        FusedHit(
            chunk_id=cid,
            score=score,
            bm25_rank=bm25_ranks.get(cid),
            vector_rank=vector_ranks.get(cid),
        )
        for cid, score in ordered[:top_k]
    ]
