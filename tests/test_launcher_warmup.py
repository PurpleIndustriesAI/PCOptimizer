"""launcher_warmup: when it trims, when it backs off, and that it restores. All processes and timers are fakes."""
from types import SimpleNamespace

from pc_optimizer import launcher_warmup as lw


class FakeProc:
    def __init__(self, pid, name, rss_mb=200, read_mb=0):
        self.pid = pid
        self.info = {'pid': pid, 'name': name, 'exe': f'C:/x/{name}', 'create_time': 1000.0 + pid}
        self.rss = rss_mb * 2**20
        self.read = read_mb * 2**20

    def memory_info(self):
        return SimpleNamespace(rss=self.rss)

    def io_counters(self):
        return SimpleNamespace(read_bytes=self.read)


class FakeLowLevel:
    def __init__(self):
        self.priority = {}
        self.emptied = []

    def get_memory_priority(self, pid):
        return self.priority.get(pid, 5)

    def set_memory_priority(self, pid, value):
        self.priority[pid] = value
        return True

    def empty_working_set(self, pid):
        self.emptied.append(pid)
        return True


def make(procs, idle=200.0, fg=None, avail_gb=3.0):
    clock = {'t': 0.0}
    state = {'procs': procs, 'idle': idle, 'fg': fg, 'avail_gb': avail_gb}
    ll = FakeLowLevel()
    w = lw.LauncherWarmup(lambda n, e: n == 'gmod.exe', low_level=ll, clock=lambda: clock['t'],
                          input_idle=lambda: state['idle'], fg_pid=lambda: state['fg'],
                          process_iter=lambda attrs: list(state['procs']),
                          available_gb=lambda: state['avail_gb'])
    return w, ll, clock, state


def test_classify_states():
    assert lw.classify(False, [], None, 0, False) == 'off'
    assert lw.classify(True, [], 5, 0, False) == 'launcher_active'
    assert lw.classify(True, [], 120, 0, False) == 'launcher_idle'
    assert lw.classify(True, ['g'], 5, 0, True) == 'loading'
    assert lw.classify(True, ['g'], 5, 0, False) == 'playing'
    assert lw.classify(True, ['g'], 120, 0, False) == 'game_idle'
    assert lw.classify(False, ['g'], 5, 45, False) == 'playing'   # active in another app: not idle
    assert lw.classify(False, ['g'], 120, 45, False) == 'game_idle'


def test_launcher_alone_trims_after_settle_then_waits_interval():
    steam, app = FakeProc(10, 'steam.exe'), FakeProc(20, 'spotify.exe')
    w, ll, clock, _ = make([steam, app], idle=200.0, avail_gb=3.0)
    assert w.tick()['action'] == 'waiting_for_launcher_to_settle'
    clock['t'] = lw.FIRST_DELAY_S + 1
    d = w.tick()
    assert d['state'] == 'launcher_idle' and d['action'] == 'trimmed'
    assert ll.emptied == [20] and ll.priority[20] == 2     # launcher itself untouched
    clock['t'] += 60
    assert w.tick()['action'] == 'waiting_for_interval'


def test_backs_off_during_play_and_loading():
    steam, game, app = FakeProc(10, 'steam.exe'), FakeProc(30, 'gmod.exe'), FakeProc(20, 'spotify.exe')
    w, ll, clock, state = make([steam, game, app], idle=2, fg=30)
    w.tick()                                    # first sight of the game counts as loading
    clock['t'] = 100
    assert w.tick()['state'] == 'playing'
    game.read += 400 * 2**20                    # 400 MB read in 10 s: loading a map
    clock['t'] = 110
    d = w.tick()
    assert d['state'] == 'loading' and d['action'] == 'backed_off'
    assert ll.emptied == []


def test_game_menu_idle_trims_but_never_the_game():
    steam, game, app = FakeProc(10, 'steam.exe'), FakeProc(30, 'gmod.exe'), FakeProc(20, 'spotify.exe')
    w, ll, clock, state = make([steam, game, app], idle=300, fg=30, avail_gb=3.0)
    w.tick()
    clock['t'] = 100
    d = w.tick()
    assert d['state'] == 'game_idle' and d['action'] == 'trimmed'
    assert 30 not in ll.emptied and 10 not in ll.emptied and 20 in ll.emptied


