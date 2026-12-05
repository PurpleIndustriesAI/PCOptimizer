"""Live, bounded CPU preference status in the existing CPU view."""
import time
import tkinter as tk
from tkinter import ttk
from . import store
from .gmod_cpu import ROOT, read_json
from .game_cpu_policy import scheduling_text


def status_text(row, now=None):
    now = time.time() if now is None else now
    stamp = row.get('epoch')
    if type(stamp) not in (int, float) or not 0 <= now - stamp <= 20:
        return 'CPU preference observer is unavailable or stale.', 0
    if row.get('status') != 'verified':
        return row.get('detail', 'CPU preference is not verified.'), 0
    busy = row.get('busy_thread_pct')
    value = f'{busy:.1f}%' if type(busy) in (int, float) and 0 <= busy <= 100 else 'collecting'
    power = row.get('power', {})
    boost = 'enabled' if power.get('PERFBOOSTMODE') in (1, 2, 3, 4, 5, 6) else ('disabled' if power.get('PERFBOOSTMODE') == 0 else 'unavailable')
    limit = row.get('cpu_limit_pct')
    limit_text = f'{limit:.0f}%' if type(limit) in (int, float) else 'unavailable'
    priority = {32768:'AboveNormal', 32:'Normal', 128:'High', 256:'Realtime'}.get(row.get('priority'), 'other')
    return (f"GMod performance preference verified | CPU priority: {priority} | {row.get('available_logical_cpus', '?')} logical threads available\n"
            f'Busiest game thread: {value} of 1 logical thread (max 100%) | AC boost: {boost} | Windows CPU performance limit: {limit_text}\n'
            + row.get('detail', '') + '\nFirmware controls peak clock. No power limits, affinity or game code are changed.',
            busy if type(busy) in (int, float) and 0 <= busy <= 100 else 0)


class GmodCpuStatus(ttk.LabelFrame):
    def __init__(self, parent):
        super().__init__(parent, text='Automatic GMod CPU performance', padding=5)
        self.enabled = tk.BooleanVar(value=store.load_settings().get('gmod_single_core', True))
        ttk.Checkbutton(self, text='Prefer CPU performance for GMod while Auto Game Turbo is on',
                        variable=self.enabled, command=self.toggle).pack(anchor='w')
        self.game_first = tk.BooleanVar(value=store.load_settings().get('game_first_scheduling', True))
        ttk.Checkbutton(self, text='Give games CPU priority over agent apps and game browser helpers',
                        variable=self.game_first, command=self.toggle_game_first).pack(anchor='w')
        self.scheduling = ttk.Label(self, wraplength=900, justify='left')
        self.scheduling.pack(fill='x')
        self.label = ttk.Label(self, wraplength=900, justify='left')
        self.label.pack(fill='x')
        self.bar = ttk.Progressbar(self, maximum=100)
        self.bar.pack(fill='x', pady=3)
        self.timer = None
        self.bind('<Destroy>', self.destroyed, add='+')
        self.refresh()

    def toggle(self):
        settings = store.load_settings()
        settings['gmod_single_core'] = self.enabled.get()
        if not store.save_settings(settings):
            self.enabled.set(not self.enabled.get())
            self.label.configure(text='Setting could not be saved.')
        else:
            # The existing dashboard also saves its in memory settings on other controls.
            shared = getattr(self.winfo_toplevel(), 'settings', None)
            if isinstance(shared, dict):
                shared['gmod_single_core'] = self.enabled.get()

    def refresh(self):
        try:
            text, value = status_text(read_json(ROOT / 'status.json'))
        except (OSError, ValueError, TypeError, AttributeError):
            text, value = 'Waiting for the CPU preference observer.', 0
        self.label.configure(text=text)
        self.bar.configure(value=value)
        try:
            path = store.DATA_DIR / 'game-state.json'
            message = scheduling_text(read_json(path), time.time())
        except (OSError, ValueError, TypeError, AttributeError):
            message = 'Game scheduling status is unavailable.'
        self.scheduling.configure(text=message)
        self.timer = self.after(5000, self.refresh)

    def toggle_game_first(self):
        settings = store.load_settings()
        settings['game_first_scheduling'] = self.game_first.get()
        if not store.save_settings(settings):
            self.game_first.set(not self.game_first.get())
            self.scheduling.configure(text='Setting could not be saved.')
        else:
            shared = getattr(self.winfo_toplevel(), 'settings', None)
            if isinstance(shared, dict):
                shared['game_first_scheduling'] = self.game_first.get()

    def destroyed(self, event):
        if event.widget is self and self.timer is not None:
            self.after_cancel(self.timer)
            self.timer = None


def add_cpu_status(parent):
    panel = GmodCpuStatus(parent)
    panel.pack(fill='x', pady=4)
    return panel
