"""Non-invasive network-path measurements for benchmark RCA.

ICMP probes are reference measurements, never CS2 server latency or packet loss.
Gateway and reference probes run concurrently so their timestamps remain comparable.
"""
import concurrent.futures
import json
import logging
import math
import statistics
import subprocess
import sys
from typing import Any, Callable, Dict, Iterable, Optional

log = logging.getLogger(__name__)


def default_gateway() -> Optional[str]:
    """Return the active IPv4 default gateway without changing network state."""
    try:
        if sys.platform == "win32":
            command = [
                "powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
                "Get-NetRoute -AddressFamily IPv4 -PolicyStore ActiveStore -DestinationPrefix '0.0.0.0/0' | "
                "Where-Object { $_.NextHop -ne '0.0.0.0' } | "
                "Sort-Object @{Expression={$_.RouteMetric + $_.InterfaceMetric}} | "
                "Select-Object -First 1 -ExpandProperty NextHop | ConvertTo-Json",
            ]
            # A cold Windows networking service can take more than 3 seconds.
            # Missing the gateway must not erase the local half of path RCA.
            output = subprocess.check_output(
                command, text=True, timeout=8, stderr=subprocess.DEVNULL,
                creationflags=subprocess.CREATE_NO_WINDOW,
            ).strip()
            value = json.loads(output) if output else None
            return str(value) if value else None
        output = subprocess.check_output(
            ["ip", "route", "show", "default"], text=True, timeout=2,
            stderr=subprocess.DEVNULL,
        )
        fields = output.split()
        return fields[fields.index("via") + 1] if "via" in fields else None
    except Exception as exc:
        log.debug("Default gateway unavailable: %s", exc)
        return None


def probe_path(reference: str, gateway: Optional[str], ping: Callable[..., Optional[float]],
               timeout_ms: int = 800) -> Dict[str, Any]:
    """Measure gateway and reference at the same time; retain failures explicitly."""
    targets = {"reference": reference}
    if gateway and gateway != reference:
        targets["gateway"] = gateway
    results: Dict[str, Optional[float]] = {"reference": None, "gateway": None}
    # A bounded executor also prevents a slow ICMP timeout from delaying the other target.
    with concurrent.futures.ThreadPoolExecutor(max_workers=len(targets)) as pool:
        pending = {name: pool.submit(ping, host, timeout_ms=timeout_ms) for name, host in targets.items()}
        for name, future in pending.items():
            try:
                results[name] = future.result(timeout=max(1.0, timeout_ms / 1000 + 0.5))
            except Exception as exc:
                log.debug("ICMP %s probe failed for %s: %s", name, targets[name], exc)
    return {
        "reference_target": reference,
        "gateway_target": gateway,
        "reference_ping_ms": results["reference"],
        "gateway_ping_ms": results["gateway"],
        "reference_status": "reply" if results["reference"] is not None else "no_reply",
        "gateway_status": ("reply" if results["gateway"] is not None else "no_reply") if gateway else "unavailable",
    }


def _value(sample: Any, key: str) -> Any:
    return sample.get(key) if isinstance(sample, dict) else getattr(sample, key, None)


def _percentile(values, percentile: float) -> Optional[float]:
    if not values:
        return None
    ordered = sorted(values)
    return ordered[max(0, math.ceil(len(ordered) * percentile) - 1)]


def _series(samples: Iterable[Any], key: str, target: Optional[str]) -> Dict[str, Any]:
    rows = list(samples) if target else []
    raw = [_value(sample, key) for sample in rows]
    values = [float(value) for value in raw if isinstance(value, (int, float)) and math.isfinite(value) and value >= 0]
    return {
        "target": target or "unavailable",
        "attempts": len(rows),
        "replies": len(values),
        "loss_percent": round(100 * (len(rows) - len(values)) / len(rows), 2) if rows else None,
        "avg_ms": round(statistics.mean(values), 2) if values else None,
        "median_ms": round(statistics.median(values), 2) if values else None,
        "min_ms": round(min(values), 2) if values else None,
        "p95_ms": round(_percentile(values, 0.95), 2) if values else None,
        "max_ms": round(max(values), 2) if values else None,
        "mean_successive_jitter_ms": round(statistics.mean(abs(b - a) for a, b in zip(values, values[1:])), 2) if len(values) > 1 else None,
    }


def summarize(samples: Iterable[Any], reference: str, gateway: Optional[str]) -> Dict[str, Any]:
    """Summarize both paths and state what the observations can and cannot prove."""
    rows = list(samples)
    local = _series(rows, "gateway_ping_ms", gateway)
    remote = _series(rows, "reference_ping_ms", reference)
    if local["replies"] and (local["loss_percent"] or 0) > 0:
        interpretation = "Local-gateway ICMP loss observed; investigate the local link/router. This does not measure CS2 packet loss."
    elif remote["replies"] and (remote["loss_percent"] or 0) > 0 and local['replies'] and not (local["loss_percent"] or 0):
        interpretation = "Reference-path ICMP loss observed without gateway loss; investigate upstream/reference routing. CS2 routing may differ."
    elif (remote['loss_percent'] or 0) > 0 and not local['replies']:
        interpretation = "Reference ICMP replies are missing, but local gateway evidence is unavailable. The fault cannot be localized from these probes."
    elif local["max_ms"] is not None and local["median_ms"] is not None and local["max_ms"] >= max(20, local["median_ms"] + 15):
        interpretation = "Local-gateway ICMP spike observed; correlate with CS2-reported latency before changing settings."
    elif remote["max_ms"] is not None and remote["median_ms"] is not None and remote["max_ms"] >= remote["median_ms"] + 20:
        interpretation = "Reference-path ICMP jitter observed without proof of a CS2 server-route fault."
    else:
        interpretation = "No ICMP path fault established. CS2 server telemetry is required to diagnose CS2-only ping or loss."
    return {
        "source": "Concurrent ICMP reference probes; not CS2 server latency or packet loss",
        "reference": remote,
        "gateway": local,
        "interpretation": interpretation,
    }
