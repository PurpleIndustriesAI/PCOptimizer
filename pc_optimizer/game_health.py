"""Bounded game hang observations using public process and window queries."""
from collections import deque
from datetime import datetime, timezone
import logging
from pathlib import Path
import threading
import time

from . import store, loading_diagnostics
from .game_state import GameStateSampler
from .mound_health import MoundHealthMonitor
from .reach_health import ReachHealthMonitor
from .hang_comparison import EpisodeRecorder, capture_observation
from . import reclaimer_health

log = logging.getLogger(__name__)
ATTRIBUTION_MAX_AGE_S = 15
ATTRIBUTION_KEYS = ('time', 'top_cpu', 'proc_usage', 'disks', 'page_faults_s', 'hard_fault_reads_s', 'pages_input_s',
                    'ram_available_mb', 'commit_pct', 'cpu_perf_pct_of_base', 'cpu_perf_limit_pct',
                    'cpu_package_w', 'cpu_dpc_pct', 'hung_apps', 'cpu_total_pct',
                    'cpu_core_pct', 'cpu_cores_at_95pct', 'cpu_ready_queue', 'gpu')


def journal_attribution(latest=None, now=None):
    """Whole-PC context for a sample: which processes used the CPU, per-disk busy time and latency.

    Comes from the in-process performance journal. Without it a hang shows only that the game
    waited, not what it waited behind (29 Oct 20:47).
    """
    if latest is None:
        try:
            from . import perf_journal
        except ImportError:
            return None
        latest = perf_journal.latest_sample()
    sample = dict(latest or {})
    if not sample or not 0 <= (time.time() if now is None else now) - sample.get('epoch', 0) <= ATTRIBUTION_MAX_AGE_S:
        return None
    return {key: sample.get(key) for key in ATTRIBUTION_KEYS}


class HangRecorder:
    """Record sustained unresponsiveness, recovery, and observed process exit."""

    def __init__(self, directory=None, threshold=3):
        self.directory = Path(directory) if directory else store.DATA_DIR / 'game-health'
        self.threshold = threshold
        self.rows = deque(maxlen=48)
        self.consecutive = 0
        self.hang = False
        self.exited = False
        self.status = 'Waiting for game observations'
        self.episodes = EpisodeRecorder(self.directory, threshold)

    def observe(self, state, metrics=None, loading=None):
        keys = ('timestamp', 'game_pid', 'process_name', 'image_bits', 'process_status',
                'window_responding', 'hung_windows', 'gdi_objects', 'user_objects',
                'process_handles', 'process_rss_mb', 'process_vms_mb', 'cpu_priority', 'memory_priority',
                'busiest_thread_cpu_pct', 'game_cpu_core_equivalents')
        keys += ('process_age_seconds','process_threads','top_threads','visible_windows',
                 'window_foreground','window_minimized')
        keys += ('process_started', 'exit_code', 'physical_cores', 'logical_processors', 'reclaimer_audio')
        row = {key: state.get(key) for key in keys}
        metrics = metrics or {}
        row['system'] = {group: {key: (metrics.get(group) or {}).get(key) for key in fields}
                         for group, fields in {'cpu': ('percent', 'cores'), 'ram': ('available_mb', 'percent'),
                             'vram': ('used_mb', 'total_mb', 'gpu_util', 'temp_c'),
                             'disk_io': ('read_mb_s', 'write_mb_s')}.items()}
        row['attribution'] = journal_attribution()
        row['loading'] = loading or {}
        row['frame_observation'] = capture_observation(state.get('game_pid'))
        self.episodes.observe(row)
        self.rows.append(row)
        event = None
        if state.get('process_status') == 'exited':
            if not self.exited:
                event = 'process_exit'
            self.exited = True
            code = state.get('exit_code')
            self.status = f'Game exited, code {code if code is not None else "unavailable"}. Exit alone does not establish a crash.'
        elif state.get('window_responding') is False:
            self.consecutive += 1
            self.status = f'Game window unresponsive in {self.consecutive} consecutive samples'
            diagnosis = loading_diagnostics.diagnose(list(self.rows))
            self.status += '. ' + diagnosis['summary']
            if self.consecutive >= self.threshold and not self.hang:
                self.hang = True
                event = 'sustained_hang'
        elif state.get('window_responding') is True:
            self.consecutive = 0
            if self.hang:
                event = 'recovered'
                self.status = 'Game recovered. Incident evidence saved locally.'
            else:
                self.status = 'Game window responding. Local hang observations active.'
            self.hang = False
        else:
            self.consecutive = 0
            self.status = 'Game response state unavailable'
        if event:
            report = {'recorded_at': datetime.now(timezone.utc).isoformat(), 'event': event,
                      'samples': list(self.rows), 'sample_interval_seconds': 5,
                      'loading_diagnosis': loading_diagnostics.diagnose(list(self.rows)),
                      'limits': 'Window responsiveness is an observation. Loading, overlays, scheduling, and game defects can all cause delays. No cause is established by this record. No game memory, input, chat, or traffic content was read.'}
            if self.episodes.current and self.episodes.current['hung_samples']>=self.threshold:
                report['episode_comparison_report']=str(self.episodes.directory/(self.episodes.current['episode_id']+'.html'))
            store._atomic_write(self.directory / 'latest.json', report)
            try:
                loading_diagnostics.write_report(self.directory, report)
            except OSError:
                log.exception('Could not write paired game health report')
            # Preserve event files; complete episode reports retain their comparisons.
            stamp = datetime.now().strftime('%Y%m%d-%H%M%S-%f')
            store._atomic_write(self.directory / f'incident-{stamp}.json', report)
            log.info('Game health event=%s pid=%s samples=%s report=%s', event,
                     state.get('game_pid'), len(self.rows), self.directory / 'latest.json')
        return event


