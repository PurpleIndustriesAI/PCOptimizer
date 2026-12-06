# PcOptWatch (`pcopt-watch`)

Native Win32 always-on watcher for PC Optimizer. One tiny EcoQoS-friendly binary
replaces the always-on Python watcher threads so a console flash is hidden before
a frame leaks and the resident footprint is a few hundred KB instead of a pythonw
interpreter per watch.

## Watchers

| Watcher | Mechanism | Log file (shared with Python app) | Status |
|---|---|---|---|
| guard | WinEvent hook (EVENT_OBJECT_SHOW, EVENT_SYSTEM_FOREGROUND) | `terminal-guard.jsonl` | implemented |
| sound | hidden WM_DEVICECHANGE window | `sound-events.jsonl` | implemented |
| audio (beeps) | WASAPI System Sounds peak meter | `sound-events.jsonl` | wired, sampling lands next build |

Every line carries `"source": "native"` so native vs Python output is
distinguishable. The binary shares the Python watchers' named mutexes
(`Local\PCOptimizerTerminalGuard`, `Local\PCOptimizerSoundEvents`,
`Local\PCOptimizerBeepWatch`), so whichever process starts first owns each
watcher and the other quietly no-ops. No duplicated work.

## Build (run only when NO game is running)

```
cargo build --release
```

Output: `target\release\pcopt-watch.exe`. First build compiles the `windows`
crate (one-time, CPU-heavy) so it must not run while a game is active or RAM is
tight. Honor the PC Optimizer game gate before building.

## Validate

1. `pcopt-watch.exe` (hidden, no console).
2. Flash check: `cmd /c "echo hi"` from automation -> a line with
   `"action": "hide"` appears in `%LOCALAPPDATA%\PCOptimizer\terminal-guard.jsonl`.
3. Bare shell check: open `cmd.exe` by hand -> `"action": "leave_visible_logged"`
   (your terminal is NOT hidden).
4. Device check: unplug/replug a USB device -> `device_removed` / `device_arrived`
   lines in `sound-events.jsonl`.

## Integration

The Python controller and tray prefer this binary when present: if
`pcopt-watch.exe` is found it is launched (hidden) and the Python
`TerminalGuardWatch` / `SoundEventWatch` see the mutex already held and no-op.
If the binary is absent the Python watchers run as before. This keeps the app
fully functional with or without the native build.

## Status

Source complete and build-ready. The build and live validation are deferred
until no game is running (owner rule: never compete with games).
