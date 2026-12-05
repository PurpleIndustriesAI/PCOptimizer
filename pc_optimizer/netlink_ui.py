"""Network Links tab: Wi-Fi + Ethernet (+ USB/5G) sharing, per app link choice, A/B proof and status feeds."""
import queue
import threading
import tkinter as tk
from tkinter import scrolledtext, ttk

from . import multilink, netmetrics, netpolicy, service_status

LIMITS = ('One game connection always stays on one link: Windows cannot split a single TCP or UDP flow. '
          'Two links into the same router or ISP line do not add internet bandwidth; they give failover and keep games '
          'off a busy link. Spreading works per destination, so separate ISPs (5G + wired, Starlink + DSL) gain the most.')


class NetworkLinks(ttk.Frame):
    def __init__(self, parent, manager=None):
        super().__init__(parent, padding=10)
        self.manager = manager or multilink.MultiLinkManager()
        self.events = queue.Queue(); self.busy = False
        s = self.manager.settings
        self.enabled = tk.BooleanVar(value=s['multilink_enabled'])
        self.mode = tk.StringVar(value=s['multilink_mode'])
        self.dscp = tk.BooleanVar(value=s['multilink_dscp'])
        self.split = tk.BooleanVar(value=s['multilink_bulk_split'])
        self.feeds = tk.BooleanVar(value=s['multilink_status_feeds'])
        self.guard = tk.BooleanVar(value=self.manager.journal.guard_active)
        self.ab_text = ''
        self.status = tk.StringVar(value='Detecting links (read only)…')
        bar = ttk.Frame(self); bar.pack(fill='x')
        ttk.Checkbutton(bar, text='Network Links on', variable=self.enabled, command=self.toggle).pack(side='left', padx=3)
        ttk.Label(bar, text='Mode').pack(side='left', padx=(12, 3))
        mode = ttk.Combobox(bar, textvariable=self.mode, values=list(netpolicy.MODES), state='readonly', width=13)
        mode.pack(side='left'); mode.bind('<<ComboboxSelected>>', lambda e: self.manager.set_mode(self.mode.get()))
        ttk.Checkbutton(bar, text='DSCP 46 for games', variable=self.dscp, command=self.save_flags).pack(side='left', padx=8)
        ttk.Checkbutton(bar, text='Bulk downloads on the other link', variable=self.split, command=self.save_flags).pack(side='left')
        ttk.Button(bar, text='Detect links', command=self.detect).pack(side='right', padx=3)
        ttk.Button(bar, text='Restore originals', command=lambda: self.run('restore', lambda: self.manager.restore(network=True, guard=True))).pack(side='right', padx=3)
        ttk.Button(bar, text='Run A/B proof', command=lambda: self.run('ab', self.manager.run_ab_benchmark)).pack(side='right', padx=3)
        guard = ttk.Frame(self); guard.pack(fill='x', pady=(6, 0))
        ttk.Checkbutton(guard, text=(f"Download guard: cap Windows Update to {s['download_guard_background_mbit']} Mbit/s in the background "
                                     f"and {s['download_guard_foreground_mbit']} Mbit/s in the foreground, and throttle OneDrive, so update "
                                     "bursts cannot flood the line during games (labeled admin request; Off restores)"),
                        variable=self.guard, command=self.toggle_guard).pack(side='left')
        extra = ttk.Frame(self); extra.pack(fill='x')
        ttk.Checkbutton(extra, text='Check official service status feeds every 5 minutes', variable=self.feeds,
                        command=self.save_flags).pack(side='left', padx=3)
        ttk.Button(extra, text='Apply now', command=lambda: self.run('apply', lambda: self.manager.tick(force=True))).pack(side='left', padx=8)
        ttk.Label(self, textvariable=self.status, wraplength=1000).pack(anchor='w', pady=6)
        self.tree = ttk.Treeview(self, columns=('link', 'kind', 'access', 'ping', 'jitter', 'loss', 'why'), show='headings', height=4)
        for key, title, width in [('link', 'Link', 110), ('kind', 'Adapter', 80), ('access', 'Access type', 90), ('ping', 'Median ms', 80),
                                  ('jitter', 'Jitter ms', 70), ('loss', 'Loss %', 60), ('why', 'Evidence', 480)]:
            self.tree.heading(key, text=title); self.tree.column(key, width=width)
        self.tree.pack(fill='x', pady=4)
        apps = ttk.LabelFrame(self, text='Link for each app (used in per_app mode)', padding=8); apps.pack(fill='x', pady=4)
        self.app = tk.StringVar(value='cs2.exe'); self.app_link = tk.StringVar(value='auto')
        ttk.Entry(apps, textvariable=self.app, width=24).pack(side='left')
        self.link_choice = ttk.Combobox(apps, textvariable=self.app_link, values=['auto'], state='readonly', width=16)
        self.link_choice.pack(side='left', padx=5)
        ttk.Button(apps, text='Save choice', command=self.save_app).pack(side='left')
        self.app_summary = tk.StringVar(); ttk.Label(apps, textvariable=self.app_summary, wraplength=700).pack(side='left', padx=10)
        ttk.Label(self, text=LIMITS, wraplength=1000, foreground='#d29922', justify='left').pack(anchor='w', pady=4)
        ttk.Label(self, text='Service status (official feeds) and game server comparison').pack(anchor='w')
        self.log_box = scrolledtext.ScrolledText(self, height=9, wrap='word', state='disabled', background='#0d1117',
                                                 foreground='#c9d1d9', insertbackground='#c9d1d9')
        self.log_box.pack(fill='both', expand=True, pady=4)
        self.show_apps()
        self.after(250, self.drain)
        self.after(1500, self.detect)
        self.after(5000, self.periodic)
        self.feed_busy = False

    def detect(self):
        # Probing starts on demand or when sharing is on; it is read only and rate limited.
        self.manager.sampler.start()
        self.run('detect', lambda: self.manager.refresh_links())

    def run(self, kind, fn):
        if self.busy:
            self.status.set('Still working on the previous request…'); return
        self.busy = True
        self.status.set({'ab': 'Running the A/B proof (bounded downloads, about a minute)…', 'restore': 'Restoring originals (labeled admin request)…'}.get(kind, 'Working…'))
        def worker():
            try:
                self.events.put((kind, fn()))
            except Exception as exc:
                self.events.put(('error', f'{type(exc).__name__}: {exc}'))
        threading.Thread(target=worker, daemon=True, name=f'NetworkLinks-{kind}').start()

    def toggle(self):
        self.run('toggle', lambda: self.manager.set_enabled(self.enabled.get()))

    def toggle_guard(self):
        self.run('guard', lambda: self.manager.set_download_guard(self.guard.get()))

    def save_flags(self):
        self.manager.settings['multilink_dscp'] = self.dscp.get()
        self.manager.settings['multilink_bulk_split'] = self.split.get()
        self.manager.settings['multilink_status_feeds'] = self.feeds.get()
        self.manager._save()

    def save_app(self):
        try:
            self.manager.set_app_link(self.app.get(), self.app_link.get())
        except ValueError as exc:
            self.status.set(str(exc)); return
        self.show_apps()

    def show_apps(self):
        choices = self.manager.settings['multilink_app_links']
        self.app_summary.set(', '.join(f'{k} → {v}' for k, v in sorted(choices.items())) or 'All apps: auto (games on the steadier link).')

    def periodic(self):
        if not self.busy and self.manager.settings['multilink_enabled']:
            def cycle():
                self.manager.refresh_links(probe_egress=False)
                self.manager.tick()
            self.run('cycle', cycle)
        if self.manager.settings['multilink_status_feeds'] and not self.feed_busy:
            # Separate worker: slow vendor pages never block the buttons.
            self.feed_busy = True
            def feeds():
                try:
                    self.events.put(('feeds', self.manager.status.refresh()))
                except Exception as exc:
                    self.events.put(('feeds', {'Status feeds': {'state': 'error', 'detail': type(exc).__name__}}))
            threading.Thread(target=feeds, daemon=True, name='NetworkLinks-feeds').start()
        self.after(15000, self.periodic)

    def write_log(self, text):
        self.log_box.configure(state='normal'); self.log_box.delete('1.0', 'end'); self.log_box.insert('1.0', text)
        self.log_box.configure(state='disabled')

    def render(self, statuses=None):
        summary = self.manager.summary()
        self.tree.delete(*self.tree.get_children())
        for row in summary['links']:
            self.tree.insert('', 'end', values=(row['alias'], row['kind'], row['access'], row['median_ms'], row['jitter_ms'],
                                                row['loss_pct'], ' '.join(row['reasons'])[:200]))
        self.link_choice.configure(values=['auto'] + [r['alias'] for r in summary['links']])
        state = 'on' if self.manager.settings['multilink_enabled'] else 'off'
        self.status.set(f"Network Links {state}. {len(summary['links'])} link(s), relationship: {summary['relationship']}. {summary['message']}")
        if statuses is None:
            return
        lines = [f"{name}: {r['state']}. {r.get('detail', '')}" for name, r in statuses.items()]
        neutral = netmetrics.NEUTRAL_TARGETS[0]
        snap = self.manager.sampler.snapshot() if hasattr(self.manager.sampler, 'snapshot') else {}
        for app, ips in self.manager.game_ips.items():
            for link in self.manager.links:
                for ip in ips[:2]:
                    server, base = snap.get((link.alias, ip)), snap.get((link.alias, neutral))
                    if server and base:
                        d = service_status.diagnose(server, base, statuses)
                        lines.append(f'{app} {ip} via {link.alias}: {d["verdict"]}. {d["detail"]}')
        self.write_log('\n'.join(([self.ab_text, ''] if self.ab_text else []) + lines) or 'No status yet.')

    def drain(self):
        try:
            while True:
                kind, value = self.events.get_nowait()
                if kind == 'feeds':
                    self.feed_busy = False
                    self.render(value)
                    continue
                self.busy = False
                if kind == 'error':
                    self.status.set(f'Network Links needs attention: {value}. No partial change was left unrecorded.')
                elif kind == 'ab':
                    self.ab_text = format_ab(value); self.write_log(self.ab_text); self.render()
                elif kind in ('restore', 'toggle', 'guard'):
                    if kind == 'guard' and not value[0]:
                        self.guard.set(not self.guard.get())  # the change did not happen; show the real state
                    self.render(); self.status.set(value[1] if isinstance(value, tuple) else str(value))
                elif kind == 'cycle':
                    self.render()
                else:
                    self.render()
        except queue.Empty:
            pass
        self.after(250, self.drain)


def format_ab(result):
    if result.get('status') != 'measured':
        return f"A/B proof skipped: {result.get('reason')}"
    s, d, v = result['single'], result['dual'], result['verdict']
    out = [f"A (single link {s['link']}): idle median {s['idle_ping']['median_ms']} ms, under download p95 "
           f"{s['loaded_ping']['p95_ms']} ms, jitter {s['loaded_ping']['jitter_ms']} ms, loss {s['loaded_ping']['loss_pct']} %, "
           f"download {s['download_mbit_s']} Mbit/s."]
    if d:
        out.append(f"B (games on {d['game_link']}, bulk on {d['bulk_link']}): under download p95 {d['loaded_ping']['p95_ms']} ms, "
                   f"jitter {d['loaded_ping']['jitter_ms']} ms, loss {d['loaded_ping']['loss_pct']} %, both links {d['download_mbit_s']} Mbit/s.")
    out.append(('GAIN: ' if v['gain'] else 'NO GAIN: ') + v['reason'])
    return '\n'.join(out)
