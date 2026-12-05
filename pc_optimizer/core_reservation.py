"""Reversible background affinity policy using measured processor topology."""
import json
import os
import time

import psutil

from . import store
from .electron_affinity import cpu_topology, first_core_logicals


class FirstCoreReservation:
    def __init__(self, path=None, process=psutil.Process, topology=cpu_topology):
        self.path = path or store.DATA_DIR / 'first-core-originals.json'
        self.process = process
        self.topology = topology
        self.last_at = 0
        self.enabled = None
        self.last = {'status': 'inactive'}
        try:
            self.saved = json.loads(self.path.read_text(encoding='utf-8'))
            if not isinstance(self.saved, dict):
                self.saved = {}
        except (OSError, ValueError):
            self.saved = {}

    def _save(self):
        store._atomic_write(self.path, self.saved)

    def reconcile(self, candidates, enabled, exempt):
        now = time.monotonic()
        if enabled == self.enabled and now - self.last_at < 30:
            return self.last
        self.enabled, self.last_at = enabled, now
        try:
            excluded = first_core_logicals(self.topology()) if enabled else []
        except (OSError, ValueError, RuntimeError):
            # If topology becomes unavailable, restore only our own changes.
            excluded, enabled = [], False
        eligible = {pid for pid, name, exe, game, _ in candidates
                    if enabled and not game and exe and pid != os.getpid() and not exempt(pid, name, exe)}
        outcomes = []
        for pid in sorted(eligible | {int(p) for p in self.saved}):
            key = str(pid)
            saved = self.saved.get(key)
            try:
                proc = self.process(pid)
                created = proc.create_time()
                current = sorted(proc.cpu_affinity())
                if saved and saved['created'] != created:
                    self.saved.pop(key)
                    self._save()
                    saved = None
                if saved and current != saved['applied']:
                    # Respect changes made by the user or another application.
                    outcomes.append({'pid': pid, 'status': 'external_change_preserved'})
                    continue
                if pid not in eligible:
                    if saved:
                        proc.cpu_affinity(saved['original'])
                        if sorted(proc.cpu_affinity()) != saved['original']:
                            raise RuntimeError('Restoration readback mismatch')
                        self.saved.pop(key)
                        self._save()
                    outcomes.append({'pid': pid, 'status': 'restored'})
                    continue
                desired = sorted(set(current) - set(excluded))
                if not desired:
                    outcomes.append({'pid': pid, 'status': 'existing_affinity_conflicts'})
                    continue
                if desired != current:
                    self.saved[key] = {'created': created, 'original': current, 'applied': desired}
                    self._save()
                    if proc.create_time() != created or not proc.is_running():
                        raise RuntimeError('Process identity changed')
                    proc.cpu_affinity(desired)
                if sorted(proc.cpu_affinity()) != desired:
                    raise RuntimeError('Affinity readback mismatch')
                outcomes.append({'pid': pid, 'status': 'verified'})
            except psutil.NoSuchProcess:
                self.saved.pop(key, None)
                self._save()
            except (psutil.Error, OSError, RuntimeError, KeyError, TypeError, ValueError) as exc:
                outcomes.append({'pid': pid, 'status': 'unavailable', 'reason': type(exc).__name__})
        self.last = {'status': 'active' if enabled else 'inactive',
                     'reserved_physical_core': 0 if enabled else None,
                     'reserved_logical_threads': excluded,
                     'physical_cores_total': psutil.cpu_count(logical=False),
                     'logical_threads_total': psutil.cpu_count(logical=True),
                     'excluded_logical_processors': excluded,
                     'owned_changes': len(self.saved), 'processes': outcomes,
                     'limits': 'This reduces eligible background work on physical core 0 (first two logical threads). Existing restrictions are preserved.'}
        return self.last
