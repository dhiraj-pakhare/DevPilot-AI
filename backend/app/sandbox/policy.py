import json
from pathlib import Path

from app.config import Settings
from app.models.sandbox import ContainerSpec, DetectedFramework


class SandboxPolicyError(Exception):
    """Raised when a test command or container spec violates sandbox policy."""


def _allowlisted_commands(settings: Settings) -> dict[str, tuple[str, list[str], str]]:
    """Explicit allowlist mapping command_id -> (framework, argv, image)."""
    return {
        "python_pytest": ("pytest", ["pytest", "-q"], settings.docker_python_image),
        "python_unittest": (
            "unittest",
            ["python", "-m", "unittest", "discover", "-s", ".", "-t", "."],
            settings.docker_python_image,
        ),
        "node_npm_test": ("npm", ["npm", "test"], settings.docker_node_image),
        "go_test": ("go", ["go", "test", "./..."], settings.docker_go_image),
        "java_maven_test": ("maven", ["mvn", "-B", "-o", "test"], settings.docker_java_image),
        "java_gradle_test": ("gradle", ["gradle", "--offline", "test"], settings.docker_java_image),
    }


def get_allowlisted_command(command_id: str, settings: Settings) -> DetectedFramework:
    """Resolve an explicit allowlisted command_id or reject unknown/arbitrary commands."""
    catalog = _allowlisted_commands(settings)
    entry = catalog.get(command_id)
    if entry is None:
        raise SandboxPolicyError(
            f"Unsupported or disallowed test command_id '{command_id}'. "
            f"Allowed: {', '.join(sorted(catalog.keys()))}"
        )
    framework, argv, image = entry
    return DetectedFramework(
        framework=framework,
        command_id=command_id,
        argv=argv,
        image=image,
        reason=f"Explicitly selected allowlisted command '{command_id}'.",
    )


def _has_python_tests(workspace_root: Path) -> bool:
    for path in workspace_root.rglob("*.py"):
        name = path.name.lower()
        if name.startswith("test_") or name.endswith("_test.py"):
            return True
    return False


def detect_test_framework(workspace_root: Path, settings: Settings) -> DetectedFramework | None:
    """Safely detect a supported test framework without executing arbitrary scripts."""
    root = workspace_root.resolve()
    if not root.exists() or not root.is_dir():
        return None

    # Python (pytest preferred when configured, else unittest)
    pyproject = root / "pyproject.toml"
    pytest_ini = root / "pytest.ini"
    conftest = root / "conftest.py"
    setup_cfg = root / "setup.cfg"

    if pytest_ini.exists() or conftest.exists():
        return get_allowlisted_command("python_pytest", settings).model_copy(
            update={"reason": "Detected pytest configuration file."}
        )
    if pyproject.exists():
        text = pyproject.read_text(encoding="utf-8", errors="ignore").lower()
        if "pytest" in text:
            return get_allowlisted_command("python_pytest", settings).model_copy(
                update={"reason": "Detected pytest reference in pyproject.toml."}
            )
    if setup_cfg.exists():
        text = setup_cfg.read_text(encoding="utf-8", errors="ignore").lower()
        if "[tool:pytest]" in text:
            return get_allowlisted_command("python_pytest", settings).model_copy(
                update={"reason": "Detected [tool:pytest] in setup.cfg."}
            )
    if _has_python_tests(root):
        return get_allowlisted_command("python_unittest", settings).model_copy(
            update={"reason": "Detected Python test files; using stdlib unittest."}
        )

    # JavaScript / TypeScript (only when scripts.test is explicitly defined and not default stub)
    package_json = root / "package.json"
    if package_json.exists():
        try:
            data = json.loads(package_json.read_text(encoding="utf-8", errors="ignore"))
            scripts = data.get("scripts") or {}
            test_script = str(scripts.get("test") or "").strip()
            if test_script and "no test specified" not in test_script.lower():
                return get_allowlisted_command("node_npm_test", settings).model_copy(
                    update={"reason": "Detected explicit scripts.test in package.json."}
                )
        except json.JSONDecodeError:
            pass

    # Go
    if (root / "go.mod").exists():
        return get_allowlisted_command("go_test", settings).model_copy(
            update={"reason": "Detected go.mod."}
        )

    # Java (Maven / Gradle)
    if (root / "pom.xml").exists():
        return get_allowlisted_command("java_maven_test", settings).model_copy(
            update={"reason": "Detected pom.xml."}
        )
    if (root / "build.gradle").exists() or (root / "build.gradle.kts").exists():
        return get_allowlisted_command("java_gradle_test", settings).model_copy(
            update={"reason": "Detected Gradle build file."}
        )

    return None


