import pytest
from pc_optimizer.game_cpu_policy import (is_game_browser_helper, game_first_priorities,
                                         capped_background_priority, scheduling_text)

ROWS = [(10, 'gmod.exe', '', True, 100), (20, 'chatgpt.exe', '', False, 10),
        (30, 'gmod.exe', '', False, 10), (40, 'steam.exe', '', False, 20),
        (50, 'python.exe', '', False, 20)]
DESIRED = {10: ('gmod.exe', 'AboveNormal', 5), 20: ('chatgpt.exe', 'AboveNormal', 5),
           40: ('steam.exe', 'AboveNormal', 5), 50: ('python.exe', 'BelowNormal', 2)}


def test_game_priority_wins_even_when_launched_by_agent():
    result = game_first_priorities(DESIRED, ROWS, {10, 20}, {30})
    assert result[10] == DESIRED[10]
    assert result[20] == ('chatgpt.exe', 'Normal', 5)
    assert result[30] == ('gmod.exe', 'Normal', 5)
    assert result[40] == DESIRED[40]
    assert result[50] == DESIRED[50]
    assert DESIRED[20][1] == 'AboveNormal'


def test_policy_opt_out_keeps_previous_behavior():
    assert game_first_priorities(DESIRED, ROWS, {20}, {30}, False) == DESIRED


def test_no_game_keeps_agents_normal_behavior_and_does_not_add_helpers():
    rows = [(*r[:3], False, r[4]) for r in ROWS]
    assert game_first_priorities(DESIRED, rows, {20}, {30}) == DESIRED


@pytest.mark.parametrize('current', ['Idle', 'BelowNormal', 'Normal'])
def test_preserve_lower_native_priorities(current):
    assert capped_background_priority(current) == current


@pytest.mark.parametrize('current', ['AboveNormal', 'High', 'Realtime'])
def test_background_work_is_capped_at_normal(current):
    assert capped_background_priority(current) == 'Normal'


def test_unknown_priority_cannot_be_changed():
    with pytest.raises(ValueError):
        capped_background_priority('Unknown')


@pytest.mark.parametrize('name,args,expected', [
    ('gmod.exe', ['-steam', '-condebug'], False),
    ('gmod.exe', ['--type=renderer'], True),
    ('gmod.exe', ['--type', 'gpu-process'], True),
    ('gmod_win64.exe', ['--type=utility'], True),
    ('hl2.exe', ['--type=renderer'], True),
    ('cs2.exe', ['--type=renderer'], False),
])
def test_helpers_are_not_games(name, args, expected):
    assert is_game_browser_helper(name, args) is expected


def test_no_claim_of_active_policy_from_stale_or_missing_state():
    assert 'stale' in scheduling_text({'heartbeat_epoch': 1}, 50)
    assert 'not reported' in scheduling_text({'heartbeat_epoch': 49}, 50)


def test_summary_uses_verified_counts_and_reports_failures():
    state = {'heartbeat_epoch': 49, 'enforcement': {'game_first_scheduling': {
        'enabled': True, 'active': True, 'agents_at_normal_or_lower': 12,
        'helpers_at_normal_or_lower': 2, 'failures': 1}}}
    text = scheduling_text(state, 50)
    assert '12 agent' in text and '2 game browser' in text and 'failures: 1' in text
