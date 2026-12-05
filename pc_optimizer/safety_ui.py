"""Scrollable safety and static analysis information for the desktop application."""
from __future__ import annotations

import tkinter as tk
from tkinter import ttk
import queue
import threading
import webbrowser

from . import safety_analysis, security_posture


class SafetyAnalysis(ttk.Frame):
    """Show bounded validation results without executing analysis commands."""

    def __init__(self, parent):
        super().__init__(parent, padding=6)
        self.canvas = tk.Canvas(self, background="#0d1117", highlightthickness=0)
        scrollbar = ttk.Scrollbar(self, orient="vertical", command=self.canvas.yview)
        self.content = ttk.Frame(self.canvas)
        self.window = self.canvas.create_window((0, 0), window=self.content, anchor="nw")
        self.canvas.configure(yscrollcommand=scrollbar.set)
        self.canvas.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")
        self.content.bind("<Configure>", lambda event: self.canvas.configure(scrollregion=self.canvas.bbox("all")))
        self.canvas.bind("<Configure>", lambda event: self.canvas.itemconfigure(self.window, width=event.width))
        self.events = queue.SimpleQueue()
        self.checking = False
        self.after(100, self._drain)
        self._section('Reclaimer audio and exit diagnostics',
            'The controller observes dated game logs, missing sound assets, audio output errors, '
            'window hangs and process exit codes. Menu sound does not prove gameplay sound works. '
            'An exit is not automatically classified as a crash. No audio or chat is recorded. '
            'The volume repair sets master and gameplay volume to 100 percent and unmutes, once the game is closed.')
        self.reclaimer_text = tk.StringVar(value='Read the latest local diagnostic state or queue a backed up volume repair.')
        ttk.Label(self.content, textvariable=self.reclaimer_text, wraplength=740, justify='left').pack(fill='x', padx=8)
        ttk.Button(self.content, text='Read Reclaimer diagnostics', command=self.read_reclaimer).pack(anchor='w', padx=8, pady=4)
        ttk.Button(self.content, text='Repair gameplay volume when game is closed', command=self.repair_reclaimer).pack(anchor='w', padx=8, pady=4)
        diagram = tk.Canvas(self.content, height=125, background="#161b22", highlightthickness=0)
        diagram.pack(fill="x", pady=5)
        diagram.bind("<Configure>", lambda event: self._draw_boundary(diagram))

        self._section("Anti Cheat Compliance",
            "Validate PID scoped external capture, disabled input tracking, shell isolation, and disk only REA arguments. "
            "COMPLIANT applies only to these observable checks. No anti cheat acceptance is guaranteed.")
        self.validation_status = tk.StringVar(value="Validation has not run in this view.")
        status = ttk.Label(self.content, textvariable=self.validation_status, style="Card.TLabel",
                           justify="left", wraplength=760)
        status.pack(fill="x", padx=8, pady=4)
        self.results = tk.StringVar(value="")
        result_label = ttk.Label(self.content, textvariable=self.results, style="Card.TLabel",
                                 justify="left", wraplength=760)
        result_label.pack(fill="x", padx=8, pady=4)
        ttk.Button(self.content, text="Validate Observable Policy", command=self.refresh_validation).pack(anchor="w", padx=8, pady=6)

        self._section("Windows Security Observations",
            "Read current Secure Boot, TPM 2.0 readiness, running Memory Integrity, and exposed boot flags. "
            "Permission failures stay unavailable. Requirements differ by game. No configuration is changed.")
        self.posture_text = tk.StringVar(value="Windows security observations have not been requested.")
        ttk.Label(self.content, textvariable=self.posture_text, style="Card.TLabel", justify="left").pack(fill="x", padx=8)
        ttk.Button(self.content, text="Read Windows Security State", command=self.check_windows).pack(anchor="w", padx=8, pady=6)
        self._section("VAC and CS2 Trusted Mode",
            "Valve documents interference from software that modifies game files and process tampering. "
            "The optimizer uses external frame events and never loads an overlay DLL into the game. "
            "It does not alter Trusted Mode or launch security flags. A match cancellation alone does not establish a ban or its cause.")
        self._source("Valve compatibility guidance", "https://help.steampowered.com/en/faqs/view/22C0-03D0-AE4B-04E8")
        self._source("CS2 Trusted Mode", "https://help.steampowered.com/en/faqs/view/09a0-4879-4353-ef95")
        self._section("BattlEye",
            "BattlEye documents unsupported kernel debugging and test signing, and blocks some vulnerable hardware drivers. "
            "A blocked file notice is not itself a ban. The optimizer installs no kernel monitoring driver, never disables driver signing, "
            "and leaves anti cheat services alone. If a vendor reports a blocked component, retain its exact error and use a supported update.")
        self._source("BattlEye official FAQ", "https://www.battleye.com/support/faq/")
        self._section("Easy Anti Cheat",
            "Official support distinguishes unknown file versions, service errors, and software compatibility. "
            "Archive CRC checks validate content integrity only; they cannot certify a Lua addon or a game modification as accepted. "
            "The optimizer never modifies anti cheat files or services. Use the game launcher integrity check after a specific file error.")
        self._source("Easy Anti Cheat official support", "https://www.easy.ac/support/articles")
        self._section("Riot Vanguard",
            "Riot lists TPM 2.0 and Secure Boot among its security requirements. VAN 9001 concerns TPM 2.0 and VAN 9003 concerns Secure Boot. "
            "The observations above help identify missing evidence. The optimizer does not spoof readiness, disable Windows protections, "
            "or change firmware. Review current requirements for the particular Riot game.")
        self._source("Vanguard security requirements", "https://support.riotgames.com/en-us/riot/performance/vanguard-security-requirements")

        self._section("REA Static Analysis", safety_analysis.rea_guidance())
        ttk.Label(self.content,
            text="Configuration: set PC_OPTIMIZER_REA_COMMAND only to a trusted static inspector with a {target} placeholder. "
                 "The optimizer never runs an arbitrary command during compliance validation.",
            style="Card.TLabel", justify="left", wraplength=760).pack(fill="x", padx=8, pady=6)

        self._section("Decompilation Guidance", safety_analysis.decompilation_guidance())
        ttk.Label(self.content,
            text="Allowed: offline file identity, hashes, imports, and bounded static evidence. "
                 "Blocked: injection, process attachment, live memory access, runtime patching, and anti cheat bypass attempts.",
            style="Card.TLabel", justify="left", wraplength=760).pack(fill="x", padx=8, pady=6)
        self._section("Measurement Integrity",
            "FPS is accepted only from PID scoped PresentMon application present events. Unavailable sensors remain N/A. "
            "Legacy estimates are excluded. Benchmarks retain frame count, capture duration, scene notes, focus, game state, "
            "hardware inventory, network path evidence, and sensor coverage so missing data cannot silently become zero.")
        self._section("Adaptive Performance Safety",
            "Adaptive control is opt in and runs only during an active benchmark. It requires fresh measured frames, uses a cooldown, "
            "and stays within driver reported limits and your configured budget. It does not inject into games or Afterburner, "
            "change clock curves, or repeatedly request elevation. A 60 FPS target is a goal, not a guarantee.")
        self._section("Game Hang Observations",
            "Local observations sample the detected game every five seconds using public process and window APIs. "
            "Three consecutive unresponsive samples save bounded evidence, followed by a separate recovery or exit event. "
            "An exit alone is not labeled a crash. No game memory, input, chat, or traffic content is read. "
            "The local game health folder retains at most 20 incident slots plus the latest report. "
            "Automatic display changes are deferred while a game window is unresponsive.")
        self._section("Temperature and Power Limits",
            "GPU power increases require a reported temperature below 80 C. At or above 80 C the controller reduces the limit "
            "when the driver permits it. Low FPS without GPU saturation does not trigger a power increase. "
            "CPU and platform power remain estimates. A configured budget does not prove PSU capacity or cooling performance.")
        self._section("Local Data and Privacy",
            "Benchmarks, media indexes, addon reports, and safety results stay local unless you export them. Paths and hardware details "
            "can identify a machine, so review exports before sharing. Media discovery never moves originals. Addon validation reads "
            "archives without executing their contents and quarantines only independently confirmed corrupt Workshop packages.")
        self._section("Network Evidence Limits",
            "Gateway and reference ICMP probes measure only those paths. Jitter and no reply rates do not prove in game latency or "
            "packet loss. Network throughput is system wide unless a process specific source is explicitly labeled. No network traffic "
            "content is captured by benchmark diagnostics.")
        self.refresh_validation()
        for label in self.content.winfo_children():
            if isinstance(label, ttk.Label):
                label.bind("<Configure>", lambda event: event.widget.configure(wraplength=max(160, event.width)))

    def _section(self, title: str, text: str) -> None:
        card = ttk.Frame(self.content, style="Card.TFrame", padding=10)
        card.pack(fill="x", expand=True, pady=5)
        ttk.Label(card, text=title, style="CardTitle.TLabel").pack(anchor="w")
        label = ttk.Label(card, text=text, style="Card.TLabel", justify="left", wraplength=740)
        label.pack(fill="x", pady=(4, 0))
        label.bind("<Configure>", lambda event: event.widget.configure(wraplength=max(160, event.width)))

    def read_reclaimer(self):
        import json
        import time
        from . import store
        try:
            data = json.loads((store.DATA_DIR / 'reclaimer-health.json').read_text(encoding='utf-8'))
            age = max(0, time.time() - data['epoch'])
            label = 'Historical' if age > 15 or data.get('process_status') == 'exited' else 'Current'
            self.reclaimer_text.set(f"{label} observation, {age:.0f} seconds old. " + data['audio']['summary'] +
                                    f" Process: {data.get('process_status')}. Exit code: {data.get('exit_code')}. " +
                                    str(data['audio']['counts']))
        except (OSError, ValueError, KeyError, TypeError):
            self.reclaimer_text.set('No verified Reclaimer diagnostic state available yet.')

    def repair_reclaimer(self):
        from .reclaimer_health import request_volume_repair
        self.reclaimer_text.set(request_volume_repair()['summary'])

    def _source(self, title, url):
        ttk.Button(self.content, text=title, command=lambda: webbrowser.open(url)).pack(anchor="w", padx=8, pady=3)

    def _draw_boundary(self, canvas):
        canvas.delete("all")
        width = max(300, canvas.winfo_width())
        labels = [("OBSERVE", "Windows events\nVendor sensors", "#58a6ff"),
                  ("VALIDATE", "Scope and freshness\nMissing data stays N/A", "#bc8cff"),
                  ("REVIEW", "Local charts and logs\nPlayer controlled actions", "#3fb950")]
        box = (width - 44) / 3
        for index, (title, detail, color) in enumerate(labels):
            x = 8 + index * (box + 14)
            canvas.create_rectangle(x, 8, x + box, 90, outline=color, width=2)
            canvas.create_text(x + box / 2, 27, text=title, fill=color, font=("Segoe UI", 10, "bold"))
            canvas.create_text(x + box / 2, 61, text=detail, fill="#e6edf3", width=box - 8, justify="center")
        canvas.create_text(width / 2, 111, text="No injected overlay, game memory access, or anti cheat modification", fill="#d29922", width=width - 20)

    def check_windows(self):
        if self.checking:
            return
        self.checking = True
        self.posture_text.set("Reading Windows security state. No settings will change.")
        def worker():
            try:
                self.events.put(security_posture.collect())
            except Exception as exc:
                self.events.put({"checks": [], "limits": f"Security observations unavailable: {exc}"})
        threading.Thread(target=worker, daemon=True, name="SecurityObservation").start()

    def _drain(self):
        while not self.events.empty():
            report = self.events.get_nowait()
            lines = [f"{row['status']}: {row['name']} = " + ("N/A" if row['value'] is None else str(row['value']))
                     for row in report['checks']]
            lines.extend([report.get('checked_at', ''), report['limits']])
            self.posture_text.set("\n".join(lines))
            self.checking = False
        self.after(100, self._drain)

    def refresh_validation(self) -> None:
        report = safety_analysis.validate_compliance()
        lines = [f"{check['status']}: {check['name']}. {check['detail']}" for check in report["checks"]]
        lines.extend(["", report["limits"]])
        self.validation_status.set(f"{report['status']} | {report['scope']}")
        self.results.set("\n".join(lines))
