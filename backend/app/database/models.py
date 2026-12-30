from datetime import datetime, timezone

from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Index, Integer, JSON, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.database.session import Base


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Repository(Base):
    """Persisted metadata for a connected GitHub repository."""

    __tablename__ = "repositories"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    url: Mapped[str] = mapped_column(String(512), unique=True, nullable=False, index=True)
    owner: Mapped[str] = mapped_column(String(100), nullable=False)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    local_path: Mapped[str] = mapped_column(String(1024), nullable=False)
    default_branch: Mapped[str | None] = mapped_column(String(255), nullable=True)
    commit_sha: Mapped[str | None] = mapped_column(String(64), nullable=True)

    status: Mapped[str] = mapped_column(String(32), nullable=False, default="ready")
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)

    total_files: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    total_size_bytes: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    skipped_files_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    skipped_files_summary: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)

    languages: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    primary_language: Mapped[str | None] = mapped_column(String(64), nullable=True)
    directory_tree: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)

    # Phase 3: Indexing lifecycle metadata
    index_status: Mapped[str] = mapped_column(String(32), nullable=False, default="not_indexed")
    index_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    indexed_files_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    indexed_chunks_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    index_embedding_provider: Mapped[str | None] = mapped_column(String(64), nullable=True)
    index_embedding_model: Mapped[str | None] = mapped_column(String(128), nullable=True)
    last_indexed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, onupdate=_utcnow
    )


class TaskExecution(Base):
    """Persisted execution record for a Phase 5+ LangGraph engineering workflow."""

    __tablename__ = "task_executions"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    repository_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("repositories.id", ondelete="CASCADE"), nullable=False, index=True
    )
    issue_description: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="pending", index=True)
    current_node: Mapped[str | None] = mapped_column(String(64), nullable=True)

    detected_languages: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    retrieved_chunks: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    issue_analysis: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    acceptance_criteria: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    implementation_plan: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    errors: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    execution_metadata: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)

    # Phase 6: Developer Agent & Safe Filesystem Editing
    workspace_path: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    patch_status: Mapped[str] = mapped_column(String(32), nullable=False, default="not_started")
    change_summary: Mapped[str | None] = mapped_column(Text, nullable=True)

    # Phase 7: Docker Test Execution
    test_status: Mapped[str] = mapped_column(String(32), nullable=False, default="not_run")

    # Phase 8: Debugger, Bounded Retry & Code Review
    debug_attempt: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    max_debug_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=3)
    repeated_failure_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    review_verdict: Mapped[str | None] = mapped_column(String(32), nullable=True)
    review_data: Mapped[dict | None] = mapped_column(JSON, nullable=True)

    # Phase 9: Human Approval & PR Automation
    approval_status: Mapped[str] = mapped_column(String(32), nullable=False, default="pending")

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, onupdate=_utcnow
    )


class FileChange(Base):
    """Persisted record of a proposed or applied file modification in a task workspace."""

    __tablename__ = "file_changes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    execution_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("task_executions.id", ondelete="CASCADE"), nullable=False, index=True
    )
    file_path: Mapped[str] = mapped_column(String(1024), nullable=False)
    operation: Mapped[str] = mapped_column(String(16), nullable=False)  # create | modify | delete
    plan_step: Mapped[int | None] = mapped_column(Integer, nullable=True)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    original_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    modified_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    new_content: Mapped[str | None] = mapped_column(Text, nullable=True)
    unified_diff: Mapped[str] = mapped_column(Text, nullable=False, default="")
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="planned")
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, onupdate=_utcnow
    )


class TestRun(Base):
    """Persisted result of a disposable Docker sandbox test execution."""

    __tablename__ = "test_runs"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    execution_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("task_executions.id", ondelete="CASCADE"), nullable=False, index=True
    )
    framework: Mapped[str] = mapped_column(String(64), nullable=False)
    command_id: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    exit_code: Mapped[int | None] = mapped_column(Integer, nullable=True)
    stdout: Mapped[str] = mapped_column(Text, nullable=False, default="")
    stderr: Mapped[str] = mapped_column(Text, nullable=False, default="")
    duration_ms: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    container_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    failure_summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)


