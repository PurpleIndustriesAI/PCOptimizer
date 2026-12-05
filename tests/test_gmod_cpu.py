import json
import os
import sys
from pathlib import Path
import psutil
import pytest
from pc_optimizer import gmod_cpu as m
from pc_optimizer.gmod_cpu_ui import status_text

EXE = r'C:\ExampleGames\GarrysMod\bin\win64\gmod.exe'


class Api:
    def __init__(self, qos=(0, 0)):
        self.value = list(qos)
        self.created = 123.0
        self.writes = 0
        self.fail = False
        self.mismatch = False

    def qos(self, pid, created, desired=None):
        if created != self.created:
            raise ProcessLookupError('reused')
        if self.fail:
            raise OSError('denied')
        if desired is not None:
            self.writes += 1
            if not self.mismatch:
                self.value = list(desired)
        return list(self.value)


@pytest.mark.parametrize('args,expected', [(['-steam'], True), (['--type=renderer'], False),
    (['--type', 'gpu-process'], False), (['-type=utility'], False)])
def test_only_main_client(args, expected):
    assert m.is_client(EXE, args) is expected


def test_unrelated_executable_not_targeted():
    assert not m.is_client(r'C:\unrelated\gmod.exe', [])
    assert not m.is_client(r'C:\GarrysMod\helper.exe', [])


def test_apply_preserves_other_flags_and_original_before_write(tmp_path):
    api = Api((4, 4))
    pref = m.Preference(api, tmp_path)
    original = api.qos
    def checked(pid, created, desired=None):
        if desired is not None:
            assert json.loads(pref.path.read_text())['qos'] == [4, 4]
        return original(pid, created, desired)
    api.qos = checked
    assert pref.apply(12, 123.0) == [5, 4]
    pref.apply(12, 123.0)
    assert api.writes == 1
    assert pref.restore() == 'restored'
    assert api.value == [4, 4]
    assert not pref.path.exists()


def test_restart_preserves_true_original_and_rechecks_drift(tmp_path):
    api = Api((1, 1))
    m.Preference(api, tmp_path).apply(12, 123.0)
    api.value = [1, 1]
    next_run = m.Preference(api, tmp_path)
    next_run.apply(12, 123.0)
    assert api.value == [1, 0]
    next_run.restore()
    assert api.value == [1, 1]


def test_restore_does_not_overwrite_other_flags_changed_later(tmp_path):
    api = Api()
    pref = m.Preference(api, tmp_path)
    pref.apply(12, 123.0)
    api.value = [5, 4]
    pref.restore()
    assert api.value == [4, 4]


def test_recycled_pid_is_never_written_on_restore(tmp_path):
    api = Api()
    pref = m.Preference(api, tmp_path)
    pref.apply(12, 123.0)
    api.created = 124.0
    pref.restore()
    assert api.writes == 1
    assert not pref.path.exists()


@pytest.mark.parametrize('failure', ['fail', 'mismatch'])
def test_failed_restore_keeps_evidence(tmp_path, failure):
    api = Api()
    pref = m.Preference(api, tmp_path)
    pref.apply(12, 123.0)
    setattr(api, failure, True)
    with pytest.raises(OSError):
        pref.restore()
    assert pref.path.exists()


def test_readback_failure_not_reported_as_success(tmp_path):
    api = Api(); api.mismatch = True
    with pytest.raises(OSError):
        m.Preference(api, tmp_path).apply(12, 123.0)
    assert (tmp_path / 'restore.json').exists()


def test_corrupt_journal_is_preserved_and_blocks_new_change(tmp_path):
    path = tmp_path / 'restore.json'; path.write_text('{bad')
    api = Api()
    with pytest.raises(ValueError):
        m.Preference(api, tmp_path).apply(12, 123.0)
    assert api.writes == 0 and path.read_text() == '{bad'


def test_thread_cpu_is_one_core_and_requires_common_thread():
    assert m.thread_load({1: 4.0}, {1: 8.5, 2: 99}, 5) == 90
    assert m.thread_load({1: 4.0}, {2: 9.0}, 5) is None
    assert m.thread_load({}, {1: 5.0}, 5) is None
    assert m.thread_load({1: 5.0}, {1: 4.0}, 5) is None


def test_diagnosis_is_cautious_and_requires_sustained_load():
    assert 'possible' in m.diagnosis(94, 3, 100)
    assert 'No sustained' in m.diagnosis(94, 1, 100)
    assert 'performance limit' in m.diagnosis(40, 0, 80)
    assert 'Collecting' in m.diagnosis(None, 0, None)


def test_stale_ui_never_claims_active():
    text, value = status_text(dict(epoch=0, status='verified'), now=25)
    assert 'stale' in text and value == 0


def test_unknown_measurements_stay_unknown():
    text, value = status_text(dict(epoch=1, status='verified', detail='Testing'), now=2)
    assert 'AC boost: unavailable' in text
    assert 'limit: unavailable' in text and value == 0


def test_disabled_tick_restores_without_targeting_processes(tmp_path, monkeypatch):
    api = Api(); pref = m.Preference(api, tmp_path); pref.apply(12, 123.0)
    monkeypatch.setattr(m.store, 'load_settings', lambda: {'gmod_single_core': False})
    monkeypatch.setattr(m.psutil, 'process_iter', lambda *args: [])
    row = m.GmodCpuWatch(tmp_path).tick(pref, None)
    assert row['status'] == 'disabled' and api.value == [0, 0]


def test_history_is_bounded_and_deduplicates_steady_state(tmp_path):
    watch = m.GmodCpuWatch(tmp_path)
    for i in range(60):
        watch.publish(dict(epoch=i, status='verified', sustained_samples=3 if i % 2 else 0))
    events = json.loads((tmp_path / 'events.json').read_text())
    assert len(events) == 40 and events[0]['epoch'] == 20
    watch.publish(dict(epoch=61, status='verified', sustained_samples=5))
    assert json.loads((tmp_path / 'events.json').read_text()) == events


def test_checkbox_updates_shared_dashboard_settings(monkeypatch):
    from pc_optimizer.gmod_cpu_ui import GmodCpuStatus
    from types import SimpleNamespace
    shared = {'other_setting': 42}
    panel = SimpleNamespace(enabled=SimpleNamespace(get=lambda: False),
                            winfo_toplevel=lambda: SimpleNamespace(settings=shared))
    monkeypatch.setattr(m.store, 'load_settings', lambda: {'other_setting': 42})
    monkeypatch.setattr(m.store, 'save_settings', lambda settings: settings == {'other_setting': 42, 'gmod_single_core': False})
    GmodCpuStatus.toggle(panel)
    assert shared == {'other_setting': 42, 'gmod_single_core': False}


@pytest.mark.skipif(sys.platform != 'win32', reason='Windows API')
def test_real_windows_qos_roundtrip_only_own_test_process(tmp_path):
    p = psutil.Process(os.getpid())
    api = m.ProcessApi()
    original = api.qos(p.pid, p.create_time())
    pref = m.Preference(api, tmp_path)
    try:
        actual = pref.apply(p.pid, p.create_time())
        assert actual[0] & 1 and not actual[1] & 1
        with pytest.raises(ProcessLookupError):
            api.qos(p.pid, p.create_time() - 10, [1, 0])
    finally:
        pref.restore()
    assert api.qos(p.pid, p.create_time()) == original
