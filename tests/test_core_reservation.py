from pc_optimizer.core_reservation import FirstCoreReservation


class Process:
    def __init__(self, pid):
        self.pid, self.created, self.affinity = pid, 1, [0, 1, 2, 3]
    def create_time(self): return self.created
    def is_running(self): return True
    def cpu_affinity(self, value=None):
        if value is not None: self.affinity = list(value)
        return self.affinity


def policy(tmp_path):
    p = Process(99999)
    rows = [{'logical': n, 'group': 0, 'core': n // 2} for n in range(4)]
    rule = FirstCoreReservation(tmp_path / 'originals.json', process=lambda pid: p, topology=lambda: rows)
    return rule, p, [(p.pid, 'background.exe', 'background.exe', False, 1)]


def test_policy_restores_exact_previous_mask(tmp_path):
    rule, p, candidates = policy(tmp_path)
    p.affinity = [1, 2, 3]
    rule.reconcile(candidates, True, lambda *a: False)
    assert p.affinity == [2, 3]
    rule.reconcile([], False, lambda *a: False)
    assert p.affinity == [1, 2, 3]


def test_does_not_widen_an_existing_restriction(tmp_path):
    rule, p, candidates = policy(tmp_path)
    p.affinity = [0, 1]
    result = rule.reconcile(candidates, True, lambda *a: False)
    assert p.affinity == [0, 1]
    assert result['processes'][0]['status'] == 'existing_affinity_conflicts'


def test_respects_external_changes_and_pid_reuse(tmp_path):
    rule, p, candidates = policy(tmp_path)
    rule.reconcile(candidates, True, lambda *a: False)
    p.affinity = [3]
    rule.reconcile([], False, lambda *a: False)
    assert p.affinity == [3]
    p.created = 2
    rule.last_at = 0
    rule.reconcile([], False, lambda *a: False)
    assert p.affinity == [3]
    assert not rule.saved


def test_games_and_exempt_processes_are_preserved(tmp_path):
    rule, p, candidates = policy(tmp_path)
    rule.reconcile(candidates, True, lambda *a: True)
    assert p.affinity == [0, 1, 2, 3]
    rule.last_at = 0
    rule.reconcile([(p.pid, 'game', 'game', True, 1)], True, lambda *a: False)
    assert p.affinity == [0, 1, 2, 3]
