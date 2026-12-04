"""Docker-backed code sandbox.

Code never runs on the host. Every execution is a one-shot container with no
network, a read-only root, dropped capabilities, no-new-privileges, a pids
limit, a memory/CPU ceiling and a non-root user. Only the temporary workspace
is mounted read-write; it is deleted after the run, and the named container is
force-removed when the host-side timeout fires.

If Docker is unavailable or the configured image is missing the handler raises
an actionable ``ToolError``. There is deliberately no host subprocess fallback.
"""

from __future__ import annotations

import asyncio
import os
import shutil
import tempfile
import time
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from app.core.config import get_settings
from app.core.contracts import ToolContext
from app.core.exceptions import ToolError
from app.core.logging import get_logger

logger = get_logger(__name__)

SANDBOX_TOOL_NAME = "platform_run_code"
MAX_TIMEOUT_SECONDS = 30
IMAGE_INSPECT_TIMEOUT_SECONDS = 10.0
CONTAINER_CLEANUP_TIMEOUT_SECONDS = 5.0
PIDS_LIMIT = 128
SANDBOX_UID_GID = "65534:65534"
DEFAULT_IMAGE = "python:3.12-slim"


@dataclass(slots=True)
class _DockerResult:
    """Minimal result of one docker CLI invocation."""

    exit_code: int
    stdout: bytes
    stderr: bytes
    timed_out: bool = False


async def _docker(args: Sequence[str], *, timeout: float) -> _DockerResult:
    """Run the docker CLI without a shell; the test seam for the sandbox."""

    process = await asyncio.create_subprocess_exec(
        "docker",
        *args,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=timeout)
    except TimeoutError:
        try:
            process.kill()
        except ProcessLookupError:
            pass
        try:
            await asyncio.wait_for(
                process.wait(), timeout=CONTAINER_CLEANUP_TIMEOUT_SECONDS
            )
        except (TimeoutError, ProcessLookupError):
            pass
        return _DockerResult(exit_code=-1, stdout=b"", stderr=b"", timed_out=True)
    return _DockerResult(
        exit_code=process.returncode if process.returncode is not None else -1,
        stdout=stdout,
        stderr=stderr,
    )


def _decode(raw: bytes) -> str:
    return raw.decode("utf-8", errors="replace")


def _detail(raw: bytes, limit: int = 500) -> str:
    return " ".join(_decode(raw).split())[:limit]


async def _require_image(image: str, *, setting_name: str) -> None:
    try:
        result = await _docker(
            ["image", "inspect", image], timeout=IMAGE_INSPECT_TIMEOUT_SECONDS
        )
    except FileNotFoundError as exc:
        raise ToolError(
            "Docker is not installed or not on PATH. Install Docker and pull the "
            f"sandbox image '{image}', or set APP_SANDBOX_ENABLED=false. "
            "The sandbox never falls back to host execution."
        ) from exc
    except OSError as exc:
        raise ToolError(
            f"Could not start Docker while checking sandbox image '{image}': {exc}. "
            "Ensure the Docker daemon is reachable; the sandbox never falls back "
            "to host execution."
        ) from exc
    if result.timed_out:
        raise ToolError(
            f"Docker did not respond within {IMAGE_INSPECT_TIMEOUT_SECONDS:g}s while "
            f"checking sandbox image '{image}'. Ensure the Docker daemon is healthy."
        )
    if result.exit_code != 0:
        detail = _detail(result.stderr)
        hint = (
            f" Pull it with `docker pull {image}` or update {setting_name}."
            if detail
            else f" Ensure {setting_name} names an image available to Docker."
        )
        raise ToolError(
            f"Docker sandbox image '{image}' is not available"
            + (f": {detail}" if detail else ".")
            + hint
            + " The sandbox never falls back to host execution."
        )


async def _remove_container(name: str) -> None:
    try:
        await _docker(
            ["rm", "-f", name], timeout=CONTAINER_CLEANUP_TIMEOUT_SECONDS
        )
    except Exception:  # noqa: BLE001 - cleanup must not mask the timeout result
        logger.warning(
            "failed to remove sandbox container",
            extra={"container": name},
        )


def _resolve_timeout(raw: Any, configured: int) -> float:
    limit = max(1, min(MAX_TIMEOUT_SECONDS, int(configured)))
    if raw is None:
        return float(limit)
    try:
        value = int(raw)
    except (TypeError, ValueError) as exc:
        raise ToolError(
            "timeout_seconds must be an integer between 1 and 30"
        ) from exc
    if value < 1 or value > MAX_TIMEOUT_SECONDS:
        raise ToolError("timeout_seconds must be between 1 and 30")
    return float(min(value, limit))


