# Automatic storage observations and guarded maintenance

Disk Safety checks Windows volume status in the background, records problems, and prepares repair prerequisites. It never silently dismounts a drive or restarts Windows. A reported hardware health value does not prove that the filesystem is healthy.

## Install and open

Use a validated Windows PC Optimizer release. Open Disk Safety beside the other diagnostic tabs. The source checkout must include disk_ui.py, disk_tools.py, disk_maintenance.py and disk_elevation.py. The native storage commands require Windows PowerShell. Administrative actions additionally require the supported AuthSentinel reporting helper. Do not overwrite a newer installed package with an older checkout.

## Automatic behavior

The first storage observation starts shortly after startup. If another disk query is busy, it retries after five seconds. Further observations run every five minutes. Queries run away from the window event loop so the dashboard remains usable. Open automatic storage report shows the current local evidence.

| Step | Behavior | Meaning |
| :--- | :--- | :--- |
| Observe | Read volume identity, filesystem health and pagefile locations | No repair or elevation |
| Record | Save latest.json, latest.md and latest.html with up to 20 transition slots | Health is an observation, never proof of repair |
| Prepare | List active game, pagefile, system volume, app location and backup blockers | Unknown information blocks repair |
| Request | After explicit confirmation, report the app, session and reason through AuthSentinel | Windows approval remains required |
| Verify | Read the matching worker result and inspect fresh health | Missing or timed out results remain unconfirmed |

## Scan and repair

Online scan requests plain CHKDSK without repair switches. The NTFS specific /scan switch is not used for exFAT. An access denial does not establish its cause. Filesystem repair uses /f only after an explicit repair request, a declared verified backup, no active game, and fresh volume checks. Active pagefiles, the Windows volume and the running Optimizer volume block repair. The elevated worker rechecks volume identity and pagefiles. It does not answer prompts to force a dismount, schedule a reboot or discard lost allocation chains. A repair is never killed merely because a timer expires. If the request times out, inspect its result before any retry.

## Limits and recovery

A repair can change filesystem metadata and cannot guarantee that all files stay unchanged. Backup confirmation is a user declaration, not an independent checksum verification. A backup on the affected drive does not protect against failure of that drive. Offline maintenance of an active pagefile volume requires a separate maintenance plan and verified backup. This panel does not automate that plan. The File Recovery button opens official Microsoft instructions and does not start recovery.

## Crystal tools

Only discovered Crystal tools with a valid expected vendor signature can launch. The signature is checked again in the labeled worker. SMART reports use a fresh folder and reject missing, oversized or stale output. Disk benchmarks need confirmation and are blocked while a game is active or game activity is unknown. Installing or opening the tool is not proof of disk health.

## Security and privacy

Administrative requests use Invoke-LabeledElevation.ps1, which records the requesting app, session and reason with AuthSentinel before showing UAC. A missing helper prevents elevation. The request script is locked against replacement while the request is pending. The declared reason does not independently prove which operating system process requested approval. No game memory reading, injection or anti cheat bypass is added. Local diagnostics can contain paths and device identifiers. Review and redact them before sharing. No cloud upload is performed by this watcher.

## Validation

Focused maintenance checks cover invalid drive inputs, script integrity, missing helper, missing result, timeout reporting, pagefile and game guards, storage query failure, stale SMART output, native widget status and the automatic retry timer. Thirty focused checks including the app tab passed in the source checkout. The installed candidate passed all 29 maintenance checks, and the app tab passed in a separate fresh process. Repeated creation of the Windows Tk toolkit in a single test process intermittently failed to load its library; that environment issue remains documented.

## Run the checks

Tests use temporary settings and simulated privileged actions. Do not run unrestricted disk writes or change power and display settings simply to claim complete coverage. Physical repair and restoration require separate real validation.

```powershell
python -m pytest tests/test_disk_maintenance.py -q
python -m pytest tests/test_benchmark_views.py -q
```

[Microsoft CHKDSK command reference](https://learn.microsoft.com/en-us/windows-server/administration/windows-commands/chkdsk?tabs=powershell)

[Microsoft Repair Volume reference](https://learn.microsoft.com/en-us/powershell/module/storage/repair-volume?view=windowsserver2025-ps)
