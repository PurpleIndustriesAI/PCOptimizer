import io
import json
from pathlib import Path
import subprocess
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from pc_optimizer import auto_incidents, frame_capture, incidents, network_priority, store


class FreezeFixTests(unittest.TestCase):
    def test_desktop_fallback_yields_to_controller_capture(self):
        controller=auto_incidents.AutoGmodIncidents()
        current=Mock()
        current.thread.is_alive.return_value=True
        app=SimpleNamespace(lite_monitor=current,bench_engine=SimpleNamespace(is_recording=False))
        with patch.object(auto_incidents.store,'load_settings',return_value={}), patch.object(controller,'external_recorder',return_value={'active':True}):
            controller.tick(app)
        current.stop_event.set.assert_called_once()

    def test_journal_uses_sample_time_not_open_file_mtime(self):
        from pc_optimizer import perf_journal, game_health
        import os
        from datetime import datetime
        with tempfile.TemporaryDirectory() as folder, patch.object(perf_journal, 'JOURNAL', Path(folder)), patch.object(perf_journal, 'LATEST', {}):
            path=Path(folder)/f'journal-{datetime.now():%Y%m%d}.jsonl'
            path.write_text(json.dumps({'time':datetime.now().isoformat(),'disks':{'D:':{'busy_pct':100}}})+'\n')
            earlier=__import__('time').time()-600
            os.utime(path,(earlier,earlier))
            observed=perf_journal.latest_sample()
            self.assertIsNotNone(observed)
            self.assertEqual(game_health.journal_attribution(observed)['disks']['D:']['busy_pct'],100)
            path.write_text(json.dumps({'time':'2020-01-01T00:00:00'})+'\n')
            self.assertIsNone(perf_journal.latest_sample())
            self.assertIsNone(game_health.journal_attribution())

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        for name, value in [('DATA_DIR', Path(folder.name)), ('SETTINGS_FILE', Path(folder.name)/'settings.json'), ('BENCHMARKS_FILE', Path(folder.name)/'benchmarks.json')]:
            p = patch.object(store, name, value)
            p.start()
            self.addCleanup(p.stop)

    def test_live_controller_prevents_duplicate_recorder(self):
        controller = auto_incidents.AutoGmodIncidents()
        row = {'active': True, 'controller_pid':42, 'time': incidents.iso(__import__('time').time())}
        (store.DATA_DIR/'gmod-incident-recorder.json').write_text(json.dumps(row))
        with patch.object(auto_incidents.psutil, 'pid_exists', return_value=True), \
             patch.object(auto_incidents.psutil, 'Process') as proc:
            proc.return_value.cmdline.return_value = ['pythonw.exe','-m','pc_optimizer.cli','monitor']
            self.assertEqual(controller.external_recorder(), row)

    def test_unknown_owner_cannot_suppress_capture(self):
        row = {'active': True, 'controller_pid':42, 'time': incidents.iso(__import__('time').time())}
        (store.DATA_DIR/'gmod-incident-recorder.json').write_text(json.dumps(row))
        with patch.object(auto_incidents.psutil, 'pid_exists', return_value=True), \
             patch.object(auto_incidents.psutil, 'Process') as proc:
            proc.return_value.cmdline.return_value = ['unrelated.exe']
            self.assertIsNone(auto_incidents.AutoGmodIncidents().external_recorder())

    def test_qos_timeout_does_not_rebuild_or_repeat(self):
        runner = Mock(side_effect=subprocess.TimeoutExpired('test', 10))
        manager = network_priority.NetworkPriorityManager(runner=runner)
        manager.active_policy = 'PCOptimizer Game 42'
        manager._active_pid = 42
        manager._active_executable = r'D:\Game\gmod.exe'
        manager.last_result = {'status': 'applied', 'qos_applied': True}
        with patch.object(network_priority.time, 'monotonic', return_value=1000):
            result = manager.verify()
            for _ in range(5):
                manager.verify()
            manager.apply(42, manager._active_executable)
        self.assertEqual(runner.call_count, 1)
        self.assertEqual(manager.active_policy, 'PCOptimizer Game 42')
        self.assertEqual(result['status'], 'unverified')
        self.assertFalse(result['qos_applied'])

    def test_qos_failed_restore_does_not_spawn_again(self):
        runner = Mock(side_effect=subprocess.TimeoutExpired('test', 10))
        manager = network_priority.NetworkPriorityManager(runner=runner)
        manager.active_policy = 'PCOptimizer Game 42'
        with patch.object(network_priority.time, 'monotonic', return_value=1000):
            manager.restore_qos()
            manager.restore_qos()
            result = manager.apply(43, r'D:\Game\gmod.exe')
        self.assertEqual(runner.call_count, 1)
        self.assertEqual(result['status'], 'restore_failed')

    def test_qos_missing_policy_repaired_after_valid_failure(self):
        runner = Mock(side_effect=[SimpleNamespace(returncode=1, stdout='', stderr='missing'),
                                   SimpleNamespace(returncode=0, stdout='', stderr=''),
                                   SimpleNamespace(returncode=0, stdout='applied', stderr='')])
        manager = network_priority.NetworkPriorityManager(runner=runner)
        manager.active_policy = 'PCOptimizer Game 42'
        manager._active_pid = 42
        manager._active_executable = r'D:\Game\gmod.exe'
        manager._set_rclone_limit = Mock(return_value={'status': 'inactive'})
        with patch.object(network_priority.time, 'monotonic', return_value=1000):
            result = manager.verify()
        self.assertEqual(result['status'], 'applied')
        self.assertEqual(runner.call_count, 3)

    def test_automatic_capture_never_requests_elevation(self):
        monitor = Mock()
        app = SimpleNamespace(lite_monitor=None, bench_engine=SimpleNamespace(is_recording=False))
        with patch.object(auto_incidents.store, 'load_settings', return_value={'target_fps':60}), \
             patch('pc_optimizer.auto_incidents.active_any_game', return_value={'pid':42,'started':1,'root':Path('D:/Game')}), \
             patch.object(auto_incidents, 'LiteMonitor', return_value=monitor) as factory:
            auto_incidents.AutoGmodIncidents().tick(app)
        self.assertFalse(factory.call_args.kwargs['elevated'])
        self.assertTrue(factory.call_args.kwargs['allow_without_frames'])
        monitor.start.assert_called_once()
        self.assertIs(app.lite_monitor, monitor)

    def test_manual_stop_is_respected_for_same_game_session(self):
        controller = auto_incidents.AutoGmodIncidents()
        controller.pause(SimpleNamespace(sampler=SimpleNamespace(process=SimpleNamespace(pid=42), created=1)))
        app = SimpleNamespace(lite_monitor=None, bench_engine=SimpleNamespace(is_recording=False))
        with patch.object(auto_incidents.store, 'load_settings', return_value={'target_fps':60}), \
             patch('pc_optimizer.auto_incidents.active_any_game', return_value={'pid':42,'started':1,'root':Path('D:/Game')}), \
             patch.object(auto_incidents, 'LiteMonitor') as factory:
            controller.tick(app)
        factory.assert_not_called()

    def test_full_benchmark_is_not_interrupted(self):
        app = SimpleNamespace(lite_monitor=None, bench_engine=SimpleNamespace(is_recording=True))
        with patch.object(auto_incidents.store, 'load_settings', return_value={}), \
             patch.object(auto_incidents, 'LiteMonitor') as factory:
            auto_incidents.AutoGmodIncidents().tick(app)
        factory.assert_not_called()

    def test_capture_failure_still_starts_hang_recorder(self):
        with patch.object(incidents, 'GameSampler') as sampler, patch.object(incidents, 'FrameCapture') as capture, \
             patch.object(incidents.threading, 'Thread') as thread:
            capture.return_value.start.return_value = False
            capture.return_value.error = 'Access unavailable'
            monitor = incidents.LiteMonitor(42, allow_without_frames=True)
            monitor.start()
            thread.return_value.start.assert_called_once()
            capture.return_value.start_elevated.assert_not_called()

    def test_manual_capture_failure_remains_visible(self):
        with patch.object(incidents, 'GameSampler'), patch.object(incidents, 'FrameCapture') as capture:
            capture.return_value.start.return_value = False
            capture.return_value.error = 'Unavailable'
            monitor = incidents.LiteMonitor(42)
            with self.assertRaises(RuntimeError):
                monitor.start()

    def test_fallback_saves_a_real_hang_with_unknown_fps(self):
        monitor = object.__new__(incidents.LiteMonitor)
        monitor.capture = Mock()
        monitor.capture.is_running.return_value = False
        monitor.capture.snapshot.return_value = {'fps_source':'unavailable','fps_status':'No permission'}
        monitor.capture.error = 'No permission'
        monitor.allow_without_frames = True
        monitor.stop_event = threading.Event()
        monitor.mark_event = threading.Event()
        monitor.detector = incidents.IncidentDetector()
        monitor._heartbeat_at = float('inf')
        monitor.saved_count = 0
        monitor.latest_sample = {}
        monitor.recovery = incidents.CaptureRecovery()
        monitor.capture_recovery_status = None
        monitor.elevated = False
        samples = [dict(monotonic=t,timestamp=str(t),not_responding=True,foreground=True) for t in (0,5,10,15)]
        monitor.sampler = Mock()
        monitor.sampler.process.pid = 42
        monitor.sampler.sample.side_effect = samples + [incidents.psutil.NoSuchProcess(42)]
        monitor._save = Mock()
        with patch.object(monitor.stop_event, 'wait', return_value=False), \
             patch('pc_optimizer.game_health.journal_attribution', return_value={'disks':{'D:':{'read_latency_ms':5000}}}):
            monitor._run()
        event = monitor._save.call_args.args[0]
        self.assertIn('window_not_responding', event['triggers'])
        self.assertTrue(all(s['avg_fps'] is None for s in event['samples']))
        self.assertEqual(event['samples'][-1]['system_context']['disks']['D:']['read_latency_ms'],5000)

    def test_rolling_frames_do_not_write_raw_csv(self):
        with tempfile.TemporaryDirectory() as folder:
            capture = frame_capture.FrameCapture(42, rolling_seconds=45)
            capture.raw_path = Path(folder)/'must-not-exist.csv'
            capture.process = Mock()
            capture.process.stdout = io.StringIO('ProcessID,MsBetweenPresents,SwapChainAddress\n42,16,123\n')
            capture.process.wait.return_value = 0
            capture._read()
            self.assertFalse(capture.raw_path.exists())
            self.assertEqual(capture.snapshot()['fps_source'], frame_capture.SOURCE)

    def test_missing_settings_do_not_enable_paging(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(store, '_migrate'), \
             patch.object(store, 'SETTINGS_FILE', Path(folder)/'settings.json'):
            for payload in (None, '{}', '{broken'):
                if payload is not None:
                    store.SETTINGS_FILE.write_text(payload)
                settings = store.load_settings()
                self.assertFalse(settings['aggressive_paging'])
                self.assertFalse(settings['launcher_pre_flush'])
                self.assertTrue(settings['auto_gmod_incidents'])


if __name__ == '__main__':
    unittest.main(verbosity=2)
