"""Addon repair and display guidance controls, separate from telemetry UI."""
from collections import Counter
from datetime import datetime
import json
from pathlib import Path
import queue
import threading
from .archive_guard import ScanGuard, ScanDeferred
import tkinter as tk
from tkinter import ttk
from . import gmod_health, gmod_runtime, network_audit, steam_library, store, media_library
from .optimization_ledger import OptimizationLedger


class GameTools(ttk.Frame):
    def __init__(self, parent, orientation_manager):
        super().__init__(parent, padding=10)
        self.manager = orientation_manager
        self.events = queue.Queue(); self.busy = False; self.findings = []; self.game = None
        self.auto = tk.BooleanVar(value=store.load_settings().get('auto_repair_gmod', True))
        self.status = tk.StringVar(value='Ready to inspect GMod addons')
        bar = ttk.Frame(self); bar.pack(fill='x')
        ttk.Button(bar, text='Scan addons', command=self.scan).pack(side='left', padx=3)
        ttk.Button(bar, text='Verify payload CRCs', command=lambda: self.scan(deep=True)).pack(side='left', padx=3)
        ttk.Button(bar, text='Repair confirmed problems', command=self.repair).pack(side='left', padx=3)
        ttk.Button(bar, text='Restore quarantined files', command=self.restore).pack(side='left', padx=3)
        ttk.Button(bar, text='Audit current GMod', command=self.runtime_audit).pack(side='left', padx=3)
        ttk.Checkbutton(self, text='Automatically verify missing content and repair confirmed downloads after GMod closes', variable=self.auto, command=self.toggle).pack(anchor='w', pady=8)
        from .gmod_status_panel import add_content_status
        self.content_status = add_content_status(self)
        ttk.Label(self, textvariable=self.status, wraplength=1000).pack(anchor='w')
        self.tree = ttk.Treeview(self, columns=('id','title','state','detail'), show='headings', height=7)
        for key, title, width in [('id','Workshop ID',100),('title','Addon',220),('state','Status',100),('detail','Evidence',500)]:
            self.tree.heading(key,text=title);self.tree.column(key,width=width)
        self.tree.pack(fill='both',expand=True,pady=6)
        self.tree.bind('<Double-1>', self.reveal)
        self.runtime_status = tk.StringVar(value='Runtime audit checks 32/64-bit, virtual memory and grouped console errors. No chat or raw console lines are saved.')
        ttk.Label(self, textvariable=self.runtime_status, wraplength=1000, foreground='#d29922').pack(anchor='w',pady=5)
        network_bar=ttk.Frame(self);network_bar.pack(fill='x')
        ttk.Label(network_bar,text='ICMP target IP (gateway, reference or server):').pack(side='left')
        self.network_target=tk.StringVar()
        ttk.Entry(network_bar,textvariable=self.network_target,width=20).pack(side='left',padx=4)
        ttk.Button(network_bar,text='Test 8 probes',command=self.network_probe).pack(side='left')
        self.network_status=tk.StringVar(value='Compare the gateway with the remote target; a full/reserved server is a different problem from latency.')
        ttk.Label(self,textvariable=self.network_status,wraplength=1000).pack(anchor='w')
        guide = ttk.LabelFrame(self,text='Landscape ↔ portrait: choose the method for each game',padding=8);guide.pack(fill='x',pady=5)
        self.process = tk.StringVar(value='gmod_win64.exe')
        self.method = tk.StringVar(value='fit')
        row=ttk.Frame(guide);row.pack(fill='x')
        ttk.Label(row,text='Game executable').pack(side='left')
        ttk.Entry(row,textvariable=self.process,width=23).pack(side='left',padx=5)
        ttk.Combobox(row,textvariable=self.method,values=['fit','native','keep'],state='readonly',width=10).pack(side='left')
        ttk.Button(row,text='Save method',command=self.save_method).pack(side='left',padx=5)
        ttk.Button(row,text='Restore windows',command=self.restore_windows).pack(side='left',padx=5)
        ttk.Button(row,text='Open full guide',command=self.open_guide).pack(side='left')
        ttk.Button(row,text='Research and test guide',command=self.open_research_guide).pack(side='left',padx=5)
        ttk.Button(row,text='Optimization ledger',command=self.open_optimization_ledger).pack(side='left',padx=5)
        ttk.Label(guide,justify='left',wraplength=1000,text=(
            '1. Start in Windowed/Borderless and save your game settings. Test a fixed scene.\n'
            '2. Native: use the portrait resolution in the game, then check circles, HUD, FOV and mouse alignment. Window size alone cannot prove the viewport changed.\n'
            '3. Fit (default): keep the original aspect ratio inside the destination screen. This avoids stretching when portrait is unsupported.\n'
            '4. Keep: leave exclusive-fullscreen or incompatible games alone. Compare measured frame times, then test the return trip.\n'
            'The watcher waits for a stable monitor transition; it does not repeatedly override manual resizes.')).pack(anchor='w',pady=6)
        self.after(250,self.drain);self.after(3000,self.scan);self.after(300000,self.periodic)

    def toggle(self):
        settings=store.load_settings();settings['auto_repair_gmod']=self.auto.get();store.save_settings(settings)

    def runtime_audit(self):
        if self.busy:return
        self.busy=True
        def worker():
            try:
                game=steam_library.installed_games().get('4000')
                if not game:raise ValueError('GMod installation not found')
                report=gmod_runtime.audit(game['path'])
                store._atomic_write(store.SETTINGS_FILE.parent/'gmod-runtime-latest.json',report)
                self.events.put(('runtime',report))
            except Exception as exc:self.events.put(('error',str(exc)))
        threading.Thread(target=worker,daemon=True,name='GModRuntimeAudit').start()

    def network_probe(self):
        if self.busy:return
        self.busy=True;target=self.network_target.get().strip()
        self.network_status.set('Testing explicit ICMP target…')
        def worker():
            try:
                report=network_audit.probe(target)
                store._atomic_write(store.SETTINGS_FILE.parent/'network-audit-latest.json',report)
                self.events.put(('network',report))
            except Exception as exc:self.events.put(('error',str(exc)))
        threading.Thread(target=worker,daemon=True,name='NetworkAudit').start()

    def periodic(self):
        if self.auto.get():self.scan()
        self.after(300000,self.periodic)

    def scan(self,deep=False):
        if self.busy:return
        self.busy=True;self.status.set('Verifying addon payloads; large libraries can take several minutes…' if deep else 'Reading Workshop manifests and archive tables…')
        def worker():
            try:
                guard=ScanGuard()
                guard.check(force=True)
                game=steam_library.installed_games().get('4000')
                if game:
                    guard.paths=(game['path'],game['library'])
                    guard.check(force=True)
                results=gmod_health.audit_installation(game,deep,guard=guard) if game else []
                if game:
                    results=gmod_health.preserve_deep_findings(results,store.SETTINGS_FILE.parent/'addon-payload-findings.json',deep)
                    report={'generated_at':datetime.now().astimezone().isoformat(),'validation':'payload_crc' if deep else 'archive_structure_only',
                            'coverage':'Workshop and local GMA archives; loose addons are inventory only',
                            'findings':[row.__dict__ for row in results]}
                    store._atomic_write(store.SETTINGS_FILE.parent/'gmod-addon-health-latest.json',report)
                self.events.put(('scan',(game,results,deep)))
            except ScanDeferred as exc:
                self.record_scan_deferral(exc)
            except Exception as exc:self.events.put(('error',str(exc)))
        threading.Thread(target=worker,daemon=True,name='AddonHealth').start()

    def repair(self):
        if self.busy or not self.game:return
        self.busy=True
        def worker():
            try:self.events.put(('repair',gmod_health.queue_repairs(self.game['path'],self.game['library'],self.findings,guard=ScanGuard((self.game['path'],self.game['library'])))))
            except ScanDeferred as exc:
                self.record_scan_deferral(exc)
            except Exception as exc:self.events.put(('error',str(exc)))
        threading.Thread(target=worker,daemon=True).start()

    def record_scan_deferral(self, exc):
        reason=str(exc)
        try:
            store._atomic_write(store.SETTINGS_FILE.parent/'addon-maintenance-status.json',
                {'status':'deferred','recorded_at':datetime.now().astimezone().isoformat(),
                 'reason':reason,'last_completed_findings_preserved':True})
        except OSError:
            pass
        self.events.put(('deferred',reason))

    def restore(self):
        if not self.game:return
        try:self.status.set(f"Restored {len(gmod_health.restore_quarantined(self.game['path']))} files. Existing downloads were preserved.")
        except Exception as exc:self.status.set(str(exc))

    def drain(self):
        try:
            while True:
                kind,value=self.events.get_nowait();self.busy=False
                if kind=='scan':
                    self.game,self.findings,deep=value;self.tree.delete(*self.tree.get_children())
                    for i,row in enumerate(self.findings):self.tree.insert('', 'end',iid=str(i),values=(row.workshop_id,row.title,row.status,row.detail))
                    counts=Counter(x.status for x in self.findings)
                    summary=' | '.join(f'{k}: {v}' for k,v in counts.items()) if self.game else 'GMod is not installed in a discovered Steam library.'
                    mode='Payload CRC validation complete.' if deep else 'Archive structure only. Run Verify payload CRCs for content validation.'
                    self.status.set(summary+' | '+mode+' Report saved locally.')
                    if self.auto.get() and any(x.status in ('corrupt','missing') for x in self.findings):self.repair()
                elif kind=='deferred':self.status.set(value)
                elif kind=='repair':self.status.set(value['message'])
                elif kind=='runtime':self.runtime_status.set(gmod_runtime.format_report(value))
                elif kind=='network':self.network_status.set(network_audit.format_report(value))
                else:self.status.set(value)
        except queue.Empty:pass
        self.after(250,self.drain)

    def reveal(self,event=None):
        selection=self.tree.selection()
        if selection:
            path=Path(self.findings[int(selection[0])].path)
            try:media_library.open_path(path if path.exists() else path.parent,reveal=True)
            except OSError as exc:self.status.set(str(exc))

    def save_method(self):
        process=self.process.get().strip().lower()
        if not process.endswith('.exe') or any(c in process for c in '/\\:'):
            self.status.set('Enter an executable name, for example cs2.exe.');return
        settings=store.load_settings();settings.setdefault('orientation_profiles',{})[process]=self.method.get();store.save_settings(settings)
        self.manager.settings=settings;self.status.set(f'{process}: {self.method.get()} saved. Move the game to another monitor to test it.')

    def restore_windows(self):
        result=self.manager.restore_windows();self.status.set(f'Restored {result} game window(s).')

    def open_guide(self):
        media_library.open_path(Path(__file__).resolve().parent/'docs'/'release_1_6_3.html')

    def open_research_guide(self):
        media_library.open_path(Path(__file__).resolve().parent/'docs'/'research_and_testing.html')

    def open_optimization_ledger(self):
        try:
            media_library.open_path(OptimizationLedger().write_html())
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            self.status.set(f'Could not open optimization ledger: {exc}')
