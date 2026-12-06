"""Persistent user settings for PC Optimizer."""
import json
import logging
import os
import tempfile
import shutil
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict

log = logging.getLogger(__name__)

DATA_DIR = Path(os.environ.get('LOCALAPPDATA', str(Path.home()/'.local/share'))) / 'PCOptimizer'
SETTINGS_FILE = DATA_DIR / "settings.json"
BENCHMARKS_FILE = DATA_DIR / "benchmarks.json"
ARCHIVE_DIR = DATA_DIR / "archive"
OFFLOAD_ARCHIVE_ROOT = Path(os.environ.get('PCOPTIMIZER_OFFLOAD_ROOT',
                                           str(ARCHIVE_DIR / 'appdata_offload')))
GAME_STATE_FILE = DATA_DIR / "game-state.json"
MAX_ACTIVE_BENCHMARKS = 80
_BENCHMARK_LOCK = threading.RLock()


def _compact_index_session(session: Any) -> Any:
    """Compact benchmark index samples when the full incident file retains complete evidence."""
    if not isinstance(session, dict) or not session.get("incident_file"):
        return session
    samples = session.get("samples")
    if not isinstance(samples, list):
        return session
    compact_samples = []
    for s in samples:
        if not isinstance(s, dict):
            compact_samples.append(s)
            continue
        compact_samples.append({k: v for k, v in s.items() if k != "system_context"})
    if len(compact_samples) > 12:
        n = len(compact_samples)
        indices = sorted({min(n - 1, round(i * (n - 1) / 11)) for i in range(12)})
        compact_samples = [compact_samples[i] for i in indices]
    return {**session, "samples": compact_samples}


def _archive_excess_benchmarks(sessions: list) -> list:
    """Keep active benchmarks.json bounded; append older sessions to an O(1) JSONL archive."""
    if not isinstance(sessions, list) or len(sessions) <= MAX_ACTIVE_BENCHMARKS:
        return sessions
    active = sessions[:MAX_ACTIVE_BENCHMARKS]
    overflow = sessions[MAX_ACTIVE_BENCHMARKS:]
    try:
        archive_dir = BENCHMARKS_FILE.parent / "archive"
        archive_dir.mkdir(parents=True, exist_ok=True)
        archive_file = archive_dir / f"benchmarks-archive-{time.strftime('%Y%m')}.jsonl"
        with archive_file.open("a", encoding="utf-8") as stream:
            for item in overflow:
                stream.write(json.dumps(_compact_index_session(item), ensure_ascii=False) + "\n")
        log.info("Archived %s superseded benchmark sessions to %s", len(overflow), archive_file)
    except Exception as exc:
        log.warning("Could not archive excess benchmark sessions: %s", exc)
    return active


def _offload_dest_root() -> Path:
    # Offload target is configurable via PCOPTIMIZER_OFFLOAD_ROOT; defaults to a
    # local archive dir so the behavior is portable and carries no machine path.
    return OFFLOAD_ARCHIVE_ROOT


def _move_file_safely(src: Path, dest_dir: Path) -> int:
    """Move a regular file into dest_dir across drives, returning bytes moved on success."""
    if not src.is_file() or src.is_symlink():
        return 0
    try:
        size = src.stat().st_size
        dest_dir.mkdir(parents=True, exist_ok=True)
        dest = dest_dir / src.name
        shutil.move(str(src), str(dest))
        return size
    except OSError:
        return 0


