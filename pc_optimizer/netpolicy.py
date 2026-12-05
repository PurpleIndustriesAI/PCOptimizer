"""Multi link policy: pick a game link and a bulk link, plan supported Windows changes, journal and restore.

Supported mechanisms only:
  * interface metrics (which link new flows use by default),
  * /32 host routes in the ActiveStore (per destination; gone after a reboot),
  * QoS DSCP marking per executable (helps only when the router honours DSCP),
  * the download guard: Delivery Optimization bandwidth policy and QoS throttles for bulk apps.
Windows cannot split one TCP or UDP flow across two links, has no supported per app routing for
third party programs, and two links into the same router or ISP do not add internet bandwidth.
Established flows keep their source address and link, so a plan never moves a live game session.
"""
from datetime import datetime
import ipaddress
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import uuid

from . import netmetrics

DEFAULTS = {
    'multilink_enabled': False,          # on by default only after an A/B run shows a gain
    'multilink_mode': 'auto',            # auto | prefer_wired | per_app
    'multilink_app_links': {},           # exe -> link alias, or 'auto'
    'multilink_dscp': True,
    'multilink_bulk_split': True,
    'multilink_status_feeds': False,     # opt in: polls official vendor status pages
    'download_guard_background_mbit': 20,
    'download_guard_foreground_mbit': 60,
}
MODES = ('auto', 'prefer_wired', 'per_app')
GAME_METRIC, BULK_METRIC = 10, 40
MIN_SAMPLES = 5
MAX_ROUTES_PER_APP, MAX_ROUTES = 16, 64
POLICY_PREFIX = 'PCOptimizer MultiLink '
GUARD_PREFIX = 'PCOptimizer Guard '
GUARD_APPS = ('onedrive.exe', 'onedrive.sync.service.exe')
DO_POLICY_KEY = r'HKLM:\SOFTWARE\Policies\Microsoft\Windows\DeliveryOptimization'
DO_VALUES = ('DOMaxBackgroundDownloadBandwidth', 'DOMaxForegroundDownloadBandwidth')
WRAPPER = Path.home() / '.local/bin/Invoke-LabeledElevation.ps1'
ALLOW_DOCUMENTATION = False              # tests only: accept RFC 5737 example addresses
_EXE = re.compile(r'[A-Za-z0-9 ._()+-]{1,64}\.exe')
_CGNAT = ipaddress.ip_network('100.64.0.0/10')
SYSTEM32 = Path(os.environ.get('SystemRoot', r'C:\Windows')) / 'System32'


def settings_with_defaults(settings):
    merged = dict(DEFAULTS)
    merged.update({k: v for k, v in (settings or {}).items() if k in DEFAULTS})
    if merged['multilink_mode'] not in MODES:
        merged['multilink_mode'] = 'auto'
    if not isinstance(merged['multilink_app_links'], dict):
        merged['multilink_app_links'] = {}
    return merged


def _route(ip, link, app):
    return dict(prefix=f'{ip}/32', if_index=link.if_index, next_hop=link.gateway, app=app)


def measured(metrics, alias):
    s = metrics.get(alias) or {}
    return (s.get('received') or 0) >= MIN_SAMPLES


def choose_links(links, metrics, mode):
    ranked = sorted(links, key=lambda l: netmetrics.score(metrics.get(l.alias)))
    if mode == 'prefer_wired':
        wired = [l for l in ranked if l.wired]
        ranked = wired + [l for l in ranked if not l.wired]
    game = ranked[0]
    bulk = ranked[1] if len(ranked) > 1 else None
    return game, bulk


