import hashlib
import math
import re
from typing import Protocol

import numpy as np

from app.config import Settings

_TOKEN_RE = re.compile(r"[A-Za-z0-9_]+")
_CAMEL_RE = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")


def tokenize_code(text: str) -> list[str]:
    """Identifier-aware tokenizer splitting snake_case and camelCase."""
    tokens: list[str] = []
    for raw in _TOKEN_RE.findall(text):
        lower = raw.lower()
        tokens.append(lower)
        # Split snake_case and camelCase sub-tokens for stronger code matching.
        for snake_part in raw.split("_"):
            if not snake_part:
                continue
            camel_parts = _CAMEL_RE.split(snake_part)
            for cp in camel_parts:
                cp_lower = cp.lower()
                if cp_lower and cp_lower != lower:
                    tokens.append(cp_lower)
    return tokens


class EmbeddingProvider(Protocol):
    """Minimal provider-independent interface for local text embeddings."""

    provider_name: str
    model_name: str
    dimension: int

    def embed(self, texts: list[str]) -> np.ndarray:
        """Encode texts into an L2-normalized float32 matrix of shape (len(texts), dimension)."""


class HashingEmbeddingProvider:
    """Zero-download, ultra-lightweight deterministic local embedding encoder.

    Uses signed feature hashing over identifier tokens and character trigrams,
    producing L2-normalized float32 vectors suitable for 8 GB unified-RAM machines
    with ~2 MB memory footprint and zero external API or model downloads.
    """

    provider_name = "hashing"

    def __init__(self, dimension: int = 384, model_name: str = "devpilot-hash-v1") -> None:
        self.dimension = dimension
        self.model_name = model_name

    def _hash_feature(self, feature: str) -> tuple[int, float]:
        digest = hashlib.blake2b(feature.encode("utf-8"), digest_size=8).digest()
        value = int.from_bytes(digest, byteorder="little", signed=False)
        idx = value % self.dimension
        sign = 1.0 if ((value >> 32) & 1) == 0 else -1.0
        return idx, sign

    def embed(self, texts: list[str]) -> np.ndarray:
        if not texts:
            return np.zeros((0, self.dimension), dtype=np.float32)

        matrix = np.zeros((len(texts), self.dimension), dtype=np.float32)
        for row, text in enumerate(texts):
            tokens = tokenize_code(text)
            if not tokens:
                continue

            # Token features (TF-weighted)
            counts: dict[str, int] = {}
            for tok in tokens:
                counts[tok] = counts.get(tok, 0) + 1

            for tok, count in counts.items():
                weight = 1.0 + math.log(count)
                idx, sign = self._hash_feature(f"tok:{tok}")
                matrix[row, idx] += sign * weight

                # Subword trigrams help match partial identifiers & typos
                if len(tok) >= 3:
                    padded = f"<{tok}>"
                    for i in range(min(len(padded) - 2, 16)):
                        tri = padded[i : i + 3]
                        t_idx, t_sign = self._hash_feature(f"tri:{tri}")
                        matrix[row, t_idx] += t_sign * 0.25

        norms = np.linalg.norm(matrix, axis=1, keepdims=True)
        norms[norms == 0.0] = 1.0
        matrix /= norms
        return matrix


class FastEmbedProvider:
    """Optional local ONNX semantic embedding provider (requires `fastembed`)."""

    provider_name = "fastembed"

    def __init__(self, model_name: str = "BAAI/bge-small-en-v1.5", dimension: int = 384) -> None:
        try:
            from fastembed import TextEmbedding  # type: ignore[import-not-found]
        except ImportError as exc:
            raise RuntimeError(
                "EMBEDDING_PROVIDER='fastembed' requires installing the optional 'fastembed' package. "
                "Use EMBEDDING_PROVIDER='hashing' for zero-download local embeddings."
            ) from exc

        self.model_name = model_name
        self.dimension = dimension
        self._model = TextEmbedding(model_name=model_name)

    def embed(self, texts: list[str]) -> np.ndarray:
        if not texts:
            return np.zeros((0, self.dimension), dtype=np.float32)

        vectors = list(self._model.embed(texts))
        matrix = np.asarray(vectors, dtype=np.float32)
        norms = np.linalg.norm(matrix, axis=1, keepdims=True)
        norms[norms == 0.0] = 1.0
        matrix /= norms
        return matrix


def create_embedding_provider(settings: Settings) -> EmbeddingProvider:
    """Create the configured local embedding provider without silent fallback."""
    provider = settings.embedding_provider.strip().lower()
    if provider == "hashing":
        return HashingEmbeddingProvider(dimension=settings.embedding_dim)
    if provider == "fastembed":
        return FastEmbedProvider(
            model_name=settings.embedding_model,
            dimension=settings.embedding_dim,
        )
    raise ValueError(
        f"Unsupported EMBEDDING_PROVIDER '{settings.embedding_provider}'. Expected 'hashing' or 'fastembed'."
    )
