"""Launcher-time memory warm-up: pages background apps out while you're NOT actively playing, so the trim never
lands on top of a game's loading.

Why: on 29 Oct 2026 the game-start "Initial game memory relief" emptied 4.4 to 15 GB from 113 to 269 processes at
the moment GMod began loading, and GMod stopped responding 1 to 2 minutes later each time. Doing the same trim while
a launcher sits open, or while the game idles in a menu, gets apps out of RAM before the next load instead.

When it trims (all measured, no guesses):
- a launcher is running (Steam, Epic, Riot, Battle.net, EA app, Ubisoft Connect, GOG Galaxy, and more), and
- the user is idle: no game running, or a game running but either no keyboard or mouse input for IDLE_INPUT_S,
  or the game window not in the foreground for UNFOCUSED_S, and
- nothing is loading: the game reads under LOADING_READ_MB_S from disk and its memory isn't growing fast.
First trim FIRST_DELAY_S after a launcher appears, then at most every INTERVAL_S while those hold. Never at game
start or server join: those are exactly the loads it must stay out of.

What a trim does: lowers each background app's memory priority to 2 (Windows evicts it first under pressure) and
empties its working set. Games, launchers, the shell, security, audio and system processes are never touched, nor
is the foreground window. Original memory priorities are saved and restored once every launcher and game has exited.

Hook: create one LauncherWarmup and call .tick(procs) from GameBooster._cycle with its process rows, or run it alone:
    python -m pc_optimizer.launcher_warmup --watch [--dry-run]
"""
from __future__ import annotations

import ctypes
import sys
import time

import psutil

LAUNCHERS = {
    'steam.exe', 'epicgameslauncher.exe', 'riotclientservices.exe', 'riotclientux.exe', 'battle.net.exe',
    'eadesktop.exe', 'ea desktop.exe', 'origin.exe', 'ubisoftconnect.exe', 'upc.exe', 'galaxyclient.exe',
    'bsglauncher.exe', 'rockstarservice.exe', 'xboxpcapp.exe', 'amazongames.exe', 'playnite.desktopapp.exe',
}

FIRST_DELAY_S = 20        # let the launcher finish starting before the first trim
INTERVAL_S = 600          # at most one trim every 10 minutes
IDLE_INPUT_S = 90         # no keyboard or mouse input this long = not actively playing
UNFOCUSED_S = 30          # game window in the background this long = not actively playing
LOADING_READ_MB_S = 5.0   # game reading faster than this = loading
LOADING_GROWTH_MB = 64    # game working set grew more than this since the last tick = loading
MIN_TRIM_MB = 64          # skip processes smaller than 64 MB
POST_GAME_EXIT_COOLDOWN_S = 180
SUFFICIENT_FREE_RAM_GB = 8.0
MAX_PROCESSES_PER_SWEEP = 25

SAFE_NAMES = {
    'system', 'system idle process', 'idle', 'registry', 'memory compression', 'csrss.exe', 'smss.exe', 'wininit.exe',
    'services.exe', 'svchost.exe', 'winlogon.exe', 'lsass.exe', 'audiodg.exe', 'dwm.exe', 'explorer.exe', 'msmpeng.exe',
    'mssense.exe', 'nissrv.exe', 'securityhealthservice.exe', 'securityhealthsystray.exe', 'sihost.exe', 'ctfmon.exe',
    'fontdrvhost.exe', 'textinputhost.exe', 'shellexperiencehost.exe', 'startmenuexperiencehost.exe', 'searchhost.exe',
    'runtimebroker.exe', 'conhost.exe', 'dllhost.exe', 'taskmgr.exe', 'consent.exe', 'logonui.exe', 'lockapp.exe',
    'nvcontainer.exe', 'nvdisplay.container.exe', 'discord.exe', 'obs64.exe', 'moonlight.exe', 'sunshine.exe', 'parsecd.exe',
    'antigravity.exe', 'agy.exe', 'claude.exe', 'claude code.exe', 'codex.exe', 'chatgpt.exe', 'chatgpt classic.exe',
    'kimi.exe', 'kimi-desktop.exe', 'kimi-webbridge.exe', 'cursor.exe', 'windsurf.exe', 'onedrive.exe', 'searchindexer.exe',
}
SAFE_PREFIXES = ('steam', 'gameoverlay', 'easyanticheat', 'battleye', 'beservice', 'vgc', 'vgtray', 'faceit', 'riotclient',
                 'epicgames', 'eadesktop', 'galaxyclient', 'upc', 'ubisoft', 'battle.net')