def _container_args(
    *,
    name: str,
    workspace: str,
    image: str,
    language: str,
    filename: str,
    memory_mb: int,
    cpus: float,
) -> list[str]:
    runtime = "node" if language == "javascript" else "python"
    return [
        "run",
        "--rm",
        "--name",
        name,
        "--network",
        "none",
        "--read-only",
        "--tmpfs",
        "/tmp:rw,nosuid,nodev,size=64m",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges",
        "--pids-limit",
        str(PIDS_LIMIT),
        "--memory",
        f"{memory_mb}m",
        "--cpus",
        f"{cpus:g}",
        "--user",
        SANDBOX_UID_GID,
        "-v",
        f"{workspace}:/workspace:rw",
        "-w",
        "/workspace",
        "-e",
        "HOME=/tmp",
        "-e",
        "TMPDIR=/tmp",
        "-e",
        "PYTHONDONTWRITEBYTECODE=1",
        "-e",
        "PYTHONUNBUFFERED=1",
        "--pull=never",
        image,
        runtime,
        f"/workspace/{filename}",
    ]


async def run_code_tool(
    arguments: dict[str, Any], _ctx: ToolContext
) -> dict[str, Any]:
    """Execute code in a locked-down, one-shot Docker container."""

    settings = get_settings()
    if not settings.sandbox_enabled:
        raise ToolError(
            "Code sandbox is disabled (APP_SANDBOX_ENABLED=false). Re-enable it "
            "or use a non-code approach."
        )

    code = arguments.get("code")
    if not isinstance(code, str) or not code.strip():
        raise ToolError("code is required and must be a non-empty string")

    language = str(arguments.get("language") or "python").strip().lower()
    if language not in {"python", "javascript"}:
        raise ToolError(
            f"Unsupported language '{language}'; use 'python' or 'javascript' "
            "(JavaScript requires APP_SANDBOX_NODE_IMAGE)."
        )

    if language == "javascript":
        image = (settings.sandbox_node_image or "").strip()
        if not image:
            raise ToolError(
                "JavaScript sandbox is not configured. Set APP_SANDBOX_NODE_IMAGE "
                "to an available Node image (for example node:20-slim), or use "
                "language='python'."
            )
        setting_name = "APP_SANDBOX_NODE_IMAGE"
        filename = "main.js"
    else:
        image = (settings.sandbox_image or "").strip() or DEFAULT_IMAGE
        setting_name = "APP_SANDBOX_IMAGE"
        filename = "main.py"

    timeout = _resolve_timeout(
        arguments.get("timeout_seconds"), int(settings.sandbox_timeout_seconds)
    )
    memory_mb = max(64, int(settings.sandbox_memory_mb))
    cpus = max(0.1, float(settings.sandbox_cpus))
    max_output = max(1, int(settings.sandbox_max_output_chars))

    await _require_image(image, setting_name=setting_name)

    workspace = tempfile.mkdtemp(prefix="agent-sandbox-")
    try:
        # The container runs as nobody (65534); the mount must be writable by it.
        os.chmod(workspace, 0o777)
        code_path = os.path.join(workspace, filename)
        with open(code_path, "w", encoding="utf-8") as handle:
            handle.write(code)
        os.chmod(code_path, 0o644)
        container_name = f"agent-sandbox-{uuid.uuid4().hex}"
        args = _container_args(
            name=container_name,
            workspace=workspace,
            image=image,
            language=language,
            filename=filename,
            memory_mb=memory_mb,
            cpus=cpus,
        )
        started = time.perf_counter()
        try:
            run = await _docker(args, timeout=timeout)
        except FileNotFoundError as exc:
            raise ToolError(
                "Docker is not installed or not on PATH. Install Docker and pull "
                f"the sandbox image '{image}', or set APP_SANDBOX_ENABLED=false. "
                "The sandbox never falls back to host execution."
            ) from exc
        except OSError as exc:
            raise ToolError(
                f"Could not start the Docker sandbox: {exc}. Ensure the Docker "
                "daemon is reachable; no host fallback is used."
            ) from exc
        duration_ms = int((time.perf_counter() - started) * 1000)

        if run.timed_out:
            await _remove_container(container_name)

        stdout = _decode(run.stdout)
        stderr = _decode(run.stderr)
        truncated = len(stdout) > max_output or len(stderr) > max_output

        if not run.timed_out and run.exit_code == 125:
            detail = _detail(run.stderr) or "Docker could not start the container"
            raise ToolError(
                f"Docker sandbox failed to start: {detail}. Ensure the Docker "
                "daemon is running and the image is present; no host fallback is used."
            )

        return {
            "stdout": stdout[:max_output],
            "stderr": stderr[:max_output],
            "exit_code": -1 if run.timed_out else run.exit_code,
            "duration_ms": duration_ms,
            "timed_out": run.timed_out,
            "truncated": truncated,
        }
    finally:
        shutil.rmtree(workspace, ignore_errors=True)


__all__ = ["SANDBOX_TOOL_NAME", "run_code_tool"]
