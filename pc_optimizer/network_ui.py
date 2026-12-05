"""Visible, read only network diagnostics with explicit external research consent."""
from __future__ import annotations

import json
import queue
import threading
import tkinter as tk
from tkinter import ttk
from typing import Any, Callable, Optional

from . import benchmark, network_sensing, provider_research, store


class NetworkDiagnostics(ttk.Frame):
    """Separate observed facts, candidates, unavailable metrics, and inferences."""

    def __init__(self, parent, game_pid: Optional[Callable[[], Optional[int]]] = None):
        super().__init__(parent, padding=6)
        self.game_pid = game_pid or (lambda: None)
        self.candidates: list[dict[str, Any]] = []
        self.placement_samples: list[dict[str, Any]] = []
        self.latest_wifi: dict[str, Any] = {}
        self._results = queue.SimpleQueue()
        self._busy = threading.Lock()
        self.after(50, self._drain_results)
        self.canvas = tk.Canvas(self, background="#0d1117", highlightthickness=0)
        scrollbar = ttk.Scrollbar(self, orient="vertical", command=self.canvas.yview)
        self.content = ttk.Frame(self.canvas)
        self.window = self.canvas.create_window((0, 0), window=self.content, anchor="nw")
        self.canvas.configure(yscrollcommand=scrollbar.set)
        self.canvas.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")
        self.content.bind("<Configure>", lambda event: self.canvas.configure(scrollregion=self.canvas.bbox("all")))
        self.canvas.bind("<Configure>", self._fit_content)
        self.canvas.bind("<MouseWheel>", self._wheel)

        self._section("Measurement Scope",
            "Local readings start only when you request them. A process remote socket is a candidate, not a confirmed game server. "
            "UDP inventories often omit the remote address. This release does not include PID scoped Kernel Network ETW, so Tarkov and other UDP server identity remains unconfirmed. "
            "ICMP measures an endpoint that replies to ICMP, not in game latency or packet loss.")

        self._section("Current WiFi Connection")
        self.wifi_text = tk.StringVar(value="No local WiFi reading has been requested.")
        self._label(self.wifi_text)
        wifi_buttons = ttk.Frame(self.content, style="Card.TFrame")
        wifi_buttons.pack(fill="x", padx=8, pady=4)
        ttk.Button(wifi_buttons, text="Read Current Connection", command=self.refresh_local).pack(side="left")
        ttk.Button(wifi_buttons, text="Add Placement Sample", command=self.add_placement).pack(side="left", padx=5)
        ttk.Button(wifi_buttons, text="Clear Placement Samples", command=self.clear_placements).pack(side="left")
        self._flow(wifi_buttons)
        self.placement_label = tk.StringVar(value="Desk")
        self._entry_row("Placement label", self.placement_label)
        self.cellular_text = tk.StringVar(value="Cellular capability has not been queried. RSRP, RSRQ, SINR, and tower identity require a supported MBIM or vendor provider.")
        self._label(self.cellular_text)
        self.placement_canvas = tk.Canvas(self.content, height=150, background="#161b22", highlightthickness=0)
        self.placement_canvas.pack(fill="x", padx=8, pady=5)
        self.placement_canvas.bind("<Configure>", lambda event: self.draw_placements())

        self._section("Process Socket Candidates")
        pid_bar = ttk.Frame(self.content, style="Card.TFrame")
        pid_bar.pack(fill="x", padx=8, pady=4)
        ttk.Label(pid_bar, text="Game PID, blank uses current detection", style="Card.TLabel").pack(side="left")
        self.pid = tk.StringVar()
        ttk.Entry(pid_bar, textvariable=self.pid, width=9).pack(side="left", padx=5)
        ttk.Button(pid_bar, text="Discover Candidates", command=self.discover).pack(side="left")
        self._flow(pid_bar)
        columns = ("protocol", "address", "port", "scope", "status")
        self.tree = ttk.Treeview(self.content, columns=columns, show="headings", height=6)
        headings = {"protocol": "Protocol", "address": "Candidate IP", "port": "Port", "scope": "Scope", "status": "Socket state"}
        for key, title in headings.items():
            self.tree.heading(key, text=title)
            self.tree.column(key, width=130 if key == "address" else 90, anchor="w")
        self.tree.pack(fill="x", padx=8, pady=4)
        tree_scroll = ttk.Scrollbar(self.content, orient="horizontal", command=self.tree.xview)
        tree_scroll.pack(fill="x", padx=8)
        self.tree.configure(xscrollcommand=tree_scroll.set)
        endpoint_buttons = ttk.Frame(self.content, style="Card.TFrame")
        endpoint_buttons.pack(fill="x", padx=8, pady=4)
        ttk.Button(endpoint_buttons, text="Probe Selected Candidate with ICMP", command=self.probe_selected).pack(side="left")
        ttk.Button(endpoint_buttons, text="Enable Candidate ICMP in Benchmarks", command=self.enable_candidate_benchmark).pack(side="left", padx=5)
        ttk.Button(endpoint_buttons, text="Disable Candidate Benchmark ICMP", command=self.disable_candidate_benchmark).pack(side="left", padx=5)
        self._flow(endpoint_buttons)
        self.endpoint_text = tk.StringVar(value="No candidate has been discovered. No automatic endpoint probing occurs.")
        self._label(self.endpoint_text)

        self._section("Optional External Provider Research",
            "Nothing is sent externally until you enable consent and start a request. Use a broad region only. "
            "Provider notices are unverified source text. They do not prove a local route fault or recommend a better provider by themselves. "
            "Endpoint research sends the selected public IP only to the HTTPS service URL you configure.")
        self.consent = tk.BooleanVar(value=False)
        ttk.Checkbutton(self.content, variable=self.consent,
                        text="I consent to the specific external requests below").pack(anchor="w", padx=8, pady=4)
        self.provider = tk.StringVar()
        self.region = tk.StringVar()
        self.notice_url = tk.StringVar()
        self.endpoint_url = tk.StringVar()
        self._entry_row("Provider name", self.provider)
        self._entry_row("Broad region", self.region)
        self._entry_row("Provider notice HTTPS URL", self.notice_url)
        self._entry_row("Optional endpoint HTTPS URL containing {ip}", self.endpoint_url)
        research_buttons = ttk.Frame(self.content, style="Card.TFrame")
        research_buttons.pack(fill="x", padx=8, pady=4)
        ttk.Button(research_buttons, text="Read Provider Notice", command=self.read_provider).pack(side="left")
        ttk.Button(research_buttons, text="Research Selected Candidate", command=self.read_endpoint).pack(side="left", padx=5)
        self._flow(research_buttons)
        self.research_text = tk.StringVar(value="External research is off.")
        self._label(self.research_text)

        self._section("Missing Data and Interpretation",
            "WiFi signal percent is never converted into invented dBm. RSSI is shown only when Windows reports it. "
            "Channel alone does not prove the band. Ordinary phone tethering does not expose cellular radio metrics. "
            "Record at least three samples at each marked placement. Signal variation cannot identify a wall, tower, interference source, or line of sight. "
            "No adapter, router, firewall, game, driver, or location setting is changed by this page.")

    def _section(self, title: str, text: Optional[str] = None) -> None:
        card = ttk.Frame(self.content, style="Card.TFrame", padding=10)
        card.pack(fill="x", expand=True, pady=5)
        ttk.Label(card, text=title, style="CardTitle.TLabel").pack(anchor="w")
        if text:
            label = ttk.Label(card, text=text, style="Card.TLabel", justify="left")
            label.pack(fill="x", pady=(4, 0))
            label.bind("<Configure>", lambda event: event.widget.configure(wraplength=max(100, event.width)))

    def _label(self, variable: tk.StringVar) -> None:
        label = ttk.Label(self.content, textvariable=variable, style="Card.TLabel", justify="left")
        label.pack(fill="x", padx=8, pady=4)
        label.bind("<Configure>", lambda event: event.widget.configure(wraplength=max(100, event.width)))

    def _entry_row(self, title: str, variable: tk.StringVar) -> None:
        ttk.Label(self.content, text=title, style="Card.TLabel").pack(anchor="w", padx=8)
        ttk.Entry(self.content, textvariable=variable).pack(fill="x", padx=8, pady=(0, 4))

    def _fit_content(self, event) -> None:
        self.canvas.itemconfigure(self.window, width=event.width)

    def _flow(self, frame) -> None:
        """Wrap controls into rows within the available width."""
        children = list(frame.winfo_children())
        for child in children:
            child.pack_forget()
        def arrange(event=None):
            width = max(200, frame.winfo_width())
            row = column = used = 0
            for child in children:
                wanted = child.winfo_reqwidth() + 10
                if used and used + wanted > width:
                    row, column, used = row + 1, 0, 0
                child.grid(row=row, column=column, sticky="w", padx=(0, 5), pady=2)
                column, used = column + 1, used + wanted
        frame.bind("<Configure>", arrange)
        self.after_idle(arrange)

    def _wheel(self, event) -> str:
        self.canvas.yview_scroll(int(-event.delta / 120), "units")
        return "break"

    def _background(self, action) -> None:
        if not self._busy.acquire(blocking=False):
            self.research_text.set("A diagnostic request is already running. Wait for its result.")
            return
        def run():
            try:
                action()
            except Exception as exc:
                self._set(self.research_text, f"Diagnostic unavailable: {str(exc)[:300]}")
            finally:
                self._busy.release()
        threading.Thread(target=run, daemon=True, name="NetworkDiagnosticsWorker").start()

    def _drain_results(self) -> None:
        while not self._results.empty():
            self._results.get_nowait()()
        self.after(50, self._drain_results)

    def _set(self, variable: tk.StringVar, value: str) -> None:
        self._results.put(lambda: variable.set(value))

    def refresh_local(self) -> None:
        self.wifi_text.set("Reading the current WiFi connection and adapter capabilities.")
        self._background(self._refresh_local_worker)

    def _refresh_local_worker(self) -> None:
        wifi = network_sensing.get_wifi_snapshot()
        cellular = network_sensing.get_cellular_snapshot()
        self.latest_wifi = wifi
        lines = [f"Status: {wifi.get('status')}"]
        for row in wifi.get("interfaces", []):
            lines.append(json.dumps(row, ensure_ascii=False))
        lines.append(wifi.get("limits", wifi.get("error", "")))
        self._set(self.wifi_text, "\n".join(lines))
        self._set(self.cellular_text, json.dumps(cellular, ensure_ascii=False, indent=2))

    def discover(self) -> None:
        try:
            pid = int(self.pid.get()) if self.pid.get().strip() else self.game_pid()
            if not pid or pid <= 0:
                self.endpoint_text.set("Enter a running game PID or start a supported game first.")
                return
        except ValueError:
            self.endpoint_text.set("PID must be a whole number.")
            return
        self.endpoint_text.set("Reading process attributed sockets without inspecting traffic content.")
        self._background(lambda: self._discover_worker(pid))

    def _discover_worker(self, pid: int) -> None:
        result = network_sensing.discover_endpoints(pid)
        def show() -> None:
            self.candidates = result["candidates"]
            self.tree.delete(*self.tree.get_children())
            for index, row in enumerate(self.candidates):
                self.tree.insert("", "end", iid=str(index), values=tuple(row[key] for key in ("protocol", "address", "port", "scope", "status")))
            self.endpoint_text.set(json.dumps(result, ensure_ascii=False, indent=2))
        self._results.put(show)

    def _selected_candidate(self) -> Optional[dict[str, Any]]:
        selection = self.tree.selection()
        if not selection:
            self.endpoint_text.set("Select a candidate row first.")
            return None
        return self.candidates[int(selection[0])]

    def probe_selected(self) -> None:
        row = self._selected_candidate()
        if not row:
            return
        address = row["address"]
        self.endpoint_text.set(f"One ICMP request to candidate {address}. This is not in game latency.")
        def worker() -> None:
            measured = benchmark.measure_ping(address, timeout_ms=1200)
            value = f"{measured:.1f} ms" if measured is not None else "No ICMP reply"
            self._set(self.endpoint_text, f"Candidate {address}: {value}. One reply cannot establish jitter, server identity, or game latency.")
        self._background(worker)

    def enable_candidate_benchmark(self) -> None:
        row = self._selected_candidate()
        if not row:
            return
        if row["scope"] != "public":
            self.endpoint_text.set("Only a public candidate can be enabled for benchmark ICMP. Identity remains unconfirmed.")
            return
        settings = store.load_settings()
        settings["network_candidate_probe"] = True
        settings["network_candidate_address"] = row["address"]
        if store.save_settings(settings):
            self.endpoint_text.set(f"Candidate ICMP enabled for future benchmarks: {row['address']}. This is not confirmed game server latency.")
        else:
            self.endpoint_text.set("Candidate benchmark preference could not be saved.")

    def disable_candidate_benchmark(self) -> None:
        settings = store.load_settings()
        settings["network_candidate_probe"] = False
        settings.pop("network_candidate_address", None)
        self.endpoint_text.set("Candidate benchmark ICMP disabled." if store.save_settings(settings) else "Preference could not be saved.")

    def add_placement(self) -> None:
        label = self.placement_label.get().strip()[:40] or "Unlabeled"
        def worker():
            wifi = network_sensing.get_wifi_snapshot()
            connected = next((row for row in wifi.get("interfaces", []) if row.get("connected")), None)
            if not connected:
                self._set(self.wifi_text, "No connected WiFi measurement is available for this placement.")
                return
            sample = dict(connected, placement=label, timestamp=wifi.get("timestamp"))
            def show():
                self.placement_samples.append(sample)
                self.placement_samples[:] = self.placement_samples[-120:]
                self.wifi_text.set(f"Recorded fresh placement reading: {label} at {sample['timestamp']}")
                self.draw_placements()
            self._results.put(show)
        self._background(worker)

    def clear_placements(self) -> None:
        self.placement_samples.clear()
        self.draw_placements()

    def draw_placements(self) -> None:
        canvas = self.placement_canvas
        canvas.delete("all")
        width = max(300, canvas.winfo_width())
        values = [row.get("signal_percent") for row in self.placement_samples if isinstance(row.get("signal_percent"), (int, float))]
        if not values:
            canvas.create_text(width / 2, 70, text="No measured placement samples", fill="#8b949e")
            return
        for index, value in enumerate(values):
            x = 20 + index * min(90, (width - 40) / max(1, len(values)))
            height = max(2, value)
            canvas.create_rectangle(x, 125 - height, x + 35, 125, fill="#58a6ff")
            canvas.create_text(x + 17, 138, text=f"{index + 1}: {value}%", fill="#c9d1d9")
        result = network_sensing.placement_observation(self.placement_samples)
        canvas.create_text(width / 2, 12, text=result["detail"], fill="#8b949e", width=width - 20, anchor="n")

    def read_provider(self) -> None:
        if not self.consent.get():
            self.research_text.set("External research requires explicit consent.")
            return
        self.research_text.set("Requesting only the provider notice URL you entered.")
        args = (self.provider.get(), self.region.get(), self.notice_url.get())
        self._background(lambda: self._set(self.research_text, json.dumps(
            provider_research.research_provider(*args, consent=True), ensure_ascii=False, indent=2)))

    def read_endpoint(self) -> None:
        row = self._selected_candidate()
        if not row:
            return
        if not self.consent.get():
            self.research_text.set("External research requires explicit consent.")
            return
        if not self.endpoint_url.get().strip():
            self.research_text.set("Enter your chosen HTTPS endpoint research URL containing {ip}.")
            return
        self.research_text.set("Sending the selected candidate IP only to your configured service.")
        query_url = self.endpoint_url.get()
        self._background(lambda: self._set(self.research_text, json.dumps(
            provider_research.research_endpoint(row["address"], query_url, consent=True), ensure_ascii=False, indent=2)))
