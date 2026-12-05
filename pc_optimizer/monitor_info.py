"""Local display identity, driver modes and source attributed recommendations."""
from __future__ import annotations
import ctypes
from ctypes import wintypes as w
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from urllib.parse import quote


class DisplayDevice(ctypes.Structure):
    _fields_ = [('cb', w.DWORD), ('name', w.WCHAR * 32), ('description', w.WCHAR * 128),
                ('flags', w.DWORD), ('identity', w.WCHAR * 128), ('key', w.WCHAR * 128)]


class DevMode(ctypes.Structure):
    _fields_ = [('device', w.WCHAR * 32), ('spec', w.WORD), ('driver', w.WORD),
                ('size', w.WORD), ('extra', w.WORD), ('fields', w.DWORD),
                ('x', w.LONG), ('y', w.LONG), ('orientation', w.DWORD), ('fixed', w.DWORD),
                ('color', w.SHORT), ('duplex', w.SHORT), ('y_resolution', w.SHORT),
                ('tt', w.SHORT), ('collate', w.SHORT), ('form', w.WCHAR * 32),
                ('pixels', w.WORD), ('bits', w.DWORD), ('width', w.DWORD),
                ('height', w.DWORD), ('display_flags', w.DWORD), ('hz', w.DWORD),
                ('icm', w.DWORD), ('intent', w.DWORD), ('media', w.DWORD),
                ('dither', w.DWORD), ('reserved1', w.DWORD), ('reserved2', w.DWORD),
                ('pan_width', w.DWORD), ('pan_height', w.DWORD)]


def _api():
    user = ctypes.WinDLL('user32', use_last_error=True)
    user.EnumDisplayDevicesW.argtypes = [w.LPCWSTR, w.DWORD, ctypes.POINTER(DisplayDevice), w.DWORD]
    user.EnumDisplayDevicesW.restype = w.BOOL
    user.EnumDisplaySettingsExW.argtypes = [w.LPCWSTR, w.DWORD, ctypes.POINTER(DevMode), w.DWORD]
    user.EnumDisplaySettingsExW.restype = w.BOOL
    user.ChangeDisplaySettingsExW.argtypes = [w.LPCWSTR, ctypes.POINTER(DevMode), w.HWND, w.DWORD, ctypes.c_void_p]
    user.ChangeDisplaySettingsExW.restype = w.LONG
    return user


def _mode(user, device, index=0xFFFFFFFF):
    mode = DevMode()
    mode.size = ctypes.sizeof(mode)
    if not user.EnumDisplaySettingsExW(device, index, ctypes.byref(mode), 0):
        return None
    return mode


def mode_dict(mode):
    return dict(width=mode.width, height=mode.height, hz=mode.hz, bits=mode.bits,
                orientation=mode.orientation, interlaced=bool(mode.display_flags & 2))


def identity_key(value):
    parts = str(value).replace('\\\\?\\', '').split('#')
    value = '\\'.join(parts[:3]) if len(parts) >= 3 else str(value)
    return re.sub(r'_\d+$', '', value).upper()


def wmi_identities():
    # Query only public model identity and connection type. Serial numbers are not collected.
    script = r"""
$ErrorActionPreference='Stop'
$connections=@{}
Get-CimInstance -Namespace root\wmi -ClassName WmiMonitorConnectionParams | ForEach-Object { $connections[$_.InstanceName]=$_.VideoOutputTechnology }
@(Get-CimInstance -Namespace root\wmi -ClassName WmiMonitorID | Where-Object Active | ForEach-Object {
 [pscustomobject]@{instance=$_.InstanceName;model=(-join ($_.UserFriendlyName | Where-Object {$_ -gt 0} | ForEach-Object {[char]$_}));connection=$connections[$_.InstanceName]}
}) | ConvertTo-Json -Compress
"""
    exe = Path(os.environ.get('SystemRoot', 'C:/Windows')) / 'System32/WindowsPowerShell/v1.0/powershell.exe'
    result = subprocess.run([str(exe), '-NoProfile', '-NonInteractive', '-Command', script],
                            capture_output=True, text=True, timeout=15, creationflags=subprocess.CREATE_NO_WINDOW)
    if result.returncode:
        raise OSError('Windows monitor identity query unavailable')
    data = json.loads(result.stdout or '[]')
    return {identity_key(row['instance']): row for row in (data if isinstance(data, list) else [data])}


CONNECTIONS = {0: 'VGA', 4: 'DVI', 5: 'HDMI', 6: 'LVDS', 10: 'DisplayPort',
               11: 'Embedded DisplayPort', 15: 'Miracast', 16: 'Indirect wired', 17: 'Indirect virtual'}
LG_SOURCE = 'https://www.lg.com/us/monitors/lg-27gl650f-b-gaming-monitor'
NVIDIA_SOURCE = 'https://nvidia.custhelp.com/app/answers/detail/a_id/4764/'


