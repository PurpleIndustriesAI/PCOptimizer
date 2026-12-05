"""Owner selected responsive app families, without changing unrelated runtimes."""
import ntpath
import os
from functools import lru_cache

import psutil

from . import low_level, store
from .game_core_guard import Win32


@lru_cache(maxsize=1)
def native_api():
    return Win32()


def selected_pids(rows, settings):
    from .game_booster import is_game_process
    windows_root = ntpath.normcase(ntpath.normpath(os.environ.get("SystemRoot", r"C:\Windows")))
    rows = [row for row in rows if row[0] > 4 and row[2] and "\0" not in row[2]
            and not ntpath.normcase(ntpath.normpath(row[2])).startswith(windows_root + "\\")
            and not is_game_process(row[1], row[2])]
    names = {str(n).lower() for n in settings.get("responsive_app_names", ())}
    paths = {ntpath.normcase(ntpath.normpath(str(p)))
             for p in settings.get("responsive_app_paths", ())}
    selected = {pid for pid, name, exe, parent in rows if pid > 4 and exe and (
        name.lower() in names or ntpath.normcase(ntpath.normpath(exe)) in paths)}
    changed = True
    while changed:
        changed = False
        for pid, name, exe, parent in rows:
            if pid > 4 and exe and parent in selected and pid not in selected:
                selected.add(pid)
                changed = True
    return selected


def override_priorities(desired, rows, selected, gaming=False):
    result = dict(desired)
    for pid, name, exe, game, memory in rows:
        if pid in selected and not game:
            result[pid] = (name, "Normal" if gaming else "AboveNormal", 5)
    return result


def apply_native(pid, process_factory=psutil.Process, api_factory=native_api):
    """Remove stale Optimizer restrictions and exclude logical CPUs zero and one."""
    proc = process_factory(pid)
    created = proc.create_time()
    allowed = sorted(set(proc.cpu_affinity()) - {0, 1})
    if not allowed:
        raise OSError("Existing affinity leaves no permitted CPU")
    if proc.create_time() != created or not proc.is_running():
        raise OSError("Process identity changed")
    proc.cpu_affinity(allowed)
    api = api_factory()
    handle = api.open(pid)
    if not handle:
        raise OSError("Cannot open selected process")
    try:
        results = {"cpu_sets_cleared": api.set_cpu_sets(handle, None),
                   "eco_qos_disabled": api.set_eco_qos(handle, False),
                   "io_normal": api.set_io_priority(handle, 2)}
    finally:
        api.close(handle)
    actual = sorted(proc.cpu_affinity())
    if actual != allowed or not all(results.values()):
        raise OSError(f"Responsive app policy incomplete: {results}, affinity {actual}")
    return {"pid": pid, "created": created, "allowed": actual, **results}


def run(action="status"):
    rows = [(p.pid, p.info.get("name") or "", p.info.get("exe") or "", p.info.get("ppid"))
            for p in psutil.process_iter(["name", "exe", "ppid"])]
    from .game_booster import is_game_process
    settings = store.load_settings()
    selected = selected_pids(rows, settings)
    gaming = bool(settings.get("game_first_scheduling", True) and
                  any(is_game_process(name, exe) for _, name, exe, _ in rows))
    priority = "Normal" if gaming else "AboveNormal"
    results = []
    for pid in sorted(selected):
        try:
            p = psutil.Process(pid)
            row = {"pid": pid, "name": p.name(), "created": p.create_time()}
            if action == "apply":
                if not low_level.set_cpu_priority(pid, priority):
                    raise OSError("CPU priority rejected")
                if not low_level.set_memory_priority(pid, 5):
                    raise OSError("Memory priority rejected")
                row.update(apply_native(pid))
            row.update(cpu=low_level.get_cpu_priority(pid),
                       memory=low_level.get_memory_priority(pid), affinity=p.cpu_affinity())
            row["verified"] = (row["cpu"] == priority and row["memory"] == 5
                               and not {0, 1}.intersection(row["affinity"]))
            results.append(row)
        except (psutil.Error, OSError) as exc:
            results.append({"pid": pid, "error": str(exc), "verified": False})
    return {"action": action, "gaming": gaming, "expected_cpu": priority, "selected_count": len(selected), "processes": results,
            "verified_count": sum(r["verified"] for r in results)}
