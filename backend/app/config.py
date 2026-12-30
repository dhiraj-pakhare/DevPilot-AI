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
    gemini_api_key: str = ""
    gemini_model: str = "gemini-2.0-flash"
    ollama_base_url: str = "http://127.0.0.1:11434"
    ollama_model: str = "qwen2.5-coder:1.5b"

    # GitHub Integration (Phase 2 & 9)
    github_token: str = ""

    # Database (Phase 2+)
    database_url: str = "sqlite:///./devpilot.db"

    # Workspaces & Limits
    workspace_dir: str = "./workspaces"
    max_repo_size_mb: int = 100
    max_file_size_kb: int = 512

    # Docker Execution Sandbox (Phase 7)
    docker_max_memory: str = "1g"
    docker_max_cpus: float = 1.0
    docker_max_pids: int = 64
    docker_timeout_seconds: int = 120

    @property
    def cors_origin_list(self) -> List[str]:
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
