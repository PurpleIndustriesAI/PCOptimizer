import pytest
from pc_optimizer.electron_affinity import ElectronAffinityPolicy, first_core_logicals


class Process:
    pid = 12
    def __init__(self, cpus, created=1):
        self.cpus, self.created = list(cpus), created
    def create_time(self): return self.created
    def is_running(self): return True
    def cpu_affinity(self, cpus=None):
        if cpus is not None: self.cpus = list(cpus)
        return self.cpus


def test_topology_finds_sibling_even_when_not_adjacent():
    rows = [{'group': 0, 'core': c, 'logical': i} for i, c in enumerate([0, 1, 0, 1])]
    assert first_core_logicals(rows) == [0, 2]
    with pytest.raises(ValueError):
        first_core_logicals([{'group': 1, 'logical': 0, 'core': 0}])


def test_affinity_preserves_other_restrictions_and_restores():
    p, policy = Process([0, 1, 4, 5]), ElectronAffinityPolicy()
    assert policy.apply(p, [0, 1], True)['allowed'] == [4, 5]
    assert policy.apply(p, [0, 1], False)['allowed'] == [0, 1, 4, 5]


def test_disable_preserves_external_affinity_edit():
    p, policy = Process(range(6)), ElectronAffinityPolicy()
    policy.apply(p, [0, 1], True)
    p.cpus = [4]
    assert policy.apply(p, [0, 1], False)['allowed'] == [4]


def test_pid_reuse_does_not_restore_prior_process():
    p, policy = Process(range(6)), ElectronAffinityPolicy()
    policy.apply(p, [0, 1], True)
    p.created, p.cpus = 2, [5]
    assert policy.apply(p, [0, 1], False)['allowed'] == [5]


def test_existing_only_first_core_does_not_broaden_or_set_empty():
    p = Process([0, 1])
    assert ElectronAffinityPolicy().apply(p, [0, 1], True)['status'] == 'conflicting_existing_affinity'
    assert p.cpus == [0, 1]


def test_reapplies_when_process_affinity_resets():
    p, policy = Process(range(6)), ElectronAffinityPolicy()
    policy.apply(p, [0, 1], True)
    p.cpus = list(range(6))
    assert policy.apply(p, [0, 1], True)['allowed'] == [2, 3, 4, 5]