def seconds_since_input():
    """System-wide seconds since the last keyboard or mouse input (GetLastInputInfo)."""
    if sys.platform != 'win32':
        return None

    class LASTINPUTINFO(ctypes.Structure):
        _fields_ = [('cbSize', ctypes.c_uint), ('dwTime', ctypes.c_uint)]
    info = LASTINPUTINFO(ctypes.sizeof(LASTINPUTINFO), 0)
    if not ctypes.windll.user32.GetLastInputInfo(ctypes.byref(info)):
        return None
    return ((ctypes.windll.kernel32.GetTickCount() - info.dwTime) & 0xFFFFFFFF) / 1000.0


def foreground_pid():
    if sys.platform != 'win32':
        return None
    pid = ctypes.c_ulong()
    ctypes.windll.user32.GetWindowThreadProcessId(ctypes.windll.user32.GetForegroundWindow(), ctypes.byref(pid))
    return pid.value


def is_protected(name):
    n = (name or '').lower()
    return n in SAFE_NAMES or n in LAUNCHERS or n.startswith(SAFE_PREFIXES)


def classify(launcher_open, games, idle_input_s, unfocused_s, loading):
    """One of: 'off' (no launcher, no game), 'launcher_idle', 'game_idle', 'loading', 'playing', 'launcher_active'.
    Trims are allowed only in 'launcher_idle' and 'game_idle'."""
    idle = idle_input_s is not None and idle_input_s >= IDLE_INPUT_S
    if not games:
        if not launcher_open:
            return 'off'
        return 'launcher_idle' if idle else 'launcher_active'
    if loading:
        return 'loading'
    # Focus alone is not idleness: the player may be actively using another app.
    # Trimming then forces that app to fault pages straight back in, hitching the game.
    return 'game_idle' if idle else 'playing'


def _pid(p):
    pid = getattr(p, 'pid', None)
    if pid is not None:
        return pid
    info = getattr(p, 'info', None)
    return info.get('pid') if isinstance(info, dict) else None


