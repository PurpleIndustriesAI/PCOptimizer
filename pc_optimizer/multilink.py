"""Multi link controller: ties discovery, sampling, planning, journaled changes and status feeds together.

Admin changes (metrics, host routes, DSCP, download guard) only ever run through the labeled
elevation helper. While a game runs, the only change made is a failover off a failing link, so no
UAC prompt steals focus mid match. A declined prompt backs off and then pauses automatic changes.
Turning the feature off replays the journal, which restores the recorded originals.
"""
from datetime import datetime
import json
import logging
import threading
import time

from . import netlinks, netmetrics, netpolicy, service_status, store

log = logging.getLogger(__name__)
APPLY_GAP_S = 600
MAX_DECLINES = 2


class MultiLinkManager:
    def __init__(self, settings=None, discover=netlinks.discover, elevate=netpolicy.run_elevated,
                 game_running=netmetrics.game_running, endpoints=netmetrics.endpoints_by_process, clock=time.monotonic,
                 journal_path=None, sampler=None, read_do_policy=netpolicy.read_do_policy):
        self.settings = netpolicy.settings_with_defaults(settings if settings is not None else store.load_settings())
        self.discover, self.elevate, self.game_running, self.endpoints, self.clock = discover, elevate, game_running, endpoints, clock
        self.read_do_policy = read_do_policy
        self.journal = netpolicy.Journal(journal_path if journal_path is not None else store.DATA_DIR / 'multilink-state.json')
        self.links, self.relationship, self.access, self.egress = [], 'unknown', {}, {}
        self.sampler = sampler or netmetrics.Sampler(lambda: self.links, self._targets, interval=2.0)
        self.failover = netpolicy.Failover()
        self.status = service_status.StatusFeed(cache_path=store.DATA_DIR / 'service-status.json')
        self.last_plan, self.last_key, self.last_attempt, self.declines = None, None, None, 0
        self.message = 'Restore pending: a previous change is still recorded.' if self.journal.network_active and \
            not self.settings['multilink_enabled'] else 'Not started.'
        self.game_ips = {}
        self._lock = threading.Lock()

    # ---------- read only ----------
    def _baseline(self):
        return list(netmetrics.NEUTRAL_TARGETS) + [l.gateway for l in self.links]

    def _targets(self):
        """Baselines first, so link scores never starve; game servers are sampled for diagnosis only."""
        ips = [ip for values in self.game_ips.values() for ip in values][:2]
        return self._baseline() + ips

    def refresh_links(self, probe_egress=True):
        self.links = self.discover()
        for link in self.links:
            info = dict(kind=link.kind)
            if probe_egress:
                try:
                    ip = netlinks.egress_ip(link.ipv4)
                except Exception:
                    ip = None
                default = link.if_index == min(self.links, key=lambda l: l.metric).if_index
                self.egress[link.alias] = dict(ip=ip, rdns=netlinks.reverse_dns(ip) if ip else '',
                                               hops=netlinks.first_hops() if default else [])
            cached = self.egress.get(link.alias, {})
            info.update(rdns=cached.get('rdns', ''), hop_ips=cached.get('hops', []))
            info.update({k: v for k, v in self.sampler.link_stats(link.alias, netmetrics.NEUTRAL_TARGETS).items()
                         if k in ('median_ms', 'jitter_ms')})
            self.access[link.alias] = dict(netlinks.classify_access(info), egress_ip=cached.get('ip'))
        if len(self.links) >= 2:
            ips = {alias: e.get('ip') for alias, e in self.egress.items()}
            self.relationship = netlinks.relationship(self.links[0], self.links[1], ips)
        else:
            self.relationship = 'single_link'
        return self.links

    def link_metrics(self):
        baseline = self._baseline()
        return {l.alias: self.sampler.link_stats(l.alias, baseline) for l in self.links}

    def compute_plan(self):
        self.game_ips = self.endpoints(netmetrics.GAME_PROCESSES)
        bulk = self.endpoints(netmetrics.BULK_PROCESSES) if not self.game_ips else {}
        return netpolicy.plan(self.links, self.link_metrics(), self.settings, self.game_ips, bulk, self.relationship)

    @staticmethod
    def _key(plan):
        """What counts as a change: metrics, game routes and which bulk apps are split, not every CDN peer."""
        games = frozenset(r['prefix'] for r in plan['routes'] if r['app'] in netmetrics.GAME_PROCESSES)
        bulk_apps = frozenset(r['app'] for r in plan['routes'] if r['app'] not in netmetrics.GAME_PROCESSES)
        return (tuple(sorted(plan['metrics'].items())), games, bulk_apps, tuple(plan['dscp_apps']))

    # ---------- changes ----------
    def _apply(self, plan, reason):
        if not (plan['metrics'] or plan['routes'] or plan['dscp_apps']):
            # A vanished link takes its own default route with it, so Windows already fails over.
            self.message = ' '.join(plan['notes']) or 'Nothing to change.'
            self.last_plan, self.last_key = plan, self._key(plan)
            return True
        previous = list(self.journal.state['routes'])
        self.journal.record_originals(self.links, changed_indexes=set(plan['metrics']))
        self.journal.record_pending(plan)
        self.last_attempt = self.clock()
        ok, message = self.elevate(netpolicy.apply_script(plan, previous), reason)
        if ok:
            self.journal.record_applied(plan, previous)
            self.last_plan, self.last_key, self.declines = plan, self._key(plan), 0
        else:
            self.declines += 1
            if self.declines >= MAX_DECLINES:
                message += ' Automatic changes are paused; press Apply now to try again.'
        self.message = message + (' ' + ' '.join(plan['notes']) if plan['notes'] else '')
        return ok

    def _due(self):
        if self.declines >= MAX_DECLINES:
            return False
        if self.last_attempt is None:
            return True
        return self.clock() - self.last_attempt >= APPLY_GAP_S * (2 ** self.declines)

    def tick(self, force=False):
        """One control cycle; safe to call every few seconds."""
        if not self.settings['multilink_enabled'] or not self.links:
            return None
        with self._lock:
            plan = self.compute_plan()
            if plan['game_link'] is None:
                self.message = ' '.join(plan['notes'])
                return None
            current = self.last_plan and self.last_plan.get('game_link')
            aliases = {l.alias for l in self.links}
            if current and current not in aliases:
                return self._apply(plan, f'Failover: {current} disconnected, game traffic moves to {plan["game_link"]}')
            if current and current != plan['game_link'] and not force:
                swap = self.failover.update(current, self.sampler.link_stats(current, self._baseline()),
                                            plan['game_link'], self.sampler.link_stats(plan['game_link'], self._baseline()))
                if swap:
                    return self._apply(plan, f'Failover: game traffic moves from {current} to {swap} after repeated loss')
                return None  # a better score alone never moves games; hysteresis keeps the link stable
            if self.game_running() and not force:
                return None  # never prompt for UAC mid match except for failover
            if force:
                self.declines = 0
            if self._key(plan) != self.last_key and (force or self._due()):
                return self._apply(plan, 'Network Links: keep games on the steadier link and bulk downloads on the other')
        return None

    def set_enabled(self, enabled):
        self.settings['multilink_enabled'] = bool(enabled)
        self._save()
        if enabled:
            self.sampler.start()
            self.declines = 0
            return True, 'Network Links is on. Changes apply when no game is running.'
        return self.restore()

    def restore(self, network=True, guard=False):
        active = (network and self.journal.network_active) or (guard and self.journal.guard_active)
        if not active:
            self.message = 'Nothing to restore; no change was made.'
            return True, self.message
        ok, message = self.elevate(self.journal.restore_script(network=network, guard=guard),
                                   'Restore original network metrics, routes, QoS and update bandwidth policy')
        if ok:
            self.journal.clear(network=network, guard=guard)
            if network:
                self.last_plan = self.last_key = self.last_attempt = None
            self.message = 'Restored the original settings.'
        else:
            self.message = f'{message} The record is kept, so Restore can be retried.'
        return ok, self.message

    # ---------- download guard ----------
    def set_download_guard(self, enabled):
        """Cap Windows Update and OneDrive so their bursts cannot flood a 5G or DSL line during games."""
        if not enabled:
            return self.restore(network=False, guard=True)
        original = self.read_do_policy()
        self.journal.record_guard(original)
        script = netpolicy.guard_script(self.settings['download_guard_background_mbit'], self.settings['download_guard_foreground_mbit'])
        ok, message = self.elevate(script, 'Download guard: cap Windows Update and OneDrive bandwidth so game ping stays low')
        self.message = (f"Download guard on: Windows Update background {self.settings['download_guard_background_mbit']} Mbit/s, "
                        f"foreground {self.settings['download_guard_foreground_mbit']} Mbit/s; OneDrive throttled.") if ok else message
        return ok, self.message

    def set_mode(self, mode):
        if mode in netpolicy.MODES:
            self.settings['multilink_mode'] = mode
            self._save()

    def set_app_link(self, exe, alias):
        exe = netpolicy._exe(exe.strip().lower())
        links = dict(self.settings['multilink_app_links'])
        if alias in (None, '', 'auto'):
            links.pop(exe, None)
        else:
            links[exe] = alias
        self.settings['multilink_app_links'] = links
        self._save()

    def _save(self):
        current = store.load_settings()
        current.update({k: self.settings[k] for k in netpolicy.DEFAULTS})
        store.save_settings(current)

    # ---------- proof ----------
    def run_ab_benchmark(self, **kw):
        if not self.links:
            self.refresh_links(probe_egress=False)
        result = netmetrics.ab_benchmark(self.links, game_running=self.game_running, **kw)
        result['relationship'] = self.relationship
        path = store.DATA_DIR / 'multilink-benchmarks.json'
        try:
            history = json.loads(path.read_text(encoding='utf-8')) if path.is_file() else []
            history = history if isinstance(history, list) else []
        except (OSError, ValueError):
            history = []
        store._atomic_write(path, [result] + history[:49])
        return result

    def summary(self):
        rows = []
        baseline = self._baseline()
        for link in self.links:
            s = self.sampler.link_stats(link.alias, baseline)
            a = self.access.get(link.alias, {})
            rows.append(dict(alias=link.alias, kind=link.kind, access=a.get('label', 'Unknown'), reasons=a.get('reasons', []),
                             median_ms=s['median_ms'], jitter_ms=s['jitter_ms'], loss_pct=s['loss_pct'], metric=link.metric))
        return dict(at=datetime.now().astimezone().isoformat(), relationship=self.relationship, links=rows,
                    plan=self.last_plan, message=self.message, guard=self.journal.guard_active)