class DebugAttempt(Base):
    """Persisted record of a single Debugger Agent diagnosis and retry decision."""

    __tablename__ = "debug_attempts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    execution_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("task_executions.id", ondelete="CASCADE"), nullable=False, index=True
    )
    attempt_number: Mapped[int] = mapped_column(Integer, nullable=False)
    test_run_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    failure_category: Mapped[str] = mapped_column(String(64), nullable=False)
    is_environment_failure: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    root_cause: Mapped[str] = mapped_column(Text, nullable=False)
    why_previous_failed: Mapped[str] = mapped_column(Text, nullable=False, default="")
    affected_files: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    affected_symbols: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    evidence_refs: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    corrective_plan: Mapped[str] = mapped_column(Text, nullable=False)
    patch_fingerprint: Mapped[str | None] = mapped_column(String(64), nullable=True)
    failure_fingerprint: Mapped[str | None] = mapped_column(String(64), nullable=True)
    decision: Mapped[str] = mapped_column(String(32), nullable=False, default="retry")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)


class ApprovalDecision(Base):
    """Persisted human approval/rejection record bound to an exact diff SHA-256."""

    __tablename__ = "approval_decisions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    execution_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("task_executions.id", ondelete="CASCADE"), nullable=False, index=True
    )
    decision: Mapped[str] = mapped_column(String(32), nullable=False)
    diff_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    review_verdict: Mapped[str | None] = mapped_column(String(32), nullable=True)
    test_status: Mapped[str] = mapped_column(String(32), nullable=False)
    decided_by: Mapped[str] = mapped_column(String(128), nullable=False)
    comment: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)


class PullRequest(Base):
    """Persisted Git branch, commit, and GitHub Pull Request record (idempotent per execution)."""

    __tablename__ = "pull_requests"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    execution_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("task_executions.id", ondelete="CASCADE"), nullable=False, unique=True, index=True
    )
    repository_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("repositories.id", ondelete="CASCADE"), nullable=False, index=True
    )
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False, unique=True)
    branch_name: Mapped[str] = mapped_column(String(255), nullable=False)
    base_branch: Mapped[str] = mapped_column(String(255), nullable=False)
    commit_sha: Mapped[str | None] = mapped_column(String(64), nullable=True)
    pr_number: Mapped[int | None] = mapped_column(Integer, nullable=True)
    pr_url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    is_draft: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="pending")
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, onupdate=_utcnow
    )


class IndexedFile(Base):
    """Tracks per-file content hashes for incremental / stale-file detection."""

    __tablename__ = "indexed_files"
    __table_args__ = (Index("ix_indexed_files_repo_path", "repository_id", "file_path", unique=True),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    repository_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("repositories.id", ondelete="CASCADE"), nullable=False, index=True
    )
    file_path: Mapped[str] = mapped_column(String(1024), nullable=False)
    language: Mapped[str] = mapped_column(String(64), nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    parse_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    imports: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, onupdate=_utcnow
    )


class CodeChunk(Base):
    """Persisted syntax-aware code chunk linked to a repository and FAISS row index."""

    __tablename__ = "code_chunks"
    __table_args__ = (
        Index("ix_code_chunks_repo_lang", "repository_id", "language"),
        Index("ix_code_chunks_repo_path", "repository_id", "file_path"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    repository_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("repositories.id", ondelete="CASCADE"), nullable=False, index=True
    )
    file_path: Mapped[str] = mapped_column(String(1024), nullable=False)
    language: Mapped[str] = mapped_column(String(64), nullable=False)
    symbol_name: Mapped[str] = mapped_column(String(255), nullable=False)
    symbol_type: Mapped[str] = mapped_column(String(64), nullable=False)
    parent_symbol: Mapped[str | None] = mapped_column(String(255), nullable=True)
    signature: Mapped[str | None] = mapped_column(Text, nullable=True)
    docstring: Mapped[str | None] = mapped_column(Text, nullable=True)
    start_line: Mapped[int] = mapped_column(Integer, nullable=False)
    end_line: Mapped[int] = mapped_column(Integer, nullable=False)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    source_code: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)