def plan(links, metrics, settings, game_endpoints, bulk_endpoints, relationship='unknown'):
    """Pure planner. Returns metrics {if_index: metric}, routes, dscp_apps, notes and the chosen links."""
    s = settings_with_defaults(settings)
    empty = dict(metrics={}, routes=[], dscp_apps=[], notes=[], game_link=None, bulk_link=None)
    if not s['multilink_enabled'] or not links:
        return empty
    by_alias = {l.alias: l for l in links}
    game, bulk = choose_links(links, metrics, s['multilink_mode'])
    result = dict(empty, game_link=game.alias, bulk_link=bulk.alias if bulk else None)
    notes = result['notes']
    if bulk is None:
        notes.append('Only one link is connected; nothing to share. Failover starts when a second link appears.')
    elif s['multilink_mode'] != 'prefer_wired' and not all(measured(metrics, l.alias) for l in links):
        notes.append('Still measuring both links; no change is made until each has enough samples.')
        return dict(result, game_link=None, bulk_link=None)
    else:
        result['metrics'] = {game.if_index: GAME_METRIC, bulk.if_index: BULK_METRIC}
    if relationship == 'same_router':
        notes.append('Both links reach the same router, so this does not add internet bandwidth. '
                     'It still keeps game traffic on the steadier local link and gives failover.')
    elif relationship == 'same_isp_egress':
        notes.append('Both links leave through the same public IP (one ISP line); total bandwidth is that line.')
    choices = s['multilink_app_links'] if s['multilink_mode'] == 'per_app' else {}
    routes = []
    for app, ips in game_endpoints.items():
        target = by_alias.get(choices.get(app, 'auto'), game)
        routes += [_route(ip, target, app) for ip in ips[:MAX_ROUTES_PER_APP]]
    split = bulk is not None and s['multilink_bulk_split'] and relationship in ('different_egress', 'unknown')
    for app, ips in bulk_endpoints.items():
        chosen = by_alias.get(choices.get(app, 'auto'))
        if chosen is not None or split:
            routes += [_route(ip, chosen or bulk, app) for ip in ips[:MAX_ROUTES_PER_APP]]
    taken = set()
    result['routes'] = [r for r in routes if not (r['prefix'] in taken or taken.add(r['prefix']))][:MAX_ROUTES]
    if s['multilink_dscp']:
        result['dscp_apps'] = sorted(
            app for app in game_endpoints
            if not any(k in app.lower() for k in ('reclaimer', 'reach', 'mcc-win64-shipping', 'halo'))
        )
    if bulk is not None:
        notes.append('One connection always stays on one link; spreading happens per destination, not per packet.')
    return result


class Failover:
    """Swap the game link only after several bad windows in a row, then hold for a cooldown."""

    def __init__(self, bad_windows=3, cooldown_s=120, loss_pct=20, clock=time.monotonic):
        self.bad_windows, self.cooldown_s, self.loss_pct, self.clock = bad_windows, cooldown_s, loss_pct, clock
        self.strikes, self.last_swap = 0, None

    def update(self, current, current_stats, other, other_stats):
        bad = not current_stats.get('received') or current_stats['loss_pct'] >= self.loss_pct
        healthy_other = other_stats.get('received') and other_stats['loss_pct'] < self.loss_pct
        self.strikes = self.strikes + 1 if bad and healthy_other else 0
        cooling = self.last_swap is not None and self.clock() - self.last_swap < self.cooldown_s
        if self.strikes >= self.bad_windows and not cooling:
            self.strikes, self.last_swap = 0, self.clock()
            return other
        return None


# ---------- validation: nothing reaches PowerShell unless it passes these ----------

def _int(value, low=1, high=9999):
    if isinstance(value, bool) or not (isinstance(value, int) or (isinstance(value, str) and value.isascii() and value.isdigit())):
        raise ValueError(f'Not an integer: {value!r}')
    number = int(value)
    if not low <= number <= high:
        raise ValueError(f'Out of range: {number}')
    return number


