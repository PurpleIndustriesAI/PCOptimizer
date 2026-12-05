# Game loading and storage diagnosis

Optimizer now correlates a game becoming unresponsive with storage delays and current GMod Workshop activity. This helps distinguish a loading stall from CPU pressure. It does not claim to repair every engine or addon fault.

## Installation and use

The loading observer integrates with the existing GameHealth monitor in the installed 1.6.9 runtime. The source module is loading_diagnostics.py. The reproducible runtime patch is runtime_patches/loading_diagnostics.patch. Apply that patch only to a matching game_health.py baseline after review, test the candidate, and restart Optimizer. Do not replace a newer installed package with this older source checkout.

The existing game health status shows a storage candidate during sustained unresponsiveness. In Addons & Display, choose Open loading and hang evidence. Reports are saved below the application data directory in game-health/latest.json, latest.md and latest.html. The HTML guide works offline. These reports are local files, not hosted web pages.

## What the evidence means

A storage candidate requires at least 100 ms read or write latency and either 90 percent busy time or a queue of two operations, on the volume containing the detected game executable. Workshop correlation additionally requires a current request or active phase within 120 seconds of that pressure sample. A completed download alone does not establish current transfer activity. Root cause analysis means comparing evidence to explain a failure; correlation is a candidate explanation, not proof of the internal engine operation.

The observer reads at most two 256 KiB Steam log tails per sample and reuses unchanged files. It rejects records older than ten minutes and future timestamps. Only timestamped, allowlisted app 4000 activity is retained. Hang records retain at most 48 samples and 20 incident slots. CPU and process I/O evidence now stays with the disk measurements. Process I/O also includes network and device operations, so it is not automatically labeled disk writing.

## Mitigation and rollback

Steam Settings > Downloads provides a download speed limit. A conservative limit can reduce transfer bursts when storage or network contention is observed. It also slows downloads and does not cap all decompression or filesystem writes. Record the previous setting and reverse it through Steam Settings if it does not help. Ordinary background download pauses do not prove that game requested Workshop content will stop.

Allow required content to complete. Do not automatically kill the game, clear caches, disable Workshop, run filesystem repair, or verify files while a game is loading. A filesystem warning requires separate maintenance planning, verified backups and checking whether a pagefile or active application holds the volume. This update does not schedule such maintenance.

## Validation and security

The source selection passed 38 tests and the installed candidate passed four integration tests. Coverage includes stale and future evidence, other game logs, completed jobs, wrong volumes, invalid counters, bounded cache reads, log rotation, HTML escaping, hang recovery, retention and report write failure. One initial collection command named a missing test file; corrected selection passed.

No injection, game memory access, input automation, privilege elevation, arbitrary console commands or new remote service is introduced. Reports contain local diagnostic process names and identifiers; review them before sharing. HTML escapes evidence and loads no external scripts, fonts or images. No FPS gain or permanent freeze elimination is established by these tests.

## References

Steam download settings: https://help.steampowered.com/en/faqs/view/163C-7C89-406E-2F63

Steam download pause behavior: https://help.steampowered.com/en/faqs/view/4F9E-6328-E9B8-47F9

Facepunch Workshop downloads: https://wiki.facepunch.com/gmod/steamworks.DownloadUGC
