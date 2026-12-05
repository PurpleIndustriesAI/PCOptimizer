# Network Links (Wi-Fi + Ethernet + USB/5G sharing)

The **🌐 Network Links** tab keeps games on the steadiest link and moves bulk downloads to another
link when one exists. It is **off by default**. It should stay off until the A/B proof on this PC
shows a gain.

## What it does

1. **Detects links** (read only): every connected Ethernet, Wi-Fi and USB or phone tethering
   adapter that has a gateway. Virtual adapters (Tailscale, VPN, Hyper-V) are ignored.
2. **Classifies the access type** with evidence: public reverse DNS (for example `myvzw.com`
   means Verizon 5G/LTE, `starlinkisp.net` means Starlink, `fios` means fiber, `dsl` means DSL,
   `comcast`/`hsd1` means cable), a carrier grade NAT hop (100.64.0.0/10), and the latency and
   jitter pattern. The reasons are shown next to each label.
3. **Works out how the links relate**: same router, same ISP line (one public IP), or different
   internet paths.
4. **Measures every link** with the Windows ICMP API bound to that link's address, once you press
   Detect or turn the feature on. Each probe is one echo, and the budget is four per second shared
   round robin across links. Targets are the
   gateway, 1.1.1.1, 8.8.8.8 and the game servers the running game is connected to, where
   Windows can see them.
5. **Plans and applies** changes through supported Windows mechanisms only:
   * interface metrics, so new connections start on the game link,
   * `/32` host routes in the ActiveStore (per destination, gone after a reboot) for per app
     choices and for bulk downloads on the other link,
   * a DSCP 46 QoS policy per game executable (this helps only if the router honours DSCP).
6. **Fails over** after three bad measurement windows in a row (20 % loss or more), then waits
   two minutes before another swap. If a link disappears, Windows drops its default route
   itself, so no admin prompt is needed.
7. **Restores exactly**: before the first change, the original metric and automatic metric flag
   of every link are written to `%LOCALAPPDATA%\PCOptimizer\multilink-state.json`. Turning the
   feature off (or **Restore originals**) removes only the routes and `PCOptimizer MultiLink *`
   QoS policies that the app added, and puts the metrics back.

## Download guard (stops update bursts from lagging games)

On 2026-10-29 GMod froze at about 800 ms ping for three minutes. At the same time Windows Update
(SetupHost and Delivery Optimization) was pulling a feature update over the 5G line, about 200 Mbit/s,
and 45 GB had come over HTTP that month. A burst like that fills the queue at the 5G tower and the
game packets wait behind it.

The **Download guard** checkbox caps Delivery Optimization (Windows Update and Store) at
20 Mbit/s in the background and 60 Mbit/s in the foreground, and throttles OneDrive to 20 Mbit/s with
a QoS policy. The caps are set in `download_guard_background_mbit` and
`download_guard_foreground_mbit`. It is one labeled admin request. The previous policy values are
journaled first, and unticking the box puts them back (or removes them if there were none).

Steam already pauses downloads during gameplay by default. Keep that setting on.

## What Windows cannot do

* One TCP or UDP connection always uses one link. A single game session or a single download
  stream cannot be split across two links.
* Two links into the same router, or the same ISP line, do **not** add internet bandwidth. They
  still give failover and keep games off a busy local link.
* Windows has no supported per app routing for third party programs. "Per app" here means per
  destination: the app's current server addresses get host routes on its chosen link.
* Source engine games (CS2, GMod) send over unconnected UDP, so Windows does not reveal their
  server address without packet capture. Those games use the default route, which is the game
  link, so they still land on the right link.
* Live connections keep their link. A plan never moves a match that is already running.

## Safety

* Every admin change goes through `Invoke-LabeledElevation.ps1` with the app, session and
  reason labels. The UI never elevates itself, and the PowerShell window is hidden.
* While a game runs, nothing is changed except a failover away from a failing link, so no UAC
  prompt appears mid match.
* Generated scripts take only validated values: integer interface indexes, public `/32`
  prefixes, LAN or carrier gateway next hops and plain `.exe` names. A tampered journal entry is
  skipped, never executed.
* The elevated script is created under a random name, locked against writes and deletion while
  the UAC prompt is open, read back before the prompt, and deleted afterwards.
* A declined prompt backs off (10 minutes, then 20), and after two declines automatic changes pause
  until you press Apply now. A failed restore keeps its record so it can be retried.
* Interface metrics are changed for IPv4 only, and only on the links the plan changes. Host routes
  are capped at 16 per app and 64 in total.
* LAN, tailnet/CGNAT and loopback destinations are never routed. The Remote Access Core
  clipboard bridge port (TCP 48765) is never touched.
* No listening sockets are opened.

## Proof (A/B)

**Run A/B proof** measures, on the same target:

* **A, single link:** ping to 1.1.1.1 on the best link while a bounded download (10 MB) runs on
  the same link.
* **B, managed dual link:** ping on the game link while the download runs on the other link,
  plus the combined download speed of both links.

It reports the p95 ping, jitter, loss and download change. A gain is a p95 at least 2 ms lower,
with no more jitter and no more loss. The test refuses to run while a game is running, because
the download would raise that game's ping. Results are kept locally in
`multilink-benchmarks.json`.

## Service status

Off by default. When ticked, these official feeds are read every five minutes at most: Steam Web API reachability (Valve
publishes no official outage feed), Discord, Epic Games, VRChat, Cloudflare (Statuspage JSON) and
League of Legends NA (Riot's public status channel). Nothing is scraped.

X (Twitter) search is optional. It needs your own X API bearer token, stored in Windows
Credential Manager as a generic credential named `PCOptimizer/X-API-Bearer`. The token is never
written to settings or the repository.

The tab compares each game server's latency with a neutral target over the same link. The
result is one of: **server or route** (only the server is slow), **local link** (everything is
slow), **provider outage** (an official feed reports trouble) or **healthy**.

## Settings

`multilink_enabled`, `multilink_mode` (`auto`, `prefer_wired`, `per_app`),
`multilink_app_links` (`{"vrchat.exe": "Wi-Fi"}`), `multilink_dscp`, `multilink_bulk_split`
and `multilink_status_feeds` are stored in `%LOCALAPPDATA%\PCOptimizer\settings.json`.
