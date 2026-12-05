"""Dependency free benchmark charts with explicit units and missing data gaps."""
from __future__ import annotations

import math
from datetime import datetime
import tkinter as tk
from tkinter import ttk
from typing import Any


METRICS = {
    "FPS": ("fps", "FPS"),
    "Frame time": ("frame_time_ms", "ms"),
    "Render present latency": ("render_latency_ms", "ms"),
    "Render present latency p99": ("render_latency_p99_ms", "ms"),
    "Candidate endpoint ICMP": ("candidate_ping_ms", "ms"),
    "Candidate successive jitter": ("candidate_jitter_ms", "ms"),
    "WiFi signal": ("wifi_signal_percent", "%"),
    "WiFi RSSI": ("wifi_rssi_dbm", "dBm"),
    "WiFi receive rate": ("wifi_receive_mbps", "Mb/s"),
    "WiFi transmit rate": ("wifi_transmit_mbps", "Mb/s"),
    "Reference ICMP": ("reference_ping_ms", "ms"),
    "Gateway ICMP": ("gateway_ping_ms", "ms"),
    "Reference successive jitter": ("reference_jitter_ms", "ms"),
    "Gateway successive jitter": ("gateway_jitter_ms", "ms"),
    "CPU load": ("cpu_util_pct", "%"),
    "Busiest CPU core": ("cpu_peak_core_pct", "% of one logical CPU"),
    "GPU load": ("gpu_util_pct", "%"),
    "CPU frequency": ("cpu_freq_mhz", "MHz"),
    "GPU clock": ("gpu_clock_mhz", "MHz"),
    "CPU temperature": ("cpu_temp_c", "°C"),
    "GPU temperature": ("gpu_temp_c", "°C"),
    "GPU power": ("gpu_watts", "W"),
    "Estimated CPU power": ("cpu_watts", "W"),
    "Estimated system power": ("total_system_watts", "W"),
    "RAM used": ("ram_used_mb", "MB"),
    "RAM available": ("ram_free_mb", "MB"),
    "VRAM used": ("vram_used_mb", "MB"),
    "Swap used": ("swap_used_mb", "MB"),
    "Disk read": ("disk_read_mb_s", "MB/s"),
    "Disk write": ("disk_write_mb_s", "MB/s"),
    "Network download": ("net_down_kb_s", "KB/s"),
    "Network upload": ("net_up_kb_s", "KB/s"),
}


def series_for(samples: list[dict[str, Any]], key: str) -> list[float | None]:
    """Extract a numeric series and compute jitter only between adjacent replies."""
    if not key.endswith("_jitter_ms"):
        return [float(row[key]) if isinstance(row.get(key), (int, float)) and not isinstance(row.get(key), bool)
                and math.isfinite(float(row[key])) else None for row in samples]
    source = {
        "reference_jitter_ms": "reference_ping_ms",
        "gateway_jitter_ms": "gateway_ping_ms",
        "candidate_jitter_ms": "candidate_ping_ms",
    }.get(key)
    if source is None:
        return [None for _ in samples]
    values = series_for(samples, source)
    output: list[float | None] = [None] if values else []
    for previous, current in zip(values, values[1:]):
        output.append(abs(current - previous) if previous is not None and current is not None else None)
    return output


def smoothed(values: list[float | None], window: int) -> list[float | None]:
    """Apply a centered moving average without bridging missing measurements."""
    if window <= 1:
        return values
    output = []
    radius = window // 2
    for index in range(len(values)):
        if values[index] is None:
            output.append(None)
            continue
        start, end = index, index + 1
        while start > max(0, index - radius) and values[start - 1] is not None:
            start -= 1
        while end < min(len(values), index + radius + 1) and values[end] is not None:
            end += 1
        nearby = values[start:end]
        output.append(sum(nearby) / len(nearby) if nearby else None)
    return output


