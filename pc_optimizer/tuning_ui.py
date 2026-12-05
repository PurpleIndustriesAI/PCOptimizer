"""GPU and CPU tuning window: live readouts, approved profiles, bounded sliders, revert to stock."""
import json
import logging
import subprocess
import sys
import time
import tkinter as tk
from pathlib import Path
from tkinter import ttk
from typing import Callable, Optional

from . import gpu_tuning, store

log = logging.getLogger(__name__)

AGENT_DIR = Path(__file__).resolve().parent / "agent"
ELEVATE = Path.home() / ".local" / "bin" / "Invoke-LabeledElevation.ps1"
SESSION = "PC Optimizer tuning window"
REFRESH_MS = 1000
CREATE_NO_WINDOW = 0x08000000


def launch_elevated(script: Path, reason: str) -> str:
    """Start an admin step through the labeled elevation helper, hidden, without waiting."""
    if not ELEVATE.exists() or not script.exists():
        return f"Missing {ELEVATE.name if not ELEVATE.exists() else script.name}"
    subprocess.Popen(["powershell.exe", "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden",
                      "-ExecutionPolicy", "Bypass", "-File", str(ELEVATE), "-App", "PC Optimizer",
                      "-Session", SESSION, "-Reason", reason, "-Script", str(script)],
                     creationflags=CREATE_NO_WINDOW if sys.platform == "win32" else 0)
    return "Approval requested (UAC prompt names PC Optimizer and the reason)"


def journal_tail(lines: int = 6):
    try:
        rows = gpu_tuning.AGENT_JOURNAL.read_text(encoding="utf-8-sig").splitlines()[-lines:]
    except OSError:
        return []
    out = []
    for row in rows:
        try:
            r = json.loads(row)
        except ValueError:
            continue
        out.append(f"{r.get('time', '')[11:19]}  {r.get('action')}  {r.get('profile') or r.get('reason') or r.get('message') or ''}")
    return out


