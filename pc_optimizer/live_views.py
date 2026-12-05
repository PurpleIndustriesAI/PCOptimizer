"""Live CPU graphics and monitor evidence without game hooks or hidden web calls."""
from collections import deque
import json
import math
from pathlib import Path
import queue
import subprocess
import sys
import threading
import time
import tkinter as tk
from tkinter import ttk
import uuid
import webbrowser
import psutil
from . import monitor_info, store


def cpu_graph_data(metrics, state, now=None):
    now = time.monotonic() if now is None else now
    cores = (metrics.get('cpu') or {}).get('cores') or []
    cores = [float(v) if type(v) in (int, float) and math.isfinite(v) and 0 <= v <= 100 else None for v in cores][:256]
    stamp = (state or {}).get('observed_monotonic')
    fresh = isinstance(stamp, (int, float)) and 0 <= now - stamp <= 12
    threads = (state or {}).get('top_threads', [])[:8] if fresh else []
    threads = [row for row in threads if type(row.get('id')) is int and type(row.get('cpu_pct')) in (int, float)
               and math.isfinite(row['cpu_pct']) and 0 <= row['cpu_pct'] <= 100]
    return cores, threads, fresh


class LiveViews(ttk.Frame):
    def __init__(self, parent, start_fps, stop_fps):
        super().__init__(parent, padding=6)
        toolbar = ttk.Frame(self)
        toolbar.pack(fill='x')
        ttk.Button(toolbar, text='Start measured FPS', command=start_fps).pack(side='left')
        ttk.Button(toolbar, text='Stop FPS', command=stop_fps).pack(side='left', padx=5)
        self.fps = tk.StringVar(value='FPS unavailable until capture is running. Starting uses a labeled Windows approval.')
        ttk.Label(self, textvariable=self.fps, wraplength=920).pack(fill='x', pady=5)
        tabs = ttk.Notebook(self)
        tabs.pack(fill='both', expand=True)
        cpu = ttk.Frame(tabs)
        tabs.add(cpu, text='Cores and game threads')
        from .gmod_cpu_ui import add_cpu_status
        self.gmod_cpu_status = add_cpu_status(cpu)
        self.cpu_canvas = tk.Canvas(cpu, background='#0d1117', highlightthickness=0, height=380)
        self.cpu_canvas.bind('<Configure>', lambda event: self._draw())
        ttk.Label(cpu, text='Physical cores and logical threads are separate from game threads (Core 0 / Threads 0-1 reserved for games & OS during play).\nThread CPU is percent of 1 logical thread (max 100%). Public CPU time queries only; no memory reads or game injection.',
                  wraplength=900).pack(side='bottom', fill='x', pady=5)
        cpu_scroll = ttk.Scrollbar(cpu, orient='vertical', command=self.cpu_canvas.yview)
        cpu_scroll.pack(side='right', fill='y')
        self.cpu_canvas.configure(yscrollcommand=cpu_scroll.set)
        self.cpu_canvas.pack(fill='both', expand=True)
        self.physical_cores_count = int(psutil.cpu_count(logical=False) or 6)
        self.logical_threads_count = int(psutil.cpu_count(logical=True) or 12)
        self.core_data, self.thread_data, self.fresh = [], [], False
        self.history = deque(maxlen=60)
        self.last_timestamp = None
        self.monitor = ttk.Frame(tabs)
        tabs.add(self.monitor, text='Monitors and refresh')
        self.events = queue.SimpleQueue()
        self.scanning = False
        self.displays = []
        self.status = tk.StringVar(value='Scan the connected displays to inspect driver modes and model guidance.')
        controls = ttk.Frame(self.monitor)
        controls.pack(fill='x', pady=4)
        ttk.Button(controls, text='Scan monitors', command=self.scan).pack(side='left')
        ttk.Button(controls, text='Model lookup', command=self.lookup).pack(side='left', padx=5)
        ttk.Button(controls, text='Manufacturer guidance', command=self.source).pack(side='left')
        self.tree = ttk.Treeview(self.monitor, columns=('model','path','mode'), show='headings', height=4)
        for key, label, width in [('model','Monitor',210),('path','GPU and connection',320),('mode','Current mode',180)]:
            self.tree.heading(key, text=label)
            self.tree.column(key, width=width, stretch=True)
        self.tree.pack(fill='x', pady=5)
        self.tree.bind('<<TreeviewSelect>>', self.select)
        self.details = tk.Text(self.monitor, height=9, background='#161b22', foreground='#e6edf3',
                               wrap='word', relief='flat', font=('Segoe UI',10), state='disabled')
        changes = ttk.Frame(self.monitor)
        ttk.Label(self.monitor, textvariable=self.status, wraplength=920).pack(side='bottom', fill='x', pady=5)
        changes.pack(side='bottom', fill='x', pady=5)
        ttk.Label(changes, text='Supported Hz:').pack(side='left')
        self.rates = ttk.Combobox(changes, width=8, state='readonly')
        self.rates.pack(side='left', padx=5)
        ttk.Button(changes, text='Try refresh for 15 seconds', command=self.trial).pack(side='left')
        detail_scroll = ttk.Scrollbar(self.monitor, orient='vertical', command=self.details.yview)
        detail_scroll.pack(side='right', fill='y')
        self.details.configure(yscrollcommand=detail_scroll.set)
        self.details.pack(fill='both', expand=True)
        self.trial_folder = None
        self.last_trial_message = ''
        self._poll_after = self.after(250, self._drain)
        self._trial_after = None

    def destroy(self):
        for event in (self._poll_after, self._trial_after):
            if event:
                self.after_cancel(event)
        if self.trial_folder:
            try: (self.trial_folder/'revert').touch()
            except OSError: pass
        super().destroy()

    def update_metrics(self, metrics, state, fps=None, low=None, source='unavailable', capture_status=''):
        cpu_info = metrics.get('cpu') or {}
        if cpu_info.get('physical_cores_count'):
            self.physical_cores_count = max(1, int(cpu_info['physical_cores_count']))
        if cpu_info.get('logical_threads_count'):
            self.logical_threads_count = max(1, int(cpu_info['logical_threads_count']))
        self.core_data, self.thread_data, self.fresh = cpu_graph_data(metrics, state)
        stamp = metrics.get('timestamp')
        if stamp != self.last_timestamp:
            self.last_timestamp = stamp
            self.history.append((max((v for v in self.core_data if v is not None), default=None),
                                 max((v['cpu_pct'] for v in self.thread_data), default=None)))
        value = f'{fps:.1f}' if isinstance(fps, (int, float)) else 'N/A'
        low_value = f'{low:.1f}' if isinstance(low, (int, float)) else 'N/A'
        self.fps.set(f'FPS {value} | 1% low {low_value} | {source}. Monitor Hz and game FPS are different measurements.'
                     + ('\nCapture: '+capture_status if capture_status else ''))
        if self.winfo_viewable():
            self._draw()

    def _draw(self):
        c = self.cpu_canvas
        c.delete('all')
        width, height = max(320,c.winfo_width()), max(300,c.winfo_height())
        phys_count = max(1, getattr(self, 'physical_cores_count', 0) or max(1, len(self.core_data) // 2 or 6))
        thread_count = len(self.core_data) or getattr(self, 'logical_threads_count', 12)
        t_per_c = max(1, round(thread_count / phys_count)) if phys_count and thread_count else 2
        c.create_text(12,14,anchor='w',fill='#e6edf3',
                      text=f'PHYSICAL CORES ({phys_count}) & LOGICAL THREADS ({thread_count}) LOAD (CORE 0 / T0-T1 GAME & OS)',
                      font=('Segoe UI',10,'bold'))
        columns = max(2, min(12, int(width/75)))
        row_count = max(1, math.ceil(len(self.core_data)/columns))
        height = max(height, 42 + row_count*46 + 210)
        c.configure(scrollregion=(0, 0, width, height))
        for index, value in enumerate(self.core_data):
            x = 12 + (index % columns) * (width-24)/columns
            y = 32 + (index//columns)*46
            cell_width = (width-24)/columns - 8
            core_idx = index // t_per_c
            c.create_text(x,y,anchor='w',fill='#8b949e',
                          text=f'T{index} (C{core_idx}): {value:.0f}%' if value is not None else f'T{index} (C{core_idx}): N/A')
            c.create_rectangle(x,y+10,x+cell_width,y+21,fill='#30363d',outline='')
            if value is not None:
                c.create_rectangle(x,y+10,x+cell_width*value/100,y+21,fill='#f0883e' if value>=90 else '#58a6ff',outline='')
        top = 42 + row_count*46
        c.create_text(12,top,anchor='w',fill='#e6edf3',
                      text='BUSIEST GAME THREADS (PERCENT OF 1 LOGICAL THREAD, MAX 100%)',
                      font=('Segoe UI',10,'bold'))
        if not self.thread_data:
            c.create_text(12,top+26,anchor='w',fill='#8b949e',text='Waiting for two fresh game observations.' if self.fresh else 'Game thread data unavailable or stale.')
        for index, row in enumerate(self.thread_data):
            x = 12 + (index%2)*width/2
            y = top + 25 + (index//2)*28
            c.create_text(x,y,anchor='w',fill='#c9d1d9',text=f"T{row['id']}  {row['cpu_pct']:.1f}%")
            c.create_rectangle(x+125,y-6,x+width/2-25,y+6,fill='#30363d',outline='')
            c.create_rectangle(x+125,y-6,x+125+max(0,width/2-150)*row['cpu_pct']/100,y+6,
                               fill='#f0883e' if row['cpu_pct']>=90 else '#bc8cff',outline='')
        y0 = top+150
        if height-y0 > 45:
            c.create_text(12,y0,anchor='w',fill='#8b949e',text='Recent samples: busiest logical CPU (blue), busiest game thread (purple)')
            for series,color in [(0,'#58a6ff'),(1,'#bc8cff')]:
                last = None
                for index,row in enumerate(self.history):
                    value = row[series]
                    point = (12+index*(width-24)/59, height-12-(height-y0-35)*value/100) if value is not None else None
                    if last and point: c.create_line(*last,*point,fill=color,width=2)
                    last = point

    def scan(self):
        if self.scanning or self.trial_folder:
            return
        self.scanning = True
        self.status.set('Reading Windows display modes and public model identity...')
        def run():
            try: self.events.put(monitor_info.collect_monitors())
            except Exception as exc: self.events.put({'displays': [], 'error': str(exc)[:200]})
        threading.Thread(target=run, daemon=True, name='MonitorInventory').start()

    def _drain(self):
        try:
            while True:
                result = self.events.get_nowait()
                self.scanning = False
                self.displays = result['displays']
                self.tree.delete(*self.tree.get_children())
                for index,d in enumerate(self.displays):
                    m = d['current']
                    self.tree.insert('', 'end', iid=str(index), values=(d['model'], d['adapter']+' / '+d['connection'],
                        f"{m['width']} x {m['height']} @ {m['hz']} Hz"))
                self.status.set(self.last_trial_message + (result.get('error') or 'Scan complete. Lookup opens a public model query only; no serial number is sent.'))
                if self.displays:
                    self.tree.selection_set('0')
                    self.select()
        except queue.Empty:
            pass
        self._poll_after = self.after(250,self._drain)

    def selected(self):
        selected = self.tree.selection()
        return self.displays[int(selected[0])] if selected else None

    def select(self, event=None):
        d = self.selected()
        if not d: return
        advice = d['advice']
        self.details.configure(state='normal')
        self.details.delete('1.0','end')
        self.details.insert('end', d['device'] + (' | Primary display' if d['primary'] else '') + '\n\n' +
                            advice['features'] + '\n\n' + '\n\n'.join(advice['notes']) +
                            '\n\nVRR enabled state: unavailable. Verify the monitor menu and GPU control panel. No driver setting is silently changed.')
        self.details.configure(state='disabled')
        self.rates['values'] = advice['rates']
        self.rates.set(str(d['current']['hz']))

    def lookup(self):
        d = self.selected()
        if d: webbrowser.open(d['advice']['lookup'])

    def source(self):
        d = self.selected()
        if d: webbrowser.open(d['advice']['source'] or monitor_info.NVIDIA_SOURCE)

    def trial(self):
        d = self.selected()
        if not d or self.trial_folder: return
        try: hz = int(self.rates.get())
        except ValueError: return
        if hz == d['current']['hz']:
            self.status.set('The selected refresh rate is already active.')
            return
        if d['virtual'] or 'basic display' in d['adapter'].lower() or hz not in d['advice']['rates']:
            self.status.set('This display path or mode cannot be changed by this control.')
            return
        token = uuid.uuid4().hex
        folder = store.DATA_DIR/'display-trials'/token
        store._atomic_write(folder/'request.json', {key:d[key] for key in ('device','identity','current')} | {'hz':hz})
        executable = Path(sys.executable)
        hidden = executable.with_name('pythonw.exe') if sys.platform == 'win32' else executable
        try:
            subprocess.Popen([str(hidden), '-m', 'pc_optimizer.display_trial', token],
                             creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == 'win32' else 0)
        except OSError as exc:
            self.status.set('Display trial could not start: '+str(exc))
            return
        self.trial_folder = folder
        self.trial_started = time.monotonic()
        self.confirm = tk.Toplevel(self)
        self.confirm.title('Confirm monitor refresh')
        self.confirm.transient(self.winfo_toplevel())
        ttk.Label(self.confirm, text='Keep this refresh only if the picture is stable.\nThe independent worker restores it after 15 seconds without confirmation.', padding=12).pack()
        self.keep_button = ttk.Button(self.confirm, text='Keep refresh', state='disabled',
                                      command=lambda: (folder/'keep').touch())
        self.keep_button.pack(pady=5)
        ttk.Button(self.confirm, text='Restore previous refresh', command=lambda: (folder/'revert').touch()).pack(pady=5)
        self.confirm.protocol('WM_DELETE_WINDOW', lambda: (folder/'revert').touch())
        self._trial_after = self.after(250,self._poll_trial)

    def _poll_trial(self):
        folder = self.trial_folder
        try:
            path = folder/'error.json' if (folder/'error.json').exists() else folder/'state.json'
            result = json.loads(path.read_text(encoding='utf-8'))
        except (OSError,ValueError):
            result = {'status':'starting'}
        self.status.set('Display trial: '+result['status']+'. '+result.get('detail',''))
        self.keep_button.configure(state='normal' if result['status'] == 'awaiting_confirmation' else 'disabled')
        if result['status'] not in ('starting','awaiting_confirmation') or time.monotonic()-self.trial_started>40:
            if result['status'] in ('starting','awaiting_confirmation'):
                (folder/'revert').touch()
                self.status.set('Display trial status unavailable. Restoration requested; readback is not confirmed.')
            self.last_trial_message = self.status.get()+' '
            if self.confirm.winfo_exists(): self.confirm.destroy()
            self.trial_folder = None
            self.scan()
        else:
            self._trial_after = self.after(250,self._poll_trial)
