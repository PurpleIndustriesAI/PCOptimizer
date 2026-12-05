from datetime import datetime, timezone
import io
import json
import queue
import struct
from types import SimpleNamespace
import zlib

import pytest
from pc_optimizer import archive_guard as guards, gmod_health as health, game_tools_ui as ui, store

REAL_SCAN = ui.GameTools.scan


def snapshot(health='Healthy', operational='OK', epoch=1000):
    return {'recorded_at': datetime.fromtimestamp(epoch, timezone.utc).isoformat(),
            'snapshot': {'volumes': [{'DriveLetter': 'D', 'HealthStatus': health,
                                     'OperationalStatus': operational}]}}


@pytest.mark.parametrize('active', [True, None])
def test_activity_gate_precedes_discovery_and_disk_reads(active):
    guard = guards.ScanGuard(activity=lambda: active, snapshot=lambda: pytest.fail('Disk read'))
    with pytest.raises(guards.ScanDeferred):
        guard.check(force=True)


@pytest.mark.parametrize('health_status,operational', [('Warning', 'Full Repair Needed'), ('Healthy', 'Unknown')])
def test_unhealthy_volume_defers_without_touching_archive(health_status, operational, tmp_path):
    guard = guards.ScanGuard([r'D:\SteamLibrary'], activity=lambda: False,
        snapshot=lambda: snapshot(health_status, operational), wall_clock=lambda: 1001)
    with pytest.raises(guards.ScanDeferred, match='needs attention'):
        health.inspect_archive(tmp_path/'does-not-exist.gma', guard=guard)


@pytest.mark.parametrize('data', [snapshot(epoch=300), snapshot(epoch=1002), {}, {'recorded_at':None}])
def test_invalid_or_stale_health_defers(data):
    guard = guards.ScanGuard([r'D:\SteamLibrary'], activity=lambda: False,
                            snapshot=lambda: data, wall_clock=lambda: 1001)
    with pytest.raises(guards.ScanDeferred):
        guard.check()


def test_game_launch_cancels_next_read_and_keeps_stream_position():
    state = {'now': 0, 'active': False}
    guard = guards.ScanGuard(activity=lambda: state['active'], clock=lambda: state['now'])
    raw = io.BytesIO(b'firstsecond')
    stream = guards.GuardedReader(raw, guard)
    assert stream.read(5) == b'first'
    state.update(now=2, active=True)
    with pytest.raises(guards.ScanDeferred):
        stream.read(6)
    assert raw.tell() == 5


def gma(data=b'hello'):
    return (b'GMAD\x03'+b'\0'*16+b'\0Fixture\0Description\0Author\0'+struct.pack('<I',1)
            +struct.pack('<I',1)+b'lua/example.lua\0'+struct.pack('<QI',len(data),zlib.crc32(data))
            +b'\0'*4+data+b'\0'*4)


def test_healthy_idle_deep_scan_completes(tmp_path):
    archive = tmp_path/'addon.gma'
    archive.write_bytes(gma())
    guard = guards.ScanGuard(activity=lambda: False)
    title, detail = health.inspect_archive(archive, deep=True, guard=guard)
    assert title == 'Fixture' and 'CRCs verified' in detail


def test_mid_payload_cancel_is_not_corruption_or_quarantine(tmp_path):
    folder = tmp_path/'steamapps/workshop/content/4000/123'
    folder.mkdir(parents=True)
    archive = folder/'addon.gma'
    original = gma(b'x' * (3 * 1024 * 1024))
    archive.write_bytes(original)
    class Cancel:
        reads = 0
        def check(self, force=False):
            self.reads += 1
            # Header and table use fewer than 80 reads. Cancel in the payload.
            if self.reads == 80:
                raise guards.ScanDeferred('Game started')
    guard = Cancel()
    # Determine payload boundary without coupling the test to header read count.
    real_read = guards.GuardedReader.read
    def cancel_payload(self, size=-1):
        if size >= 1024*1024 and self.stream.tell() > 1024*1024:
            raise guards.ScanDeferred('Game started')
        return real_read(self, size)
    from unittest.mock import patch
    with patch.object(guards.GuardedReader, 'read', cancel_payload):
        with pytest.raises(guards.ScanDeferred):
            health.audit_workshop(tmp_path, deep=True, guard=guard)
    assert archive.read_bytes() == original
    assert not (tmp_path/'steamapps/workshop/pcoptimizer-quarantine').exists()


def test_ui_deferral_preserves_last_completed_findings_and_never_discovers_steam(tmp_path, monkeypatch):
    monkeypatch.setattr(store, 'SETTINGS_FILE', tmp_path/'settings.json')
    previous = tmp_path/'gmod-addon-health-latest.json'
    previous.write_text('{"previous":true}')
    monkeypatch.setattr(ui, 'ScanGuard', lambda *a, **k: guards.ScanGuard(activity=lambda: True))
    monkeypatch.setattr(ui.steam_library, 'installed_games', lambda: pytest.fail('Steam scan during game'))
    class Inline:
        def __init__(self, target, **kwargs): self.target = target
        def start(self): self.target()
    monkeypatch.setattr(ui.threading, 'Thread', Inline)
    panel = SimpleNamespace(busy=False, status=SimpleNamespace(set=lambda value: None), events=queue.Queue())
    panel.record_scan_deferral = lambda exc: ui.GameTools.record_scan_deferral(panel, exc)
    REAL_SCAN(panel, deep=True)
    kind, reason = panel.events.get_nowait()
    assert kind == 'deferred' and 'game is running' in reason
    assert previous.read_text() == '{"previous":true}'
    status = json.loads((tmp_path/'addon-maintenance-status.json').read_text())
    assert status['last_completed_findings_preserved'] and status['status'] == 'deferred'


def test_repair_gate_precedes_archive_or_game_directory_access(tmp_path):
    guard = guards.ScanGuard(activity=lambda: True)
    with pytest.raises(guards.ScanDeferred):
        health.queue_repairs(tmp_path/'not-a-game', tmp_path, [], guard=guard)
