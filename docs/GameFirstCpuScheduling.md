# Game CPU scheduling

Give the game a verified scheduling advantage while keeping agent applications running normally.

## What changed

While Auto Game Turbo is active and a real game is running, game processes retain AboveNormal CPU priority. Agent applications and recognized GMod browser helpers are capped at Normal. Existing Idle and BelowNormal classes are respected. Memory priority and protected process exclusions remain under the existing controller.

GMod Chromium children with a --type argument no longer count as separate games. This prevents helper restarts from appearing as new game sessions. Unknown process access produces an explicit failure rather than an invented successful adjustment.

The dashboard now transfers game status from its worker through a bounded mailbox. The UI thread consumes the newest snapshot. This corrects the startup error caused by a worker changing Tk widgets before the UI event loop was ready.

<!-- The HTML companion contains the same evidence and its graphic. -->

## Use the installed control

Open CPU & Monitors. In Automatic GMod CPU performance, enable Give games CPU priority over agent apps and game browser helpers. Auto Game Turbo must also be on. The setting is saved as game_first_scheduling and defaults to true.

The status line reports process counts verified by native priority readback, plus failures. A heartbeat older than 20 seconds is shown as stale or unavailable. Counts naturally change as applications start or stop.

Disabling this preference returns to the existing scheduling policy, which boosts agent trees too. When no games remain, that existing policy resumes. Turning Auto Game Turbo off uses its existing original priority restoration. Disabling the preference alone is not equivalent to restoring every application to its original native priority.

## Installation and integration

This checkout predates the running 1.6.9 package and contains unrelated work. Do not replace the installed package wholesale from this tree. The following files record the targeted integration for the newer controller baseline.

Copy game_cpu_policy.py, game_status_mailbox.py and gmod_cpu_ui.py into the package only after preserving its previous versions. Apply runtime_patches/game_first_scheduling.patch to the matching game_booster.py baseline. Apply runtime_patches/game_status_mailbox.patch to the matching app.py baseline. Use git apply --check first and stop if the baseline does not match. Do not force a patch into an unknown version.

The existing CPU view must already host GmodCpuStatus as documented in GmodCpuPerformance.html. The source app contains the mailbox integration too, so do not apply that same patch twice. Compile changed modules, run focused tests, then reload only Optimizer through its normal app lifecycle. No game restart is required for scheduling changes. No new administrator operation is introduced.

## Validation

87 focused tests passed in 2.18 seconds. Coverage includes game precedence, helper classification, preserving lower native priorities, unknown priority rejection, stale status, worker status coalescing, game exit delivery, existing GMod CPU preference, core guard and content repair.

The real controller policy was switched off and back on. The sampled agent changed from AboveNormal to Normal while GMod stayed AboveNormal, with the same game process and all 12 logical processors available. The enabled policy reported 140 agent processes, two game browser helpers and zero failures during that check.

A withdrawn CPU panel constructed successfully using the installed package and live status. Its timer was active. Visual layout inspection was not performed during gameplay. The startup callback error was absent after the mailbox repair. This is focused verification, not a certification of all application features.

Run: python -m pytest tests/test_game_cpu_policy.py tests/test_game_status_mailbox.py tests/test_gmod_cpu.py tests/test_cpu_game_profile.py tests/test_game_core_guard.py tests/test_gmod_repair.py tests/test_gmod_watch.py -q

## Security and performance limits

The change uses the existing Windows priority APIs. It does not inject into the game, access its memory, change game scripts, force affinity, disable security software, or raise CPU and GPU power limits. Process creation identity and restoration remain with the existing controller.

This can reduce competition when runnable work competes for CPU time. It cannot parallelize a serial game thread, repair server scripts, remove network delay or guarantee higher FPS. A busy game thread with spare total CPU capacity suggests concentrated game work, not proof of a power shortage.

The two gameplay samples were different scenes and loads, so they are not a valid performance comparison. Use a repeatable scene and measured frame times to assess an FPS change. CPU temperature was unavailable, and the Windows performance limit counter alone does not prove the absence of every thermal or hardware limit.

Microsoft documents that Windows schedules by priority and cautions against indiscriminate high priorities. Reference: https://learn.microsoft.com/en-us/windows/win32/procthread/scheduling-priorities

No paid service was enabled. Expected additional service charges from these local changes: none. Actual account billing was not queried. The update is saved locally; no public publication is claimed.

<!-- The HTML companion contains the same evidence and its graphic. -->
