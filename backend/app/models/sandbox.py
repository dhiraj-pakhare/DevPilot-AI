from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

TestStatus = Literal[
    "passed",
    "failed",
    "timed_out",
    "environment_error",
    "unsupported",
    "skipped",
]


class DetectedFramework(BaseModel):
    """Allowlisted test framework and command detected from repository files."""

    framework: str
    command_id: str
    argv: list[str]
    image: str
    reason: str


class ContainerSpec(BaseModel):
    """Hardened disposable container configuration enforced by sandbox policy."""

    container_name: str
    image: str
    workspace_host_path: str
    workspace_container_path: str = "/workspace"
    argv: list[str]
    memory_limit: str
    cpu_limit: float
    pids_limit: int
    network_mode: str = "none"
    timeout_seconds: int
    user: str = "65534:65534"  # non-root (nobody:nogroup)
    read_only_root: bool = True
    read_only_workspace: bool = True
    cap_drop_all: bool = True
    no_new_privileges: bool = True


class DockerAvailability(BaseModel):
    """Safe diagnostic state of the local Docker daemon."""

    enabled: bool
    available: bool
    version: str | None = None
    detail: str | None = None


class TestRunRequest(BaseModel):
    """Optional override selecting an allowlisted command_id."""

    command_id: str | None = Field(default=None, max_length=64)


class TestRunResponse(BaseModel):
    """Structured outcome for a single sandbox test run."""

    model_config = ConfigDict(from_attributes=True)

    test_run_id: str
    execution_id: str
    framework: str
    command_id: str
    status: TestStatus
    exit_code: int | None = None
    stdout: str = ""
    stderr: str = ""
    duration_ms: float = 0.0
    container_id: str | None = None
    failure_summary: str | None = None
    started_at: datetime | None = None
    completed_at: datetime | None = None
    created_at: datetime