def run_boot_storage_maintenance(
    max_incidents: int = 120,
    max_captures: int = 60,
    max_game_health: int = 60,
    max_journal_days: int = 5,
) -> Dict[str, Any]:
    """Compact benchmarks.json and offload aged C: diagnostics/crash dumps to D:."""
    files_moved = 0
    bytes_freed = 0
    dest_root = _offload_dest_root()

    try:
        with _BENCHMARK_LOCK, benchmark_file_lock():
            sessions = load_benchmarks()
            if sessions:
                before_sz = BENCHMARKS_FILE.stat().st_size if BENCHMARKS_FILE.exists() else 0
                compacted = [_compact_index_session(s) for s in sessions]
                compacted = _archive_excess_benchmarks(compacted)
                save_benchmarks(compacted)
                after_sz = BENCHMARKS_FILE.stat().st_size if BENCHMARKS_FILE.exists() else 0
                if before_sz > after_sz:
                    bytes_freed += before_sz - after_sz
            else:
                compacted = []
    except Exception as exc:
        log.warning("Benchmark compaction skipped: %s", exc)
        compacted = []

    protected_sids = {
        str(s.get("session_id")) for s in compacted[:40]
        if isinstance(s, dict) and s.get("session_id")
    }

    inc_dir = DATA_DIR / "incidents"
    if inc_dir.is_dir():
        inc_files = sorted(
            (p for p in inc_dir.glob("*.json") if p.is_file() and not p.is_symlink()),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        for p in inc_files[max_incidents:]:
            if p.stem in protected_sids:
                continue
            moved = _move_file_safely(p, dest_root / "incidents")
            if moved or not p.exists():
                files_moved += 1
                bytes_freed += moved

    if ARCHIVE_DIR.is_dir() and dest_root != ARCHIVE_DIR:
        now = time.time()
        for p in sorted(ARCHIVE_DIR.iterdir()):
            if not p.is_file() or p.is_symlink() or p.suffix.lower() not in (".jsonl", ".json"):
                continue
            try:
                st = p.stat()
            except OSError:
                continue
            if (now - st.st_mtime) > 7 * 86400 or st.st_size > 10 * 1024 * 1024:
                moved = _move_file_safely(p, dest_root / "archive")
                if moved or not p.exists():
                    files_moved += 1
                    bytes_freed += moved

    gh_dir = DATA_DIR / "game-health"
    if gh_dir.is_dir():
        gh_files = sorted(
            (p for p in gh_dir.iterdir() if p.is_file() and not p.is_symlink()),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        for p in gh_files[max_game_health:]:
            moved = _move_file_safely(p, dest_root / "game-health")
            if moved or not p.exists():
                files_moved += 1
                bytes_freed += moved

    cap_dir = DATA_DIR / "captures"
    if cap_dir.is_dir():
        cap_files = sorted(
            (p for p in cap_dir.iterdir() if p.is_file() and not p.is_symlink()),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        for p in cap_files[max_captures:]:
            moved = _move_file_safely(p, dest_root / "captures")
            if moved or not p.exists():
                files_moved += 1
                bytes_freed += moved

    j_dir = DATA_DIR / "journal"
    if j_dir.is_dir():
        days = sorted({
            p.stem.split("-", 1)[1]
            for p in j_dir.glob("*.jsonl")
            if "-" in p.stem
        }, reverse=True)
        keep_days = set(days[:max_journal_days])
        for p in sorted(j_dir.glob("*.jsonl")):
            day = p.stem.split("-", 1)[1] if "-" in p.stem else ""
            if day and day not in keep_days:
                moved = _move_file_safely(p, dest_root / "journal")
                if moved or not p.exists():
                    files_moved += 1
                    bytes_freed += moved

    local_app = os.environ.get("LOCALAPPDATA", "")
    if local_app:
        cd_dir = Path(local_app) / "CrashDumps"
        if cd_dir.is_dir():
            for p in sorted(cd_dir.glob("*.dmp")):
                moved = _move_file_safely(p, dest_root / "crashdumps")
                if moved or not p.exists():
                    files_moved += 1
                    bytes_freed += moved

    summary = {
        "files_moved": files_moved,
        "bytes_freed_on_c": bytes_freed,
        "mb_freed_on_c": round(bytes_freed / (1024 * 1024), 2),
        "destination": str(dest_root),
    }
    if files_moved or bytes_freed:
        log.info("Boot storage maintenance completed: %s", summary)
    return summary


def append_benchmark(session):
    """Serialize recorder writes within the single-instance desktop process."""
    with _BENCHMARK_LOCK, benchmark_file_lock():
        sessions = load_benchmarks()
        sessions.insert(0, _compact_index_session(session))
        sessions = _archive_excess_benchmarks(sessions)
        return save_benchmarks(sessions)



@contextmanager
def benchmark_file_lock():
    """Coordinate the desktop and its controller without discarding history."""
    BENCHMARKS_FILE.parent.mkdir(parents=True, exist_ok=True)
    with BENCHMARKS_FILE.with_suffix('.lock').open('a+b') as stream:
        if os.name != 'nt':
            yield
            return
        import msvcrt
        if stream.seek(0, 2) == 0:
            stream.write(b'0'); stream.flush()
        deadline = time.monotonic() + 5
        while True:
            stream.seek(0)
            try:
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(.05)
        try:
            yield
        finally:
            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)


def _migrate(path):
    # Preserve the legacy file and copy only when the new user-data file is absent.
    if path.parent != DATA_DIR or path.exists():
        return
    legacy = Path(__file__).resolve().parent.parent / path.name
    if legacy.is_file():
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        shutil.copy2(legacy, path)


def _atomic_write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent, delete=False) as stream:
            temporary = stream.name
            json.dump(value, stream, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        for attempt in range(5):
            try:
                os.replace(temporary, path)
                break
            except PermissionError:
                if attempt == 4:
                    raise
                time.sleep(0.015 * (attempt + 1))
    finally:
        if temporary and os.path.exists(temporary):
            try:
                os.unlink(temporary)
            except OSError:
                pass

DEFAULT_SETTINGS: Dict[str, Any] = {
    "target_fps": 60,
    "adaptive_fps_power": False,
    "adaptive_max_gpu_watts": 150.0,
    "adaptive_interval_seconds": 15.0,
    "adaptive_power_step_watts": 5.0,
    "adaptive_smoothness": "Balanced",
    "auto_game_turbo": True,
    "aggressive_paging": False,
    "launcher_pre_flush": False,
    "sustain_background_fps": True,
    "side_display_routing": True,
    "side_display_preference": "auto",
    "side_display_only_when_gaming": True,
    "target_free_ram_gb": 6.5,
    "autostart": True,
    "pinned_paging_pids": [],
    "pinned_paging_names": [
        "chatgpt.exe", "chatgpt classic.exe", "ollama.exe", "llama-server.exe",
        "claude.exe", "codex.exe", "cursor.exe", "kiro.exe", "quick-look.exe",
        "python.exe", "pythonw.exe", "node.exe", "discord.exe", "moonlight.exe", "sunshine.exe", "steamwebhelper.exe", "brave.exe",
        "chrome.exe", "msedge.exe", "spotify.exe", "slack.exe", "teams.exe",
    ],
    "auto_adapt_game_resolution": True,
    "auto_repair_gmod": True,
    "auto_gmod_incidents": True,
    "auto_recover_reach": True,
    "orientation_profiles": {},
    "media_folders": [],
    "network_candidate_probe": False,
    "network_candidate_address": None,
}


def load_settings() -> Dict[str, Any]:
    """Load settings from JSON with default fallbacks."""
    _migrate(SETTINGS_FILE)
    if not SETTINGS_FILE.exists():
        return dict(DEFAULT_SETTINGS)
    try:
        data = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
        merged = dict(DEFAULT_SETTINGS)
        merged.update(data)
        merged['target_fps'] = validate_target_fps(merged.get('target_fps',60), fallback=60)
        merged["aggressive_paging"] = data.get("aggressive_paging", False)
        merged["launcher_pre_flush"] = data.get("launcher_pre_flush", False)
        return merged
    except Exception as exc:
        log.warning("Could not read settings.json: %s", exc)
        return dict(DEFAULT_SETTINGS)


def save_settings(settings: Dict[str, Any]) -> bool:
    """Save settings to JSON file."""
    try:
        _atomic_write(SETTINGS_FILE, settings)
        return True
    except Exception as exc:
        log.warning("Could not write settings.json: %s", exc)
        return False


def validate_target_fps(value, fallback=None):
    try:
        number = float(value)
        if isinstance(value,bool) or not 10 <= number <= 1000:
            raise ValueError()
        return number
    except (TypeError, ValueError):
        if fallback is not None:
            return fallback
        raise ValueError('FPS target must be a number from 10 to 1000.')


def load_benchmarks() -> list:
    """Load benchmark sessions list from JSON."""
    _migrate(BENCHMARKS_FILE)
    if not BENCHMARKS_FILE.exists():
        return []
    try:
        data = json.loads(BENCHMARKS_FILE.read_text(encoding="utf-8"))
        if isinstance(data, list):
            return data
        return []
    except Exception as exc:
        log.warning("Could not read benchmarks.json: %s", exc)
        return []


def save_benchmarks(benchmarks: list) -> bool:
    """Save benchmark sessions list to JSON."""
    try:
        _atomic_write(BENCHMARKS_FILE, benchmarks)
        return True
    except Exception as exc:
        log.warning("Could not write benchmarks.json: %s", exc)
        return False