def build_container_spec(
    *,
    container_name: str,
    workspace_host_path: Path,
    detected: DetectedFramework,
    settings: Settings,
) -> ContainerSpec:
    """Build a hardened, disposable ContainerSpec enforcing resource and isolation policies."""
    resolved_ws = workspace_host_path.resolve()
    expected_root = (Path(settings.workspace_dir).resolve() / "_tasks").resolve()
    try:
        resolved_ws.relative_to(expected_root)
    except ValueError as exc:
        raise SandboxPolicyError(
            "Container workspace mount must be strictly inside WORKSPACE_DIR/_tasks/."
        ) from exc

    if not resolved_ws.exists() or not resolved_ws.is_dir():
        raise SandboxPolicyError(f"Task workspace directory does not exist: {resolved_ws}")

    network_mode = (settings.docker_network_mode or "none").strip().lower()
    if network_mode != "none":
        raise SandboxPolicyError(
            f"Unsupported DOCKER_NETWORK_MODE '{network_mode}'. Network must remain disabled ('none')."
        )

    return ContainerSpec(
        container_name=container_name,
        image=detected.image,
        workspace_host_path=str(resolved_ws),
        workspace_container_path="/workspace",
        argv=list(detected.argv),
        memory_limit=settings.docker_memory_limit,
        cpu_limit=settings.docker_cpu_limit,
        pids_limit=settings.docker_pids_limit,
        network_mode="none",
        timeout_seconds=settings.docker_timeout_seconds,
        user="65534:65534",
        read_only_root=True,
        read_only_workspace=True,
        cap_drop_all=True,
        no_new_privileges=True,
    )


def build_docker_run_argv(spec: ContainerSpec) -> list[str]:
    """Translate a ContainerSpec into a hardened `docker run` argument vector (never shell=True)."""
    if spec.network_mode != "none":
        raise SandboxPolicyError("Docker network must be disabled ('none').")
    if not spec.read_only_workspace:
        raise SandboxPolicyError("Task workspace must be mounted read-only during test execution.")
    if not spec.cap_drop_all:
        raise SandboxPolicyError("All Linux capabilities must be dropped.")
    if not spec.no_new_privileges:
        raise SandboxPolicyError("no-new-privileges security option is required.")

    argv = [
        "docker",
        "run",
        "--name",
        spec.container_name,
        "--rm",
        "--init",
        "--user",
        spec.user,
        "--network",
        "none",
        "--memory",
        spec.memory_limit,
        "--memory-swap",
        spec.memory_limit,
        "--cpus",
        str(spec.cpu_limit),
        "--pids-limit",
        str(spec.pids_limit),
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges:true",
        "--read-only",
        "--tmpfs",
        "/tmp:rw,noexec,nosuid,size=128m",
        "-e",
        "PYTHONDONTWRITEBYTECODE=1",
        "-e",
        "HOME=/tmp",
        "-v",
        f"{spec.workspace_host_path}:{spec.workspace_container_path}:ro",
        "-w",
        spec.workspace_container_path,
        spec.image,
        *spec.argv,
    ]
    return argv