def recommendations(display):
    current = display.get('current') or {}
    rates = sorted({mode['hz'] for mode in display.get('modes', [])
                    if mode['width'] == current.get('width') and mode['height'] == current.get('height')
                    and mode['orientation'] == current.get('orientation') and mode['bits'] == current.get('bits')
                    and not mode.get('interlaced') and mode['hz'] > 1})
    model = display.get('model', '')
    notes = []
    maximum = max(rates, default=None)
    if maximum and maximum > current.get('hz', 0):
        notes.append(f"Driver offers {maximum} Hz at the current resolution; current mode is {current.get('hz')} Hz.")
    else:
        notes.append('No higher progressive refresh mode is advertised at the current resolution.')
    feature = 'VRR capability unverified. Active G SYNC or FreeSync state is unavailable through this inventory.'
    source = None
    if '27GL650F' in model.upper():
        feature = 'LG specifies 144 Hz, Adaptive Sync and NVIDIA G SYNC Compatible support. Active VRR remains unverified.'
        source = LG_SOURCE
        if maximum and maximum < 144:
            notes.append('The connected path exposes less than the LG specification. Check the cable, adapter, monitor input and GPU output.')
        if display.get('connection') != 'DisplayPort':
            notes.append('For this generation of NVIDIA Adaptive Sync monitors, a direct DisplayPort connection is the preferred verification path.')
    if display.get('virtual'):
        notes.append('This is a virtual or indirect display. Its mode does not establish the physical panel capability.')
    if 'basic display' in display.get('adapter', '').lower():
        notes.append('Windows reports a fallback display driver. The physical connection and VRR path are unverified.')
    notes.append('Refresh rate is the display scan rate. It cannot create game frames or remove a saturated game thread.')
    return dict(rates=rates, suggested_hz=maximum, notes=notes, features=feature, source=source,
                lookup='https://www.bing.com/search?q=' + quote(model[:80] + ' manufacturer monitor specifications refresh rate adaptive sync'))


def collect_monitors():
    if sys.platform != 'win32':
        return {'displays': [], 'error': 'Windows display inventory is unavailable on this platform'}
    user = _api()
    try:
        identities = wmi_identities()
        warning = ''
    except (OSError, ValueError, subprocess.SubprocessError):
        identities, warning = {}, 'Monitor model query unavailable; driver identity is shown.'
    displays = []
    for index in range(32):
        adapter = DisplayDevice()
        adapter.cb = ctypes.sizeof(adapter)
        if not user.EnumDisplayDevicesW(None, index, ctypes.byref(adapter), 0):
            break
        if not adapter.flags & 1:
            continue
        mode = _mode(user, adapter.name)
        if mode is None:
            continue
        target = DisplayDevice()
        target.cb = ctypes.sizeof(target)
        user.EnumDisplayDevicesW(adapter.name, 0, ctypes.byref(target), 1)
        identity = identities.get(identity_key(target.identity), {})
        modes = []
        seen = set()
        for mode_index in range(1024):
            candidate = _mode(user, adapter.name, mode_index)
            if candidate is None:
                break
            row = mode_dict(candidate)
            key = tuple(row.values())
            if key not in seen:
                modes.append(row)
                seen.add(key)
        display = dict(device=adapter.name, adapter=adapter.description,
                       model=identity.get('model') or target.description or 'Model unavailable',
                       connection=CONNECTIONS.get(identity.get('connection'), 'Unknown'),
                       identity=target.identity, primary=bool(adapter.flags & 4),
                       virtual=any(term in adapter.description.lower() for term in ('virtual', 'indirect', 'parsec')),
                       current=mode_dict(mode), position=[mode.x, mode.y], modes=modes)
        display['advice'] = recommendations(display)
        displays.append(display)
    return {'displays': displays, 'error': warning}


def validated_mode(device, hz):
    """Accept only a driver enumerated progressive mode at unchanged geometry."""
    if not isinstance(hz, int) or not 20 <= hz <= 500:
        raise ValueError('Refresh rate is outside the supported selector range')
    inventory = collect_monitors()
    row = next((d for d in inventory['displays'] if d['device'] == device), None)
    if row is None or row['virtual'] or 'basic display' in row['adapter'].lower():
        raise ValueError('Select an active physical display')
    if hz not in row['advice']['rates']:
        raise ValueError('Requested refresh is not advertised at the current resolution')
    user = _api()
    mode = _mode(user, device)
    if mode is None:
        raise OSError('The selected display disappeared')
    original = DevMode.from_buffer_copy(mode)
    mode.hz = hz
    mode.fields = 0x400000  # DM_DISPLAYFREQUENCY only; retain geometry, orientation and color depth.
    if user.ChangeDisplaySettingsExW(device, ctypes.byref(mode), None, 2, None) != 0:  # CDS_TEST
        raise OSError('Windows rejected the display mode test')
    return user, row, original, mode
