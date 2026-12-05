"""Bounded local HTML history for verified optimization policy outcomes.

The controller records state transitions rather than writing every monitoring
cycle. Entries contain executable names and policy evidence, never install
paths, player content, credentials, or claims of guaranteed performance.
"""
from __future__ import annotations

from datetime import datetime, timezone
import html
import json
import logging
import os
from pathlib import Path
import re
import tempfile
import threading
from typing import Any, Dict, Iterable, List, Optional

from . import store

log = logging.getLogger(__name__)
SCHEMA_VERSION = 1
MAX_ENTRIES = 250
LEDGER_NAME = "optimization-ledger.json"
HTML_NAME = "optimization-ledger.html"
_GAME_POLICY = {
    "gmod.exe": "gmod",
    "gmod_win64.exe": "gmod",
    "hl2.exe": "gmod",
    "cs2.exe": "cs2",
}
_POLICY_APPLICATION = {"gmod": "gmod_win64.exe", "cs2": "cs2.exe"}
# These roles were explicitly requested for visible background coordination.
# Other processes remain enforced without flooding the bounded HTML history.
_TRACKED_BACKGROUND = {
    "remoteaccesscoreclient.exe", "rac.exe", "moonlight.exe", "sunshine.exe", "parsec.exe", "remote-access-crew.exe",
    "rclone.exe", "kimi.exe", "antigravity.exe", "chatgpt.exe", "claude.exe",
    "codex.exe", "cursor.exe", "kiro.exe", "ollama.exe", "llama-server.exe",
}
_STATUS_LABELS = {
    "optimized": "Verified optimized policy",
    "configured": "Configured for next launch",
    "restart_required": "Restart required",
    "needs_attention": "Needs attention",
    "observed": "Observed",
}


def _text(value: Any, limit: int = 500) -> str:
    """Bound untrusted text and remove controls before local persistence."""
    cleaned = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", str(value))
    return cleaned.strip()[:limit]


def _application(value: Any) -> str:
    # Accept only the final name even if a caller accidentally supplies a path.
    return _text(str(value).replace("\\", "/").rsplit("/", 1)[-1], 96) or "unknown application"


def _atomic_text(path: Path, content: str) -> None:
    """Publish a complete file and reject link substitution at the destination."""
    if path.is_symlink():
        raise ValueError(f"Refusing to replace symbolic link: {path.name}")
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary: Optional[Path] = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", newline="", dir=path.parent,
            prefix=path.name + ".", suffix=".tmp", delete=False,
        ) as stream:
            temporary = Path(stream.name)
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        if path.read_text(encoding="utf-8") != content:
            raise OSError(f"Readback failed for {path.name}")
    finally:
        if temporary and temporary.exists():
            temporary.unlink()