def _host_prefix(prefix):
    network = ipaddress.ip_network(prefix, strict=True)
    address = network.network_address
    documentation = ALLOW_DOCUMENTATION and any(address in n for n in netmetrics._DOCUMENTATION)
    if network.version != 4 or network.prefixlen != 32 or not (address.is_global or documentation):
        raise ValueError(f'Only public /32 host routes are allowed: {prefix}')
    return str(network)


def _gateway(value):
    ip = ipaddress.ip_address(value)
    if ip.version != 4 or ip.is_unspecified or ip.is_loopback or ip.is_link_local or ip.is_multicast \
            or not (ip.is_private or ip in _CGNAT):
        raise ValueError(f'Next hop must be a LAN or carrier gateway: {value}')
    return str(ip)


def _exe(name):
    if not isinstance(name, str) or not _EXE.fullmatch(name) or "'" in name:
        raise ValueError(f'Not a plain executable name: {name!r}')
    return name


def label(text, limit=120):
    """Plain text for UAC labels: no control characters, quotes or backslashes."""
    return re.sub(r'[\x00-\x1f\x7f"\'`\\]', '', str(text))[:limit]


def _step(command):
    return f'try {{ {command} }} catch {{ $script:failed++; "FAIL: $($_.Exception.Message)" | Out-File -LiteralPath $log -Append -Encoding utf8 }}'


def apply_script(p, previous_routes=()):
    """previous_routes: journaled routes no longer wanted; removed only on the same interface."""
    lines = []
    for index, metric in p.get('metrics', {}).items():
        lines.append(_step(f'Set-NetIPInterface -InterfaceIndex {_int(index)} -AddressFamily IPv4 -InterfaceMetric {_int(metric, 1, 9999)}'))
    wanted = {(r['prefix'], r['if_index']) for r in p.get('routes', [])}
    for r in previous_routes:
        if (r['prefix'], r['if_index']) not in wanted:
            lines.append(_step(f"Remove-NetRoute -DestinationPrefix '{_host_prefix(r['prefix'])}' -InterfaceIndex {_int(r['if_index'])} "
                               f"-PolicyStore ActiveStore -Confirm:$false -ErrorAction Stop"))
    for r in p.get('routes', []):
        prefix, index, hop = _host_prefix(r['prefix']), _int(r['if_index']), _gateway(r['next_hop'])
        lines.append(_step(f"if (-not (Get-NetRoute -DestinationPrefix '{prefix}' -InterfaceIndex {index} -PolicyStore ActiveStore "
                           f"-ErrorAction SilentlyContinue)) {{ New-NetRoute -DestinationPrefix '{prefix}' -InterfaceIndex {index} "
                           f"-NextHop '{hop}' -RouteMetric 1 -PolicyStore ActiveStore -ErrorAction Stop | Out-Null }}"))
    for app in p.get('dscp_apps', []):
        name = POLICY_PREFIX + _exe(app)
        lines.append(_step(f"if (-not (Get-NetQosPolicy -Name '{name}' -PolicyStore ActiveStore -ErrorAction SilentlyContinue)) "
                           f"{{ New-NetQosPolicy -Name '{name}' -AppPathNameMatchCondition '{app}' -DSCPAction 46 "
                           f"-NetworkProfile All -PolicyStore ActiveStore -ErrorAction Stop | Out-Null }}"))
    return '\n'.join(lines) + '\n'


def guard_script(background_mbit, foreground_mbit, apps=GUARD_APPS):
    """Cap Windows Update (Delivery Optimization) and sync apps so a burst cannot flood the line."""
    background = _int(background_mbit, 1, 1000) * 125   # Mbit/s to KB/s
    foreground = _int(foreground_mbit, 1, 1000) * 125
    lines = [_step(f"New-Item -Path '{DO_POLICY_KEY}' -Force -ErrorAction Stop | Out-Null"),
             _step(f"Set-ItemProperty -Path '{DO_POLICY_KEY}' -Name '{DO_VALUES[0]}' -Type DWord -Value {background} -ErrorAction Stop"),
             _step(f"Set-ItemProperty -Path '{DO_POLICY_KEY}' -Name '{DO_VALUES[1]}' -Type DWord -Value {foreground} -ErrorAction Stop")]
    for app in apps:
        name = GUARD_PREFIX + _exe(app)
        lines.append(_step(f"if (-not (Get-NetQosPolicy -Name '{name}' -ErrorAction SilentlyContinue)) {{ New-NetQosPolicy -Name '{name}' "
                           f"-AppPathNameMatchCondition '{app}' -ThrottleRateActionBitsPerSecond {background * 8000} "
                           f"-NetworkProfile All -ErrorAction Stop | Out-Null }}"))
    return '\n'.join(lines) + '\n'


