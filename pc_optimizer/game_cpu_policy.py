"""Give games a scheduling advantage without raising power or starving other apps."""

GMOD_IMAGES = frozenset(('gmod.exe', 'gmod_win64.exe', 'hl2.exe'))


def is_game_browser_helper(name, args):
    """A Chromium subprocess using the GMod image is not another running game."""
    return (name.lower() in GMOD_IMAGES
            and any(str(arg).lower() == '--type' or str(arg).lower().startswith('--type=') for arg in args))


def game_first_priorities(desired, rows, agent_pids, helper_pids=(), enabled=True):
    """Return desired priorities only. Actual writes and restoration belong to GameBooster."""
    result = dict(desired)
    games = {pid for pid, _name, _exe, is_game, _ws in rows if is_game}
    if not enabled or not games:
        return result
    agents, helpers = set(agent_pids or ()), set(helper_pids or ())
    for pid, name, _exe, is_game, _ws in rows:
        if pid in games or pid <= 4:
            continue
        if pid in agents and pid in result:
            result[pid] = (name, 'Normal', result[pid][2])
        elif pid in helpers:
            result[pid] = (name, 'Normal', 5)
    return result


def capped_background_priority(current):
    """Respect an application's existing lower scheduling class while a game runs."""
    if current in ('Idle', 'BelowNormal', 'Normal'):
        return current
    if current in ('AboveNormal', 'High', 'Realtime'):
        return 'Normal'
    raise ValueError('Cannot cap an unknown CPU priority')


def scheduling_text(state, now):
    stamp = state.get('heartbeat_epoch')
    if type(stamp) not in (int, float) or not 0 <= now - stamp <= 20:
        return 'Game scheduling status is stale or unavailable.'
    row = state.get('enforcement', {}).get('game_first_scheduling', {})
    if not row:
        return 'Game scheduling policy has not reported yet.'
    if not row.get('enabled'):
        return 'Game scheduling preference is off.'
    if not row.get('active'):
        return 'Game scheduling preference is ready for the next game.'
    return (f"Game scheduling active: {row.get('agents_at_normal_or_lower', 0)} agent processes and "
            f"{row.get('helpers_at_normal_or_lower', 0)} game browser helpers verified at Normal or lower. "
            f"Priority failures: {row.get('failures', 0)}. Apps retain normal memory priority.")
