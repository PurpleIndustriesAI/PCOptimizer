# Measured gaming tools

## FPS and benchmark trust

Versions through 1.5.5 synthesized FPS from GPU load and monitor refresh rate.
The 20–30 FPS values in those records do **not** establish low game performance.
Old records remain on disk, with their FPS hidden as unverified in the UI and
exports. The previous automatic bottleneck diagnoses are no longer presented.

Start a game, then record a benchmark. PresentMon captures that process's
presentation events. If Windows denies ETW access, use **Enable real FPS capture**;
the capture worker alone requests elevation through the labeled helper.
Stopping recording or quitting the app stops its capture session. A canceled
admin prompt or unsupported game leaves FPS unavailable.

The collector uses `MsBetweenPresents` from the busiest swap chain. Average FPS
is `1000 * interval_count / sum(interval_ms)`. The 1% low is `1000 / mean` of
the slowest `ceil(frame_count * 0.01)` intervals, available after 100 frames.
This is application presentation rate, including dropped presents. It is not
monitor refresh rate, displayed/generated frame rate, or input latency. Menus,
loading screens, and unfocused gameplay can legitimately have different rates.
The source, process, frame count, and raw CSV path accompany each new session.
No render latency is invented. ICMP checks are labeled separately from game
latency; CPU/platform power remain estimates. Capture overhead has not yet been
benchmarked and raw frame CSVs can be large.

For a meaningful comparison: use the same map, camera, settings, focus and
duration; warm up shaders; capture at least 60 seconds of gameplay; compare
against an independent overlay during that same interval. Exported raw events
allow the calculation to be reproduced without this app.

