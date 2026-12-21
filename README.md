# 👋 hiUI: The Interface for the hiAgent Framework

<div align="center">

**Author:** [The Humanoid Intelligence Team](https://humanoidintelligence.github.io)

[OpenMOSS Group](https://openmoss.ai) / [Shanghai Innovation Institute](https://www.sii.edu.cn/) / [Fudan University](https://www.fudan.edu.cn/en/)

**English** | [简体中文](./README.zh-CN.md) · **Docs:** [Online docs](https://humanoidintelligence.github.io/hiUI/) · [Install](docs/install.md) · [Pages](docs/features.md) · [Configuration](docs/config.md) · [HTTP API](docs/api.md) · [Examples](examples/README.md) · [Changelog](CHANGELOG.md) · [Contributing](CONTRIBUTING.md) · [PyPI](https://pypi.org/project/hiui/)

**Companions:** [hiRobot](https://github.com/humanoidintelligence/hiRobot) · [hiWBC](https://github.com/humanoidintelligence/hiWBC) · [hiVLA](https://github.com/humanoidintelligence/hiVLA) · [hiTool](https://github.com/humanoidintelligence/hiTool) · [hiAgent](https://github.com/humanoidintelligence/hiAgent)

</div>

<picture><source media="(prefers-color-scheme: dark)" srcset="assets/overview-en-dark.png"><img src="assets/overview-en-light.png" alt="hiUI home page on a simulated Unitree G1: 3D model, base attitude and joint sliders, head camera"></picture>

> [!WARNING]
> **Status: early draft.** The interface below may change.
>
> **Safety on real robots.** A robot under software control can injure people and damage
> itself. Try everything in simulation first. On hardware, start read-only, then with the
> robot hung on a gantry at low gains, an e-stop within reach and nobody inside its reach.

<!-- toc -->

<details>
<summary><b>Contents</b></summary>

- [Introduction](#introduction)
- [Unified interface](#unified-interface)
- [Supported robots](#supported-robots)
- [Quick start](#quick-start)
- [Using the interface](#using-the-interface)
- [Access](#access)
- [Contact](#contact)
- [License](#license)

</details>

<!-- /toc -->

## Introduction

hiUI is a web app for the end users of the hi stack. Pick a robot, see its joints, base,
cameras and health, move it with sliders, run its built-in skills, and stop it, all from a
browser and without writing code. hiUI drives a
[hiRobot](https://github.com/humanoidintelligence/hiRobot) `Robot`. For agents (hiAgent) it has
an Agent panel and MCP tools, on a simulated robot or a hiBench episode only; the Bench page
lists and starts hiBench evaluations. Teleoperation comes later as a module in the same
interface.

hiUI was called hiApp before 0.0.7 (package `hiapp`, command `hiapp`).

Every command goes through hiRobot's whole stack: a command lease, the safety gate, then the
driver. hiUI adds no shortcut around them.

## Unified interface

One command opens any [hiRobot](https://github.com/humanoidintelligence/hiRobot) config;
another robot is another config name, with the same pages and the same HTTP API. The page is
a client of that API, on the same port, and a script can call it too.

| Part | What it is |
| --- | --- |
| Command | `hiui --config <name> --mode sim\|view\|control`: MuJoCo (or the toy body), the real robot read-only, the real robot with commands |
| Pages | Home, Info, Skills, Motion (robots with motion controls), Cameras, Joints, Agent, Bench, Log |
| Session | `GET /api/configs`, `POST /api/session` `{"config", "mode"}`, `DELETE /api/session` |
| Commands | `POST /api/claim`, `/api/targets`, `/api/joint_velocity`, `/api/motion`, `/api/velocity`, `/api/hold`, `/api/estop` |
| Agent | `GET /api/agent/state`, `POST /api/agent/actions`, `POST /api/agent/stop`; the same actions as MCP tools at `POST /mcp` |
| Bench | `GET /api/bench/runs`, `POST /api/bench/launch`, `GET /api/bench/catalog`, `GET /api/bench/live` |
| Live data | `WS /api/stream` (also camera frames, for the views a client asks for), `GET /api/status`, `GET /api/cameras/{name}.mjpg` (`/depth.mjpg` for depth) |

All routes are in [docs/api.md](docs/api.md). Configs, the `Robot` contract and the safety gate are in
[hiRobot](https://github.com/humanoidintelligence/hiRobot); the walking controllers in
[hiWBC](https://github.com/humanoidintelligence/hiWBC).

## Supported robots

- **Every hiRobot config** (74 in 0.0.18): joint sliders, Info, Skills, Log and its cameras; with a body model also the 3D model and MuJoCo, without one (`agibot_g1`, `agibot_x1`, `mondo_beni_real`) the toy body.
- **Walking and the Motion page** (`hiui[wbc]`): Unitree G1 (`unitree_g1_mujoco_standing`), Mondo Beni, EngineAI PM01 and T800, RoboParty RPO and RP1 (`<robot>_mujoco`); Pollen Microduck (hiWBC 0.0.9 or later) and Unitree Go2 (hiWBC 0.0.10 and hiRobot 0.0.18 or later).
- **Wheel speed sliders, Robot readings** (head gyro): Mondo Beni.
- **Depth images**: the head camera of the MuJoCo Unitree G1 (`unitree_g1_mujoco`; `unitree_g1_dex3_mujoco` has it too, but as a featured config the pages show colour only, and the API still serves its depth).

Walking runs in simulation only, with the controller's runtime and policy files in place (see
hiWBC); which real robots have drivers, and how to set each up, is in hiRobot's
[supported robots](https://github.com/humanoidintelligence/hiRobot/blob/main/docs/supported_robots.md).

## Quick start

**Setup.** hiUI needs hiRobot 0.0.18 or later; both are on PyPI:

```bash
pip install 'hirobot[sim,assets]'
pip install 'hiui[camera]'            # from source: git clone, then pip install -e '.[camera]'
hiui                                  # opens the robot picker in a browser
hiui --config unitree_g1_mujoco       # connects to a MuJoCo G1 at start
```

**Simulation.** Fetch the body models once with `hirobot assets fetch --all`; a config without
one runs on hiRobot's toy body, whose cameras show "no frames yet". Without a display, set
`MUJOCO_GL=egl`.

**Walking.** `pip install 'hiui[camera,wbc]'` adds
[hiWBC](https://github.com/humanoidintelligence/hiWBC) 0.0.10 or later, for the walking robots and the
Motion page.

## Using the interface

1. **Pick a robot.** Without `--config`, the start page lists the robot configs (one per
   kind of robot under **Featured**, the default; **All** shows every one). Click one and
   choose **Sim** (safe to try anything), **Real · read-only** (watch, nothing moves) or
   **Real · control**. The robot name at the top left opens a menu to switch configs or
   disconnect. A sim robot whose model file is not on this machine is marked **Model not
   installed** and cannot connect; its card says how to put the model in place. Under the
   robots, **Choose a benchmark** starts one hiBench episode for the Agent panel (needs
   `hibench`).
2. **Take control.** The **Control** switch next to the robot name takes the command lease;
   without it the page only watches. On a real robot it asks first.
3. **Home page.**
   - The big area shows one source: the **3D model** (drag to orbit, scroll to zoom) or a
     camera. The **thumbnails at the top right are clickable**: a click puts that camera or
     the 3D model on the big area.
   - The **card on the left** has the base attitude (a floating-base robot) and the joint
     sliders, scrolling inside the card (step 4).
   - On a walking robot, **W/S/A/D/Q/E** or the arrow pad at the bottom right walk it, with a
     speed slider; letting go stands it. The speed stays within what the controller was tested
     at: a direction it does not walk is greyed out, and a robot that needs a minimum speed to
     step (EngineAI PM01) never gets less while a key is held.
   - **Hold** keeps the current pose. **Reset**, in the robot menu, moves the robot back to its
     initial pose.
4. **Joint sliders.** One group per limb (click its name to open it), one row per joint: drag
   a slider to set a target (followed at 0.5 rad/s at most), click a row to plot that joint;
   the filter box finds a joint by name. **Align to current pose** sets every target to the
   measured pose; **Zero** sends every joint to 0 (within its limits). A wheel has a speed
   slider in rad/s instead: it spins while you hold the slider and stops when you let go or
   close the page. Without a balance controller Beni tips over soon after its wheels turn, so
   on the ground this only shows that the wheels respond.
5. **Other pages** (side bar; items that need a robot are greyed out until one connects):
   **Info** has the robot's facts, health and link timing, plus
   **Robot readings** when the robot reports extra values; **Motion** picks the whole-body
   controller; **Skills** runs the robot's own actions (walking, gestures) with their
   parameters; **Log** lists every command the safety checks refused or that another program
   preempted. **Agent** opens a panel of small, bounded actions for a model that clicks
   through the page, on a simulated robot or a hiBench episode only, never a real one; the
   same actions are MCP tools at `http://127.0.0.1:8600/mcp`. **Bench** (no side bar item for
   now; open `#bench`) lists hiBench results (`--bench DIR`) and can start a run. See [Agent](docs/features.md#agent) and
   [Bench](docs/features.md#bench).
6. **E-stop**, at the top right, or the **Space** key: stops the robot at once. The page
   turns red and refuses every command until you click **Reset**.

The status bar at the bottom shows the loop rate and observation delay; click its alert
count to open Info. **EN / 中** and the theme button switch language and light / dark.

## Access

Anyone who can open the page can move the robot, so hiUI asks for an account whenever it can
be reached from another machine.

### This computer

```bash
hiui --config unitree_g1_mujoco
# hiUI: http://127.0.0.1:8600/
```

The default bind is `127.0.0.1:8600`: only this computer can open it, and no account is needed.
`--port` picks another port.

### Local network (a phone or a laptop on the same network)

> The phone layout is still in development: pages open on a phone, but they are laid out and
> tested for a desktop browser first. The Agent and Bench pages have no tab on a phone yet.

```bash
hiui --host 0.0.0.0 --config unitree_g1_mujoco
# hiUI: http://127.0.0.1:8600/
# hiUI on the network: http://192.168.1.20:8600/   <- open this on the other device
# hiUI accounts: ~/.cache/hiui/users.json
# hiUI setup code: 1a2b3c4d  (no accounts yet: register the admin with this code)
```

- Listening on any address other than this computer requires an account. The first account
  registered becomes the admin and needs the setup code printed in the terminal; later
  accounts wait until the admin approves them on the Users page. Accounts are kept in
  `~/.cache/hiui/users.json` (`HIUI_HOME` moves the folder, `--users` the file). A login lasts
  30 days and survives restarts. With accounts on, `/mcp` needs an agent account's token
  (`hiui token issue`, see [MCP tools](docs/api.md#mcp-tools)).
- The printed network address is the interface of the default route. With several interfaces
  (wired, Wi-Fi, VPN) the other device may need the address of another one (`ip addr`).
- If the page does not open, check that both devices are on the same subnet, that the Wi-Fi
  has no client isolation, and that a firewall lets the port through (`sudo ufw allow 8600/tcp`).
- Plain HTTP shows passwords to anyone watching the network. Use it on a trusted network only.

### Internet (through a tunnel)

A machine behind NAT is not reachable from outside. A tunnel connects out from this machine
and forwards HTTPS requests to the local port, with no open port and no sudo. For example a
[Cloudflare quick tunnel](https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/do-more-with-tunnels/trycloudflare/):

```bash
# terminal 1: listen on this machine only, and require accounts (--login)
hiui --login --config unitree_g1_mujoco --no-browser
# terminal 2: prints https://<random-name>.trycloudflare.com
cloudflared tunnel --no-autoupdate --url http://127.0.0.1:8600
```

- `--login` is required: the tunnel reaches the server from `127.0.0.1`, which on its own
  needs no account. The same holds for a reverse proxy (nginx, Caddy) on this machine.
- The tunnel sends `X-Forwarded-Proto: https`, so the login cookie is marked Secure. A proxy
  must forward WebSocket upgrades for `/api/stream`. For MCP through the tunnel, also pass
  `--mcp-host <random-name>.trycloudflare.com`.
- A quick tunnel's address changes on every start and has no uptime guarantee. A fixed address
  needs a Cloudflare account and domain, or another tunnel (Tailscale, frp).

## Contact

- [Peng Li](https://artpli.github.io): pengli.ds [at] gmail.com
- [Xipeng Qiu](https://xpqiu.github.io): xpqiu [at] fudan.edu.cn

## License

Apache-2.0.
