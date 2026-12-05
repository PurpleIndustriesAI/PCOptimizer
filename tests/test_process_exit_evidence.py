import subprocess
import sys
import pytest
from pc_optimizer.game_state import ProcessExitObserver
from pc_optimizer.game_health import HangRecorder


@pytest.mark.skipif(sys.platform != 'win32', reason='Windows process handle evidence')
@pytest.mark.parametrize('code', [0, 7, 259])
def test_observer_retains_real_exit_code(code):
    child = subprocess.Popen([sys.executable, '-c', f'import time; time.sleep(0.3); raise SystemExit({code})'],
                             creationflags=subprocess.CREATE_NO_WINDOW)
    observer = ProcessExitObserver(child.pid)
    assert observer.read() is None
    child.wait(timeout=8)
    assert observer.read() == code
    assert observer.handle is None


def test_nonzero_exit_alone_is_not_labeled_a_crash(tmp_path, monkeypatch):
    from pc_optimizer import game_health
    monkeypatch.setattr(game_health, 'capture_observation', lambda *a: None)
    monkeypatch.setattr(game_health, 'journal_attribution', lambda *a: None)
    recorder = HangRecorder(tmp_path)
    assert recorder.observe({'game_pid': 42, 'process_status': 'exited', 'exit_code': 15}) == 'process_exit'
    assert 'does not establish a crash' in recorder.status
