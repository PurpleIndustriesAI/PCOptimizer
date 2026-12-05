"""Bounded, read-only network evidence for The Mound: Omen of Cthulhu.

The monitor uses public process/socket counters and short ICMP samples only while
TheMound-Win64-Shipping.exe is active. It never reads game memory or traffic
contents, changes game configuration, or treats a session kick as packet loss.
"""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
import ipaddress
import logging
import os
from pathlib import Path
import re
import subprocess
import sys
import threading
import time
from typing import Any, Callable, Optional

import psutil

from . import store

log = logging.getLogger(__name__)
MOUND_EXECUTABLE = "themound-win64-shipping.exe"
SAMPLE_INTERVAL_S = 60.0
PING_COUNT = 3
PING_TIMEOUT_MS = 1000
INTERNET_REFERENCE = "1.1.1.1"


def is_mound_process(name: str) -> bool:
    return (name or "").lower() == MOUND_EXECUTABLE


def build_fingerprint(executable: str) -> dict[str, Any]:
    """Return a cheap file identity; never hash a large live game during play."""
    try:
        stat = os.stat(executable)
        return {
            "file_name": Path(executable).name,
            "size_bytes": stat.st_size,
            "mtime_ns": stat.st_mtime_ns,
            "sha256": "deferred_until_game_exit; avoid a large read during gameplay",
        }
    except (OSError, ValueError) as exc:
        return {"file_name": Path(executable).name, "status": "unavailable", "reason": type(exc).__name__}


def socket_summary(pid: int) -> dict[str, Any]:
    """Summarize public socket metadata without retaining remote IP addresses."""
    try:
        connections = psutil.Process(pid).net_connections(kind="inet")
    except (psutil.Error, OSError) as exc:
        return {"status": "unavailable", "reason": type(exc).__name__}
    kinds = Counter("udp" if int(c.type) == 2 else "tcp" if int(c.type) == 1 else str(c.type) for c in connections)
    states = Counter(c.status for c in connections if c.status and c.status != "NONE")
    udp_ports = sorted({c.laddr.port for c in connections if int(c.type) == 2 and c.laddr})
    remote_tcp_ports = sorted({c.raddr.port for c in connections if int(c.type) == 1 and c.raddr})
    return {
        "status": "ok",
        "total": len(connections),
        "kinds": dict(kinds),
        "states": dict(states),
        "local_udp_ports": udp_ports[:32],
        "local_udp_ports_truncated": len(udp_ports) > 32,
        "established_remote_tcp_ports": remote_tcp_ports,
        "remote_addresses_retained": False,
        "interpretation": "Bound sockets do not prove UDP reachability, packet loss, or session health.",
    }


def _route_command() -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["route.exe", "print", "-4"], capture_output=True, text=True, timeout=3,
        creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
    )


def default_route_summary(result: subprocess.CompletedProcess[str]) -> dict[str, Any]:
    routes = []
    if result.returncode == 0:
        for line in result.stdout.splitlines():
            match = re.match(r"^\s*0\.0\.0\.0\s+0\.0\.0\.0\s+(\S+)\s+(\S+)\s+(\d+)\s*$", line)
            if match:
                routes.append({"gateway": match.group(1), "metric": int(match.group(3))})
    routes.sort(key=lambda row: row["metric"])
    return {
        "count": len(routes),
        "gateways": [row["gateway"] for row in routes],
        "preferred_gateway": routes[0]["gateway"] if routes else None,
        "multi_homed": len(routes) > 1,
        "interpretation": "Multiple default routes are a correlation lead, not proof of a disconnect cause.",
    }


def parse_ping(output: str, count: int) -> dict[str, Any]:
    times = [float(value) for value in re.findall(r"time[<=]\s*(\d+(?:\.\d+)?)\s*ms", output, re.IGNORECASE)]
    received_match = re.search(r"Received\s*=\s*(\d+)", output, re.IGNORECASE)
    lost_match = re.search(r"Lost\s*=\s*(\d+)", output, re.IGNORECASE)
    received = int(received_match.group(1)) if received_match else len(times)
    lost = int(lost_match.group(1)) if lost_match else max(0, count - received)
    return {
        "sent": count,
        "received": received,
        "lost": lost,
        "loss_pct": round(lost * 100.0 / count, 1) if count else None,
        "min_ms": min(times) if times else None,
        "max_ms": max(times) if times else None,
        "avg_ms": round(sum(times) / len(times), 1) if times else None,
        "samples_ms": times,
    }


def ping_target(target: str, count: int, runner: Callable) -> dict[str, Any]:
    ipaddress.ip_address(target)  # fixed address validation; no host lookup or shell
    count = max(1, min(PING_COUNT, int(count)))
    try:
        result = runner(["ping.exe", "-n", str(count), "-w", str(PING_TIMEOUT_MS), target])
        report = parse_ping((result.stdout or "") + "\n" + (result.stderr or ""), count)
        report["status"] = "ok" if result.returncode == 0 or report["received"] else "unavailable"
        return report
    except (OSError, subprocess.SubprocessError) as exc:
        return {"status": "unavailable", "sent": count, "reason": type(exc).__name__}


def nic_deltas(before: dict[str, Any], after: dict[str, Any]) -> dict[str, int]:
    totals = {key: 0 for key in ("errin", "errout", "dropin", "dropout")}
    for name, old in before.items():
        new = after.get(name)
        if new is None:
            continue
        for key in totals:
            totals[key] += max(0, getattr(new, key) - getattr(old, key))
    return totals


