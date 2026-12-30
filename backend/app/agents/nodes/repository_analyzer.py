import time
from typing import Any, Callable

from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings
from app.database.models import Repository
from app.models.agents import RetrievedChunkRef, WorkflowState
from app.models.retrieval import SearchRequest
from app.services.indexing_service import RepositoryNotIndexedError, search_repository

MAX_RETRIEVED_CHUNKS = 8
MAX_SNIPPET_CHARS = 1800


def make_repository_analyzer_node(
    session_factory: sessionmaker[Session],
    settings: Settings,
    search_fn: Callable[[Session, Repository, SearchRequest, Settings], Any] = search_repository,
):
    """Create the Repository Analyzer LangGraph node."""

    def repository_analyzer(state: WorkflowState) -> dict[str, Any]:
        started = time.perf_counter()
        repo_id = state["repository_id"]
        issue = state["issue_description"]
        errors = list(state.get("errors") or [])
        metadata = dict(state.get("execution_metadata") or {})
        timings = dict(metadata.get("node_timings_ms") or {})

        session = session_factory()
        try:
            repo = session.get(Repository, repo_id)
            if repo is None:
                errors.append(
                    {
                        "node": "repository_analyzer",
                        "code": "repository_not_found",
                        "message": f"Repository with id {repo_id} does not exist.",
                    }
                )
                timings["repository_analyzer"] = round((time.perf_counter() - started) * 1000.0, 2)
                metadata["node_timings_ms"] = timings
                return {
                    "current_node": "repository_analyzer",
                    "execution_status": "failed",
                    "errors": errors,
                    "execution_metadata": metadata,
                }

            repo_meta = {
                "id": repo.id,
                "owner": repo.owner,
                "name": repo.name,
                "url": repo.url,
                "default_branch": repo.default_branch,
                "commit_sha": repo.commit_sha,
                "primary_language": repo.primary_language,
                "total_files": repo.total_files,
                "indexed_files_count": repo.indexed_files_count,
                "indexed_chunks_count": repo.indexed_chunks_count,
                "index_status": repo.index_status,
            }
            languages = dict(repo.languages or {})

            if repo.index_status != "indexed":
                errors.append(
                    {
                        "node": "repository_analyzer",
                        "code": "repository_not_indexed",
                        "message": (
                            f"Repository {repo_id} is not indexed (index_status='{repo.index_status}'). "
                            "Run indexing before submitting tasks."
                        ),
                    }
                )
                timings["repository_analyzer"] = round((time.perf_counter() - started) * 1000.0, 2)
                metadata["node_timings_ms"] = timings
                return {
                    "current_node": "repository_analyzer",
                    "repository_metadata": repo_meta,
                    "detected_languages": languages,
                    "retrieved_chunks": [],
                    "execution_status": "failed",
                    "errors": errors,
                    "execution_metadata": metadata,
                }

            try:
                search_req = SearchRequest(
                    query=issue[:1000],
                    mode="hybrid",
                    top_k=MAX_RETRIEVED_CHUNKS,
                )
                search_resp = search_fn(session, repo, search_req, settings)
            except RepositoryNotIndexedError as exc:
                errors.append(
                    {
                        "node": "repository_analyzer",
                        "code": "repository_not_indexed",
                        "message": str(exc),
                    }
                )
                timings["repository_analyzer"] = round((time.perf_counter() - started) * 1000.0, 2)
                metadata["node_timings_ms"] = timings
                return {
                    "current_node": "repository_analyzer",
                    "repository_metadata": repo_meta,
                    "detected_languages": languages,
                    "retrieved_chunks": [],
                    "execution_status": "failed",
                    "errors": errors,
                    "execution_metadata": metadata,
                }

            refs = [
                RetrievedChunkRef(
                    file_path=item.file_path,
                    language=item.language,
                    symbol_name=item.symbol_name,
                    symbol_type=item.symbol_type,
                    parent_symbol=item.parent_symbol,
                    start_line=item.start_line,
                    end_line=item.end_line,
                    score=item.score,
                    snippet=item.source_code[:MAX_SNIPPET_CHARS],
                ).model_dump()
                for item in search_resp.results
            ]

            if not refs:
                errors.append(
                    {
                        "node": "repository_analyzer",
                        "code": "empty_retrieval",
                        "message": "No relevant code chunks were retrieved for this issue description.",
                    }
                )
                timings["repository_analyzer"] = round((time.perf_counter() - started) * 1000.0, 2)
                metadata["node_timings_ms"] = timings
                return {
                    "current_node": "repository_analyzer",
                    "repository_metadata": repo_meta,
                    "detected_languages": languages,
                    "retrieved_chunks": [],
                    "execution_status": "failed",
                    "errors": errors,
                    "execution_metadata": metadata,
                }

            timings["repository_analyzer"] = round((time.perf_counter() - started) * 1000.0, 2)
            metadata["node_timings_ms"] = timings
            metadata["retrieved_chunk_count"] = len(refs)

            return {
                "current_node": "repository_analyzer",
                "repository_metadata": repo_meta,
                "detected_languages": languages,
                "retrieved_chunks": refs,
                "execution_status": "running",
                "errors": errors,
                "execution_metadata": metadata,
            }
        finally:
            session.close()

    return repository_analyzer
