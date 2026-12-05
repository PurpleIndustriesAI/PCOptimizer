from pathlib import Path
from types import SimpleNamespace
import time
from unittest.mock import Mock

import pytest

from pc_optimizer import capture_sessions as cs

OLD = 'PCOptimizer-fdee419b1235'
LIVE = 'PCOptimizer-617f63df4968'


def setup(tmp_path, monkeypatch, live=()):
    monkeypatch.setattr(cs, '_privileged', lambda: True)
    (tmp_path/(OLD+'.log')).write_text('')
    (tmp_path/(LIVE+'.log')).write_text('')
    monkeypatch.setattr(cs, '_live_sessions', lambda *_: set(live))
    return time.time()+120


def test_only_verified_orphan_is_removed_and_read_back(tmp_path, monkeypatch):
    now=setup(tmp_path,monkeypatch,live=[LIVE])
    active=Mock(side_effect=[{OLD,LIVE},{LIVE}])
    run=Mock(return_value=SimpleNamespace(returncode=0))
    monkeypatch.setattr(cs,'_active_sessions',active)
    monkeypatch.setattr(cs,'_run',run)
    result=cs.cleanup_abandoned('PresentMon.exe',tmp_path,now)
    assert result['status']=='cleaned'
    assert result['actions']==[{'session':OLD,'exit_code':0,'removal_verified':True}]
    run.assert_called_once_with(['PresentMon.exe','--session_name',OLD,'--terminate_existing_session'])


def test_live_owner_is_never_stopped(tmp_path,monkeypatch):
    now=setup(tmp_path,monkeypatch,live=[OLD,LIVE])
    monkeypatch.setattr(cs,'_active_sessions',lambda:{OLD,LIVE})
    run=Mock();monkeypatch.setattr(cs,'_run',run)
    assert cs.cleanup_abandoned('PresentMon.exe',tmp_path,now)['actions']==[]
    run.assert_not_called()


def test_missing_ownership_or_new_log_is_not_eligible(tmp_path,monkeypatch):
    now=setup(tmp_path,monkeypatch)
    other='PCOptimizer-111111111111'
    monkeypatch.setattr(cs,'_active_sessions',lambda:{OLD,other})
    run=Mock();monkeypatch.setattr(cs,'_run',run)
    result=cs.cleanup_abandoned('PresentMon.exe',tmp_path,time.time())
    assert result['actions']==[]
    run.assert_not_called()


def test_unreadable_owner_prevents_cleanup(tmp_path,monkeypatch):
    now=setup(tmp_path,monkeypatch)
    monkeypatch.setattr(cs,'_active_sessions',lambda:{OLD})
    monkeypatch.setattr(cs,'_live_sessions',Mock(side_effect=OSError('unreadable')))
    run=Mock();monkeypatch.setattr(cs,'_run',run)
    assert cs.cleanup_abandoned('PresentMon.exe',tmp_path,now)['status']=='unavailable'
    run.assert_not_called()


def test_owner_is_rechecked_before_mutation(tmp_path,monkeypatch):
    now=setup(tmp_path,monkeypatch)
    monkeypatch.setattr(cs,'_active_sessions',lambda:{OLD})
    monkeypatch.setattr(cs,'_live_sessions',Mock(side_effect=[set(),{OLD}]))
    run=Mock();monkeypatch.setattr(cs,'_run',run)
    assert cs.cleanup_abandoned('PresentMon.exe',tmp_path,now)['actions']==[]
    run.assert_not_called()


def test_failed_removal_is_not_success(tmp_path,monkeypatch):
    now=setup(tmp_path,monkeypatch)
    monkeypatch.setattr(cs,'_active_sessions',lambda:{OLD})
    monkeypatch.setattr(cs,'_run',Mock(return_value=SimpleNamespace(returncode=0)))
    result=cs.cleanup_abandoned('PresentMon.exe',tmp_path,now)
    assert result['status']=='incomplete'
    assert result['actions'][0]['removal_verified'] is False


def test_normal_user_never_requests_elevation(tmp_path,monkeypatch):
    monkeypatch.setattr(cs,'_privileged',lambda:False)
    active=Mock();monkeypatch.setattr(cs,'_active_sessions',active)
    assert cs.cleanup_abandoned('PresentMon.exe',tmp_path)['status']=='not_elevated'
    active.assert_not_called()


def test_inventory_limits_names_to_exact_app_namespace(monkeypatch):
    result=SimpleNamespace(returncode=0,stdout=f'{OLD} Trace Running\npm2_igs Trace Running\nPCOptimizer-diagnostic-abc Trace Running\nPCOptimizer-user Trace Running\n')
    monkeypatch.setattr(cs,'_run',Mock(return_value=result))
    assert cs._active_sessions()=={OLD}