class GameHealthMonitor:
    """Sample one detected game every five seconds without elevation or ETW."""

    def __init__(self, target_provider, metrics_provider, directory=None):
        self.target_provider = target_provider
        self.metrics_provider = metrics_provider
        self.directory = directory
        self._stop = threading.Event()
        self.thread = None
        self.latest_state = None
        self.reclaimer_reader = None
        self.reclaimer_identity = None
        self.mound_health = MoundHealthMonitor(directory=directory)
        self.reach_health = ReachHealthMonitor()
        self.status = 'Waiting for a game. Local hang observations use public Windows APIs.'

    def start(self):
        if self.thread and self.thread.is_alive():
            return
        self._stop.clear()
        self.reach_health.start()
        self.thread = threading.Thread(target=self._run, daemon=True, name='GameHealth')
        self.thread.start()
        log.info('Local game health observations started; interval=5s, no elevation')

    def stop(self):
        self._stop.set()
        self.mound_health.stop()
        self.reach_health.stop()
        if self.thread and self.thread is not threading.current_thread():
            self.thread.join(timeout=2)

    def _run(self):
        sampler, recorder, next_discovery = None, None, 0
        loading_reader = loading_diagnostics.SteamLoadingReader()
        while not self._stop.is_set():
            try:
                reclaimer_health.apply_pending_repair()
                if sampler is None and time.monotonic() >= next_discovery:
                    next_discovery = time.monotonic() + 30
                    pid = self.target_provider()
                    if pid:
                        sampler = GameStateSampler(pid)
                        recorder = HangRecorder(self.directory)
                        log.info('Game health observing pid=%s', pid)
                if sampler:
                    row = sampler.snapshot()
                    if str(row.get('process_name', '')).lower().startswith('project-reclaimer-client'):
                        identity = (row['game_pid'], row['process_started'])
                        if identity != self.reclaimer_identity:
                            self.reclaimer_reader = reclaimer_health.ReclaimerLogReader()
                            self.reclaimer_identity = identity
                        profile = reclaimer_health.profile_path()
                        audio = self.reclaimer_reader.read(reclaimer_health.find_log(profile, row['process_started']))
                        configuration = reclaimer_health.audio_configuration(profile)
                        audio['configuration'] = configuration
                        audio['summary'] = reclaimer_health.summarize_audio(audio, configuration)
                        row['reclaimer_audio'] = audio
                        store._atomic_write(store.DATA_DIR / 'reclaimer-health.json', {
                            'epoch': time.time(), 'pid': row['game_pid'], 'created': row['process_started'],
                            'process_status': row.get('process_status'), 'exit_code': row.get('exit_code'),
                            'audio': audio,
                        })
                    self.latest_state = row
                    loading = loading_diagnostics.loading_context(
                        getattr(sampler, '_executable', ''), journal_attribution(),
                        loading_reader.sample() if str(row.get('process_name', '')).lower() in ('gmod.exe', 'gmod_win64.exe', 'hl2.exe') else None)
                    recorder.observe(row, self.metrics_provider(), loading)
                    if row.get('process_status') == 'exited':
                        self.mound_health.sync(None)
                        sampler = None
                    else:
                        self.mound_health.sync({'pid': row.get('game_pid'), 'name': row.get('process_name'),
                                                'exe': getattr(sampler, '_executable', '')})
                    self.status = recorder.status
                    if row.get('reclaimer_audio'):
                        self.status += ' | ' + row['reclaimer_audio']['summary']
                    if self.mound_health.public_state().get('status') == 'active':
                        self.status += ' | ' + self.mound_health.status
                else:
                    self.mound_health.sync(None)
                    self.status = 'Waiting for a game. Local hang observations active.'
            except Exception as exc:
                self.mound_health.sync(None)
                self.status = f'Game health observations unavailable: {type(exc).__name__}'
                log.debug('Game health observation unavailable: %s', exc)
                sampler = None
            self.status += ' | Reach: ' + self.reach_health.status
            try:
                store._atomic_write(store.DATA_DIR / 'game-health-status.json', {
                    'epoch': time.time(), 'status': self.status, 'game': self.latest_state})
            except OSError:
                log.debug('Game health status could not be saved', exc_info=True)
            self._stop.wait(5)
        if recorder:
            recorder.episodes.finish()
