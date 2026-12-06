"""PC Optimizer Command Core dashboard page backend.

Serves live status and a terminal-guard toggle for the sidebar page. Reads and
writes PC Optimizer's own settings/state under %LOCALAPPDATA%\\PCOptimizer, so
the dashboard toggle drives the same setting the running guard reads. No import
of the desktop package is required, keeping the gateway backend self-contained.
"""
import asyncio
import json
import os
from pathlib import Path

from aiohttp import web
from codex_crew.apps.route_registry import AppRoute
from codex_crew.dashboard.origin import check_origin
from codex_crew.dashboard.handlers._shared import (
    require_owner_dashboard_request, _is_restricted_session,
)

STATE_DIR = Path(os.path.expandvars(r"%LOCALAPPDATA%")) / "PCOptimizer"
SETTINGS = STATE_DIR / "settings.json"
GUARD_LOG = STATE_DIR / "terminal-guard.jsonl"


def _load_settings():
    try:
        data = json.loads(SETTINGS.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_settings(data):
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    tmp = SETTINGS.with_name("settings.json.tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    tmp.replace(SETTINGS)


def _guard_summary():
    actions, recent = {}, []
    try:
        for line in GUARD_LOG.read_text(encoding="utf-8").splitlines()[-300:]:
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            action = rec.get("action", "?")
            actions[action] = actions.get(action, 0) + 1
            recent.append({"process": rec.get("process"), "action": action,
                           "wants_input": rec.get("wants_input"), "title": rec.get("title")})
    except OSError:
        pass
    return {"actions": actions, "recent": recent[-12:]}


def _status():
    s = _load_settings()
    return {
        "terminal_guard_enabled": bool(s.get("terminal_guard_enabled", True)),
        "side_display_routing": bool(s.get("side_display_routing", True)),
        "side_display_preference": s.get("side_display_preference", "auto"),
        "state_dir": str(STATE_DIR),
        "guard": _guard_summary(),
    }


async def _owner_gate(request):
    denied = await require_owner_dashboard_request(request, "pc_optimizer")
    if denied is not None:
        return denied
    if _is_restricted_session(request.app["state"], request):
        return web.json_response({"error": "An unrestricted owner session is required."}, status=403)
    return None


async def get_status(request, ctx):
    denied = await _owner_gate(request)
    if denied is not None:
        return denied
    try:
        return web.json_response(await asyncio.to_thread(_status), headers={"Cache-Control": "no-store"})
    except Exception:
        return web.json_response({"error": "PC Optimizer status is unavailable."}, status=503)


async def post_terminal_guard(request, ctx):
    denied = await _owner_gate(request)
    if denied is not None:
        return denied
    if request.content_type != "application/json" or request.content_length is None or request.content_length > 1024:
        return web.json_response({"error": "Use a bounded JSON request."}, status=400)
    if not check_origin(request, require=True, fallback_header="Referer"):
        return web.json_response({"error": "Cross-origin requests are refused."}, status=403)
    try:
        raw = await request.read()
        if len(raw) > 1024:
            raise ValueError()
        body = json.loads(raw)
        if set(body) != {"enabled"} or type(body["enabled"]) is not bool:
            raise ValueError()

        def _apply():
            s = _load_settings()
            s["terminal_guard_enabled"] = body["enabled"]
            _save_settings(s)
            return _status()

        return web.json_response(await asyncio.to_thread(_apply), headers={"Cache-Control": "no-store"})
    except (ValueError, TypeError):
        return web.json_response({"error": "Send enabled true or false."}, status=400)
    except Exception:
        return web.json_response({"error": "Could not update the setting."}, status=503)


def register_routes(ctx):
    return [
        AppRoute("GET", "/status", get_status),
        AppRoute("POST", "/terminal-guard", post_terminal_guard),
    ]