def classify_evidence(gateway: dict[str, Any], internet: dict[str, Any], nic: dict[str, int], session_event: Optional[str] = None) -> dict[str, str]:
    if session_event and "kick" in session_event.lower():
        return {
            "classification": "server_or_session",
            "reason": "A kick/host lock is a session event and is not evidence of local packet loss.",
        }
    if sum(nic.values()) > 0 or (gateway.get("loss_pct") or 0) > 0:
        return {
            "classification": "local_link_suspect",
            "reason": "Gateway loss or adapter errors/discards appeared in the same bounded sample.",
        }
    internet_avg = internet.get("avg_ms")
    internet_max = internet.get("max_ms")
    if (internet.get("loss_pct") or 0) > 0 or (
        internet_avg is not None and (internet_max or 0) - internet_avg > 40
    ):
        return {
            "classification": "upstream_path_suspect",
            "reason": "The Internet reference degraded while the local gateway remained clean; this does not identify the game server or ISP at fault.",
        }
    return {
        "classification": "inconclusive",
        "reason": "No local-link or upstream signature was captured in this short sample; server/session remains possible.",
    }


class MoundHealthMonitor:
    """Run one bounded worker for the current Mound process and stop on exit."""

    def __init__(self, directory=None, ping_runner=None, route_runner=None,
                 nic_provider=None, socket_provider=None, fingerprint_provider=None,
                 interval: float = SAMPLE_INTERVAL_S):
        self.directory = Path(directory) if directory else store.DATA_DIR
        self._ping_runner = ping_runner or self._ping_command
        self._route_runner = route_runner or _route_command
        self._nic_provider = nic_provider or (lambda: psutil.net_io_counters(pernic=True))
        self._socket_provider = socket_provider or socket_summary
        self._fingerprint_provider = fingerprint_provider or build_fingerprint
        self.interval = max(15.0, float(interval))
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._target: Optional[dict[str, Any]] = None
        self._lock = threading.Lock()
        self.latest: dict[str, Any] = {"status": "inactive", "classification": "not_collected"}
        self._last_logged_classification = None

    @staticmethod
    def _ping_command(args: list[str]) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            args, capture_output=True, text=True, timeout=(PING_TIMEOUT_MS * PING_COUNT / 1000) + 2,
            creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
        )

    @property
    def status(self) -> str:
        with self._lock:
            latest = dict(self.latest)
        if latest.get("status") == "active":
            return f"Mound network: {latest.get('classification', 'collecting')} — {latest.get('reason', 'bounded probe pending')}"
        return "Mound network monitor inactive"

    def public_state(self) -> dict[str, Any]:
        with self._lock:
            latest = dict(self.latest)
        return {key: latest.get(key) for key in ("status", "classification", "reason", "captured_at")}

    def sync(self, game: Optional[dict[str, Any]]) -> None:
        if not game or not is_mound_process(game.get("name", "")) or not game.get("pid") or not game.get("exe"):
            self.stop()
            return
        if self._target and self._target.get("pid") == game.get("pid") and self._thread and self._thread.is_alive():
            return
        self.stop()
        self._target = {"pid": int(game["pid"]), "name": MOUND_EXECUTABLE, "exe": game["exe"]}
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True, name="MoundHealth")
        self._thread.start()
        log.info("Mound network monitor started for PID %s; interval=%ss, three probes per target", game["pid"], self.interval)

    def stop(self) -> None:
        self._stop.set()
        self._target = None
        with self._lock:
            self.latest = {"status": "inactive", "classification": "not_collecting"}
        # Never wait for a ping timeout on the UI/controller thread.
        self._thread = None

    def _run(self) -> None:
        target = self._target
        stop = self._stop
        while target and not stop.is_set():
            try:
                report = self.collect_once(target)
                if stop.is_set():
                    return  # Do not publish a stale sample after exit or target replacement.
                with self._lock:
                    self.latest = report
                store._atomic_write(self.directory / "mound-health-latest.json", report)
                classification = report.get("classification")
                if classification != self._last_logged_classification:
                    log.info("Mound network evidence: %s — %s", classification, report.get("reason"))
                    self._last_logged_classification = classification
            except Exception as exc:
                log.warning("Mound network sample unavailable: %s", exc)
            stop.wait(self.interval)

    def collect_once(self, target: dict[str, Any]) -> dict[str, Any]:
        before = self._nic_provider()
        routes = default_route_summary(self._route_runner())
        gateway_address = routes.get("preferred_gateway")
        gateway = ping_target(gateway_address, PING_COUNT, self._ping_runner) if gateway_address else {"status": "unavailable", "reason": "No IPv4 default gateway"}
        internet = ping_target(INTERNET_REFERENCE, PING_COUNT, self._ping_runner)
        nic = nic_deltas(before, self._nic_provider())
        verdict = classify_evidence(gateway, internet, nic)
        return {
            "status": "active",
            "captured_at": datetime.now(timezone.utc).isoformat(),
            "game_pid": target["pid"],
            "process_name": MOUND_EXECUTABLE,
            "build": self._fingerprint_provider(target["exe"]),
            "sockets": self._socket_provider(target["pid"]),
            "routes": routes,
            "gateway": gateway,
            "internet_reference": internet,
            "nic_error_discard_deltas": nic,
            **verdict,
            "session_events": "Not captured. A visible Kick lock must be classified separately from connectivity.",
            "qos_note": "The existing reversible game QoS policy requests DSCP preference only; it cannot repair ISP loss or server/host kicks.",
            "privacy": "No remote IP addresses, packet payloads, game memory, chat, or credentials retained.",
            "limits": "Three ICMP probes per target are a short correlation sample, not continuous packet-loss measurement or proof of root cause.",
        }