Install the official Intel console binary in `%LOCALAPPDATA%\PCOptimizer\tools`,
or set `PCOPTIMIZER_PRESENTMON` to its full path. This repair used PresentMon 2.6.0
(Intel signed; SHA-256 `b2a706bc6ad475749e3b7e3409263aa1e6906d45bdcf993f6dbc0f660188f1af`).
See [PresentMon's console documentation](https://github.com/GameTechDev/PresentMon/blob/v2.6.0/README-ConsoleApplication.md).
The binary is a separate local dependency and is not silently downloaded by the app.

## Screenshots and recordings

The gallery indexes Steam `userdata/*/760/remote/*/screenshots`, installed game
screenshot folders, Windows Captures, and custom folders. Add other capture or
recording locations with **Add folder**. Thumbnails are excluded from the index.
Sort by capture date or game; filter by media type; preview screenshots; open
videos in the default player; copy files, paths, or drag selected rows to an app
that accepts files. Originals stay in place. The local JSON index is refreshed
on opening the gallery and every 30 seconds while it is visible. Hidden galleries
do not decode thumbnails. Previews fit the available pane without cropping.

Steam Game Recording stores segmented bundles as well as exports. A bundle is
listed once and opens its folder; individual fragments are not treated as
playable videos. Export a clip through Steam for MP4 playback/sharing. Capture
date comes from a Steam timestamp filename when present, otherwise file mtime.

## GMod addon health and automatic repair

The startup/periodic scan reads Workshop manifests and GMA tables. Deep
verification streams payloads and compares available per-file CRCs. Legacy
LZMA `_legacy.bin` packages are valid containers. Some publishers omit CRCs or
the archive footer; absent metadata is not proof of corruption. Those files
receive a limited verification status.

When enabled, confirmed missing/corrupt downloads are queued while GMod is
closed. Only the affected corrupt archive is moved into
`steamapps/workshop/pcoptimizer-quarantine`; original data is preserved. The
manifest and subscriptions are untouched. A small local client addon uses
GMod's public `steamworks.DownloadUGC` API in a local map or on a server that
permits the helper. Public servers may not load locally installed Lua addons;
the queue remains pending in that case. Use a local map after leaving the server
normally, or let Steam redownload the subscribed content. It logs download
results in `garrysmod/data/pcoptimizer`; the subsequent audit verifies the files.
Queue creation alone is **not** a successful repair. Downloads are bounded to
20 items per queue, three tries per item, with a one-hour retry cooldown.

The standard fast scan cannot find every payload fault; run **Verify payload
CRCs** when a problem persists. Steam's active download state defers repair.
Deep-scan faults persist across quick scans until the archive changes. Repair
independently reads the payload again before moving a corrupt file. Existing
pending downloads are preserved when new repairs are queued.
Restore retained originals using **Restore quarantined files**. If a download
already exists, restoration preserves it rather than overwriting it.

PAC3 and pointshopbetting errors can be Lua code/dependency problems supplied by
a server. Redownloading a valid archive does not repair server Lua. Capture the
full error, its realm and addon version; test a clean local sandbox; check the
addon dependencies and ask the server owner to update server-owned code. This
tool does not hide errors, unsubscribe from addons, or delete user-created work.
See [GMod's public download API](https://wiki.facepunch.com/gmod/steamworks.DownloadUGC).

## Lite incidents, FPS targets and GMod runtime checks

The default assessment target is **60 FPS** (16.67 ms per frame). Save another
target in Benchmark Results & History; it applies to new recordings, and does
not set an in-game frame cap. Lite flags three foreground samples below 90% of
the target, sudden drops, long frames, hung windows, and distinct latency spikes.

**Start Lite** requests the labeled capture-only admin worker. A bounded rolling
buffer retains 15 seconds before and 15 seconds after a trigger. Repeated triggers
join the same fixed window; a 30-second cooldown prevents a flood of records.
**Mark stutter now** adds a user marker. Startup/shutdown windows with insufficient
history are labeled incomplete. History retains 50 summaries; up to 100 detailed
incident JSON files are retained in local application data. The rolling CSV is
limited to approximately 8 MiB, with at most eight swap chains in memory. The
capture worker ends after two hours; restart Lite to begin another capture.

Incidents contain measured frame intervals, foreground/hung state, CPU, memory,
system disk/network traffic and grouped console error counts. Reader receipt
times align frame events approximately: buffering may delay them. Page faults
include soft faults. These correlations are evidence for RCA, not a proven cause.
The AI-review flag and JSON export are local; no AI service is called or billed.

GMod's optional **Install GMod ping bridge** writes one local scoreboard-latency
sample per second when its addon loads in a local map or on a compatible server.
Public servers may not load locally installed Lua; installing the bridge alone
does not establish that it is running. Without fresh samples, game ping stays
unavailable. Multiplayer Lua distribution is controlled by the server; see
[Facepunch's loading rules](https://wiki.facepunch.com/gmod/Beginner_Tutorial_Intro).
The bridge uses the public `Player:Ping` API and sends nothing online. Disable it with
`pcoptimizer_latency_log 0` or remove the `pcoptimizer_latency` addon. ICMP probes
are labeled separately and do not establish game packet loss.

**Audit current GMod** reports the running image's architecture, virtual address
use, error categories and known server rejection reasons. Its console tail may
span multiple sessions; it cannot time-align old messages to a screenshot.
32-bit use above 3 GiB is flagged as a stability risk. Select **Garry's Mod (64-bit)**
in Steam for the next launch; an already-running 32-bit process cannot switch
architecture. Facepunch ships both builds on current branches:
https://gmod.facepunch.com/news/september-2026-update

For latency, run the explicit eight-probe test against your gateway and a remote
reference/server, then repeat under comparable upload load. Server-full and
VIP-reserved rejections are admission policies. DNS changes, firewall changes and
registry tuning cannot grant a reserved slot. No such settings are changed.

## Finding the best portrait method for a game

There is no single window command that can make every game's camera, UI and
renderer support portrait. Test the capability, then save its executable's
method in **Addon Health & Display Guide**:

| Method | Use it when | Result |
| --- | --- | --- |
| Native | The game accepts the destination resolution and correctly updates HUD/FOV | Borderless window fills that display |
| Fit | Portrait is unsupported, stretched, clipped or produces an unusable HUD | Original client aspect is centered inside the display |
| Keep | Exclusive fullscreen, protected window, or game rejects resizing | Window is left alone; use in-game settings |

1. Record the original resolution, window mode, FOV and UI scale. Use a quiet
   scene with recognizable circles, crosshair, edge HUD elements and mouse targets.
2. Prefer the game's own resolution setting in Windowed/Borderless. Start with
   the actual destination monitor dimensions, not a hard-coded 1080×1920.
3. Move to portrait. Check circles remain circular, edges aren't cropped,
   cursor clicks line up, and the game changes its render viewport. Black bars
   can be the correct result for fixed-aspect games. Don't stretch the output.
4. If native works, choose **native**. Otherwise choose **fit** or **keep**.
   Compare measured frame times at equivalent pixel counts before judging speed.
5. Move back to landscape and repeat the HUD/cursor checks. Disable auto-adapt
   or use **Restore windows** to restore the original window style and position.

The watcher waits for a stable monitor transition and for dragging to finish.
It attempts each transition once, avoids focus stealing/minimized windows, and
does not continuously override manual resizes. Geometry success proves only
that Windows accepted the rectangle; game rendering still needs visual checking.
Window originals are restored on orderly shutdown; an app crash can require
restarting the game. Explicit config edits preserve a `.pcoptimizer-original`
copy beside existing files. Background monitor transitions do not rewrite game
configs or registry settings.

Source/GMod: use its video options or `mat_setvideomode width height 1`; check
addon HUD compatibility separately. CS2: use its video options and test menu and
gameplay scaling. Unity/VRChat: use supported launch/video settings and verify
UI scaling. Unreal/Halo: prefer built-in resolution confirmation; do not assume
every title uses the same config keys. For all engines, fit is the conservative
fallback when the actual rendered viewport cannot be verified.
