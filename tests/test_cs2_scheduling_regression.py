from pc_optimizer import game_booster, perf_overlay
from types import SimpleNamespace
from unittest.mock import MagicMock
import pytest

# Retain the implementation before the suite fixture disables live controller work.
# This test supplies a fake controller and mocks every system interaction below.
REAL_CYCLE = game_booster.GameBooster._cycle

ROWS=[(10,'cs2.exe',r'D:\Games\cs2.exe',True,4000),
      (20,'ChatGPT.exe',r'C:\Apps\ChatGPT.exe',False,1000)]

def test_responsive_apps_do_not_cancel_game_first_policy():
    desired=game_booster.build_desired_priorities(ROWS,{20},True,set(),set(),{20})
    assert desired[10][1:]==('AboveNormal',5)
    assert desired[20][1:]==('Normal',5)

def test_app_responsiveness_restores_without_game_and_honors_opt_out():
    for rows,game_first in [(ROWS[1:],True),(ROWS,False)]:
        result=game_booster.build_desired_priorities(rows,{20},game_first,set(),set(),{20})
        assert result[20][1:]==('AboveNormal',5)

def test_memory_read_counter_does_not_claim_proven_pagefile_storm(monkeypatch):
    monkeypatch.setattr(perf_overlay,'_read_gmod_cpu_status',lambda:{})
    causes=perf_overlay.diagnose_why({'ram_free_mb':591,'system_context':{'hard_fault_reads_s':544}},[])
    assert any('544 reads/s' in x for x in causes)
    assert any('591 MB available' in x for x in causes)
    assert not any('storm' in x or 'hard faults/s' in x for x in causes)

def test_zero_available_memory_is_not_replaced_by_old_context(monkeypatch):
    monkeypatch.setattr(perf_overlay,'_read_gmod_cpu_status',lambda:{})
    causes=perf_overlay.diagnose_why({'ram_free_mb':0,'system_context':{'ram_available_mb':4000}},[])
    assert any('0 MB available' in x for x in causes)

@pytest.mark.parametrize('previous',[[],[{'pid':10}]])
@pytest.mark.parametrize('priority_rejected',[False,True])
def test_running_game_never_triggers_automatic_working_set_eviction(monkeypatch,previous,priority_rejected):
    booster=MagicMock()
    booster.settings={'aggressive_paging':True,'launcher_pre_flush':True}
    booster.enabled=booster.aggressive_paging=booster.launcher_pre_flush=True
    booster.active_games=previous
    booster._demoted_pids={}
    booster._last_relief_time=0
    booster.sustain_background_fps=False
    booster.target_free_ram_gb=6.5
    booster._last_background_status='active'
    game={'pid':10,'name':'cs2.exe','exe':r'D:\Games\cs2.exe','ws_mb':4000}
    booster._deduplicate_single_instance_games.return_value=([game],set())
    booster.background_performance.reconcile.return_value={'status':'active'}
    monkeypatch.setattr(game_booster.psutil,'process_iter',lambda attrs:[])
    monkeypatch.setattr(game_booster.psutil,'virtual_memory',lambda:SimpleNamespace(available=215*2**20))
    monkeypatch.setattr(game_booster,'get_foreground_process_name',lambda:'cs2.exe')
    monkeypatch.setattr(game_booster,'ensure_hung_app_timeout',lambda timeout:None)
    monkeypatch.setattr(game_booster,'build_desired_priorities',lambda *a:({10:('cs2.exe','AboveNormal',5)} if priority_rejected else {}))
    if priority_rejected:
        monkeypatch.setattr(game_booster.psutil,'Process',lambda pid:SimpleNamespace(create_time=lambda:100))
        monkeypatch.setattr(game_booster.low_level,'get_cpu_priority',lambda pid:'Normal')
        monkeypatch.setattr(game_booster.low_level,'get_memory_priority',lambda pid:5)
        monkeypatch.setattr(game_booster.low_level,'set_cpu_priority',lambda *a:False)
    from pc_optimizer import perf_journal
    monkeypatch.setattr(perf_journal,'latest_sample',lambda:{})
    REAL_CYCLE(booster)
    booster.flush_non_game_processes_to_pagefile.assert_not_called()
    booster.warmup.tick.assert_not_called()
    assert booster.last_warmup['action']=='skipped_while_game_active'
    if priority_rejected:
        assert len(booster.last_enforcement['failed'])==1
        assert booster.last_enforcement['applied']==[]
