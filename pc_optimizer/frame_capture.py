"""Per-process presentation timing from PresentMon, never a utilization estimate.

FPS means application presents, including dropped presents, not display refresh
or generated/displayed FPS. The busiest swap chain is reported separately; its
frame intervals are never mixed with launcher/overlay or secondary chains.
"""
from array import array
from collections import defaultdict, deque
import csv
from contextlib import nullcontext
import logging
import math
import os
from pathlib import Path
import shutil
import subprocess
import sys
import threading
import time
import uuid

SOURCE = "PresentMon / MsBetweenPresents"
log = logging.getLogger(__name__)


def decode_capture_log(data):
    """PresentMon can emit UTF16 diagnostics even when CSV uses UTF8."""
    encoding = 'utf-16' if data.startswith((b'\xff\xfe', b'\xfe\xff')) else 'utf-8-sig'
    return data.decode(encoding, errors='replace').strip()


def metric(value, decimals=1):
    return "N/A" if value is None else f"{value:.{decimals}f}"


def frame_statistics(intervals):
    values = [float(x) for x in intervals if math.isfinite(float(x)) and x > 0]
    if not values:
        return dict(avg_fps=None, one_percent_low_fps=None, min_fps=None,
                    max_fps=None, frame_time_ms=None, frame_count=0)
    total = math.fsum(values)
    ordered = sorted(values)
    percentile = lambda p: ordered[min(len(ordered)-1, math.ceil(len(ordered)*p)-1)]
    tail = sorted(values, reverse=True)[:max(1, math.ceil(len(values) * .01))]
    return dict(avg_fps=round(1000 * len(values) / total, 2),
                one_percent_low_fps=round(1000 * len(tail) / math.fsum(tail), 2)
                if len(values) >= 100 else None,
                min_fps=round(1000 / max(values), 2),
                max_fps=round(1000 / min(values), 2),
                frame_time_ms=round(total / len(values), 4), frame_count=len(values),
                frame_time_p95_ms=round(percentile(.95),4),
                frame_time_p99_ms=round(percentile(.99),4),
                max_frame_time_ms=round(max(values),4),
                frames_over_50ms=sum(v>50 for v in values),
                captured_seconds=round(total/1000,3))


def latency_statistics(values):
    """Summarize PresentMon render latency without calling it input to photon latency."""
    measured = [float(value) for value in values if value is not None
                and math.isfinite(float(value)) and float(value) >= 0]
    if not measured:
        return {"render_latency_ms": None, "render_latency_p99_ms": None, "render_latency_sample_count": 0}
    ordered = sorted(measured)
    return {
        "render_latency_ms": round(sum(measured) / len(measured), 4),
        "render_latency_p99_ms": round(ordered[max(0, math.ceil(len(ordered) * .99) - 1)], 4),
        "render_latency_sample_count": len(measured),
        "render_latency_definition": "PresentMon render present latency for the selected swap chain; not click to photon latency",
    }


def presentmon_policy_args(pid: int) -> list[str]:
    """Return the reviewed external capture policy for validation and execution."""
    return [
        "--process_id", str(int(pid)), "--output_stdout", "--no_console_stats",
        "--v1_metrics", "--no_track_input", "--session_name", "PCOptimizer-capture",
        "--terminate_on_proc_exit",
    ]


def find_presentmon():
    configured = os.environ.get("PCOPTIMIZER_PRESENTMON")
    candidates = [Path(configured)] if configured else []
    folder = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "PCOptimizer" / "tools"
    candidates.extend(sorted(folder.glob("PresentMon-*-x64.exe"), reverse=True))
    found = shutil.which("PresentMon.exe")
    if found:
        candidates.append(Path(found))
    return next((str(p.resolve()) for p in candidates if p.is_file()), None)


