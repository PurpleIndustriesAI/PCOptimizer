"""A/B benchmark: stock power plan versus the game-time CPU profile.

Measures what the profile is meant to change, on this machine, with nothing else
assumed:

* frame bursts: a fixed amount of work started every 16.7 ms (a 60 fps frame
  cadence with idle gaps, like a game main thread). Reported as completion time
  p50 / p99 / worst. Clock ramp-up and parking show up here.
* single-thread throughput: one core flat out for a fixed amount of work.
* all-thread throughput: one worker process per logical CPU.
* CPU package power from RAPL (Energy Meter counters), average and peak, so a
  win is never bought with a higher power peak.

Rounds alternate A, B, A, B so drift (temperature, background work) hits both.
The run stops if a game starts. Results go to
%LOCALAPPDATA%\\PCOptimizer\\benchmarks\\cpu-profile-<time>.json.

    python -m pc_optimizer.cpu_profile_bench [--rounds 3]
"""
import argparse
import json
import multiprocessing as mp
import statistics
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

import psutil

from . import store
from .cpu_game_profile import CpuGameProfile

FRAME_S = 1 / 60
FRAMES = 360
RESULTS = store.DATA_DIR / "benchmarks"
GAME_NAMES = {"gmod.exe", "hl2.exe", "cs2.exe", "valorant-win64-shipping.exe"}


def spin(n: int) -> int:
    acc = 0
    for i in range(n):
        acc = (acc * 31 + i) & 0xFFFFFFFF
    return acc


def calibrate(target_s: float = 0.003) -> int:
    """Iterations that take about target_s at full clock (best of several warm runs)."""
    n = 20000
    spin(2_000_000)
    while True:
        best = min(_timed(spin, n) for _ in range(5))
        if best >= target_s / 4:
            return max(1, int(n * target_s / best))
        n *= 2


def _timed(fn, *args) -> float:
    t0 = time.perf_counter()
    fn(*args)
    return time.perf_counter() - t0


def frame_bursts(n_iter: int, frames: int = FRAMES) -> dict:
    durations = []
    next_start = time.perf_counter()
    for _ in range(frames):
        while time.perf_counter() < next_start:
            time.sleep(0.0005)
        durations.append(_timed(spin, n_iter) * 1000)
        next_start += FRAME_S
    durations.sort()
    return {"p50_ms": round(statistics.median(durations), 3),
            "p99_ms": round(durations[int(len(durations) * 0.99) - 1], 3),
            "worst_ms": round(durations[-1], 3)}


def single_thread(n_iter: int) -> dict:
    return {"seconds": round(_timed(spin, n_iter * 400), 3)}


def all_threads(n_iter: int, pool) -> dict:
    t0 = time.perf_counter()
    pool.map(spin, [n_iter * 150] * psutil.cpu_count())
    return {"seconds": round(time.perf_counter() - t0, 3)}


class PackagePower:
    """Samples RAPL package watts every 100 ms on a thread while a phase runs."""

    def __init__(self):
        from .system_metrics import PdhReader
        self.pdh = PdhReader({"rapl_mw": r"\Energy Meter(*)\Power"})
        self.samples = []
        self._stop = threading.Event()

    def __enter__(self):
        self.samples, self._stop = [], threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        return self

    def _run(self):
        while not self._stop.wait(0.1):
            rapl = self.pdh.collect().get("rapl_mw", {})
            pkg = next((v for k, v in rapl.items() if k.endswith("_PKG")), None)
            if pkg is not None:
                self.samples.append(pkg / 1000)

    def __exit__(self, *exc):
        self._stop.set()
        self._thread.join(1)

    def summary(self) -> dict:
        if not self.samples:
            return {"avg_w": None, "peak_w": None}
        return {"avg_w": round(statistics.mean(self.samples), 1), "peak_w": round(max(self.samples), 1)}


def game_running() -> bool:
    for p in psutil.process_iter(["name"]):
        if (p.info["name"] or "").lower() in GAME_NAMES:
            return True
    return False


def run_variant(name: str, profile: CpuGameProfile, n_iter: int, pool, power: PackagePower) -> dict:
    profile.sync(name == "game_profile")
    time.sleep(2)  # let the power manager settle on the new indexes
    out = {"variant": name, "profile": profile.last_result.get("values")}
    for phase, fn in (("frame_bursts", lambda: frame_bursts(n_iter)),
                      ("single_thread", lambda: single_thread(n_iter)),
                      ("all_threads", lambda: all_threads(n_iter, pool))):
        time.sleep(1.5)  # idle gap, as between game sessions or loads
        with power:
            out[phase] = fn()
        out[phase]["package_power"] = power.summary()
    return out


def summarize(rounds: list) -> dict:
    def med(variant, phase, key):
        vals = [r[phase][key] for r in rounds if r["variant"] == variant]
        return round(statistics.median(vals), 3) if vals else None

    def peak(variant):
        vals = [r[p]["package_power"]["peak_w"] for r in rounds if r["variant"] == variant
                for p in ("frame_bursts", "single_thread", "all_threads") if r[p]["package_power"]["peak_w"]]
        return max(vals) if vals else None

    table = {}
    for variant in ("stock", "game_profile"):
        table[variant] = {"burst_p50_ms": med(variant, "frame_bursts", "p50_ms"),
                          "burst_p99_ms": med(variant, "frame_bursts", "p99_ms"),
                          "burst_worst_ms": med(variant, "frame_bursts", "worst_ms"),
                          "single_thread_s": med(variant, "single_thread", "seconds"),
                          "all_threads_s": med(variant, "all_threads", "seconds"),
                          "package_peak_w": peak(variant)}
    s, g = table["stock"], table["game_profile"]
    table["change_pct"] = {k: round((g[k] - s[k]) / s[k] * 100, 1) for k in s if s[k] and g[k] is not None}
    return table


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--rounds", type=int, default=3)
    args = ap.parse_args(argv)
    if game_running():
        print("A game is running; benchmark not started.")
        return 2
    profile = CpuGameProfile(state_file=store.DATA_DIR / "cpu-game-profile-bench.json")
    profile.recover()
    n_iter = calibrate()
    power = PackagePower()
    rounds, aborted = [], None
    with mp.Pool(psutil.cpu_count()) as pool:
        pool.map(spin, [1000] * psutil.cpu_count())  # start workers before timing
        try:
            for i in range(args.rounds):
                for variant in ("stock", "game_profile"):
                    if game_running():
                        aborted = "a game started"
                        raise KeyboardInterrupt
                    rounds.append(run_variant(variant, profile, n_iter, pool, power))
                    print(f"round {i + 1} {variant}: {json.dumps({k: rounds[-1][k] for k in ('frame_bursts', 'single_thread', 'all_threads')})}", flush=True)
        except KeyboardInterrupt:
            aborted = aborted or "interrupted"
        finally:
            profile.sync(False)
    report = {"recorded_at": datetime.now().isoformat(timespec="seconds"), "calibrated_iterations": n_iter,
              "rounds": rounds, "summary": summarize(rounds) if len(rounds) >= 2 else None, "aborted": aborted,
              "method": __doc__}
    RESULTS.mkdir(parents=True, exist_ok=True)
    out = RESULTS / f"cpu-profile-{datetime.now():%Y%m%d-%H%M%S}.json"
    out.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report["summary"], indent=2))
    print(out)
    return 0 if not aborted else 1


if __name__ == "__main__":
    sys.exit(main())
