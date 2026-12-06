# Agent integrations

PC Optimizer exposes one stable, machine-readable surface that every agent harness drives the same
way, plus a bundled skill. This document gives a concrete version for each supported harness.

## Common surface (all harnesses)

- **Skill**: `skills/pc-optimizer/SKILL.md` — load it as an agent skill.
- **Headless control / telemetry** (JSON): `python -m pc_optimizer crew <command> --json`
- **System status**: `python -m pc_optimizer status`
- **Terminal guard**: hide, log and side-route stray console windows so they never steal focus.
  - Run: `python -m pc_optimizer terminal-guard`
  - Toggle: `python -m pc_optimizer terminal-guard on` | `off`
  - State: `python -m pc_optimizer terminal-guard status`
  - Reopen hidden terminals (e.g. one that turned out to need input): `python -m pc_optimizer terminal-guard restore`

Every command prints JSON and read-only telemetry needs no elevation. Power and priority changes use
the existing Windows APIs only; no game memory is read or injected.

---

## Command Core

Install as a managed app and the skill plus CLI register automatically:

```bash
codexcrew app install /path/to/PCOptimizer
codexcrew app enable pc-optimizer
```

Agents then call `python -m pc_optimizer ...` directly, or invoke the registered skill. The terminal
guard runs inside the Command Core controller automatically.

## Hermes

Copy the skill into the Hermes skills directory and expose the CLI as a tool:

```bash
cp -r skills/pc-optimizer ~/.hermes/skills/
# Hermes tool/command: python -m pc_optimizer crew status --json
```

Hermes agents call the `crew ... --json` commands and the `terminal-guard` actions through their tool
interface; register `SKILL.md` so the agent knows the available actions.

## Claude (Claude Code / Claude Desktop)

Add the skill folder to your skills, or wrap the CLI as a command / MCP tool:

```bash
# Claude Code: add skills/pc-optimizer/SKILL.md to the project or user skills
# or expose as a tool:
python -m pc_optimizer crew status --json
```

## ChatGPT

Expose the `crew ... --json` commands and the `terminal-guard` actions as function-calling tools (or a
small local MCP bridge), and provide `SKILL.md` as custom instructions for context. Each function maps
to one `python -m pc_optimizer ...` invocation and returns its JSON verbatim.

## DeepSeek harness

Register the skill and the CLI as the backing commands in the DeepSeek harness tool manifest:

```bash
# Point the DeepSeek harness at the skill and CLI
cp -r skills/pc-optimizer <deepseek-harness>/skills/
# tool command: python -m pc_optimizer crew <command> --json
```

The DeepSeek harness invokes the same JSON CLI; no DeepSeek-specific code path is required because the
interface is model-agnostic. Use `terminal-guard status`/`on`/`off`/`restore` for guard control.

## Kiro Crew

Copy the skill into the Kiro skills directory; agents invoke actions through the CLI:

```bash
cp -r skills/pc-optimizer <kiro>/skills/
# python -m pc_optimizer crew <command> --json
```

---

## Keeping versions in sync

All six harnesses consume the identical CLI and skill, so a change to a command is picked up everywhere
at once. When a command is added or changed, update `skills/pc-optimizer/SKILL.md` and this file, and
re-sync the Command Core app copy (`codexcrew app install`) and any harness skill folders.