class LauncherWarmup:
    """Call tick() every few seconds. Returns a dict describing the decision (and the trim, if one ran)."""

    def __init__(self, is_game, low_level=None, dry_run=False, clock=time.monotonic,
                 input_idle=seconds_since_input, fg_pid=foreground_pid, process_iter=None,
                 available_gb=None):
        if low_level is None:
            from . import low_level as _ll
            low_level = _ll
        self.is_game = is_game
        self.ll = low_level
        self.dry_run = dry_run
        self.clock = clock
        self.input_idle = input_idle
        self.fg_pid = fg_pid
        self.process_iter = process_iter
        self.available_gb = available_gb or (lambda: psutil.virtual_memory().available / (1024**3))
        self.launcher_since = None
        self.last_trim = None
        self.last_game_exit_at = None
        self._had_games = False
        self.unfocused_since = None
        self.game_io = {}          # pid -> (time, read_bytes, rss)
        self.lowered = {}          # pid -> (create_time, original memory priority)
        self.state = 'off'
        self.protected_pids = set()

    def _scan(self):
        launchers, games, others = [], [], []
        iterator = self.process_iter or psutil.process_iter
        processes = list(iterator(['pid', 'name', 'exe', 'create_time', 'ppid']))
        from . import interactive_apps, store
        rows = [(_pid(p), p.info.get('name') or '', p.info.get('exe') or '', p.info.get('ppid'))
                for p in processes if _pid(p) is not None]
        self.protected_pids = interactive_apps.selected_pids(rows, store.load_settings())
        for p in processes:
            try:
                name = (p.info['name'] or '').lower()
                if name in LAUNCHERS:
                    launchers.append(p)
                elif self.is_game(name, p.info.get('exe') or ''):
                    games.append(p)
                else:
                    others.append(p)
            except (psutil.Error, TypeError):
                continue
        return launchers, games, others

    def _loading(self, games, now):
        loading = False
        live = set()
        for g in games:
            pid = _pid(g)
            if pid is None:
                continue
            try:
                io, rss = g.io_counters().read_bytes, g.memory_info().rss
            except (psutil.Error, AttributeError, OSError):
                continue
            live.add(pid)
            prev = self.game_io.get(pid)
            self.game_io[pid] = (now, io, rss)
            if not prev:
                loading = True   # just appeared: treat as loading until there are two readings
                continue
            dt = max(1e-3, now - prev[0])
            if (io - prev[1]) / dt / 2**20 >= LOADING_READ_MB_S or (rss - prev[2]) / 2**20 >= LOADING_GROWTH_MB:
                loading = True
        for pid in list(self.game_io):
            if pid not in live:
                self.game_io.pop(pid)
        return loading

    def tick(self):
        now = self.clock()
        launchers, games, others = self._scan()
        if self._had_games and not games:
            self.last_game_exit_at = now
        self._had_games = bool(games)
        fg = self.fg_pid()
        game_pids = {_pid(g) for g in games if _pid(g) is not None}
        if games and fg not in game_pids:
            if self.unfocused_since is None:
                self.unfocused_since = now
        else:
            self.unfocused_since = None
        unfocused_s = now - self.unfocused_since if self.unfocused_since is not None else 0
        loading = self._loading(games, now) if games else False
        idle_s = self.input_idle()
        self.state = classify(bool(launchers), games, idle_s, unfocused_s, loading)
        # Settle delay counts from when a launcher or a game first appeared.
        if not (launchers or games):
            self.launcher_since = None
        elif self.launcher_since is None:
            self.launcher_since = now
        decision = {'state': self.state, 'launchers': sorted({p.info['name'] for p in launchers}),
                    'games': sorted({p.info['name'] for p in games}), 'input_idle_s': round(idle_s, 1) if idle_s is not None else None,
                    'unfocused_s': round(unfocused_s, 1), 'loading': loading, 'action': 'none'}
        if self.state == 'off':
            if self.lowered:
                decision['action'] = 'restored'
                decision['restored'] = self.restore()
            self.last_trim = None
            return decision
        if self.state not in ('launcher_idle', 'game_idle'):
            decision['action'] = 'backed_off'
            return decision
        if self.last_game_exit_at is not None and (now - self.last_game_exit_at) < POST_GAME_EXIT_COOLDOWN_S:
            decision['action'] = 'waiting_after_game_exit'
            decision['next_trim_in_s'] = round(POST_GAME_EXIT_COOLDOWN_S - (now - self.last_game_exit_at))
            return decision
        free_gb = float(self.available_gb())
        decision['available_ram_gb'] = round(free_gb, 2)
        if free_gb >= SUFFICIENT_FREE_RAM_GB:
            decision['action'] = 'skipped_sufficient_free_ram'
            return decision
        if now - self.launcher_since < FIRST_DELAY_S:
            decision['action'] = 'waiting_for_launcher_to_settle'
            return decision
        if self.last_trim is not None and now - self.last_trim < INTERVAL_S:
            decision['action'] = 'waiting_for_interval'
            decision['next_trim_in_s'] = round(INTERVAL_S - (now - self.last_trim))
            return decision
        self.last_trim = now
        decision['action'] = 'trimmed' if not self.dry_run else 'would_trim'
        decision.update(self.trim(others, fg))
        return decision

    def trim(self, candidates, fg):
        count, freed = 0, 0
        eligible = []
        min_bytes = MIN_TRIM_MB * 2**20
        for p in candidates:
            try:
                pid = _pid(p)
                name = p.info['name']
                if pid in (None, 0, 4, fg) or pid in self.protected_pids or is_protected(name):
                    continue
                rss = p.memory_info().rss
                if rss < min_bytes:
                    continue
                eligible.append((rss, pid, p))
            except (psutil.Error, AttributeError, OSError):
                continue
        eligible.sort(key=lambda item: item[0], reverse=True)
        for rss, pid, p in eligible[:MAX_PROCESSES_PER_SWEEP]:
            try:
                if self.dry_run:
                    count += 1
                    freed += rss
                    continue
                # Only lower (and later restore) priorities above 2. A process already at 2 or below was set by
                # Windows, the app itself, or GameBooster's in-game demotion, which restores its own.
                current = self.ll.get_memory_priority(pid)
                if isinstance(current, int) and current > 2:
                    self.lowered.setdefault(pid, (p.info.get('create_time'), current))
                    self.ll.set_memory_priority(pid, 2)
                if self.ll.empty_working_set(pid):
                    count += 1
                    freed += max(0, rss - p.memory_info().rss)
            except (psutil.Error, AttributeError, OSError):
                continue
        return {'processes_trimmed': count, 'working_set_mb': round(freed / 2**20)}

    def restore(self):
        restored = 0
        for pid, (created, original) in list(self.lowered.items()):
            try:
                if psutil.Process(pid).create_time() == created and isinstance(original, int) and original > 0:
                    self.ll.set_memory_priority(pid, original)
                    restored += 1
            except (psutil.Error, OSError):
                pass
            self.lowered.pop(pid)
        return restored


def main(argv=None):
    import argparse
    import json
    from .game_booster import is_game_process
    ap = argparse.ArgumentParser(description='Launcher-time memory warm-up')
    ap.add_argument('--watch', action='store_true', help='keep running and print each decision')
    ap.add_argument('--dry-run', action='store_true', help='decide and report, but change nothing')
    ap.add_argument('--seconds', type=float, default=0, help='stop after this long when watching')
    args = ap.parse_args(argv)
    w = LauncherWarmup(lambda n, e: is_game_process(n, e), dry_run=args.dry_run)
    start = time.monotonic()
    while True:
        print(json.dumps(w.tick()), flush=True)
        if not args.watch or (args.seconds and time.monotonic() - start >= args.seconds):
            break
        time.sleep(5)
    return 0


if __name__ == '__main__':
    sys.exit(main())