def read_do_policy():
    """Current DO bandwidth policy values (None when absent); read only."""
    try:
        import winreg
    except ImportError:
        return {name: None for name in DO_VALUES}
    values = {}
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r'SOFTWARE\Policies\Microsoft\Windows\DeliveryOptimization') as key:
            for name in DO_VALUES:
                try:
                    values[name] = int(winreg.QueryValueEx(key, name)[0])
                except (OSError, ValueError):
                    values[name] = None
    except OSError:
        values = {name: None for name in DO_VALUES}
    return values


class Journal:
    """Remembers the original state before the first change, and everything the app added."""

    def __init__(self, path):
        self.path = Path(path) if path else None
        self.state = self._empty()
        if self.path and self.path.is_file():
            try:
                self._load(json.loads(self.path.read_text(encoding='utf-8')))
            except (OSError, ValueError, TypeError, AttributeError):
                pass

    @staticmethod
    def _empty():
        return dict(originals={}, routes=[], policies=[], registry={}, guard_policies=[])

    def _load(self, data):
        if not isinstance(data, dict):
            return
        for index, original in (data.get('originals') or {}).items():
            try:
                self.state['originals'][str(_int(index))] = dict(alias=str(original.get('alias', ''))[:64],
                    metric=_int(original['metric'], 0, 9999), automatic=bool(original['automatic']),
                    set_to=_int(original['set_to'], 1, 9999) if original.get('set_to') is not None else None)
            except (KeyError, ValueError, TypeError, AttributeError):
                continue
        for r in data.get('routes') or []:
            try:
                self.state['routes'].append(dict(prefix=_host_prefix(r['prefix']), if_index=_int(r['if_index'])))
            except (KeyError, ValueError, TypeError):
                continue
        for key, prefix in (('policies', POLICY_PREFIX), ('guard_policies', GUARD_PREFIX)):
            for name in data.get(key) or []:
                if isinstance(name, str) and name.startswith(prefix):
                    try:
                        _exe(name[len(prefix):])
                        self.state[key].append(name)
                    except ValueError:
                        continue
        for name, value in (data.get('registry') or {}).items():
            if name in DO_VALUES and (value is None or isinstance(value, int)):
                self.state['registry'][name] = value
        if data.get('applied_at'):
            self.state['applied_at'] = str(data['applied_at'])[:40]

    def _save(self):
        if self.path:
            from . import store
            store._atomic_write(self.path, self.state)

    def record_originals(self, links, changed_indexes=None):
        """Only interfaces the plan changes are recorded, so restore leaves the others alone."""
        for l in links:
            if changed_indexes is not None and l.if_index not in changed_indexes:
                continue
            self.state['originals'].setdefault(str(l.if_index), dict(alias=l.alias, metric=l.metric, automatic=l.automatic_metric, set_to=None))
        self._save()

    def record_pending(self, p):
        """Written before elevating, so a partial or timed out apply is still restorable."""
        known = {(r['prefix'], r['if_index']) for r in self.state['routes']}
        self.state['routes'] += [dict(prefix=r['prefix'], if_index=r['if_index']) for r in p.get('routes', [])
                                 if (r['prefix'], r['if_index']) not in known]
        for app in p.get('dscp_apps', []):
            if POLICY_PREFIX + app not in self.state['policies']:
                self.state['policies'].append(POLICY_PREFIX + _exe(app))
        for index, metric in p.get('metrics', {}).items():
            if str(index) in self.state['originals']:
                self.state['originals'][str(index)]['set_to'] = int(metric)
        self._save()

    def record_applied(self, p, previous_routes=()):
        wanted = {(r['prefix'], r['if_index']) for r in p.get('routes', [])}
        self.state['routes'] = [r for r in self.state['routes'] if (r['prefix'], r['if_index']) in wanted
                                or not any((r['prefix'], r['if_index']) == (o['prefix'], o['if_index']) for o in previous_routes)]
        self.state['applied_at'] = datetime.now().astimezone().isoformat()
        self._save()

    def record_guard(self, original_registry, apps=GUARD_APPS):
        for name in DO_VALUES:
            self.state['registry'].setdefault(name, original_registry.get(name))
        for app in apps:
            if GUARD_PREFIX + app not in self.state['guard_policies']:
                self.state['guard_policies'].append(GUARD_PREFIX + _exe(app))
        self._save()

    @property
    def active(self):
        s = self.state
        return bool(s['routes'] or s['policies'] or s['registry'] or s['guard_policies'] or s.get('applied_at'))

    def restore_script(self, network=True, guard=True):
        lines = []
        if network:
            for index, original in self.state['originals'].items():
                if original['automatic']:
                    lines.append(_step(f'Set-NetIPInterface -InterfaceIndex {_int(index)} -AddressFamily IPv4 -AutomaticMetric Enabled'))
                else:
                    lines.append(_step(f"Set-NetIPInterface -InterfaceIndex {_int(index)} -AddressFamily IPv4 "
                                       f"-InterfaceMetric {_int(original['metric'], 0, 9999)}"))
            for r in self.state['routes']:
                lines.append(_step(f"Remove-NetRoute -DestinationPrefix '{_host_prefix(r['prefix'])}' -InterfaceIndex {_int(r['if_index'])} "
                                   f"-PolicyStore ActiveStore -Confirm:$false -ErrorAction SilentlyContinue"))
            for name in self.state['policies']:
                lines.append(_step(f"Remove-NetQosPolicy -Name '{name}' -PolicyStore ActiveStore -Confirm:$false -ErrorAction SilentlyContinue"))
        for name, value in (self.state['registry'] if guard else {}).items():
            if value is None:
                lines.append(_step(f"Remove-ItemProperty -Path '{DO_POLICY_KEY}' -Name '{name}' -ErrorAction SilentlyContinue"))
            else:
                lines.append(_step(f"Set-ItemProperty -Path '{DO_POLICY_KEY}' -Name '{name}' -Type DWord -Value {_int(value, 0, 10 ** 7)}"))
        for name in (self.state['guard_policies'] if guard else []):
            lines.append(_step(f"Remove-NetQosPolicy -Name '{name}' -Confirm:$false -ErrorAction SilentlyContinue"))
        return '\n'.join(lines) + '\n'

    def clear(self, network=True, guard=True):
        if network:
            self.state.update(originals={}, routes=[], policies=[])
            self.state.pop('applied_at', None)
        if guard:
            self.state.update(registry={}, guard_policies=[])
        self._save()

    @property
    def network_active(self):
        s = self.state
        return bool(s['routes'] or s['policies'] or s['originals'] or s.get('applied_at'))

    @property
    def guard_active(self):
        return bool(self.state['registry'] or self.state['guard_policies'])


