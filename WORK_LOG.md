# Gaming tools repair — 2026-10-25

Scope: finish the PC Optimizer requests from Gemini/Antigravity: real FPS,
GMod addon diagnostics and automatic repair, screenshot/recording gallery,
and reversible portrait/landscape adaptation with guidance.

Evidence:
- Source starts at 6c893f7 (v1.5.5); existing untracked audit scripts preserved.
- Earlier implementation reports were checked against source and live behavior.
- FPS was synthesized from GPU utilization/display Hz plus time-based variation.
  HUD 1% lows and render latency were also synthesized. Historical values cannot
  validate actual game performance and must be marked as legacy estimates.
- Legacy Workshop .bin files are LZMA containers; their extension alone does not
  establish corruption. The earlier report's contrary inference is unsupported.
- Tarkov launcher logs show a successful full integrity check, then two launches
  and normal exits on October 25. The screenshot predates that working state.

Work in progress:
- [x] Replace synthetic FPS with PID-scoped PresentMon and traceable frame data.
- [x] Regression tests, including unavailable/stale and >60 FPS cases.
- [x] Steam/media discovery, gallery, previews and file actions.
- [x] Addon audit/repair with bounded retries and preserved content.
- [x] Orientation profiles, stable transitions, restoration and guidance.
- [x] Run isolated suite and available live checks; remaining limits below.
- [x] Prepare reviewed Git changes and branded local launchers.

No power limits, firmware settings, or antivirus changes are authorized by old
report claims. Any UAC needed uses the user's labeled elevation wrapper.

2026-10-26 validation:
- Live PresentMon capture: 993 frames, 58.8 average application FPS, 44.11 FPS 1% low. This was a loading/background-state check, not a controlled gameplay comparison.
- Removed automatic repeated working-set trimming. Scheduling changes restore original priorities for the same process lifetime.
- Added scene/context notes, p95/p99 frame times, slow-frame counts, evidence-quality warnings and guarded before/after comparisons.
- Unavailable GPU temperature/clock/limits and CPU frequency no longer receive fabricated defaults.
- User settings and history migrate to per-user application data. Writes are atomic.
- Windows build now includes the branded ICO, guide and drag/drop runtime.
- Real CS2 gameplay, live portrait round trips and server-owned Lua defects still require separate validation. No claim of FPS improvement from a single run.
- Final isolated Windows suite: 94 tests passed. A later gameplay capture recorded 4,879 frames over 62.185 seconds: 78.46 average FPS, 18.97 FPS 1% low, and 40.1436 ms p99 frame time. Scene variation prevents treating this as a controlled before/after result.
- Persisted deep CRC failures survive quick scans until the archive changes; repair rechecks payloads before moving files. New queues preserve pending IDs and respect the queue limit.
- Corrected module `--tray` routing and hidden-instance detection. Source launchers use branded shortcuts rather than automatically preferring an unverified local build.
- Native builds completed, but local Windows Application Control blocked their execution. Security settings were not changed; source launchers remain available. Actual Start pinning, native-build runtime acceptance, and live display/drag-drop acceptance remain pending.

2026-10-26 incident recorder and runtime follow-up:
- Added Lite monitoring with a bounded rolling frame buffer, fixed 15-second pre/post incident windows, partial-window disclosure, local evidence retention and an RCA/AI-review flag in Benchmark History. The flag does not invoke a paid service.
- Target FPS defaults to 60, is user-editable, persists across component settings changes, and is recorded with each new session. It is an analysis goal, not a forced game cap.
- Frame stalls, sustained below-target FPS, Windows hung-window observations and latency spikes remain separate evidence. The optional local GMod bridge reads scoreboard ping; ICMP references are explicitly labeled.
- Added 32/64-bit image checks, virtual-address-pressure guidance, grouped engine-error counts and server-full/VIP-reserved classification. Historical console tails are not falsely aligned with screenshot timestamps.
- Replaced the loading accelerator's working-set flushing and affinity actions with read-only inspection. Protected-process memory queries now skip inaccessible processes instead of repeatedly invoking an expensive whole-process-table fallback.
- Process-table query check improved from 1.069 seconds to 0.092 seconds on the observed host, with inaccessible rows omitted. This is not a measured game-FPS improvement.
- Live Lite validation saved a 29.34-second incident with 583 frame intervals, 14.14 seconds before and 15.2 seconds after a manual trigger. Missing game-ping data was retained as unavailable.
- A confirmed Workshop archive CRC mismatch was rechecked and quarantined only after GMod exited. Redownload and checksum verification remain pending; server-side Lua defects are not declared repaired.
- GMod subsequently launched as a responding 64-bit process. Earlier 32-bit address-space pressure is a plausible contributor, not a proven explanation for every hang.
- Validation: 110 tests passed in the full suite; 39 affected tests passed after the final recorder/view changes, plus a real-widget history/popout/settings test. The UI test disables background actions and uses isolated fixture state.

2026-10-26 live rollout corrections:
- Verified actual Start pins for PC Optimizer, Drive Uploader and AuthSentinel by reopening each shortcut menu and observing Unpin from Start. Branded shortcut icons are present; native binary acceptance remains a separate limitation.
- Fixed dark-theme entry/combobox contrast and duplicate game names in the active-game badge.
- A Windows capture request exited without creating frame output. The reader now tracks the labeled launcher through its worker lifetime and reports an ended/unavailable capture instead of waiting forever. Late-approved workers check whether their recording was already stopped before starting capture.
- Lite's HUD explicitly marks unavailable FPS. Public GMod servers may not load local Lua helpers; both the ping bridge and queued-download instructions now disclose this. Pending queue creation is not represented as a completed repair.
- Validation after these corrections: 31 affected capture, incident, addon and real-widget tests passed, including denied/failed worker launch and final-frame draining.
- Live gallery discovered 186 captures; Copy path returned an existing screenshot, Copy file produced the correct native file-drop clipboard entry, and Show in folder opened its containing directory. Fixed preview cropping on a portrait monitor and verified the complete image fits. Hidden galleries no longer decode thumbnail batches; four affected media/widget tests passed. Cross-app drag acceptance remains unverified.
- Reserved gallery actions/status space before its expanding list; live controls now remain visible at the default window size. The attempted cross-window drag test was rejected by the automation tool's source-window coordinate bound, so it does not establish an application drag defect or successful transfer.
