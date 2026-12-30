import logging
import os
import shutil
import subprocess
import time
from dataclasses import dataclass
from typing import Protocol

from app.config import Settings
from app.models.sandbox import ContainerSpec, DockerAvailability
from app.sandbox.policy import build_docker_run_argv

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class RawContainerResult:
    exit_code: int | None
    stdout: str
    stderr: str
    duration_ms: float
    timed_out: bool = False
    environment_error: str | None = None
    container_id: str | None = None


class DockerRunnerProtocol(Protocol):
    """Protocol allowing clean mocking of Docker execution in unit tests."""

    def check_availability(self) -> DockerAvailability: ...

    def image_exists(self, image: str) -> bool: ...

    def run(self, spec: ContainerSpec, max_output_bytes: int) -> RawContainerResult: ...

    def cleanup(self, container_name: str) -> None: ...


def truncate_output(text: str, max_bytes: int) -> str:
    """Truncate output deterministically by UTF-8 byte length."""
    raw = text.encode("utf-8", errors="replace")
    if len(raw) <= max_bytes:
        return text
    suffix = b"\n...[truncated]"
    keep = max(0, max_bytes - len(suffix))
    return (raw[:keep] + suffix).decode("utf-8", errors="replace")


def _safe_docker_cli_env() -> dict[str, str]:
    """Minimal environment for invoking the docker CLI without passing API keys."""
    return {
        "PATH": os.environ.get("PATH", "/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin"),
        "HOME": os.environ.get("HOME", "/tmp"),
        "LC_ALL": "C",
    }


class SubprocessDockerRunner:
    """Disposable container runner backed by the local `docker` CLI (shell=False)."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    def check_availability(self) -> DockerAvailability:
        if not self._settings.docker_enabled:
            return DockerAvailability(
                enabled=False,
                available=False,
                detail="Docker execution is disabled via DOCKER_ENABLED=false.",
            )
        if shutil.which("docker") is None:
            return DockerAvailability(
                enabled=True,
                available=False,
                detail="Docker CLI is not installed or not on PATH.",
            )
        try:
            res = subprocess.run(
                ["docker", "info", "--format", "{{.ServerVersion}}"],
                capture_output=True,
                text=True,
                timeout=5,
                shell=False,
                env=_safe_docker_cli_env(),
            )
        except (subprocess.SubprocessError, OSError) as exc:
            return DockerAvailability(
                enabled=True,
                available=False,
                detail=f"Failed to query Docker daemon: {exc}",
            )

        if res.returncode != 0:
            err = (res.stderr or res.stdout or "").strip()
            return DockerAvailability(
                enabled=True,
                available=False,
                detail=f"Docker daemon unavailable: {err or 'unknown error'}",
            )
        version = (res.stdout or "").strip() or None
        return DockerAvailability(
            enabled=True,
            available=True,
            version=version,
            detail="Docker daemon is available.",
        )

    def image_exists(self, image: str) -> bool:
        try:
            res = subprocess.run(
                ["docker", "image", "inspect", image],
                capture_output=True,
                text=True,
                timeout=5,
                shell=False,
                env=_safe_docker_cli_env(),
            )
            return res.returncode == 0
        except (subprocess.SubprocessError, OSError):
            return False

    def cleanup(self, container_name: str) -> None:
        """Force-remove a disposable container if still present."""
        try:
            subprocess.run(
                ["docker", "rm", "-f", container_name],
                capture_output=True,
                text=True,
                timeout=10,
                shell=False,
                env=_safe_docker_cli_env(),
            )
        except (subprocess.SubprocessError, OSError) as exc:
            logger.warning("Failed to clean up container %s: %s", container_name, exc)

    def run(self, spec: ContainerSpec, max_output_bytes: int) -> RawContainerResult:
        argv = build_docker_run_argv(spec)
        started = time.perf_counter()
        try:
            res = subprocess.run(
                argv,
                capture_output=True,
                text=True,
                timeout=spec.timeout_seconds,
                shell=False,
                env=_safe_docker_cli_env(),
            )
            duration_ms = round((time.perf_counter() - started) * 1000.0, 2)
            return RawContainerResult(
                exit_code=res.returncode,
                stdout=truncate_output(res.stdout or "", max_output_bytes),
                stderr=truncate_output(res.stderr or "", max_output_bytes),
                duration_ms=duration_ms,
                timed_out=False,
                container_id=spec.container_name,
            )
        except subprocess.TimeoutExpired as exc:
            duration_ms = round((time.perf_counter() - started) * 1000.0, 2)
            out = exc.stdout.decode("utf-8", errors="replace") if isinstance(exc.stdout, bytes) else (exc.stdout or "")
            err = exc.stderr.decode("utf-8", errors="replace") if isinstance(exc.stderr, bytes) else (exc.stderr or "")
            return RawContainerResult(
                exit_code=None,
                stdout=truncate_output(out, max_output_bytes),
                stderr=truncate_output(err, max_output_bytes),
                duration_ms=duration_ms,
                timed_out=True,
                container_id=spec.container_name,
            )
        except OSError as exc:
            duration_ms = round((time.perf_counter() - started) * 1000.0, 2)
            return RawContainerResult(
                exit_code=None,
                stdout="",
                stderr="",
                duration_ms=duration_ms,
                environment_error=f"Failed to execute docker CLI: {exc}",
                container_id=spec.container_name,
            )
        finally:
            self.cleanup(spec.container_name)
