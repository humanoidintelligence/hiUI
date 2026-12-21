# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

hiUI is the end-user web app of the hi stack: a FastAPI server (`src/hiui/server.py`) that
drives one hiRobot `Robot` session (`src/hiui/robot/session.py`) and serves a plain HTML / CSS / JS
front end (`src/hiui/web/`, no build step). The rest of the package is in four subpackages:
`robot/` (the session, motion controls, alerts, 3D model, depth, force), `agent/` (agent-mode
actions, the same on a hiBench episode, MCP), `bench/` (hiBench results, runs, live view) and
`data/` (the dataset list and the LeRobot visualizer). Later modules (hiAgent, teleop,
eval) add pages and routers; their packages are optional extras.

## Commands

```bash
pip install -e '.[camera,dev]'
python -m pytest            # from the repo root; runs on hiRobot's toy body
ruff check .                # line-length 100, target py310
hiui --config unitree_g1_mujoco --no-browser
```

## Rules

- Only hiRobot's public API: `make_robot`, the `Robot` contract, `claim`,
  `hirobot.sim.view.open_read_only`. No `_`-prefixed SPI, no path around the arbiter or the gate.
- All robot calls except `estop()` run on the session's control thread (a simulator's renderer
  belongs to the thread that made it); HTTP handlers set targets or use `Session.run_on_loop`.
- Joints travel by name in the API, never by index.
- Default bind is localhost; any other host (or `--login`) requires a logged-in account
  (`src/hiui/auth.py`).
- License (Apache-2.0), `src/` layout and ruff settings mirror the sibling repos.
