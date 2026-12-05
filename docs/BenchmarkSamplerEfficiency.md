# Benchmark sampler efficiency

Remove duplicate sensor work while preserving real frame measurements and explicit unknown values.

## What changed

The benchmark sampler now uses CPU and GPU clocks from the telemetry sample it already collected. It no longer launches an extra NVIDIA clock query or repeats the CPU frequency query for the same sample. The driver value remains an observed clock, and the Windows CPU value is not relabeled as an effective boost clock.

Invalid clocks, including missing data, zero, negative values, booleans, text, NaN and infinity, remain unavailable. The sampler does not create an expensive fallback process just to replace an unknown value.

A local five call measurement of the removed NVIDIA query took 78.52, 77.94, 76.70, 76.34 and 92.84 ms. Median duration was 77.94 ms. Removing this call saves that operation from each sample; it does not make total sampling free or prove a corresponding CPU usage or FPS improvement.

## Install and validate

The running package and this older checkout differ. Preserve the installed benchmark.py before changing it. runtime_patches/benchmark_clock_sampling.patch records the targeted change for the newer installed baseline. Run git apply --check against the matching package and stop if it does not match. Do not overwrite the entire installed app with this checkout.

Reload Optimizer after installing the checked change. The game can remain running. No new setting or administrator permission is needed for this sampler change. Starting a PresentMon capture may still require the existing labeled approval worker.

21 focused source tests passed. Eight sampling checks also passed against the newer installed candidate. They exercise the full sample function with unexpected driver and CPU queries rejected, preserve measured frames and memory values, and verify unknown clock handling. Test data directories are now isolated and the widget test cannot start the live app connection listener.

Command: python -m pytest tests/test_benchmark_sampling.py tests/test_frame_capture.py tests/test_benchmark_diagnostics.py tests/test_benchmark_views.py -q

## Actual capture verification

A first diagnostic captured 11,491 frames, 95.01 average FPS, 23.71 FPS one percent low, 23.45 ms p99 frame time, 15 frames over 50 ms and a 466.11 ms maximum interval. A later sampler verification captured 9,270 frames, 119.49 average FPS, 76.54 FPS one percent low, 11.59 ms p99, no frames over 50 ms and a 23.56 ms maximum interval.

These were different live gameplay intervals. They are diagnostic observations, not a controlled comparison. The later interval had different CPU load. Do not call the FPS difference an optimization gain.

The later capture retained 38 hardware samples and current clock values. Its median whole sampling duration was 235 ms, including telemetry and concurrent network probes. The game process stayed alive. Both sessions were saved in benchmark history, with comparison metadata explicitly marked uncontrolled.

## Meaning and limits

FPS here means application presentation events on the busiest swap chain, including dropped presents. One percent low is 1000 divided by the mean of the slowest one percent of frame intervals. p99 is the interval below which 99 percent of frames fell. A high average can conceal isolated long frames.

The fix changes measurement overhead only. It does not change power limits, affinity, game scripts, graphics settings, security software or the network route. A busy game thread can coexist with spare total CPU capacity. The exact internal cause of the long hitches was not established.

No paid service was enabled. Expected additional service charges from this local repair: none. Actual billing was not queried. Source is saved locally and no public publication is claimed.
