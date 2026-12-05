"""Optional VAC safe REA static build evidence for benchmark sessions.

REA inspects a file on disk. Runtime FPS, hardware, and game state use separate
external telemetry APIs. No REA operation is allowed to attach to a game process.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shlex
import subprocess
from typing import Any

import psutil

from .gmod_runtime import image_architecture

_MAX_TARGET_BYTES = 512 * 1024 * 1024
_MAX_OUTPUT_BYTES = 2 * 1024 * 1024


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _static_identity(pid: int) -> dict[str, Any]:
    process = psutil.Process(int(pid))
    original = Path(process.exe())
    if original.is_symlink():
        raise ValueError("Symbolic link executables are not accepted")
    path = original.resolve()
    if not path.is_file() or path.is_symlink():
        raise ValueError("A regular executable file is required")
    size = path.stat().st_size
    if size > _MAX_TARGET_BYTES:
        raise ValueError("Executable exceeds the static evidence size limit")
    return {
        "process_name": path.name[:260],
        "image_bits": image_architecture(path),
        "executable_bytes": size,
        "executable_sha256": _sha256(path),
        "_path": path,
    }


def _parse_rea_output(text: str) -> dict[str, Any]:
    """Retain bounded technical evidence, excluding target paths and raw output."""
    data = json.loads(text)
    normalized = data.get("normalized_result") or {}
    artifact = normalized.get("artifact") or {}
    imports = normalized.get("imports")
    coverage = normalized.get("coverage")
    limitations = data.get("limitations")
    limitation_count = len(limitations) if isinstance(limitations, list) else 0
    return {
        "operation": data.get("operation"),
        "provider": (data.get("provider") or {}).get("id"),
        "coverage": coverage if isinstance(coverage, dict) else None,
        "imported_dlls": len(imports) if isinstance(imports, list) else None,
        "imported_functions": sum(len(item.get("functions") or []) for item in imports) if isinstance(imports, list) else None,
        "result_sha256": artifact.get("sha256"),
        # Tool supplied text can contain local paths. Preserve only its count and a fixed scope note.
        "limitation_count": limitation_count,
        "limitations": ["Static analysis can be incomplete and does not establish runtime behavior."] if limitation_count else [],
    }


def collect_build_evidence(pid: int, rea_command: str | None = None, timeout: float = 20.0) -> dict[str, Any]:
    """Hash the executable and optionally run a caller configured read only REA command.

    The command supports a ``{target}`` placeholder. It is split into an argument
    vector and never passed through a shell. No command runs unless explicitly set.
    """
    try:
        identity = _static_identity(pid)
    except (OSError, ValueError, psutil.Error) as exc:
        return {"status": "unavailable", "error": type(exc).__name__, "runtime_role": "none"}
    path = identity.pop("_path")
    command = rea_command if rea_command is not None else os.environ.get("PC_OPTIMIZER_REA_COMMAND", "")
    result = {
        **identity,
        "status": "fingerprinted",
        "rea_status": "not_configured",
        "runtime_role": "static_build_evidence_only",
        "vac_safety": "Disk inspection only; no injection, memory access, binary modification, or anti cheat bypass.",
    }
    if not command.strip():
        return result

    try:
        parts = shlex.split(command, posix=os.name != "nt")
        if not parts:
            return result
        if os.name == "nt":
            # Windows shlex retains matching outer quotes, which CreateProcess must not receive literally.
            parts = [part[1:-1] if len(part) >= 2 and part[0] == part[-1] and part[0] in ("\"", "'") else part for part in parts]
        argv = [part.replace("{target}", str(path)) for part in parts]
        completed = subprocess.run(
            argv,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=max(1.0, min(float(timeout), 30.0)),
            check=False,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
        if len(completed.stdout) > _MAX_OUTPUT_BYTES or len(completed.stderr) > _MAX_OUTPUT_BYTES:
            raise ValueError("REA output exceeds the evidence size limit")
        if completed.returncode != 0:
            result.update(rea_status="failed", rea_exit_code=completed.returncode)
        else:
            parsed = _parse_rea_output(completed.stdout.decode("utf-8", errors="strict"))
            unchanged = _sha256(path) == identity["executable_sha256"]
            result.update(parsed, rea_status="inspected" if unchanged else "target_changed")
            result["target_unchanged"] = unchanged
    except (OSError, ValueError, UnicodeError, json.JSONDecodeError, subprocess.SubprocessError) as exc:
        result.update(rea_status="failed", rea_error=type(exc).__name__)
    return result