class TelemetryChart(ttk.Frame):
    """Responsive line chart for any retained benchmark sample field."""

    def __init__(self, parent):
        super().__init__(parent)
        self.samples: list[dict[str, Any]] = []
        self.session_source = "Source retained in benchmark details"
        self.metric = tk.StringVar(value="Frame time")
        self.smoothing = tk.StringVar(value="1")
        controls = ttk.Frame(self)
        controls.pack(fill="x")
        ttk.Label(controls, text="Chart metric").pack(side="left")
        combo = ttk.Combobox(controls, textvariable=self.metric, values=list(METRICS), state="readonly", width=28)
        combo.pack(side="left", padx=5)
        combo.bind("<<ComboboxSelected>>", lambda event: self.draw())
        ttk.Label(controls, text="Curve smoothing").pack(side="left", padx=(10, 3))
        smooth = ttk.Combobox(controls, textvariable=self.smoothing, values=["1", "3", "5", "9"], state="readonly", width=4)
        smooth.pack(side="left")
        smooth.bind("<<ComboboxSelected>>", lambda event: self.draw())
        self.summary = tk.StringVar(value="Select a benchmark with retained samples")
        summary_label = ttk.Label(self, textvariable=self.summary, foreground="#8b949e", justify="left")
        summary_label.pack(fill="x")
        summary_label.bind("<Configure>", lambda event: event.widget.configure(wraplength=max(160, event.width)))
        self.canvas = tk.Canvas(self, height=210, background="#0d1117", highlightthickness=0)
        self.canvas.pack(fill="both", expand=True)
        self.canvas.bind("<Configure>", lambda event: self.draw())

    def set_session(self, session: dict[str, Any]):
        self.samples = list(session.get("samples", []))
        self.session_source = session.get("fps_source", "Frame source unavailable")
        self.draw()

    def draw(self):
        self.canvas.delete("all")
        width = max(300, self.canvas.winfo_width())
        height = max(180, self.canvas.winfo_height())
        if not self.samples:
            self.summary.set("No retained samples in this session")
            return
        key, unit = METRICS[self.metric.get()]
        raw = series_for(self.samples, key)
        values = smoothed(raw, int(self.smoothing.get()))
        measured = [value for value in values if value is not None]
        count = sum(value is not None for value in raw)
        if not measured:
            self.summary.set(f"{self.metric.get()} unavailable in all {len(raw)} samples")
            self.canvas.create_text(width / 2, height / 2, text="No measured values", fill="#8b949e")
            return
        low, high = min(measured), max(measured)
        padding = max(1.0, (high - low) * .1)
        low = low - padding if low < 0 else max(0.0, low - padding)
        high += padding
        left, right, top, bottom = 64, width - 18, 18, height - 32
        try:
            timestamps = [datetime.fromisoformat(row['timestamp']).timestamp() for row in self.samples]
            elapsed = [stamp - timestamps[0] for stamp in timestamps]
            if any(b < a for a, b in zip(elapsed, elapsed[1:])):
                raise ValueError('Nonmonotonic samples')
            axis = f"Elapsed {elapsed[-1]:.1f} seconds from first retained sample"
        except (KeyError, ValueError, TypeError, OverflowError, OSError):
            elapsed = list(range(len(values)))
            axis = f"Sample index across {len(values)} retained samples; timestamps unavailable"
        for index in range(5):
            y = top + (bottom - top) * index / 4
            value = high - (high - low) * index / 4
            self.canvas.create_line(left, y, right, y, fill="#21262d")
            self.canvas.create_text(left - 7, y, text=f"{value:.1f}", fill="#8b949e", anchor="e", font=("Segoe UI", 8))
        points = []
        previous_index = None
        for index, value in enumerate(values):
            if value is None:
                previous_index = None
                continue
            x = left + (right - left) * elapsed[index] / max(.001, elapsed[-1])
            y = bottom - (bottom - top) * (value - low) / max(.0001, high - low)
            self.canvas.create_oval(x - 2, y - 2, x + 2, y + 2, fill="#58a6ff", outline="")
            if previous_index is not None and index == previous_index + 1:
                points.extend((x, y))
            else:
                if len(points) >= 4:
                    self.canvas.create_line(*points, fill="#58a6ff", width=2)
                points = [x, y]
            previous_index = index
        if len(points) >= 4:
            self.canvas.create_line(*points, fill="#58a6ff", width=2)
        self.canvas.create_text((left + right) / 2, height - 10,
                                text=axis, fill="#8b949e")
        source = (self.session_source if key in ('fps', 'frame_time_ms', 'render_latency_ms', 'render_latency_p99_ms')
                  else 'ICMP probe, not game latency' if 'ping' in key or 'jitter' in key
                  else 'Windows current connection' if key.startswith('wifi_')
                  else 'Configured model estimate' if key in ('cpu_watts', 'total_system_watts')
                  else 'OS or vendor sensor; system wide; see benchmark inventory')
        self.summary.set(f"{self.metric.get()} | {count} measured of {len(raw)} samples | min {min(measured):.2f} {unit} | max {max(measured):.2f} {unit}\n{source} | smoothing {self.smoothing.get()} samples")
