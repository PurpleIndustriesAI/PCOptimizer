"""UI Tab & Panel for Third-Party Optimal Reference Benchmarks and Red Warning Overlay History."""
from __future__ import annotations

import tkinter as tk
from tkinter import ttk
from typing import Any, Callable, Dict, Optional

from . import optimal_targets, perf_overlay


class OptimalTargetsView(ttk.Frame):
    """Displays live/session telemetry against third-party optimal reference values and red warning logs."""

    def __init__(
        self,
        parent: tk.Misc,
        get_snapshot_fn: Callable[[], Dict[str, Any]],
    ):
        super().__init__(parent, padding=8)
        self.get_snapshot_fn = get_snapshot_fn
        self.game_choice_var = tk.StringVar(value="Auto-Detect (Garry's Mod / Active Game)")
        self._build_ui()

    def _build_ui(self) -> None:
        # 1. Top Control & Overlay Status Card
        top_card = ttk.Frame(self, style="Card.TFrame", padding=10)
        top_card.pack(fill="x", pady=(0, 8))

        row1 = ttk.Frame(top_card, style="Card.TFrame")
        row1.pack(fill="x", pady=(0, 4))

        ttk.Label(
            row1,
            text="🎯 THIRD-PARTY OPTIMAL BENCHMARK TARGETS & 70% RED OVERLAY SENTINEL",
            style="CardTitle.TLabel",
        ).pack(side="left")

        ttk.Button(
            row1,
            text="🚨 Test 70% Red Overlay (6s)",
            command=self._on_test_overlay,
            style="Violet.TButton",
        ).pack(side="right", padx=(6, 0))

        ttk.Button(
            row1,
            text="🔄 Refresh Now",
            command=self.refresh_view,
            style="Accent.TButton",
        ).pack(side="right", padx=(6, 0))

        row2 = ttk.Frame(top_card, style="Card.TFrame")
        row2.pack(fill="x", pady=(2, 0))

        ttk.Label(
            row2,
            text="Reference Game Profile:",
            style="Card.TLabel",
        ).pack(side="left", padx=(0, 6))

        self.profile_combo = ttk.Combobox(
            row2,
            textvariable=self.game_choice_var,
            values=[
                "Auto-Detect (Garry's Mod / Active Game)",
                "Garry's Mod (gmod.exe)",
                "Counter-Strike 2 (cs2.exe)",
                "Halo MCC / Project Reclaimer (mcc-win64-shipping.exe)",
                "Halo Infinite (haloinfinite.exe)",
                "VRChat (vrchat.exe)",
            ],
            state="readonly",
            width=44,
        )
        self.profile_combo.pack(side="left", padx=(0, 12))
        self.profile_combo.bind("<<ComboboxSelected>>", lambda _e: self.refresh_view())

        self.overlay_status_lbl = ttk.Label(
            row2,
            text="● 70% Opacity Red Warning Overlay: Armed (Lower-Right Click-Through)",
            font=("Segoe UI", 9, "bold"),
            foreground="#2ea043",
            style="Card.TLabel",
        )
        self.overlay_status_lbl.pack(side="left", fill="x", expand=True)

        # 2. Third-Party Optimal Benchmarks Table
        bench_hdr = ttk.Frame(self)
        bench_hdr.pack(fill="x", pady=(0, 4))
        ttk.Label(
            bench_hdr,
            text="LIVE TELEMETRY vs. AUTHORITATIVE THIRD-PARTY OPTIMAL VALUES (i5-12400 + RTX 4070 1080p / Source / QoS)",
            font=("Segoe UI", 9, "bold"),
            foreground="#58a6ff",
        ).pack(side="left")

        table_frame = ttk.Frame(self)
        table_frame.pack(fill="both", expand=True, pady=(0, 8))

        cols = ("metric", "measured", "optimal", "thresholds", "grade", "source")
        self.targets_tree = ttk.Treeview(
            table_frame, columns=cols, show="headings", selectmode="browse", height=11
        )
        headings = {
            "metric": ("Metric", 215, "w"),
            "measured": ("Live / Measured Value", 175, "w"),
            "optimal": ("3rd-Party Optimal Target", 215, "w"),
            "thresholds": ("Warn / Critical Thresholds", 220, "w"),
            "grade": ("Grade", 95, "center"),
            "source": ("Authoritative 3rd-Party Source", 290, "w"),
        }
        for cid, (label, width, anchor) in headings.items():
            self.targets_tree.heading(cid, text=label)
            self.targets_tree.column(
                cid, width=width, minwidth=75, stretch=cid in ("optimal", "source"), anchor=anchor
            )

        self.targets_tree.tag_configure("OPTIMAL", foreground="#56d364")
        self.targets_tree.tag_configure("GOOD", foreground="#79c0ff")
        self.targets_tree.tag_configure("OK", foreground="#c9d1d9")
        self.targets_tree.tag_configure("WARN", foreground="#d29922")
        self.targets_tree.tag_configure("CRITICAL", foreground="#ff7b72")
        self.targets_tree.tag_configure("IDLE / N/A", foreground="#8b949e")

        t_sc_y = ttk.Scrollbar(table_frame, orient="vertical", command=self.targets_tree.yview)
        t_sc_x = ttk.Scrollbar(table_frame, orient="horizontal", command=self.targets_tree.xview)
        self.targets_tree.configure(yscrollcommand=t_sc_y.set, xscrollcommand=t_sc_x.set)
        t_sc_y.pack(side="right", fill="y")
        t_sc_x.pack(side="bottom", fill="x")
        self.targets_tree.pack(side="left", fill="both", expand=True)

        # 3. Recent 70% Opacity Red Overlay Warning Log Table
        warn_hdr = ttk.Frame(self)
        warn_hdr.pack(fill="x", pady=(2, 4))
        ttk.Label(
            warn_hdr,
            text="RECENT 70% OPACITY RED OVERLAY WARNING LOG (%LOCALAPPDATA%\\PCOptimizer\\perf-warnings.jsonl)",
            font=("Segoe UI", 9, "bold"),
            foreground="#ff7b72",
        ).pack(side="left")

        warn_frame = ttk.Frame(self)
        warn_frame.pack(fill="both", expand=True)

        w_cols = ("time", "game", "headline", "why", "fps", "p99", "ping")
        self.warn_tree = ttk.Treeview(
            warn_frame, columns=w_cols, show="headings", selectmode="browse", height=6
        )
        w_headings = {
            "time": ("Timestamp", 145, "w"),
            "game": ("Game", 95, "w"),
            "headline": ("Red Overlay Warning Headline", 240, "w"),
            "why": ("WHY (Root-Cause Attribution)", 340, "w"),
            "fps": ("FPS / 1% Low", 110, "center"),
            "p99": ("P99 / Max ms", 110, "center"),
            "ping": ("Server Ping", 125, "center"),
        }
        for cid, (label, width, anchor) in w_headings.items():
            self.warn_tree.heading(cid, text=label)
            self.warn_tree.column(
                cid, width=width, minwidth=70, stretch=cid in ("headline", "why"), anchor=anchor
            )

        self.warn_tree.tag_configure("warn_row", foreground="#ffa198")

        w_sc_y = ttk.Scrollbar(warn_frame, orient="vertical", command=self.warn_tree.yview)
        w_sc_x = ttk.Scrollbar(warn_frame, orient="horizontal", command=self.warn_tree.xview)
        self.warn_tree.configure(yscrollcommand=w_sc_y.set, xscrollcommand=w_sc_x.set)
        w_sc_y.pack(side="right", fill="y")
        w_sc_x.pack(side="bottom", fill="x")
        self.warn_tree.pack(side="left", fill="both", expand=True)

    def _selected_game_override(self, default_game: Optional[str]) -> str:
        choice = self.game_choice_var.get()
        if "cs2" in choice.lower():
            return "cs2.exe"
        if "mcc" in choice.lower() or "reclaimer" in choice.lower():
            return "mcc-win64-shipping.exe"
        if "infinite" in choice.lower():
            return "haloinfinite.exe"
        if "vrchat" in choice.lower():
            return "vrchat.exe"
        if "garry" in choice.lower() and "auto" not in choice.lower():
            return "gmod.exe"
        return default_game or "gmod.exe"

    def _on_test_overlay(self) -> None:
        perf_overlay.trigger_test_warning(duration_seconds=6.0)
        self.refresh_view()

    def refresh_view(self, snapshot: Optional[Dict[str, Any]] = None) -> None:
        snap = snapshot if snapshot is not None else self.get_snapshot_fn()
        game_name = self._selected_game_override(snap.get("game_name"))
        rows = optimal_targets.evaluate_metrics_against_third_party(snap, game_name=game_name)

        self.targets_tree.delete(*self.targets_tree.get_children())
        for r in rows:
            grade = r["grade"]
            self.targets_tree.insert(
                "",
                "end",
                values=(
                    r["metric"],
                    r["measured"],
                    r["optimal"],
                    r["thresholds"],
                    grade,
                    r["source"],
                ),
                tags=(grade if grade in ("OPTIMAL", "GOOD", "OK", "WARN", "CRITICAL") else "IDLE / N/A",),
            )

        # Update overlay status label
        w_state = perf_overlay.read_warning_state()
        if w_state.get("active"):
            self.overlay_status_lbl.config(
                text=f"🚨 OVERLAY ACTIVE (70% Red Lower-Right): {w_state.get('headline', '')} | {w_state.get('why_line', '')}",
                foreground="#ff7b72",
            )
        else:
            self.overlay_status_lbl.config(
                text="● 70% Opacity Red Warning Overlay: Armed & Standby (Click-Through Lower-Right, Zero Focus Steal)",
                foreground="#2ea043",
            )

        # Populate recent warnings table
        warnings = list(reversed(perf_overlay.tail_warnings(limit=25)))
        self.warn_tree.delete(*self.warn_tree.get_children())
        for w in warnings:
            m = w.get("metrics") or {}
            fps_v = m.get("avg_fps")
            low_v = m.get("one_percent_low_fps")
            p99_v = m.get("frame_time_p99_ms")
            max_v = m.get("max_frame_time_ms")
            ping_v = m.get("ping_ms")
            fps_txt = f"{fps_v} / {low_v}" if fps_v is not None else "N/A"
            p99_txt = f"{p99_v} / {max_v} ms" if p99_v is not None else "N/A"
            ping_txt = f"{ping_v} ms ({m.get('ping_source') or 'Net'})" if ping_v is not None else "N/A"
            self.warn_tree.insert(
                "",
                "end",
                values=(
                    w.get("timestamp", ""),
                    w.get("game_name", "gmod.exe"),
                    w.get("headline", ""),
                    w.get("why_line", ""),
                    fps_txt,
                    p99_txt,
                    ping_txt,
                ),
                tags=("warn_row",),
            )
