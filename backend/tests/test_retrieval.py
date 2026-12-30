from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.database.models import CodeChunk, Repository
from app.database.session import get_session_factory, init_db, reset_engine
from app.main import create_app
from app.retrieval.bm25_index import RankedHit
from app.retrieval.faiss_index import repo_index_dir
from app.retrieval.hybrid import reciprocal_rank_fusion
from app.retrieval.parser import parse_source_file
from app.services import indexing_service
from app.services.indexing_service import cleanup_repository_index


@pytest.fixture()
def retrieval_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Isolated SQLite database, workspace dir, and FAISS index dir."""
    db_path = tmp_path / "test_retrieval.db"
    workspace_dir = tmp_path / "workspaces"
    index_dir = tmp_path / "indexes"
    workspace_dir.mkdir(parents=True, exist_ok=True)
    index_dir.mkdir(parents=True, exist_ok=True)

    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_path}")
    monkeypatch.setenv("WORKSPACE_DIR", str(workspace_dir))
    monkeypatch.setenv("INDEX_DIR", str(index_dir))
    monkeypatch.setenv("EMBEDDING_PROVIDER", "hashing")
    get_settings.cache_clear()
    reset_engine()
    init_db()

    yield {"tmp_path": tmp_path, "workspace_dir": workspace_dir, "index_dir": index_dir}

    reset_engine()
    get_settings.cache_clear()


def _register_repo(repo_dir: Path, owner: str, name: str) -> int:
    session = get_session_factory()()
    try:
        repo = Repository(
            url=f"https://github.com/{owner}/{name}",
            owner=owner,
            name=name,
            local_path=str(repo_dir),
            status="ready",
        )
        session.add(repo)
        session.commit()
        session.refresh(repo)
        return repo.id
    finally:
        session.close()


def _write_multilang_repo(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "auth.py").write_text(
        'import hashlib\n'
        'from typing import Optional\n\n'
        'class AuthService:\n'
        '    """Handles credential verification and session tokens."""\n\n'
        '    def verify_password(self, raw: str, hashed: str) -> bool:\n'
        '        """Verify a plaintext password against a stored digest."""\n'
        '        return hashlib.sha256(raw.encode()).hexdigest() == hashed\n\n'
        'def issue_token(user_id: int) -> str:\n'
        '    """Create an opaque token for an authenticated user."""\n'
        '    return f"tok_{user_id}"\n',
        encoding="utf-8",
    )
    (root / "service.js").write_text(
        'import { logger } from "./logger";\n'
        'export function formatGreeting(name) {\n'
        '  return `Hello ${name}`;\n'
        '}\n'
        'export const computeTotal = (items) => items.reduce((a, b) => a + b, 0);\n',
        encoding="utf-8",
    )
    (root / "client.ts").write_text(
        'export interface ApiClient {\n'
        '  fetchUser(id: number): Promise<string>;\n'
        '}\n'
        'export class HttpClient implements ApiClient {\n'
        '  async fetchUser(id: number): Promise<string> {\n'
        '    return `/users/${id}`;\n'
        '  }\n'
        '}\n',
        encoding="utf-8",
    )
    (root / "UserController.java").write_text(
        'import java.util.List;\n'
        'public class UserController {\n'
        '    public String findUser(int id) {\n'
        '        return "user-" + id;\n'
        '    }\n'
        '}\n',
        encoding="utf-8",
    )
    (root / "math_ops.c").write_text(
        '#include <stdio.h>\n'
        'int add_numbers(int a, int b) {\n'
        '    return a + b;\n'
        '}\n',
        encoding="utf-8",
    )
    (root / "vector_ops.cpp").write_text(
        '#include <vector>\n'
        'class VectorMath {\n'
        'public:\n'
        '    double scale(double x, double factor) {\n'
        '        return x * factor;\n'
        '    }\n'
        '};\n',
        encoding="utf-8",
    )
    (root / "handler.go").write_text(
        'package main\n'
        'import "fmt"\n'
        'func HealthHandler(name string) string {\n'
        '    return fmt.Sprintf("ok:%s", name)\n'
        '}\n',
        encoding="utf-8",
    )
    (root / "schema.sql").write_text(
        'CREATE TABLE users (\n'
        '    id INTEGER PRIMARY KEY,\n'
        '    email TEXT NOT NULL UNIQUE\n'
        ');\n\n'
        'CREATE INDEX idx_users_email ON users(email);\n',
        encoding="utf-8",
    )
    return root


# --- Parser & Chunker Tests ---


@pytest.mark.parametrize(
    ("filename", "language", "expected_symbol"),
    [
        ("auth.py", "Python", "verify_password"),
        ("service.js", "JavaScript", "formatGreeting"),
        ("client.ts", "TypeScript", "ApiClient"),
        ("UserController.java", "Java", "UserController"),
        ("math_ops.c", "C", "add_numbers"),
        ("vector_ops.cpp", "C++", "VectorMath"),
        ("handler.go", "Go", "HealthHandler"),
        ("schema.sql", "SQL", "users"),
    ],
)
def test_parse_supported_languages(
    tmp_path: Path, filename: str, language: str, expected_symbol: str
) -> None:
    repo = _write_multilang_repo(tmp_path / "multi")
    parsed = parse_source_file(repo / filename, filename, language)

    assert parsed.language == language
    assert len(parsed.chunks) >= 1
    symbols = {c.symbol_name for c in parsed.chunks}
    assert expected_symbol in symbols
    for chunk in parsed.chunks:
        assert chunk.start_line >= 1
        assert chunk.end_line >= chunk.start_line
        assert chunk.source_code.strip() != ""


def test_python_extraction_metadata_and_line_numbers(tmp_path: Path) -> None:
    repo = _write_multilang_repo(tmp_path / "pymeta")
    parsed = parse_source_file(repo / "auth.py", "auth.py", "Python")

    assert any("import hashlib" in imp for imp in parsed.imports)
    by_name = {c.symbol_name: c for c in parsed.chunks}

    assert "AuthService" in by_name
    assert by_name["AuthService"].symbol_type == "class"
    assert by_name["AuthService"].start_line == 4
    assert by_name["AuthService"].end_line == 9

    assert "verify_password" in by_name
    vp = by_name["verify_password"]
    assert vp.symbol_type == "method"
    assert vp.parent_symbol == "AuthService"
    assert vp.start_line == 7
    assert vp.end_line == 9
    assert vp.docstring is not None and "Verify a plaintext password" in vp.docstring
    assert vp.signature is not None and vp.signature.startswith("def verify_password")

    assert "issue_token" in by_name
    assert by_name["issue_token"].symbol_type == "function"
    assert by_name["issue_token"].parent_symbol is None


def test_malformed_source_file_does_not_crash(tmp_path: Path) -> None:
    bad_file = tmp_path / "broken.py"
    bad_file.write_text("def broken(:\n    return (((\n", encoding="utf-8")

    parsed = parse_source_file(bad_file, "broken.py", "Python")
    assert parsed.parse_error is not None
    assert len(parsed.chunks) >= 1


def test_oversized_chunk_splits_with_overlap(tmp_path: Path) -> None:
    big = tmp_path / "big.py"
    body_lines = [f"    total += {i}" for i in range(1, 160)]
    big.write_text("def big_func():\n    total = 0\n" + "\n".join(body_lines) + "\n    return total\n")

    parsed = parse_source_file(big, "big.py", "Python", max_chunk_lines=50, overlap_lines=10)
    assert len(parsed.chunks) >= 3
    for chunk in parsed.chunks:
        assert (chunk.end_line - chunk.start_line + 1) <= 50
    assert parsed.chunks[0].symbol_name.endswith("#part1")


# --- RRF Unit Test ---


def test_reciprocal_rank_fusion_combines_ranks() -> None:
    bm25 = [RankedHit(chunk_id=1, score=5.0, rank=1), RankedHit(chunk_id=2, score=3.0, rank=2)]
    vec = [RankedHit(chunk_id=2, score=0.9, rank=1), RankedHit(chunk_id=3, score=0.8, rank=2)]
    fused = reciprocal_rank_fusion(bm25, vec, rrf_k=60, top_k=3)

    assert len(fused) == 3
    # Chunk 2 appears in both rankings (ranks 2 and 1), so it must score highest.
    assert fused[0].chunk_id == 2
    assert fused[0].bm25_rank == 2
    assert fused[0].vector_rank == 1
    assert fused[0].score == pytest.approx(1 / 62 + 1 / 61)


# --- Indexing Lifecycle, Persistence, Filters, Isolation & API Tests ---


def test_index_search_bm25_vector_hybrid_and_filters(retrieval_env: dict) -> None:
    repo_dir = _write_multilang_repo(retrieval_env["workspace_dir"] / "acme__multi")
    repo_id = _register_repo(repo_dir, "acme", "multi")

    app = create_app()
    with TestClient(app) as client:
        # Searching before indexing must return 409.
        pre = client.post(f"/api/repositories/{repo_id}/search", json={"query": "verify password"})
        assert pre.status_code == 409

        # Trigger initial index.
        idx_resp = client.post(f"/api/repositories/{repo_id}/index")
        assert idx_resp.status_code == 200
        idx_data = idx_resp.json()
        assert idx_data["index_status"] == "indexed"
        assert idx_data["indexed_files_count"] == 8
        assert idx_data["indexed_chunks_count"] >= 8
        assert idx_data["added_files"] == 8
        assert idx_data["modified_files"] == 0
        assert idx_data["removed_files"] == 0
        assert (repo_index_dir(retrieval_env["index_dir"], repo_id) / "chunks.faiss").exists()

        # Status endpoint reflects persisted metadata.
        status_resp = client.get(f"/api/repositories/{repo_id}/index-status")
        assert status_resp.status_code == 200
        assert status_resp.json()["index_status"] == "indexed"

        # BM25 search.
        bm25_resp = client.post(
            f"/api/repositories/{repo_id}/search",
            json={"query": "verify_password credential digest", "mode": "bm25", "top_k": 5},
        )
        assert bm25_resp.status_code == 200
        bm25_data = bm25_resp.json()
        assert bm25_data["total_results"] >= 1
        assert bm25_data["results"][0]["file_path"] == "auth.py"
        assert bm25_data["results"][0]["symbol_name"] == "verify_password"
        assert bm25_data["results"][0]["retrieval_method"] == "bm25"

        # Vector (FAISS) search.
        vec_resp = client.post(
            f"/api/repositories/{repo_id}/search",
            json={"query": "plaintext password stored digest", "mode": "vector", "top_k": 5},
        )
        assert vec_resp.status_code == 200
        vec_data = vec_resp.json()
        assert vec_data["total_results"] >= 1
        assert vec_data["results"][0]["retrieval_method"] == "vector"
        assert vec_data["results"][0]["file_path"] == "auth.py"

        # Hybrid (RRF) search.
        hyb_resp = client.post(
            f"/api/repositories/{repo_id}/search",
            json={"query": "verify_password", "mode": "hybrid", "top_k": 5},
        )
        assert hyb_resp.status_code == 200
        hyb_data = hyb_resp.json()
        assert hyb_data["total_results"] >= 1
        top = hyb_data["results"][0]
        assert top["retrieval_method"] == "hybrid"
        assert top["file_path"] == "auth.py"
        assert top["symbol_name"] == "verify_password"
        assert top["start_line"] == 7
        assert top["end_line"] == 9
        assert top["score"] > 0

        # Language filter.
        go_resp = client.post(
            f"/api/repositories/{repo_id}/search",
            json={"query": "handler", "mode": "hybrid", "language": "Go"},
        )
        assert go_resp.status_code == 200
        assert go_resp.json()["total_results"] >= 1
        assert all(r["language"] == "Go" for r in go_resp.json()["results"])

        # File-path filter.
        path_resp = client.post(
            f"/api/repositories/{repo_id}/search",
            json={"query": "users", "mode": "hybrid", "file_path": "schema.sql"},
        )
        assert path_resp.status_code == 200
        assert path_resp.json()["total_results"] >= 1
        assert all("schema.sql" in r["file_path"] for r in path_resp.json()["results"])


def test_reindex_handles_modified_deleted_and_cleanup(retrieval_env: dict) -> None:
    repo_dir = retrieval_env["workspace_dir"] / "acme__lifecycle"
    repo_dir.mkdir(parents=True)
    (repo_dir / "keep.py").write_text("def stay_here():\n    return 1\n", encoding="utf-8")
    (repo_dir / "old_mod.py").write_text("def obsolete_fn():\n    return 'old'\n", encoding="utf-8")
    repo_id = _register_repo(repo_dir, "acme", "lifecycle")

    app = create_app()
    with TestClient(app) as client:
        first = client.post(f"/api/repositories/{repo_id}/index").json()
        assert first["added_files"] == 2

        # Re-index without changes -> all unchanged.
        second = client.post(f"/api/repositories/{repo_id}/index").json()
        assert second["unchanged_files"] == 2
        assert second["modified_files"] == 0
        assert second["removed_files"] == 0

        # Delete old_mod.py and modify keep.py.
        (repo_dir / "old_mod.py").unlink()
        (repo_dir / "keep.py").write_text("def renamed_fn():\n    return 2\n", encoding="utf-8")

        third = client.post(f"/api/repositories/{repo_id}/index").json()
        assert third["removed_files"] == 1
        assert third["modified_files"] == 1
        assert third["indexed_files_count"] == 1

        # Stale symbol from deleted file must NOT appear in BM25 or FAISS results.
        stale_bm25 = client.post(
            f"/api/repositories/{repo_id}/search",
            json={"query": "obsolete_fn", "mode": "bm25"},
        ).json()
        assert stale_bm25["total_results"] == 0

        stale_vec = client.post(
            f"/api/repositories/{repo_id}/search",
            json={"query": "obsolete_fn", "mode": "vector"},
        ).json()
        assert all(r["file_path"] != "old_mod.py" for r in stale_vec["results"])

        # Updated symbol must be searchable.
        fresh = client.post(
            f"/api/repositories/{repo_id}/search",
            json={"query": "renamed_fn", "mode": "hybrid"},
        ).json()
        assert fresh["total_results"] == 1
        assert fresh["results"][0]["symbol_name"] == "renamed_fn"

        # Force reindex rebuilds cleanly.
        forced = client.post(
            f"/api/repositories/{repo_id}/index",
            json={"force_reindex": True},
        ).json()
        assert forced["added_files"] == 1
        assert forced["unchanged_files"] == 0

    # Cleanup removes DB chunks and FAISS artifacts.
    session = get_session_factory()()
    try:
        cleanup_repository_index(session, repo_id, get_settings())
        remaining = session.query(CodeChunk).filter(CodeChunk.repository_id == repo_id).count()
        assert remaining == 0
    finally:
        session.close()
    assert not repo_index_dir(retrieval_env["index_dir"], repo_id).exists()


def test_repository_isolation(retrieval_env: dict) -> None:
    repo_a = retrieval_env["workspace_dir"] / "org__alpha"
    repo_b = retrieval_env["workspace_dir"] / "org__beta"
    repo_a.mkdir(parents=True)
    repo_b.mkdir(parents=True)
    (repo_a / "a.py").write_text("def alpha_secret_fn():\n    return 'alpha'\n", encoding="utf-8")
    (repo_b / "b.py").write_text("def beta_public_fn():\n    return 'beta'\n", encoding="utf-8")

    id_a = _register_repo(repo_a, "org", "alpha")
    id_b = _register_repo(repo_b, "org", "beta")

    app = create_app()
    with TestClient(app) as client:
        assert client.post(f"/api/repositories/{id_a}/index").status_code == 200
        assert client.post(f"/api/repositories/{id_b}/index").status_code == 200

        res_b = client.post(
            f"/api/repositories/{id_b}/search",
            json={"query": "alpha_secret_fn", "mode": "bm25"},
        ).json()
        assert res_b["total_results"] == 0

        res_b_hyb = client.post(
            f"/api/repositories/{id_b}/search",
            json={"query": "alpha_secret_fn", "mode": "hybrid"},
        ).json()
        assert all(r["repository_id"] == id_b for r in res_b_hyb["results"])


def test_api_validation_and_lock(retrieval_env: dict) -> None:
    repo_dir = retrieval_env["workspace_dir"] / "acme__val"
    repo_dir.mkdir(parents=True)
    (repo_dir / "x.py").write_text("def f():\n    return 1\n", encoding="utf-8")
    repo_id = _register_repo(repo_dir, "acme", "val")

    app = create_app()
    with TestClient(app) as client:
        assert client.post("/api/repositories/9999/index").status_code == 404
        assert client.get("/api/repositories/9999/index-status").status_code == 404
        assert client.post("/api/repositories/9999/search", json={"query": "x"}).status_code == 404

        assert client.post(f"/api/repositories/{repo_id}/search", json={"query": ""}).status_code == 422
        assert (
            client.post(f"/api/repositories/{repo_id}/search", json={"query": "x", "top_k": 100}).status_code
            == 422
        )
        assert (
            client.post(f"/api/repositories/{repo_id}/search", json={"query": "x", "mode": "bad"}).status_code
            == 422
        )

        # Simulate concurrent index lock.
        acquired = indexing_service._INDEX_LOCK.acquire(blocking=False)
        assert acquired is True
        try:
            busy = client.post(f"/api/repositories/{repo_id}/index")
            assert busy.status_code == 409
        finally:
            indexing_service._INDEX_LOCK.release()
