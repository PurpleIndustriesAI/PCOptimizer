# Threat watch: resource hogs and spyware evasion

PC Optimizer includes a read-only detector for processes quietly consuming the
machine, and for the classic cryptojacker evasion trick where a miner pauses the
instant a system monitor opens so it looks idle under inspection.

Nothing is ever killed. Suspicious processes are scored and reported for you to
review.

## Run a scan

```bash
python -m pc_optimizer threat-scan              # 5 second sample
python -m pc_optimizer threat-scan --seconds 8  # longer, steadier sample
```

Output is JSON: `suspects` (sorted by suspicion score), `monitors_open`, and a
note if a system monitor is open while scanning.

## What it detects

- **Resource hogs**: processes sustaining a quarter of a logical core or more
  over the sample window. CPU is reported as a percent of one core, so `100` is
  one full core and `800` is eight cores (a typical miner profile). Known heavy
  system processes (Defender, DWM, memory compression) are excluded.
- **Suspicion scoring** adds weight for: high CPU with no visible window, running
  from a temp or staging path (`AppData\Local\Temp`, `Windows\Temp`, Public,
  Recycle, PerfLogs), and a hidden executable path.
- **Task Manager evasion** (the "0% when Task Manager opens" signature): the
  `EvasionTracker` records each process's CPU over time and, when a system
  monitor (Task Manager, Process Explorer, Process Hacker, Process Monitor,
  perfmon, System Informer) first appears, flags any process that was busy and
  collapsed to near idle. A scan also reports when a monitor is already open,
  because that masks evasive miners, close it and rescan to reveal them.

## Why PC Optimizer can see what Task Manager cannot

Evasive miners watch for the well known monitoring tools by name and pause when
one launches. PC Optimizer samples CPU from its own background controller, which
those miners do not recognise, so a miner keeps running while it is measured.

## Limits

- Detection is heuristic and read-only; it reports candidates for review, it does
  not quarantine or kill anything.
- A legitimately busy application (a game, a compiler, a video encoder) is a
  resource hog too and will appear in the list with a low suspicion score. Use
  the score, the path and the no-window flag to judge.
- Authenticode signature checking is intentionally not performed inline to keep a
  scan fast and side-effect free.
