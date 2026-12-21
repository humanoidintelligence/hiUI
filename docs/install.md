# Install and start hiUI

English | [简体中文](./install.zh-CN.md)

This page takes you from a fresh Python environment to the hiUI page open in a browser, on a
simulated robot. Flags and environment variables are listed in [config.md](config.md); what each page
does is in [features.md](features.md).

## Contents

- [Requirements](#requirements)
- [1. Make a Python environment](#1-make-a-python-environment)
- [2. Install hiRobot and hiUI](#2-install-hirobot-and-hiui)
- [3. Start hiUI](#3-start-hiui)
- [4. Robots in MuJoCo](#4-robots-in-mujoco)
- [5. Walking robots (optional)](#5-walking-robots-optional)
- [6. Computers without a display](#6-computers-without-a-display)
- [7. Check the install](#7-check-the-install)
- [Troubleshooting](#troubleshooting)

## Requirements

- Linux or macOS, Python 3.10 or newer.
- A browser on the same computer, or on a phone or another computer on the same network
  ([config.md](config.md#open-hiui-from-a-phone-or-another-computer)).
- No GPU and no robot. Real robots come later, after you know the app in simulation.

## 1. Make a Python environment

Any environment with Python 3.10 or newer works: a virtualenv, a conda environment, or
another tool. With the standard library's `venv`:

```bash
python3 -m venv .venv
. .venv/bin/activate
python -m pip install --upgrade pip
```

## 2. Install hiRobot and hiUI

hiUI drives robots through [hiRobot](https://github.com/humanoidintelligence/hiRobot) 0.0.18
or later. Both are on PyPI ([hiui](https://pypi.org/project/hiui/),
[hirobot](https://pypi.org/project/hirobot/)):

```bash
pip install 'hirobot[sim,assets]'
pip install 'hiui[camera]'
```

To work on hiUI itself, install it from a clone instead: `git clone https://github.com/humanoidintelligence/hiUI.git`,
`cd hiUI`, then `pip install -e '.[camera,dev]'` (see [CONTRIBUTING](https://github.com/humanoidintelligence/hiUI/blob/main/CONTRIBUTING.md)).

- `hirobot[sim]` adds MuJoCo, for simulated robots; `[assets]` adds the model download
  (step 4). hiUI's `[camera]` adds OpenCV, which the camera views need; without it they
  answer "camera view needs opencv-python".
- `[wbc]` adds the walking controllers (step 5).

## 3. Start hiUI

```bash
hiui
```

hiUI prints its address and opens it in your browser:

```
hiUI: http://127.0.0.1:8600/
```

The first page is the robot picker, one card per built-in hiRobot config. Click a card, keep
"Sim", and click "Connect". To connect at start instead, name the config:

```bash
hiui --config unitree_g1_mujoco
```

Stop the server with Ctrl-C. Add `--no-browser` when you open the page yourself, and
`--port N` when port 8600 is taken.

## 4. Robots in MuJoCo

hiRobot does not ship the robots' body models. Download them once:

```bash
hirobot assets fetch --all          # or only some: hirobot assets fetch unitree_g1 mondo_beni
hirobot assets list                 # what is there
```

In Sim mode a config runs in one of three ways:

- A `*_mujoco` config (`unitree_g1_mujoco`, `mondo_beni_mujoco`, ...) runs in MuJoCo with its
  own simulation settings. Without its model file its card says **Model not installed** and
  how to get the file, and it cannot connect. A model downloaded while hiUI runs is seen at once.
- Another config whose body model is there also runs in MuJoCo, its floating base welded in
  place like a robot hung on a gantry.
- A config without a model runs on hiRobot's toy body: joints only, no physics, and its
  cameras show "no frames yet".

In Sim hiUI takes control at once, so the joint sliders move the simulated robot.

## 5. Walking robots (optional)

```bash
pip install 'hiui[camera,wbc]'
```

This installs [hiWBC](https://github.com/humanoidintelligence/hiWBC) 0.0.10 or later, the whole-body
controllers that walk Unitree G1 (`unitree_g1_mujoco_standing`), Mondo Beni, EngineAI PM01 and
T800, RoboParty RPO and RP1 (`<robot>_mujoco`). Each controller also needs its runtime and
policy files; hiWBC says which and where. Connect the robot in Sim, then pick a controller
on the Motion page ([features.md](features.md#motion)). Walking runs in simulation only.

## 6. Computers without a display

MuJoCo renders the cameras with OpenGL. On a computer with no display (over SSH, on a
server, on a robot's onboard computer) tell it to use EGL:

```bash
MUJOCO_GL=egl hiui --config unitree_g1_mujoco --no-browser
```

EGL needs the system's EGL library (`libegl1` on Debian and Ubuntu). Without a working
OpenGL context the robot still runs, without camera images.

## 7. Check the install

With the server running, from another terminal:

```bash
curl -s http://127.0.0.1:8600/api/session
```

It answers `{"connected":false}` when no robot is connected, and the robot's joints, parts
and cameras when one is.

## Troubleshooting

| What you see | What to do |
|---|---|
| `pip` cannot find `hirobot>=0.0.18` | Install hiRobot from PyPI first (step 2); with a mirror, add `-i https://pypi.org/simple`. |
| `address already in use` | Another program uses port 8600: `hiui --port 8601`. |
| A card says **Model not installed** | Run the command on the card, or `hirobot assets fetch --all` (step 4). |
| The camera tiles stay black on a server | Start with `MUJOCO_GL=egl` (step 6). |
| "camera view needs opencv-python" | `pip install 'hiui[camera]'`. |
| No Motion item in the side bar | Install `.[wbc]` (step 5) and connect a walking robot. |
