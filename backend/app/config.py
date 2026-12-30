from functools import lru_cache
from pathlib import Path
from typing import List

from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    """Application configuration loaded from environment variables."""

    model_config = SettingsConfigDict(
        env_file=PROJECT_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "DevPilot AI"
    app_env: str = "development"
    app_debug: bool = False
    api_host: str = "127.0.0.1"
    api_port: int = 8000
    api_version: str = "0.1.0"

    cors_origins: str = "http://localhost:3000,http://127.0.0.1:3000"

    # Model Gateway (Phase 4)
    llm_provider: str = "gemini"  # "gemini" or "ollama"
    gemini_api_key: str = ""
    gemini_model: str = "gemini-2.0-flash"
    ollama_base_url: str = "http://127.0.0.1:11434"
    ollama_model: str = "qwen2.5-coder:1.5b"
    llm_timeout_seconds: float = 60.0
    llm_max_retries: int = 2

    # GitHub Integration (Phase 2 & 9)
    github_token: str = ""
    github_api_base_url: str = "https://api.github.com"
    github_pr_draft: bool = True
    github_timeout_seconds: float = 20.0
    approval_api_token: str = ""

    # Database (Phase 2+)
    database_url: str = "sqlite:///./devpilot.db"

    # Workspaces & Limits
    workspace_dir: str = "./workspaces"
    max_repo_size_mb: int = 50
    max_tracked_files: int = 5000
    max_file_size_kb: int = 1024
    git_clone_timeout_seconds: int = 120

    # Code Intelligence & Retrieval (Phase 3)
    index_dir: str = "./indexes"
    embedding_provider: str = "hashing"  # "hashing" (zero-download default) or "fastembed"
    embedding_model: str = "BAAI/bge-small-en-v1.5"
    embedding_dim: int = 384
    max_chunk_lines: int = 120
    chunk_overlap_lines: int = 10
    rrf_k: int = 60

    # Developer Agent & Safe Editing (Phase 6)
    max_patch_file_kb: int = 512
    max_total_patch_kb: int = 2048
    max_files_per_patch: int = 20

    # Docker Execution Sandbox (Phase 7)
    docker_enabled: bool = True
    docker_max_memory: str = "1g"
    docker_memory_limit: str = "1g"
    docker_max_cpus: float = 1.0
    docker_cpu_limit: float = 1.0
    docker_max_pids: int = 64
    docker_pids_limit: int = 64
    docker_timeout_seconds: int = 120
    docker_network_mode: str = "none"
    docker_max_output_bytes: int = 65536
    docker_python_image: str = "python:3.12-slim"
    docker_node_image: str = "node:20-alpine"
    docker_go_image: str = "golang:1.22-alpine"
    docker_java_image: str = "eclipse-temurin:21-jdk-alpine"

    # Debugging & Review Limits (Phase 8)
    max_debug_attempts: int = 3
    max_total_test_runs: int = 4

    # Deployment & Backend Security (Phase 12)
    backend_api_token: str = ""
    backend_auth_required: bool = False
    max_request_body_bytes: int = 2 * 1024 * 1024  # 2 MB
    rate_limit_per_minute: int = 120

    @property
    def cors_origin_list(self) -> List[str]:
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
