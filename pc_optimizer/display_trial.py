"""Independent, bounded display trial with restoration if the UI closes."""
import ctypes
import json
import re
import sys
import time
from . import store
from .monitor_info import validated_mode, _mode, mode_dict


def run_trial(folder, request, timeout=15, clock=time.monotonic, sleep=time.sleep, validate=validated_mode):
    user, display, original, desired = validate(request['device'], request['hz'])
    if display['identity'] != request['identity'] or display['current'] != request['current']:
        raise ValueError('The display path or current mode changed. Refresh the inventory.')
    original.fields = 0x400000
    if user.ChangeDisplaySettingsExW(display['device'], ctypes.byref(desired), None, 0, None) != 0:
        raise OSError('Windows could not apply the advertised refresh mode')
    kept = False
    try:
        observed = _mode(user, display['device'])
        if observed is None or observed.hz != desired.hz:
            raise OSError('Refresh mode readback did not match')
        # An early click cannot approve a mode the user has not yet seen.
        (folder/'keep').unlink(missing_ok=True)
        store._atomic_write(folder/'state.json', {'status': 'awaiting_confirmation', 'hz': observed.hz})
        deadline = clock() + timeout
        while clock() < deadline:
            if (folder/'revert').exists():
                break
            if (folder/'keep').exists():
                kept = True
                break
            sleep(.2)
    finally:
        if not kept:
            code = user.ChangeDisplaySettingsExW(display['device'], ctypes.byref(original), None, 0, None)
            observed = _mode(user, display['device'])
            restored = code == 0 and observed is not None and observed.hz == original.hz
            store._atomic_write(folder/'state.json', {'status': 'restored' if restored else 'restore_failed',
                                                     'hz': observed.hz if observed else None})
        else:
            store._atomic_write(folder/'state.json', {'status': 'kept', 'hz': desired.hz,
                                                     'detail': 'Applied for this Windows session; no custom timing or registry override.'})
    return kept


def main():
    token = sys.argv[1] if len(sys.argv) == 2 else ''
    if not re.fullmatch(r'[a-f0-9]{32}', token):
        raise ValueError('Invalid display trial token')
    folder = store.DATA_DIR/'display-trials'/token
    try:
        if (folder/'request.json').stat().st_size > 4096:
            raise ValueError('Invalid display trial size')
        request = json.loads((folder/'request.json').read_text(encoding='utf-8'))
        run_trial(folder, request)
    except Exception as exc:
        store._atomic_write(folder/'error.json', {'status': 'error', 'detail': str(exc)[:300]})


if __name__ == '__main__':
    main()
