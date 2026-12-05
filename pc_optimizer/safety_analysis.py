"""Bounded configuration validation for external capture and static analysis.

This module inspects argument vectors only. It never launches REA, attaches to a
process, reads game memory, modifies a binary, or assesses an anti cheat vendor's
private detection rules.
"""
from __future__ import annotations

import os
import shlex
from typing import Any, Iterable

from .frame_capture import presentmon_policy_args

_FORBIDDEN = (
    "--inject", "--attach", "--debug", "--patch", "--write-memory",
    "readprocessmemory", "writeprocessmemory", "dllinject", "createremotethread",
)
_SHELL_OPERATORS = {";", "&", "|", ">", "<", "&&", "||"}


def _arguments(command: str | Iterable[str] | None) -> list[str]:
    if command is None:
        return []
    if isinstance(command, str):
        return shlex.split(command, posix=os.name != "nt")
    return [str(part) for part in command]


def _forbidden(arguments: Iterable[str]) -> list[str]:
    found = []
    for argument in arguments:
        lowered = argument.lower()
        if any(token in lowered for token in _FORBIDDEN):
            found.append(argument[:120])
    return found


def validate_compliance(rea_command: str | None = None,
                        presentmon_args: Iterable[str] | None = None) -> dict[str, Any]:
    """Validate the limited observable policy and report every failed check."""
    capture = list(presentmon_args) if presentmon_args is not None else presentmon_policy_args(1234)
    rea = _arguments(os.environ.get("PC_OPTIMIZER_REA_COMMAND", "") if rea_command is None else rea_command)
    checks = []

    def add(name: str, passed: bool, detail: str) -> None:
        checks.append({"name": name, "status": "PASS" if passed else "FAIL", "detail": detail})

    add("PresentMon input tracking disabled", "--no_track_input" in capture,
        "The configured capture arguments contain --no_track_input." if "--no_track_input" in capture
        else "Add --no_track_input to external frame capture.")
    pid_scoped = "--process_id" in capture and capture.index("--process_id") + 1 < len(capture)
    if pid_scoped:
        try:
            pid_scoped = int(capture[capture.index("--process_id") + 1]) > 0
        except ValueError:
            pid_scoped = False
    add("PresentMon PID scope", pid_scoped,
        "Capture is scoped to one positive process ID." if pid_scoped else "A positive --process_id value is required.")

    capture_forbidden = _forbidden(capture)
    add("Capture attachment policy", not capture_forbidden,
        "No injection, debugging, memory writing, or attachment flags were found."
        if not capture_forbidden else f"Suspicious capture arguments: {capture_forbidden}")

    rea_forbidden = _forbidden(rea)
    add("REA disk only arguments", not rea_forbidden,
        "No process attachment or memory mutation arguments were found."
        if not rea_forbidden else f"Blocked REA arguments: {rea_forbidden}")
    operators = sorted(_SHELL_OPERATORS.intersection(rea))
    add("REA shell isolation", not operators,
        "No shell operators are accepted." if not operators else f"Shell operators are not allowed: {operators}")
    add("REA target binding", not rea or any("{target}" in part for part in rea),
        "No optional REA command is configured." if not rea else
        "The command uses the validated executable placeholder." if any("{target}" in part for part in rea)
        else "The configured command must contain {target} so the inspected file is explicit.")

    passed = all(check["status"] == "PASS" for check in checks)
    return {
        "status": "COMPLIANT" if passed else "ACTION_REQUIRED",
        "scope": "Observable optimizer configuration checks only",
        "checks": checks,
        "rea_configured": bool(rea),
        "limits": (
            "This result cannot guarantee acceptance by VAC, BattlEye, EAC, Vanguard, or another anti cheat. "
            "Only the game and anti cheat vendors can determine whether a tool is allowed. "
            "The validator does not execute REA or inspect live game memory."
        ),
    }


def rea_guidance() -> str:
    return (
        "REA integration is limited to files on disk. The optimizer hashes a bounded executable, "
        "optionally invokes a caller configured argument vector without a shell, bounds output, "
        "and checks whether the file changed. It does not attach to a process, inject code, read "
        "game memory, modify a game binary, or publish decompiled content."
    )


def decompilation_guidance() -> str:
    return (
        "Live game decompilation, runtime patching, and PC reconstruction are unsupported and blocked. "
        "decomp.wtf is guidance only unless separately installed capabilities are inspected and approved. "
        "No performance or anti cheat safety claim is made for reconstructed output."
    )