class FrameCapture:
    def __init__(self, pid, executable=None, output_dir=None, rolling_seconds=None):
        self.pid = pid
        self.executable = executable or find_presentmon()
        if output_dir is None:
            from . import store
            configured_dir = store.load_settings().get('capture_directory')
            if configured_dir and isinstance(configured_dir, str):
                candidate = Path(configured_dir)
                if candidate.is_absolute() and not configured_dir.startswith(('\\\\', '//')):
                    output_dir = candidate
            if output_dir is None:
                output_dir = store.DATA_DIR / "captures"
        self.output_dir = Path(output_dir)
        self.session = "PCOptimizer-" + uuid.uuid4().hex[:12]
        self.raw_path = self.output_dir / (self.session + ".csv")
        self.launcher_log_path = self.raw_path.with_suffix('.launcher.log')
        self.process = None
        self.reader = None
        self.error = "No active game selected" if not pid else "Waiting for frame events"
        self._lock = threading.Lock()
        self._frames = defaultdict(lambda: array("d"))
        self._latency_frames = defaultdict(list)
        self._recent = defaultdict(lambda: deque(maxlen=4096))
        self._latency_recent = defaultdict(lambda: deque(maxlen=4096))
        self._last = {}
        self._stderr = None
        self._elevated = False
        self._launcher = None
        self._launcher_log = None
        self._tail_stop = threading.Event()
        self.rolling_seconds = rolling_seconds
        self._timeline = defaultdict(lambda: deque(maxlen=60000))
        self._latency_timeline = defaultdict(lambda: deque(maxlen=60000))
        self.cleanup_status = None

    def start(self):
        if not self.pid:
            return False
        if sys.platform != "win32" or not self.executable:
            self.error = "PresentMon is unavailable. See docs/GAMING_TOOLS.md for setup."
            return False
        try:
            self.output_dir.mkdir(parents=True, exist_ok=True)
            from .capture_sessions import cleanup_abandoned
            from . import store
            self.cleanup_status = cleanup_abandoned(self.executable, self.output_dir)
            if self.cleanup_status['status'] != 'not_elevated':
                store._atomic_write(self.raw_path.with_suffix('.cleanup.json'), self.cleanup_status)
                log.info('Capture session cleanup: %s', self.cleanup_status)
            self._stderr = self.raw_path.with_suffix(".log").open("w", encoding="utf-8")
            capture_args = presentmon_policy_args(self.pid)
            capture_args[capture_args.index("--session_name") + 1] = self.session
            self.process = subprocess.Popen([
                self.executable, *capture_args,
            ], stdout=subprocess.PIPE, stderr=self._stderr, text=True,
                encoding="utf-8-sig", errors="replace", bufsize=1,
                creationflags=subprocess.CREATE_NO_WINDOW)
            self.reader = threading.Thread(target=self._read, daemon=True, name="FrameCapture")
            self.reader.start()
            return True
        except OSError as exc:
            self.error = str(exc)
            if self._stderr:
                self._stderr.close()
            return False

    def ingest(self, row, now=None):
        """Validate schema, PID and frame interval before accepting an event."""
        row = {k.lower(): v for k, v in row.items() if k}
        try:
            if int(row.get("processid", -1)) != self.pid:
                return False
            interval = float(row["msbetweenpresents"])
            if not math.isfinite(interval) or interval <= 0:
                return False
        except (ValueError, KeyError, TypeError):
            return False
        latency = None
        for field in ("msrenderpresentlatency", "msuntilrendercomplete"):
            try:
                candidate = float(row[field])
                if math.isfinite(candidate) and candidate >= 0:
                    latency = candidate
                    break
            except (ValueError, KeyError, TypeError):
                continue
        chain = row.get("swapchainaddress", "unknown")
        now = time.monotonic() if now is None else now
        with self._lock:
            if self.rolling_seconds:
                stale = [k for k, last in self._last.items() if now-last > self.rolling_seconds]
                for k in stale:
                    for collection in (self._last, self._recent, self._timeline, self._latency_recent, self._latency_timeline):
                        collection.pop(k, None)
                if chain not in self._last and len(self._last) >= 8:
                    oldest = min(self._last, key=self._last.get)
                    for collection in (self._last, self._recent, self._timeline, self._latency_recent, self._latency_timeline):
                        collection.pop(oldest, None)
            if self.rolling_seconds is None:
                self._frames[chain].append(interval)
                self._latency_frames[chain].append(latency)
            self._timeline[chain].append((now, interval))
            self._latency_timeline[chain].append((now, latency))
            cutoff = self.rolling_seconds or 45
            while self._timeline[chain] and now - self._timeline[chain][0][0] > cutoff:
                self._timeline[chain].popleft()
                self._latency_timeline[chain].popleft()
            self._recent[chain].append((now, interval))
            self._latency_recent[chain].append((now, latency))
            self._last[chain] = now
            while self._recent[chain] and now - self._recent[chain][0][0] > 2:
                self._recent[chain].popleft()
                self._latency_recent[chain].popleft()
            self.error = ""
        return True

    def start_elevated(self):
        """Request a labeled, capture-only UAC worker; never elevate the UI."""
        wrapper = Path.home()/'.local/bin/Invoke-LabeledElevation.ps1'
        if not self.pid or not self.executable or not wrapper.is_file():
            self.error = 'Select a running game and install PresentMon plus the labeled elevation helper.'
            return False
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self._elevated = True
        self.stop_path = self.raw_path.with_suffix('.stop')
        self.done_path = self.raw_path.with_suffix('.done')
        log_path = self.raw_path.with_suffix('.log')
        script = self.raw_path.with_suffix('.ps1')
        quote = lambda v: "'" + str(v).replace("'", "''") + "'"
        args = f'--process_id {int(self.pid)} --output_stdout --no_console_stats --v1_metrics --no_track_input --session_name {self.session} --terminate_on_proc_exit --timed 7200 --terminate_after_timed'
        # A bounded spool for Lite mode; the reader detects truncation and reloads the header.
        rollover = ('if ($stream.Position -gt 8MB) { $writer.Flush(); $stream.SetLength(0); $stream.Position=0; $writer.WriteLine($csvHeader) }; ' if self.rolling_seconds else '')
        script.write_text(
            'param([string]$RequestedBy)\n'
            f'$RequestedBy | Out-File -LiteralPath {quote(log_path)} -Encoding utf8\n'
            "$ErrorActionPreference = 'Stop'\ntry {\n"
            f'if (Test-Path -LiteralPath {quote(self.stop_path)}) {{ return }}\n'
            '$startInfo = New-Object System.Diagnostics.ProcessStartInfo\n'
            f'$startInfo.FileName = {quote(self.executable)}\n$startInfo.Arguments = {quote(args)}\n'
            '$startInfo.UseShellExecute = $false\n$startInfo.CreateNoWindow = $true\n'
            '$startInfo.RedirectStandardOutput = $true\n$startInfo.RedirectStandardError = $true\n'
            '$captureProcess = New-Object System.Diagnostics.Process\n$captureProcess.StartInfo = $startInfo\n'
            f'$stream = [IO.File]::Open({quote(self.raw_path)}, [IO.FileMode]::CreateNew, [IO.FileAccess]::Write, [IO.FileShare]::ReadWrite)\n'
            '$writer = [IO.StreamWriter]::new($stream)\n$writer.AutoFlush = $true\n'
            '[void]$captureProcess.Start()\n$errorTask = $captureProcess.StandardError.ReadToEndAsync()\n'
            '$lineTask = $captureProcess.StandardOutput.ReadLineAsync()\n$stopping = $false\n$csvHeader = $null\n'
            'while ($true) {\n'
            '  if ($lineTask.Wait(100)) { $line = $lineTask.Result; if ($null -eq $line) { break }; if ($line -match "ProcessID") { $csvHeader=$line }; '+rollover+'$writer.WriteLine($line); $lineTask = $captureProcess.StandardOutput.ReadLineAsync() }\n'
            f'  if (-not $stopping -and (Test-Path -LiteralPath {quote(self.stop_path)})) {{ $stopping = $true; & {quote(self.executable)} --session_name {quote(self.session)} --terminate_existing_session | Out-Null }}\n'
            '}\n$captureProcess.WaitForExit()\n'
            f'$errorTask.Result | Out-File -LiteralPath {quote(self.raw_path.with_suffix(".stderr.log"))} -Encoding utf8\n'
            f'}} catch {{ $_ | Out-File -LiteralPath {quote(log_path)} -Append }} finally {{ if ($writer) {{ $writer.Dispose() }}; if ($captureProcess -and -not $captureProcess.HasExited) {{ $captureProcess.Kill() }}; "done" | Set-Content -LiteralPath {quote(self.done_path)} }}\n', encoding='utf-8-sig')
        self.error = 'Waiting for labeled Windows approval / frame events'
        try:
            self.launcher_log_path = self.raw_path.with_suffix('.launcher.log')
            self._launcher_log = self.launcher_log_path.open('w', encoding='utf-8')
            log.info('Requesting labeled elevation for frame capture PID %s; request log=%s', self.pid, self.launcher_log_path)
            # Waiting keeps the launcher alive for the worker lifetime, so a denied
            # request cannot leave the reader reporting "waiting" indefinitely.
            self._launcher = subprocess.Popen([
                'powershell.exe', '-NoProfile', '-File', str(wrapper), '-App', 'Codex',
                '-Session', 'PC Optimizer gaming repairs', '-Reason',
                f'Measure actual game FPS for PID {self.pid} using PresentMon ETW events',
                '-Script', str(script), '-Wait'], stdout=self._launcher_log,
                stderr=subprocess.STDOUT, creationflags=subprocess.CREATE_NO_WINDOW)
        except OSError as exc:
            self.error = f'Could not request the Windows capture worker: {exc}'
            if self._launcher_log:
                self._launcher_log.close()
            return False
        self.reader = threading.Thread(target=self._tail, daemon=True, name='ElevatedFrameReader')
        self.reader.start()
        return True

    def _tail(self):
        header, offset, partial = None, 0, ''
        while not self._tail_stop.wait(.2):
            try:
                if self.raw_path.stat().st_size < offset:
                    header, offset, partial = None, 0, ''
                with self.raw_path.open(encoding='utf-8-sig', errors='replace') as f:
                    f.seek(offset); text = f.read(); offset = f.tell()
                lines = (partial + text).split('\n'); partial = lines.pop()
                for line in lines:
                    fields = next(csv.reader([line]))
                    if header is None:
                        if 'ProcessID' in fields:
                            header = fields
                    else:
                        self.ingest(dict(zip(header, fields)))
            except (FileNotFoundError, PermissionError):
                pass
            if self.done_path.exists():
                self.error = 'Capture ended; restart Lite to resume frame detection.' if self._timeline else 'Capture ended without frames; inspect the capture log.'
                break
            if self._launcher is not None and self._launcher.poll() is not None:
                self.error = ('Capture worker exited; restart Lite to resume frame detection.'
                              if self._timeline else
                              'Windows capture worker did not start or exited without frames; '
                              f'Approval may have been canceled. Request log: {self.launcher_log_path}')
                if not self._timeline:
                    log.error('Frame capture elevation ended without frames: %s', self.error)
                break

    def _read(self):
        try:
            # Rolling capture keeps frames in bounded memory. Only incidents go to disk.
            sink = nullcontext(None) if self.rolling_seconds else self.raw_path.open("w", encoding="utf-8", newline="")
            with sink as raw:
                header = None
                for line in self.process.stdout:
                    if raw is not None:
                        raw.write(line)
                        raw.flush()
                    fields = next(csv.reader([line]))
                    if header is None:
                        if "ProcessID" in fields and any(x.lower() == "msbetweenpresents" for x in fields):
                            header = fields
                        continue
                    self.ingest(dict(zip(header, fields)))
            code = self.process.wait()
            if code:
                self.error = f"PresentMon exited ({code}); see {self.raw_path.with_suffix('.log')}"
                try:
                    detail = decode_capture_log(self.raw_path.with_suffix('.log').read_bytes())
                except OSError:
                    detail = ''
                log.error("PresentMon PID %s exited %s. %s %s", self.pid, code, self.error, detail[-2000:])
            else:
                log.info("PresentMon capture ended normally for PID %s", self.pid)
        except Exception as exc:
            self.error = f"Frame capture failed: {exc}"
            log.exception("Frame capture failed for PID %s", self.pid)

    def snapshot(self, live=False, now=None):
        now = time.monotonic() if now is None else now
        with self._lock:
            source = self._timeline if self.rolling_seconds else self._frames
            if live:
                counts = {k:sum(now-t <= 2 for t,_ in rows) for k,rows in self._recent.items()}
                chain = max(counts,key=counts.get,default=None)
            else:
                chain = max(source, key=lambda k: len(source[k]), default=None)
            age = now - self._last.get(chain, 0)
            if live:
                values = [v for t, v in self._recent.get(chain, []) if now - t <= 2] if age <= 3 else []
                latencies = [v for t, v in self._latency_recent.get(chain, []) if now - t <= 2] if age <= 3 else []
            elif self.rolling_seconds:
                values = [v for t, v in self._timeline.get(chain, []) if now-t <= self.rolling_seconds]
                latencies = [v for t, v in self._latency_timeline.get(chain, []) if now-t <= self.rolling_seconds]
            else:
                values = list(self._frames[chain]) if chain is not None else []
                latencies = list(self._latency_frames[chain]) if chain is not None else []
            result = frame_statistics(values)
            result.update(latency_statistics(latencies))
            result['last_frame_age_seconds'] = max(0, age) if chain in self._last else None
        result.update(fps_source=SOURCE if values else "unavailable", fps_status=(
            "measured" if values else self.error or "No recent frame events"),
            swap_chain=chain, capture_pid=self.pid, raw_frame_file=str(self.raw_path),
            fps_definition="Application presents; busiest swap chain; includes dropped presents",
            low_definition="1000 / mean of slowest ceil(1%) frame intervals; needs 100 frames")
        result['trace_cleanup'] = self.cleanup_status
        return result

    def is_running(self):
        if self._elevated:
            return bool(self.reader and self.reader.is_alive() and not self.done_path.exists())
        return bool(self.process and self.process.poll() is None)

    def timeline(self, start, end):
        """One swap chain only. Times are reader receipt monotonic times, not display times."""
        with self._lock:
            chains = {k: [(t, v) for t, v in rows if start <= t <= end]
                      for k, rows in self._timeline.items()}
            chain = max(chains, key=lambda k: len(chains[k]), default=None)
            return chain, chains.get(chain, [])

    def stop(self):
        if self._elevated:
            self.stop_path.touch()
            if self.reader:
                self.reader.join(timeout=7)
            self._tail_stop.set()
            if self.reader:
                self.reader.join(timeout=1)
            if self._launcher_log:
                self._launcher_log.close()
            return
        if self.process and self.process.poll() is None:
            try:
                subprocess.run([self.executable, "--session_name", self.session,
                                "--terminate_existing_session"], capture_output=True,
                               timeout=5, creationflags=subprocess.CREATE_NO_WINDOW)
                self.process.wait(timeout=5)
            except (OSError, subprocess.TimeoutExpired):
                self.process.terminate()
                self.process.wait(timeout=3)
        if self.reader:
            self.reader.join(timeout=3)
        if self.process and self.process.stdout:
            self.process.stdout.close()
        if self._stderr:
            self._stderr.close()


def normalize_session(session):
    """Keep old records intact on disk but never present estimates as measurements."""
    s = dict(session)
    if "fps_source" not in s:
        s["legacy_estimated_fps"] = {k: s.get(k) for k in
                                     ("avg_fps", "one_percent_low_fps", "min_fps", "max_fps")}
        for key in s["legacy_estimated_fps"]:
            s[key] = None
        s["fps_source"] = "legacy estimate (invalid for benchmarking)"
        s["fps_status"] = "Re-record with PresentMon. Old FPS was synthesized from GPU utilization."
        s["samples"] = [dict(x, fps=None, frame_time_ms=None, fps_source="legacy estimate") for x in s.get("samples", [])]
    return s
