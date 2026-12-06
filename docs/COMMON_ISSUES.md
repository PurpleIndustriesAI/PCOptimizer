# PC Optimizer Common Issues and Root Cause Guide

This public reference lists recurring Windows gaming, focus, network, audio, and storage issues diagnosed with PC Optimizer, along with verified root causes and safe fixes. No personal data, account names, hostnames, or hardware serials are included.

## 1. Windows Terminal Flashing and Stealing Focus Every 15 to 20 Minutes

* **Symptom:** A blank or brief Windows Terminal window pops up on the primary gaming display, pulling a fullscreen or borderless game into the background.
* **Root cause:** On Windows 11, when Windows Terminal is the default console host, spawning a background CLI with `subprocess.CREATE_NEW_CONSOLE` and `STARTF_USESHOWWINDOW = SW_HIDE` fails to stay hidden. Windows 11 hands the new console to `WindowsTerminal.exe` (`CASCADIA_HOSTING_WINDOW_CLASS`), which ignores `SW_HIDE` and steals foreground focus.
* **Fix at the source:** Always launch noninteractive background CLI subprocesses with `subprocess.CREATE_NO_WINDOW` plus hidden `STARTUPINFO`, never `CREATE_NEW_CONSOLE`.
* **Defense in depth in PC Optimizer:** `terminal_guard.py` separates observed show events from foreground actions so `EVENT_OBJECT_SHOW` never suppresses `EVENT_SYSTEM_FOREGROUND` milliseconds later, routes `WindowsTerminal.exe` off the primary display, falls back to `SW_MINIMIZE` when Cascadia resists `SW_HIDE`, restores focus to the previous nonterminal window, and logs parent process metadata (`parent_pid`, `parent_process`, `cmdline`) to `terminal-guard.jsonl`.

## 2. Unexplained Windows Error Sounds Without Any Visible Popup

* **Symptom:** A Windows chime or error ding plays during gameplay with no visible dialog box or notification toast.
* **Common causes:**
  1. Hardware USB connect or disconnect resets (`WM_DEVICECHANGE` arrival and removal events).
  2. Background applications or remote desktop audio streams playing an alert chime while unfocused.
  3. Background Windows System Sounds (`MessageBeep`, Critical Stop, or Exclamation) invoked by a hidden or minimized process.
* **Fix in PC Optimizer:** `sound_events.py` monitors both `WM_DEVICECHANGE` and native Windows WASAPI audio sessions (`IAudioSessionManager2` and `IAudioMeterInformation` via ctypes COM with zero external dependencies). Whenever Windows System Sounds or a background application spikes above the peak threshold, PC Optimizer records the source PID, process name, peak level, and active foreground window in `sound-events.jsonl`.

## 3. High Game Ping and Packet Loss During Background Downloads

* **Symptom:** Ping spikes from under 50 ms to 300 ms or over 1500 ms with 20% to 33% packet loss whenever Steam Workshop mods or cloud sync run during gameplay.
* **Root cause:** Unthrottled bulk downloads (for example Steam default or high `DownloadThrottleKbps` limits plus OneDrive sync) saturate uplink queues and trigger bufferbloat, starving small real time game packets.
* **Fix in PC Optimizer:** `download_throttle.py` keeps downloads moving without ever pausing them. It lowers CPU priority (`BELOW_NORMAL_PRIORITY_CLASS`) and Windows I/O priority (`IOPRIO_VERYLOW`) on active bulk launchers and sync agents, and sets a positive adjustable `DownloadThrottleKbps` cap (minimum 250 KB/s, default 2000 KB/s). Users can toggle and tune both the throttle rate and latency alert thresholds live from the CLI (`download-throttle`, `latency-config`), the desktop GUI, or the Command Core sidebar page.

## 4. Steam Game Recording Heavy Disk I/O Spikes and Low System Drive Space

* **Symptom:** Periodic 300+ MB/s disk I/O spikes and frame time hitches during gameplay, alongside shrinking free space on the system drive.
* **Root cause:** Steam Game Recording with `BackgroundRecordMode = 1` continuously writes multi gigabyte rolling video buffers into the default `Steam\userdata\<id>\gamerecordings` folder on the OS drive.
* **Recommended fix:** In Steam Settings under Game Recording, move the recordings directory to a secondary drive with ample free space, or switch from continuous background recording to manual clip capture.

## 5. Application Stutters, Overlay Hitches, and Reach Crash Recovery

* **Symptom:** Everyday desktop apps or game menu overlays hitch for 1 to 5 seconds without triggering a full game crash.
* **Fix in PC Optimizer:** `app_hang_watch.py` samples non game foreground windows via `IsHungAppWindow` and `SendMessageTimeout` at idle priority and logs onset, recovery, and duration to `app-hangs.jsonl`. Confirmed Reach Application Error dialogs remain handled by `reach_health.py` with bounded retry limits.

## 6. Evasive Cryptominers Dropping to 0% CPU When Task Manager Opens

* **Symptom:** System fans spin up and games stutter, yet CPU usage drops immediately whenever Task Manager opens.
* **Root cause:** Evasive cryptojackers watch for `taskmgr.exe`, Process Explorer, Process Hacker, `procmon.exe`, and `perfmon.exe`, pausing worker threads the instant an inspector appears.
* **Fix in PC Optimizer:** `threat_watch.py` (`python -m pc_optimizer threat-scan`) samples CPU silently using persistent per PID `psutil.Process` handles (normalized to single core percentage) and flags sustained hidden CPU hogs and processes whose CPU collapses upon inspector launch. It is strictly read only and never auto kills processes.

## Six Harness Integration

All commands in this guide work identically across Command Core, Kiro Crew, Hermes, Claude, ChatGPT, and DeepSeek through the shared JSON CLI and bundled skill documented in `docs/AGENT_INTEGRATIONS.md`.