class OptimizationLedger:
    """Record meaningful changes and render a standalone local HTML report."""

    def __init__(self, data_dir: Optional[Path] = None):
        self.data_dir = Path(data_dir) if data_dir else store.SETTINGS_FILE.parent
        self.json_path = self.data_dir / LEDGER_NAME
        self.html_path = self.data_dir / HTML_NAME
        self._lock = threading.RLock()
        self._loaded = False
        self._entries: List[Dict[str, Any]] = []
        self._last_signature: Optional[str] = None

    @staticmethod
    def _now() -> str:
        return datetime.now(timezone.utc).isoformat(timespec="seconds")

    def _load(self) -> None:
        if self._loaded:
            return
        self._loaded = True
        if not self.json_path.exists():
            return
        data = json.loads(self.json_path.read_text(encoding="utf-8"))
        if data.get("schema_version") != SCHEMA_VERSION:
            raise ValueError("Unsupported optimization ledger schema")
        entries = data.get("entries", [])
        if not isinstance(entries, list):
            raise ValueError("Optimization ledger entries are malformed")
        self._entries = entries[:MAX_ENTRIES]
        signature = data.get("last_signature")
        self._last_signature = signature if isinstance(signature, str) else None

    def _save(self) -> None:
        payload = {
            "schema_version": SCHEMA_VERSION,
            "updated_at": self._now(),
            "last_signature": self._last_signature,
            "entries": self._entries[:MAX_ENTRIES],
        }
        _atomic_text(self.json_path, json.dumps(payload, ensure_ascii=False, indent=2))
        self.write_html()

    def record_note(
        self, application: str, status: str, summary: str,
        details: Optional[Iterable[str]] = None,
    ) -> None:
        """Add a sanitized manual finding without embedding raw private logs."""
        if status not in _STATUS_LABELS:
            raise ValueError("Unknown optimization ledger status")
        with self._lock:
            self._load()
            self._entries.insert(0, {
                "recorded_at": self._now(),
                "application": _application(application),
                "status": status,
                "summary": _text(summary),
                "details": [_text(row) for row in (details or [])][:12],
            })
            self._entries = self._entries[:MAX_ENTRIES]
            self._last_signature = None
            self._save()

    def record_cycle(
        self, enforcement: Dict[str, Any], network: Dict[str, Any],
        active_games: Iterable[Dict[str, Any]],
    ) -> bool:
        """Record changed game and engine states, returning whether disk changed."""
        with self._lock:
            self._load()
            events = self._cycle_events(enforcement, network, active_games)
            signature = json.dumps(events, sort_keys=True, ensure_ascii=False)
            if signature == self._last_signature:
                return False
            self._last_signature = signature
            for event in reversed(events):
                self._entries.insert(0, {"recorded_at": self._now(), **event})
            self._entries = self._entries[:MAX_ENTRIES]
            # An empty idle cycle still invalidates the previous signature in
            # memory, but need not create an empty ledger on a fresh install.
            if events or self.json_path.exists():
                self._save()
            return bool(events)

    def _cycle_events(self, enforcement, network, active_games) -> List[Dict[str, Any]]:
        background = enforcement.get("background_performance", {})
        policies = background.get("games", {})
        applied = [row for row in enforcement.get("applied", []) if row.get("role") == "game"]
        failures = enforcement.get("failed", [])
        events: List[Dict[str, Any]] = []
        grouped: Dict[str, List[Dict[str, Any]]] = {}
        for game in active_games:
            grouped.setdefault(_application(game.get("name")).lower(), []).append(game)

        for name, games in sorted(grouped.items()):
            rows = [row for row in applied if _application(row.get("name")).lower() == name]
            failed = [row for row in failures if _application(row.get("name")).lower() == name]
            policy_name = _GAME_POLICY.get(name)
            policy = policies.get(policy_name, {}) if policy_name else {}
            policy_status = policy.get("status", "not_managed")
            network_status = network.get("status", "unknown")
            resources_ok = bool(rows) and len(rows) == len(games) and all(
                row.get("cpu_priority") == "High" and row.get("memory_priority") == 5
                for row in rows
            ) and not failed
            network_ok = network_status in {"applied", "verified"} and network.get("qos_applied") is True
            if not resources_ok or not network_ok or policy_status in {"error", "unsupported"}:
                status = "needs_attention"
            elif policy_status in {"deferred", "restore_deferred"}:
                status = "restart_required"
            else:
                status = "optimized"
            details = [
                f"Verified {len(rows)} of {len(games)} game processes at High CPU priority and memory priority 5."
                if resources_ok else "Game CPU or memory priority is not fully verified.",
                f"Scoped QoS state: {network_status}. DSCP requests priority and does not guarantee lower game ping.",
            ]
            if policy_name:
                details.append(
                    f"Background engine policy: {policy_status}. "
                    "Equal foreground and background FPS requires matched PresentMon captures."
                )
            if policy_status in {"deferred", "restore_deferred"}:
                details.append("Close the game to apply the deferred configuration, then restart the game.")
            if failed:
                details.append("Priority enforcement failed for at least one process. Inspect the local optimizer log for operating system detail.")
            summary = (
                "Game resource and network policy readback passed."
                if status == "optimized" else
                "Game optimization needs the recorded action or further diagnosis."
            )
            events.append({
                "application": _application(name), "status": status,
                "summary": summary, "details": details,
            })

        background_rows: Dict[str, List[Dict[str, Any]]] = {}
        for row in enforcement.get("applied", []):
            if row.get("role") != "background":
                continue
            name = _application(row.get("name")).lower()
            if name in _TRACKED_BACKGROUND:
                background_rows.setdefault(name, []).append(row)
        for name, rows in sorted(background_rows.items()):
            failed = [row for row in failures if _application(row.get("name")).lower() == name]
            verified = all(
                row.get("cpu_priority") == "BelowNormal" and row.get("memory_priority") == 2
                for row in rows
            ) and not failed
            details = [
                f"Verified {len(rows)} background processes at BelowNormal CPU priority and memory priority 2."
                if verified else "Background priority enforcement needs attention.",
                "Memory priority biases eviction. It does not force this application into the paging file.",
            ]
            if name == "rclone.exe" and network.get("rclone", {}).get("status") == "applied":
                details.append(
                    f"Backup bandwidth is limited to {network['rclone'].get('rate', 'the active game rate')} while the game runs."
                )
            events.append({
                "application": _application(name),
                "status": "optimized" if verified else "needs_attention",
                "summary": "Background resource policy readback passed." if verified else "Background resource policy needs attention.",
                "details": details,
            })

        # Record closed game configuration separately from live optimization.
        for policy_name, policy in sorted(policies.items()):
            application = _POLICY_APPLICATION.get(policy_name)
            policy_status = policy.get("status")
            if not application or application.lower() in grouped:
                continue
            if policy_status not in {"applied", "deferred", "error", "unsupported"}:
                continue
            status = "configured" if policy_status == "applied" else "needs_attention"
            events.append({
                "application": application,
                "status": status,
                "summary": "Background engine policy was written while the game was closed." if status == "configured" else "Background engine policy is not fully applied.",
                "details": [
                    f"Verified policy state: {policy_status}.",
                    "Start or restart the game before measuring the same foreground and background scene three times each.",
                    "Configuration support does not prove equal FPS or lower ping.",
                ],
            })
        return events

    def write_html(self) -> Path:
        """Render escaped data with no scripts, remote resources, or tracking."""
        with self._lock:
            self._load()
            rows = []
            for entry in self._entries:
                status = entry.get("status", "observed")
                label = _STATUS_LABELS.get(status, _STATUS_LABELS["observed"])
                details = "".join(
                    f"<li>{html.escape(_text(row))}</li>" for row in entry.get("details", [])
                )
                rows.append(
                    "<article class=\"entry\">"
                    f"<div class=\"meta\">{html.escape(_text(entry.get('recorded_at'), 40))} · "
                    f"{html.escape(_application(entry.get('application')))}</div>"
                    f"<h2>{html.escape(label)}</h2>"
                    f"<p>{html.escape(_text(entry.get('summary')))}</p>"
                    f"<ul>{details}</ul></article>"
                )
            body = "".join(rows) or (
                "<article class=\"entry\"><h2>No recorded transitions</h2>"
                "<p>Start the controller and run a supported game, or apply a background engine policy while the game is closed.</p></article>"
            )
            document = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="referrer" content="no-referrer">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'none'; object-src 'none'; base-uri 'none'; form-action 'none'">
