"""Disk Safety tab: read-only health plus deliberate maintenance actions."""
import json
import os
from pathlib import Path
import queue
import threading
import tkinter as tk
from tkinter import messagebox, simpledialog, ttk
import webbrowser

from . import disk_tools, disk_maintenance, store


class DiskSafety(ttk.Frame):
    def __init__(self, parent):
        super().__init__(parent, padding=8)
        self.events = queue.Queue()
        self.busy = False
        self.drive = tk.StringVar(value="C:")
        self.status = tk.StringVar(value="Disk health has not been queried yet.")

        ttk.Label(self, text="Disk Safety & Recovery", style="CardTitle.TLabel").pack(anchor="w")
        ttk.Label(
            self,
            text="Health checks are read-only and local. Back up important data: no SMART status can prevent sudden drive failure.",
            wraplength=900, foreground="#8b949e",
        ).pack(anchor="w", pady=(2, 6))

        actions = ttk.Frame(self)
        actions.pack(fill="x", pady=3)
        ttk.Button(actions, text="Refresh health", command=self.refresh).pack(side="left", padx=2)
        ttk.Button(actions, text="Crystal SMART report", command=self.crystal_report).pack(side="left", padx=2)
        ttk.Button(actions, text="Open CrystalDiskInfo", command=lambda: self.launch_crystal("crystaldiskinfo")).pack(side="left", padx=2)
        ttk.Button(actions, text="Benchmark with CrystalDiskMark", command=self.benchmark).pack(side="left", padx=2)
        ttk.Button(actions, text="Official Crystal downloads", command=self.downloads).pack(side="left", padx=2)
        ttk.Button(self, text="Open automatic storage report", command=self.open_storage_report).pack(anchor="w", pady=3)

        columns = ("device", "media", "bus", "health", "operational", "size")
        self.tree = ttk.Treeview(self, columns=columns, show="headings", height=5)
        for key, title, width in [
            ("device", "Physical disk", 230), ("media", "Media", 90), ("bus", "Bus", 90),
            ("health", "Health", 90), ("operational", "Operational", 130), ("size", "Size", 100),
        ]:
            self.tree.heading(key, text=title)
            self.tree.column(key, width=width, anchor="w")
        self.tree.pack(fill="x", pady=5)

        maintenance = ttk.LabelFrame(self, text="Filesystem scan, repair, and recovery", padding=6)
        maintenance.pack(fill="x", pady=4)
        ttk.Label(maintenance, text="Drive:").pack(side="left")
        self.volume = ttk.Combobox(maintenance, textvariable=self.drive, width=6, state="readonly", values=["C:"])
        self.volume.pack(side="left", padx=4)
        ttk.Button(maintenance, text="Online scan (read-only)", command=self.scan).pack(side="left", padx=3)
        ttk.Button(maintenance, text="Filesystem repair (/f)", command=self.repair).pack(side="left", padx=3)
        ttk.Button(maintenance, text="File Recovery guide", command=self.recover).pack(side="left", padx=3)
        ttk.Button(maintenance, text="Recovery safety guide", command=self.recovery_guide).pack(side="left", padx=3)

        self.output = tk.Text(self, height=13, wrap="word", background="#0d1117", foreground="#c9d1d9",
                              insertbackground="#c9d1d9", relief="flat")
        self.output.pack(fill="both", expand=True, pady=5)
        self.output.insert("1.0", "Select Refresh health for Windows Storage status. Crystal SMART report uses the vendor-supported /CopyExit option when installed.")
        self.output.config(state="disabled")
        ttk.Label(self, textvariable=self.status, wraplength=950).pack(anchor="w", fill="x")
        self.after(150, self.drain)
        self.after(300, self.refresh)
        self.after(5000, self.auto_observe)

    def set_output(self, value):
        text = value if isinstance(value, str) else json.dumps(value, indent=2, ensure_ascii=False)
        self.output.config(state="normal")
        self.output.delete("1.0", "end")
        self.output.insert("1.0", text)
        self.output.config(state="disabled")

    def background(self, name, function):
        if self.busy:
            self.status.set("Another disk query is running; wait for it to finish.")
            return
        self.busy = True
        self.status.set(name)

        def worker():
            try:
                self.events.put(("result", function()))
            except Exception as exc:
                self.events.put(("error", str(exc)))

        threading.Thread(target=worker, daemon=True, name="DiskSafety").start()

    def drain(self):
        try:
            while True:
                kind, value = self.events.get_nowait()
                self.busy = False
                if kind == "error":
                    self.status.set("Disk query failed safely; no repair was attempted.")
                    self.set_output(value)
                    continue
                self.set_output(value)
                if value.get("status") == "ok" and "physical_disks" in value:
                    for item in self.tree.get_children():
                        self.tree.delete(item)
                    for row in value["physical_disks"]:
                        size = row.get("Size")
                        size_text = f"{size / 1e9:.0f} GB" if isinstance(size, (int, float)) else "N/A"
                        self.tree.insert("", "end", values=(
                            row.get("FriendlyName") or "Unknown", row.get("MediaType") or "N/A",
                            row.get("BusType") or "N/A", row.get("HealthStatus") or "N/A",
                            str(row.get("OperationalStatus") or "N/A"), size_text))
                    letters = [f"{row['DriveLetter']}:" for row in value.get("volumes", []) if row.get("DriveLetter")]
                    self.volume.config(values=letters or ["C:"])
                    if self.drive.get() not in letters and letters:
                        self.drive.set(letters[0])
                    for row in value.get('volumes', []):
                        self.tree.insert('', 'end', values=(
                            'Volume ' + str(row.get('DriveLetter')) + ':', row.get('FileSystem', 'N/A'),
                            '', row.get('HealthStatus', 'N/A'), str(row.get('OperationalStatus', 'N/A')), ''))
                self.status.set(value.get("detail") or value.get("limits") or f"Disk action: {value.get('status', 'completed')}")
        except queue.Empty:
            pass
        if self.winfo_exists():
            self.after(150, self.drain)

    def auto_observe(self):
        if self.busy:
            self.after(5000, self.auto_observe)
            return
        self.background('Checking storage maintenance prerequisites', disk_maintenance.observe)
        self.after(300000, self.auto_observe)

    def open_storage_report(self):
        path = store.DATA_DIR / 'disk-maintenance/latest.html'
        if path.is_file():
            os.startfile(str(path))
        else:
            self.status.set('No storage observation has been saved yet. The automatic check starts shortly.')

    def refresh(self):
        for row in self.tree.get_children():
            self.tree.delete(row)
        self.background("Reading Windows Storage healthâ€¦", disk_tools.storage_health)

    def crystal_report(self):
        report_dir = store.DATA_DIR / "disk-reports"
        self.background("Querying SMART with CrystalDiskInfoâ€¦", lambda: disk_tools.crystaldiskinfo_snapshot(report_dir))

    def launch_crystal(self, tool):
        self.background('Requesting labeled Crystal action', lambda: disk_tools.launch_crystal(tool))

    def game_active(self):
        return disk_maintenance.game_is_active() is not False

    def benchmark(self):
        if self.game_active():
            messagebox.showwarning("Benchmark blocked", "Exit the game before benchmarking. Disk writes would distort FPS and results.", parent=self)
            return
        confirmed = messagebox.askyesno(
            "Confirm disk benchmark",
            "CrystalDiskMark writes test data and can shorten SSD/USB life. Close disk-heavy apps and choose a non-system test target when possible.\n\nLaunch the official benchmark GUI?",
            parent=self,
        )
        if confirmed:
            self.background('Requesting labeled disk benchmark launch',
                            lambda: disk_tools.launch_crystal('crystaldiskmark', benchmark_confirmed=True))

    def scan(self):
        drive = self.drive.get()
        if not messagebox.askyesno(
                "Read-only scan with UAC",
                f"Windows requires administrator rights for CHKDSK. Request UAC for a read-only scan of {drive}? No /f or /r repair switch will be used.",
                parent=self):
            self.status.set("Scan cancelled; no changes made.")
            return
        self.background('Waiting for the labeled filesystem scan',
                        lambda: disk_tools.start_elevated_online_scan(drive, store.DATA_DIR / 'disk-reports', confirmed=True))

    def repair(self):
        drive = self.drive.get()
        # Preflight and pagefile checks run in the worker before any UAC request.
        phrase = simpledialog.askstring(
            "Confirm filesystem repair",
            f"Repair changes filesystem metadata on {drive}. Verify your backup and close apps using this drive. An active pagefile blocks this action. No forced dismount or restart will be requested.\n\nType REPAIR {drive} to continue:",
            parent=self,
        )
        if phrase != f"REPAIR {drive}":
            self.status.set("Repair cancelled; no changes made.")
            return
        if not messagebox.askyesno("Final repair confirmation", f"Request UAC for chkdsk {drive} /f? No surface scan (/r) will be run.", parent=self):
            self.status.set("Repair cancelled; no changes made.")
            return
        backup = messagebox.askyesno('Verified backup required',
                                    'Have you verified a current backup of important files on a separate drive? Repair cannot guarantee that every file stays unchanged.', parent=self)
        self.background('Checking repair prerequisites',
                        lambda: disk_tools.start_filesystem_repair(drive, confirmed=True, backup_verified=backup))

    def recovery_guide(self):
        messagebox.showinfo(
            "Recovery safety",
            "1. Stop using the affected drive; writes can overwrite deleted data.\n"
            "2. Recover to a different physical drive, never the source.\n"
            "3. For a clicking, disappearing, or physically failing drive, stop DIY scans and use a professional recovery service.\n"
            "4. Windows File Recovery can restore files, but cannot repair a failed SSD/HDD.\n"
            "5. Verify recovered files before deleting or reformatting anything.",
            parent=self,
        )

    def recover(self):
        result = disk_tools.launch_windows_file_recovery(confirmed=True)
        self.set_output(result)
        self.status.set(result.get("detail", ""))

    def downloads(self):
        messagebox.showinfo(
            "Official Crystal tools",
            "Use only Crystal Dew World's official pages. After installation, return here and refresh health.\n\nCrystalDiskMark benchmarks write data; CrystalDiskInfo SMART queries are read-only.",
            parent=self,
        )
        webbrowser.open(disk_tools.OFFICIAL_CRYSTALDISKINFO)
        webbrowser.open(disk_tools.OFFICIAL_CRYSTALDISKMARK)