# ---------- elevation ----------

def _run_hidden(cmd):
    flags = subprocess.CREATE_NO_WINDOW if sys.platform == 'win32' else 0
    try:
        return subprocess.run(cmd, creationflags=flags, timeout=300).returncode
    except subprocess.TimeoutExpired:
        return 124


class _LockedFile:
    """Hold a file open with no write or delete sharing, so nobody can swap it while UAC is pending."""

    def __init__(self, path, writable_by_others=False):
        self.path, self.handle = str(path), None
        if sys.platform != 'win32':
            return
        import ctypes
        from ctypes import wintypes
        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel.CreateFileW.restype = wintypes.HANDLE
        kernel.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                                       wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
        share = 0x1 | (0x2 if writable_by_others else 0)            # FILE_SHARE_READ [| WRITE], never DELETE
        handle = kernel.CreateFileW(self.path, 0x80000000, share, None, 3, 0x80, None)  # GENERIC_READ, OPEN_EXISTING
        if handle in (None, wintypes.HANDLE(-1).value):
            raise OSError(ctypes.get_last_error(), 'Could not lock the elevation script')
        self.kernel, self.handle = kernel, handle

    def close(self):
        if self.handle:
            self.kernel.CloseHandle(self.handle)
            self.handle = None


def run_elevated(script, reason, wrapper=WRAPPER, work_dir=None, run=_run_hidden, session='PC Optimizer Network Links'):
    """Run validated script text through the labeled elevation helper; the UI itself never elevates.

    The file is created fresh under a random name, locked against writes and deletion, and read back
    before the prompt, so what the UAC label describes is exactly what runs. The outcome is read from
    a log the elevated stub writes next to it, because the helper does not pass exit codes through.
    """
    wrapper = Path(wrapper)
    if not wrapper.is_file():
        return False, 'The labeled elevation helper is missing, so no network change was made.'
    from . import store
    work = Path(work_dir) if work_dir else store.DATA_DIR / 'multilink'
    work.mkdir(parents=True, exist_ok=True)
    path = work / f'ml-{uuid.uuid4().hex}.ps1'
    log = path.with_suffix('.log')
    body = ("param([string]$RequestedBy)\n$ErrorActionPreference='Stop'\n$script:failed = 0\n"
            "$log = [IO.Path]::ChangeExtension($PSCommandPath, '.log')\n"
            "\"REQUESTED-BY: $RequestedBy\" | Out-File -LiteralPath $log -Encoding utf8\n"
            f"{script}"
            "if ($script:failed) { \"RESULT: FAIL $script:failed\" | Out-File -LiteralPath $log -Append -Encoding utf8; exit 1 }\n"
            "\"RESULT: OK\" | Out-File -LiteralPath $log -Append -Encoding utf8\n")
    data = body.encode('utf-8-sig')
    locks = []
    try:
        with open(path, 'xb') as stream:
            stream.write(data)
        with open(log, 'xb'):
            pass
        locks = [_LockedFile(path), _LockedFile(log, writable_by_others=True)]
        if path.read_bytes() != data:
            return False, 'The elevation script changed before approval, so it was not run.'
        cmd = [str(SYSTEM32 / 'WindowsPowerShell/v1.0/powershell.exe'), '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass',
               '-WindowStyle', 'Hidden', '-File', str(wrapper), '-App', 'PC Optimizer', '-Session', label(session),
               '-Reason', label(reason), '-Script', str(path), '-Wait']
        code = run(cmd)
        for lock in locks:
            lock.close()
        outcome = log.read_text(encoding='utf-8-sig', errors='replace') if log.is_file() else ''
        if 'RESULT: OK' in outcome:
            return True, 'Applied.'
        if code == 124:
            return False, 'Windows approval timed out; nothing was confirmed.'
        if 'RESULT: FAIL' in outcome:
            return False, 'Some Windows changes failed; the rest are recorded for restore.'
        return False, 'The admin request was declined or did not run; no change was made.'
    except OSError as exc:
        return False, f'Could not prepare the admin request: {exc.strerror or exc}'
    finally:
        for lock in locks:
            lock.close()
        for leftover in (path, log):
            try:
                leftover.unlink()
            except OSError:
                pass
