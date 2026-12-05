"""Optional local GMod scoreboard-latency logger; no injection or network access."""
from pathlib import Path

LUA = '''-- PC Optimizer: local scoreboard latency, one bounded file, once per second.
-- Loaded by the normal GMod client addon loader. No server settings are changed.
if SERVER then return end
local enabled = CreateClientConVar("pcoptimizer_latency_log", "1", true, false,
    "Write local scoreboard latency for PC Optimizer Lite (0 disables)")
timer.Create("PCOptimizerLocalLatency", 1, 0, function()
    if not enabled:GetBool() then return end
    local player = LocalPlayer()
    if not IsValid(player) then return end
    file.CreateDir("pcoptimizer")
    file.Write("pcoptimizer/latency.json", util.TableToJSON({
        epoch = os.time(), ping_ms = player:Ping()
    }))
end)
'''


def install(game_root):
    root = Path(game_root).resolve()
    if not (root/'garrysmod').is_dir():
        raise ValueError('Choose the GarrysMod folder containing garrysmod/.')
    path = root/'garrysmod/addons/pcoptimizer_latency/lua/autorun/client/pcoptimizer_latency.lua'
    if path.exists() and path.read_text(encoding='utf-8') != LUA:
        raise ValueError('An edited bridge already exists; preserve it and review before replacing.')
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(LUA, encoding='utf-8')
    return path