<title>PC Optimizer Application Ledger</title>
<style>
:root {{ color-scheme: dark; --bg: #0d1117; --panel: #161b22; --text: #f0f6fc; --muted: #a8b3c1; --line: #30363d; --accent: #79c0ff; }}
* {{ box-sizing: border-box; }} body {{ margin: 0; background: var(--bg); color: var(--text); font: 16px/1.55 "Segoe UI", Arial, sans-serif; }}
main {{ max-width: 1000px; margin: auto; padding: 30px 20px 60px; }} h1 {{ margin-bottom: 6px; }} h2 {{ font-size: 1.05rem; color: var(--accent); margin: 8px 0; }}
.summary {{ color: var(--muted); }} .entry {{ background: var(--panel); border: 1px solid var(--line); border-radius: 8px; padding: 16px 20px; margin: 14px 0; }}
.meta {{ color: var(--muted); font-size: .9rem; }} p, li {{ max-width: 100ch; }} ul {{ margin-bottom: 0; }}
@media print {{ body {{ background: white; color: black; }} .entry {{ background: white; }} h2 {{ color: #0645ad; }} }}
</style></head><body><main>
<h1>PC Optimizer Application Ledger</h1>
<p class="summary">Generated {html.escape(self._now())}. Up to {MAX_ENTRIES} recent transitions. Local data only.</p>
<p class="summary">Verified policy means the listed operating system or configuration readback passed. It does not guarantee FPS, frame pacing, RAM residency, or game server ping.</p>
{body}</main></body></html>"""
            _atomic_text(self.html_path, document)
            return self.html_path