def test_restores_when_launcher_and_games_exit(monkeypatch):
    steam, app = FakeProc(10, 'steam.exe'), FakeProc(20, 'spotify.exe')
    w, ll, clock, state = make([steam, app], idle=200.0, avail_gb=3.0)
    ll.priority[20] = 5
    w.tick(); clock['t'] = 30; w.tick()
    assert ll.priority[20] == 2
    state['procs'] = [app]
    monkeypatch.setattr(lw.psutil, 'Process', lambda pid: SimpleNamespace(create_time=lambda: 1000.0 + pid))
    d = w.tick()
    assert d['action'] == 'restored' and ll.priority[20] == 5


def test_already_lowered_priorities_are_not_claimed(monkeypatch):
    steam, app = FakeProc(10, 'steam.exe'), FakeProc(20, 'spotify.exe')
    w, ll, clock, state = make([steam, app], idle=200.0, avail_gb=3.0)
    ll.priority[20] = 2                      # GameBooster's in-game demotion got there first
    w.tick(); clock['t'] = 30; w.tick()
    assert 20 in ll.emptied and 20 not in w.lowered
    state['procs'] = [app]
    monkeypatch.setattr(lw.psutil, 'Process', lambda pid: SimpleNamespace(create_time=lambda: 1000.0 + pid))
    w.tick()
    assert ll.priority[20] == 2              # left for GameBooster to restore, not "restored" to 2 by us


def test_dry_run_changes_nothing():
    steam, app = FakeProc(10, 'steam.exe'), FakeProc(20, 'spotify.exe')
    w, ll, clock, _ = make([steam, app], idle=200.0, avail_gb=3.0)
    w.dry_run = True
    w.tick(); clock['t'] = 30
    d = w.tick()
    assert d['action'] == 'would_trim' and d['processes_trimmed'] == 1 and ll.emptied == []


def test_protected_and_foreground_are_skipped():
    procs = [FakeProc(10, 'steam.exe'), FakeProc(11, 'explorer.exe'), FakeProc(12, 'MsMpEng.exe'),
             FakeProc(13, 'steamwebhelper.exe'), FakeProc(14, 'brave.exe'), FakeProc(15, 'tiny.exe', rss_mb=5)]
    w, ll, clock, state = make(procs, idle=200.0, fg=14, avail_gb=3.0)
    w.tick(); clock['t'] = 30; w.tick()
    assert ll.emptied == []   # explorer, Defender, steamwebhelper protected; brave is foreground; tiny is too small


def test_active_user_at_launcher_never_trims():
    steam, app = FakeProc(10, 'steam.exe'), FakeProc(20, 'spotify.exe')
    w, ll, clock, _ = make([steam, app], idle=0.0, avail_gb=3.0)
    w.tick(); clock['t'] = 30
    d = w.tick()
    assert d['state'] == 'launcher_active' and d['action'] == 'backed_off'
    assert ll.emptied == []


def test_sufficient_free_ram_skips_trim():
    steam, app = FakeProc(10, 'steam.exe'), FakeProc(20, 'spotify.exe')
    w, ll, clock, _ = make([steam, app], idle=200.0, avail_gb=13.4)
    w.tick(); clock['t'] = 30
    d = w.tick()
    assert d['state'] == 'launcher_idle' and d['action'] == 'skipped_sufficient_free_ram'
    assert ll.emptied == []


def test_post_game_exit_cooldown_prevents_trim_storm():
    steam, game, app = FakeProc(10, 'steam.exe'), FakeProc(30, 'gmod.exe'), FakeProc(20, 'spotify.exe')
    w, ll, clock, state = make([steam, game, app], idle=200.0, fg=30, avail_gb=3.0)
    w.tick()
    clock['t'] = 25
    state['procs'] = [steam, app]  # game exited
    d = w.tick()
    assert d['action'] == 'waiting_after_game_exit'
    clock['t'] = 25 + lw.POST_GAME_EXIT_COOLDOWN_S + 1
    d2 = w.tick()
    assert d2['action'] == 'trimmed' and 20 in ll.emptied


def test_agents_in_safe_names_are_never_trimmed():
    procs = [
        FakeProc(10, 'steam.exe'),
        FakeProc(20, 'claude.exe'),
        FakeProc(21, 'Antigravity.exe'),
        FakeProc(22, 'codex.exe'),
        FakeProc(23, 'ChatGPT.exe'),
        FakeProc(24, 'OneDrive.exe'),
    ]
    w, ll, clock, _ = make(procs, idle=200.0, avail_gb=3.0)
    w.tick(); clock['t'] = 30
    d = w.tick()
    assert d['processes_trimmed'] == 0 and ll.emptied == []
