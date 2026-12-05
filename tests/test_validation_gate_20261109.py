from types import SimpleNamespace
from unittest.mock import patch
from pc_optimizer import gmod_watch

def test_maintenance_waits_for_other_game():
    with patch.object(gmod_watch.psutil,'process_iter',return_value=[SimpleNamespace(info={'name':'project-reclaimer-client-v0.10.1.exe','exe':''})]):
        assert gmod_watch.possible_game_running()

def test_validation_start_survives_log_tail_rotation():
    request={'state':'requested','updated_utc':'2026-11-09T07:00:00-08:00'}
    started=gmod_watch.validation_progress(request,'[2026-11-09 07:00:01] Start validating appID 4000 on BuildID 26229091')
    assert started['started_local']=='2026-11-09 07:00:01'
    result=gmod_watch.validation_progress(started,'[2026-11-09 07:01:00] AppID 4000 scheduler finished : removed from schedule (result No Error, state 0xc)')
    assert result['state']=='completed'

def test_unrelated_steam_completion_is_not_validation():
    request={'state':'requested','updated_utc':'2026-11-09T07:00:00-08:00'}
    result=gmod_watch.validation_progress(request,'[2026-11-09 07:01:00] AppID 4000 scheduler finished : removed from schedule (result No Error, state 0xc)')
    assert result['state']=='requested'