class TuningWindow:
    """Built on a Toplevel the caller creates (so it gets the app's icon, placement and theme)."""

    def __init__(self, win: tk.Toplevel, settings_get: Callable[[str, object], object],
                 settings_set: Callable[[str, object], None], cpu_status: Optional[Callable[[], dict]] = None):
        self.win = win
        self.settings_get, self.settings_set = settings_get, settings_set
        self.cpu_status = cpu_status or (lambda: {})
        self.reader = None
        self.vars = {}
        win.title("GPU & CPU Tuning")
        win.minsize(560, 640)
        self._build()
        win.bind("<Destroy>", self._on_destroy, add="+")
        self._refresh()

    # --- layout ------------------------------------------------------------------------------------

    def _card(self, parent, title):
        card = ttk.Frame(parent, style="Card.TFrame", padding=10)
        card.pack(fill="x", pady=(0, 8))
        ttk.Label(card, text=title, style="CardTitle.TLabel").pack(anchor="w", pady=(0, 4))
        return card

    def _row(self, card, label, key):
        row = ttk.Frame(card, style="Card.TFrame")
        row.pack(fill="x")
        ttk.Label(row, text=label, style="CardSub.TLabel", width=22).pack(side="left")
        var = tk.StringVar(value="…")
        ttk.Label(row, textvariable=var, style="Card.TLabel").pack(side="left")
        self.vars[key] = var

    def _build(self):
        box = ttk.Frame(self.win, padding=12)
        box.pack(fill="both", expand=True)

        gpu = self._card(box, "GPU live (NVML, read only)")
        for label, key in (("Clocks", "clocks"), ("Offsets (core / memory)", "offsets"), ("Power / limit", "power"),
                           ("Temperature / fan", "thermal"), ("Load", "load"), ("Clock events", "events"),
                           ("PCIe replays", "replays")):
            self._row(gpu, label, key)
        ttk.Label(gpu, text="Power limit and the 1800 MHz clock lock belong to the MoonlightCrew-GpuPowerCap task "
                            "and are never changed here.", style="CardSub.TLabel", wraplength=500,
                  justify="left").pack(anchor="w", pady=(4, 0))

        cpu = self._card(box, "CPU (i5-12400, locked multiplier)")
        for label, key in (("Speed / package power", "cpu"), ("Game-time CPU profile", "cpu_profile")):
            self._row(cpu, label, key)
        self.cpu_var = tk.BooleanVar(value=bool(self.settings_get("cpu_game_profile", True)))
        ttk.Checkbutton(cpu, text="Apply the CPU responsiveness profile while a game runs", variable=self.cpu_var,
                        command=lambda: self.settings_set("cpu_game_profile", self.cpu_var.get())).pack(anchor="w")

        agent = self._card(box, "Tuning agent and profiles")
        self._row(agent, "Agent", "agent")
        self.gov_var = tk.BooleanVar(value=bool(self.settings_get("gpu_tuning_governor", True)))
        ttk.Checkbutton(agent, text="Automatic: game profile at game start, stock on exit", variable=self.gov_var,
                        command=lambda: self.settings_set("gpu_tuning_governor", self.gov_var.get())).pack(anchor="w")
        self.profile_row = ttk.Frame(agent, style="Card.TFrame")
        self.profile_row.pack(fill="x", pady=4)
        self.sliders = {}
        for key, label in (("graphics", "Core offset MHz"), ("memory", "Memory offset MHz")):
            row = ttk.Frame(agent, style="Card.TFrame")
            row.pack(fill="x")
            ttk.Label(row, text=label, style="CardSub.TLabel", width=22).pack(side="left")
            var = tk.IntVar(value=0)
            scale = ttk.Scale(row, from_=0, to=0, variable=var, command=lambda v, k=key: self._snap(k))
            scale.pack(side="left", fill="x", expand=True)
            value = ttk.Label(row, text="0", style="Card.TLabel", width=6)
            value.pack(side="left")
            self.sliders[key] = (var, scale, value)
        ttk.Label(agent, text="Sliders stop at the stability-tested value of the game profile; the agent "
                              "enforces the same limit.", style="CardSub.TLabel").pack(anchor="w")
        buttons = ttk.Frame(agent, style="Card.TFrame")
        buttons.pack(fill="x", pady=(6, 0))
        ttk.Button(buttons, text="Apply sliders", command=self._apply_sliders).pack(side="left")
        ttk.Button(buttons, text="Revert to stock", style="Accent.TButton",
                   command=lambda: self._request("stock")).pack(side="left", padx=6)
        admin = ttk.Frame(agent, style="Card.TFrame")
        admin.pack(fill="x", pady=(6, 0))
        ttk.Button(admin, text="Install agent (admin)", command=lambda: self._elevate(
            "Install-TuningAgent.ps1", "Install the PC Optimizer Tuning Agent (SYSTEM task, admin-approved GPU profiles)")
                   ).pack(side="left")
        ttk.Button(admin, text="Stability test (admin)", command=lambda: self._elevate(
            "Test-TuningOffsets.ps1", "Step-test GPU offsets with WinSAT and approve only clean, faster steps")
                   ).pack(side="left", padx=6)
        self.message = tk.StringVar(value="")
        ttk.Label(agent, textvariable=self.message, style="CardSub.TLabel", wraplength=500).pack(anchor="w", pady=(4, 0))

        log_card = self._card(box, "Agent journal (latest)")
        self.journal = tk.Text(log_card, height=6, bg="#0d1117", fg="#c9d1d9", relief="flat",
                               font=("Consolas", 8), wrap="none")
        self.journal.pack(fill="x")

    # --- actions -----------------------------------------------------------------------------------

    def _snap(self, key):
        var, _, value = self.sliders[key]
        step = 10 if key == "graphics" else 50
        var.set(int(round(var.get() / step) * step))
        value.config(text=str(var.get()))

    def _request(self, name, **offsets):
        result = gpu_tuning.request_profile(name, reason="tuning window", **offsets)
        self.message.set(f"{name}: {result.get('status')}"
                         + ("" if result.get("signalled", True) else " (agent not running)")
                         + (f" ({result['reason']})" if result.get("reason") else ""))

    def _apply_sliders(self):
        self._request("game", graphics_offset_mhz=self.sliders["graphics"][0].get(),
                      memory_offset_mhz=self.sliders["memory"][0].get())

    def _elevate(self, script, reason):
        self.message.set(launch_elevated(AGENT_DIR / script, reason))

    # --- refresh -----------------------------------------------------------------------------------

    def _refresh(self):
        if not self.win.winfo_exists():
            return
        try:
            self._refresh_gpu()
            self._refresh_cpu()
            self._refresh_agent()
        except Exception as exc:  # readouts must never take the window down
            log.debug("Tuning readout failed: %s", exc)
        self.win.after(REFRESH_MS, self._refresh)

    def _refresh_gpu(self):
        if self.reader is None:
            try:
                self.reader = gpu_tuning.NvmlReader()
            except OSError as exc:
                self.vars["clocks"].set(f"NVML unavailable: {exc}")
                return
        s = self.reader.snapshot()
        go, mo = s.get("graphics_offset") or {}, s.get("memory_offset") or {}
        self.vars["clocks"].set(f"{s['graphics_mhz']} MHz core, {s['memory_mhz']} MHz memory")
        self.vars["offsets"].set(f"{go.get('mhz', '?')} / {mo.get('mhz', '?')} MHz")
        self.vars["power"].set(f"{s['power_w']} W / {s['power_limit_w']} W")
        self.vars["thermal"].set(f"{s['temperature_c']} °C, fan {s['fan_pct']}% ({'manual' if s['fan_manual'] else 'auto'})")
        self.vars["load"].set(f"{s['utilization_pct']}% GPU")
        events = ", ".join(e for e in (s.get("clock_events") or []) if e != "idle") or "none"
        self.vars["events"].set(events + ("  ⚠" if s.get("danger") else ""))
        self.vars["replays"].set(str(s.get("pcie_replays")))

    def _refresh_cpu(self):
        try:
            from . import perf_journal
            latest = dict(perf_journal.LATEST)
        except ImportError:
            latest = {}
        if latest and time.time() - latest.get("epoch", 0) < 15:
            self.vars["cpu"].set(f"{latest.get('cpu_perf_pct_of_base')}% of base clock, "
                                 f"{latest.get('cpu_package_w')} W package")
        else:
            self.vars["cpu"].set("waiting for the performance journal")
        status = self.cpu_status() or {}
        self.vars["cpu_profile"].set(f"{status.get('status', 'inactive')} {status.get('values') or ''}")

    def _refresh_agent(self):
        status = gpu_tuning.agent_status()
        state = status.get("state")
        if state == "running":
            text = f"running, profile {status.get('profile')}" + (", locked out after a back-off" if status.get("locked_out") else "")
        else:
            text = {"not_installed": "not installed (use Install agent)"}.get(state, str(state))
        self.vars["agent"].set(text)
        profiles = gpu_tuning.approved_profiles()
        names = ["stock"] + sorted(profiles)
        if getattr(self, "_shown_profiles", None) != names:
            for child in self.profile_row.winfo_children():
                child.destroy()
            for name in names:
                ttk.Button(self.profile_row, text=name, command=lambda n=name: self._request(n)).pack(side="left", padx=(0, 4))
            self._shown_profiles = names
        game = profiles.get("game", {})
        for key in ("graphics", "memory"):
            limit = int(game.get(f"{key}_offset_mhz", 0) or 0)
            var, scale, value = self.sliders[key]
            scale.configure(from_=min(0, limit), to=max(0, limit))
            if scale.instate(["!disabled"]) and limit == 0:
                scale.state(["disabled"])
            elif limit:
                scale.state(["!disabled"])
        self.journal.delete("1.0", "end")
        self.journal.insert("end", "\n".join(journal_tail()) or "No agent journal yet.")

    def _on_destroy(self, event):
        if event.widget is self.win and self.reader is not None:
            self.reader.close()
            self.reader = None
