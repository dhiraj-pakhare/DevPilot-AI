# Code Intelligence & Retrieval (Phase 3)

## Overview

Phase 3 parses connected repository source files into syntax-aware chunks, persists chunk and file-hash metadata in SQLite, builds local BM25 and FAISS indexes, and serves ranked code retrieval via Reciprocal Rank Fusion (RRF).

## Architecture

- **Parser (`backend/app/retrieval/parser.py`)**
  - Uses Tree-sitter (`0.27.0`) for **Python, JavaScript, TypeScript/TSX, Java, C, C++, and Go**.
  - Uses a lightweight statement-boundary regex parser for **SQL** (`CREATE TABLE/VIEW/INDEX/FUNCTION/PROCEDURE/TRIGGER`).
  - Extracts functions, methods, classes, interfaces, structs, imports, single-line signatures, Python docstrings, and leading comments.
  - Malformed files never crash indexing: syntax errors are recorded on `indexed_files.parse_error`, and partial AST nodes or bounded line-window fallback chunks are kept.
  - Oversized chunks exceeding `MAX_CHUNK_LINES` (default `120`) are split with `CHUNK_OVERLAP_LINES` (default `10`) overlap and deduplicated by `(file_path, start_line, end_line, content_hash)`.
- **Persistence (`backend/app/database/models.py`)**
  - `indexed_files`: per-file SHA-256 hash, language, size, imports, and parse error for incremental change detection.
  - `code_chunks`: persisted chunk source, symbol metadata, parent symbol, signature, docstring, and exact 1-based line range.
  - `repositories`: index lifecycle fields (`index_status`, `index_error`, `indexed_files_count`, `indexed_chunks_count`, `index_embedding_provider`, `index_embedding_model`, `last_indexed_at`).
- **Lexical Retrieval (`backend/app/retrieval/bm25_index.py`)**
  - Uses `rank-bm25` (`BM25Okapi`) over identifier-aware tokens (`snake_case` and `camelCase` splitting).
  - Supports repository scoping, language filtering, and file-path substring filtering.
- **Vector Retrieval (`backend/app/retrieval/faiss_index.py`)**
  - Uses `faiss-cpu` `IndexFlatIP` over L2-normalized float32 embeddings (cosine similarity).
  - Persists atomically under `INDEX_DIR/repo_<id>/` (`chunks.faiss`, `chunk_ids.json`, `meta.json`).
  - Rebuilt cleanly from active SQLite `code_chunks` on every index run so modified/deleted files never leave stale vectors.
- **Hybrid Retrieval (`backend/app/retrieval/hybrid.py`)**
  - Combines BM25 and FAISS rankings with Reciprocal Rank Fusion (`RRF_K=60`): `score = Σ 1 / (k + rank)`.
  - Reports actual scores and per-engine ranks (`bm25_rank`, `vector_rank`) with no fabricated values.
- **Lifecycle (`backend/app/services/indexing_service.py`)**
  - Single-index `threading.Lock` prevents concurrent indexing spikes on 8 GB RAM machines.
  - Incremental SHA-256 detection skips unchanged files, replaces modified files, and removes deleted files.
  - `cleanup_repository_index()` deletes SQLite rows and the FAISS directory.

## Embedding Model & 8 GB RAM Considerations

- **Default (`EMBEDDING_PROVIDER=hashing`):** Deterministic signed feature hashing (`devpilot-hash-v1`, 384 dims) using identifier tokens and character trigrams. Requires **zero model download**, uses **~2 MB RAM**, and executes offline in milliseconds.
  - *Limitation:* Lexical/subword hashing captures exact and partial identifier overlap well, but does **not** provide deep natural-language semantic equivalence (e.g. synonym matching).
- **Optional (`EMBEDDING_PROVIDER=fastembed`):** Supports local ONNX `BAAI/bge-small-en-v1.5` (384 dims) via the optional `fastembed` package. It is **not installed by default** to keep the initial install lean; install `fastembed` separately and set `EMBEDDING_PROVIDER=fastembed` before rebuilding indexes (`force_reindex=true`) when true dense semantic embeddings are needed.
- Never run Ollama concurrently with heavy indexing workloads on 8 GB unified memory.
